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
    #: where the post came from: reddit | discord | inbox
    source: str = "reddit"
    #: ready-made credit line for non-Reddit posts ("🎨 art by ...", "💌 sent in by ...")
    credit: str = ""
    #: public link to the creator / original (artist page); empty when there is none
    source_url: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def full_permalink(self) -> str:
        if self.source != "reddit":
            return self.source_url
        if self.permalink.startswith("http"):
            return self.permalink
        return "https://www.reddit.com" + self.permalink

    @property
    def credit_line(self) -> str:
        if self.credit:
            return self.credit
        return f"u/{self.author} on r/{self.subreddit}"


@dataclass
class PublishResult:
    remote_id: str
    url: str | None = None
