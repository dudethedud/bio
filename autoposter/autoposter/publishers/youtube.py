"""YouTube Shorts publisher (YouTube Data API v3, resumable upload)."""
from __future__ import annotations

import os
from pathlib import Path

from ..config import env
from ..models import Post, PublishResult
from .base import Publisher, PublishError

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def token_path() -> str:
    return env("YOUTUBE_TOKEN_FILE", "data/youtube_token.json")


def authorize(port: int = 8080) -> str:
    """Interactive one-time OAuth consent; stores a refreshable token file."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    secrets = env("YOUTUBE_CLIENT_SECRETS", "client_secret.json")
    if not os.path.exists(secrets):
        raise RuntimeError(f"OAuth client file {secrets!r} not found (see README)")
    flow = InstalledAppFlow.from_client_secrets_file(secrets, SCOPES)
    creds = flow.run_local_server(port=port, open_browser=False, access_type="offline", prompt="consent")
    Path(token_path()).parent.mkdir(parents=True, exist_ok=True)
    Path(token_path()).write_text(creds.to_json())
    return token_path()


class YouTubePublisher(Publisher):
    name = "youtube"
    accepts = ("video",)

    def __init__(self, ccfg: dict):
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        path = token_path()
        if not os.path.exists(path):
            raise RuntimeError("YouTube not authorized yet: run `python -m autoposter auth youtube`")
        creds = Credentials.from_authorized_user_file(path, SCOPES)
        if not creds.valid and creds.refresh_token:
            creds.refresh(Request())
            Path(path).write_text(creds.to_json())
        self.client = build("youtube", "v3", credentials=creds, cache_discovery=False)
        self.cfg = ccfg

    def publish(self, path: str, kind: str, text: dict, post: Post) -> PublishResult:
        from googleapiclient.http import MediaFileUpload

        body = {
            "snippet": {
                "title": text["title"],
                "description": text["description"],
                "tags": text.get("tags", []),
                "categoryId": str(self.cfg.get("category_id", "23")),
            },
            "status": {
                "privacyStatus": self.cfg.get("privacy", "public"),
                "selfDeclaredMadeForKids": False,
            },
        }
        media = MediaFileUpload(path, mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
        request = self.client.videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        while response is None:
            _, response = request.next_chunk()
        if "id" not in response:
            raise PublishError(f"YouTube upload failed: {response}")
        vid = response["id"]
        return PublishResult(vid, f"https://youtube.com/shorts/{vid}")
