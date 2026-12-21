"""X (Twitter) publisher using API v2 media upload + POST /2/tweets (OAuth 1.0a user context)."""
from __future__ import annotations

import mimetypes
import os

from ..config import env
from ..models import Post, PublishResult
from .base import Publisher, PublishError, check, poll

API = "https://api.x.com/2"
CHUNK = 4 * 1024 * 1024


class TwitterPublisher(Publisher):
    name = "twitter"
    accepts = ("image", "video")

    def __init__(self):
        from requests_oauthlib import OAuth1Session

        keys = [env(k) for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_TOKEN_SECRET")]
        if not all(keys):
            raise RuntimeError("X_API_KEY / X_API_SECRET / X_ACCESS_TOKEN / X_ACCESS_TOKEN_SECRET not set")
        self.session = OAuth1Session(keys[0], client_secret=keys[1],
                                     resource_owner_key=keys[2], resource_owner_secret=keys[3])

    def _upload(self, path: str, kind: str) -> str:
        mime = mimetypes.guess_type(path)[0] or ("video/mp4" if kind == "video" else "image/jpeg")
        category = "tweet_video" if kind == "video" else ("tweet_gif" if mime == "image/gif" else "tweet_image")
        size = os.path.getsize(path)
        init = check(self.session.post(f"{API}/media/upload/initialize", json={
            "media_type": mime, "total_bytes": size, "media_category": category,
        }, timeout=60), "media initialize")
        media_id = init["data"]["id"]
        with open(path, "rb") as fh:
            index = 0
            while chunk := fh.read(CHUNK):
                check(self.session.post(f"{API}/media/upload/{media_id}/append",
                                        data={"segment_index": index},
                                        files={"media": ("chunk", chunk, "application/octet-stream")},
                                        timeout=120), f"media append #{index}")
                index += 1
        fin = check(self.session.post(f"{API}/media/upload/{media_id}/finalize", timeout=60), "media finalize")
        info = (fin.get("data") or {}).get("processing_info")
        if info and info.get("state") not in ("succeeded", None):
            def status():
                st = check(self.session.get(f"{API}/media/upload",
                                            params={"command": "STATUS", "media_id": media_id}, timeout=30),
                           "media status")
                pi = (st.get("data") or {}).get("processing_info") or {}
                if pi.get("state") == "failed":
                    raise PublishError(f"X media processing failed: {pi.get('error')}")
                return pi.get("state") in ("succeeded", None)
            poll(status, timeout=900, interval=max(int(info.get("check_after_secs", 5)), 2))
        return media_id

    def publish(self, path: str, kind: str, text: dict, post: Post) -> PublishResult:
        media_id = self._upload(path, kind)
        data = check(self.session.post(f"{API}/tweets", json={
            "text": text["caption"], "media": {"media_ids": [media_id]},
        }, timeout=60), "create tweet")
        tweet_id = data["data"]["id"]
        return PublishResult(tweet_id, f"https://x.com/i/status/{tweet_id}")
