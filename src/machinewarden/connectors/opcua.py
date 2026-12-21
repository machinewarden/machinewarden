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

    @property
    def connected(self) -> bool:
        return self._client is not None

    async def connect(self) -> None:
        client = Client(url=self.source.endpoint, timeout=self.timeout)
        await client.connect()
        self._client = client
        log.info("connected to OPC UA source %s at %s", self.name, self.source.endpoint)

    async def _ensure(self) -> Client:
        if self._client is None:
            await self.connect()
        assert self._client is not None
        return self._client

    async def read(self, tags: list[Tag]) -> dict[str, Any]:
        try:
            client = await self._ensure()
            nodes = [client.get_node(ua.NodeId.from_string(t.node)) for t in tags]
            values = await client.read_values(nodes)
            return {t.id: v for t, v in zip(tags, values)}
        except Exception as exc:  # connection dropped, node missing, timeout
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
