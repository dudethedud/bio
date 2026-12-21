import shutil
import subprocess
import json
import time
from types import SimpleNamespace

import pytest

from autoposter import captions
from autoposter.config import DEFAULTS, _merge, load_config, platform_caption_cfg
from autoposter.db import Store
from autoposter.discord_source import DiscordSource
from autoposter.inbox_source import InboxSource
from autoposter.models import Post, PublishResult
from autoposter.publishers import tiktok as tt
from autoposter.publishers.base import Publisher
from autoposter.publishers.instagram import InstagramPublisher
from autoposter.reddit_source import passes_filters
from autoposter.scheduler import Engine
from autoposter.submissions import parse_submission_text, submission_post

STAFF_ROLE, MEMBER_ROLE = "900", "100"


# ---- credit parsing ----
@pytest.mark.parametrize("text,expect", [
    ("when the code works\nartist: @fluffcat", ("when the code works", "@fluffcat", "")),
    ("art by Pastel Paws https://x.com/pastelpaws", ("", "Pastel Paws", "https://x.com/pastelpaws")),
    ("🎨 bunbun\nlol", ("lol", "bunbun", "")),
    ("credit - someone_else", ("", "someone_else", "")),
    ("just a meme i found", ("just a meme i found", "", "")),
    ("artist: https://bsky.app/profile/foo", ("", "", "https://bsky.app/profile/foo")),
    ("", ("", "", "")),
])
def test_parse_submission_text(text, expect):
    assert parse_submission_text(text) == expect


# ---- Discord ----
class FakeAPI:
    def __init__(self, messages, reactors, roles):
        self.msgs, self.reactors_by, self.roles, self.reacted = messages, reactors, roles, []

    def messages(self, channel_id, limit):
        return self.msgs

    def reactors(self, channel_id, message_id, emoji):
        return self.reactors_by.get((message_id, emoji), [])

    def member_roles(self, guild_id, user_id):
        return self.roles.get(user_id, set())

    def react(self, channel_id, message_id, emoji):
        self.reacted.append((message_id, emoji))


def msg(mid, content="", files=("meme.png",), reactions=("✅",), author=None, minutes_ago=5):
    ts = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - minutes_ago * 60))
    return {
        "id": mid, "content": content, "timestamp": ts,
        "author": author or {"id": "1", "username": "pip", "global_name": "Pip"},
        "attachments": [{"id": f"a{i}", "filename": f, "url": f"https://cdn.example/{f}", "size": 1000,
                         "content_type": "video/mp4" if f.endswith(".mp4") else "image/png"}
                        for i, f in enumerate(files)],
        "reactions": [{"emoji": {"name": e}, "count": 1} for e in reactions],
        "mentions": [{"id": "55", "username": "artsy", "global_name": "Artsy Fox"}],
    }


STAFF = {"id": "7", "username": "mod"}
MEMBER = {"id": "8", "username": "rando"}


def discord_source(tmp_path, store, messages, reactors):
    api = FakeAPI(messages, reactors, {"7": {STAFF_ROLE}, "8": {MEMBER_ROLE}})
    cfg = DEFAULTS["discord"] | {"guild_id": "g", "channel_id": "c", "staff_role_ids": [STAFF_ROLE]}

    def fake_download(url, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"x")
    return DiscordSource(cfg, store, str(tmp_path / "lib"), api=api, downloader=fake_download), api


def test_discord_staff_approval_and_credit(tmp_path):
    store = Store(":memory:")
    messages = [
        msg("m1", "mood\nartist: <@55>"),                       # staff ✅, artist named by mention
        msg("m2", "lol", reactions=("✅",)),                       # only a member's ✅
        msg("m3", "two files", files=("a.png", "b.mp4")),        # staff ✅, credited to submitter
        msg("m4", "no media", files=()),
        msg("m5", "", reactions=("✅", "❌")),                     # staff ❌ beats ✅
        msg("m6", "", author={"id": "9", "username": "botty", "bot": True}),
    ]
    reactors = {("m1", "✅"): [STAFF], ("m2", "✅"): [MEMBER], ("m3", "✅"): [MEMBER, STAFF],
                ("m5", "✅"): [STAFF], ("m5", "❌"): [STAFF], ("m6", "✅"): [STAFF]}
    src, api = discord_source(tmp_path, store, messages, reactors)
    posts = src.fetch()
    assert [p.id for p in posts] == ["dc-m1-0", "dc-m3-0", "dc-m3-1"]
    p1 = posts[0]
    assert p1.credit == "🎨 art by @Artsy Fox" and p1.title == "mood" and p1.source == "discord"
    assert posts[1].credit == "💌 sent in by Pip" and posts[2].media_type == "video"
    assert all((tmp_path / "lib" / (p.id + ext)).exists() for p, ext in zip(posts, [".png", ".png", ".mp4"]))
    assert ("m1", "📥") in api.reacted

    for p in posts:
        store.add_post(p)
    assert src.fetch() == []  # already queued: nothing downloaded again

    # staff ❌ afterwards takes it back out
    messages[0]["reactions"].append({"emoji": {"name": "❌"}, "count": 1})
    reactors[("m1", "❌")] = [STAFF]
    rejected = src.fetch()
    assert [(p.id, p.extra.get("reject")) for p in rejected] == [("dc-m1-0", True)]


def test_discord_needs_config(monkeypatch):
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "x")
    with pytest.raises(RuntimeError, match="staff_role_ids"):
        DiscordSource(DEFAULTS["discord"] | {"guild_id": "g", "channel_id": "c"}, Store(":memory:"), "lib")


# ---- inbox ----
def test_inbox_requires_credit_and_moves_files(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    (inbox / "a.png").write_bytes(b"one")
    (inbox / "a.txt").write_text("silly cat\nartist: Mochi\nhttps://mochi.art", encoding="utf-8")
    (inbox / "b.jpg").write_bytes(b"two")          # no credit: waits
    (inbox / "notes.pdf").write_bytes(b"ignored")
    store = Store(":memory:")
    src = InboxSource({"path": str(inbox), "credit_template": "🎨 art by {artist}"}, store, str(tmp_path / "lib"))
    posts = src.fetch()
    assert len(posts) == 1
    p = posts[0]
    assert p.credit == "🎨 art by Mochi" and p.title == "silly cat" and p.source_url == "https://mochi.art"
    assert not (inbox / "a.png").exists() and not (inbox / "a.txt").exists()
    assert (inbox / "b.jpg").exists() and p.local_path.startswith(str(tmp_path / "lib"))
    store.add_post(p)
    # same file dropped again: recognised and removed
    (inbox / "again.png").write_bytes(b"one")
    (inbox / "again.txt").write_text("artist: Mochi", encoding="utf-8")
    assert src.fetch() == [] and not (inbox / "again.png").exists()


# ---- captions ----
def test_server_placeholder_and_credit_per_platform():
    cfg = load_config("config.example.yaml")
    post = submission_post(id="dc-1-0", source="discord", title="me when the server boosts",
                           author="Pip", media_type="image", local_path="x.png",
                           credit="🎨 art by Mochi", source_url="https://mochi.art")
    tw = captions.for_platform("twitter", post, platform_caption_cfg(cfg, "twitter"))["caption"]
    ig = captions.for_platform("instagram", post, platform_caption_cfg(cfg, "instagram"))["caption"]
    tk = captions.for_platform("tiktok", post, platform_caption_cfg(cfg, "tiktok"))["caption"]
    yt = captions.for_platform("youtube", post, platform_caption_cfg(cfg, "youtube"))
    fb = captions.for_platform("facebook", post, platform_caption_cfg(cfg, "facebook"))["caption"]
    for text in (tw, ig, tk, yt["description"], fb):
        assert "🎨 art by Mochi" in text and "{" not in text
    assert "discord.gg/femboii" in tw and "discord.gg/femboii" in fb and "discord.gg/femboii" in yt["description"]
    assert "server link in bio" in ig and "server link in bio" in tk
    assert "discord.gg" not in ig and "discord.gg" not in tk
    assert "Source: https://mochi.art" in yt["description"] and len(tw) <= 280


def test_empty_title_has_no_gap_and_youtube_fallback():
    cfg = load_config("config.example.yaml")
    post = submission_post(id="i1", source="inbox", title="", author="Mochi", media_type="image",
                           local_path="x.png", credit="🎨 art by Mochi")
    lines = cfg["captions"]["fallback_lines"]
    tw = captions.for_platform("twitter", post, platform_caption_cfg(cfg, "twitter"))["caption"]
    first, _, rest = tw.partition("\n\n")
    assert first in lines and rest.startswith("🎨 art by Mochi")
    yt = captions.for_platform("youtube", post, platform_caption_cfg(cfg, "youtube"))
    assert yt["title"] == first + " #shorts" and "Source:" not in yt["description"]
    cfg["captions"]["fallback_lines"] = []
    tw = captions.for_platform("twitter", post, platform_caption_cfg(cfg, "twitter"))["caption"]
    assert tw.startswith("🎨 art by Mochi")   # no lines: credit first, no empty gap
    yt = captions.for_platform("youtube", post, platform_caption_cfg(cfg, "youtube"))
    assert yt["title"] == "fresh from the soft hearts discord #shorts"


def test_reddit_credit_unchanged():
    post = Post("r1", "furry_irl", "lol", "fluff", "/r/furry_irl/comments/r1/x/", "https://i.redd.it/a.png",
                "image", 500, time.time())
    assert post.credit_line == "u/fluff on r/furry_irl"
    assert post.full_permalink.startswith("https://www.reddit.com/r/furry_irl")


def test_blocked_flairs_whole_words():
    rcfg = DEFAULTS["reddit"] | {"min_score": 1, "blocked_flairs": ["selfie", "irl", "me"]}
    base = dict(url="https://i.redd.it/a.png", stickied=False, over_18=False, spoiler=False, score=10,
                upvote_ratio=1, created_utc=time.time(), author="a", title="t", removed_by_category=None)
    ok = lambda flair: passes_filters(SimpleNamespace(**base, link_flair_text=flair), "image", None, rcfg)
    assert ok(None) and ok("Meme") and ok("Girl art")
    assert not ok("Selfie") and not ok("IRL") and not ok("me")


# ---- queue + engine ----
def test_submissions_skip_age_limit_and_go_first():
    s = Store(":memory:")
    s.add_post(Post("r1", "furry", "t", "a", "/r/x", "u", "image", 50_000, time.time() - 600))
    s.add_post(submission_post(id="dc-old", source="discord", title="", author="p", media_type="image",
                               local_path="x", credit="c", queued_at=time.time() - 30 * 86400))
    s.add_post(submission_post(id="dc-new", source="discord", title="", author="p", media_type="image",
                               local_path="y", credit="c"))
    assert [p.id for p in s.next_candidates("twitter", 3, 48)] == ["dc-old", "dc-new", "r1"]
    got = s.get_post("dc-old")
    assert got.source == "discord" and got.credit == "c" and got.local_path == "x"


class Recorder(Publisher):
    accepts = ("image", "video")

    def __init__(self):
        self.calls = []

    def publish(self, path, kind, text, post):
        self.calls.append(text)
        return PublishResult("1")


def test_no_posting_without_screening(tmp_path):
    img = tmp_path / "a.png"
    img.write_bytes(b"x")
    cfg = _merge(DEFAULTS, {"ai": {"enabled": True}, "media": {"workdir": str(tmp_path)}})
    store = Store(":memory:")
    post = submission_post(id="i1", source="inbox", title="", author="m", media_type="image",
                           local_path=str(img), credit="c")
    store.add_post(post)
    pub = Recorder()
    failing = SimpleNamespace(generate=lambda post, src: None)   # Claude unreachable
    eng = Engine(cfg, store, publishers={"twitter": pub}, captioner=failing)
    assert eng.post_to("twitter", post) == "fail" and pub.calls == []
    assert store.publications_for("i1") == []      # not counted as an attempt
    skip = SimpleNamespace(generate=lambda post, src: {"skip": True, "skip_reason": "selfie"})
    eng = Engine(cfg, store, publishers={"twitter": pub}, captioner=skip)
    assert eng.post_to("twitter", post) == "skip" and store.get_post("i1") and pub.calls == []


def test_harvest_applies_rejects_and_cleanup_removes_finished_files(tmp_path):
    f = tmp_path / "lib" / "dc-1-0.png"
    f.parent.mkdir()
    f.write_bytes(b"x")
    cfg = _merge(DEFAULTS, {"media": {"workdir": str(tmp_path)}, "schedule": {"platforms": {
        "twitter": {"enabled": True}}}})
    store = Store(":memory:")
    store.add_post(submission_post(id="dc-1-0", source="discord", title="", author="p", media_type="image",
                                   local_path=str(f), credit="c"))
    store.record("dc-1-0", "twitter", ok=True)
    eng = Engine(cfg, store)
    eng.cleanup()
    assert not f.exists() and store.get_post("dc-1-0").local_path is None

    store.add_post(submission_post(id="dc-2-0", source="discord", title="", author="p", media_type="image",
                                   local_path="z", credit="c"))
    eng.source = SimpleNamespace(fetch=lambda: [Post("dc-2-0", "discord", "", "", "", "", "image", 0, 0,
                                                      source="discord", extra={"reject": True})])
    eng.harvest()
    assert [r["id"] for r in store.queue()] == ["dc-1-0"]  # dc-2-0 is skipped now


# ---- TikTok drafts ----
class Resp:
    def __init__(self, data, code=200):
        self.status_code, self._data, self.content, self.text = code, data, b"1", json.dumps(data)

    def json(self):
        return self._data


def test_tiktok_drafts_upload(tmp_path, monkeypatch):
    monkeypatch.setenv("TIKTOK_CLIENT_KEY", "k")
    monkeypatch.setenv("TIKTOK_CLIENT_SECRET", "s")
    monkeypatch.setenv("TIKTOK_TOKEN_FILE", str(tmp_path / "t.json"))
    (tmp_path / "t.json").write_text(json.dumps({"access_token": "A", "refresh_token": "R",
                                                 "expires_at": time.time() + 9999}))
    video = tmp_path / "v.mp4"
    video.write_bytes(b"0" * 1000)
    calls = []

    def fake_post(url, json=None, data=None, headers=None, timeout=None):
        calls.append((url, json))
        if url.endswith("/inbox/video/init/"):
            return Resp({"data": {"publish_id": "P1", "upload_url": "https://up"}, "error": {"code": "ok"}})
        if url.endswith("/status/fetch/"):
            return Resp({"data": {"status": "SEND_TO_USER_INBOX"}, "error": {"code": "ok"}})
        raise AssertionError(url)
    monkeypatch.setattr(tt.requests, "post", fake_post)
    monkeypatch.setattr(tt.requests, "put", lambda *a, **k: Resp({}))
    pub = tt.TikTokPublisher({"mode": "drafts"})
    assert pub.drafts
    result = pub.publish(str(video), "video", {"caption": "hi"}, None)
    assert result.remote_id == "draft:P1"
    assert calls[0][1] == {"source_info": {"source": "FILE_UPLOAD", "video_size": 1000,
                                           "chunk_size": 1000, "total_chunk_count": 1}}
    assert not any("creator_info" in c[0] for c in calls)


def test_tiktok_auth_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("TIKTOK_CLIENT_KEY", "k")
    monkeypatch.setenv("TIKTOK_CLIENT_SECRET", "s")
    monkeypatch.setenv("TIKTOK_TOKEN_FILE", str(tmp_path / "t.json"))
    url = tt.authorize_url("k", tt.DEFAULT_REDIRECT, tt.SCOPES["drafts"], "st")
    assert "scope=user.info.basic%2Cvideo.upload" in url and "femboii.com%2Ftiktok%2Fcallback%2F" in url
    assert tt.extract_code("  abc123 ") == "abc123"
    assert tt.extract_code("https://femboii.com/tiktok/callback/?code=xy%2Az&state=1") == "xy*z"
    seen = {}

    def fake_post(url, data=None, headers=None, timeout=None):
        seen.update(data)
        return Resp({"access_token": "A", "refresh_token": "R", "expires_in": 86400,
                     "refresh_expires_in": 31536000, "open_id": "o", "scope": "user.info.basic,video.upload"})
    monkeypatch.setattr(tt.requests, "post", fake_post)
    path = tt.authorize("drafts", code="abc", open_browser=False)
    saved = json.loads(path.read_text())
    assert saved["refresh_token"] == "R" and seen["grant_type"] == "authorization_code"
    assert seen["redirect_uri"] == "https://femboii.com/tiktok/callback/"


# ---- Instagram token renewal ----
def test_instagram_token_renewal(tmp_path, monkeypatch):
    monkeypatch.setenv("IG_USER_ID", "1")
    monkeypatch.setenv("IG_ACCESS_TOKEN", "OLD")
    monkeypatch.setenv("IG_GRAPH_HOST", "graph.instagram.com")
    monkeypatch.setenv("IG_TOKEN_FILE", str(tmp_path / "ig.json"))
    from autoposter.publishers import instagram
    got = {}

    def fake_get(url, params=None, timeout=None):
        got.update(url=url, **params)
        return Resp({"access_token": "NEW", "token_type": "bearer", "expires_in": 5184000})
    monkeypatch.setattr(instagram.requests, "get", fake_get)
    pub = InstagramPublisher({"refresh_token_days": 7})
    pub.maintain()
    assert got["url"].endswith("/refresh_access_token") and got["access_token"] == "OLD"
    assert pub.token == "NEW"
    # restart: the saved token wins over .env; no refresh again until 7 days pass
    got.clear()
    pub2 = InstagramPublisher({"refresh_token_days": 7})
    pub2.maintain()
    assert pub2.token == "NEW" and got == {}
    # a new token pasted into .env replaces the saved one
    monkeypatch.setenv("IG_ACCESS_TOKEN", "PASTED")
    assert InstagramPublisher({}).token == "PASTED"


def test_dry_run_leaves_queue_untouched(tmp_path):
    from autoposter.publishers import DryRunPublisher
    img = tmp_path / "a.png"
    img.write_bytes(b"x")
    cfg = _merge(DEFAULTS, {"media": {"workdir": str(tmp_path)}})
    store = Store(":memory:")
    post = submission_post(id="i1", source="inbox", title="t", author="m", media_type="image",
                           local_path=str(img), credit="c")
    store.add_post(post)
    eng = Engine(cfg, store, dry_run=True, publishers={"twitter": DryRunPublisher("twitter")})
    assert eng.post_to("twitter", post) == "ok"
    assert store.publications_for("i1") == [] and [p.id for p in store.next_candidates("twitter", 3, 48)] == ["i1"]


# ---- Bluesky ----
from autoposter import bluesky_source as bs  # noqa: E402


def bsky_post(rkey, text="cute art", likes=200, handle="artist.bsky.social", labels=(), author_labels=(),
              embed="images", hours_ago=2, did="did:plc:abcdefghijkl"):
    emb = {"images": {"$type": "app.bsky.embed.images#view",
                      "images": [{"fullsize": f"https://cdn.bsky.app/img/{rkey}a.jpg"},
                                 {"fullsize": f"https://cdn.bsky.app/img/{rkey}b.jpg"}]},
           "video": {"$type": "app.bsky.embed.video#view", "playlist": f"https://video.bsky.app/{rkey}.m3u8"},
           "rwm": {"$type": "app.bsky.embed.recordWithMedia#view",
                   "media": {"$type": "app.bsky.embed.images#view", "images": [{"fullsize": "https://cdn/x.jpg"}]}},
           "link": {"$type": "app.bsky.embed.external#view", "external": {"uri": "https://x"}},
           None: None}[embed]
    created = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - hours_ago * 3600))
    return {"uri": f"at://{did}/app.bsky.feed.post/{rkey}", "cid": "c",
            "author": {"did": did, "handle": handle, "displayName": "Pastel Paws",
                       "labels": [{"val": v} for v in author_labels]},
            "record": {"text": text, "createdAt": created, "langs": ["en"]},
            "embed": emb, "likeCount": likes, "repostCount": 10, "labels": [{"val": v} for v in labels]}


class FakeBsky:
    def __init__(self, search=(), feeds=None, bios=None, can_search=True):
        self.search_posts, self.feeds, self.bios, self.can_search = list(search), feeds or {}, bios or {}, can_search
        self.searched = []

    def search(self, q, sort, limit, since):
        self.searched.append(q)
        return self.search_posts

    def author_posts(self, actor, limit):
        return self.feeds.get(actor, [])

    def profiles(self, dids):
        return {d: {"did": d, "description": self.bios.get(d, "")} for d in dids}


BCFG = DEFAULTS["bluesky"] | {"search": ["#furryart"], "min_likes": 50, "langs": ["en"],
                              "blocked_keywords": ["nsfw", "irl", "18+"]}


def test_bluesky_filters_and_credit():
    posts = [
        bsky_post("ok1", "my new piece! #furryart https://ko-fi.com/x"),
        bsky_post("vid", embed="video"),
        bsky_post("rwm", embed="rwm"),
        bsky_post("few", likes=3),
        bsky_post("lbl", labels=["sexual"]),
        bsky_post("self", labels=["nudity"]),
        bsky_post("adult", author_labels=["porn"], did="did:plc:zzzzzzzzzzzz"),
        bsky_post("old", hours_ago=200),
        bsky_post("nsfw", "nsfw version on my patreon"),
        bsky_post("girl", "girl power art"),          # "irl" must not match inside "girl"
        bsky_post("pls", "please don't repost my art"),
        bsky_post("link", embed="link"),
        bsky_post("dnr", did="did:plc:dnrdnrdnrdnr", handle="dnr.bsky.social"),
    ]
    api = FakeBsky(search=posts, bios={"did:plc:dnrdnrdnrdnr": "furry artist 🐾 | DNR / no reposts"})
    out = bs.BlueskySource(BCFG, api=api).fetch()
    ids = [p.id.split("-")[2] for p in out]
    assert ids == ["ok1", "vid", "rwm", "girl"]
    first = out[0]
    assert first.credit == "🎨 @artist.bsky.social on bluesky"
    assert first.title == "my new piece!" and first.source == "bluesky" and first.media_type == "image"
    assert first.source_url == "https://bsky.app/profile/artist.bsky.social/post/ok1"
    assert first.full_permalink == first.source_url and first.url.endswith("ok1a.jpg")
    assert out[1].media_type == "video" and out[1].url.endswith(".m3u8")


def test_bluesky_only_artists_and_no_login():
    feeds = {"mochi.bsky.social": [bsky_post("m1", likes=2, handle="mochi.bsky.social")]}
    api = FakeBsky(search=[bsky_post("s1")], feeds=feeds, can_search=False)
    out = bs.BlueskySource(BCFG | {"artists": ["@mochi.bsky.social"], "only_artists": True}, api=api).fetch()
    assert [p.id.split("-")[2] for p in out] == ["m1"] and api.searched == []  # artists skip min_likes
    with pytest.raises(RuntimeError, match="BLUESKY_HANDLE"):
        bs.BlueskySource(BCFG, api=FakeBsky(can_search=False))


def test_bluesky_posts_age_out_and_rank_by_likes():
    s = Store(":memory:")
    api = FakeBsky(search=[bsky_post("a", likes=100), bsky_post("b", likes=900)])
    for p in bs.BlueskySource(BCFG, api=api).fetch():
        s.add_post(p)
    s.add_post(submission_post(id="inbox-1", source="inbox", title="", author="m", media_type="image",
                               local_path="x", credit="c"))
    ids = [p.id for p in s.next_candidates("youtube", 3, 72)]
    assert ids[0] == "inbox-1" and ids[1].endswith("-b-0") and ids[2].endswith("-a-0")
    assert [p.id for p in s.next_candidates("youtube", 3, 1)] == ["inbox-1"]  # older than 1h: gone


def test_bluesky_captions(tmp_path):
    cfg = load_config("config.example.yaml")
    post = bs.BlueskySource(BCFG, api=FakeBsky(search=[bsky_post("ok1", "sleepy fox")])).fetch()[0]
    ig = captions.for_platform("instagram", post, platform_caption_cfg(cfg, "instagram"))["caption"]
    yt = captions.for_platform("youtube", post, platform_caption_cfg(cfg, "youtube"))
    assert "@artist.bsky.social" in ig and "server link in bio" in ig
    assert "Source: https://bsky.app/profile/artist.bsky.social/post/ok1" in yt["description"]
    assert "discord.gg/femboii" in yt["description"]


def test_bluesky_example_config_blocks():
    cfg = load_config("config.example.yaml")["bluesky"]
    src = bs.BlueskySource(cfg, api=FakeBsky())
    now = time.time()
    assert src.eligible(bsky_post("x", "sleepy girl fox"), now)
    for text in ("fursuit friday!", "YCH open", "selfie time", "18+ link in bio"):
        assert not src.eligible(bsky_post("x", text), now), text


def test_bluesky_credits_named_artist_not_reposter():
    posts = [bsky_post("rp", "I should have never installed Windows 11.\n\n🎨 @ankor.bsky.social", handle="psi.bsky.social"),
             bsky_post("own", "new art!\nart by @psi.bsky.social", handle="psi.bsky.social")]
    out = bs.BlueskySource(BCFG, api=FakeBsky(search=posts)).fetch()
    assert out[0].credit == "🎨 @ankor.bsky.social (via @psi.bsky.social on bluesky)"
    assert out[0].title == "I should have never installed Windows 11."
    assert out[1].credit == "🎨 @psi.bsky.social on bluesky"


# ---- free local screening + review ----
from autoposter.local_screen import LABELS, LocalScreener  # noqa: E402


def fake_models(nsfw=0.01, people=0.05, sexual=0.02):
    def nsfw_model(im):
        return [{"label": "nsfw", "score": nsfw}, {"label": "normal", "score": 1 - nsfw}]

    def clip_model(im, candidate_labels):
        assert set(candidate_labels) == set(LABELS)
        groups = {"real person": people, "sexual": sexual}
        out = []
        for lab in candidate_labels:
            g = LABELS[lab]
            n = sum(1 for v in LABELS.values() if v == g)
            share = groups.get(g, max(0.0, 1 - people - sexual) * n / sum(1 for v in LABELS.values() if v == "safe"))
            out.append({"label": lab, "score": share / n})
        return out
    return nsfw_model, clip_model


@pytest.fixture
def pic(tmp_path):
    from PIL import Image
    path = tmp_path / "p.png"
    Image.new("RGB", (64, 64), "pink").save(path)
    return str(path)


def lpost(media_type="image"):
    return submission_post(id="i1", source="inbox", title="", author="m", media_type=media_type,
                           local_path="x", credit="c")


@pytest.mark.parametrize("kw,skip,reason", [
    ({}, False, ""),
    ({"nsfw": 0.6}, True, "NSFW detector"),
    ({"people": 0.6}, True, "real person"),
    ({"sexual": 0.4}, True, "sexual"),
])
def test_local_screener_rules(pic, kw, skip, reason):
    nsfw, clip = fake_models(**kw)
    out = LocalScreener({}, nsfw=nsfw, clip=clip).generate(lpost(), pic)
    assert out["skip"] is skip and reason in out["skip_reason"]


def test_local_screener_people_rule_can_be_off(pic):
    nsfw, clip = fake_models(people=0.6)
    assert LocalScreener({"block_real_people": False}, nsfw=nsfw, clip=clip).generate(lpost(), pic)["skip"] is False


def test_local_screener_checks_video_frames(tmp_path):
    if not shutil.which("ffmpeg"):
        pytest.skip("ffmpeg not installed")
    vid = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10", "-t", "2",
                    "-pix_fmt", "yuv420p", str(vid)], check=True, capture_output=True)
    seen = []
    nsfw, clip = fake_models()

    def counting_nsfw(im):
        seen.append(im.size)
        return nsfw(im)
    out = LocalScreener({"video_frames": 4}, nsfw=counting_nsfw, clip=clip).generate(lpost("video"), str(vid))
    assert out == {"skip": False, "skip_reason": ""} and len(seen) == 4
    bad = LocalScreener({}, nsfw=fake_models(nsfw=0.9)[0], clip=clip).generate(lpost("video"), str(vid))
    assert bad["skip"]


def test_unreadable_file_is_skipped_not_posted(tmp_path):
    junk = tmp_path / "junk.png"
    junk.write_bytes(b"not a picture")
    nsfw, clip = fake_models()
    assert LocalScreener({}, nsfw=nsfw, clip=clip).generate(lpost(), str(junk))["skip"] is True


def test_review_gate_and_prescreen(tmp_path, pic):
    cfg = _merge(DEFAULTS, {"review": {"required": True}, "ai": {"enabled": True, "provider": "local"},
                            "media": {"workdir": str(tmp_path)}})
    store = Store(":memory:")
    found = [Post(f"bsky-x-{n}-0", "bluesky", "art", "a.bsky.social", "u", "u", "image", 100 + i, time.time(),
                  source="bluesky", credit="🎨 @a", source_url="https://bsky.app/x")
             for i, n in enumerate(["ok", "bad"])]
    nsfw_ok, clip = fake_models()
    nsfw_bad = fake_models(nsfw=0.9)[0]
    screener = LocalScreener({}, nsfw=lambda im: (nsfw_bad if state["bad"] else nsfw_ok)(im), clip=clip)
    state = {"bad": False}

    class Screen:
        def generate(self, post, path):
            state["bad"] = "bad" in post.id
            return screener.generate(post, path)
    eng = Engine(cfg, store, source=SimpleNamespace(fetch=lambda: found), captioner=Screen(),
                 downloader=lambda post, workdir: pic)
    eng.harvest()
    assert store.get_post("bsky-x-bad-0") and [p.id for p in store.awaiting_review()] == ["bsky-x-ok-0"]
    assert store.next_candidates("youtube", 3, 72, require_approval=True) == []      # waits for your OK
    store.set_approved("bsky-x-ok-0")
    assert [p.id for p in store.next_candidates("youtube", 3, 72, require_approval=True)] == ["bsky-x-ok-0"]
    store.add_post(lpost())   # inbox files count as approved
    assert "i1" in [p.id for p in store.next_candidates("youtube", 3, 72, require_approval=True)]


def test_local_provider_post_uses_templates_and_fallback_lines(tmp_path, pic):
    cfg = _merge(DEFAULTS, {"ai": {"enabled": True, "provider": "local"}, "media": {"workdir": str(tmp_path)},
                            "captions": {"fallback_lines": ["art of the day 💗"]}})
    store = Store(":memory:")
    post = submission_post(id="i1", source="inbox", title="", author="m", media_type="image",
                           local_path=pic, credit="🎨 @mochi")
    store.add_post(post)
    nsfw, clip = fake_models()
    pub = Recorder()
    eng = Engine(cfg, store, publishers={"twitter": pub}, captioner=LocalScreener({}, nsfw=nsfw, clip=clip))
    assert eng.post_to("twitter", post) == "ok"
    assert pub.calls[0]["caption"].startswith("art of the day 💗\n\n🎨 @mochi")


def test_preprocess_follows_hf_configs():
    np = pytest.importorskip("numpy")
    from PIL import Image
    from autoposter.local_screen import preprocess
    im = Image.new("RGB", (400, 300), (255, 0, 0))
    clip_cfg = {"size": {"shortest_edge": 224}, "crop_size": {"height": 224, "width": 224}, "do_center_crop": True,
                "image_mean": [0.48145466, 0.4578275, 0.40821073], "image_std": [0.26862954, 0.26130258, 0.27577711]}
    out = preprocess(im, clip_cfg)
    assert out.shape == (1, 3, 224, 224) and out.dtype == np.float32
    assert abs(out[0, 0, 0, 0] - (1 - 0.48145466) / 0.26862954) < 0.02
    vit = preprocess(im, {"size": {"height": 224, "width": 224}, "do_center_crop": False})
    assert vit.shape == (1, 3, 224, 224) and abs(vit[0, 0, 5, 5] - 1.0) < 1e-3 and abs(vit[0, 1, 5, 5] + 1.0) < 1e-3
