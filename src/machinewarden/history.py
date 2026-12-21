"""Local history buffer: recent values of every tag in the policy."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    tag   TEXT NOT NULL,
    ts    TEXT NOT NULL,
    value REAL,
    ok    INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX IF NOT EXISTS samples_tag_ts ON samples (tag, ts);
"""


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")


class HistoryBuffer:
    def __init__(self, path: str | Path, retention_days: int = 7):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.retention = timedelta(days=retention_days)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        if self.path != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")  # lets the console read while we write
        self._db.executescript(_SCHEMA)
        self._lock = threading.Lock()

    def add(self, values: dict[str, float | None], at: datetime | None = None) -> None:
        ts = _iso(at or datetime.now(timezone.utc))
        rows = [(tag, ts, None if v is None else float(v), 0 if v is None else 1) for tag, v in values.items()]
        with self._lock:
            self._db.executemany("INSERT INTO samples (tag, ts, value, ok) VALUES (?, ?, ?, ?)", rows)
            self._db.commit()

    def query(self, tags: list[str], start: datetime, end: datetime, max_points: int = 2000) -> dict[str, list[dict]]:
        out: dict[str, list[dict]] = {}
        with self._lock:
            for tag in tags:
                rows = self._db.execute(
                    "SELECT ts, value, ok FROM samples WHERE tag = ? AND ts >= ? AND ts <= ? ORDER BY ts",
                    (tag, _iso(start), _iso(end)),
                ).fetchall()
                if len(rows) > max_points:  # evenly thin, always keep the last point
                    step = len(rows) / max_points
                    rows = [rows[int(i * step)] for i in range(max_points - 1)] + [rows[-1]]
                out[tag] = [{"ts": ts, "value": v} if ok else {"ts": ts, "value": None, "error": "read failed"}
                            for ts, v, ok in rows]
        return out

    def prune(self, now: datetime | None = None) -> int:
        cutoff = _iso((now or datetime.now(timezone.utc)) - self.retention)
        with self._lock:
            cur = self._db.execute("DELETE FROM samples WHERE ts < ?", (cutoff,))
            self._db.commit()
            return cur.rowcount

    def close(self) -> None:
        self._db.close()
