import asyncio

import pytest
import yaml

from machinewarden.cli import _parse_target, main
from machinewarden.config import Policy
from machinewarden.discover import discover_modbus, discover_opcua, draft_policy, humanize, tag_id
from machinewarden.errors import UserError
from machinewarden.sim import Line, run_plant
from machinewarden.sim.plant import add_variable_with_id

from .conftest import free_port


@pytest.fixture
async def plant():
    opc, mb = free_port(), free_port()
    ready = asyncio.Event()
    task = asyncio.create_task(run_plant(opc, mb, tick=0.5, ready=ready, line=Line(seed=3)))
    await asyncio.wait_for(ready.wait(), 20)
    yield opc, mb
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):
        pass


def _valid(text: str) -> Policy:
    return Policy.model_validate(yaml.safe_load(text))


async def test_opcua_discovery_drafts_a_valid_read_only_policy(plant):
    opc, _ = plant
    d = await discover_opcua(f"opc.tcp://127.0.0.1:{opc}/")
    nodes = {f.node: f for f in d.found}
    assert "ns=2;s=Motor.Temp" in nodes and nodes["ns=2;s=Motor.Temp"].unit == "degC"
    assert nodes["ns=2;s=Line.Running"].data_type == "Boolean"
    assert not any(f.node.startswith("i=") for f in d.found)  # standard Server folder skipped
    policy = _valid(draft_policy(d))
    assert all(t.access == "read" for t in policy.tags)
    temp = policy.tag("line1.motor.temp")
    assert temp.node == "ns=2;s=Motor.Temp" and temp.unit == "degC" and temp.asset == "line1"
    assert policy.tag("line1.conveyor.speedsetpoint").description == "Conveyor speed setpoint"


async def test_writable_nodes_are_flagged_but_stay_read_only():
    from asyncua import Server, ua

    port = free_port()
    server = Server()
    await server.init()
    server.set_endpoint(f"opc.tcp://127.0.0.1:{port}/")
    idx = await server.register_namespace("urn:test")
    obj = await server.nodes.objects.add_object(idx, "Oven")
    sp = await add_variable_with_id(obj, ua.NodeId("Setpoint", idx), "Setpoint", ua.Variant(180.0, ua.VariantType.Double))
    await sp.set_writable()
    await add_variable_with_id(obj, ua.NodeId("Temp", idx), "Temp", ua.Variant(175.0, ua.VariantType.Double))
    async with server:
        d = await discover_opcua(f"opc.tcp://127.0.0.1:{port}/")
    flags = {f.path[-1]: f.writable_on_plc for f in d.found}
    assert flags == {"Setpoint": True, "Temp": False}
    text = draft_policy(d)
    assert "writable on the PLC" in text and "access: write" not in text.split("tags:")[1].replace("`access: write`", "")
    assert all(t.access == "read" for t in _valid(text).tags)


async def test_modbus_scan(plant):
    _, mb = plant
    d = await discover_modbus("127.0.0.1", mb, start=0, count=10)
    holding = {f.register: f.value for f in d.found if f.register_type == "holding"}
    assert set(holding) == {0, 1, 2, 3, 4, 5} and holding[1] == 240  # setpoint 24.0 x10
    assert any(f.register_type == "coil" and f.value is True for f in d.found)
    policy = _valid(draft_policy(d))
    assert policy.tag("holding_3").address == 3 and policy.tag("holding_3").description == "Holding register 3"
    assert policy.tag("coil_0").register_type == "coil"


async def test_unreachable_plc_is_explained():
    with pytest.raises(UserError, match="nothing is answering on that port"):
        await discover_opcua(f"opc.tcp://127.0.0.1:{free_port()}/", timeout=2)
    with pytest.raises(UserError, match="Couldn't connect to Modbus device"):
        await discover_modbus("127.0.0.1", free_port(), timeout=1)


def test_names_and_targets():
    assert humanize("Line.PartsCount") == "Line parts count"
    assert humanize("VFD1_OutputFreq") == "VFD 1 output freq"
    assert tag_id(["Line1", "Motor.Temp"]) == "line1.motor.temp"
    assert _parse_target("opc.tcp://10.0.0.5:4840") == ("opcua", "opc.tcp://10.0.0.5:4840", 0)
    assert _parse_target("modbus://10.0.0.6") == ("modbus", "10.0.0.6", 502)
    with pytest.raises(UserError, match="opc.tcp://"):
        _parse_target("10.0.0.5")


def test_does_not_overwrite(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "discovered-policy.yaml").write_text("mine")
    assert main(["discover", "opc.tcp://127.0.0.1:1/"]) == 2
    assert "haven't overwritten it" in capsys.readouterr().err
    assert (tmp_path / "discovered-policy.yaml").read_text() == "mine"
