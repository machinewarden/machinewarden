import csv
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from machinewarden.audit import AuditLog
from machinewarden.history import HistoryBuffer


def test_audit_is_append_only(tmp_path):
    log = AuditLog(tmp_path / "audit.db")
    rid = log.request("agent", "read_tags", {"tag_ids": ["a"]}, "allow", "ok")
    log.result(rid, "agent", "read_tags", "ok", "1/1 read", {"a": 1})
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        log._db.execute("UPDATE audit SET outcome = 'allow'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        log._db.execute("DELETE FROM audit")
    assert len(log.query()) == 2


def test_audit_query_and_export(tmp_path):
    log = AuditLog(tmp_path / "audit.db")
    log.request("agent", "read_tags", {}, "allow", "ok")
    log.request("agent", "propose_write", {}, "deny", "out of range")
    assert [r["tool"] for r in log.query(outcome="deny")] == ["propose_write"]
    out = tmp_path / "audit.csv"
    assert log.export_csv(out) == 2
    rows = list(csv.DictReader(open(out)))
    assert rows[1]["reason"] == "out of range"


def test_history_query_and_prune(tmp_path):
    h = HistoryBuffer(tmp_path / "h.db", retention_days=7)
    now = datetime.now(timezone.utc)
    h.add({"a": 1.0, "b": None}, at=now - timedelta(minutes=5))
    h.add({"a": 2.0}, at=now - timedelta(minutes=1))
    h.add({"a": 0.5}, at=now - timedelta(days=8))
    res = h.query(["a", "b"], now - timedelta(minutes=10), now)
    assert [p["value"] for p in res["a"]] == [1.0, 2.0]
    assert res["b"][0]["value"] is None and "error" in res["b"][0]
    assert h.prune() == 1


def test_history_thinning(tmp_path):
    h = HistoryBuffer(tmp_path / "h.db")
    start = datetime.now(timezone.utc) - timedelta(hours=1)
    for i in range(100):
        h.add({"a": float(i)}, at=start + timedelta(seconds=i))
    res = h.query(["a"], start, start + timedelta(hours=1), max_points=10)["a"]
    assert len(res) == 10 and res[-1]["value"] == 99.0
