from datetime import datetime, timedelta, timezone

from machinewarden.audit import AuditLog
from machinewarden.console import build_state
from machinewarden.history import HistoryBuffer

from .conftest import make_policy


def _policy(tmp_path):
    p = make_policy(storage=str(tmp_path))
    p.tag("line1.running").states = {0: "Stopped", 1: "Running"}
    return p


def test_empty_state_does_not_crash(tmp_path):
    s = build_state(_policy(tmp_path))
    assert s["receiving"] is False and s["last_sample_age"] is None
    assert s["activity"] == [] and len(s["tags"]) == 7


def test_values_alarms_and_states(tmp_path):
    policy = _policy(tmp_path)
    now = datetime.now(timezone.utc)
    h = HistoryBuffer(tmp_path / "history.db")
    h.add({"line1.speed": 24.0, "line1.temp": 60.0, "line1.running": 1.0, "line1.fault": 0.0}, at=now - timedelta(seconds=4))
    h.add({"line1.speed": 0.0, "line1.temp": 85.0, "line1.running": 0.0, "line1.fault": 3.0}, at=now - timedelta(seconds=1))
    s = build_state(policy, now)
    tags = {t["id"]: t for t in s["tags"]}
    assert s["receiving"] is True
    assert tags["line1.running"]["display"] == "Stopped" and tags["line1.running"]["alarm"] == "Line 1 stopped"
    assert tags["line1.temp"]["alarm"] and tags["line1.temp"]["trend"] == [60.0, 85.0]
    assert tags["line1.current"]["display"] == "No reading"
    assert {a["message"] for a in s["alarms"]} >= {"Line 1 stopped"}


def test_activity_is_plain_english(tmp_path):
    policy = _policy(tmp_path)
    log = AuditLog(tmp_path / "audit.db")
    rid = log.request("claude-desktop", "read_tags", {"tag_ids": ["line1.speed", "line1.temp"]}, "allow", "ok")
    log.result(rid, "claude-desktop", "read_tags", "ok", "2/2 read")
    log.request("claude-desktop", "propose_write", {"tag_id": "line1.setpoint", "value": 28, "reason": "x"},
                "pending", "no approval channel")
    log.request("claude-desktop", "propose_write", {"tag_id": "line1.setpoint", "value": 45, "reason": "x"},
                "deny", "45 is outside the allowed range 5 to 40 m/min")
    log.request("claude-desktop", "get_event_context", {"at": "-20s"}, "allow", "ok")
    s = build_state(policy)
    texts = [a["text"] for a in s["activity"]]
    assert texts[0].startswith("Investigated what happened around 20 seconds ago")
    assert "Recorded for a person to make at the machine; nothing was written" in texts[2]
    assert texts[1].endswith("Blocked: 45 is outside the allowed range 5 to 40 m/min.")
    assert texts[3].startswith("Read 2 live values")
    assert s["today"] == {"allow": 2, "deny": 1, "pending": 1}
