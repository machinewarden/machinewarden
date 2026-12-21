"""A small simulated production line for demos and tests.

Runs an OPC UA server and a Modbus TCP server that expose the same values.
Every `period` seconds the line runs through a scripted fault:
  normal running -> motor current and temperature creep up (a jam building)
  -> the line trips with fault 3 "conveyor jam" -> it recovers.
"""

from __future__ import annotations

import asyncio
import logging
import random
import struct
from dataclasses import dataclass

from asyncua import Server, ua

log = logging.getLogger(__name__)

FAULTS = {0: "none", 3: "conveyor jam", 7: "motor over-temperature"}

# Modbus map (holding registers, x10 scaling unless noted) - mirrors OPC UA values
HR_MAP = {
    0: ("speed", 10),
    1: ("setpoint", 10),
    2: ("temp", 10),
    3: ("current", 10),
    4: ("fault", 1),
    5: ("parts", 1),
}
COIL_MAP = {0: "running"}


@dataclass
class LineState:
    running: bool = True
    setpoint: float = 24.0
    speed: float = 24.0
    temp: float = 58.0
    current: float = 6.2
    fault: int = 0
    parts: float = 0.0


class Line:
    def __init__(self, period: float = 180.0, seed: int | None = None):
        self.s = LineState()
        self.period = period
        self.t = 0.0
        self.rng = random.Random(seed)

    def phase(self) -> str:
        p = self.t % self.period
        if p < self.period - 75:
            return "normal"
        if p < self.period - 45:
            return "building"
        return "tripped"

    def step(self, dt: float = 1.0) -> None:
        self.t += dt
        s, n = self.s, self.rng.gauss
        phase = self.phase()
        if phase == "tripped":
            s.running, s.fault = False, 3
            s.speed = max(0.0, s.speed - 12 * dt)
            s.current = max(0.0, s.current - 3 * dt)
            s.temp += (24 - s.temp) * 0.01 * dt
        else:
            s.running, s.fault = True, 0
            s.speed += (s.setpoint - s.speed) * 0.4 * dt + n(0, 0.15)
            if phase == "building":  # jam forming: load rises from 1.0 to 1.9 over 30 s
                progress = ((self.t % self.period) - (self.period - 75)) / 30
                load = 1.0 + 0.9 * min(max(progress, 0.0), 1.0)
            else:
                load = 1.0
            s.current = 0.25 * s.speed * load + n(0, 0.08)
            target_temp = 34 + 1.0 * s.speed * load
            s.temp += (target_temp - s.temp) * 0.05 * dt + n(0, 0.1)
            s.parts += s.speed / 12 * dt
        s.speed = max(0.0, s.speed)

    def values(self) -> dict:
        s = self.s
        return {"running": s.running, "setpoint": round(s.setpoint, 2), "speed": round(s.speed, 2),
                "temp": round(s.temp, 2), "current": round(s.current, 2), "fault": s.fault,
                "parts": int(s.parts)}


# --------------------------------------------------------------------------- OPC UA
OPC_NODES = {
    "Conveyor.Speed": ("speed", ua.VariantType.Double),
    "Conveyor.SpeedSetpoint": ("setpoint", ua.VariantType.Double),
    "Motor.Temp": ("temp", ua.VariantType.Double),
    "Motor.Current": ("current", ua.VariantType.Double),
    "Line.Running": ("running", ua.VariantType.Boolean),
    "Line.FaultCode": ("fault", ua.VariantType.Int32),
    "Line.PartsCount": ("parts", ua.VariantType.Int64),
}


async def add_variable_with_id(parent, nodeid, name: str, variant):
    """Create a variable with a chosen node id on asyncua 2.x and 3.x (3.0 split this into its own method)."""
    if hasattr(parent, "add_variable_with_id"):
        return await parent.add_variable_with_id(nodeid, ua.QualifiedName(name, nodeid.NamespaceIndex), variant)
    return await parent.add_variable(nodeid, name, variant)


OPC_UNITS = {"Conveyor.Speed": "m/min", "Conveyor.SpeedSetpoint": "m/min", "Motor.Temp": "degC",
             "Motor.Current": "A"}


async def _opcua_server(line: Line, port: int) -> tuple[Server, dict]:
    server = Server()
    await server.init()
    server.set_endpoint(f"opc.tcp://0.0.0.0:{port}/")
    server.set_server_name("Machinewarden simulated plant")
    server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
    idx = await server.register_namespace("urn:machinewarden:sim")
    line1 = await server.nodes.objects.add_object(idx, "Line1")
    nodes = {}
    vals = line.values()
    for name, (key, vtype) in OPC_NODES.items():
        nodes[name] = await add_variable_with_id(line1, ua.NodeId(name, idx), name, ua.Variant(vals[key], vtype))
        if name in OPC_UNITS:  # engineering units, as many real PLCs publish them
            eu = ua.EUInformation(NamespaceUri="http://www.opcfoundation.org/UA/units/un/cefact",
                                  UnitId=-1, DisplayName=ua.LocalizedText(OPC_UNITS[name]),
                                  Description=ua.LocalizedText(OPC_UNITS[name]))
            await nodes[name].add_property(idx, "EngineeringUnits", eu)
    return server, nodes


# --------------------------------------------------------------------------- Modbus
class MiniModbusServer:
    """Read-only Modbus TCP server (function codes 1-4). Enough for demos and tests."""

    def __init__(self, line: Line):
        self.line = line
        self.server: asyncio.base_events.Server | None = None

    def _registers(self) -> dict[int, int]:
        v = self.line.values()
        return {addr: int(round(v[key] * scale)) & 0xFFFF for addr, (key, scale) in HR_MAP.items()}

    def _bits(self) -> dict[int, bool]:
        v = self.line.values()
        return {addr: bool(v[key]) for addr, key in COIL_MAP.items()}

    def handle_pdu(self, pdu: bytes) -> bytes:
        fc = pdu[0]
        if fc not in (1, 2, 3, 4) or len(pdu) < 5:
            return bytes([fc | 0x80, 0x01])  # illegal function
        addr, count = struct.unpack(">HH", pdu[1:5])
        if fc in (3, 4):
            regs = self._registers()
            if count < 1 or count > 125 or any(a not in regs for a in range(addr, addr + count)):
                return bytes([fc | 0x80, 0x02])  # illegal address
            data = b"".join(struct.pack(">H", regs[a]) for a in range(addr, addr + count))
            return bytes([fc, len(data)]) + data
        bits = self._bits()
        if count < 1 or any(a not in bits for a in range(addr, addr + count)):
            return bytes([fc | 0x80, 0x02])
        packed = bytearray((count + 7) // 8)
        for i in range(count):
            if bits[addr + i]:
                packed[i // 8] |= 1 << (i % 8)
        return bytes([fc, len(packed)]) + bytes(packed)

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                header = await reader.readexactly(7)
                tid, pid, length, uid = struct.unpack(">HHHB", header)
                pdu = await reader.readexactly(length - 1)
                resp = self.handle_pdu(pdu)
                writer.write(struct.pack(">HHHB", tid, pid, len(resp) + 1, uid) + resp)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError):
            pass
        finally:
            writer.close()

    async def start(self, port: int) -> None:
        self.server = await asyncio.start_server(self._client, "0.0.0.0", port)


# --------------------------------------------------------------------------- runner
async def run_plant(opcua_port: int = 4840, modbus_port: int = 5020, period: float = 180.0,
                    tick: float = 1.0, seed: int | None = None, ready: asyncio.Event | None = None,
                    line: Line | None = None, first_jam: float | None = None) -> None:
    """first_jam: seconds until the first trip (the warning starts 30 s before it).
    Later trips follow every `period` seconds."""
    line = line or Line(period=period, seed=seed)
    if first_jam is not None:
        line.t = max(0.0, line.period - 45 - first_jam)
    server, nodes = await _opcua_server(line, opcua_port)
    modbus = MiniModbusServer(line)
    async with server:
        await modbus.start(modbus_port)
        log.info("simulated plant: OPC UA on %s, Modbus TCP on %s, conveyor jams every %ss", opcua_port, modbus_port,
                 line.period)
        if ready:
            ready.set()
        last_phase = None
        try:
            while True:
                line.step(tick)
                vals = line.values()
                for name, (key, vtype) in OPC_NODES.items():
                    await nodes[name].write_value(vals[key], vtype)
                if line.phase() != last_phase:
                    last_phase = line.phase()
                    log.info("line phase: %s (fault=%s)", last_phase, FAULTS.get(vals["fault"], vals["fault"]))
                await asyncio.sleep(tick)
        finally:
            if modbus.server:
                modbus.server.close()
