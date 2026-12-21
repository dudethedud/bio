"""SQLite state: harvested posts and per-platform publication history."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

from .models import Post

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id TEXT PRIMARY KEY,
    subreddit TEXT, title TEXT, author TEXT, permalink TEXT, url TEXT,
    media_type TEXT, score INTEGER, created_utc REAL, nsfw INTEGER,
    duration REAL, local_path TEXT,
    fetched_at REAL, skipped INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS publications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    status TEXT NOT NULL,          -- ok | failed
    remote_id TEXT, remote_url TEXT, error TEXT,
    attempts INTEGER DEFAULT 1,
    updated_at REAL,
    UNIQUE(post_id, platform)
);
CREATE INDEX IF NOT EXISTS idx_pub_platform ON publications(platform, status, updated_at);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        # The dashboard runs in its own thread with its own Store; WAL + a busy timeout let
        # it read while the scheduler writes.
        self.conn = sqlite3.connect(path, timeout=30, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        if path != ":memory:":
            self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        cols = {r[1] for r in self.conn.execute("PRAGMA table_info(posts)")}
        if "ai_json" not in cols:  # added in 0.2
            self.conn.execute("ALTER TABLE posts ADD COLUMN ai_json TEXT")
        for col, decl in (("source", "TEXT DEFAULT 'reddit'"), ("credit", "TEXT DEFAULT ''"),
                          ("source_url", "TEXT DEFAULT ''"),  # added in 0.3 (Discord + inbox sources)
                          ("approved", "INTEGER DEFAULT 0")):  # added in 0.4 (review on the dashboard)
            if col not in cols:
                self.conn.execute(f"ALTER TABLE posts ADD COLUMN {col} {decl}")
        self.conn.commit()

    # ---- posts ----
    def add_post(self, post: Post) -> bool:
        """Insert a harvested post; returns False if it was already known. Updates score if known."""
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO posts (id, subreddit, title, author, permalink, url, media_type,"
            " score, created_utc, nsfw, duration, fetched_at, local_path, source, credit, source_url, approved)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (post.id, post.subreddit, post.title, post.author, post.permalink, post.url,
             post.media_type, post.score, post.created_utc, int(post.nsfw), post.duration, time.time(),
             post.local_path, post.source, post.credit, post.source_url,
             int(post.source in ("inbox", "discord"))),  # you or your staff picked these already
        )
        if cur.rowcount == 0:
            self.conn.execute("UPDATE posts SET score=? WHERE id=?", (post.score, post.id))
        self.conn.commit()
        return cur.rowcount == 1

    def get_post(self, post_id: str) -> Post | None:
        row = self.conn.execute("SELECT * FROM posts WHERE id=?", (post_id,)).fetchone()
        return _row_to_post(row) if row else None

    def set_local_path(self, post_id: str, path: str | None) -> None:
        self.conn.execute("UPDATE posts SET local_path=? WHERE id=?", (path, post_id))
        self.conn.commit()

    def mark_skipped(self, post_id: str, skipped: bool = True) -> None:
        self.conn.execute("UPDATE posts SET skipped=? WHERE id=?", (int(skipped), post_id))
        self.conn.commit()

    def get_ai(self, post_id: str) -> dict | None:
        row = self.conn.execute("SELECT ai_json FROM posts WHERE id=?", (post_id,)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def set_ai(self, post_id: str, data: dict) -> None:
        self.conn.execute("UPDATE posts SET ai_json=? WHERE id=?", (json.dumps(data), post_id))
        self.conn.commit()

    def reset_failures(self, post_id: str, platform: str) -> None:
        self.conn.execute("DELETE FROM publications WHERE post_id=? AND platform=? AND status='failed'",
                          (post_id, platform))
        self.conn.commit()

    def queue(self, limit: int = 50, include_skipped: bool = False) -> list[sqlite3.Row]:
        where = "" if include_skipped else "WHERE skipped = 0"
        return self.conn.execute(
            f"SELECT * FROM posts {where} ORDER BY skipped ASC, score DESC LIMIT ?", (limit,)
        ).fetchall()

    def publications_for(self, post_id: str) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT * FROM publications WHERE post_id=?", (post_id,)).fetchall()

    # ---- settings (pause switches etc.) ----
    def get_setting(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def set_setting(self, key: str, value: str) -> None:
        self.conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        self.conn.commit()

    def is_paused(self, platform: str) -> bool:
        return self.get_setting(f"paused:{platform}") == "1" or self.get_setting("paused:all") == "1"

    def set_approved(self, post_id: str, approved: bool = True) -> None:
        self.conn.execute("UPDATE posts SET approved=? WHERE id=?", (int(approved), post_id))
        self.conn.commit()

    def awaiting_review(self, limit: int = 40) -> list[Post]:
        rows = self.conn.execute(
            "SELECT * FROM posts WHERE skipped = 0 AND COALESCE(approved, 0) = 0 ORDER BY score DESC LIMIT ?",
            (limit,)).fetchall()
        return [_row_to_post(r) for r in rows]

    def next_candidates(self, platform: str, max_attempts: int, max_age_hours: float, limit: int = 10,
                        require_approval: bool = False) -> list[Post]:
        """Best (highest-score) posts not yet published to `platform`.

        The age limit applies to found posts (Reddit, Bluesky): submissions wait in the queue until posted.
        """
        cutoff = time.time() - max_age_hours * 3600
        rows = self.conn.execute(
            """
            SELECT p.* FROM posts p
            LEFT JOIN publications pub ON pub.post_id = p.id AND pub.platform = ?
            WHERE p.skipped = 0 AND (COALESCE(p.source, 'reddit') IN ('discord', 'inbox') OR p.created_utc >= ?)
              AND (? = 0 OR COALESCE(p.approved, 0) = 1)
              AND (pub.id IS NULL OR (pub.status = 'failed' AND pub.attempts < ?))
            ORDER BY p.score DESC
            LIMIT ?
            """,
            (platform, cutoff, int(require_approval), max_attempts, limit),
        ).fetchall()
        return [_row_to_post(r) for r in rows]

    # ---- publications ----
    def record(self, post_id: str, platform: str, ok: bool, remote_id: str | None = None,
               remote_url: str | None = None, error: str | None = None) -> None:
        self.conn.execute(
            """
            INSERT INTO publications (post_id, platform, status, remote_id, remote_url, error, attempts, updated_at)
            VALUES (?,?,?,?,?,?,1,?)
            ON CONFLICT(post_id, platform) DO UPDATE SET
              status=excluded.status, remote_id=excluded.remote_id, remote_url=excluded.remote_url,
              error=excluded.error, attempts=publications.attempts + 1, updated_at=excluded.updated_at
            """,
            (post_id, platform, "ok" if ok else "failed", remote_id, remote_url,
             (error or "")[:2000] or None, time.time()),
        )
        self.conn.commit()

    def posted_since(self, platform: str, since_ts: float) -> int:
        row = self.conn.execute(
            "SELECT COUNT(*) FROM publications WHERE platform=? AND status='ok' AND updated_at>=?",
            (platform, since_ts),
        ).fetchone()
        return int(row[0])

    def last_posted_at(self, platform: str) -> float | None:
        row = self.conn.execute(
            "SELECT MAX(updated_at) FROM publications WHERE platform=? AND status='ok'", (platform,)
        ).fetchone()
        return row[0]

    def recent_publications(self, limit: int = 20) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT pub.*, p.title FROM publications pub LEFT JOIN posts p ON p.id = pub.post_id"
            " ORDER BY pub.updated_at DESC LIMIT ?", (limit,)
        ).fetchall()

    def queue_size(self) -> int:
        return int(self.conn.execute("SELECT COUNT(*) FROM posts WHERE skipped=0").fetchone()[0])

    def finished_submission_files(self, platforms: list[str], max_attempts: int) -> list[sqlite3.Row]:
        """Submission posts (Discord / inbox) that are skipped, or done on every platform in `platforms`."""
        rows = self.conn.execute(
            "SELECT id, local_path, skipped FROM posts WHERE COALESCE(source, 'reddit') IN ('discord', 'inbox')"
            " AND local_path IS NOT NULL").fetchall()
        out = []
        for row in rows:
            if not row["skipped"]:
                pubs = {p["platform"]: p for p in self.publications_for(row["id"])}
                if not platforms or not all(
                        p in pubs and (pubs[p]["status"] == "ok" or pubs[p]["attempts"] >= max_attempts)
                        for p in platforms):
                    continue
            out.append(row)
        return out

    def posts_with_files(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT id, local_path, fetched_at FROM posts WHERE local_path IS NOT NULL").fetchall()


def _row_to_post(row: sqlite3.Row) -> Post:
    return Post(
        id=row["id"], subreddit=row["subreddit"], title=row["title"], author=row["author"],
        permalink=row["permalink"], url=row["url"], media_type=row["media_type"], score=row["score"],
        created_utc=row["created_utc"], nsfw=bool(row["nsfw"]), duration=row["duration"],
        local_path=row["local_path"], source=row["source"] or "reddit", credit=row["credit"] or "",
        source_url=row["source_url"] or "",
    )
