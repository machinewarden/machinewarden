"""MCP server exposing the gateway's curated, read-mostly tool set."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import __version__
from .gateway import Gateway

INSTRUCTIONS = """\
You are connected to industrial equipment through Machinewarden, a safety gateway.
- You can only see tags listed in the site's policy. Start with list_assets and list_tags.
- Everything you do is recorded in an audit log that people review.
- You cannot change anything on a machine. propose_write only validates and records a
  suggestion for a person to approve; it never writes. Say so plainly to the user.
- When explaining a stoppage, use get_event_context and cite timestamps and values.
- If a tool returns outcome "deny", tell the user the reason; do not try to work around it.
"""

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)


def build_server(gateway: Gateway) -> MCPServer:
    mcp = MCPServer(name="machinewarden", version=__version__, instructions=INSTRUCTIONS)

    @mcp.tool(annotations=READ_ONLY)
    async def list_assets() -> dict:
        """List the assets (lines, machines) this gateway can see, with tag counts and connection status."""
        return await gateway.list_assets()

    @mcp.tool(annotations=READ_ONLY)
    async def list_tags(asset: str | None = None) -> dict:
        """List the tags you are allowed to read, with units, descriptions, alarm limits and
        whether a change could be proposed. Optionally filter by asset name."""
        return await gateway.list_tags(asset)

    @mcp.tool(annotations=READ_ONLY)
    async def read_tags(tag_ids: list[str]) -> dict:
        """Read the current values of one or more tags by id (from list_tags)."""
        return await gateway.read_tags(tag_ids)

    @mcp.tool(annotations=READ_ONLY)
    async def read_history(tag_ids: list[str], start: str | None = None, end: str | None = None) -> dict:
        """Read recent values of tags from the local history buffer.
        start/end accept ISO 8601 (2027-01-14T14:00:00Z) or relative values like -30m, -2h.
        Defaults to the last 30 minutes."""
        return await gateway.read_history(tag_ids, start, end)

    @mcp.tool(annotations=READ_ONLY)
    async def get_active_alarms() -> dict:
        """List tags that are currently in alarm according to the site's policy."""
        return await gateway.get_active_alarms()

    @mcp.tool(annotations=READ_ONLY)
    async def get_event_context(at: str | None = None, minutes_before: float = 10, minutes_after: float = 5,
                                asset: str | None = None) -> dict:
        """Gather the data needed to explain what happened around a moment, e.g. "why did line 1 stop?":
        history for every tag on the asset plus when each alarm started and cleared.
        `at` accepts ISO 8601 or relative values like -15m; defaults to now."""
        return await gateway.get_event_context(at, minutes_before, minutes_after, asset)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False,
                                          openWorldHint=False))
    async def propose_write(tag_id: str, value: float, reason: str) -> dict:
        """Propose a setpoint change for a person to approve. This NEVER writes to a machine.
        It checks the value against the tag's limits and records the request in the audit log."""
        return await gateway.propose_write(tag_id, value, reason)

    return mcp
