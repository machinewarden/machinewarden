"""Policy file models.

The policy file is the single source of truth for what an AI agent may see or
do. Anything not listed here does not exist as far as the agent is concerned.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Strict(BaseModel):
    # Typos in a safety config must fail loudly, never be silently ignored.
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class OpcUaSource(_Strict):
    type: Literal["opcua"]
    endpoint: str = Field(description="e.g. opc.tcp://192.168.1.20:4840")


class ModbusSource(_Strict):
    type: Literal["modbus"]
    host: str
    port: int = 502
    unit_id: int = 1


Source = OpcUaSource | ModbusSource


class Bounds(_Strict):
    min: float
    max: float
    max_step: float | None = Field(
        default=None, description="Largest change allowed in one write."
    )

    @model_validator(mode="after")
    def _check(self) -> "Bounds":
        if self.min >= self.max:
            raise ValueError("bounds.min must be less than bounds.max")
        if self.max_step is not None and self.max_step <= 0:
            raise ValueError("bounds.max_step must be positive")
        return self


class Alarm(_Strict):
    high: float | None = None
    low: float | None = None
    equals: float | bool | None = Field(
        default=None, description="Alarm when the value equals this, e.g. false for a running flag."
    )
    not_equals: float | bool | None = Field(
        default=None, description="Alarm when the value differs from this, e.g. 0 for a fault code."
    )
    message: str | None = None


class Tag(_Strict):
    id: str = Field(description="Stable name the agent sees, e.g. line1.motor.temp")
    source: str
    description: str | None = None
    unit: str | None = None
    asset: str | None = Field(default=None, description="Grouping, e.g. line1")
    # OPC UA
    node: str | None = Field(default=None, description="OPC UA node id, e.g. ns=2;s=Motor.Temp")
    # Modbus
    address: int | None = Field(default=None, alias="register", description="Modbus register/coil address (0-based)")
    register_type: Literal["holding", "input", "coil", "discrete"] = "holding"
    scale: float = 1.0
    signed: bool = False
    # Access
    access: Literal["read", "write"] = "read"
    bounds: Bounds | None = None
    alarm: Alarm | None = None
    states: dict[int, str] | None = Field(
        default=None, description="Names for coded values, e.g. {0: Stopped, 1: Running} or fault codes."
    )

    @model_validator(mode="after")
    def _check(self) -> "Tag":
        if self.access == "write" and self.bounds is None:
            raise ValueError(f"tag {self.id}: writable tags must declare bounds")
        if self.bounds and self.bounds.max_step is None and self.access == "write":
            raise ValueError(f"tag {self.id}: writable tags must declare bounds.max_step")
        return self


class Limits(_Strict):
    reads_per_minute: int = 60
    write_cooldown_seconds: int = 300
    max_tags_per_read: int = 50
    max_history_points: int = 2000


class History(_Strict):
    enabled: bool = True
    poll_seconds: float = 5.0
    retention_days: int = 7


class Approvals(_Strict):
    channel: Literal["none", "slack", "teams"] = "none"
    approvers: list[str] = Field(default_factory=list)
    expires_minutes: int = 10


class Storage(_Strict):
    path: str = "./data"


class Policy(_Strict):
    sources: dict[str, Source]
    tags: list[Tag]
    limits: Limits = Field(default_factory=Limits)
    history: History = Field(default_factory=History)
    approvals: Approvals = Field(default_factory=Approvals)
    storage: Storage = Field(default_factory=Storage)

    @model_validator(mode="after")
    def _check(self) -> "Policy":
        seen: set[str] = set()
        for tag in self.tags:
            if tag.id in seen:
                raise ValueError(f"duplicate tag id: {tag.id}")
            seen.add(tag.id)
            src = self.sources.get(tag.source)
            if src is None:
                raise ValueError(f"tag {tag.id}: unknown source '{tag.source}'")
            if src.type == "opcua" and not tag.node:
                raise ValueError(f"tag {tag.id}: OPC UA tags need 'node'")
            if src.type == "modbus" and tag.address is None:
                raise ValueError(f"tag {tag.id}: Modbus tags need 'register'")
        return self

    def tag(self, tag_id: str) -> Tag | None:
        for t in self.tags:
            if t.id == tag_id:
                return t
        return None


def load_policy(path: str | Path) -> Policy:
    data = yaml.safe_load(Path(path).read_text())
    if not isinstance(data, dict):
        raise ValueError(f"{path}: policy file is empty or not a mapping")
    policy = Policy.model_validate(data)
    # Relative storage paths are resolved against the policy file's folder, so the
    # gateway behaves the same whichever directory it is started from.
    storage = Path(policy.storage.path).expanduser()
    if not storage.is_absolute():
        policy.storage.path = str((Path(path).resolve().parent / storage).resolve())
    return policy
