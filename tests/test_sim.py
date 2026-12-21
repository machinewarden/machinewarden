import struct

from machinewarden.config import Tag
from machinewarden.connectors.modbus import decode_register
from machinewarden.sim import Line, MiniModbusServer


def test_line_trips_and_recovers():
    line = Line(period=180, seed=1)
    phases = []
    for _ in range(200):
        line.step(1)
        phases.append((line.phase(), line.s.running, line.s.fault))
    assert ("normal", True, 0) in phases
    assert ("tripped", False, 3) in phases
    assert phases[-1][1] is True  # recovered in the next cycle


def test_current_rises_before_trip():
    line = Line(period=180, seed=1)
    normal = building_end = 0.0
    for _ in range(134):
        line.step(1)
        if line.phase() == "normal":
            normal = line.s.current
        elif line.phase() == "building":
            building_end = line.s.current
    assert building_end > normal * 1.5


def test_modbus_pdu_read_holding():
    srv = MiniModbusServer(Line(seed=1))
    resp = srv.handle_pdu(bytes([3]) + struct.pack(">HH", 0, 6))
    assert resp[0] == 3 and resp[1] == 12
    assert struct.unpack(">H", resp[2:4])[0] == 240  # speed 24.0 x10


def test_modbus_pdu_illegal_address():
    srv = MiniModbusServer(Line(seed=1))
    assert srv.handle_pdu(bytes([3]) + struct.pack(">HH", 100, 1)) == bytes([0x83, 0x02])


def test_modbus_pdu_coils():
    srv = MiniModbusServer(Line(seed=1))
    assert srv.handle_pdu(bytes([1]) + struct.pack(">HH", 0, 1)) == bytes([1, 1, 1])


def test_modbus_write_function_rejected():
    srv = MiniModbusServer(Line(seed=1))
    assert srv.handle_pdu(bytes([6]) + struct.pack(">HH", 1, 300)) == bytes([0x86, 0x01])


def test_decode_register_signed_and_scaled():
    tag = Tag.model_validate({"id": "t", "source": "m", "register": 0, "scale": 0.1, "signed": True})
    assert decode_register(0xFFF6, tag) == -1.0
    assert decode_register(123, tag) == 12.3
