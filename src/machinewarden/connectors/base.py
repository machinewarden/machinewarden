"""Connector interface.

Connectors in this version can only READ. There is deliberately no write
method anywhere in the code path from the agent to a PLC.
"""

from __future__ import annotations

import abc
from typing import Any

from ..config import Tag


class Connector(abc.ABC):
    name: str

    @abc.abstractmethod
    async def connect(self) -> None: ...

    @abc.abstractmethod
    async def read(self, tags: list[Tag]) -> dict[str, Any]:
        """Return {tag_id: value}. A tag that could not be read maps to None."""

    @abc.abstractmethod
    async def close(self) -> None: ...

    @property
    @abc.abstractmethod
    def connected(self) -> bool: ...
