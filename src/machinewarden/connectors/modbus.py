from __future__ import annotations

import logging
from typing import Any

from pymodbus.client import AsyncModbusTcpClient

from ..config import ModbusSource, Tag
from .base import Connector

log = logging.getLogger(__name__)

# Give up on a device after this many reads in a row with no reply, instead of waiting for every tag.
MAX_SILENT_READS = 2


class RegisterError(IOError):
    """The device replied with an error for one register; the connection itself is fine."""


def decode_register(raw: int, tag: Tag) -> float:
    value = raw - 0x10000 if tag.signed and raw >= 0x8000 else raw
    return value * tag.scale


class ModbusConnector(Connector):
    def __init__(self, name: str, source: ModbusSource, timeout: float = 3.0):
        self.name = name
        self.source = source
        self.timeout = timeout
        self._client: AsyncModbusTcpClient | None = None

    @property
    def connected(self) -> bool:
        return self._client is not None and self._client.connected

    async def connect(self) -> None:
        client = AsyncModbusTcpClient(self.source.host, port=self.source.port, timeout=self.timeout, retries=0)
        ok = await client.connect()
        if not ok:
            client.close()
            raise ConnectionError(f"cannot reach Modbus source {self.name} at {self.source.host}:{self.source.port}")
        self._client = client
        log.info("connected to Modbus source %s at %s:%s", self.name, self.source.host, self.source.port)

    async def _read_one(self, client: AsyncModbusTcpClient, tag: Tag) -> Any:
        unit = self.source.unit_id
        addr = tag.address
        assert addr is not None
        if tag.register_type == "holding":
            rr = await client.read_holding_registers(addr, count=1, device_id=unit)
        elif tag.register_type == "input":
            rr = await client.read_input_registers(addr, count=1, device_id=unit)
        elif tag.register_type == "coil":
            rr = await client.read_coils(addr, count=1, device_id=unit)
        else:
            rr = await client.read_discrete_inputs(addr, count=1, device_id=unit)
        if rr.isError():
            # The device answered, but refused this address.
            raise RegisterError(f"Modbus error reading {tag.id}: {rr}")
        if tag.register_type in ("coil", "discrete"):
            return bool(rr.bits[0])
        return decode_register(rr.registers[0], tag)

    async def read(self, tags: list[Tag]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        try:
            if not self.connected:
                await self.connect()
            silent = 0
            for tag in tags:
                try:
                    if not self.connected:  # a missed reply can drop the connection
                        await self.close()
                        await self.connect()
                    assert self._client is not None
                    out[tag.id] = await self._read_one(self._client, tag)
                    silent = 0
                except RegisterError as exc:
                    log.warning("%s", exc)
                    out[tag.id] = None
                    silent = 0
                except Exception as exc:
                    log.warning("no reply from Modbus source %s for %s: %s", self.name, tag.id, exc)
                    out[tag.id] = None
                    silent += 1
                    if silent >= MAX_SILENT_READS:
                        await self.close()
                        return {t.id: out.get(t.id) for t in tags}
        except Exception as exc:
            log.warning("Modbus read from %s failed: %s", self.name, exc)
            await self.close()
            return {t.id: None for t in tags}
        return out

    async def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None
