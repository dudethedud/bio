"""TikTok publisher (Content Posting API, FILE_UPLOAD).

Two modes (captions.platforms.tiktok.mode):
- drafts (default, scope video.upload): the video lands in your TikTok inbox/drafts. You open TikTok,
  paste the caption (the bot sends it to discord.notify_channel_id and shows it on the dashboard),
  pick a sound and publish. No app audit is needed and posts can be public.
- direct (scope video.publish): publishes straight away, but only privately (SELF_ONLY) until
  TikTok audits the app.

One-time login: `python -m autoposter auth tiktok` (see authorize()).
"""
from __future__ import annotations

import json
import math
import os
import time
from pathlib import Path

import requests

import secrets
import webbrowser
from urllib.parse import parse_qs, urlencode, urlparse

from ..config import env
from ..models import Post, PublishResult
from .base import Publisher, PublishError, check, poll

API = "https://open.tiktokapis.com/v2"
AUTHORIZE_URL = "https://www.tiktok.com/v2/auth/authorize/"
DEFAULT_REDIRECT = "https://femboii.com/tiktok/callback/"
SCOPES = {"drafts": "user.info.basic,video.upload", "direct": "user.info.basic,video.publish"}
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
        self.mode = str(ccfg.get("mode", "drafts")).lower()
        if self.mode not in SCOPES:
            raise RuntimeError(f"captions.platforms.tiktok.mode must be drafts or direct, not {self.mode!r}")
        #: drafts need a person to finish them in the TikTok app (the engine sends the caption)
        self.drafts = self.mode == "drafts"
        self.client_key = env("TIKTOK_CLIENT_KEY")
        self.client_secret = env("TIKTOK_CLIENT_SECRET")
        self.token_file = Path(env("TIKTOK_TOKEN_FILE", "data/tiktok_token.json"))
        self.tokens = json.loads(self.token_file.read_text()) if self.token_file.exists() else {
            "refresh_token": env("TIKTOK_REFRESH_TOKEN"), "access_token": None, "expires_at": 0,
        }
        if not (self.client_key and self.client_secret and self.tokens.get("refresh_token")):
            raise RuntimeError("TikTok isn't connected: set TIKTOK_CLIENT_KEY / TIKTOK_CLIENT_SECRET in .env, "
                               "then run `python -m autoposter auth tiktok`")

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
        self.tokens = token_record(data, self.tokens["refresh_token"])
        save_tokens(self.token_file, self.tokens)
        return self.tokens["access_token"]

    def maintain(self) -> None:
        """Refresh once a day even when nothing is posted, so the refresh token keeps rolling."""
        if time.time() > self.tokens.get("expires_at", 0) - 300:
            self._access_token()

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
        size = os.path.getsize(path)
        chunk_size, count = chunk_plan(size)
        source_info = {"source": "FILE_UPLOAD", "video_size": size,
                       "chunk_size": chunk_size, "total_chunk_count": count}
        if self.drafts:
            # Upload to the creator's inbox; the caption is added in the app when publishing.
            init = self._post("/post/publish/inbox/video/init/", {"source_info": source_info}, "draft upload init")
        else:
            creator = self._post("/post/publish/creator_info/query/", {}, "creator info")
            options = creator.get("privacy_level_options") or ["SELF_ONLY"]
            privacy = self.cfg.get("privacy_level", "SELF_ONLY")
            if privacy not in options:
                privacy = "SELF_ONLY" if "SELF_ONLY" in options else options[0]
            init = self._post("/post/publish/video/init/", {
                "post_info": {
                    "title": text["caption"][:2200],
                    "privacy_level": privacy,
                    "disable_duet": False, "disable_comment": False, "disable_stitch": False,
                    "video_cover_timestamp_ms": 1000,
                },
                "source_info": source_info,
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
        if self.drafts:
            return PublishResult(f"draft:{publish_id}", None)
        ids = st.get("publicaly_available_post_id") or st.get("publicly_available_post_id") or []
        return PublishResult(str(ids[0]) if ids else publish_id, None)


# ---- tokens / one-time login ----
def token_record(data: dict, old_refresh: str | None = None) -> dict:
    return {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token") or old_refresh,
        "expires_at": time.time() + int(data.get("expires_in", 86400)),
        "refresh_expires_at": time.time() + int(data.get("refresh_expires_in", 365 * 86400)),
        "open_id": data.get("open_id"),
        "scope": data.get("scope"),
    }


def save_tokens(path: Path, tokens: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(tokens))


def authorize_url(client_key: str, redirect_uri: str, scope: str, state: str) -> str:
    return AUTHORIZE_URL + "?" + urlencode({
        "client_key": client_key, "scope": scope, "response_type": "code",
        "redirect_uri": redirect_uri, "state": state,
    })


def extract_code(pasted: str) -> str:
    """Accept the bare code from the callback page, or a whole redirect URL."""
    pasted = pasted.strip()
    if "code=" in pasted:
        return parse_qs(urlparse(pasted).query or pasted.split("?", 1)[-1]).get("code", [""])[0]
    return pasted


def exchange_code(client_key: str, client_secret: str, code: str, redirect_uri: str) -> dict:
    data = check(requests.post(f"{API}/oauth/token/", data={
        "client_key": client_key, "client_secret": client_secret, "code": code,
        "grant_type": "authorization_code", "redirect_uri": redirect_uri,
    }, headers={"Content-Type": "application/x-www-form-urlencoded"}, timeout=30), "tiktok code exchange")
    if "access_token" not in data:
        raise PublishError(f"TikTok didn't accept the code: {data.get('error_description') or data}")
    return data


def authorize(mode: str = "drafts", code: str | None = None, open_browser: bool = True) -> Path:
    """Interactive one-time login. Prints a link; you allow access on TikTok, land on
    femboii.com/tiktok/callback/, copy the code shown there and paste it here."""
    client_key, client_secret = env("TIKTOK_CLIENT_KEY"), env("TIKTOK_CLIENT_SECRET")
    if not client_key or not client_secret:
        raise RuntimeError("Set TIKTOK_CLIENT_KEY and TIKTOK_CLIENT_SECRET in .env first")
    redirect = env("TIKTOK_REDIRECT_URI", DEFAULT_REDIRECT)
    if code is None:
        url = authorize_url(client_key, redirect, SCOPES[mode], secrets.token_urlsafe(16))
        print("\n1. Open this link and log in with the TikTok account the bot should upload to:\n")
        print("   " + url + "\n")
        print(f"2. Press Authorize. TikTok sends you to {redirect}")
        print("3. Press 'copy' on that page and paste the code here.\n")
        if open_browser:
            try:
                webbrowser.open(url)
            except Exception:
                pass
        code = input("Code: ")
    code = extract_code(code)
    if not code:
        raise RuntimeError("No code given")
    data = exchange_code(client_key, client_secret, code, redirect)
    granted = set((data.get("scope") or "").split(","))
    needed = "video.upload" if mode == "drafts" else "video.publish"
    if needed not in granted:
        print(f"Warning: TikTok didn't grant {needed} (got: {data.get('scope')}). "
              "Add it to the app's scopes in the TikTok developer portal and run this again.")
    path = Path(env("TIKTOK_TOKEN_FILE", "data/tiktok_token.json"))
    save_tokens(path, token_record(data))
    return path
