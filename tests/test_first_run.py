"""The first-run experience: friendly errors, connect-claude, defaults and the CLI."""

import json
import socket
from pathlib import Path

import pytest

from machinewarden.claude_desktop import connect
from machinewarden.cli import main
from machinewarden.config import load_policy
from machinewarden.errors import PolicyError, UserError, check_port, find_policy

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "policy.yaml"


def _policy_with(tmp_path, old, new):
    p = tmp_path / "policy.yaml"
    text = EXAMPLE.read_text()
    assert old in text
    p.write_text(text.replace(old, new))
    return p


# ---------------------------------------------------------------- policy messages
def test_typo_suggests_the_right_setting(tmp_path):
    with pytest.raises(PolicyError) as e:
        load_policy(_policy_with(tmp_path, "unit: degC", "units: degC"))
    assert str(e.value) == ("policy.yaml has a problem:\n"
                            "  - Tag line1.motor.temp: unknown setting 'units'. Did you mean 'unit'?")


def test_source_typo_gives_one_clear_hint(tmp_path):
    with pytest.raises(PolicyError) as e:
        load_policy(_policy_with(tmp_path, "endpoint: opc.tcp", "endpont: opc.tcp"))
    msg = str(e.value)
    assert "Did you mean 'endpoint'?" in msg and "modbus" not in msg


def test_bad_source_type(tmp_path):
    with pytest.raises(PolicyError, match="type must be 'opcua' or 'modbus'"):
        load_policy(_policy_with(tmp_path, "type: opcua", "type: opc-ua"))


def test_unknown_source_lists_the_real_ones(tmp_path):
    with pytest.raises(PolicyError, match="you have: line1_plc, line1_modbus"):
        load_policy(_policy_with(tmp_path, "source: line1_modbus", "source: line2_modbus"))


def test_yaml_tab_explained(tmp_path):
    with pytest.raises(PolicyError, match="spaces, not tabs"):
        load_policy(_policy_with(tmp_path, "  line1_plc:\n    type: opcua", "  line1_plc:\n\ttype: opcua"))


def test_no_pydantic_jargon_anywhere(tmp_path):
    p = _policy_with(tmp_path, "reads_per_minute: 60", "reads_per_min: 60")
    with pytest.raises(PolicyError) as e:
        load_policy(p)
    assert "pydantic" not in str(e.value).lower() and "extra_forbidden" not in str(e.value)


# ---------------------------------------------------------------- finding the policy
def test_find_policy_defaults(tmp_path):
    with pytest.raises(PolicyError, match="No policy file found"):
        find_policy(None, tmp_path)
    (tmp_path / "examples").mkdir()
    (tmp_path / "examples" / "policy.yaml").write_text("x")
    assert find_policy(None, tmp_path).name == "policy.yaml"
    (tmp_path / "policy.yaml").write_text("x")
    assert find_policy(None, tmp_path) == tmp_path / "policy.yaml"


def test_missing_file_says_not_found():
    with pytest.raises(PolicyError, match="Policy file not found: nope.yaml"):
        find_policy("nope.yaml")


def test_cli_check_reports_plainly(tmp_path, capsys):
    p = _policy_with(tmp_path, "unit: degC", "units: degC")
    assert main(["check", "--policy", str(p)]) == 2
    err = capsys.readouterr().err
    assert "Did you mean 'unit'?" in err and "Traceback" not in err
    assert main(["check", "--policy", str(EXAMPLE)]) == 0


# ---------------------------------------------------------------- ports
def test_port_in_use_is_explained():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        with pytest.raises(UserError, match=f"Port {port} is already in use, so the console can't start"):
            check_port(port, "127.0.0.1", "the console")


# ---------------------------------------------------------------- connect-claude
def test_connect_keeps_other_settings_and_backs_up(tmp_path):
    cfg = tmp_path / "Claude" / "claude_desktop_config.json"
    cfg.parent.mkdir()
    cfg.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}, "preferences": {"theme": "dark"}}))
    action, path, backup = connect(EXAMPLE, path=cfg)
    data = json.loads(cfg.read_text())
    assert action == "added" and backup and backup.exists()
    assert data["preferences"] == {"theme": "dark"} and "other" in data["mcpServers"]
    entry = data["mcpServers"]["machinewarden"]
    assert entry["args"][:3] == ["-m", "machinewarden", "serve"] and Path(entry["args"][4]).is_absolute()
    assert connect(EXAMPLE, path=cfg)[0] == "unchanged"
    assert connect(EXAMPLE, path=cfg, remove=True)[0] == "removed"
    assert "machinewarden" not in json.loads(cfg.read_text())["mcpServers"]


def test_connect_creates_missing_file(tmp_path):
    cfg = tmp_path / "claude_desktop_config.json"
    assert connect(EXAMPLE, path=cfg)[0] == "added"
    assert "machinewarden" in json.loads(cfg.read_text())["mcpServers"]


def test_connect_refuses_broken_json(tmp_path):
    cfg = tmp_path / "claude_desktop_config.json"
    cfg.write_text('{"mcpServers": {“bad”}}')
    before = cfg.read_text()
    with pytest.raises(UserError, match="formatting error"):
        connect(EXAMPLE, path=cfg)
    assert cfg.read_text() == before


def test_connect_needs_claude_installed(tmp_path):
    with pytest.raises(UserError, match="doesn't seem to be installed"):
        connect(EXAMPLE, path=tmp_path / "nope" / "claude_desktop_config.json")


# ---------------------------------------------------------------- audit in plain English
def test_audit_cli_plain_english(tmp_path, capsys):
    from machinewarden.audit import AuditLog

    text = EXAMPLE.read_text().replace("path: ./data", f"path: {tmp_path / 'data'}")
    p = tmp_path / "policy.yaml"
    p.write_text(text)
    assert main(["audit", "--policy", str(p)]) == 0
    assert "Nothing recorded yet" in capsys.readouterr().out
    log = AuditLog(tmp_path / "data" / "audit.db")
    log.request("claude-desktop", "propose_write", {"tag_id": "line1.conveyor.setpoint", "value": 45, "reason": "x"},
                "deny", "45 is outside the allowed range 5 to 40 m/min")
    log.close()
    assert main(["audit", "--policy", str(p)]) == 0
    out = capsys.readouterr().out
    assert "BLOCKED" in out and "Proposed conveyor speed setpoint 45 m/min" in out and "{" not in out


# ---------------------------------------------------------------- pip-installed experience
def test_builtin_demo_policy_matches_example():
    from machinewarden.errors import demo_policy_path

    builtin = demo_policy_path().read_text().splitlines()[1:]
    example = EXAMPLE.read_text().splitlines()[1:]
    differ = [(a, b) for a, b in zip(builtin, example) if a != b]
    assert len(builtin) == len(example) and len(differ) == 1 and "path:" in differ[0][0]
    assert load_policy(demo_policy_path()).storage.path.endswith(".machinewarden/demo")


def test_demo_falls_back_to_builtin_but_check_does_not(tmp_path, capsys, monkeypatch):
    from machinewarden.errors import demo_policy_path

    assert find_policy(None, tmp_path, allow_demo=True) == demo_policy_path()
    with pytest.raises(PolicyError, match="machinewarden init"):
        find_policy(None, tmp_path)
    monkeypatch.chdir(tmp_path)
    assert main(["check"]) == 2


def test_init_writes_a_working_policy(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["init"]) == 0
    policy = load_policy(tmp_path / "policy.yaml")
    assert policy.storage.path == str((tmp_path / "data").resolve())
    assert main(["init"]) == 2 and "haven't changed it" in capsys.readouterr().err
    assert main(["check"]) == 0


def test_demo_custom_ports_follow_into_the_policy():
    from machinewarden.cli import _point_at_demo_ports
    from machinewarden.config import load_policy
    from machinewarden.errors import demo_policy_path
    policy = load_policy(demo_policy_path())
    _point_at_demo_ports(policy, 4871, 5071)
    kinds = {s.type: s for s in policy.sources.values()}
    assert kinds["opcua"].endpoint == "opc.tcp://localhost:4871/"
    assert kinds["modbus"].port == 5071
