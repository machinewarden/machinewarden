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


def thin(rows: list[tuple], max_points: int) -> list[tuple]:
    """Reduce (ts, value, ...) rows to at most max_points without losing short events.

    Keeps the first and last rows, and the lowest and highest value of each stretch in between, so
    a brief stop or spike is still visible.
    """
    if len(rows) <= max_points:
        return rows
    if max_points < 4:
        return rows[-max(max_points, 1):]
    inner, buckets = rows[1:-1], (max_points - 2) // 2
    keep = [rows[0]]
    for b in range(buckets):
        part = inner[b * len(inner) // buckets:(b + 1) * len(inner) // buckets]
        idx = [i for i, r in enumerate(part) if r[1] is not None]
        if not idx:
            keep.extend(part[:1])
            continue
        lo, hi = min(idx, key=lambda i: part[i][1]), max(idx, key=lambda i: part[i][1])
        keep.extend(part[i] for i in sorted({lo, hi}))
    return [*keep, rows[-1]]


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="milliseconds")


def points(rows: list[tuple]) -> list[dict]:
    return [{"ts": ts, "value": v} if ok else {"ts": ts, "value": None, "error": "read failed"} for ts, v, ok in rows]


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
        return {tag: points(thin(self.rows(tag, start, end), max_points)) for tag in tags}

    def rows(self, tag: str, start: datetime, end: datetime) -> list[tuple]:
        """Every (ts, value, ok) sample of one tag in the window, oldest first."""
        with self._lock:
            return self._db.execute(
                "SELECT ts, value, ok FROM samples WHERE tag = ? AND ts >= ? AND ts <= ? ORDER BY ts",
                (tag, _iso(start), _iso(end)),
            ).fetchall()

    def recorded_since(self, tags: list[str], since: datetime) -> bool:
        """True if every one of these tags has a sample newer than `since`, from this or another process."""
        with self._lock:
            return bool(tags) and all(
                self._db.execute("SELECT 1 FROM samples WHERE tag = ? AND ts > ? LIMIT 1", (t, _iso(since))).fetchone()
                for t in tags
            )

    def prune(self, now: datetime | None = None) -> int:
        cutoff = _iso((now or datetime.now(timezone.utc)) - self.retention)
        with self._lock:
            cur = self._db.execute("DELETE FROM samples WHERE ts < ?", (cutoff,))
            self._db.commit()
            return cur.rowcount

    def close(self) -> None:
        self._db.close()
