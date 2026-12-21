"""Caption rendering with credit to the original poster and per-platform length limits."""
from __future__ import annotations

import re
from dataclasses import replace

from .models import Post

LIMITS = {"twitter": 280, "youtube_title": 100, "youtube": 5000, "instagram": 2200, "facebook": 2200,
          "tiktok": 2200}


class _SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def _fields(post: Post, title: str) -> dict:
    return _SafeDict(
        title=title, author=post.author, subreddit=post.subreddit,
        permalink=post.full_permalink, score=post.score,
    )


def clean_title(title: str) -> str:
    title = re.sub(r"[ \t\r]+", " ", title)
    title = re.sub(r"\n{3,}", "\n\n", title).strip()
    # Strip reddit-specific prefixes like "[OC]" / "r/memes" mentions that look odd elsewhere
    title = re.sub(r"^\[(oc|OC)\]\s*", "", title)
    return title


def render(template: str, post: Post, hashtags: list[str] | None = None, limit: int | None = None) -> str:
    """Fill `template`; if the result exceeds `limit`, shorten the title (never the credit)."""
    title = clean_title(post.title)
    tags = " ".join(hashtags or [])

    def build(t: str) -> str:
        text = template.format_map(_fields(post, t)).strip()
        return f"{text}\n\n{tags}".strip() if tags else text

    text = build(title)
    if limit is None or len(text) <= limit:
        return text
    overflow = len(text) - limit
    if overflow < len(title):
        short = title[: len(title) - overflow - 1].rstrip() + "…"
        text = build(short)
        if len(text) <= limit:
            return text
    return text[: limit - 1].rstrip() + "…"


def _merge_tags(*groups: list[str] | None) -> list[str]:
    seen, out = set(), []
    for group in groups:
        for tag in group or []:
            tag = "#" + str(tag).strip().lstrip("#").replace(" ", "")
            if len(tag) > 1 and tag.lower() not in seen:
                seen.add(tag.lower())
                out.append(tag)
    return out


def for_platform(platform: str, post: Post, ccfg: dict, ai: dict | None = None) -> dict:
    """Return the text fields a publisher needs, e.g. {'caption': ...} or {'title':..., 'description':...}.

    With `ai` (output of ai.Captioner), Claude's text replaces the Reddit title inside the same
    templates, so the credit line and length limits still apply.
    """
    template = ccfg.get("template", "{title}")
    hashtags = ccfg.get("hashtags", [])
    if ai and not ai.get("skip"):
        hashtags = _merge_tags(ai.get("hashtags"), hashtags)[:8]
    if platform == "youtube":
        title_post = replace(post, title=ai["youtube_title"]) if ai and ai.get("youtube_title") else post
        desc_post = replace(post, title=ai["youtube_description"]) if ai and ai.get("youtube_description") else post
        title = render(ccfg.get("title_template", "{title} #shorts"), title_post, None, LIMITS["youtube_title"])
        return {
            "title": title,
            "description": render(template + "\n\nSource: {permalink}", desc_post, hashtags, LIMITS["youtube"]),
            "tags": ccfg.get("tags", []),
        }
    body = ai.get(platform) if ai else None
    text_post = replace(post, title=body) if body else post
    return {"caption": render(template, text_post, hashtags, LIMITS.get(platform, 2200))}
