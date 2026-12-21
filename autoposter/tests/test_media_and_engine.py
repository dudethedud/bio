import shutil
import subprocess
import time

import pytest

from autoposter import media
from autoposter.config import DEFAULTS, _merge
from autoposter.db import Store
from autoposter.models import Post, PublishResult
from autoposter.publishers.base import Publisher
from autoposter.scheduler import Engine

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")


@pytest.fixture
def assets(tmp_path):
    img = tmp_path / "src.png"
    vid = tmp_path / "src.mp4"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=800x600", "-frames:v", "1", str(img)],
                   check=True, capture_output=True)
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=640x360:rate=25", "-t", "3",
                    "-pix_fmt", "yuv420p", str(vid)], check=True, capture_output=True)  # no audio track
    return img, vid


def test_image_to_vertical(assets, tmp_path):
    img, _ = assets
    out = media.make_vertical(str(img), str(tmp_path / "o.mp4"), kind="image", image_seconds=2)
    info = media.probe(out)
    assert (info["width"], info["height"]) == (1080, 1920)
    assert info["has_audio"] and 1.5 < info["duration"] < 2.5


def test_video_to_vertical_black(assets, tmp_path):
    _, vid = assets
    out = media.make_vertical(str(vid), str(tmp_path / "o.mp4"), kind="video", background="black",
                              width=720, height=1280)
    info = media.probe(out)
    assert (info["width"], info["height"]) == (720, 1280) and info["has_audio"]


def test_twitter_video_keeps_aspect(assets, tmp_path):
    _, vid = assets
    info = media.probe(media.make_twitter_video(str(vid), str(tmp_path / "t.mp4")))
    assert (info["width"], info["height"]) == (640, 360) and info["has_audio"]


class FakePublisher(Publisher):
    def __init__(self, name, accepts, fail=False):
        self.name, self.accepts, self.fail, self.calls = name, accepts, fail, []

    def publish(self, path, kind, text, post):
        if self.fail:
            raise RuntimeError("auth expired")
        self.calls.append((path, kind, text))
        return PublishResult(f"{self.name}-{post.id}", f"https://example/{post.id}")


class FakeSource:
    def __init__(self, posts):
        self.posts = posts

    def fetch(self):
        return self.posts


def test_engine_tick(assets, tmp_path):
    img, vid = assets
    cfg = _merge(DEFAULTS, {
        "media": {"workdir": str(tmp_path / "work"), "image_video_seconds": 1, "width": 360, "height": 640},
        "schedule": {"quiet_hours": [], "platforms": {
            "twitter": {"enabled": True, "max_per_day": 5, "min_gap_minutes": 0},
            "youtube": {"enabled": True, "max_per_day": 5, "min_gap_minutes": 0},
            "instagram": {"enabled": True, "max_per_day": 5, "min_gap_minutes": 0},
        }},
    })
    now = time.time()
    posts = [
        Post("img1", "memes", "an image meme", "alice", "/r/memes/img1", "https://i.redd.it/a.png", "image", 900, now),
        Post("vid1", "videos", "a video", "bob", "/r/videos/vid1", "https://v.redd.it/x", "video", 500, now),
    ]
    files = {"img1": str(img), "vid1": str(vid)}
    pubs = {"twitter": FakePublisher("twitter", ("image", "video")),
            "youtube": FakePublisher("youtube", ("video",)),
            "instagram": FakePublisher("instagram", ("video",), fail=True),
            "tiktok": None}
    eng = Engine(cfg, Store(":memory:"), FakeSource(posts), publishers=pubs,
                 downloader=lambda post, workdir: files[post.id])

    report = eng.tick()
    assert report["twitter"] == "posted" and report["youtube"] == "posted"
    assert report["instagram"] == "nothing posted" and report["tiktok"] == "disabled"
    # highest score first; twitter gets the raw image, youtube a vertical video
    assert pubs["twitter"].calls[0][1] == "image" and pubs["twitter"].calls[0][0] == str(img)
    yt_path, yt_kind, yt_text = pubs["youtube"].calls[0]
    assert yt_kind == "video" and yt_path.endswith("img1_vertical.mp4")
    assert "u/alice" in yt_text["description"]
    # instagram failure recorded once, not burned across the whole queue
    rows = [r for r in eng.store.recent_publications() if r["platform"] == "instagram"]
    assert len(rows) == 1 and rows[0]["status"] == "failed"

    eng.tick()
    assert [c[1] for c in pubs["twitter"].calls] == ["image", "video"]  # next post
