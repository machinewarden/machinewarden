from __future__ import annotations

import logging
from typing import Any

from asyncua import Client, ua

from ..config import OpcUaSource, Tag
from .base import Connector

log = logging.getLogger(__name__)


class OpcUaConnector(Connector):
    def __init__(self, name: str, source: OpcUaSource, timeout: float = 4.0):
        self.name = name
        self.source = source
        self.timeout = timeout
        self._client: Client | None = None
        self._lost = False

    @property
    def connected(self) -> bool:
        return self._client is not None and not self._lost

    async def connect(self) -> None:
        client = Client(url=self.source.endpoint, timeout=self.timeout)
        self._lost = False

        async def lost(exc: Exception) -> None:
            if self._client is client:
                log.warning("lost the connection to OPC UA source %s: %s", self.name, exc)
                self._lost = True

        client.connection_lost_callback = lost
        await client.connect()
        self._client = client
        log.info("connected to OPC UA source %s at %s", self.name, self.source.endpoint)

    async def _ensure(self) -> Client:
        if not self.connected:
            await self.close()
            await self.connect()
        assert self._client is not None
        return self._client

    async def read(self, tags: list[Tag]) -> dict[str, Any]:
        out: dict[str, Any] = {t.id: None for t in tags}
        node_ids = []
        for t in tags:
            try:
                node_ids.append((t, ua.NodeId.from_string(t.node)))
            except Exception as exc:  # one bad node id must not take the other tags with it
                log.warning("%s: can't understand node id %r: %s", t.id, t.node, exc)
        if not node_ids:
            return out
        try:
            client = await self._ensure()
            # Not read_values(): depending on the asyncua version, that hides a bad status
            # or returns the error in place of the value.
            results = await client.read_attributes([client.get_node(n) for _, n in node_ids], ua.AttributeIds.Value)
            for (t, _), dv in zip(node_ids, results):
                status = dv.StatusCode
                if status is not None and not status.is_good():  # bad or uncertain: don't present it as a reading
                    log.warning("%s: the PLC reports %s", t.id, status.name)
                elif dv.Value is not None:
                    out[t.id] = dv.Value.Value
            return out
        except Exception as exc:  # connection dropped, timeout
            log.warning("OPC UA read from %s failed: %s", self.name, exc)
            await self.close()
            return {t.id: None for t in tags}

    async def close(self) -> None:
        if self._client is not None:
            try:
                await self._client.disconnect()
            except Exception:
                pass
            self._client = None
