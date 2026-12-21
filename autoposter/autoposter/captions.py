"""Caption rendering with credit to the original poster and per-platform length limits."""
from __future__ import annotations

import re

from .models import Post

LIMITS = {"twitter": 280, "youtube_title": 100, "youtube": 5000, "instagram": 2200, "tiktok": 2200}


class _SafeDict(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def _fields(post: Post, title: str) -> dict:
    return _SafeDict(
        title=title, author=post.author, subreddit=post.subreddit,
        permalink=post.full_permalink, score=post.score,
    )


def clean_title(title: str) -> str:
    title = re.sub(r"\s+", " ", title).strip()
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


def for_platform(platform: str, post: Post, ccfg: dict) -> dict:
    """Return the text fields a publisher needs, e.g. {'caption': ...} or {'title':..., 'description':...}."""
    template = ccfg.get("template", "{title}")
    hashtags = ccfg.get("hashtags", [])
    if platform == "youtube":
        title = render(ccfg.get("title_template", "{title} #shorts"), post, None, LIMITS["youtube_title"])
        return {
            "title": title,
            "description": render(template + "\n\nSource: {permalink}", post, hashtags, LIMITS["youtube"]),
            "tags": ccfg.get("tags", []),
        }
    return {"caption": render(template, post, hashtags, LIMITS.get(platform, 2200))}
