from ..config import Policy
from .base import Connector
from .modbus import ModbusConnector
from .opcua import OpcUaConnector


def build_connectors(policy: Policy) -> dict[str, Connector]:
    out: dict[str, Connector] = {}
    for name, src in policy.sources.items():
        if src.type == "opcua":
            out[name] = OpcUaConnector(name, src)
        else:
            out[name] = ModbusConnector(name, src)
    return out


__all__ = ["Connector", "ModbusConnector", "OpcUaConnector", "build_connectors"]
