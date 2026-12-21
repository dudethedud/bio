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


def _fields(post: Post, title: str, extra: dict | None = None) -> dict:
    return _SafeDict(
        title=title, author=post.author, subreddit=post.subreddit,
        permalink=post.full_permalink, source=post.full_permalink, score=post.score,
        credit=post.credit_line, **(extra or {}),
    )


def clean_title(title: str) -> str:
    title = re.sub(r"[ \t\r]+", " ", title)
    title = re.sub(r"\n{3,}", "\n\n", title).strip()
    # Strip reddit-specific prefixes like "[OC]" / "r/memes" mentions that look odd elsewhere
    title = re.sub(r"^\[(oc|OC)\]\s*", "", title)
    return title


def render(template: str, post: Post, hashtags: list[str] | None = None, limit: int | None = None,
           extra: dict | None = None) -> str:
    """Fill `template`; if the result exceeds `limit`, shorten the title (never the credit)."""
    title = clean_title(post.title)
    tags = " ".join(hashtags or [])

    def build(t: str) -> str:
        text = template.format_map(_fields(post, t, extra)).strip()
        text = re.sub(r"\n{3,}", "\n\n", text)  # an empty {title} shouldn't leave a gap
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
    extra = {"server": ccfg.get("server_text", ""), "server_name": ccfg.get("server_name", "")}
    if ai and not ai.get("skip"):
        hashtags = _merge_tags(ai.get("hashtags"), hashtags)[:8]
    if platform == "youtube":
        title_post = replace(post, title=ai["youtube_title"]) if ai and ai.get("youtube_title") else post
        desc_post = replace(post, title=ai["youtube_description"]) if ai and ai.get("youtube_description") else post
        if not title_post.title.strip():  # a submission without a caption and no AI title
            title_post = replace(post, title=fallback_line(post, ccfg.get("fallback_lines") or [])
                                 or ccfg.get("fallback_title") or post.credit_line)
        title = render(ccfg.get("title_template", "{title} #shorts"), title_post, None, LIMITS["youtube_title"], extra)
        desc_template = ccfg.get("description_template", template)
        if post.full_permalink and "{permalink}" not in desc_template and "{source}" not in desc_template:
            desc_template += "\n\nSource: {permalink}"
        return {
            "title": title,
            "description": render(desc_template, desc_post, hashtags, LIMITS["youtube"], extra),
            "tags": ccfg.get("tags", []),
        }
    body = ai.get(platform) if ai else None
    text_post = replace(post, title=body) if body else post
    if not text_post.title.strip() and ccfg.get("fallback_lines"):
        text_post = replace(post, title=fallback_line(post, ccfg["fallback_lines"]))
    return {"caption": render(template, text_post, hashtags, LIMITS.get(platform, 2200), extra)}


def fallback_line(post: Post, lines: list[str]) -> str:
    """A line of your own for posts without text; the same post always gets the same line."""
    import zlib
    return str(lines[zlib.crc32(post.id.encode()) % len(lines)]) if lines else ""
