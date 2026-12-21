"""Read-only web console.

Shows live values, alarms and everything the AI agent has done. It reads the
gateway's history and audit databases and never connects to a PLC, so it is
safe to leave open on a factory PC.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from importlib import resources
from pathlib import Path
from typing import Any

from .config import Policy, Tag
from .gateway import alarm_state
from .history import thin

TREND_MINUTES = 10
TREND_POINTS = 120


def _ro(path: Path) -> sqlite3.Connection | None:
    if not path.exists():
        return None
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)


def _fmt_value(tag: Tag, v: float | None) -> str:
    if v is None:
        return "No reading"
    if tag.states and int(v) in tag.states and float(v).is_integer():
        return tag.states[int(v)]
    if tag.unit and tag.unit.lower() in ("parts", "count", "pcs", "items") or (float(v).is_integer() and abs(v) >= 100):
        return f"{int(v):,}"
    return f"{v:.1f}"


def _tag_label(policy: Policy, tag_id: str) -> str:
    tag = policy.tag(tag_id)
    return (tag.description if tag and tag.description else tag_id)


def _when(at: str | None) -> str:
    if not at:
        return "now"
    units = {"s": "second", "m": "minute", "h": "hour", "d": "day"}
    if at.startswith("-") and at[-1] in units:
        n = at[1:-1]
        return f"{n} {units[at[-1]]}{'' if n == '1' else 's'} ago"
    try:
        return datetime.fromisoformat(at.replace("Z", "+00:00")).strftime("%H:%M:%S")
    except ValueError:
        return at


def describe(policy: Policy, row: dict, result: dict | None) -> str:
    """Turn one audit request (and its result) into a sentence a plant manager can read."""
    tool, outcome, reason = row["tool"], row["outcome"], row["reason"]
    try:
        args = json.loads(row["args"] or "{}")
    except ValueError:
        args = {}
    if tool == "propose_write":
        tag = policy.tag(args.get("tag_id", ""))
        unit = f" {tag.unit}" if tag and tag.unit else ""
        value = args.get("value")
        shown = f"{value:g}" if isinstance(value, (int, float)) else value
        what = f"Proposed {_tag_label(policy, args.get('tag_id', '?')).lower()} {shown}{unit}"
        if outcome == "pending":
            return f"{what}. Recorded for a person to make at the machine; nothing was written."
        return f"{what}. Blocked: {reason}."
    if outcome == "deny":
        return f"Blocked: {reason}."
    ids = args.get("tag_ids") or []
    if tool == "read_tags":
        names = ", ".join(_tag_label(policy, t).lower() for t in ids[:3]) + (" and more" if len(ids) > 3 else "")
        return f"Read {len(ids)} live value{'s' if len(ids) != 1 else ''}: {names}."
    if tool == "read_history":
        return f"Read recent history for {len(ids)} value{'s' if len(ids) != 1 else ''}."
    if tool == "get_active_alarms":
        return f"Checked alarms ({result['reason'] if result else 'no result'})."
    if tool == "get_event_context":
        at = _when(args.get("at"))
        return f"Investigated what happened around {at}" + (f": {result['reason']}." if result else ".")
    if tool == "list_assets":
        return "Looked up which machines it can see."
    if tool == "list_tags":
        return "Listed the readings it is allowed to use."
    return f"{tool}: {reason}."


def _activity(policy: Policy, audit: sqlite3.Connection, limit: int = 40,
              tool: str | None = None, outcome: str | None = None) -> list[dict]:
    audit.row_factory = sqlite3.Row
    sql, params = "SELECT * FROM audit WHERE kind = 'request'", []
    if tool:
        sql += " AND tool = ?"
        params.append(tool)
    if outcome:
        sql += " AND outcome = ?"
        params.append(outcome)
    reqs = [dict(r) for r in audit.execute(sql + " ORDER BY seq DESC LIMIT ?", [*params, limit])]
    ids = [r["request_id"] for r in reqs]
    results = {}
    if ids:
        q = f"SELECT * FROM audit WHERE kind = 'result' AND request_id IN ({','.join('?' * len(ids))})"
        results = {r["request_id"]: dict(r) for r in audit.execute(q, ids)}
    return [{"ts": r["ts"], "client": r["client"], "tool": r["tool"], "outcome": r["outcome"],
             "text": describe(policy, r, results.get(r["request_id"]))} for r in reqs]


def recent_activity(policy: Policy, limit: int = 50, tool: str | None = None,
                    outcome: str | None = None) -> list[dict]:
    """Newest first. Empty if the gateway hasn't recorded anything yet."""
    audit = _ro(Path(policy.storage.path) / "audit.db")
    if audit is None:
        return []
    try:
        return _activity(policy, audit, limit, tool, outcome)
    finally:
        audit.close()


def build_state(policy: Policy, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(timezone.utc)
    data = Path(policy.storage.path)
    since = (now - timedelta(minutes=TREND_MINUTES)).isoformat(timespec="milliseconds")

    tags_out: list[dict] = []
    last_ts: str | None = None
    hist = _ro(data / "history.db")
    try:
        for tag in policy.tags:
            rows = []
            if hist:
                rows = hist.execute(
                    "SELECT ts, value FROM samples WHERE tag = ? AND ts >= ? ORDER BY ts", (tag.id, since)
                ).fetchall()
            rows = thin(rows, TREND_POINTS)
            latest = rows[-1] if rows else None
            value = latest[1] if latest else None
            if latest and (last_ts is None or latest[0] > last_ts):
                last_ts = latest[0]
            alarm = alarm_state(tag, value) if value is not None else None
            tags_out.append({
                "id": tag.id,
                "label": tag.description or tag.id,
                "asset": tag.asset or tag.source,
                "unit": tag.unit if not tag.states else None,
                "display": _fmt_value(tag, value),
                "value": value,
                "alarm": alarm,
                "access": tag.access,
                "limit": tag.alarm.high if tag.alarm and tag.alarm.high is not None else None,
                "trend": [v for _, v in rows],
                "coded": bool(tag.states),
            })
    finally:
        if hist:
            hist.close()

    activity: list[dict] = []
    counts = {"allow": 0, "deny": 0, "pending": 0}
    audit = _ro(data / "audit.db")
    try:
        if audit:
            audit.row_factory = sqlite3.Row
            activity = _activity(policy, audit, limit=40)
            day = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
            for outcome, n in audit.execute(
                    "SELECT outcome, COUNT(*) FROM audit WHERE kind = 'request' AND ts >= ? GROUP BY outcome", (day,)):
                counts[outcome] = n
    finally:
        if audit:
            audit.close()

    age = None
    if last_ts:
        age = (now - datetime.fromisoformat(last_ts)).total_seconds()
    receiving = age is not None and age < max(10.0, policy.history.poll_seconds * 4)
    # Without a current reading an alarm is unknown, not clear.
    unchecked = [t["label"] for t, tag in zip(tags_out, policy.tags)
                 if tag.alarm and (t["value"] is None or not receiving)]
    return {
        "now": now.isoformat(timespec="seconds"),
        "receiving": receiving,
        "last_sample_age": None if age is None else round(age, 1),
        "assets": sorted({t["asset"] for t in tags_out}),
        "tags": tags_out,
        "alarms": [{"label": t["label"], "message": t["alarm"]} for t in tags_out if t["alarm"]],
        "unchecked": unchecked,
        "activity": activity,
        "today": counts,
        "approvals": policy.approvals.channel,
    }


def create_app(policy: Policy):
    from starlette.applications import Starlette
    from starlette.responses import HTMLResponse, JSONResponse
    from starlette.routing import Route

    page = resources.files("machinewarden").joinpath("console.html").read_text()

    async def index(_):
        return HTMLResponse(page)

    async def state(_):
        return JSONResponse(build_state(policy), headers={"Cache-Control": "no-store"})

    return Starlette(routes=[Route("/", index), Route("/api/state", state)])


async def serve_console(policy: Policy, host: str = "127.0.0.1", port: int = 8080) -> None:
    import uvicorn

    config = uvicorn.Config(create_app(policy), host=host, port=port, log_level="warning")
    await uvicorn.Server(config).serve()
