"""Instagram Reels publisher (Instagram Graph API, resumable upload to rupload.facebook.com)."""
from __future__ import annotations

import os

import requests

from ..config import env
from ..models import Post, PublishResult
from .base import Publisher, PublishError, check, poll


class InstagramPublisher(Publisher):
    name = "instagram"
    accepts = ("video",)

    def __init__(self):
        self.user_id = env("IG_USER_ID")
        self.token = env("IG_ACCESS_TOKEN")
        if not self.user_id or not self.token:
            raise RuntimeError("IG_USER_ID / IG_ACCESS_TOKEN not set")
        self.version = env("GRAPH_API_VERSION", "v21.0")
        self.graph = f"https://{env('IG_GRAPH_HOST', 'graph.facebook.com')}/{self.version}"

    def publish(self, path: str, kind: str, text: dict, post: Post) -> PublishResult:
        # 1. create a resumable REELS container
        created = check(requests.post(f"{self.graph}/{self.user_id}/media", data={
            "media_type": "REELS", "upload_type": "resumable",
            "caption": text["caption"], "share_to_feed": "true",
            "access_token": self.token,
        }, timeout=60), "create reels container")
        container_id = created["id"]
        upload_uri = created.get("uri") or f"https://rupload.facebook.com/ig-api-upload/{self.version}/{container_id}"

        # 2. upload the bytes
        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            check(requests.post(upload_uri, data=fh, headers={
                "Authorization": f"OAuth {self.token}", "offset": "0", "file_size": str(size),
            }, timeout=600), "upload reel")

        # 3. wait for Instagram to process it
        def ready():
            st = check(requests.get(f"{self.graph}/{container_id}", params={
                "fields": "status_code,status", "access_token": self.token,
            }, timeout=30), "container status")
            code = st.get("status_code")
            if code in ("ERROR", "EXPIRED"):
                raise PublishError(f"Instagram processing failed: {st.get('status')}")
            return code == "FINISHED"
        poll(ready, timeout=900, interval=10)

        # 4. publish
        pub = check(requests.post(f"{self.graph}/{self.user_id}/media_publish", data={
            "creation_id": container_id, "access_token": self.token,
        }, timeout=60), "media_publish")
        media_id = pub["id"]
        url = None
        try:
            url = requests.get(f"{self.graph}/{media_id}", params={
                "fields": "permalink", "access_token": self.token}, timeout=30).json().get("permalink")
        except Exception:
            pass
        return PublishResult(media_id, url)
