"""SQLite state: harvested posts and per-platform publication history."""
from __future__ import annotations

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
"""


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    # ---- posts ----
    def add_post(self, post: Post) -> bool:
        """Insert a harvested post; returns False if it was already known. Updates score if known."""
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO posts (id, subreddit, title, author, permalink, url, media_type,"
            " score, created_utc, nsfw, duration, fetched_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (post.id, post.subreddit, post.title, post.author, post.permalink, post.url,
             post.media_type, post.score, post.created_utc, int(post.nsfw), post.duration, time.time()),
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

    def mark_skipped(self, post_id: str) -> None:
        self.conn.execute("UPDATE posts SET skipped=1 WHERE id=?", (post_id,))
        self.conn.commit()

    def next_candidates(self, platform: str, max_attempts: int, max_age_hours: float, limit: int = 10) -> list[Post]:
        """Best (highest-score) recent posts not yet published to `platform`."""
        cutoff = time.time() - max_age_hours * 3600
        rows = self.conn.execute(
            """
            SELECT p.* FROM posts p
            LEFT JOIN publications pub ON pub.post_id = p.id AND pub.platform = ?
            WHERE p.skipped = 0 AND p.created_utc >= ?
              AND (pub.id IS NULL OR (pub.status = 'failed' AND pub.attempts < ?))
            ORDER BY p.score DESC
            LIMIT ?
            """,
            (platform, cutoff, max_attempts, limit),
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

    def posts_with_files(self) -> list[sqlite3.Row]:
        return self.conn.execute("SELECT id, local_path, fetched_at FROM posts WHERE local_path IS NOT NULL").fetchall()


def _row_to_post(row: sqlite3.Row) -> Post:
    return Post(
        id=row["id"], subreddit=row["subreddit"], title=row["title"], author=row["author"],
        permalink=row["permalink"], url=row["url"], media_type=row["media_type"], score=row["score"],
        created_utc=row["created_utc"], nsfw=bool(row["nsfw"]), duration=row["duration"],
        local_path=row["local_path"],
    )
