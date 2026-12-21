"""Config loading: YAML file merged over defaults, secrets from environment/.env."""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import yaml

DEFAULTS: dict[str, Any] = {
    "reddit": {
        "subreddits": ["memes"],
        "sort": "hot",
        "time_filter": "day",
        "limit": 50,
        "min_score": 500,
        "min_upvote_ratio": 0.0,
        "max_age_hours": 48,
        "allow_nsfw": False,
        "skip_spoilers": True,
        "media_types": ["image", "gif", "video"],
        "max_video_seconds": 90,
        "blocked_keywords": [],
        "blocked_users": ["AutoModerator"],
    },
    "media": {
        "workdir": "data/media",
        "width": 1080,
        "height": 1920,
        "background": "blur",
        "image_video_seconds": 7,
        "keep_files_days": 3,
    },
    "captions": {
        "template": "{title}\n\nvia u/{author} on r/{subreddit}",
        "hashtags": [],
        "platforms": {},
    },
    "schedule": {
        "interval_minutes": 30,
        "timezone": "UTC",
        "quiet_hours": [],
        "max_attempts": 3,
        "platforms": {},
    },
    "ai": {
        "enabled": False,
        "model": "claude-opus-5-5",
        "effort": "low",
        "vision": True,
        "screening": True,
        "voice": "witty, friendly, internet-native",
    },
    "dashboard": {"host": "127.0.0.1", "port": 8000},
    "database": "data/autoposter.db",
}


def _merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: str | os.PathLike | None = None) -> dict:
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:  # pragma: no cover
        pass
    data: dict = {}
    if path is None:
        for candidate in ("config.yaml", "config.example.yaml"):
            if Path(candidate).exists():
                path = candidate
                break
    if path is not None:
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
    return _merge(DEFAULTS, data)


def platform_caption_cfg(cfg: dict, platform: str) -> dict:
    """Global caption settings overridden by the platform-specific ones."""
    base = {k: v for k, v in cfg["captions"].items() if k != "platforms"}
    return {**base, **(cfg["captions"].get("platforms", {}).get(platform) or {})}


def env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default
