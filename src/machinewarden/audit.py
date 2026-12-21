"""Append-only audit log in SQLite.

Each tool call writes a 'request' row (with the policy decision) before
anything runs, then a 'result' row afterwards. SQLite triggers abort any attempt
to update or delete a row. That guards against mistakes and against anything going
through Machinewarden, not against someone with write access to the file itself.
"""

from __future__ import annotations

import csv
import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SCHEMA = """
CREATE TABLE IF NOT EXISTS audit (
    seq         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          TEXT NOT NULL,
    request_id  TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('request', 'result')),
    client      TEXT NOT NULL,
    tool        TEXT NOT NULL,
    args        TEXT NOT NULL,
    outcome     TEXT NOT NULL,
    reason      TEXT NOT NULL,
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS audit_ts ON audit (ts);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""

COLUMNS = ["seq", "ts", "request_id", "kind", "client", "tool", "args", "outcome", "reason", "detail"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class AuditLog:
    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        if self.path != ":memory:":
            self._db.execute("PRAGMA journal_mode=WAL")  # lets the console read while we write
        self._db.executescript(_SCHEMA)
        self._lock = threading.Lock()

    def _insert(self, **row: Any) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO audit (ts, request_id, kind, client, tool, args, outcome, reason, detail) "
                "VALUES (:ts, :request_id, :kind, :client, :tool, :args, :outcome, :reason, :detail)",
                row,
            )
            self._db.commit()

    def request(self, client: str, tool: str, args: dict, outcome: str, reason: str) -> str:
        request_id = uuid.uuid4().hex[:12]
        self._insert(
            ts=_now(), request_id=request_id, kind="request", client=client, tool=tool,
            args=json.dumps(args, default=str), outcome=outcome, reason=reason, detail=None,
        )
        return request_id

    def result(self, request_id: str, client: str, tool: str, outcome: str, reason: str, detail: Any = None) -> None:
        self._insert(
            ts=_now(), request_id=request_id, kind="result", client=client, tool=tool, args="{}",
            outcome=outcome, reason=reason,
            detail=None if detail is None else json.dumps(detail, default=str)[:20000],
        )

    def query(
        self, since: str | None = None, tool: str | None = None, outcome: str | None = None, limit: int = 200
    ) -> list[dict]:
        sql = "SELECT * FROM audit WHERE 1=1"
        params: list[Any] = []
        if since:
            sql += " AND ts >= ?"
            params.append(since)
        if tool:
            sql += " AND tool = ?"
            params.append(tool)
        if outcome:
            sql += " AND outcome = ?"
            params.append(outcome)
        sql += " ORDER BY seq DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._db.execute(sql, params).fetchall()
        return [dict(zip(COLUMNS, r)) for r in rows]

    def export_csv(self, out: str | Path) -> int:
        with self._lock:
            rows = self._db.execute("SELECT * FROM audit ORDER BY seq").fetchall()
        with open(out, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(COLUMNS)
            w.writerows(rows)
        return len(rows)

    def close(self) -> None:
        self._db.close()
