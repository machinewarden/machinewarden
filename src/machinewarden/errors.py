"""Errors written for people, not programmers.

Anything a user can cause (a typo in the policy, a missing file, a port that is
already taken) is turned into a short message that says what is wrong and what
to do about it. The command line prints these without a traceback.
"""

from __future__ import annotations

import difflib
import errno
import socket
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ValidationError

POLICY_NAMES = ("policy.yaml", "policy.yml", "examples/policy.yaml")


class UserError(Exception):
    """A problem the user can fix. The message is shown as it is."""


class PolicyError(UserError):
    pass


# --------------------------------------------------------------------------- finding the policy
def demo_policy_path() -> Path:
    """The demo policy shipped inside the package (points at the built-in simulator)."""
    from importlib import resources

    return Path(str(resources.files("machinewarden").joinpath("templates/demo_policy.yaml")))


def find_policy(given: str | None, cwd: Path | None = None, allow_demo: bool = False) -> Path:
    """The --policy argument, a policy file in the current folder, or (where allowed) the built-in demo."""
    if given:
        path = Path(given).expanduser()
        if not path.exists():
            raise PolicyError(
                f"Policy file not found: {given}\n"
                f"Check the path, or run the command from the folder that holds your policy file."
            )
        if path.is_dir():
            raise PolicyError(f"{given} is a folder. Give the policy file itself, for example {Path(given) / 'policy.yaml'}")
        return path
    base = cwd or Path.cwd()
    for name in POLICY_NAMES:
        if (base / name).is_file():
            return base / name
    if allow_demo:
        return demo_policy_path()
    raise PolicyError(
        "No policy file found in this folder.\n"
        "  To start one for the built-in simulator:  machinewarden init\n"
        "  To start one from your own PLC:           machinewarden discover opc.tcp://<plc-address>:4840\n"
        "  Or point at an existing file with --policy."
    )


# --------------------------------------------------------------------------- explaining validation errors
def _fields(model: type[BaseModel]) -> list[str]:
    names = []
    for name, f in model.model_fields.items():
        names.append(f.alias or name)
    return names


def _model_at(root: type[BaseModel], loc: tuple) -> type[BaseModel] | None:
    """Follow a pydantic error location to the model that owns the last key."""
    from . import config as c

    model: Any = root
    for part in loc[:-1]:
        if isinstance(part, int) or model is None:
            continue
        if model is c.Policy and part == "sources":
            model = "sources"
            continue
        if model == "sources":  # inside a source: the key is the source name, then the type tag
            model = "source"
            continue
        if model == "source":
            model = {"opcua": c.OpcUaSource, "modbus": c.ModbusSource}.get(part)
            continue
        field = model.model_fields.get(part) if isinstance(model, type) else None
        if field is None:
            field = next((f for f in model.model_fields.values() if f.alias == part), None) if isinstance(model, type) else None
        if field is None:
            return None
        ann = field.annotation
        inner = getattr(ann, "__args__", None)
        candidates = [ann, *(inner or [])]
        nxt = next((a for a in candidates if isinstance(a, type) and issubclass(a, BaseModel)), None)
        if nxt is None:  # list[Tag] and similar
            for a in candidates:
                for b in getattr(a, "__args__", ()) or ():
                    if isinstance(b, type) and issubclass(b, BaseModel):
                        nxt = b
        model = nxt
    return model if isinstance(model, type) else None


def _where(loc: tuple, data: dict) -> str:
    """'Tag line1.motor.temp', 'Source line1_plc', 'limits' ..."""
    if loc and loc[0] == "tags" and len(loc) > 1 and isinstance(loc[1], int):
        try:
            tag_id = data["tags"][loc[1]].get("id")
        except (KeyError, IndexError, TypeError, AttributeError):
            tag_id = None
        label = f"Tag {tag_id}" if tag_id else f"Tag number {loc[1] + 1}"
        rest = [str(p) for p in loc[2:-1] if not isinstance(p, int)]
        return label + (f" ({'.'.join(rest)})" if rest else "")
    if loc and loc[0] == "sources" and len(loc) > 1:
        return f"Source {loc[1]}"
    parts = [str(p) for p in loc[:-1] if not isinstance(p, int)]
    return "Policy" + (f" section '{'.'.join(parts)}'" if parts else "")


def explain(exc: ValidationError, data: dict, root: type[BaseModel], name: str = "The policy") -> str:
    lines = []
    for err in exc.errors():
        loc = tuple(err["loc"])
        # drop pydantic's union branch markers, e.g. ('sources', 'plc', 'opcua', 'endpoint')
        key = str(loc[-1]) if loc else ""
        where = _where(loc, data)
        kind = err["type"]
        if kind == "extra_forbidden":
            model = _model_at(root, loc)
            options = _fields(model) if model else []
            guess = difflib.get_close_matches(key, options, n=1, cutoff=0.6)
            hint = f" Did you mean '{guess[0]}'?" if guess else (f" Allowed: {', '.join(options)}." if options else "")
            lines.append(f"{where}: unknown setting '{key}'.{hint}")
        elif kind == "missing":
            lines.append(f"{where}: '{key}' is required.")
        elif kind in ("value_error", "assertion_error") or loc == ():
            msg = err["msg"].removeprefix("Value error, ").removeprefix("Assertion failed, ")
            lines.append(f"{where}: {msg}" if loc else msg)
        elif kind == "union_tag_invalid":
            ctx = err.get("ctx", {})
            expected = " or ".join(str(ctx.get("expected_tags", "'opcua', 'modbus'")).rsplit(", ", 1))
            lines.append(f"{where}: type must be {expected} (it says '{ctx.get('tag', '?')}').")
        elif kind in ("literal_error", "enum"):
            lines.append(f"{where}: '{key}' {err['msg'].replace('Input should be', 'must be').replace('Input tag', 'type')}.")
        else:
            lines.append(f"{where}: '{key}' {err['msg'][0].lower() + err['msg'][1:]}.")
    seen: list[str] = []
    for line in lines:  # unions can repeat the same message
        if line not in seen:
            seen.append(line)
    n = len(seen)
    head = f"{name} has {n} problems:" if n > 1 else f"{name} has a problem:"
    return head + "\n" + "\n".join(f"  - {line}" for line in seen)


# --------------------------------------------------------------------------- ports
def check_port(port: int, host: str = "127.0.0.1", what: str = "this", hint: str = "") -> None:
    """Fail early, in plain words, if a port is already taken."""
    bind = "0.0.0.0" if host in ("0.0.0.0", "") else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((bind, port))
        except OSError as exc:
            if exc.errno in (errno.EADDRINUSE, getattr(errno, "WSAEADDRINUSE", -1), 10048):
                raise UserError(f"Port {port} is already in use, so {what} can't start. {hint}".strip()) from None
            raise
