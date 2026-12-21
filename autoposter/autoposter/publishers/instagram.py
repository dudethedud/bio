"""Instagram Reels publisher (Instagram Graph API, resumable upload to rupload.facebook.com).

Token renewal: long-lived tokens last 60 days. The bot renews them by itself (every
`instagram.refresh_token_days`, default 7) and keeps the newest one in IG_TOKEN_FILE
(data/instagram_token.json), which wins over IG_ACCESS_TOKEN in .env from then on.
- Instagram Login tokens (IG_GRAPH_HOST=graph.instagram.com): refreshed with ig_refresh_token.
- Facebook Login user tokens (graph.facebook.com): exchanged with fb_exchange_token, which needs
  META_APP_ID and META_APP_SECRET. (Page tokens made from a long-lived user token don't expire.)
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path

import requests

from ..config import env
from ..models import Post, PublishResult
from .base import Publisher, PublishError, check, poll

log = logging.getLogger(__name__)


class InstagramPublisher(Publisher):
    name = "instagram"
    accepts = ("video",)

    def __init__(self, icfg: dict | None = None):
        self.cfg = icfg or {}
        self.user_id = env("IG_USER_ID")
        self.token_file = Path(env("IG_TOKEN_FILE", "data/instagram_token.json"))
        saved = json.loads(self.token_file.read_text()) if self.token_file.exists() else {}
        self.token = saved.get("access_token") or env("IG_ACCESS_TOKEN")
        # When .env has a different token than the saved one, the person pasted a new one: use it.
        if env("IG_ACCESS_TOKEN") and saved.get("env_token") not in (None, env("IG_ACCESS_TOKEN")):
            self.token, saved = env("IG_ACCESS_TOKEN"), {}
        self.refreshed_at = float(saved.get("refreshed_at", 0))
        if not self.user_id or not self.token:
            raise RuntimeError("IG_USER_ID / IG_ACCESS_TOKEN not set")
        self.version = env("GRAPH_API_VERSION", "v21.0")
        self.host = env("IG_GRAPH_HOST", "graph.facebook.com")
        self.graph = f"https://{self.host}/{self.version}"

    # ---- token renewal ----
    def _save(self, data: dict) -> None:
        self.token = data["access_token"]
        self.refreshed_at = time.time()
        self.token_file.parent.mkdir(parents=True, exist_ok=True)
        self.token_file.write_text(json.dumps({
            "access_token": self.token, "refreshed_at": self.refreshed_at,
            "expires_at": self.refreshed_at + int(data.get("expires_in") or 60 * 86400),
            "env_token": env("IG_ACCESS_TOKEN"),
        }))

    def refresh_token(self) -> bool:
        """Renew the long-lived token now. Returns True when a new token was saved."""
        if self.host == "graph.instagram.com":
            data = check(requests.get("https://graph.instagram.com/refresh_access_token", params={
                "grant_type": "ig_refresh_token", "access_token": self.token}, timeout=30), "instagram token refresh")
        else:
            app_id, secret = env("META_APP_ID"), env("META_APP_SECRET")
            if not app_id or not secret:
                return False  # nothing we can do; a Page-derived or system-user token may not need it
            data = check(requests.get(f"{self.graph}/oauth/access_token", params={
                "grant_type": "fb_exchange_token", "client_id": app_id, "client_secret": secret,
                "fb_exchange_token": self.token}, timeout=30), "facebook token exchange")
        if "access_token" not in data:
            raise PublishError(f"token renewal returned no token: {data}")
        self._save(data)
        log.info("instagram: access token renewed (valid ~%d days)", int(data.get("expires_in") or 0) // 86400)
        return True

    def maintain(self) -> None:
        days = float(self.cfg.get("refresh_token_days", 7))
        if days > 0 and time.time() - self.refreshed_at > days * 86400:
            try:
                renewed = self.refresh_token()
            except Exception:
                # e.g. a brand-new token can't be refreshed in its first 24 hours: try again tomorrow
                self.refreshed_at = time.time() - days * 86400 + 86400
                raise
            if not renewed:
                self.refreshed_at = time.time()  # don't retry every tick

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
