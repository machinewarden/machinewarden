"""Add Machinewarden to Claude Desktop's config without hand-editing JSON.

The config file also holds the user's own preferences, so this:
  - never changes anything except mcpServers.<name>
  - refuses to touch a file it can't parse, rather than overwrite it
  - keeps a timestamped backup of the previous file
  - writes atomically, so a crash can't leave a half-written file
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from .errors import UserError


def config_path() -> Path:
    system = platform.system()
    if system == "Darwin":
        return Path.home() / "Library/Application Support/Claude/claude_desktop_config.json"
    if system == "Windows":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming")) / "Claude/claude_desktop_config.json"
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "Claude/claude_desktop_config.json"


def server_entry(policy: Path, client_name: str = "claude-desktop") -> dict:
    # The full path to this Python (inside the user's virtual environment) means Claude Desktop
    # doesn't need machinewarden on its PATH, which it usually can't see.
    return {
        "command": sys.executable,
        "args": ["-m", "machinewarden", "serve", "--policy", str(policy.resolve()), "--client-name", client_name],
    }


def _read(path: Path) -> dict:
    if not path.exists():
        return {}
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        return {}
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise UserError(
            f"Claude Desktop's config file has a formatting error at line {exc.lineno}, column {exc.colno}, "
            f"so I haven't changed it.\nFile: {path}\n"
            "Fix the error (often a missing comma or a curly quote), or open Claude Desktop > Settings > Developer > Edit Config."
        ) from None
    if not isinstance(data, dict):
        raise UserError(f"Claude Desktop's config file isn't in the expected format, so I haven't changed it.\nFile: {path}")
    return data


def _write(path: Path, data: dict) -> Path | None:
    backup = None
    if path.exists():
        backup = path.with_name(f"{path.name}.bak-{datetime.now():%Y%m%d-%H%M%S}")
        shutil.copy2(path, backup)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".claude_config_", suffix=".json")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)
    return backup


def connect(policy: Path, name: str = "machinewarden", path: Path | None = None,
            remove: bool = False) -> tuple[str, Path, Path | None]:
    """Returns (what happened, config file, backup file or None)."""
    path = path or config_path()
    if not path.parent.exists():
        raise UserError(
            "Claude Desktop doesn't seem to be installed on this computer "
            f"(there's no {path.parent}).\nInstall it from https://claude.ai/download, open it once, then run this again."
        )
    data = _read(path)
    servers = data.get("mcpServers")
    if servers is None:
        servers = {}
    if not isinstance(servers, dict):
        raise UserError(f"'mcpServers' in Claude Desktop's config isn't in the expected format, so I haven't changed it.\nFile: {path}")

    if remove:
        if name not in servers:
            return "not-found", path, None
        del servers[name]
        data["mcpServers"] = servers
        return "removed", path, _write(path, data)

    entry = server_entry(policy)
    if servers.get(name) == entry:
        return "unchanged", path, None
    action = "updated" if name in servers else "added"
    servers[name] = entry
    data["mcpServers"] = servers
    return action, path, _write(path, data)
