from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class Post:
    id: str
    subreddit: str
    title: str
    author: str
    permalink: str
    url: str
    media_type: str  # image | gif | video
    score: int
    created_utc: float
    nsfw: bool = False
    duration: float | None = None
    local_path: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def full_permalink(self) -> str:
        if self.permalink.startswith("http"):
            return self.permalink
        return "https://www.reddit.com" + self.permalink


@dataclass
class PublishResult:
    remote_id: str
    url: str | None = None
