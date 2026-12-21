"""Harvest meme/video posts from subreddits via the official Reddit API (PRAW)."""
from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from urllib.parse import urlparse

import requests

from .config import env
from .models import Post

log = logging.getLogger(__name__)

IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp")
ALLOWED_HOSTS = {"i.redd.it", "v.redd.it", "i.imgur.com", "preview.redd.it"}


def classify(sub) -> tuple[str | None, float | None]:
    """Return (media_type, duration_seconds) for a PRAW submission, or (None, None) if unsupported."""
    url = (getattr(sub, "url", "") or "").lower()
    host = urlparse(url).netloc
    if getattr(sub, "is_video", False):
        rv = ((getattr(sub, "media", None) or {}).get("reddit_video") or {})
        if rv.get("is_gif"):
            return "gif", rv.get("duration")
        return "video", rv.get("duration")
    if host not in ALLOWED_HOSTS:
        return None, None  # external links (YouTube, news sites, ...) are skipped
    path = urlparse(url).path
    if path.endswith(".gifv") or path.endswith(".mp4"):
        return "gif", None
    if path.endswith(".gif"):
        return "gif", None
    if path.endswith(IMAGE_EXT):
        return "image", None
    return None, None


def passes_filters(sub, media_type: str | None, duration: float | None, rcfg: dict, now: float | None = None) -> bool:
    now = now or time.time()
    if media_type is None or media_type not in rcfg["media_types"]:
        return False
    if getattr(sub, "stickied", False) or getattr(sub, "removed_by_category", None):
        return False
    if getattr(sub, "over_18", False) and not rcfg["allow_nsfw"]:
        return False
    if getattr(sub, "spoiler", False) and rcfg["skip_spoilers"]:
        return False
    if sub.score < rcfg["min_score"]:
        return False
    if getattr(sub, "upvote_ratio", 1.0) < rcfg["min_upvote_ratio"]:
        return False
    if now - sub.created_utc > rcfg["max_age_hours"] * 3600:
        return False
    if media_type == "video" and duration and duration > rcfg["max_video_seconds"]:
        return False
    author = str(getattr(sub, "author", "") or "[deleted]")
    if author in ("[deleted]", "None") or author in rcfg["blocked_users"]:
        return False
    title = (sub.title or "").lower()
    if any(k.lower() in title for k in rcfg["blocked_keywords"]):
        return False
    # Post flairs such as "Selfie", "IRL", "Fursuit" mark photos of real people
    flair = (getattr(sub, "link_flair_text", None) or "").lower()
    if flair and any(re.search(rf"\b{re.escape(f.lower())}\b", flair) for f in rcfg.get("blocked_flairs") or []):
        return False
    return True


def to_post(sub, media_type: str, duration: float | None) -> Post:
    return Post(
        id=sub.id,
        subreddit=str(sub.subreddit),
        title=sub.title.strip(),
        author=str(sub.author),
        permalink=sub.permalink,
        url=sub.url,
        media_type=media_type,
        score=int(sub.score),
        created_utc=float(sub.created_utc),
        nsfw=bool(getattr(sub, "over_18", False)),
        duration=duration,
    )


class RedditSource:
    def __init__(self, rcfg: dict):
        import praw

        client_id, secret = env("REDDIT_CLIENT_ID"), env("REDDIT_CLIENT_SECRET")
        if not client_id or not secret:
            raise RuntimeError("REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET are not set (see .env.example)")
        self.cfg = rcfg
        self.reddit = praw.Reddit(
            client_id=client_id,
            client_secret=secret,
            user_agent=env("REDDIT_USER_AGENT", "autoposter/0.1"),
        )
        self.reddit.read_only = True

    def fetch(self) -> list[Post]:
        out: list[Post] = []
        for name in self.cfg["subreddits"]:
            sr = self.reddit.subreddit(name)
            sort, limit = self.cfg["sort"], self.cfg["limit"]
            try:
                if sort == "top":
                    listing = sr.top(time_filter=self.cfg["time_filter"], limit=limit)
                else:
                    listing = getattr(sr, sort)(limit=limit)
                for sub in listing:
                    media_type, duration = classify(sub)
                    if passes_filters(sub, media_type, duration, self.cfg):
                        out.append(to_post(sub, media_type, duration))
            except Exception as exc:  # one bad subreddit shouldn't stop the run
                log.warning("Failed to read r/%s: %s", name, exc)
        log.info("Harvested %d eligible posts", len(out))
        return out


def download(post: Post, workdir: str) -> str:
    """Download a post's media into workdir and return the local path."""
    dest_dir = Path(workdir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    if post.media_type == "image":
        ext = Path(urlparse(post.url).path).suffix or ".jpg"
        dest = dest_dir / f"{post.id}{ext}"
        if not dest.exists():
            headers = {"User-Agent": env("REDDIT_USER_AGENT", "autoposter/0.1")}
            with requests.get(post.url, headers=headers, timeout=60, stream=True) as r:
                r.raise_for_status()
                with open(dest, "wb") as fh:
                    for chunk in r.iter_content(1 << 16):
                        fh.write(chunk)
        return str(dest)

    # gifs/videos: yt-dlp handles v.redd.it (separate audio+video streams) and imgur gifv
    existing = sorted(dest_dir.glob(f"{post.id}.*"))
    existing = [p for p in existing if not p.name.endswith((".part", ".ytdl"))]
    if existing:
        return str(existing[0])
    import yt_dlp

    source = post.full_permalink if "redd.it" in post.url or "reddit.com" in post.url else post.url
    opts = {
        "outtmpl": str(dest_dir / f"{post.id}.%(ext)s"),
        "format": "bv*+ba/b",
        "merge_output_format": "mp4",
        "quiet": True,
        "noprogress": True,
        "noplaylist": True,
    }
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(source, download=True)
        path = ydl.prepare_filename(info)
    mp4 = Path(path).with_suffix(".mp4")
    return str(mp4 if mp4.exists() else path)
