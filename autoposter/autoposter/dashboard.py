"""Local web dashboard: see the queue, pause platforms, skip posts, post now, retry failures.

Stdlib only (http.server). Binds to 127.0.0.1 by default; set DASHBOARD_PASSWORD to require a
login (mandatory when listening on any other address).
"""
from __future__ import annotations

import base64
import hmac
import itertools
import json
import logging
import mimetypes
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from . import captions
from .config import env, platform_caption_cfg
from .db import Store
from .publishers import PLATFORMS
from .scheduler import Engine, platform_due

log = logging.getLogger(__name__)
STATIC = Path(__file__).with_name("dashboard.html")


class Jobs:
    """Tiny in-memory background job tracker so slow uploads don't block HTTP requests."""

    def __init__(self):
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self.items: list[dict] = []

    def start(self, desc: str, fn) -> dict:
        job = {"id": next(self._ids), "desc": desc, "status": "running", "message": "", "started": time.time()}
        with self._lock:
            self.items.insert(0, job)
            del self.items[20:]

        def run():
            try:
                job["message"] = str(fn() or "")
                job["status"] = "done"
            except Exception as exc:  # surfaced in the UI
                log.exception("Job %s failed", desc)
                job["status"], job["message"] = "failed", str(exc)[:500]
        threading.Thread(target=run, daemon=True).start()
        return job


def build_state(cfg: dict, store: Store, jobs: Jobs) -> dict:
    now = time.time()
    platforms = []
    for name in PLATFORMS:
        pcfg = cfg["schedule"]["platforms"].get(name, {})
        _, why = platform_due(store, name, pcfg, now)
        platforms.append({
            "name": name,
            "enabled": bool(pcfg.get("enabled")),
            "paused": store.get_setting(f"paused:{name}") == "1",
            "posted_today": store.posted_since(name, now - 86400),
            "max_per_day": pcfg.get("max_per_day", 0),
            "status": why,
        })
    queue = []
    for row in store.queue(limit=60, include_skipped=True):
        pubs = {p["platform"]: {"status": p["status"], "url": p["remote_url"], "error": p["error"],
                                "attempts": p["attempts"]} for p in store.publications_for(row["id"])}
        ai = json.loads(row["ai_json"]) if row["ai_json"] else None
        post = store.get_post(row["id"])
        tiktok_caption = None
        if pubs.get("tiktok", {}).get("status") == "ok" and post is not None:
            # TikTok drafts don't carry a caption: show the one to paste when publishing
            tiktok_caption = captions.for_platform("tiktok", post, platform_caption_cfg(cfg, "tiktok"), ai)["caption"]
        queue.append({
            "id": row["id"], "title": row["title"], "subreddit": row["subreddit"], "author": row["author"],
            "score": row["score"], "media_type": row["media_type"], "skipped": bool(row["skipped"]),
            "approved": bool(row["approved"]),
            "source": post.source if post else "reddit", "credit": post.credit_line if post else "",
            "permalink": post.full_permalink if post else "", "tiktok_caption": tiktok_caption,
            "thumb": f"/media/{row['id']}" if row["local_path"] else (
                row["url"] if row["media_type"] == "image" and (row["source"] or "reddit") in ("reddit", "bluesky") else None),
            "local_video": bool(row["local_path"]) and row["media_type"] != "image"
                           and not str(row["local_path"]).lower().endswith(".gif"),
            "created_utc": row["created_utc"], "publications": pubs,
            "ai": ({"twitter": ai.get("twitter"), "skip": ai.get("skip"), "skip_reason": ai.get("skip_reason")}
                   if ai else None),
        })
    recent = [{
        "post_id": r["post_id"], "platform": r["platform"], "status": r["status"], "title": r["title"],
        "url": r["remote_url"], "error": r["error"], "at": r["updated_at"],
    } for r in store.recent_publications(30)]
    return {"platforms": platforms, "paused_all": store.get_setting("paused:all") == "1",
            "queue": queue, "recent": recent, "jobs": jobs.items, "ai_enabled": bool(cfg["ai"].get("enabled")),
            "review": bool((cfg.get("review") or {}).get("required"))}


def make_handler(cfg: dict, jobs: Jobs, password: str | None):
    workdir = Path(cfg["media"]["workdir"]).resolve()

    def engine(with_source: bool = False) -> Engine:
        store = Store(cfg["database"])
        source = None
        if with_source:
            from .sources import build_sources
            source = build_sources(cfg, store)
        return Engine(cfg, store, source=source)

    class Handler(BaseHTTPRequestHandler):
        server_version = "autoposter"

        def log_message(self, fmt, *args):
            log.debug("dashboard: " + fmt, *args)

        # ---- helpers ----
        def _authorized(self) -> bool:
            if not password:
                return True
            header = self.headers.get("Authorization", "")
            if header.startswith("Basic "):
                try:
                    _, _, given = base64.b64decode(header[6:]).decode().partition(":")
                except Exception:
                    return False
                return hmac.compare_digest(given, password)
            return False

        def _send(self, code: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, data) -> None:
            self._send(code, json.dumps(data).encode())

        def _guard(self) -> bool:
            if not self._authorized():
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="autoposter"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return False
            return True

        # ---- routes ----
        def do_GET(self):
            if not self._guard():
                return
            path = urlparse(self.path).path
            if path == "/":
                csp = ("default-src 'self'; img-src 'self' https: data:; media-src 'self'; "
                       "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'")
                body = STATIC.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Security-Policy", csp)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif path == "/api/state":
                store = Store(cfg["database"])
                self._json(200, build_state(cfg, store, jobs))
            elif path.startswith("/media/"):
                post = Store(cfg["database"]).get_post(path.rsplit("/", 1)[-1])
                if not post or not post.local_path:
                    return self._json(404, {"error": "not found"})
                file = Path(post.local_path).resolve()
                if workdir not in file.parents or not file.is_file():
                    return self._json(404, {"error": "not found"})
                self._send(200, file.read_bytes(), mimetypes.guess_type(file.name)[0] or "application/octet-stream")
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):
            if not self._guard():
                return
            # JSON-only bodies: browsers can't send these cross-site without a CORS preflight.
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                return self._json(415, {"error": "expected application/json"})
            try:
                length = min(int(self.headers.get("Content-Length", 0)), 10_000)
                data = json.loads(self.rfile.read(length) or b"{}")
            except ValueError:
                return self._json(400, {"error": "bad json"})
            path = urlparse(self.path).path
            store = Store(cfg["database"])
            platform = data.get("platform")
            if platform is not None and platform not in (*PLATFORMS, "all"):
                return self._json(400, {"error": "unknown platform"})

            if path == "/api/pause":
                store.set_setting(f"paused:{platform}", "1" if data.get("paused") else "0")
                return self._json(200, {"ok": True})
            if path == "/api/approve":
                if not store.get_post(str(data.get("post_id"))):
                    return self._json(404, {"error": "unknown post"})
                store.set_approved(data["post_id"], bool(data.get("approved", True)))
                return self._json(200, {"ok": True})
            if path == "/api/skip":
                if not store.get_post(str(data.get("post_id"))):
                    return self._json(404, {"error": "unknown post"})
                store.mark_skipped(data["post_id"], bool(data.get("skipped", True)))
                return self._json(200, {"ok": True})
            if path == "/api/retry":
                store.reset_failures(str(data.get("post_id")), platform)
                return self._json(200, {"ok": True})
            if path == "/api/post":
                post = store.get_post(str(data.get("post_id")))
                if not post or platform in (None, "all"):
                    return self._json(400, {"error": "need post_id and platform"})

                def do_post():
                    outcome = engine().post_to(platform, post)
                    if outcome != "ok":
                        raise RuntimeError(f"{outcome}: see Recent activity / logs")
                    return "posted"
                return self._json(202, jobs.start(f"Post {post.id} to {platform}", do_post))
            if path == "/api/harvest":
                return self._json(202, jobs.start("Check for new posts", lambda: f"{engine(True).harvest()} new posts"))
            if path == "/api/tick":
                return self._json(202, jobs.start("Run schedule now", lambda: json.dumps(engine(True).tick())))
            return self._json(404, {"error": "not found"})

    return Handler


def serve(cfg: dict, host: str | None = None, port: int | None = None, block: bool = True):
    host = host or cfg["dashboard"]["host"]
    port = port or cfg["dashboard"]["port"]
    password = env("DASHBOARD_PASSWORD")
    if host not in ("127.0.0.1", "localhost", "::1") and not password:
        raise RuntimeError(f"Refusing to expose the dashboard on {host} without DASHBOARD_PASSWORD")
    server = ThreadingHTTPServer((host, port), make_handler(cfg, Jobs(), password))
    log.info("Dashboard on http://%s:%d", host, port)
    if block:
        server.serve_forever()
    else:
        threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
