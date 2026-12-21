# Machinewarden

**Let AI talk to your machines without letting it break them.**

Machinewarden lets AI assistants such as Claude and ChatGPT read live data from your PLCs and
sensors, so you can ask questions about your production line in plain English. You decide exactly
what the AI can see, it can never change anything on a machine, and every request it makes is recorded.

![The Machinewarden console while an AI assistant checks line 1: a speed change is held for a person to approve, an unsafe one is blocked, and the screen turns red when a motor-current warning comes just before the conveyor jams](https://machinewarden.dev/console-demo.gif)

*The Machinewarden console during a session with a simulated production line.*

---

## What you can ask

Once Machinewarden is connected, you can ask an AI assistant things like:

- "Is line 1 running? Are there any alarms?"
- "Why did line 1 stop at 11:43?"
- "How has the motor temperature changed over the last hour?"
- "Can we run the conveyor at 28 m/min?"

On the simulated line, Claude's answer to *"why did it stop?"* looks like this:

> Line 1 stopped with a conveyor jam (fault 3) at 11:43:43. In the 25 seconds before each stop,
> motor current climbed from about 6 A to 11 A, which suggests something is loading the belt.
> I'd have someone inspect the conveyor, with the line isolated, before restarting it.

## Why it's safe to connect

- **It only sees what you list.** You write a short policy file naming the readings the AI may use.
  Everything else on the network is invisible to it.
- **It can't change anything.** There is no code in Machinewarden that writes to a PLC. If the AI
  suggests a new setpoint, Machinewarden checks it against your limits and records it for a person
  to act on. Nothing is written.
- **Everything is recorded.** Every request, whether it was allowed or blocked, and what came back,
  goes into an append-only log. Neither the AI nor Machinewarden can edit or delete entries, but anyone
  with access to the file on that PC could, so protect the folder it's in.
- **It stays on site.** Machinewarden runs on a PC or Raspberry Pi on your network. Your machine
  data only goes to the AI assistant you choose to connect.

> **Early version (0.1).** Use it with simulators and test rigs, or read-only on a production
> network after your controls engineer has reviewed it. It's an advisory tool, not a safety system.
> See [current limits](#current-limits).

## Who it's for

- **System integrators** who want to offer customers an AI assistant on the lines they build and
  maintain, without taking on the risk of AI changing a machine.
- **Manufacturers** who have PLCs but no data team, and want quick answers about downtime and alarms.
- **Controls engineers** who want to try AI on plant data with guardrails they can read and check.

---

## Try it in 10 minutes (no PLC needed)

Machinewarden comes with a simulated production line. Its conveyor jams about 45 seconds after you
start it, then every three minutes, so there's always something to investigate.

**You need:** Python 3.11 or newer and [Claude Desktop](https://claude.ai/download). Any other AI
app that supports MCP will also work.

### 1. Install

```bash
python3 -m venv machinewarden-env
source machinewarden-env/bin/activate     # on Windows: machinewarden-env\Scripts\activate
pip install machinewarden
```

Or, to work with the source code: `git clone https://github.com/machinewarden/machinewarden.git`,
then `pip install -e .` inside the folder.

### 2. Connect Claude Desktop

```bash
machinewarden connect-claude
```

This adds Machinewarden to Claude Desktop's settings for you. It keeps all your other settings and
saves a backup of the old file first. Then **fully quit Claude Desktop** (Cmd+Q on a Mac, or
right-click the tray icon and choose Quit on Windows) and open it again.

<details>
<summary>Prefer to edit the settings yourself?</summary>

In Claude Desktop, go to **Settings → Developer → Edit Config** and add this inside `mcpServers`,
using full paths for your computer:

```json
"machinewarden": {
  "command": "/full/path/to/machinewarden/.venv/bin/python",
  "args": ["-m", "machinewarden", "serve", "--policy", "/full/path/to/machinewarden/examples/policy.yaml"]
}
```

On Windows the command is `C:\full\path\to\machinewarden\.venv\Scripts\python.exe`.
</details>

### 3. Start the demo

```bash
machinewarden demo
```

This starts the simulated line and opens the console in your browser, showing live values, alarms,
and everything the AI does as it happens. Leave this window open.

### 4. Ask Claude

In a new Claude Desktop chat, ask:

1. *"Is line 1 running? Any alarms?"*
2. *"Increase the conveyor speed to 28 m/min."* The change is checked against the limits and
   recorded for a person to make. It is not written.
3. *"Set it to 45."* This is blocked, because it's outside the safe range in the policy.
4. When the console turns red, ask: *"Why did line 1 just stop?"*

Watch each request appear in the console as you go. Afterwards, `machinewarden audit` lists
everything the AI did, in plain English.

---

## Connect your own machines

Everything Machinewarden can see is set in one policy file. Run `machinewarden init` to get a
starter `policy.yaml` in the current folder, or let Machinewarden look at your PLC and draft one for you.

### Let Machinewarden find what's there

```bash
machinewarden discover opc.tcp://192.168.1.20:4840      # an OPC UA server
machinewarden discover modbus://192.168.1.30:502        # a Modbus TCP device
```

For OPC UA, this lists every readable value the PLC offers, with its node ID, type, current value
and units. For Modbus, it scans a range of addresses (0 to 99 by default; change it with `--start`
and `--count`) and shows the raw values, so you can match them against your HMI.

Either way, it writes `discovered-policy.yaml`, a draft with every value in it. Discovery only reads,
and every tag in the draft is read-only, even ones the PLC would let other software write to.
**Delete what the AI shouldn't see, give the rest clear names, then run `machinewarden check`.**

Or write the policy yourself, as below.

### 1. Say where your machines are

```yaml
sources:
  line1_plc:                        # any name you like
    type: opcua
    endpoint: opc.tcp://192.168.1.20:4840
  packer:
    type: modbus
    host: 192.168.1.30
    port: 502
```

### 2. List the readings the AI may use

```yaml
tags:
  - id: line1.motor.temp            # the name the AI sees
    source: line1_plc
    node: ns=2;s=Motor.Temp         # where the value lives on the PLC
    description: Motor temperature
    unit: degC
    asset: line1
    alarm: { high: 80, message: "Motor temperature high" }

  - id: line1.state
    source: line1_plc
    node: ns=2;s=Line.Running
    description: Line state
    states: { 0: Stopped, 1: Running }   # show names instead of numbers

  - id: packer.current
    source: packer
    register: 3                     # Modbus holding register (counting from 0)
    scale: 0.1                      # the PLC stores 123, you mean 12.3
    description: Packer motor current
    unit: A
```

| Setting | What it does |
| --- | --- |
| `id` | The name the AI and the console use for this reading |
| `description`, `unit` | Shown to the AI and in the console. Short names work best |
| `asset` | Groups readings by line or machine |
| `alarm` | When to flag the value: `high`, `low`, `equals` or `not_equals`, plus an optional `message` |
| `states` | Names for coded values such as run states and fault codes |
| `register_type` | For Modbus: `holding` (default), `input`, `coil` or `discrete` |
| `access: write` | Lets the AI *propose* changes to this value. Requires `bounds: { min, max, max_step }`. Nothing is ever written |

### 3. Check it

```bash
machinewarden check --policy my-site.yaml
```

Typos, missing limits on proposable values, duplicate names and readings that point at an unknown
source are all caught here, before anything connects, with a plain explanation such as
*"Tag line1.motor.temp: unknown setting 'units'. Did you mean 'unit'?"*

Every command looks for `policy.yaml` in the current folder if you don't pass `--policy`. Where
there isn't one, it uses the built-in demo policy for the simulated line.

### 4. Run it

Run `machinewarden connect-claude --policy my-site.yaml` to point Claude Desktop at your policy
instead of the example, or run Machinewarden on a site PC and connect to it over HTTP:

```bash
machinewarden serve --policy my-site.yaml --transport http --host 0.0.0.0 --port 8000
# AI apps connect to http://<that-pc>:8000/mcp
```

The HTTP connection has no login yet, so only use it on a network you trust.

---

## See what the AI did

**In the console:** `machinewarden console --policy my-site.yaml`, then open http://127.0.0.1:8080.
Normal activity is grey. Alarms are red, blocked requests are amber, and changes waiting for a person
are blue.

**From the command line:**

```bash
machinewarden audit                       # recent requests, in plain English
machinewarden audit --outcome deny        # only what was blocked
machinewarden audit --export audit.csv    # the full log, for a spreadsheet
```

Each request is logged with its decision *before* anything runs, then again with the result. (For a
proposed change, the current value is read first, because the decision depends on it.)

## What the AI can do

| Tool | In plain words |
| --- | --- |
| `list_assets` | See which lines and machines are available |
| `list_tags` | See which readings it may use, with units and alarm limits |
| `read_tags` | Read current values |
| `read_history` | Read recent values (the last 7 days by default) |
| `get_active_alarms` | Check which readings are in alarm |
| `get_event_context` | Gather everything around a moment, such as a stoppage, to explain it |
| `propose_write` | Suggest a setpoint change. It's checked and recorded, **never written** |

Machinewarden will never offer tools to start or stop machines, change modes or change PLC programs.

## Current limits

Version 0.1 is a working foundation. Before it runs on a real site, these are the gaps to know about:

- **OPC UA security:** it connects without encryption or login, and so does `discover`. Many real
  OPC UA servers require a username and password or certificates. This is coming next.
- **Modbus:** it reads single 16-bit registers. 32-bit values across two registers are coming next.
- **No login** on the HTTP connection or the console yet.
- **Approvals:** proposed changes are recorded, but there's no approval workflow yet (planned:
  Slack and Teams).
- **Tested against the simulator**, not yet against a wide range of real PLCs. If you try it on
  real hardware, please tell us how it went.
- **History is numbers only.** Text values can be read live but aren't recorded.
- **The audit log isn't tamper-proof.** Someone with access to the file could change it.
- **Docker:** a `docker-compose.yml` is included but hasn't been widely tested yet.

## Troubleshooting

- **Machinewarden doesn't appear in Claude Desktop.** Run `machinewarden connect-claude` again, then
  fully quit and reopen the app (closing the window isn't enough).
- **Claude doesn't use Machinewarden.** Check that it's switched on in the chat's tools menu, and
  use a normal chat rather than a coding or file session. Mentioning "Machinewarden" in your first
  question also helps.
- **The console says "No readings yet".** Readings are recorded while Claude Desktop or
  `machinewarden demo` is running.
- **Values show "No reading".** Check that the simulator or your PLC is running and reachable, and
  that the `node` or `register` in your policy is correct.
- **"Port … is already in use".** Something is already running there, usually a demo, simulator or
  console in another window. Stop it, or choose another port with `--port`.

## Roadmap

- **Next:** OPC UA security, 32-bit Modbus values, login for HTTP and the console
- **Then:** approvals in Slack and in the console, then Microsoft Teams
- **Later:** MQTT / Sparkplug B, Siemens S7, EtherNet/IP, multi-site management

## Contributing and development

```bash
pip install -e ".[dev]"
pytest
```

Questions, feedback, or want to try it on your own equipment? Email **hello@machinewarden.dev**.

## Licence

Apache-2.0
