"""Facebook Page Reels publisher (Reels Publishing API: start -> rupload -> finish)."""
from __future__ import annotations

import os

import requests

from ..config import env
from ..models import Post, PublishResult
from .base import Publisher, PublishError, check, poll


class FacebookPublisher(Publisher):
    name = "facebook"
    accepts = ("video",)

    def __init__(self):
        self.page_id = env("FB_PAGE_ID")
        self.token = env("FB_PAGE_ACCESS_TOKEN")
        if not self.page_id or not self.token:
            raise RuntimeError("FB_PAGE_ID / FB_PAGE_ACCESS_TOKEN not set")
        self.version = env("GRAPH_API_VERSION", "v21.0")
        self.graph = f"https://graph.facebook.com/{self.version}"

    def publish(self, path: str, kind: str, text: dict, post: Post) -> PublishResult:
        endpoint = f"{self.graph}/{self.page_id}/video_reels"
        start = check(requests.post(endpoint, data={"upload_phase": "start", "access_token": self.token},
                                    timeout=60), "reels start")
        video_id = start["video_id"]
        upload_url = start.get("upload_url") or f"https://rupload.facebook.com/video-upload/{self.version}/{video_id}"

        size = os.path.getsize(path)
        with open(path, "rb") as fh:
            up = check(requests.post(upload_url, data=fh, headers={
                "Authorization": f"OAuth {self.token}", "offset": "0", "file_size": str(size),
            }, timeout=600), "reels upload")
        if up and up.get("success") is False:
            raise PublishError(f"Facebook upload failed: {up}")

        check(requests.post(endpoint, data={
            "upload_phase": "finish", "video_id": video_id, "video_state": "PUBLISHED",
            "description": text["caption"], "access_token": self.token,
        }, timeout=60), "reels finish")

        def published():
            st = check(requests.get(f"{self.graph}/{video_id}", params={
                "fields": "status", "access_token": self.token}, timeout=30), "reels status").get("status", {})
            if st.get("video_status") == "error" or (st.get("processing_phase") or {}).get("status") == "error":
                raise PublishError(f"Facebook processing failed: {st}")
            return (st.get("publishing_phase") or {}).get("status") == "complete" or st.get("video_status") == "ready"
        poll(published, timeout=900, interval=10)
        return PublishResult(video_id, f"https://www.facebook.com/reel/{video_id}")
