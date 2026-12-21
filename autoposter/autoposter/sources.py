"""Builds the content sources listed in `sources:` (discord, inbox, bluesky, reddit) as one source."""
from __future__ import annotations

import logging
from pathlib import Path

from .models import Post

log = logging.getLogger(__name__)

KNOWN = ("discord", "inbox", "bluesky", "reddit")


def library_dir(cfg: dict) -> str:
    """Where submission files live until posted (inside media.workdir, never auto-expired)."""
    return str(Path(cfg["media"]["workdir"]) / "library")


class MultiSource:
    """Asks every source in turn; one failing source never stops the others."""

    def __init__(self, sources: list):
        self.sources = sources

    def fetch(self) -> list[Post]:
        out: list[Post] = []
        for src in self.sources:
            try:
                out.extend(src.fetch())
            except Exception as exc:
                log.error("%s source failed: %s", getattr(src, "name", type(src).__name__), exc)
        return out

    def get(self, name: str):
        return next((s for s in self.sources if getattr(s, "name", "") == name), None)


def build_sources(cfg: dict, store, only: list[str] | None = None) -> MultiSource:
    names = only or [str(n).lower() for n in cfg.get("sources") or []]
    max_video = cfg["reddit"].get("max_video_seconds", 90)
    built = []
    for name in names:
        try:
            if name == "discord":
                from .discord_source import DiscordSource
                built.append(DiscordSource(cfg.get("discord") or {}, store, library_dir(cfg), max_video))
            elif name == "inbox":
                from .inbox_source import InboxSource
                built.append(InboxSource(cfg.get("inbox") or {}, store, library_dir(cfg), max_video))
            elif name == "bluesky":
                from .bluesky_source import BlueskySource
                built.append(BlueskySource(cfg.get("bluesky") or {}))
            elif name == "reddit":
                from .reddit_source import RedditSource
                src = RedditSource(cfg["reddit"])
                src.name = "reddit"
                built.append(src)
            else:
                log.error("Unknown source %r (use: %s)", name, ", ".join(KNOWN))
        except Exception as exc:  # e.g. missing credentials: the other sources keep working
            log.error("%s source disabled: %s", name, exc)
    return MultiSource(built)
