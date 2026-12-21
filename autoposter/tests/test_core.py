import time
from datetime import datetime
from types import SimpleNamespace

import pytest

from autoposter import captions
from autoposter.config import DEFAULTS, _merge, platform_caption_cfg
from autoposter.db import Store
from autoposter.models import Post
from autoposter.publishers.tiktok import chunk_plan
from autoposter.reddit_source import classify, passes_filters
from autoposter.scheduler import in_quiet_hours, platform_due


def make_post(i="abc", **kw):
    base = dict(id=i, subreddit="memes", title="When the code works first try", author="someone",
                permalink=f"/r/memes/comments/{i}/x/", url="https://i.redd.it/x.jpg", media_type="image",
                score=5000, created_utc=time.time() - 3600)
    base.update(kw)
    return Post(**base)


def sub(**kw):
    base = dict(id="s1", url="https://i.redd.it/a.png", is_video=False, media=None, stickied=False,
                over_18=False, spoiler=False, score=5000, upvote_ratio=0.95, created_utc=time.time() - 600,
                author="poster", title="funny", subreddit="memes", permalink="/r/memes/s1", removed_by_category=None)
    base.update(kw)
    return SimpleNamespace(**base)


RCFG = DEFAULTS["reddit"] | {"min_score": 1000, "blocked_keywords": ["politics"]}


def test_classify():
    assert classify(sub()) == ("image", None)
    assert classify(sub(url="https://i.imgur.com/a.gifv")) == ("gif", None)
    assert classify(sub(url="https://youtube.com/watch?v=1")) == (None, None)
    v = sub(is_video=True, url="https://v.redd.it/xyz", media={"reddit_video": {"duration": 30}})
    assert classify(v) == ("video", 30)


def test_filters():
    assert passes_filters(sub(), "image", None, RCFG)
    assert not passes_filters(sub(score=10), "image", None, RCFG)
    assert not passes_filters(sub(over_18=True), "image", None, RCFG)
    assert not passes_filters(sub(title="Politics meme"), "image", None, RCFG)
    assert not passes_filters(sub(author="AutoModerator"), "image", None, RCFG)
    assert not passes_filters(sub(created_utc=time.time() - 9 * 86400), "image", None, RCFG)
    assert not passes_filters(sub(), "video", 600, RCFG)


def test_caption_keeps_credit_when_truncating():
    post = make_post(title="x" * 400)
    text = captions.render("{title}\n\nvia u/{author} on r/{subreddit}", post, ["#memes"], 280)
    assert len(text) <= 280
    assert "via u/someone on r/memes" in text and text.endswith("#memes")


def test_platform_texts():
    cfg = _merge(DEFAULTS, {"captions": {"hashtags": ["#a"], "platforms": {"youtube": {"title_template": "{title} #shorts"}}}})
    yt = captions.for_platform("youtube", make_post(), platform_caption_cfg(cfg, "youtube"))
    assert yt["title"].endswith("#shorts") and len(yt["title"]) <= 100
    assert "reddit.com/r/memes" in yt["description"]
    tw = captions.for_platform("twitter", make_post(), platform_caption_cfg(cfg, "twitter"))
    assert "#a" in tw["caption"]


def test_store_queue_and_quota():
    s = Store(":memory:")
    assert s.add_post(make_post("a", score=10))
    assert s.add_post(make_post("b", score=99))
    assert not s.add_post(make_post("a", score=11))
    assert [p.id for p in s.next_candidates("twitter", 3, 48)] == ["b", "a"]
    s.record("b", "twitter", ok=True, remote_id="1")
    assert [p.id for p in s.next_candidates("twitter", 3, 48)] == ["a"]
    assert [p.id for p in s.next_candidates("youtube", 3, 48)] == ["b", "a"]
    for _ in range(3):
        s.record("a", "twitter", ok=False, error="boom")
    assert s.next_candidates("twitter", 3, 48) == []
    pcfg = {"enabled": True, "max_per_day": 5, "min_gap_minutes": 60}
    assert platform_due(s, "twitter", pcfg)[0] is False  # posted just now -> gap not elapsed
    assert platform_due(s, "twitter", pcfg, now=time.time() + 3700)[0] is True
    assert platform_due(s, "twitter", {**pcfg, "max_per_day": 1}, now=time.time() + 3700)[0] is False


def test_quiet_hours_wraps_midnight():
    cfg = {"quiet_hours": [23, 6]}
    assert in_quiet_hours(cfg, datetime(2026, 1, 1, 2))
    assert not in_quiet_hours(cfg, datetime(2026, 1, 1, 12))
    assert in_quiet_hours({"quiet_hours": [2, 7]}, datetime(2026, 1, 1, 3))
    assert not in_quiet_hours({"quiet_hours": []}, datetime(2026, 1, 1, 3))


@pytest.mark.parametrize("size,expect", [
    (3 * 2**20, (3 * 2**20, 1)),
    (25 * 2**20, (10 * 2**20, 2)),
    (30 * 2**20, (10 * 2**20, 3)),
])
def test_tiktok_chunks(size, expect):
    assert chunk_plan(size) == expect
