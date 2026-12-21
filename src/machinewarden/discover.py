"""Find what a PLC offers and draft a policy for it.

Discovery only browses and reads. It never writes, and the draft policy it
produces marks every tag read-only, even ones the PLC itself would accept
writes to. Trimming the draft down to what the AI should see is up to you.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from .errors import UserError


@dataclass
class Found:
    node: str                    # OPC UA node id, or "" for Modbus
    path: list[str]              # browse path below Objects, e.g. ["Line1", "Motor.Temp"]
    value: Any = None
    data_type: str | None = None
    unit: str | None = None
    description: str | None = None
    writable_on_plc: bool = False
    register: int | None = None  # Modbus
    register_type: str | None = None


@dataclass
class Discovery:
    kind: str                    # "opcua" | "modbus"
    target: str                  # endpoint or host:port
    found: list[Found] = field(default_factory=list)
    truncated: bool = False
    skipped: int = 0


# --------------------------------------------------------------------------- OPC UA
_TYPE_NAMES = {1: "Boolean", 2: "SByte", 3: "Byte", 4: "Int16", 5: "UInt16", 6: "Int32", 7: "UInt32", 8: "Int64",
               9: "UInt64", 10: "Float", 11: "Double", 12: "String", 13: "DateTime"}
_NUMERIC = {1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11}


async def discover_opcua(endpoint: str, max_nodes: int = 2000, max_depth: int = 8, timeout: float = 8.0) -> Discovery:
    from asyncua import Client, ua

    result = Discovery("opcua", endpoint)
    client = Client(url=endpoint, timeout=timeout)
    try:
        await asyncio.wait_for(client.connect(), timeout + 2)
    except Exception as exc:
        if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
            msg = f"no reply within {timeout + 2:g} seconds"
        elif isinstance(exc, ConnectionRefusedError):
            msg = "nothing is answering on that port"
        elif isinstance(exc, OSError) and getattr(exc, "errno", None) in (-2, -3, 8, 11001):
            msg = "that address can't be found"
        else:
            msg = str(exc) or type(exc).__name__
        hint = ""
        if "BadSecurity" in msg or "BadIdentity" in msg or "BadUserAccess" in msg:
            hint = ("\nThis server seems to require a login or encryption, which this version of Machinewarden "
                    "can't do yet (it's next on the roadmap). For now, try a test server or an anonymous endpoint.")
        raise UserError(
            f"Couldn't connect to {endpoint}: {msg}.\n"
            "Check the address and port (OPC UA usually uses 4840), that the PC can reach the PLC's network, "
            f"and that the PLC's OPC UA server is switched on.{hint}"
        ) from None

    try:
        seen: set[str] = set()
        queue: list[tuple[Any, list[str], int]] = [(client.nodes.objects, [], 0)]
        while queue:
            node, path, depth = queue.pop(0)
            try:
                children = await node.get_children()
            except Exception:
                continue
            for child in children:
                nid = child.nodeid.to_string()
                if nid in seen or child.nodeid.NamespaceIndex == 0:  # skip the standard Server/Types folders
                    continue
                seen.add(nid)
                try:
                    cls = await child.read_node_class()
                    name = (await child.read_display_name()).Text or (await child.read_browse_name()).Name
                except Exception:
                    result.skipped += 1
                    continue
                here = [*path, name]
                if cls == ua.NodeClass.Variable:
                    if name == "EngineeringUnits":  # a property describing its parent, not a reading
                        continue
                    if len(result.found) >= max_nodes:
                        result.truncated = True
                        return result
                    result.found.append(await _describe_variable(child, nid, here, ua))
                    if depth < max_depth:
                        queue.append((child, here, depth + 1))  # some servers nest variables under variables
                elif cls == ua.NodeClass.Object and depth < max_depth:
                    queue.append((child, here, depth + 1))
        return result
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def _describe_variable(var, nid: str, path: list[str], ua) -> Found:
    f = Found(node=nid, path=path)
    try:
        f.value = await var.read_value()
    except Exception:
        f.value = None
    try:
        vt = await var.read_data_type_as_variant_type()
        f.data_type = _TYPE_NAMES.get(int(vt.value), vt.name)
    except Exception:
        pass
    try:
        access = (await var.read_attribute(ua.AttributeIds.UserAccessLevel)).Value.Value
        f.writable_on_plc = bool(int(access) & int(ua.AccessLevel.CurrentWrite.mask))
    except Exception:
        pass
    try:
        desc = (await var.read_description()).Text
        if desc and desc != path[-1]:
            f.description = desc
    except Exception:
        pass
    try:
        for prop in await var.get_properties():
            if (await prop.read_browse_name()).Name == "EngineeringUnits":
                eu = await prop.read_value()
                text = getattr(getattr(eu, "DisplayName", None), "Text", None)
                if text:
                    f.unit = text
    except Exception:
        pass
    return f


# --------------------------------------------------------------------------- Modbus
async def discover_modbus(host: str, port: int = 502, unit_id: int = 1, start: int = 0, count: int = 100,
                          kinds: tuple[str, ...] = ("holding", "input", "coil", "discrete"),
                          timeout: float = 3.0) -> Discovery:
    from pymodbus.client import AsyncModbusTcpClient

    result = Discovery("modbus", f"{host}:{port}")
    client = AsyncModbusTcpClient(host, port=port, timeout=timeout, retries=0)
    if not await client.connect():
        client.close()
        raise UserError(
            f"Couldn't connect to Modbus device at {host}:{port}.\n"
            "Check the IP address and port (Modbus TCP usually uses 502), and that this PC can reach the device's network."
        )
    readers = {
        "holding": client.read_holding_registers, "input": client.read_input_registers,
        "coil": client.read_coils, "discrete": client.read_discrete_inputs,
    }
    try:
        for kind in kinds:
            fn = readers[kind]
            for addr in range(start, start + count):
                try:
                    rr = await fn(addr, count=1, device_id=unit_id)
                except Exception:
                    continue
                if rr.isError():
                    continue
                value = bool(rr.bits[0]) if kind in ("coil", "discrete") else rr.registers[0]
                result.found.append(Found(node="", path=[f"{kind}_{addr}"], value=value,
                                          data_type="Boolean" if kind in ("coil", "discrete") else "UInt16",
                                          register=addr, register_type=kind))
    finally:
        client.close()
    return result


# --------------------------------------------------------------------------- drafting a policy
def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    return s or "value"


def tag_id(path: list[str]) -> str:
    """["Line1", "Motor.Temp"] -> "line1.motor.temp" """
    parts: list[str] = []
    for p in path:
        parts.extend(_slug(x) for x in re.split(r"[./]", p) if x)
    return ".".join(parts) or "value"


def humanize(name: str) -> str:
    """'Conveyor.SpeedSetpoint' -> 'Conveyor speed setpoint'; keeps acronyms like PLC or VFD."""
    words: list[str] = []
    for chunk in re.split(r"[._\-/\s]+", name):
        words += re.findall(r"[A-Z]{2,}(?=[A-Z][a-z]|\d|$)|[A-Z]?[a-z]+|[A-Z]+|\d+", chunk)
    if not words:
        return name
    out = [w if (w.isupper() and len(w) > 1) else w.lower() for w in words]
    out[0] = out[0][0].upper() + out[0][1:]
    return " ".join(out)


_MODBUS_NAMES = {"holding": "Holding register", "input": "Input register", "coil": "Coil", "discrete": "Discrete input"}


def _q(s: Any) -> str:
    return json.dumps(str(s))  # a JSON string is a valid YAML double-quoted scalar


def _show(v: Any) -> str:
    if isinstance(v, float):
        return f"{v:.4g}"
    s = str(v)
    return s if len(s) <= 24 else s[:21] + "..."


def draft_policy(d: Discovery, source_name: str = "plc1", unit_id: int = 1) -> str:
    now = datetime.now().strftime("%d %b %Y %H:%M")
    lines = [
        f"# Draft policy written by `machinewarden discover` on {now}",
        f"# from {d.target}.",
        "#",
        "# 1. Delete every tag the AI shouldn't see. Anything you remove is invisible to it.",
        "# 2. Give the tags you keep short, clear descriptions and units.",
        "# 3. Add alarms and state names where they help, e.g.",
        "#      alarm: { high: 80, message: \"Motor temperature high\" }",
        "#      states: { 0: Stopped, 1: Running }",
        "# 4. Check it:  machinewarden check --policy <this file>",
        "#",
        "# Every tag here is read-only. Tags marked 'writable on the PLC' would accept writes from other",
        "# software, but Machinewarden never writes. Only add `access: write` (with bounds) if you want",
        "# the AI to be able to PROPOSE changes for a person to make.",
        "",
        "sources:",
        f"  {source_name}:",
    ]
    if d.kind == "opcua":
        lines += ["    type: opcua", f"    endpoint: {_q(d.target)}"]
    else:
        host, port = d.target.rsplit(":", 1)
        lines += ["    type: modbus", f"    host: {_q(host)}", f"    port: {port}", f"    unit_id: {unit_id}"]
    lines += ["", "tags:"]
    used: set[str] = set()
    for f in d.found:
        base = tag_id(f.path)
        tid, n = base, 2
        while tid in used:
            tid, n = f"{base}_{n}", n + 1
        used.add(tid)
        notes = [x for x in (f.data_type, f"now {_show(f.value)}" if f.value is not None else None,
                             "writable on the PLC" if f.writable_on_plc else None) if x]
        lines.append(f"  - id: {tid}" + (f"    # {', '.join(notes)}" if notes else ""))
        lines.append(f"    source: {source_name}")
        if d.kind == "opcua":
            lines.append(f"    node: {_q(f.node)}")
            if len(f.path) > 1:
                lines.append(f"    asset: {_slug(f.path[0])}")
        else:
            lines.append(f"    register: {f.register}")
            if f.register_type != "holding":
                lines.append(f"    register_type: {f.register_type}")
            lines.append("    # scale: 0.1   # if the device stores 123 for 12.3")
        if d.kind == "modbus":
            name = f"{_MODBUS_NAMES.get(f.register_type or '', 'Register')} {f.register}"
        else:
            name = f.description or humanize(f.path[-1])
        lines.append(f"    description: {_q(name)}")
        if f.unit:
            lines.append(f"    unit: {_q(f.unit)}")
        if f.data_type == "Boolean" and d.kind == "opcua":
            lines.append("    # states: { 0: Off, 1: On }")
        lines.append("")
    lines += [
        "history:",
        "  poll_seconds: 5",
        "  retention_days: 7",
        "",
        "storage:",
        "  path: ./data",
        "",
    ]
    return "\n".join(lines)


def summary_table(d: Discovery, limit: int = 60) -> str:
    rows = []
    for f in d.found[:limit]:
        where = f.node if d.kind == "opcua" else f"{f.register_type} {f.register}"
        name = " / ".join(f.path) if d.kind == "opcua" else ""
        rows.append((name, where, f.data_type or "", _show(f.value) if f.value is not None else "-",
                     f.unit or "", "yes" if f.writable_on_plc else ""))
    head = ("Name", "Address", "Type", "Value", "Unit", "PLC allows writes")
    if d.kind == "modbus":
        rows = [r[1:5] for r in rows]
        head = ("Address", "Type", "Raw value", "Unit")
    widths = [min(42, max(len(str(x)) for x in col)) for col in zip(head, *rows)] if rows else [len(h) for h in head]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    out = [fmt.format(*head), fmt.format(*("-" * w for w in widths))]
    out += [fmt.format(*(str(c)[:w] for c, w in zip(r, widths))) for r in rows]
    if len(d.found) > limit:
        out.append(f"... and {len(d.found) - limit} more (all are in the draft policy)")
    return "\n".join(out)
