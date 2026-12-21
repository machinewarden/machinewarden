"""Command line: machinewarden serve | sim | check | audit."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys

from . import __version__
from .config import load_policy


def _logging(verbose: bool) -> None:
    # stdout is the MCP channel in stdio mode, so logs must go to stderr.
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("pymodbus").setLevel(logging.WARNING)
    logging.getLogger("asyncua").setLevel(logging.ERROR)


async def _serve(args: argparse.Namespace) -> None:
    from .gateway import Gateway
    from .server import build_server

    policy = load_policy(args.policy)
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
    asyncio.run(_serve(args))
    return 0


def cmd_sim(args: argparse.Namespace) -> int:
    from .sim import run_plant

    try:
        asyncio.run(run_plant(args.opcua_port, args.modbus_port, args.period))
    except KeyboardInterrupt:
        pass
    return 0


def cmd_console(args: argparse.Namespace) -> int:
    from .console import serve_console

    policy = load_policy(args.policy)
    print(f"Machinewarden console on http://{args.host}:{args.port}  (read-only; Ctrl+C to stop)", file=sys.stderr)
    try:
        asyncio.run(serve_console(policy, args.host, args.port))
    except KeyboardInterrupt:
        pass
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    try:
        policy = load_policy(args.policy)
    except Exception as exc:
        print(f"Policy is NOT valid:\n{exc}", file=sys.stderr)
        return 1
    writable = [t.id for t in policy.tags if t.access == "write"]
    print(f"Policy OK: {len(policy.sources)} source(s), {len(policy.tags)} tag(s)")
    print(f"  read-only tags: {len(policy.tags) - len(writable)}")
    print(f"  tags a change can be proposed for: {', '.join(writable) or 'none'}")
    print(f"  approvals channel: {policy.approvals.channel}"
          + ("  (proposed changes are recorded but never written)" if policy.approvals.channel == "none" else ""))
    print(f"  read limit: {policy.limits.reads_per_minute}/minute; history every {policy.history.poll_seconds}s, "
          f"kept {policy.history.retention_days} days")
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    from pathlib import Path

    from .audit import AuditLog

    policy = load_policy(args.policy)
    log = AuditLog(Path(policy.storage.path) / "audit.db")
    if args.export:
        n = log.export_csv(args.export)
        print(f"Exported {n} rows to {args.export}")
        return 0
    for row in reversed(log.query(tool=args.tool, outcome=args.outcome, limit=args.limit)):
        print(json.dumps(row))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="machinewarden", description="Safe AI agent access to industrial machines.")
    p.add_argument("--version", action="version", version=f"machinewarden {__version__}")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("serve", help="run the MCP gateway")
    s.add_argument("--policy", required=True)
    s.add_argument("--transport", choices=["stdio", "http"], default="stdio")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    s.add_argument("--client-name", default="agent", help="name recorded in the audit log")
    s.set_defaults(func=cmd_serve)

    s = sub.add_parser("sim", help="run the simulated plant (OPC UA + Modbus)")
    s.add_argument("--opcua-port", type=int, default=4840)
    s.add_argument("--modbus-port", type=int, default=5020)
    s.add_argument("--period", type=float, default=180.0, help="seconds between scripted stoppages")
    s.set_defaults(func=cmd_sim)

    s = sub.add_parser("console", help="open the read-only web console (live values, alarms, agent activity)")
    s.add_argument("--policy", required=True)
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8080)
    s.set_defaults(func=cmd_console)

    s = sub.add_parser("check", help="validate a policy file")
    s.add_argument("--policy", required=True)
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("audit", help="show or export the audit log")
    s.add_argument("--policy", required=True)
    s.add_argument("--export", help="write the full log to this CSV file")
    s.add_argument("--tool")
    s.add_argument("--outcome", choices=["allow", "deny", "pending", "ok", "partial"])
    s.add_argument("--limit", type=int, default=50)
    s.set_defaults(func=cmd_audit)

    args = p.parse_args(argv)
    _logging(args.verbose)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
