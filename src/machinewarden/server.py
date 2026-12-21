"""MCP server exposing the gateway's curated, read-mostly tool set."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import __version__
from .gateway import Gateway

INSTRUCTIONS = """\
Machinewarden connects you to the user's factory: production lines, machines, PLCs and sensors.
Use these tools whenever the user asks about their line, plant, shop floor, a machine, production,
alarms, faults, downtime, a stoppage, temperatures, speeds or other readings, even if they don't
mention Machinewarden. Names like "line 1" refer to assets you can list with list_assets.
- You can only see tags listed in the site's policy. Start with list_assets and list_tags.
- Everything you do is recorded in an audit log that people review.
- You cannot change anything on a machine. propose_write only validates and records a
  suggestion for a person to approve; it never writes. Say so plainly to the user.
- When explaining a stoppage, use get_event_context and cite timestamps and values.
- A reading with an "error", or a tag in "not_checked", is unknown, not normal. Never say a line is
  fine or has no alarms when some of its tags could not be read: say which ones.
- If a tool returns outcome "deny", tell the user the reason; do not try to work around it.
"""

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def build_server(gateway: Gateway) -> MCPServer:
    mcp = MCPServer(name="machinewarden", version=__version__, instructions=INSTRUCTIONS)

    @mcp.tool(annotations=READ_ONLY)
    async def list_assets() -> dict:
        """List the user's production lines and machines (for example "line 1"), with connection status.
        Use first when the user asks about their factory, a line, a machine or the shop floor."""
        return await gateway.list_assets()

    @mcp.tool(annotations=READ_ONLY)
    async def list_tags(asset: str | None = None) -> dict:
        """List the readings available on the user's lines and machines (speeds, temperatures, currents,
        run state, fault codes, counts), with units, alarm limits and names for coded values."""
        return await gateway.list_tags(asset)

    @mcp.tool(annotations=READ_ONLY)
    async def read_tags(tag_ids: list[str]) -> dict:
        """Read live values from the factory: is a line running, current speeds, temperatures, faults.
        Use tag ids from list_tags."""
        return await gateway.read_tags(tag_ids)

    @mcp.tool(annotations=READ_ONLY)
    async def read_history(tag_ids: list[str], start: str | None = None, end: str | None = None) -> dict:
        """Read recent values of tags from the local history buffer.
        start/end accept ISO 8601 (2027-01-14T14:00:00Z) or relative values like -30m, -2h.
        Defaults to the last 30 minutes."""
        return await gateway.read_history(tag_ids, start, end)

    @mcp.tool(annotations=READ_ONLY)
    async def get_active_alarms() -> dict:
        """Check for active alarms and faults on the user's production lines and machines.
        Tags in not_checked could not be read, so their alarm state is unknown."""
        return await gateway.get_active_alarms()

    @mcp.tool(annotations=READ_ONLY)
    async def get_event_context(at: str | None = None, minutes_before: float = 10, minutes_after: float = 5,
                                asset: str | None = None) -> dict:
        """Investigate downtime: why a line or machine stopped, jammed, tripped or alarmed. Returns history
        for the readings on the asset plus when each alarm started and cleared.
        `at` accepts ISO 8601 or relative values like -15m; defaults to now."""
        return await gateway.get_event_context(at, minutes_before, minutes_after, asset)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False,
                                          openWorldHint=False))
    async def propose_write(tag_id: str, value: float, reason: str) -> dict:
        """Propose a setpoint change for a person to approve. This NEVER writes to a machine.
        It checks the value against the tag's limits and records the request in the audit log."""
        return await gateway.propose_write(tag_id, value, reason)

    return mcp
