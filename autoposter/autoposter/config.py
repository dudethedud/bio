"""Config loading: YAML file merged over defaults, secrets from environment/.env."""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import yaml

DEFAULTS: dict[str, Any] = {
    # Content sources, asked in this order every harvest: bluesky, inbox, discord, reddit
    "sources": ["inbox"],
    # Your community: {server} in captions becomes `link` on most platforms and `in_bio_text` on the
    # platforms in `link_in_bio` (they don't make links in captions clickable and may limit reach).
    "server": {
        "name": "soft hearts",
        "link": "discord.gg/femboii",
        "in_bio_text": "server link in bio",
        "link_in_bio": ["instagram", "tiktok"],
    },
    "discord": {
        "guild_id": "",
        "channel_id": "",            # the #submit channel
        "staff_role_ids": [],         # reactions from these roles count
        "staff_user_ids": [],         # ...and from these users
        "approve_emoji": "✅",
        "reject_emoji": "❌",
        "ack_emoji": "📥",            # the bot reacts with this when it queued a submission ("" = off)
        "notify_channel_id": "",      # staff channel for TikTok draft captions ("" = off)
        "scan_messages": 200,
        "max_age_days": 14,
        "max_file_mb": 100,
        "credit_artist": "🎨 art by {artist}",
        "credit_submitter": "💌 sent in by {name}",
    },
    "bluesky": {
        "search": [],
        "artists": [],
        "only_artists": False,
        "sort": "top",
        "limit": 50,
        "min_likes": 50,
        "max_age_hours": 72,
        "langs": [],
        "max_images_per_post": 1,
        "use_post_text": True,
        "skip_no_repost": True,
        "blocked_authors": [],
        "blocked_keywords": [],
        "credit_template": "🎨 @{handle} on bluesky",
        "credit_artist_template": "🎨 {artist} (via @{handle} on bluesky)",
    },
    "inbox": {
        "path": "data/inbox",
        "default_credit": "",
        "credit_template": "🎨 art by {artist}",
    },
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
        "blocked_flairs": [],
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
        "template": "{title}\n\n{credit}",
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
    # Hold found posts (Bluesky, Reddit) until you approve them on the dashboard.
    # Inbox files and staff-approved Discord posts count as approved already.
    "review": {"required": False, "prescreen": 40},
    "ai": {
        "enabled": False,
        # claude = Claude API (captions + screening, needs ANTHROPIC_API_KEY)
        # local  = free screening on this computer, no captions (pip install -r requirements-local-ai.txt)
        "provider": "claude",
        "local": {
            "nsfw_model": "onnx-community/nsfw_image_detection-ONNX",
            "clip_model": "Xenova/clip-vit-base-patch32",
            "nsfw_threshold": 0.3,
            "sexual_threshold": 0.25,
            "people_threshold": 0.35,
            "video_frames": 5,
        },
        "model": "claude-opus-5-5",
        "effort": "low",
        "vision": True,
        "screening": True,
        # Don't post anything Claude hasn't screened (API down, no key): wait and retry next run.
        "require_screening": True,
        # Skip photos and videos whose subject is a real person (selfies, fursuit photos, cosplay...)
        "block_real_people": True,
        "extra_rules": "",
        "voice": "witty, friendly, internet-native",
    },
    "instagram": {"refresh_token_days": 7},   # renew Instagram Login tokens this often (they last 60)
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
    out = {**base, **(cfg["captions"].get("platforms", {}).get(platform) or {})}
    server = cfg.get("server") or {}
    in_bio = platform in (server.get("link_in_bio") or [])
    out.setdefault("server_text", server.get("in_bio_text", "") if in_bio else server.get("link", ""))
    out.setdefault("server_name", server.get("name", ""))
    return out


def env(name: str, default: str | None = None) -> str | None:
    value = os.environ.get(name)
    return value if value not in (None, "") else default
