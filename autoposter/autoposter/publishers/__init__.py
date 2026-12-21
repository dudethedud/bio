"""Platform publishers. Each is constructed lazily so missing credentials only disable that platform."""
from __future__ import annotations

import logging

from ..config import platform_caption_cfg
from .base import Publisher, PublishError

log = logging.getLogger(__name__)

PLATFORMS = ("twitter", "youtube", "instagram", "facebook", "tiktok")


def build(platform: str, cfg: dict) -> Publisher:
    ccfg = platform_caption_cfg(cfg, platform)
    if platform == "twitter":
        from .twitter import TwitterPublisher
        return TwitterPublisher()
    if platform == "youtube":
        from .youtube import YouTubePublisher
        return YouTubePublisher(ccfg)
    if platform == "instagram":
        from .instagram import InstagramPublisher
        return InstagramPublisher(cfg.get("instagram") or {})
    if platform == "facebook":
        from .facebook import FacebookPublisher
        return FacebookPublisher()
    if platform == "tiktok":
        from .tiktok import TikTokPublisher
        return TikTokPublisher(ccfg)
    raise ValueError(f"unknown platform {platform!r}")


class DryRunPublisher(Publisher):
    def __init__(self, name: str):
        self.name = name
        self.accepts = ("image", "video") if name == "twitter" else ("video",)

    def publish(self, path, kind, text, post):
        from ..models import PublishResult
        log.info("[dry-run] %s <- %s (%s)\n%s", self.name, path, kind, text)
        return PublishResult(f"dry-{post.id}", None)


__all__ = ["PLATFORMS", "build", "DryRunPublisher", "Publisher", "PublishError"]
