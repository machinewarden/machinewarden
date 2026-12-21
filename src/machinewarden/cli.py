"""Command line: machinewarden demo | connect-claude | init | discover | serve | console | sim | check | audit."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

from . import __version__
from .config import Policy, load_policy
from .errors import UserError, check_port, find_policy

SIM_HINT = "Is the simulator already running in another window?"


def _logging(verbose: bool) -> None:
    # stdout is the MCP channel in stdio mode, so logs must go to stderr.
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("pymodbus").setLevel(logging.WARNING)
    logging.getLogger("asyncua").setLevel(logging.ERROR)


def _say(msg: str = "") -> None:
    print(msg, file=sys.stderr, flush=True)


def _policy(args: argparse.Namespace, allow_demo: bool = True) -> tuple[Path, Policy]:
    from .errors import demo_policy_path

    path = find_policy(getattr(args, "policy", None), allow_demo=allow_demo)
    if path == demo_policy_path():
        _say("No policy.yaml here, so using the built-in demo policy (simulated line 1).\n"
             "For your own machines, run machinewarden init or machinewarden discover.")
    return path, load_policy(path)


# --------------------------------------------------------------------------- serve
async def _serve(args: argparse.Namespace, policy: Policy) -> None:
    from .gateway import Gateway
    from .server import build_server

    gateway = Gateway(policy, client_name=args.client_name)
    await gateway.start()
    mcp = build_server(gateway)
    try:
        if args.transport == "stdio":
            await mcp.run_stdio_async()
        else:
            await mcp.run_streamable_http_async(host=args.host, port=args.port)
    finally:
        await gateway.stop()
        gateway.close()


def cmd_serve(args: argparse.Namespace) -> int:
    path, policy = _policy(args)
    if args.transport == "http":
        check_port(args.port, args.host, "the gateway", "Is machinewarden serve already running?")
        _say(f"Machinewarden is serving {path.name} at http://{args.host}:{args.port}/mcp  (Ctrl+C to stop)")
    elif sys.stdin.isatty():
        _say("Machinewarden is waiting for an AI app to connect over stdin.\n"
             "This is the command Claude Desktop runs for you, so you don't normally start it yourself.\n"
             "  To connect Claude Desktop:  machinewarden connect-claude\n"
             "  To watch what the AI does:  machinewarden console\n"
             "Press Ctrl+C to stop.")
    try:
        asyncio.run(_serve(args, policy))
    except KeyboardInterrupt:
        pass
    return 0


# --------------------------------------------------------------------------- sim
def cmd_sim(args: argparse.Namespace) -> int:
    from .sim import run_plant

    check_port(args.opcua_port, "0.0.0.0", "the simulator", SIM_HINT)
    check_port(args.modbus_port, "0.0.0.0", "the simulator", SIM_HINT)
    _say(f"Simulated line 1 is running (OPC UA on port {args.opcua_port}, Modbus on {args.modbus_port}).\n"
         f"The conveyor jams after about {args.first_jam:g} s, then every {args.period:g} s. Ctrl+C to stop.")
    try:
        asyncio.run(run_plant(args.opcua_port, args.modbus_port, args.period, first_jam=args.first_jam))
    except KeyboardInterrupt:
        pass
    return 0


# --------------------------------------------------------------------------- console
def cmd_console(args: argparse.Namespace) -> int:
    from .console import serve_console

    path, policy = _policy(args)
    check_port(args.port, args.host, "the console", "Is the console already open in another window? Or use --port 8081.")
    url = f"http://{args.host}:{args.port}"
    _say(f"Machinewarden console: {url}  (read-only, using {path.name}; Ctrl+C to stop)")
    if args.open:
        import webbrowser
        webbrowser.open(url)
    try:
        asyncio.run(serve_console(policy, args.host, args.port))
    except KeyboardInterrupt:
        pass
    return 0


# --------------------------------------------------------------------------- demo
async def _demo(policy: Policy, args: argparse.Namespace) -> None:
    from .console import serve_console
    from .gateway import Gateway
    from .sim import run_plant

    ready = asyncio.Event()
    plant = asyncio.create_task(run_plant(args.opcua_port, args.modbus_port, args.period, ready=ready,
                                          first_jam=args.first_jam))
    waiter = asyncio.create_task(ready.wait())
    done, _ = await asyncio.wait({plant, waiter}, timeout=60, return_when=asyncio.FIRST_COMPLETED)
    if plant in done:  # the simulator crashed while starting: say so instead of waiting forever
        waiter.cancel()
        exc = plant.exception()
        raise UserError(f"The simulated line couldn't start: {exc}\n"
                        "Please report this at https://github.com/machinewarden/machinewarden/issues") from exc
    if not done:
        raise UserError("The simulated line didn't start within 60 seconds. Try again, or run machinewarden sim "
                        "on its own to see what's happening.")
    # Record history so the console has live values straight away, even before an AI app connects.
    recorder = Gateway(policy, client_name="demo")
    await recorder.start(poll=True)
    url = f"http://127.0.0.1:{args.port}"
    _say(f"\nMachinewarden demo is running.\n"
         f"  Console:   {url}\n"
         f"  Line 1:    simulated; the conveyor jams in about {args.first_jam:g} s, then every {args.period:g} s\n"
         f"  Next:      ask Claude Desktop \"Is line 1 OK?\" (run machinewarden connect-claude first if you haven't)\n"
         f"Press Ctrl+C to stop.\n")
    if not args.no_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        await serve_console(policy, "127.0.0.1", args.port)
    finally:
        await recorder.stop()
        recorder.close()
        plant.cancel()


def _point_at_demo_ports(policy, opcua_port: int, modbus_port: int) -> None:
    """The demo starts the simulator on the ports given; make sources that point at the simulator use them."""
    from urllib.parse import urlsplit, urlunsplit
    for src in policy.sources.values() if isinstance(policy.sources, dict) else policy.sources:
        if src.type == "opcua":
            u = urlsplit(src.endpoint)
            if u.hostname in ("localhost", "127.0.0.1") and u.port in (4840, opcua_port):
                src.endpoint = urlunsplit(u._replace(netloc=f"{u.hostname}:{opcua_port}"))
        elif src.type == "modbus" and src.host in ("localhost", "127.0.0.1") and src.port in (5020, modbus_port):
            src.port = modbus_port


def cmd_demo(args: argparse.Namespace) -> int:
    path, policy = _policy(args)
    _point_at_demo_ports(policy, args.opcua_port, args.modbus_port)
    check_port(args.opcua_port, "0.0.0.0", "the demo", SIM_HINT + " Stop it first: the demo starts its own.")
    check_port(args.modbus_port, "0.0.0.0", "the demo", SIM_HINT + " Stop it first: the demo starts its own.")
    check_port(args.port, "127.0.0.1", "the demo console", "Is the console already open in another window?")
    try:
        asyncio.run(_demo(policy, args))
    except KeyboardInterrupt:
        _say("Demo stopped.")
    return 0


# --------------------------------------------------------------------------- connect-claude
def cmd_connect_claude(args: argparse.Namespace) -> int:
    from .claude_desktop import connect

    if args.remove:
        action, cfg, backup = connect(Path("."), args.name, remove=True)
        if action == "not-found":
            _say(f"Claude Desktop has no '{args.name}' entry, so there was nothing to remove.")
        else:
            _say(f"Removed '{args.name}' from Claude Desktop. Backup of the old file: {backup}")
            _say("Quit Claude Desktop completely and open it again.")
        return 0

    path, _ = _policy(args)  # validates the policy before Claude Desktop ever runs it
    action, cfg, backup = connect(path, args.name)
    if action == "unchanged":
        _say(f"Claude Desktop is already set up to use Machinewarden with {path.resolve()}.")
    else:
        _say(f"{'Added' if action == 'added' else 'Updated'} Machinewarden in Claude Desktop's settings.")
        _say(f"  Policy:  {path.resolve()}")
        _say(f"  Config:  {cfg}")
        if backup:
            _say(f"  Backup:  {backup}")
    _say("\nNext: quit Claude Desktop completely (Cmd+Q on a Mac, or right-click the tray icon > Quit on Windows),\n"
         "open it again, and ask in a new chat: \"Is line 1 running? Any alarms?\"")
    return 0


# --------------------------------------------------------------------------- init
def cmd_init(args: argparse.Namespace) -> int:
    from .errors import demo_policy_path

    out = Path(args.out)
    if out.exists() and not args.force:
        raise UserError(f"{out} already exists, so I haven't changed it. Use --out another.yaml, or --force to replace it.")
    text = demo_policy_path().read_text()
    text = text.replace("# Built-in demo policy for the simulated line (machinewarden demo).",
                        "# Machinewarden policy. This starter points at the built-in simulator (machinewarden sim).", 1)
    text = text.replace("  path: ~/.machinewarden/demo   # records for the built-in demo", "  path: ./data")
    out.write_text(text)
    _say(f"Wrote {out}. It's set up for the built-in simulated line, so you can try it straight away:\n"
         "  machinewarden connect-claude\n"
         "  machinewarden demo\n"
         "When you're ready for a real PLC, edit the sources and tags, or start from what the PLC offers:\n"
         "  machinewarden discover opc.tcp://<plc-address>:4840")
    return 0


# --------------------------------------------------------------------------- discover
def _parse_target(target: str) -> tuple[str, str, int]:
    from urllib.parse import urlparse

    t = target.strip()
    if t.startswith("opc.tcp://"):
        return "opcua", t, 0
    if t.startswith("modbus://"):
        u = urlparse(t)
        if not u.hostname:
            raise UserError(f"Can't read a host from {target}. Use modbus://192.168.1.30 or modbus://192.168.1.30:502")
        return "modbus", u.hostname, u.port or 502
    raise UserError(
        f"Don't know how to reach {target!r}.\n"
        "Use an OPC UA address like opc.tcp://192.168.1.20:4840, or a Modbus device like modbus://192.168.1.30:502"
    )


def cmd_discover(args: argparse.Namespace) -> int:
    from .discover import discover_modbus, discover_opcua, draft_policy, summary_table

    kind, where, port = _parse_target(args.target)
    out = Path(args.out)
    if out.exists() and not args.force:
        raise UserError(f"{out} already exists, so I haven't overwritten it. Use --out another.yaml, or --force to replace it.")
    if kind == "opcua":
        _say(f"Browsing {where} (read-only; nothing is written to the PLC)...")
        d = asyncio.run(discover_opcua(where, max_nodes=args.max_nodes))
    else:
        _say(f"Scanning {where}:{port}, addresses {args.start} to {args.start + args.count - 1} "
             "(read-only; nothing is written to the device)...")
        d = asyncio.run(discover_modbus(where, port, args.unit_id, args.start, args.count))
    if not d.found:
        _say("\nFound no readable values." + (
            " The server may keep its values in a namespace this scan skips, or need a login."
            if kind == "opcua" else
            f" Try another range with --start and --count, or check the unit id (now {args.unit_id})."))
        return 1
    print(summary_table(d))
    out.write_text(draft_policy(d, args.source_name, args.unit_id))
    extra = " (stopped at --max-nodes; raise it to see more)" if d.truncated else ""
    _say(f"\nFound {len(d.found)} readable value{'s' if len(d.found) != 1 else ''}{extra}.")
    _say(f"Wrote a draft policy to {out}. Every tag in it is read-only.")
    _say("Next:\n"
         f"  1. Open {out} and delete everything the AI shouldn't see.\n"
         "  2. Give the rest clear descriptions, units and alarms.\n"
         f"  3. machinewarden check --policy {out}")
    if kind == "modbus":
        _say("  Modbus devices don't name their registers, so compare the raw values with your HMI to work out "
             "what each one is.")
    return 0


# --------------------------------------------------------------------------- check
def cmd_check(args: argparse.Namespace) -> int:
    path, policy = _policy(args, allow_demo=False)
    writable = [t.id for t in policy.tags if t.access == "write"]
    print(f"{path.name} is OK: {len(policy.sources)} source(s), {len(policy.tags)} tag(s)")
    print(f"  read-only tags: {len(policy.tags) - len(writable)}")
    print(f"  tags a change can be proposed for: {', '.join(writable) or 'none'} (never written)")
    print(f"  read limit: {policy.limits.reads_per_minute}/minute; history every {policy.history.poll_seconds:g} s, "
          f"kept {policy.history.retention_days} days")
    if policy.approvals.channel != "none":
        print(f"  note: approvals.channel is '{policy.approvals.channel}', but this version can't send approval "
              "requests. Proposals are only recorded.")
    print(f"  records kept in: {policy.storage.path}")
    return 0


# --------------------------------------------------------------------------- audit
def cmd_audit(args: argparse.Namespace) -> int:
    from .audit import AuditLog
    from .console import recent_activity

    _, policy = _policy(args)
    if args.export:
        log = AuditLog(Path(policy.storage.path) / "audit.db")
        n = log.export_csv(args.export)
        log.close()
        print(f"Exported {n} rows to {args.export}")
        return 0
    if args.json:
        log = AuditLog(Path(policy.storage.path) / "audit.db")
        for row in reversed(log.query(tool=args.tool, outcome=args.outcome, limit=args.limit)):
            print(json.dumps(row))
        log.close()
        return 0
    rows = recent_activity(policy, args.limit, args.tool, args.outcome)
    if not rows:
        print("Nothing recorded yet. Every request an AI app makes through Machinewarden will appear here.")
        return 0
    label = {"allow": "allowed", "deny": "BLOCKED", "pending": "HELD"}
    for r in reversed(rows):
        when = datetime.fromisoformat(r["ts"]).astimezone().strftime("%d %b %H:%M:%S")
        print(f"{when}  {label.get(r['outcome'], r['outcome']):<8} {r['text']}  ({r['client']})")
    return 0


# --------------------------------------------------------------------------- main
def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="machinewarden",
        description="Let AI read your machines safely. Start with: machinewarden demo",
    )
    p.add_argument("--version", action="version", version=f"machinewarden {__version__}")
    p.add_argument("-v", "--verbose", action="store_true", help="show detailed logs")
    sub = p.add_subparsers(dest="cmd", required=True, metavar="command")
    policy_help = "policy file (default: policy.yaml in this folder, or the built-in demo)"

    s = sub.add_parser("demo", help="start the simulated line and the console together (best way to start)")
    s.add_argument("--policy", help=policy_help)
    s.add_argument("--port", type=int, default=8080, help="console port")
    s.add_argument("--opcua-port", type=int, default=4840)
    s.add_argument("--modbus-port", type=int, default=5020)
    s.add_argument("--first-jam", type=float, default=45, help="seconds until the first jam")
    s.add_argument("--period", type=float, default=180, help="seconds between jams after that")
    s.add_argument("--no-browser", action="store_true", help="don't open the console in a browser")
    s.set_defaults(func=cmd_demo)

    s = sub.add_parser("connect-claude", help="add Machinewarden to Claude Desktop (keeps your other settings)")
    s.add_argument("--policy", help=policy_help)
    s.add_argument("--name", default="machinewarden", help="name shown in Claude Desktop")
    s.add_argument("--remove", action="store_true", help="remove Machinewarden from Claude Desktop")
    s.set_defaults(func=cmd_connect_claude)

    s = sub.add_parser("console", help="open the read-only web console")
    s.add_argument("--policy", help=policy_help)
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--open", action="store_true", help="open it in your browser")
    s.set_defaults(func=cmd_console)

    s = sub.add_parser("serve", help="run the gateway (Claude Desktop starts this for you)")
    s.add_argument("--policy", help=policy_help)
    s.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--client-name", default="agent", help="name recorded in the audit log")
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("sim", help="run only the simulated line (OPC UA + Modbus)")
    s.add_argument("--opcua-port", type=int, default=4840)
    s.add_argument("--modbus-port", type=int, default=5020)
    s.add_argument("--first-jam", type=float, default=45, help="seconds until the first jam")
    s.add_argument("--period", type=float, default=180.0, help="seconds between jams after that")
    s.set_defaults(func=cmd_sim)

    s = sub.add_parser("init", help="write a starter policy.yaml in this folder")
    s.add_argument("--out", default="policy.yaml")
    s.add_argument("--force", action="store_true", help="replace the file if it exists")
    s.set_defaults(func=cmd_init)

    s = sub.add_parser("discover", help="list what a PLC offers and write a draft policy")
    s.add_argument("target", help="opc.tcp://host:4840 or modbus://host:502")
    s.add_argument("--out", default="discovered-policy.yaml", help="where to write the draft policy")
    s.add_argument("--force", action="store_true", help="overwrite --out if it exists")
    s.add_argument("--source-name", default="plc1", help="name for this device in the policy")
    s.add_argument("--max-nodes", type=int, default=2000, help="OPC UA: stop after this many values")
    s.add_argument("--unit-id", type=int, default=1, help="Modbus unit id")
    s.add_argument("--start", type=int, default=0, help="Modbus: first address to scan")
    s.add_argument("--count", type=int, default=100, help="Modbus: how many addresses to scan")
    s.set_defaults(func=cmd_discover)

    s = sub.add_parser("check", help="check a policy file for mistakes")
    s.add_argument("--policy", help=policy_help)
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("audit", help="show what the AI did, or export the log")
    s.add_argument("--policy", help=policy_help)
    s.add_argument("--export", metavar="FILE.csv", help="write the full log to a CSV file")
    s.add_argument("--tool")
    s.add_argument("--outcome", choices=["allow", "deny", "pending"], help="only allowed, blocked (deny) or held (pending)")
    s.add_argument("--limit", type=int, default=50)
    s.add_argument("--json", action="store_true", help="raw log rows as JSON lines")
    s.set_defaults(func=cmd_audit)

    args = p.parse_args(argv)
    _logging(args.verbose)
    try:
        return args.func(args)
    except UserError as exc:
        _say(f"\n{exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
