"""The gateway: the only path from an agent to a machine.

Every public method follows the same order:
  1. ask the policy engine
  2. write the decision to the audit log
  3. only if allowed, do the (read-only) work
  4. write the result to the audit log
"""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .audit import AuditLog
from .config import Policy, Tag
from .connectors import Connector, build_connectors
from .history import HistoryBuffer
from .policy import Decision, PolicyEngine

log = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _clean(v: Any) -> Any:
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float)):
        if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
            return None
        return round(float(v), 4) if isinstance(v, float) else v
    return str(v)


def parse_time(value: str | None, default: datetime) -> datetime:
    if not value:
        return default
    v = value.strip()
    if v.startswith("-") and v[-1] in "smhd":  # relative, e.g. -30m
        n = float(v[1:-1])
        unit = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}[v[-1]]
        return _now() - timedelta(**{unit: n})
    dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def alarm_state(tag: Tag, value: Any) -> str | None:
    """Return an alarm message if the value is in alarm, else None."""
    a = tag.alarm
    if a is None or value is None:
        return None
    hit = False
    if a.equals is not None:
        hit = bool(value) == a.equals if isinstance(a.equals, bool) else value == a.equals
    if a.not_equals is not None:
        hit = hit or (bool(value) != a.not_equals if isinstance(a.not_equals, bool) else value != a.not_equals)
    if a.high is not None and isinstance(value, (int, float)) and value >= a.high:
        hit = True
    if a.low is not None and isinstance(value, (int, float)) and value <= a.low:
        hit = True
    if not hit:
        return None
    if a.message:
        return a.message
    unit = f" {tag.unit}" if tag.unit else ""
    return f"{tag.id} = {_clean(value)}{unit}"


class Gateway:
    def __init__(
        self,
        policy: Policy,
        client_name: str = "agent",
        audit: AuditLog | None = None,
        history: HistoryBuffer | None = None,
        connectors: dict[str, Connector] | None = None,
    ):
        self.policy = policy
        self.client = client_name
        data = Path(policy.storage.path)
        self.audit = audit or AuditLog(data / "audit.db")
        self.history = history or HistoryBuffer(data / "history.db", policy.history.retention_days)
        self.engine = PolicyEngine(policy)
        self.connectors = connectors or build_connectors(policy)
        self._locks = {name: asyncio.Lock() for name in self.connectors}
        self._poller: asyncio.Task | None = None

    # -- lifecycle -------------------------------------------------------
    async def start(self, poll: bool | None = None) -> None:
        for name, conn in self.connectors.items():
            try:
                await conn.connect()
            except Exception as exc:
                log.warning("source %s not reachable yet (%s); will retry on demand", name, exc)
        if poll if poll is not None else self.policy.history.enabled:
            self._poller = asyncio.create_task(self._poll_loop(), name="machinewarden-history")

    async def stop(self) -> None:
        if self._poller:
            self._poller.cancel()
            try:
                await self._poller
            except asyncio.CancelledError:
                pass
        for conn in self.connectors.values():
            await conn.close()

    async def _poll_loop(self) -> None:
        last_prune = _now()
        while True:
            try:
                values = await self._read_raw([t.id for t in self.policy.tags])
                self.history.add({k: (float(v) if v is not None else None) for k, v in values.items()})
                if _now() - last_prune > timedelta(hours=1):
                    self.history.prune()
                    last_prune = _now()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # never let the poller die
                log.warning("history poll failed: %s", exc)
            await asyncio.sleep(self.policy.history.poll_seconds)

    # -- internals -------------------------------------------------------
    async def _read_raw(self, tag_ids: list[str]) -> dict[str, Any]:
        by_source: dict[str, list[Tag]] = {}
        for tid in tag_ids:
            tag = self.policy.tag(tid)
            assert tag is not None
            by_source.setdefault(tag.source, []).append(tag)
        out: dict[str, Any] = {}
        for source, tags in by_source.items():
            async with self._locks[source]:
                out.update(await self.connectors[source].read(tags))
        return out

    def _deny(self, tool: str, args: dict, decision: Decision) -> dict:
        self.audit.request(self.client, tool, args, decision.outcome, decision.reason)
        return {"outcome": decision.outcome, "reason": decision.reason}

    # -- tools -----------------------------------------------------------
    async def list_assets(self) -> dict:
        rid = self.audit.request(self.client, "list_assets", {}, "allow", "metadata only")
        assets: dict[str, dict] = {}
        for tag in self.policy.tags:
            key = tag.asset or tag.source
            a = assets.setdefault(key, {"asset": key, "tags": 0, "writable_tags": 0, "sources": set()})
            a["tags"] += 1
            a["writable_tags"] += tag.access == "write"
            a["sources"].add(tag.source)
        result = {
            "assets": [
                {**a, "sources": sorted(a["sources"]),
                 "connected": all(self.connectors[s].connected for s in a["sources"])}
                for a in assets.values()
            ]
        }
        self.audit.result(rid, self.client, "list_assets", "ok", "listed", {"count": len(assets)})
        return result

    async def list_tags(self, asset: str | None = None) -> dict:
        rid = self.audit.request(self.client, "list_tags", {"asset": asset}, "allow", "metadata only")
        tags = []
        for t in self.policy.tags:
            if asset and (t.asset or t.source) != asset:
                continue
            item: dict[str, Any] = {"id": t.id, "asset": t.asset or t.source, "access": t.access}
            if t.description:
                item["description"] = t.description
            if t.unit:
                item["unit"] = t.unit
            if t.bounds:
                item["bounds"] = t.bounds.model_dump(exclude_none=True)
            if t.alarm:
                item["alarm"] = t.alarm.model_dump(exclude_none=True)
            if t.states:
                item["states"] = {str(k): v for k, v in t.states.items()}
            tags.append(item)
        self.audit.result(rid, self.client, "list_tags", "ok", "listed", {"count": len(tags)})
        return {"tags": tags}

    async def read_tags(self, tag_ids: list[str]) -> dict:
        args = {"tag_ids": tag_ids}
        decision = self.engine.check_read(tag_ids, self.client)
        if not decision.allowed:
            return self._deny("read_tags", args, decision)
        rid = self.audit.request(self.client, "read_tags", args, "allow", decision.reason)
        values = await self._read_raw(tag_ids)
        ts = _now().isoformat(timespec="seconds")
        out = {}
        for tid in tag_ids:
            tag = self.policy.tag(tid)
            assert tag is not None
            v = values.get(tid)
            item: dict[str, Any] = {"value": _clean(v), "ts": ts}
            if tag.unit:
                item["unit"] = tag.unit
            if v is None:
                item["error"] = "could not read from source"
            elif tag.states and isinstance(v, (int, float)) and int(v) in tag.states:
                item["state"] = tag.states[int(v)]
            msg = alarm_state(tag, v)
            if msg:
                item["alarm"] = msg
            out[tid] = item
        failed = sum(1 for i in out.values() if "error" in i)
        self.audit.result(rid, self.client, "read_tags", "ok" if not failed else "partial",
                          f"{len(out) - failed}/{len(out)} read", {k: i["value"] for k, i in out.items()})
        return {"values": out}

    async def read_history(self, tag_ids: list[str], start: str | None = None, end: str | None = None) -> dict:
        args = {"tag_ids": tag_ids, "start": start, "end": end}
        decision = self.engine.check_read(tag_ids, self.client)
        if not decision.allowed:
            return self._deny("read_history", args, decision)
        try:
            t_end = parse_time(end, _now())
            t_start = parse_time(start, t_end - timedelta(minutes=30))
        except (ValueError, KeyError) as exc:
            return self._deny("read_history", args, Decision.deny(f"bad time format: {exc}; use ISO 8601 or e.g. -30m"))
        if t_start >= t_end:
            return self._deny("read_history", args, Decision.deny("start must be before end"))
        rid = self.audit.request(self.client, "read_history", args, "allow", decision.reason)
        series = self.history.query(tag_ids, t_start, t_end, self.policy.limits.max_history_points)
        points = sum(len(s) for s in series.values())
        self.audit.result(rid, self.client, "read_history", "ok", f"{points} points", None)
        return {
            "start": t_start.isoformat(timespec="seconds"),
            "end": t_end.isoformat(timespec="seconds"),
            "poll_seconds": self.policy.history.poll_seconds,
            "series": series,
        }

    async def get_active_alarms(self) -> dict:
        alarm_tags = [t.id for t in self.policy.tags if t.alarm]
        if not alarm_tags:
            rid = self.audit.request(self.client, "get_active_alarms", {}, "allow", "no alarm tags configured")
            self.audit.result(rid, self.client, "get_active_alarms", "ok", "0 active", None)
            return {"active": [], "note": "no alarms are configured in the policy"}
        decision = self.engine.check_read(alarm_tags, self.client)
        if not decision.allowed:
            return self._deny("get_active_alarms", {}, decision)
        rid = self.audit.request(self.client, "get_active_alarms", {}, "allow", decision.reason)
        values = await self._read_raw(alarm_tags)
        active = []
        for tid in alarm_tags:
            tag = self.policy.tag(tid)
            assert tag is not None
            msg = alarm_state(tag, values.get(tid))
            if msg:
                active.append({"tag": tid, "value": _clean(values.get(tid)), "message": msg})
        self.audit.result(rid, self.client, "get_active_alarms", "ok", f"{len(active)} active", active)
        return {"active": active, "checked": len(alarm_tags), "ts": _now().isoformat(timespec="seconds")}

    async def get_event_context(self, at: str | None = None, minutes_before: float = 10, minutes_after: float = 5,
                                asset: str | None = None) -> dict:
        """Everything an agent needs to explain what happened around a moment:
        history for every tag on the asset, plus when each alarm started and cleared."""
        tags = [t for t in self.policy.tags if not asset or (t.asset or t.source) == asset]
        tag_ids = [t.id for t in tags]
        args = {"at": at, "minutes_before": minutes_before, "minutes_after": minutes_after, "asset": asset}
        if not tag_ids:
            return self._deny("get_event_context", args, Decision.deny(f"no tags for asset '{asset}'"))
        decision = self.engine.check_read(tag_ids[: self.policy.limits.max_tags_per_read], self.client)
        if not decision.allowed:
            return self._deny("get_event_context", args, decision)
        try:
            center = parse_time(at, _now())
        except (ValueError, KeyError) as exc:
            return self._deny("get_event_context", args, Decision.deny(f"bad time format: {exc}"))
        minutes_before = min(max(minutes_before, 0), 240)
        minutes_after = min(max(minutes_after, 0), 240)
        start, end = center - timedelta(minutes=minutes_before), center + timedelta(minutes=minutes_after)
        rid = self.audit.request(self.client, "get_event_context", args, "allow", decision.reason)
        series = self.history.query(tag_ids, start, end, self.policy.limits.max_history_points)
        transitions = []
        for tag in tags:
            if not tag.alarm:
                continue
            prev = None
            for p in series.get(tag.id, []):
                state = alarm_state(tag, p["value"]) is not None if p["value"] is not None else prev
                if prev is not None and state != prev:
                    transitions.append({"ts": p["ts"], "tag": tag.id,
                                        "event": "alarm_started" if state else "alarm_cleared",
                                        "value": p["value"]})
                prev = state
        transitions.sort(key=lambda e: e["ts"])
        summary = {}
        for tid, pts in series.items():
            vals = [p["value"] for p in pts if isinstance(p["value"], (int, float)) and not isinstance(p["value"], bool)]
            if vals:
                summary[tid] = {"min": round(min(vals), 3), "max": round(max(vals), 3),
                                "first": round(vals[0], 3), "last": round(vals[-1], 3), "points": len(pts)}
        self.audit.result(rid, self.client, "get_event_context", "ok", f"{len(transitions)} alarm transitions", None)
        return {
            "window": {"start": start.isoformat(timespec="seconds"), "end": end.isoformat(timespec="seconds")},
            "alarm_transitions": transitions,
            "summary": summary,
            "series": series,
            "note": "Values are polled samples; short events between polls may be missed.",
        }

    async def propose_write(self, tag_id: str, value: float, reason: str) -> dict:
        """Validate a setpoint change. This version never writes to a PLC:
        a valid request is logged as pending for a person to act on."""
        args = {"tag_id": tag_id, "value": value, "reason": reason}
        current = None
        tag = self.policy.tag(tag_id)
        if tag is not None and tag.access == "write":
            current = (await self._read_raw([tag_id])).get(tag_id)
            current = float(current) if isinstance(current, (int, float)) else None
        decision = self.engine.check_write(tag_id, float(value), current)
        rid = self.audit.request(self.client, "propose_write", {**args, "current": current},
                                 decision.outcome, decision.reason)
        return {"outcome": decision.outcome, "reason": decision.reason, "request_id": rid,
                "current_value": current, "written": False}

    def close(self) -> None:
        self.audit.close()
        self.history.close()
