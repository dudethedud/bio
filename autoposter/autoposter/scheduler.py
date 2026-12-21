"""One 'tick' = harvest Reddit, then for each platform that is due, post the best unposted item."""
from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import captions, media
from .config import platform_caption_cfg
from .db import Store
from .models import Post
from .publishers import DryRunPublisher, PLATFORMS, Publisher, build
from .reddit_source import download as reddit_download

log = logging.getLogger(__name__)


def download(post: Post, workdir: str) -> str:
    """Reddit and Bluesky posts are downloaded on demand; submissions are saved when they are queued."""
    if post.source == "bluesky":
        from .bluesky_source import download as bluesky_download
        return bluesky_download(post, workdir)
    if post.source != "reddit":
        raise FileNotFoundError(f"submission file is gone: {post.local_path or post.id}")
    return reddit_download(post, workdir)

# Serializes uploads when the scheduler and the dashboard run in the same process.
POST_LOCK = threading.Lock()


def in_quiet_hours(scfg: dict, now: datetime | None = None) -> bool:
    qh = scfg.get("quiet_hours") or []
    if len(qh) != 2:
        return False
    now = now or datetime.now(ZoneInfo(scfg.get("timezone", "UTC")))
    start, end = qh
    h = now.hour
    return start <= h < end if start <= end else (h >= start or h < end)


def platform_due(store: Store, platform: str, pcfg: dict, now: float | None = None) -> tuple[bool, str]:
    now = now or time.time()
    if not pcfg.get("enabled", False):
        return False, "disabled"
    if store.is_paused(platform):
        return False, "paused"
    count = store.posted_since(platform, now - 86400)
    if count >= pcfg.get("max_per_day", 1):
        return False, f"daily cap reached ({count})"
    last = store.last_posted_at(platform)
    gap = pcfg.get("min_gap_minutes", 60) * 60
    if last and now - last < gap:
        return False, f"next slot in {int((gap - (now - last)) / 60)} min"
    return True, "due"


class Engine:
    def __init__(self, cfg: dict, store: Store, source=None, dry_run: bool = False,
                 publishers: dict[str, Publisher] | None = None, downloader=download, captioner=None):
        self.cfg, self.store, self.source, self.dry_run = cfg, store, source, dry_run
        self._publishers: dict[str, Publisher | None] = dict(publishers or {})
        self.download = downloader
        self._captioner = captioner
        self._captioner_failed = False

    def captioner(self):
        acfg = self.cfg.get("ai") or {}
        if not acfg.get("enabled") or self._captioner_failed:
            return None
        if self._captioner is None:
            try:
                if acfg.get("provider", "claude") == "local":
                    from .local_screen import LocalScreener
                    self._captioner = LocalScreener({"model_dir": str(Path(self.cfg["media"]["workdir"]).parent / "models"),
                                                     **(acfg.get("local") or {}),
                                                     "block_real_people": acfg.get("block_real_people", True)})
                else:
                    from .ai import Captioner
                    self._captioner = Captioner(acfg)
            except Exception as exc:
                log.error("AI captions disabled: %s", exc)
                self._captioner_failed = True
                return None
        return self._captioner

    def ai_for(self, post: Post, src: str) -> dict | None:
        """Cached Claude output for a post (generated once, reused by every platform)."""
        cached = self.store.get_ai(post.id)
        if cached is not None:
            return cached
        captioner = self.captioner()
        if captioner is None:
            return None
        data = captioner.generate(post, src)
        if data is not None:
            self.store.set_ai(post.id, data)
        return data

    def publisher(self, platform: str) -> Publisher | None:
        if platform not in self._publishers:
            try:
                self._publishers[platform] = DryRunPublisher(platform) if self.dry_run else build(platform, self.cfg)
            except Exception as exc:
                log.error("%s disabled: %s", platform, exc)
                self._publishers[platform] = None
        return self._publishers[platform]

    # ---- steps ----
    def harvest(self) -> int:
        if self.source is None:
            return 0
        new = 0
        for post in self.source.fetch():
            if post.extra.get("reject"):
                if self.store.get_post(post.id):
                    log.info("Staff rejected %s; removed from the queue", post.id)
                    self.store.mark_skipped(post.id)
                continue
            new += self.store.add_post(post)
        log.info("%d new posts queued (queue size %d)", new, self.store.queue_size())
        if self.review_required:
            self.prescreen()
        return new

    @property
    def review_required(self) -> bool:
        return bool((self.cfg.get("review") or {}).get("required"))

    def prescreen(self) -> int:
        """Download + screen posts waiting for review, so the dashboard only shows ones that passed."""
        if self.captioner() is None:
            return 0
        done = 0
        for post in self.store.awaiting_review(int((self.cfg.get("review") or {}).get("prescreen", 40))):
            if self.store.get_ai(post.id) is not None:
                continue
            try:
                src = self.ensure_local(post)
            except Exception as exc:
                log.warning("Download failed for %s (%s); skipping post", post.id, exc)
                self.store.mark_skipped(post.id)
                continue
            ai = self.ai_for(post, src)
            if ai and ai.get("skip"):
                log.info("Screening skipped %s: %s", post.id, ai.get("skip_reason"))
                self.store.mark_skipped(post.id)
            done += 1
        return done

    def ensure_local(self, post: Post) -> str:
        if post.local_path and os.path.exists(post.local_path):
            return post.local_path
        path = self.download(post, self.cfg["media"]["workdir"])
        self.store.set_local_path(post.id, path)
        post.local_path = path
        return path

    def post_to(self, platform: str, post: Post) -> str:
        """Returns 'ok', 'skip' (bad source media, try another post) or 'fail' (platform error)."""
        pub = self.publisher(platform)
        if pub is None:
            return "fail"
        try:
            src = self.ensure_local(post)
        except Exception as exc:
            log.warning("Download failed for %s (%s); skipping post", post.id, exc)
            self.store.mark_skipped(post.id)
            return "skip"
        ai = self.ai_for(post, src)
        acfg = self.cfg.get("ai") or {}
        if ai and ai.get("skip") and acfg.get("screening", True):
            log.info("AI screening skipped %s: %s", post.id, ai.get("skip_reason"))
            self.store.mark_skipped(post.id)
            return "skip"
        if ai is None and acfg.get("enabled") and acfg.get("screening", True) and acfg.get("require_screening", True):
            # Never post unscreened content: when Claude can't be reached, wait for the next run.
            log.warning("%s: not posting %s because AI screening is unavailable "
                        "(check ai.enabled and ANTHROPIC_API_KEY)", platform, post.id)
            return "fail"
        try:
            kind = "image" if post.media_type == "image" else "video"
            path, kind = media.prepare(platform, src, kind, post.id, self.cfg["media"])
            text = captions.for_platform(platform, post, platform_caption_cfg(self.cfg, platform), ai)
            with POST_LOCK:
                result = pub.publish(path, kind, text, post)
        except Exception as exc:
            log.error("%s: failed to publish %s: %s", platform, post.id, exc)
            self.store.record(post.id, platform, ok=False, error=str(exc))
            return "fail"
        if self.dry_run:  # a rehearsal: leave the queue exactly as it was
            log.info("%s: [dry-run] would publish %s", platform, post.id)
            return "ok"
        self.store.record(post.id, platform, ok=True, remote_id=result.remote_id, remote_url=result.url)
        log.info("%s: published %s -> %s", platform, post.id, result.url or result.remote_id)
        if getattr(pub, "drafts", False) and not self.dry_run:
            self.notify_draft(platform, text.get("caption", ""))
        return "ok"

    def notify_draft(self, platform: str, caption: str) -> None:
        """Drafts need a human to publish them: send the caption to paste to the staff channel."""
        from .discord_source import notify
        notify(self.cfg, f"📲 New {platform} draft is ready. Open {platform} → inbox/drafts, paste this "
                         f"caption and publish:\n```\n{caption[:1800]}\n```")

    def post_next(self, platform: str) -> bool:
        scfg = self.cfg["schedule"]
        max_age = max(self.cfg["reddit"]["max_age_hours"], (self.cfg.get("bluesky") or {}).get("max_age_hours", 0))
        for post in self.store.next_candidates(platform, scfg["max_attempts"], max_age,
                                               require_approval=self.review_required):
            outcome = self.post_to(platform, post)
            if outcome == "ok":
                return True
            if outcome == "fail":
                # Platform-side problem (auth, rate limit, outage): retry next tick instead of
                # burning attempts on every queued post.
                return False
        log.info("%s: nothing left to post", platform)
        return False

    def tick(self) -> dict[str, str]:
        scfg = self.cfg["schedule"]
        report: dict[str, str] = {}
        try:
            self.harvest()
        except Exception as exc:
            log.error("Harvest failed: %s", exc)
        if in_quiet_hours(scfg):
            log.info("Quiet hours; not posting")
            return {p: "quiet hours" for p in PLATFORMS}
        for platform in PLATFORMS:
            due, why = platform_due(self.store, platform, scfg["platforms"].get(platform, {}))
            if not due:
                report[platform] = why
                continue
            report[platform] = "posted" if self.post_next(platform) else "nothing posted"
        self.cleanup()
        self.maintenance()
        log.info("Tick report: %s", report)
        return report

    def run_forever(self) -> None:
        interval = self.cfg["schedule"]["interval_minutes"] * 60
        while True:
            started = time.time()
            try:
                self.tick()
            except Exception:
                log.exception("Tick crashed")
            time.sleep(max(60, interval - (time.time() - started)))

    def maintenance(self) -> None:
        """Keep credentials alive (Instagram tokens expire after 60 days unless renewed)."""
        if self.dry_run:
            return
        for platform in PLATFORMS:
            pcfg = self.cfg["schedule"]["platforms"].get(platform, {})
            pub = self.publisher(platform) if pcfg.get("enabled") else None
            if pub is not None and hasattr(pub, "maintain"):
                try:
                    pub.maintain()
                except Exception as exc:
                    log.error("%s: token renewal failed: %s", platform, exc)

    def cleanup(self) -> None:
        cutoff = time.time() - self.cfg["media"]["keep_files_days"] * 86400
        if self.dry_run:
            return
        # Submission files: delete once done on every enabled platform, or skipped for a few days
        enabled = [p for p, c in self.cfg["schedule"]["platforms"].items() if c.get("enabled")]
        for row in self.store.finished_submission_files(enabled, self.cfg["schedule"]["max_attempts"]):
            path = Path(row["local_path"])
            if row["skipped"] and path.exists() and path.stat().st_mtime >= cutoff:
                continue  # keep skipped ones a while so they can be checked / unskipped
            path.unlink(missing_ok=True)
            self.store.set_local_path(row["id"], None)
        workdir = Path(self.cfg["media"]["workdir"])
        for path in list(workdir.glob("*")) + list((workdir / "out").glob("*")):
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
