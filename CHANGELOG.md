# Changelog

## 0.1.5 (21 December 2026)

Fixes for what happens when a machine can't be read. Upgrading is recommended for everyone.

- `get_active_alarms` lists alarms it couldn't check in `not_checked`, with a warning. Before, an
  unreachable PLC looked the same as "no alarms". The console does the same.
- OPC UA values with a bad or uncertain status are now reported as unreadable. With asyncua 3 they were
  treated as real values, which could raise a false alarm or hide a real one.
- One mistyped OPC UA node, or a tag holding text, no longer stops history for every tag.
- `list_assets` notices when an OPC UA server has gone away.
- A Modbus device that stops replying is given up on after two missed replies (about 6 seconds),
  instead of 6 seconds for every tag. One slow machine no longer holds up the others.
- Proposed changes: refused if the current value can't be read, because `max_step` can't be checked;
  counted towards `reads_per_minute`; and `write_cooldown_seconds` now works, starting when a change
  to that tag is recorded.
- With `approvals.channel` set to `slack` or `teams`, proposals no longer claim to be waiting for
  approval there. Nothing is sent yet, and `machinewarden check` says so.
- `get_event_context` returns far less data, respects `max_tags_per_read`, and finds every recorded alarm
  start and clear, however long the window. In `summary`, `points` is now called `samples`.
- Thinned history keeps the low and high points, so short stops and spikes stay visible.
- Running the demo and Claude Desktop together no longer polls the PLC twice.
- The documentation is clearer about what the audit log does and doesn't protect against.

## 0.1.4 (21 December 2026)

- Works straight after `pip install machinewarden`: `demo` and `connect-claude` use a built-in demo
  policy when there's no `policy.yaml` in the folder.
- `machinewarden init` writes a starter `policy.yaml` for the simulated line.
- The README's demo image now shows on PyPI.
- Works with asyncua 3.0 (the OPC UA library), which a fresh install now picks up. 0.1.3 installed
  fresh could start the demo without the simulated line ever answering.
- If the simulated line fails to start, `demo` now says so instead of waiting silently.
- `demo --opcua-port/--modbus-port` now also points the built-in policy at those ports.
- Upper bounds on dependencies, so a future major release can't break an install the same way.

## 0.1.3 (21 December 2026)

- `machinewarden discover` finds what a PLC offers and writes a draft policy.
  - OPC UA: browses the server and lists every readable value with its node ID, type, current value
    and units, and flags values the PLC itself allows writes to.
  - Modbus TCP: scans a range of addresses and shows which respond, with their raw values.
  - The draft is always read-only. Discovery never writes to the device.
- The simulator now publishes engineering units, as many real PLCs do.

## 0.1.2 (21 December 2026)

Smoother first ten minutes.

- `machinewarden connect-claude` adds Machinewarden to Claude Desktop for you, keeping your other
  settings and saving a backup. `--remove` undoes it.
- `machinewarden demo` starts the simulated line and the console together and opens your browser.
- The simulated conveyor now jams about 45 seconds after starting, then every three minutes.
- Claude recognises questions about lines, machines, alarms and downtime without being told to use
  Machinewarden.
- Policy mistakes are explained in plain English, with suggestions such as "Did you mean 'unit'?"
- Starting something twice now says which port is in use instead of showing a Python error.
- Commands use `policy.yaml` (or `examples/policy.yaml`) in the current folder if you don't pass `--policy`.
- `machinewarden audit` shows activity in plain English. `--json` gives the raw rows.

## 0.1.1 (21 December 2026)

- New read-only web console: live values with trends, active alarms, and everything the AI did.
  It never connects to a machine.
- Tags can name coded values with `states`, for example `{ 0: Stopped, 1: Running }`.

## 0.1.0 (21 December 2026)

First release.

- OPC UA and Modbus TCP connectors, read-only.
- Seven MCP tools for AI assistants, including `get_event_context` for explaining stoppages.
- Deny-by-default policy file with alarms, rate limits and bounds for proposed changes.
- Append-only audit log and a seven-day history buffer.
- Simulated production line for demos and tests.
