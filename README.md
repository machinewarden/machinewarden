# Machinewarden

**Let AI talk to your machines without letting it break them.**

Machinewarden is a self-hosted gateway that lets AI agents (Claude, ChatGPT, Copilot and any other
[MCP](https://modelcontextprotocol.io) client) read data from PLCs and sensors over **OPC UA** and
**Modbus TCP**, under rules you control.

- **Deny by default.** The agent can only see tags listed in your `policy.yaml`.
- **Read-only.** v0.1 contains no code that writes to a PLC. An agent can *propose* a setpoint change;
  it is checked against your limits and logged for a person to act on.
- **Everything is audited.** Every request, decision and result goes into an append-only log.
- **Runs on site.** One process or container on your network. Nothing leaves the site unless you send it.

![Machinewarden console: an AI agent reads line 1, has a setpoint change held for approval and an unsafe one blocked, then the line jams and the console turns red](docs/console-demo.gif)

*The read-only console while an AI agent works with a simulated line: a valid change is held for a person,
an unsafe one is blocked, and the motor-current warning appears seconds before the conveyor jams.*

> Status: early alpha (v0.1). Use it on test rigs and simulators, or read-only on production
> networks after review by your controls engineer. It is an advisory tool, not a safety system.

---

## Quick start (5 minutes, no PLC needed)

Requires Python 3.11+.

```bash
git clone https://github.com/machinewarden/machinewarden.git
cd machinewarden
pip install -e .

# Terminal 1: a simulated production line (OPC UA on 4840, Modbus on 5020).
# Every 3 minutes it jams and stops, so there is something to investigate.
machinewarden sim

# Terminal 2: check the example policy
machinewarden check --policy examples/policy.yaml
```

### Connect Claude Desktop

Add this to Claude Desktop's config (`Settings > Developer > Edit Config`), using absolute paths:

```json
{
  "mcpServers": {
    "machinewarden": {
      "command": "machinewarden",
      "args": ["serve", "--policy", "/absolute/path/to/machinewarden/examples/policy.yaml"]
    }
  }
}
```

If you installed Machinewarden in a virtual environment, use the full path to the command
instead, for example `/home/you/machinewarden/.venv/bin/machinewarden` (or `...\.venv\Scripts\machinewarden.exe`
on Windows). Claude Desktop does not see your shell's `PATH`.

Restart Claude Desktop, then ask:

- "What assets can you see, and is line 1 running?"
- "Are there any active alarms?"
- "Why did line 1 stop in the last 10 minutes?"
- "Increase the conveyor speed to 30." (Watch it get validated and recorded, but not written.)

### Watch what the agent does

```bash
machinewarden console --policy examples/policy.yaml
# open http://127.0.0.1:8080
```

The console shows live values with 10-minute trends, active alarms, and every request the AI agent
made, written in plain English. It follows high-performance HMI practice: grey when normal, colour
only for alarms (red), blocked requests (amber) and changes waiting for a person (blue).
It never connects to a machine; it only reads the gateway's history and audit records, so it is
safe to leave open on a control-room screen. Run it alongside `serve` (or Claude Desktop).

### Or run it over HTTP

```bash
machinewarden serve --policy examples/policy.yaml --transport http --host 0.0.0.0 --port 8000
# MCP endpoint: http://<host>:8000/mcp
```

### Or with Docker

```bash
docker compose up --build
# simulated plant + gateway; MCP endpoint at http://localhost:8000/mcp
```

For a real site, mount your own policy at `/config/policy.yaml` and a volume at `/data`.
The HTTP endpoint has no authentication in v0.1: only expose it on a trusted network.

---

## Tools the agent gets

| Tool | What it does |
| --- | --- |
| `list_assets` | Lines/machines the policy exposes, tag counts, connection status |
| `list_tags` | Allowed tags with units, descriptions, alarm limits, write bounds |
| `read_tags` | Current values (with alarm state) |
| `read_history` | Values from the local history buffer (`-30m`, ISO timestamps) |
| `get_active_alarms` | Tags currently in alarm, per your policy |
| `get_event_context` | Everything needed to explain a moment: history for an asset plus alarm start/clear times |
| `propose_write` | Validates a setpoint change against bounds, step size and cooldown, then records it. **Never writes.** |

## The policy file

```yaml
sources:
  line1_plc:
    type: opcua
    endpoint: opc.tcp://192.168.1.20:4840
  packer:
    type: modbus
    host: 192.168.1.30
    port: 502
    unit_id: 1

tags:
  - id: line1.motor.temp            # the name the agent sees
    source: line1_plc
    node: ns=2;s=Motor.Temp
    unit: degC
    asset: line1
    alarm: { high: 80, message: "Drive motor temperature high" }

  - id: line1.conveyor.setpoint
    source: line1_plc
    node: ns=2;s=Conveyor.SpeedSetpoint
    unit: m/min
    access: write                   # proposals allowed; bounds and max_step are required
    bounds: { min: 5, max: 40, max_step: 5 }

  - id: packer.current
    source: packer
    register: 3                     # holding register (0-based)
    register_type: holding          # holding | input | coil | discrete
    scale: 0.1                      # raw 123 -> 12.3
    signed: false
    unit: A

limits:
  reads_per_minute: 60
  write_cooldown_seconds: 300

history:
  poll_seconds: 5
  retention_days: 7

approvals:
  channel: none                     # slack / teams approvals: coming in v0.2

storage:
  path: ./data                      # audit.db and history.db; relative to this policy file
```

Alarm options per tag: `high`, `low` (inclusive), `equals`, `not_equals`, and an optional `message`.
Coded values can be named with `states`, e.g. `states: { 0: Stopped, 1: Running }`; the agent and
the console both see the names.

Unknown keys, missing bounds on writable tags, duplicate ids and tags that point at unknown
sources are all rejected at start-up. Run `machinewarden check --policy policy.yaml` before deploying.

## The audit log

```bash
machinewarden audit --policy policy.yaml                 # latest entries as JSON lines
machinewarden audit --policy policy.yaml --outcome deny  # what was blocked
machinewarden audit --policy policy.yaml --export audit.csv
```

Each tool call writes a `request` row with the policy decision **before** anything runs,
then a `result` row. SQLite triggers reject any update or delete.

## Safety model

1. The agent only reaches the MCP server. The MCP server only calls the gateway.
2. The gateway asks the policy engine before every action and logs the decision first.
3. Connectors implement read operations only.
4. Write proposals are validated against min/max, max step and cooldown, and recorded as
   `pending`. A person makes the change at the HMI. Approval-gated writes come in v0.2 and will
   still never expose start/stop, mode changes or program changes.

## Roadmap

- v0.2: Slack approvals for proposed writes, approvals in the console
- v0.3: MQTT / Sparkplug B, Microsoft Teams approvals
- Later: Siemens S7, EtherNet/IP, multi-site management, SSO

## Development

```bash
pip install -e ".[dev]"
pytest
```

## Licence

Apache-2.0
