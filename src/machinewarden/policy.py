"""Deny-by-default policy engine.

Every request from an agent is turned into a Decision here before anything
touches a machine. The engine never talks to a PLC itself.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field

from .config import Policy, Tag


@dataclass
class Decision:
    allowed: bool
    reason: str
    # "allow" | "deny" | "pending"
    outcome: str = "allow"
    tags: list[str] = field(default_factory=list)

    @classmethod
    def allow(cls, reason: str = "allowed by policy", tags: list[str] | None = None) -> "Decision":
        return cls(True, reason, "allow", tags or [])

    @classmethod
    def deny(cls, reason: str) -> "Decision":
        return cls(False, reason, "deny")

    @classmethod
    def pending(cls, reason: str) -> "Decision":
        return cls(False, reason, "pending")


class RateLimiter:
    """Sliding one-minute window per client."""

    def __init__(self, per_minute: int, clock=time.monotonic):
        self.per_minute = per_minute
        self.clock = clock
        self._hits: dict[str, deque[float]] = {}

    def hit(self, client: str) -> bool:
        now = self.clock()
        q = self._hits.setdefault(client, deque())
        while q and now - q[0] >= 60:
            q.popleft()
        if len(q) >= self.per_minute:
            return False
        q.append(now)
        return True


class PolicyEngine:
    def __init__(self, policy: Policy, clock=time.monotonic):
        self.policy = policy
        self.clock = clock
        self.reads = RateLimiter(policy.limits.reads_per_minute, clock)
        self._last_proposal: dict[str, float] = {}

    # -- reads -----------------------------------------------------------
    def check_read(self, tag_ids: list[str], client: str = "agent") -> Decision:
        if not tag_ids:
            return Decision.deny("no tags requested")
        if len(tag_ids) > self.policy.limits.max_tags_per_read:
            return Decision.deny(
                f"too many tags in one request ({len(tag_ids)}); "
                f"limit is {self.policy.limits.max_tags_per_read}"
            )
        unknown = [t for t in tag_ids if self.policy.tag(t) is None]
        if unknown:
            # Do not reveal whether the tag exists on the PLC: it is simply not in policy.
            return Decision.deny(f"not in the policy: {', '.join(unknown)}")
        if not self.reads.hit(client):
            return Decision.deny(
                f"read rate limit reached ({self.policy.limits.reads_per_minute}/minute); try again shortly"
            )
        return Decision.allow(tags=list(tag_ids))

    # -- writes ----------------------------------------------------------
    def check_proposal(self, tag_id: str, client: str = "agent") -> Decision:
        """Checks that need nothing from the machine. Run before reading the current value, because
        that read reaches the PLC and so counts towards the read limit."""
        tag = self.policy.tag(tag_id)
        if tag is None:
            return Decision.deny(f"not in policy: {tag_id}")
        if tag.access != "write":
            return Decision.deny(f"{tag_id} is read-only")
        if not self.reads.hit(client):
            return Decision.deny(
                f"rate limit reached ({self.policy.limits.reads_per_minute}/minute); try again shortly"
            )
        return Decision.allow(tags=[tag_id])

    def check_write(self, tag_id: str, value: float, current: float | None) -> Decision:
        """Validate a proposed write. Never returns 'allow': the best case is
        'pending', because every write needs a human approval."""
        tag: Tag | None = self.policy.tag(tag_id)
        if tag is None:
            return Decision.deny(f"not in policy: {tag_id}")
        if tag.access != "write":
            return Decision.deny(f"{tag_id} is read-only")
        b = tag.bounds
        assert b is not None  # enforced by config validation
        if not (b.min <= value <= b.max):
            unit = f" {tag.unit}" if tag.unit else ""
            return Decision.deny(f"{value:g} is outside the allowed range {b.min:g} to {b.max:g}{unit}")
        if b.max_step is not None and current is None:
            return Decision.deny(
                f"the current value of {tag_id} can't be read, so the change can't be checked against max_step"
            )
        if b.max_step is not None and current is not None and abs(value - current) > b.max_step:
            return Decision.deny(
                f"a change of {abs(value - current):g} is more than the max_step of {b.max_step:g} "
                f"allowed in one go (current value {current:g})"
            )
        last = self._last_proposal.get(tag_id)
        cooldown = self.policy.limits.write_cooldown_seconds
        if last is not None and self.clock() - last < cooldown:
            wait = int(cooldown - (self.clock() - last))
            return Decision.deny(f"a change to {tag_id} was already proposed recently; cooldown has {wait}s left")
        # approvals.channel is accepted in the policy but nothing sends messages yet, so never imply it did.
        return Decision.pending(
            "valid and within limits. Machinewarden never writes to machines: this has been recorded "
            "for a person to make at the machine's HMI. Nobody has been notified. "
            "Approval workflows are coming in a later version."
        )

    def record_proposal(self, tag_id: str) -> None:
        """Start the cooldown for a tag once a change to it has been recorded."""
        self._last_proposal[tag_id] = self.clock()
