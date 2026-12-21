"""Shared helpers for community sources (Discord #submit channel, inbox folder).

Credit is parsed from the text that comes with a submission. Any of these lines names the artist:

    artist: name        art by: name        credit: name        by: name        creator: name
    art by name         (also "🎨 name")

A link anywhere in the text becomes the post's source link (shown on YouTube, used for {source}).
Everything else is the submitter's caption, which becomes {title} (or what Claude rewrites).
"""
from __future__ import annotations

import logging
import re
import time
from pathlib import Path

from .models import Post

log = logging.getLogger(__name__)

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp"}
GIF_EXT = {".gif"}
VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv", ".m4v"}
MEDIA_EXT = IMAGE_EXT | GIF_EXT | VIDEO_EXT

_CREDIT_LINE = re.compile(
    r"^\s*(?:🎨\s*|(?:artist|art\s*by|credit(?:s)?|creator|made\s*by|by|source)\s*[:\-–=]\s*|art\s+by\s+)(?P<who>.+?)\s*$",
    re.IGNORECASE)
_URL = re.compile(r"https?://[^\s<>()\"']+", re.IGNORECASE)


def media_type_for(name: str, content_type: str = "") -> str | None:
    """image | gif | video from a filename and/or MIME type; None for anything else."""
    ext = Path(name).suffix.lower()
    ct = (content_type or "").lower()
    if ext in GIF_EXT or ct == "image/gif":
        return "gif"
    if ext in IMAGE_EXT or ct in ("image/jpeg", "image/png", "image/webp"):
        return "image"
    if ext in VIDEO_EXT or ct.startswith("video/"):
        return "video"
    return None


def parse_submission_text(text: str) -> tuple[str, str, str]:
    """Return (caption, artist, link) from a submission's message / .txt file."""
    caption_lines, artist, link = [], "", ""
    for line in (text or "").replace("\r", "").split("\n"):
        urls = _URL.findall(line)
        if urls and not link:
            link = urls[0].rstrip(".,!?)")
        m = _CREDIT_LINE.match(line)
        if m and not artist:
            who = _URL.sub("", m.group("who")).strip(" -–:|")
            if who:
                artist = who[:80]
                continue
            if urls:  # "artist: https://..." -> link only
                continue
        clean = _URL.sub("", line).strip()
        if clean:
            caption_lines.append(clean)
    caption = "\n".join(caption_lines).strip()
    return caption[:500], artist, link


def queue_score(queued_at: float) -> int:
    """Submissions go before Reddit posts, oldest first (Reddit scores are far below 10^9)."""
    return int(4_000_000_000 - queued_at)


def submission_post(*, id: str, source: str, title: str, author: str, media_type: str, local_path: str,
                    credit: str, source_url: str = "", permalink: str = "", duration: float | None = None,
                    queued_at: float | None = None) -> Post:
    queued_at = queued_at or time.time()
    return Post(
        id=id, subreddit=source, title=title, author=author, permalink=permalink, url=local_path,
        media_type=media_type, score=queue_score(queued_at), created_utc=queued_at, nsfw=False,
        duration=duration, local_path=local_path, source=source, credit=credit, source_url=source_url,
    )


def video_too_long(path: str, media_type: str, max_seconds: float) -> float | None:
    """Duration if a video is longer than max_seconds, else None."""
    if media_type != "video" or not max_seconds:
        return None
    try:
        from .media import probe
        duration = probe(path).get("duration") or 0
    except Exception as exc:
        log.warning("Couldn't read %s: %s", path, exc)
        return None
    return duration if duration > max_seconds else None
