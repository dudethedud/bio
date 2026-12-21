"""TikTok publisher (Content Posting API, Direct Post with FILE_UPLOAD)."""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path

import requests

from ..config import env
from ..models import Post, PublishResult
from .base import Publisher, PublishError, check, poll

API = "https://open.tiktokapis.com/v2"
MIN_CHUNK = 5 * 1024 * 1024
CHUNK = 10 * 1024 * 1024


def chunk_plan(size: int, chunk: int = CHUNK) -> tuple[int, int]:
    """(chunk_size, total_chunk_count) per TikTok rules: files <5MB go whole; the last chunk absorbs the rest."""
    if size <= MIN_CHUNK or size <= chunk:
        return size, 1
    return chunk, max(1, math.floor(size / chunk))


class TikTokPublisher(Publisher):
    name = "tiktok"
    accepts = ("video",)

    def __init__(self, ccfg: dict):
        self.cfg = ccfg
        self.client_key = env("TIKTOK_CLIENT_KEY")
        self.client_secret = env("TIKTOK_CLIENT_SECRET")
        self.token_file = Path(env("TIKTOK_TOKEN_FILE", "data/tiktok_token.json"))
        self.tokens = json.loads(self.token_file.read_text()) if self.token_file.exists() else {
            "refresh_token": env("TIKTOK_REFRESH_TOKEN"), "access_token": None, "expires_at": 0,
        }
        if not (self.client_key and self.client_secret and self.tokens.get("refresh_token")):
            raise RuntimeError("TIKTOK_CLIENT_KEY / TIKTOK_CLIENT_SECRET / TIKTOK_REFRESH_TOKEN not set")

    # ---- auth ----
    def _access_token(self) -> str:
        if self.tokens.get("access_token") and time.time() < self.tokens.get("expires_at", 0) - 300:
            return self.tokens["access_token"]
        data = check(requests.post(f"{API}/oauth/token/", data={
            "client_key": self.client_key, "client_secret": self.client_secret,
            "grant_type": "refresh_token", "refresh_token": self.tokens["refresh_token"],
        }, headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=30), "tiktok token refresh")
        if "access_token" not in data:
            raise PublishError(f"TikTok token refresh failed: {data}")
        self.tokens = {
            "access_token": data["access_token"],
            "refresh_token": data.get("refresh_token", self.tokens["refresh_token"]),
            "expires_at": time.time() + int(data.get("expires_in", 86400)),
        }
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        self.token_file.write_text(json.dumps(self.tokens))
        return self.tokens["access_token"]

    def _post(self, path: str, body: dict, what: str) -> dict:
        resp = requests.post(f"{API}{path}", json=body, timeout=60, headers={
            "Authorization": f"Bearer {self._access_token()}",
            "Content-Type": "application/json; charset=UTF-8",
        })
        data = check(resp, what)
        err = data.get("error") or {}
        if err.get("code") not in (None, "ok"):
            raise PublishError(f"{what} failed: {err}")
        return data.get("data") or {}

    # ---- publish ----
    def publish(self, path: str, kind: str, text: dict, post: Post) -> PublishResult:
        creator = self._post("/post/publish/creator_info/query/", {}, "creator info")
        options = creator.get("privacy_level_options") or ["SELF_ONLY"]
        privacy = self.cfg.get("privacy_level", "SELF_ONLY")
        if privacy not in options:
            privacy = "SELF_ONLY" if "SELF_ONLY" in options else options[0]

        size = os.path.getsize(path)
        chunk_size, count = chunk_plan(size)
        init = self._post("/post/publish/video/init/", {
            "post_info": {
                "title": text["caption"][:2200],
                "privacy_level": privacy,
                "disable_duet": False, "disable_comment": False, "disable_stitch": False,
                "video_cover_timestamp_ms": 1000,
            },
            "source_info": {"source": "FILE_UPLOAD", "video_size": size,
                            "chunk_size": chunk_size, "total_chunk_count": count},
        }, "video init")
        publish_id, upload_url = init["publish_id"], init["upload_url"]

        with open(path, "rb") as fh:
            for i in range(count):
                start = i * chunk_size
                end = size - 1 if i == count - 1 else start + chunk_size - 1
                fh.seek(start)
                body = fh.read(end - start + 1)
                check(requests.put(upload_url, data=body, timeout=600, headers={
                    "Content-Type": "video/mp4", "Content-Length": str(len(body)),
                    "Content-Range": f"bytes {start}-{end}/{size}",
                }), f"tiktok upload chunk {i}")

        def done():
            st = self._post("/post/publish/status/fetch/", {"publish_id": publish_id}, "publish status")
            status = st.get("status")
            if status == "FAILED":
                raise PublishError(f"TikTok publish failed: {st.get('fail_reason')}")
            return st if status in ("PUBLISH_COMPLETE", "SEND_TO_USER_INBOX") else None
        st = poll(done, timeout=900, interval=8)
        ids = st.get("publicaly_available_post_id") or st.get("publicly_available_post_id") or []
        return PublishResult(str(ids[0]) if ids else publish_id, None)
