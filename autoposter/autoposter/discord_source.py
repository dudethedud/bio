"""Discord submissions channel: members post memes, art or clips in #submit, staff approve them.

How it works (polled once per harvest, through Discord's REST API with a bot token):
- the bot reads the newest messages in `discord.channel_id`;
- a message with picture / gif / video attachments is queued once someone with a staff role
  (`staff_role_ids`, or a user in `staff_user_ids`) reacts with the approve emoji (✅);
- a staff ❌ keeps it out of the queue, or takes it back out if it was already queued;
- each attachment becomes one post, credited to the artist the submitter names
  ("artist: name" / "art by name" / "🎨 name", see submissions.py) or else to the submitter;
- the bot reacts with 📥 when it queued a submission, so members can see it worked.

The bot needs: View Channel, Read Message History and Add Reactions in #submit, and the
**Message Content** intent switched on in the Developer Portal (Bot tab), or Discord hides
attachments and text from it.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import requests

from .config import env
from .models import Post
from .submissions import media_type_for, parse_submission_text, submission_post, video_too_long

log = logging.getLogger(__name__)

API = "https://discord.com/api/v10"
USER_AGENT = "DiscordBot (https://femboii.com, 1.0)"


class DiscordAPI:
    def __init__(self, token: str, session: requests.Session | None = None):
        self.s = session or requests.Session()
        self.s.headers.update({"Authorization": f"Bot {token}", "User-Agent": USER_AGENT})

    def request(self, method: str, path: str, **kw):
        for _ in range(5):
            resp = self.s.request(method, API + path, timeout=30, **kw)
            if resp.status_code == 429:  # rate limited: wait as told, then try again
                try:
                    wait = float(resp.json().get("retry_after", 1))
                except ValueError:
                    wait = 1.0
                time.sleep(min(wait, 30) + 0.2)
                continue
            if resp.status_code >= 400:
                raise RuntimeError(f"Discord {method} {path.split('?')[0]}: HTTP {resp.status_code} {resp.text[:300]}")
            return resp.json() if resp.content else None
        raise RuntimeError(f"Discord {method} {path}: still rate limited")

    def messages(self, channel_id: str, limit: int) -> list[dict]:
        out: list[dict] = []
        before = None
        while len(out) < limit:
            q = f"?limit={min(100, limit - len(out))}" + (f"&before={before}" if before else "")
            batch = self.request("GET", f"/channels/{channel_id}/messages{q}") or []
            out.extend(batch)
            if len(batch) < 100:
                break
            before = batch[-1]["id"]
        return out

    def reactors(self, channel_id: str, message_id: str, emoji: str) -> list[dict]:
        return self.request("GET", f"/channels/{channel_id}/messages/{message_id}/reactions/"
                                   f"{quote(emoji)}?limit=100") or []

    def member_roles(self, guild_id: str, user_id: str) -> set[str]:
        try:
            member = self.request("GET", f"/guilds/{guild_id}/members/{user_id}") or {}
        except RuntimeError:  # left the server
            return set()
        return set(member.get("roles") or [])

    def react(self, channel_id: str, message_id: str, emoji: str) -> None:
        self.request("PUT", f"/channels/{channel_id}/messages/{message_id}/reactions/{quote(emoji)}/@me")

    def send(self, channel_id: str, content: str) -> None:
        self.request("POST", f"/channels/{channel_id}/messages",
                     json={"content": content[:2000], "allowed_mentions": {"parse": []}})


def display_name(user: dict) -> str:
    return (user.get("global_name") or user.get("username") or "someone").strip()[:60]


def _emoji_names(message: dict) -> set[str]:
    return {(r.get("emoji") or {}).get("name") for r in message.get("reactions") or []}


def _resolve_mentions(text: str, message: dict) -> str:
    for user in message.get("mentions") or []:
        for form in (f"<@{user['id']}>", f"<@!{user['id']}>"):
            text = text.replace(form, "@" + display_name(user))
    return text


class DiscordSource:
    name = "discord"

    def __init__(self, dcfg: dict, store, library_dir: str, max_video_seconds: float = 90,
                 api: DiscordAPI | None = None, downloader=None):
        token = env("DISCORD_BOT_TOKEN")
        if api is None and not token:
            raise RuntimeError("DISCORD_BOT_TOKEN is not set (see .env.example)")
        self.cfg = dcfg
        self.channel_id = str(dcfg.get("channel_id") or "")
        self.guild_id = str(dcfg.get("guild_id") or "")
        if not self.channel_id or not self.guild_id:
            raise RuntimeError("discord.guild_id and discord.channel_id must be set in config.yaml")
        self.staff_roles = {str(r) for r in dcfg.get("staff_role_ids") or []}
        self.staff_users = {str(u) for u in dcfg.get("staff_user_ids") or []}
        if not self.staff_roles and not self.staff_users:
            raise RuntimeError("discord.staff_role_ids (or staff_user_ids) must be set: nobody could approve posts")
        self.api = api or DiscordAPI(token)
        self.store = store
        self.library = Path(library_dir)
        self.max_video_seconds = max_video_seconds
        self.download = downloader or self._download
        self._roles: dict[str, set[str]] = {}

    # ---- helpers ----
    def is_staff(self, user: dict) -> bool:
        uid = str(user.get("id"))
        if uid in self.staff_users:
            return True
        if user.get("bot") or not self.staff_roles:
            return False
        if uid not in self._roles:
            self._roles[uid] = self.api.member_roles(self.guild_id, uid)
        return bool(self._roles[uid] & self.staff_roles)

    def staff_reacted(self, message: dict, emoji: str) -> bool:
        if emoji not in _emoji_names(message):
            return False
        return any(self.is_staff(u) for u in self.api.reactors(self.channel_id, message["id"], emoji))

    def _download(self, url: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        with requests.get(url, timeout=120, stream=True, headers={"User-Agent": USER_AGENT}) as r:
            r.raise_for_status()
            with open(tmp, "wb") as fh:
                for chunk in r.iter_content(1 << 16):
                    fh.write(chunk)
        tmp.replace(dest)

    def credit_for(self, message: dict, artist: str) -> str:
        if artist:
            return self.cfg.get("credit_artist", "🎨 art by {artist}").format(artist=artist)
        return self.cfg.get("credit_submitter", "💌 sent in by {name}").format(name=display_name(message["author"]))

    # ---- harvest ----
    def fetch(self) -> list[Post]:
        self._roles = {}
        approve, reject = self.cfg.get("approve_emoji", "✅"), self.cfg.get("reject_emoji", "❌")
        max_age = float(self.cfg.get("max_age_days", 14)) * 86400
        max_bytes = float(self.cfg.get("max_file_mb", 100)) * 1024 * 1024
        out: list[Post] = []
        for msg in self.api.messages(self.channel_id, int(self.cfg.get("scan_messages", 200))):
            if (msg.get("author") or {}).get("bot"):
                continue
            files = [(i, a) for i, a in enumerate(msg.get("attachments") or [])
                     if media_type_for(a.get("filename", ""), a.get("content_type", ""))]
            if not files:
                continue
            sent = datetime.fromisoformat(msg["timestamp"].replace("Z", "+00:00")).timestamp()
            ids = [f"dc-{msg['id']}-{i}" for i, _ in files]
            known = [pid for pid in ids if self.store.get_post(pid)]
            reactions = _emoji_names(msg)
            # ❌ beats ✅; only worth an API call when there is something to keep out or take back
            if reject in reactions and (known or approve in reactions) and self.staff_reacted(msg, reject):
                for pid in known:  # staff changed their mind: take it back out
                    out.append(Post(pid, "discord", "", "", "", "", "image", 0, 0, source="discord",
                                    extra={"reject": True}))
                continue
            if len(known) == len(ids) or time.time() - sent > max_age:
                continue
            if not self.staff_reacted(msg, approve):
                continue
            caption, artist, link = parse_submission_text(_resolve_mentions(msg.get("content") or "", msg))
            credit = self.credit_for(msg, artist)
            link_url = f"https://discord.com/channels/{self.guild_id}/{self.channel_id}/{msg['id']}"
            queued = 0
            for (i, att), pid in zip(files, ids):
                if pid in known:
                    continue
                if att.get("size", 0) > max_bytes:
                    log.warning("Discord submission %s: %s is too big, skipped", msg["id"], att.get("filename"))
                    continue
                mtype = media_type_for(att.get("filename", ""), att.get("content_type", ""))
                ext = Path(att.get("filename", "")).suffix.lower() or ".bin"
                dest = self.library / f"{pid}{ext}"
                try:
                    self.download(att["url"], dest)
                except Exception as exc:
                    log.warning("Discord submission %s: download failed: %s", msg["id"], exc)
                    continue
                too_long = video_too_long(str(dest), mtype, self.max_video_seconds)
                if too_long:
                    log.warning("Discord submission %s: video is %.0fs (max %ss), skipped",
                                msg["id"], too_long, self.max_video_seconds)
                    dest.unlink(missing_ok=True)
                    continue
                out.append(submission_post(
                    id=pid, source="discord", title=caption, author=display_name(msg["author"]),
                    media_type=mtype, local_path=str(dest), credit=credit, source_url=link,
                    permalink=link_url))
                queued += 1
            if queued and self.cfg.get("ack_emoji"):
                try:
                    self.api.react(self.channel_id, msg["id"], self.cfg["ack_emoji"])
                except Exception as exc:  # missing Add Reactions permission isn't fatal
                    log.debug("Couldn't react to %s: %s", msg["id"], exc)
        log.info("Discord: %d approved submission file(s) found", len(out))
        return out

    def notify(self, text: str) -> None:
        """Post a note (e.g. a TikTok draft's caption) in discord.notify_channel_id, if set."""
        channel = str(self.cfg.get("notify_channel_id") or "")
        if channel:
            self.api.send(channel, text)


def notify(cfg: dict, text: str) -> bool:
    """Send `text` to the Discord notify channel without needing a full DiscordSource."""
    dcfg = cfg.get("discord") or {}
    channel, token = str(dcfg.get("notify_channel_id") or ""), env("DISCORD_BOT_TOKEN")
    if not channel or not token:
        return False
    try:
        DiscordAPI(token).send(channel, text)
        return True
    except Exception as exc:
        log.warning("Discord notify failed: %s", exc)
        return False
