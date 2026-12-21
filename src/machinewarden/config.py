"""Policy file models.

The policy file is the single source of truth for what an AI agent may see or
do. Anything not listed here does not exist as far as the agent is concerned.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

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


Source = Annotated[OpcUaSource | ModbusSource, Field(discriminator="type")]


class Bounds(_Strict):
    min: float
    max: float
    max_step: float | None = Field(
        default=None, description="Largest change allowed in one write."
    )

    @model_validator(mode="after")
    def _check(self) -> "Bounds":
        if self.min >= self.max:
            raise ValueError("bounds: min must be less than max")
        if self.max_step is not None and self.max_step <= 0:
            raise ValueError("bounds: max_step must be more than 0")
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
            raise ValueError("access: write needs bounds, for example bounds: { min: 5, max: 40, max_step: 5 }")
        if self.bounds and self.bounds.max_step is None and self.access == "write":
            raise ValueError("access: write needs bounds.max_step, the largest change allowed in one go")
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
                raise ValueError(f"Tag {tag.id} is listed twice. Each tag id must be unique.")
            seen.add(tag.id)
            src = self.sources.get(tag.source)
            if src is None:
                raise ValueError(f"Tag {tag.id}: source '{tag.source}' isn't listed under 'sources' "
                                 f"(you have: {', '.join(self.sources) or 'none'}).")
            if src.type == "opcua" and not tag.node:
                raise ValueError(f"Tag {tag.id}: OPC UA tags need a 'node', for example node: ns=2;s=Motor.Temp")
            if src.type == "modbus" and tag.address is None:
                raise ValueError(f"Tag {tag.id}: Modbus tags need a 'register' number, for example register: 3")
        return self

    def tag(self, tag_id: str) -> Tag | None:
        for t in self.tags:
            if t.id == tag_id:
                return t
        return None


def load_policy(path: str | Path) -> Policy:
    """Load and check a policy file. Problems raise PolicyError with a plain-English message."""
    from pydantic import ValidationError

    from .errors import PolicyError, explain

    p = Path(path)
    try:
        text = p.read_text()
    except FileNotFoundError:
        raise PolicyError(f"Policy file not found: {path}") from None
    except IsADirectoryError:
        raise PolicyError(f"{path} is a folder, not a policy file.") from None
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        problem = getattr(exc, "problem", None) or "it isn't valid YAML"
        raise PolicyError(
            f"{p.name}: can't read the file{where}: {problem}.\n"
            "Check the indentation (spaces, not tabs) and that every 'key: value' has a space after the colon."
        ) from None
    if not isinstance(data, dict):
        raise PolicyError(f"{p.name} is empty. It needs at least a 'sources' section and a 'tags' section.")
    try:
        policy = Policy.model_validate(data)
    except ValidationError as exc:
        raise PolicyError(explain(exc, data, Policy, p.name)) from None
    # Relative storage paths are resolved against the policy file's folder, so the
    # gateway behaves the same whichever directory it is started from.
    storage = Path(policy.storage.path).expanduser()
    if not storage.is_absolute():
        storage = Path(path).resolve().parent / storage
    policy.storage.path = str(storage.resolve())
    return policy
