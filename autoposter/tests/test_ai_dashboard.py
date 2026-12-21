import base64
import json
import time
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from autoposter import captions
from autoposter.ai import Captioner, SCHEMA
from autoposter.config import DEFAULTS, _merge, platform_caption_cfg
from autoposter.db import Store
from autoposter.models import Post, PublishResult
from autoposter.scheduler import Engine, platform_due

AI_OUT = {
    "skip": False, "skip_reason": "",
    "twitter": "me pretending the bug was a feature all along",
    "youtube_title": "The bug was a feature the whole time",
    "youtube_description": "Every developer, eventually.",
    "instagram": "Tag the dev who does this 👇", "tiktok": "it's a feature now",
    "facebook": "We've all been there.", "hashtags": ["programmerhumor", "#coding"],
}


def make_post(i="p1", **kw):
    base = dict(id=i, subreddit="ProgrammerHumor", title="works on my machine", author="dev42",
                permalink=f"/r/ProgrammerHumor/comments/{i}/x/", url="https://i.redd.it/x.png",
                media_type="image", score=4000, created_utc=time.time() - 600)
    base.update(kw)
    return Post(**base)


class FakeMessages:
    def __init__(self, payload=None, stop_reason="end_turn"):
        self.payload, self.stop_reason, self.calls = payload, stop_reason, []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        content = [SimpleNamespace(type="text", text=json.dumps(self.payload))] if self.payload else []
        details = SimpleNamespace(category="general_harms") if self.stop_reason == "refusal" else None
        return SimpleNamespace(stop_reason=self.stop_reason, content=content, stop_details=details)


def fake_client(**kw):
    msgs = FakeMessages(**kw)
    return SimpleNamespace(beta=SimpleNamespace(messages=msgs)), msgs


def test_captioner_request_and_parse(tmp_path):
    img = tmp_path / "a.png"
    img.write_bytes(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="))
    client, msgs = fake_client(payload=AI_OUT)
    out = Captioner({"model": "claude-opus-5-5", "effort": "low", "vision": True}, client=client).generate(make_post(), str(img))
    assert out["twitter"] == AI_OUT["twitter"]
    assert out["hashtags"] == ["#programmerhumor", "#coding"]
    call = msgs.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["output_config"]["format"]["schema"] is SCHEMA
    assert call["fallbacks"] == "default" and call["betas"] == ["server-side-fallback-2026-07-01"]
    blocks = call["messages"][0]["content"]
    assert blocks[0]["type"] == "image" and blocks[0]["source"]["media_type"] == "image/png"
    assert "works on my machine" in blocks[-1]["text"]


def test_captioner_refusal_means_skip():
    client, _ = fake_client(stop_reason="refusal")
    out = Captioner({}, client=client).generate(make_post(), None)
    assert out["skip"] is True and "general_harms" in out["skip_reason"]


def test_ai_text_keeps_credit():
    cfg = _merge(DEFAULTS, {"captions": {"template": "{title}\n\nvia u/{author}", "hashtags": ["#memes"]}})
    post = make_post()
    tw = captions.for_platform("twitter", post, platform_caption_cfg(cfg, "twitter"), AI_OUT)["caption"]
    assert tw.startswith(AI_OUT["twitter"]) and "via u/dev42" in tw
    assert "#programmerhumor" in tw and "#memes" in tw
    yt = captions.for_platform("youtube", post, platform_caption_cfg(cfg, "youtube"), AI_OUT)
    assert yt["title"] == AI_OUT["youtube_title"] + " #shorts"
    assert yt["description"].startswith("Every developer") and "via u/dev42" in yt["description"]
    fb = captions.for_platform("facebook", post, platform_caption_cfg(cfg, "facebook"), AI_OUT)["caption"]
    assert fb.startswith("We've all been there.")


class FakePub:
    def __init__(self, name):
        self.name, self.accepts, self.calls = name, ("image", "video"), []

    def publish(self, path, kind, text, post):
        self.calls.append(text)
        return PublishResult("1", "https://example/1")


def test_engine_ai_skip_and_cache(tmp_path):
    cfg = _merge(DEFAULTS, {"ai": {"enabled": True}, "media": {"workdir": str(tmp_path)}})
    store = Store(":memory:")
    store.add_post(make_post("bad", score=900))
    store.add_post(make_post("good", score=100))
    verdicts = {"bad": {"skip": True, "skip_reason": "personal info"}, "good": AI_OUT}
    calls = []

    class FakeCaptioner:
        def generate(self, post, path):
            calls.append(post.id)
            return verdicts[post.id]

    pub = FakePub("twitter")
    eng = Engine(cfg, store, publishers={"twitter": pub}, captioner=FakeCaptioner(),
                 downloader=lambda post, wd: str(tmp_path / "x.png"))
    (tmp_path / "x.png").write_bytes(b"\x89PNG")
    assert eng.post_next("twitter") is True
    assert pub.calls[0]["caption"].startswith(AI_OUT["twitter"])
    assert store.get_post("bad") and store.next_candidates("youtube", 3, 48)[0].id == "good"  # bad is skipped
    eng.ai_for(store.get_post("good"), "x")  # cached: no second call
    assert calls == ["bad", "good"]


def test_pause_blocks_schedule():
    store = Store(":memory:")
    pcfg = {"enabled": True, "max_per_day": 3, "min_gap_minutes": 0}
    assert platform_due(store, "facebook", pcfg)[0]
    store.set_setting("paused:facebook", "1")
    assert platform_due(store, "facebook", pcfg) == (False, "paused")
    store.set_setting("paused:facebook", "0")
    store.set_setting("paused:all", "1")
    assert platform_due(store, "facebook", pcfg) == (False, "paused")


# ---------------- dashboard ----------------

@pytest.fixture
def dashboard(tmp_path, monkeypatch):
    from autoposter import dashboard as dash

    monkeypatch.setenv("DASHBOARD_PASSWORD", "s3cret")
    cfg = _merge(DEFAULTS, {"database": str(tmp_path / "db.sqlite"), "media": {"workdir": str(tmp_path / "m")},
                            "schedule": {"platforms": {"twitter": {"enabled": True, "max_per_day": 5}}}})
    store = Store(cfg["database"])
    store.add_post(make_post("q1", title='<img src=x onerror=alert(1)> lol'))
    server = dash.serve(cfg, "127.0.0.1", 0, block=False)
    yield f"http://127.0.0.1:{server.server_address[1]}", store
    server.shutdown()


def call(url, path, body=None, auth=True, ctype="application/json"):
    req = urllib.request.Request(url + path, data=None if body is None else json.dumps(body).encode(),
                                 method="GET" if body is None else "POST")
    if body is not None:
        req.add_header("Content-Type", ctype)
    if auth:
        req.add_header("Authorization", "Basic " + base64.b64encode(b"admin:s3cret").decode())
    try:
        with urllib.request.urlopen(req) as res:
            return res.status, res.read()
    except urllib.error.HTTPError as err:
        return err.code, err.read()


def test_dashboard_auth_and_state(dashboard):
    url, _ = dashboard
    assert call(url, "/api/state", auth=False)[0] == 401
    code, body = call(url, "/api/state")
    state = json.loads(body)
    assert code == 200 and state["queue"][0]["id"] == "q1"
    assert {p["name"] for p in state["platforms"]} >= {"twitter", "facebook", "tiktok"}
    code, page = call(url, "/")
    assert code == 200 and b"textContent" in page and b"innerHTML" not in page.replace(b"never innerHTML", b"")


def test_dashboard_actions(dashboard):
    url, store = dashboard
    assert call(url, "/api/pause", {"platform": "twitter", "paused": True})[0] == 200
    assert store.is_paused("twitter")
    assert call(url, "/api/pause", {"platform": "myspace", "paused": True})[0] == 400
    assert call(url, "/api/skip", {"post_id": "q1"})[0] == 200
    assert store.get_post("q1") and store.queue()[:1] == []
    # form posts (CSRF vector) are rejected
    assert call(url, "/api/skip", {"post_id": "q1"}, ctype="application/x-www-form-urlencoded")[0] == 415
    assert call(url, "/api/post", {"post_id": "nope", "platform": "twitter"})[0] == 400


def test_dashboard_refuses_public_bind_without_password(monkeypatch):
    from autoposter.dashboard import serve
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    with pytest.raises(RuntimeError):
        serve(DEFAULTS, "0.0.0.0", 0, block=False)
