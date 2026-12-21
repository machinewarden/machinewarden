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
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .audit import AuditLog
from .config import Policy, Tag
from .connectors import Connector, build_connectors
from .history import HistoryBuffer, points, thin
from .policy import Decision, PolicyEngine

log = logging.getLogger(__name__)

# get_event_context goes straight into an AI's context window, so its size is capped whatever the window.
CONTEXT_POINTS = 600
CONTEXT_TRANSITIONS = 100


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
        try:
            return _now() - timedelta(**{unit: n})
        except OverflowError:
            raise ValueError(f"{v} is too far back") from None
    dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _usable(v: Any) -> Any:
    """NaN and infinity are not readings: they would slip past every alarm limit."""
    return None if isinstance(v, float) and not math.isfinite(v) else v


def _numeric(v: Any) -> bool:
    return isinstance(v, (bool, int, float))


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
        self._pollers: list[asyncio.Task] = []
        self._not_recorded: set[str] = set()  # tags holding text or other values history can't keep

    # -- lifecycle -------------------------------------------------------
    async def start(self, poll: bool | None = None) -> None:
        for name, conn in self.connectors.items():
            try:
                await conn.connect()
            except Exception as exc:
                log.warning("source %s not reachable yet (%s); will retry on demand", name, exc)
        if poll if poll is not None else self.policy.history.enabled:
            # One loop per source, so an unreachable machine doesn't hold up the others.
            self._pollers = [asyncio.create_task(self._poll_loop(name), name=f"machinewarden-history-{name}")
                             for name in self.connectors]

    async def stop(self) -> None:
        for task in self._pollers:
            task.cancel()
        await asyncio.gather(*self._pollers, return_exceptions=True)
        self._pollers = []
        for conn in self.connectors.values():
            await conn.close()

    async def _poll_once(self, source: str) -> None:
        tag_ids = [t.id for t in self.policy.tags if t.source == source and t.id not in self._not_recorded]
        # The demo, or a second AI app, may already be recording to the same place. Don't ask the PLC twice.
        recent = _now() - timedelta(seconds=self.policy.history.poll_seconds * 0.9)
        if not tag_ids or self.history.recorded_since(tag_ids, recent):
            if not self.connectors[source].connected:  # still keep our own link up, for live reads
                async with self._locks[source]:
                    await self.connectors[source].connect()
            return
        values = await self._read_raw(tag_ids)
        for tid, v in values.items():
            if v is not None and not _numeric(v):
                log.info("%s holds %s, not a number, so it can be read live but has no history", tid, type(v).__name__)
                self._not_recorded.add(tid)
        self.history.add({k: v for k, v in values.items() if k not in self._not_recorded})

    async def _poll_loop(self, source: str) -> None:
        last_prune = _now()
        while True:
            try:
                await self._poll_once(source)
                if _now() - last_prune > timedelta(hours=1):
                    self.history.prune()
                    last_prune = _now()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # never let the poller die
                log.warning("history poll of %s failed: %s", source, exc)
            # The jitter stops two processes that started together from polling in step forever.
            await asyncio.sleep(self.policy.history.poll_seconds * random.uniform(0.95, 1.05))

    # -- internals -------------------------------------------------------
    async def _read_raw(self, tag_ids: list[str]) -> dict[str, Any]:
        by_source: dict[str, list[Tag]] = {}
        for tid in tag_ids:
            tag = self.policy.tag(tid)
            assert tag is not None
            by_source.setdefault(tag.source, []).append(tag)

        async def read(source: str, tags: list[Tag]) -> dict[str, Any]:
            async with self._locks[source]:
                return await self.connectors[source].read(tags)

        out: dict[str, Any] = {}
        for values in await asyncio.gather(*(read(s, t) for s, t in by_source.items())):
            out.update({k: _usable(v) for k, v in values.items()})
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
        n = sum(len(s) for s in series.values())
        self.audit.result(rid, self.client, "read_history", "ok", f"{n} points", None)
        result = {
            "start": t_start.isoformat(timespec="seconds"),
            "end": t_end.isoformat(timespec="seconds"),
            "poll_seconds": self.policy.history.poll_seconds,
            "series": series,
        }
        text = [t for t in tag_ids if t in self._not_recorded]
        if text:
            result["no_history"] = text
            result["note"] = "Tags in no_history hold text, which isn't recorded. Use read_tags for their live value."
        return result

    async def get_active_alarms(self) -> dict:
        alarm_tags = [t.id for t in self.policy.tags if t.alarm]
        if not alarm_tags:
            rid = self.audit.request(self.client, "get_active_alarms", {}, "allow", "no alarm tags configured")
            self.audit.result(rid, self.client, "get_active_alarms", "ok", "0 active", None)
            return {"active": [], "checked": 0, "not_checked": [], "note": "no alarms are configured in the policy"}
        decision = self.engine.check_read(alarm_tags, self.client)
        if not decision.allowed:
            return self._deny("get_active_alarms", {}, decision)
        rid = self.audit.request(self.client, "get_active_alarms", {}, "allow", decision.reason)
        values = await self._read_raw(alarm_tags)
        active = []
        not_checked = [tid for tid in alarm_tags if values.get(tid) is None]
        for tid in alarm_tags:
            tag = self.policy.tag(tid)
            assert tag is not None
            msg = alarm_state(tag, values.get(tid))
            if msg:
                active.append({"tag": tid, "value": _clean(values.get(tid)), "message": msg})
        summary = f"{len(active)} active" + (f", {len(not_checked)} could not be checked" if not_checked else "")
        self.audit.result(rid, self.client, "get_active_alarms", "partial" if not_checked else "ok", summary, active)
        result = {"active": active, "checked": len(alarm_tags) - len(not_checked), "not_checked": not_checked,
                  "ts": _now().isoformat(timespec="seconds")}
        if not_checked:
            result["warning"] = ("The tags in not_checked could not be read, so whether they are in alarm is unknown. "
                                 "Do not report that there are no alarms.")
        return result

    async def get_event_context(self, at: str | None = None, minutes_before: float = 10, minutes_after: float = 5,
                                asset: str | None = None) -> dict:
        """Everything an agent needs to explain what happened around a moment:
        history for every tag on the asset, plus when each alarm started and cleared."""
        tags = [t for t in self.policy.tags if not asset or (t.asset or t.source) == asset]
        # Within the tag limit, alarm tags come first: they are what explains a stoppage.
        tags.sort(key=lambda t: t.alarm is None)
        left_out = [t.id for t in tags[self.policy.limits.max_tags_per_read:]]
        tags = tags[: self.policy.limits.max_tags_per_read]
        tag_ids = [t.id for t in tags]
        args = {"at": at, "minutes_before": minutes_before, "minutes_after": minutes_after, "asset": asset}
        if not tag_ids:
            return self._deny("get_event_context", args, Decision.deny(f"no tags for asset '{asset}'"))
        decision = self.engine.check_read(tag_ids, self.client)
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
        # In a thread: a long window is a lot of rows, and live reads shouldn't wait for it.
        found = await asyncio.to_thread(self._summarise, tags, start, end)
        transitions = found["alarm_transitions"]
        n = len(transitions)
        notes = ["Values are polled samples; short events between polls may be missed.",
                 "series is thinned to the low and high points; use read_history on fewer tags or a shorter window "
                 "for more detail. summary and alarm_transitions use every sample."]
        if n > CONTEXT_TRANSITIONS:  # keep the ones nearest the moment asked about
            transitions.sort(key=lambda e: abs(datetime.fromisoformat(e["ts"]) - center))
            found["alarm_transitions"] = sorted(transitions[:CONTEXT_TRANSITIONS], key=lambda e: e["ts"])
            notes.append(f"Only the {CONTEXT_TRANSITIONS} alarm transitions nearest the requested time are shown, "
                         f"of {n}.")
        if left_out:
            notes.append("tags_left_out were over the policy's max_tags_per_read; ask about one asset, or use "
                         "read_history for them.")
        self.audit.result(rid, self.client, "get_event_context", "ok", f"{n} alarm transitions", None)
        return {
            "window": {"start": start.isoformat(timespec="seconds"), "end": end.isoformat(timespec="seconds")},
            **found,
            **({"tags_left_out": left_out} if left_out else {}),
            "note": " ".join(notes),
        }

    def _summarise(self, tags: list[Tag], start: datetime, end: datetime) -> dict[str, Any]:
        per_tag = min(max(CONTEXT_POINTS // len(tags), 10), self.policy.limits.max_history_points)
        transitions: list[dict] = []
        summary: dict[str, dict] = {}
        series: dict[str, list[dict]] = {}
        no_data: list[str] = []
        for tag in tags:
            rows = self.history.rows(tag.id, start, end)
            vals = [v for _, v, _ in rows if v is not None]
            if not vals:
                no_data.append(tag.id)
            else:
                summary[tag.id] = {"min": round(min(vals), 3), "max": round(max(vals), 3),
                                   "first": round(vals[0], 3), "last": round(vals[-1], 3), "samples": len(rows)}
                if len(vals) < len(rows):
                    summary[tag.id]["failed_reads"] = len(rows) - len(vals)
            series[tag.id] = [{**p, "value": _clean(p["value"])} for p in points(thin(rows, per_tag))]
            if tag.alarm:
                prev = None
                for ts, value, _ in rows:
                    if value is None:
                        continue
                    state = alarm_state(tag, value) is not None
                    if prev is not None and state != prev:
                        transitions.append({"ts": ts, "tag": tag.id,
                                            "event": "alarm_started" if state else "alarm_cleared", "value": value})
                    prev = state
        transitions.sort(key=lambda e: e["ts"])
        return {"alarm_transitions": transitions, "summary": summary, "no_readings": no_data, "series": series}

    async def propose_write(self, tag_id: str, value: float, reason: str) -> dict:
        """Validate a setpoint change. This version never writes to a PLC:
        a valid request is logged as pending for a person to act on."""
        args = {"tag_id": tag_id, "value": value, "reason": reason}
        current = None
        decision = self.engine.check_proposal(tag_id, self.client)
        if decision.allowed:
            current = (await self._read_raw([tag_id])).get(tag_id)
            current = float(current) if _numeric(current) else None
            decision = self.engine.check_write(tag_id, float(value), current)
            if decision.outcome == "pending":
                self.engine.record_proposal(tag_id)
        rid = self.audit.request(self.client, "propose_write", {**args, "current": current},
                                 decision.outcome, decision.reason)
        return {"outcome": decision.outcome, "reason": decision.reason, "request_id": rid,
                "current_value": current, "written": False}

    def close(self) -> None:
        self.audit.close()
        self.history.close()
