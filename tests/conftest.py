import socket

import pytest

from machinewarden.config import Policy


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make_policy(opcua_port: int = 4840, modbus_port: int = 5020, storage: str = "./data", **overrides) -> Policy:
    data = {
        "sources": {
            "plc": {"type": "opcua", "endpoint": f"opc.tcp://127.0.0.1:{opcua_port}/"},
            "mb": {"type": "modbus", "host": "127.0.0.1", "port": modbus_port},
        },
        "tags": [
            {"id": "line1.speed", "source": "plc", "node": "ns=2;s=Conveyor.Speed", "asset": "line1", "unit": "m/min"},
            {"id": "line1.setpoint", "source": "plc", "node": "ns=2;s=Conveyor.SpeedSetpoint", "asset": "line1",
             "unit": "m/min", "access": "write", "bounds": {"min": 5, "max": 40, "max_step": 5}},
            {"id": "line1.temp", "source": "plc", "node": "ns=2;s=Motor.Temp", "asset": "line1", "unit": "degC",
             "alarm": {"high": 80}},
            {"id": "line1.running", "source": "plc", "node": "ns=2;s=Line.Running", "asset": "line1",
             "alarm": {"equals": False, "message": "Line 1 stopped"}},
            {"id": "line1.fault", "source": "plc", "node": "ns=2;s=Line.FaultCode", "asset": "line1",
             "alarm": {"not_equals": 0}},
            {"id": "line1.current", "source": "mb", "register": 3, "scale": 0.1, "asset": "line1", "unit": "A"},
            {"id": "line1.running_mb", "source": "mb", "register": 0, "register_type": "coil", "asset": "line1"},
        ],
        "limits": {"reads_per_minute": 1000, "write_cooldown_seconds": 300},
        "history": {"poll_seconds": 0.5},
        "storage": {"path": storage},
    }
    data.update(overrides)
    return Policy.model_validate(data)


@pytest.fixture
def policy(tmp_path):
    return make_policy(storage=str(tmp_path))
