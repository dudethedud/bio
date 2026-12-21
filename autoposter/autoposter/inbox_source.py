"""Inbox folder: drop pictures, gifs or clips into data/inbox to queue them.

Put a .txt file with the same name next to a file (meme.mp4 + meme.txt) for its caption and credit:

    when the code finally works
    artist: @somecreator
    https://link.to/their/page

Every post must credit its creator, so a file without a credit line stays in the inbox (with a
warning in the log) unless `inbox.default_credit` is set. Queued files move to the media library,
so the inbox only holds what is still waiting.
"""
from __future__ import annotations

import hashlib
import logging
import shutil
from pathlib import Path

from .models import Post
from .submissions import MEDIA_EXT, media_type_for, parse_submission_text, submission_post, video_too_long

log = logging.getLogger(__name__)


def file_hash(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:12]


class InboxSource:
    name = "inbox"

    def __init__(self, icfg: dict, store, library_dir: str, max_video_seconds: float = 90):
        self.cfg = icfg
        self.dir = Path(icfg.get("path", "data/inbox"))
        self.dir.mkdir(parents=True, exist_ok=True)
        self.store = store
        self.library = Path(library_dir)
        self.max_video_seconds = max_video_seconds
        self._warned: set[str] = set()

    def _warn_once(self, path: Path, msg: str) -> None:
        if path.name not in self._warned:
            self._warned.add(path.name)
            log.warning("Inbox: %s: %s", path.name, msg)

    def fetch(self) -> list[Post]:
        out: list[Post] = []
        for path in sorted(self.dir.iterdir()):
            if not path.is_file() or path.suffix.lower() not in MEDIA_EXT:
                continue
            txt = path.with_suffix(".txt")
            text = txt.read_text(encoding="utf-8", errors="replace") if txt.exists() else ""
            caption, artist, link = parse_submission_text(text)
            artist = artist or str(self.cfg.get("default_credit") or "")
            if not artist:
                self._warn_once(path, f"no credit: add {txt.name} with a line like 'artist: name'")
                continue
            mtype = media_type_for(path.name)
            too_long = video_too_long(str(path), mtype, self.max_video_seconds)
            if too_long:
                self._warn_once(path, f"video is {too_long:.0f}s, longer than {self.max_video_seconds}s")
                continue
            pid = f"inbox-{file_hash(path)}"
            dest = self.library / f"{pid}{path.suffix.lower()}"
            self.library.mkdir(parents=True, exist_ok=True)
            if self.store.get_post(pid):
                log.info("Inbox: %s was queued before; removing the duplicate", path.name)
                path.unlink()
                txt.unlink(missing_ok=True)
                continue
            shutil.move(str(path), dest)
            dest.touch()  # the library's clock starts when it was queued, not when the file was made
            txt.unlink(missing_ok=True)
            credit = self.cfg.get("credit_template", "🎨 art by {artist}").format(artist=artist)
            out.append(submission_post(id=pid, source="inbox", title=caption or "", author=artist,
                                       media_type=mtype, local_path=str(dest), credit=credit,
                                       source_url=link))
        if out:
            log.info("Inbox: queued %d file(s)", len(out))
        return out
