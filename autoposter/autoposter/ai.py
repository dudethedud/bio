"""AI captions + content screening with Claude.

One request per post (cached in the DB). Claude sees the Reddit title and the media itself
(the image, or a frame grabbed from the video) and returns a caption per platform plus a
`skip` verdict for content that shouldn't be reposted. Credit to the original poster is
added by our own templates afterwards, so the model can never drop it.
"""
from __future__ import annotations

import base64
import json
import logging
import subprocess
import tempfile
from pathlib import Path

from .models import Post

log = logging.getLogger(__name__)

PLATFORM_KEYS = ("twitter", "youtube_title", "youtube_description", "instagram", "tiktok", "facebook")

SCHEMA = {
    "type": "object",
    "properties": {
        "skip": {"type": "boolean"},
        "skip_reason": {"type": "string"},
        "twitter": {"type": "string"},
        "youtube_title": {"type": "string"},
        "youtube_description": {"type": "string"},
        "instagram": {"type": "string"},
        "tiktok": {"type": "string"},
        "facebook": {"type": "string"},
        "hashtags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["skip", "skip_reason", *PLATFORM_KEYS, "hashtags"],
    "additionalProperties": False,
}

SYSTEM = """You write captions for a meme, art and short-video account that reposts memes, art and clips \
from Reddit and from community submissions (with credit, which is added separately - never mention \
Reddit, Discord, usernames or credit yourself).

For each post you get where it came from, the original title or the submitter's text (may be empty), \
and the media. Write captions that \
fit the media and each platform's style:
- twitter: one punchy line, under 200 characters, at most one emoji.
- youtube_title: under 70 characters, curiosity-driven but not clickbait lies. No hashtags.
- youtube_description: 1-2 sentences.
- instagram / facebook: a short hook line, optionally a second line inviting comments.
- tiktok: casual, short, hook first.
- hashtags: 3-6 relevant lowercase hashtags including the leading #. No generic spam like #viral #fyp.
Keep the original joke intact; don't explain it. Match the requested voice.

Set skip=true (and say why in skip_reason) when the post should NOT be reposted: sexual content, \
gore or real injuries, hate or harassment, content mocking a private identifiable person, \
personal information (names, addresses, phone numbers, faces of minors as the subject), \
political or tragedy content, or a screenshot/watermark from another creator's paid content. \
Otherwise skip=false and skip_reason is an empty string."""

REAL_PEOPLE_RULE = """Also set skip=true for photos or videos whose subject is a real person: selfies, \
outfit or mirror pics, fursuit photos or videos, cosplay, IRL clips of identifiable people, or \
screenshots of someone's face. Drawn art, animation, text memes, game footage and animal clips are fine. \
Also skip anything sexual or suggestive (including lewd art, fetish content or underwear focus): the \
account must stay safe for work."""


def system_prompt(acfg: dict) -> str:
    parts = [SYSTEM]
    if acfg.get("block_real_people", True):
        parts.append(REAL_PEOPLE_RULE)
    if acfg.get("extra_rules"):
        parts.append("Account rules:\n" + str(acfg["extra_rules"]).strip())
    return "\n\n".join(parts)


def describe_source(post: Post) -> str:
    if post.source == "discord":
        return "Source: submitted by a member of our Discord community, approved by staff"
    if post.source == "bluesky":
        return "Source: a Bluesky post by the credited artist"
    if post.source == "inbox":
        return "Source: added by the account owner"
    return f"Source: r/{post.subreddit} on Reddit"


def video_frame(path: str, at: float = 1.0) -> bytes | None:
    """Grab one JPEG frame from a video for Claude to look at."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "frame.jpg"
        proc = subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", str(at), "-i", path,
             "-frames:v", "1", "-vf", "scale='min(1024,iw)':-2", str(out)],
            capture_output=True,
        )
        if proc.returncode != 0 or not out.exists():
            return None
        return out.read_bytes()


def image_block(post: Post, path: str | None) -> dict | None:
    if not path or not Path(path).exists():
        return None
    if post.media_type == "image":
        suffix = Path(path).suffix.lower()
        media_type = {".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}.get(suffix, "image/jpeg")
        data = Path(path).read_bytes()
        if len(data) > 4_500_000:  # API image limit is 5MB; use a downscaled frame instead
            data, media_type = video_frame(path, 0) or b"", "image/jpeg"
    else:
        data, media_type = video_frame(path) or b"", "image/jpeg"
    if not data:
        return None
    return {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                        "data": base64.standard_b64encode(data).decode()}}


class Captioner:
    def __init__(self, acfg: dict, client=None):
        if client is None:
            import anthropic

            client = anthropic.Anthropic()  # ANTHROPIC_API_KEY or an `ant auth login` profile
        self.client = client
        self.cfg = acfg

    def generate(self, post: Post, media_path: str | None) -> dict | None:
        """Return the parsed caption dict, or None if generation failed (caller falls back to templates)."""
        import anthropic

        content: list[dict] = []
        if self.cfg.get("vision", True):
            block = image_block(post, media_path)
            if block:
                content.append(block)
        content.append({"type": "text", "text": (
            f"Voice: {self.cfg.get('voice', 'witty, friendly, internet-native')}\n"
            f"{describe_source(post)}\nMedia type: {post.media_type}\n"
            f"Original title: {post.title or '(none)'}"
        )})
        try:
            response = self.client.beta.messages.create(
                model=self.cfg.get("model", "claude-opus-5-5"),
                max_tokens=16000,
                system=system_prompt(self.cfg),
                messages=[{"role": "user", "content": content}],
                output_config={"effort": self.cfg.get("effort", "low"),
                               "format": {"type": "json_schema", "schema": SCHEMA}},
                # If a safety classifier declines, the API retries on a fallback model in the same call.
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.AuthenticationError:
            log.error("AI captions: no valid Anthropic credentials (set ANTHROPIC_API_KEY)")
            return None
        except anthropic.RateLimitError:
            log.warning("AI captions: rate limited; using templates for %s", post.id)
            return None
        except anthropic.APIStatusError as exc:
            log.warning("AI captions: API error %s for %s: %s", exc.status_code, post.id, exc.message)
            return None
        except anthropic.APIConnectionError as exc:
            log.warning("AI captions: connection error for %s: %s", post.id, exc)
            return None

        if response.stop_reason == "refusal":
            # A refusal on a meme is itself a strong signal it shouldn't be reposted.
            category = getattr(response.stop_details, "category", None) if response.stop_details else None
            return {"skip": True, "skip_reason": f"model declined ({category or 'unspecified'})"}
        if response.stop_reason == "max_tokens":
            log.warning("AI captions: output truncated for %s", post.id)
            return None
        text = next((b.text for b in response.content if b.type == "text"), "")
        try:
            data = json.loads(text)
        except ValueError:
            log.warning("AI captions: unparseable output for %s", post.id)
            return None
        data["hashtags"] = [h if h.startswith("#") else f"#{h}" for h in data.get("hashtags", [])][:6]
        return data
