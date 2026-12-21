"""Bluesky source: finds popular SFW furry / femboy art and memes on Bluesky by itself.

Two ways to find posts (config `bluesky:`):
- `search`: hashtags / words searched with Bluesky's official API (`sort: top`). Bluesky only allows
  search when logged in: set BLUESKY_HANDLE and BLUESKY_APP_PASSWORD (an *app password*, made in
  Bluesky → Settings → Privacy and security → App passwords; never your real password).
- `artists`: handles whose own posts are always checked (works without a login). With
  `only_artists: true` nothing else is used: the safest setup, for artists who agreed to reposts.

Every post is checked before it is queued:
- it must have a picture or a video, and at least `min_likes` likes, and be newer than `max_age_hours`;
- no moderation or self labels on the post (adult, nudity, graphic, ...), and no adult or
  "logged-out users can't see me" labels on the author;
- not by a `blocked_authors` handle, no `blocked_keywords` in its text;
- with `skip_no_repost: true` (default), not when the post or the author's bio says "no reposts",
  "do not repost", "DNR", "don't reupload" and the like;
- the AI screening still looks at every picture / video frame before it is posted.

Credit: `credit_template` (default "🎨 @{handle} on bluesky"; display names are left out because they
often carry jokes, swearing or shop links). When the post itself names the artist ("🎨 @someone",
"art by @someone", "artist: someone"), the poster isn't the artist, so `credit_artist_template` is used
("🎨 @someone (via @poster on bluesky)"). {source} / the YouTube description link to the original post.
"""
from __future__ import annotations

import logging
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

from .config import env
from .models import Post
from .submissions import parse_submission_text

log = logging.getLogger(__name__)

PUBLIC_API = "https://public.api.bsky.app/xrpc"
LOGIN_API = "https://bsky.social/xrpc"
APPVIEW_PROXY = "did:web:api.bsky.app#bsky_appview"
USER_AGENT = "soft-hearts-poster/1.0 (+https://femboii.com)"

BAD_AUTHOR_LABELS = {"porn", "sexual", "nudity", "graphic-media", "gore", "sexual-figurative", "nsfl",
                     "!no-unauthenticated", "!hide", "!warn", "spam", "impersonation", "intolerant"}
NO_REPOST = re.compile(
    r"\b(?:do\s*not|don'?t|dont|please\s*don'?t|no)\s*(?:re-?post(?:s|ing)?|re-?upload(?:s|ing)?|re-?share|share\s+my\s+art)"
    r"|\bdnr\b|\breposts?\s*(?:are\s*)?not\s*allowed|\bnot\s*for\s*re-?post",
    re.IGNORECASE)
HASHTAG_OR_LINK = re.compile(r"(?:https?://\S+|#\w+)")


def _labels(*objs) -> set[str]:
    out: set[str] = set()
    for obj in objs:
        if not obj:
            continue
        labels = obj.get("labels")
        if isinstance(labels, dict):  # self-labels inside a record: {"values": [{"val": ...}]}
            labels = labels.get("values")
        for lab in labels or []:
            if lab.get("val") and not lab.get("neg"):
                out.add(lab["val"])
    return out


def media_of(embed: dict | None) -> list[tuple[str, str]]:
    """[(media_type, url)] from a post's embed view: images (fullsize) or a video (HLS playlist)."""
    if not embed:
        return []
    kind = embed.get("$type", "")
    if kind.startswith("app.bsky.embed.recordWithMedia"):
        return media_of(embed.get("media"))
    if kind.startswith("app.bsky.embed.images"):
        return [("image", img["fullsize"]) for img in embed.get("images") or [] if img.get("fullsize")]
    if kind.startswith("app.bsky.embed.video") and embed.get("playlist"):
        return [("video", embed["playlist"])]
    return []


def post_url(post: dict) -> str:
    return f"https://bsky.app/profile/{post['author']['handle']}/post/{post['uri'].rsplit('/', 1)[-1]}"


def _ts(value: str | None) -> float:
    if not value:
        return 0.0
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


class BlueskyAPI:
    def __init__(self, handle: str | None = None, app_password: str | None = None, session=None):
        self.s = session or requests.Session()
        self.s.headers["User-Agent"] = USER_AGENT
        self.handle, self.password = handle, app_password
        self.jwt: str | None = None

    @property
    def can_search(self) -> bool:
        return bool(self.handle and self.password)

    def login(self) -> None:
        resp = self.s.post(f"{LOGIN_API}/com.atproto.server.createSession", timeout=30,
                           json={"identifier": self.handle, "password": self.password})
        if resp.status_code >= 400:
            raise RuntimeError(f"Bluesky login failed: HTTP {resp.status_code} {resp.text[:200]} "
                               "(use an app password, not your account password)")
        self.jwt = resp.json()["accessJwt"]

    def get(self, method: str, params, auth: bool = False) -> dict:
        if auth:
            if not self.jwt:
                self.login()
            url = f"{LOGIN_API}/{method}"
            headers = {"Authorization": f"Bearer {self.jwt}", "atproto-proxy": APPVIEW_PROXY}
        else:
            url, headers = f"{PUBLIC_API}/{method}", {}
        for _ in range(3):
            resp = self.s.get(url, params=params, headers=headers, timeout=30)
            if resp.status_code == 429:
                time.sleep(min(float(resp.headers.get("retry-after") or 5), 30))
                continue
            if resp.status_code >= 400:
                raise RuntimeError(f"Bluesky {method}: HTTP {resp.status_code} {resp.text[:200]}")
            return resp.json()
        raise RuntimeError(f"Bluesky {method}: rate limited")

    def search(self, query: str, sort: str, limit: int, since: str) -> list[dict]:
        data = self.get("app.bsky.feed.searchPosts",
                        {"q": query, "sort": sort, "limit": min(limit, 100), "since": since}, auth=True)
        return data.get("posts") or []

    def author_posts(self, actor: str, limit: int) -> list[dict]:
        data = self.get("app.bsky.feed.getAuthorFeed",
                        {"actor": actor, "limit": min(limit, 100), "filter": "posts_with_media"})
        # skip reposts of other people's posts: only the artist's own work
        return [item["post"] for item in data.get("feed") or []
                if not item.get("reason") and item["post"]["author"]["handle"].lower() == actor.lower().lstrip("@")]

    def profiles(self, dids: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for i in range(0, len(dids), 25):
            data = self.get("app.bsky.actor.getProfiles", [("actors", d) for d in dids[i:i + 25]])
            out.update({p["did"]: p for p in data.get("profiles") or []})
        return out


class BlueskySource:
    name = "bluesky"

    def __init__(self, bcfg: dict, api: BlueskyAPI | None = None):
        self.cfg = bcfg
        self.api = api or BlueskyAPI(env("BLUESKY_HANDLE"), env("BLUESKY_APP_PASSWORD"))
        self.artists = [str(a).lstrip("@").lower() for a in bcfg.get("artists") or []]
        if bcfg.get("only_artists") and not self.artists:
            raise RuntimeError("bluesky.only_artists is on but bluesky.artists is empty")
        if not self.api.can_search and not self.artists:
            raise RuntimeError("set BLUESKY_HANDLE + BLUESKY_APP_PASSWORD (search needs a login) "
                               "or list handles in bluesky.artists")

    # ---- filters ----
    def eligible(self, post: dict, now: float) -> bool:
        cfg = self.cfg
        record = post.get("record") or {}
        text = record.get("text") or ""
        handle = post["author"]["handle"].lower()
        if handle in {str(a).lstrip("@").lower() for a in cfg.get("blocked_authors") or []}:
            return False
        if not media_of(post.get("embed")):
            return False
        if _labels(post, record):  # any moderation or self label on the post itself
            return False
        if _labels(post["author"]) & BAD_AUTHOR_LABELS:
            return False
        if post.get("likeCount", 0) < cfg.get("min_likes", 0) and handle not in self.artists:
            return False
        if now - _ts(record.get("createdAt") or post.get("indexedAt")) > cfg.get("max_age_hours", 72) * 3600:
            return False
        langs = cfg.get("langs") or []
        if langs and record.get("langs") and not set(record["langs"]) & set(langs):
            return False
        low = text.lower()
        if any(re.search(rf"(?<!\w){re.escape(k.lower())}(?!\w)", low) for k in cfg.get("blocked_keywords") or []):
            return False
        if cfg.get("skip_no_repost", True) and NO_REPOST.search(text):
            return False
        return True

    def _candidates(self, now: float) -> list[dict]:
        cfg = self.cfg
        since = datetime.fromtimestamp(now - cfg.get("max_age_hours", 72) * 3600, timezone.utc)
        since_s = since.strftime("%Y-%m-%dT%H:%M:%SZ")
        posts: list[dict] = []
        for actor in self.artists:
            try:
                posts.extend(self.api.author_posts(actor, int(cfg.get("limit", 50))))
            except Exception as exc:
                log.warning("Bluesky: couldn't read @%s: %s", actor, exc)
        if not cfg.get("only_artists"):
            if not self.api.can_search:
                log.warning("Bluesky: search skipped, set BLUESKY_HANDLE and BLUESKY_APP_PASSWORD")
            else:
                for query in cfg.get("search") or []:
                    try:
                        posts.extend(self.api.search(query, cfg.get("sort", "top"), int(cfg.get("limit", 50)), since_s))
                    except Exception as exc:
                        log.warning("Bluesky: search %r failed: %s", query, exc)
        seen, unique = set(), []
        for p in posts:
            if p["uri"] not in seen:
                seen.add(p["uri"])
                unique.append(p)
        return unique

    def fetch(self) -> list[Post]:
        now = time.time()
        found = [p for p in self._candidates(now) if self.eligible(p, now)]
        if found and self.cfg.get("skip_no_repost", True):
            try:
                profiles = self.api.profiles(sorted({p["author"]["did"] for p in found}))
            except Exception as exc:
                log.warning("Bluesky: couldn't check artists' bios, skipping this round: %s", exc)
                return []
            found = [p for p in found
                     if not NO_REPOST.search((profiles.get(p["author"]["did"]) or {}).get("description") or "")
                     and not (_labels(profiles.get(p["author"]["did"])) & BAD_AUTHOR_LABELS)]
        out = [post for p in found for post in self.to_posts(p)]
        log.info("Bluesky: %d eligible post(s)", len(out))
        return out

    def to_posts(self, p: dict) -> list[Post]:
        author = p["author"]
        name = (author.get("displayName") or author["handle"]).strip()[:60]
        caption, artist, _ = parse_submission_text((p.get("record") or {}).get("text") or "")
        artist = artist.strip()
        if artist and artist.lstrip("@").lower() != author["handle"].lower():
            credit = self.cfg.get("credit_artist_template", "🎨 {artist} (via @{handle} on bluesky)").format(
                artist=artist, handle=author["handle"], name=name)
        else:
            credit = self.cfg.get("credit_template", "🎨 @{handle} on bluesky").format(
                name=name, handle=author["handle"])
        text = HASHTAG_OR_LINK.sub("", caption) if self.cfg.get("use_post_text", True) else ""
        text = re.sub(r"[ \t]+", " ", text).strip()[:300]
        url = post_url(p)
        rkey = p["uri"].rsplit("/", 1)[-1]
        did_tail = author["did"].rsplit(":", 1)[-1][-10:]
        score = int(p.get("likeCount", 0)) + 2 * int(p.get("repostCount", 0))
        created = _ts((p.get("record") or {}).get("createdAt") or p.get("indexedAt")) or time.time()
        media = media_of(p.get("embed"))[: int(self.cfg.get("max_images_per_post", 1))]
        return [Post(id=f"bsky-{did_tail}-{rkey}-{i}", subreddit="bluesky", title=text, author=author["handle"],
                     permalink=url, url=media_url, media_type=mtype, score=score, created_utc=created,
                     source="bluesky", credit=credit, source_url=url)
                for i, (mtype, media_url) in enumerate(media)]


def download(post: Post, workdir: str) -> str:
    """Pictures come from Bluesky's CDN; videos are HLS streams that ffmpeg saves as one mp4."""
    dest_dir = Path(workdir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    if post.media_type == "image":
        dest = dest_dir / f"{post.id}.jpg"
        if not dest.exists():
            with requests.get(post.url, timeout=60, stream=True, headers={"User-Agent": USER_AGENT}) as r:
                r.raise_for_status()
                tmp = dest.with_suffix(".part")
                with open(tmp, "wb") as fh:
                    for chunk in r.iter_content(1 << 16):
                        fh.write(chunk)
                tmp.replace(dest)
        return str(dest)
    dest = dest_dir / f"{post.id}.mp4"
    if not dest.exists():
        tmp = dest_dir / f"{post.id}.part.mp4"
        proc = subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-user_agent", USER_AGENT,
                               "-i", post.url, "-c", "copy", "-bsf:a", "aac_adtstoasc", str(tmp)],
                              capture_output=True, text=True, timeout=600)
        if proc.returncode != 0 or not tmp.exists():
            tmp.unlink(missing_ok=True)
            raise RuntimeError(f"couldn't download Bluesky video: {proc.stderr[-300:]}")
        tmp.replace(dest)
    return str(dest)
