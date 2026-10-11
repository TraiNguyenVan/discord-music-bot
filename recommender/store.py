"""Sqlite persistence for the listening-history event log.

The event log is the source of truth: taste state is a pure fold of the
events (engine.apply_event), rebuilt on startup and pruned by retention.
One file, WAL mode, single connection behind a lock — the service writes
once per track end / skip / pick, so sub-millisecond commits are fine.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

from .engine import Event

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id  INTEGER NOT NULL,
    type      TEXT NOT NULL,
    video_id  TEXT NOT NULL DEFAULT '',
    title     TEXT NOT NULL DEFAULT '',
    uploader  TEXT NOT NULL DEFAULT '',
    duration  INTEGER NOT NULL DEFAULT 0,
    ts        REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_guild_ts ON events (guild_id, ts);
"""


class Store:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        parent = self.path.parent
        if str(parent) not in ("", "."):
            parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._con = sqlite3.connect(self.path, check_same_thread=False)
        self._con.execute("PRAGMA journal_mode=WAL")
        self._con.execute("PRAGMA synchronous=NORMAL")
        self._con.executescript(SCHEMA)
        self._con.commit()

    def append(self, ev: Event) -> None:
        with self._lock:
            self._con.execute(
                "INSERT INTO events (guild_id, type, video_id, title, uploader, duration, ts) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (ev.guild_id, ev.type, ev.video_id, ev.title, ev.uploader,
                 ev.duration, ev.ts),
            )
            self._con.commit()

    def load_events(self) -> list[Event]:
        """All retained events, oldest first — the replay order."""
        with self._lock:
            rows = self._con.execute(
                "SELECT guild_id, type, video_id, title, uploader, duration, ts "
                "FROM events ORDER BY id").fetchall()
        return [
            Event(guild_id=r[0], type=r[1], video_id=r[2], title=r[3],
                  uploader=r[4], duration=r[5], ts=r[6])
            for r in rows
        ]

    def prune(self, retention_days: float) -> int:
        """Delete events older than retention_days days. ≤ 0 disables."""
        if retention_days <= 0:
            return 0
        cutoff = time.time() - retention_days * 86400
        with self._lock:
            cur = self._con.execute("DELETE FROM events WHERE ts < ?", (cutoff,))
            self._con.commit()
            return cur.rowcount

    def delete_guild(self, guild_id: int) -> int:
        """Privacy wipe: remove every event of one guild. Returns rows gone."""
        with self._lock:
            cur = self._con.execute("DELETE FROM events WHERE guild_id = ?", (guild_id,))
            self._con.commit()
            return cur.rowcount

    def close(self) -> None:
        with self._lock:
            self._con.close()
