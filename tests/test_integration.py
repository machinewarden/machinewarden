"""End to end: simulated plant <- connectors <- gateway <- MCP server <- MCP client."""

import asyncio
import json

import pytest

from machinewarden.gateway import Gateway
from machinewarden.server import build_server
from machinewarden.sim import Line, run_plant

from .conftest import free_port, make_policy


@pytest.fixture
async def plant():
    opc, mb = free_port(), free_port()
    line = Line(period=180, seed=7)
    ready = asyncio.Event()
    task = asyncio.create_task(run_plant(opc, mb, tick=0.2, ready=ready, line=line))
    await asyncio.wait_for(ready.wait(), 20)
    yield opc, mb, line
    task.cancel()
    try:
        await task
    except (asyncio.CancelledError, Exception):
        pass


@pytest.fixture
async def gateway(plant, tmp_path):
    opc, mb, _ = plant
    gw = Gateway(make_policy(opc, mb, storage=str(tmp_path)))
    await gw.start()
    yield gw
    await gw.stop()
    gw.close()


async def test_reads_over_opcua_and_modbus(gateway):
    res = await gateway.read_tags(["line1.speed", "line1.running", "line1.current", "line1.running_mb"])
    v = res["values"]
    assert 15 < v["line1.speed"]["value"] < 35 and v["line1.speed"]["unit"] == "m/min"
    assert v["line1.running"]["value"] is True
    assert 2 < v["line1.current"]["value"] < 12  # Modbus, scaled x0.1
    assert v["line1.running_mb"]["value"] is True
    assert all("error" not in i for i in v.values())


async def test_unknown_tag_denied_and_audited(gateway):
    res = await gateway.read_tags(["line1.speed", "plc.secret"])
    assert res["outcome"] == "deny"
    rows = gateway.audit.query(outcome="deny")
    assert rows and rows[0]["tool"] == "read_tags"


async def test_stoppage_raises_alarms_and_shows_in_event_context(gateway, plant):
    _, _, line = plant
    await asyncio.sleep(1.5)  # some normal history first
    line.t = line.period - 45.5  # jump the simulation to the moment of the trip
    await asyncio.sleep(2.0)
    alarms = await gateway.get_active_alarms()
    tags_in_alarm = {a["tag"] for a in alarms["active"]}
    assert {"line1.running", "line1.fault"} <= tags_in_alarm
    ctx = await gateway.get_event_context(at="-5s", minutes_before=1, minutes_after=1, asset="line1")
    started = [e for e in ctx["alarm_transitions"] if e["event"] == "alarm_started"]
    assert {"line1.running", "line1.fault"} <= {e["tag"] for e in started}


async def test_propose_write_never_writes(gateway):
    before = (await gateway.read_tags(["line1.setpoint"]))["values"]["line1.setpoint"]["value"]
    ok = await gateway.propose_write("line1.setpoint", before + 3, "operator asked for more throughput")
    assert ok["outcome"] == "pending" and ok["written"] is False
    too_far = await gateway.propose_write("line1.setpoint", before + 12, "go faster")
    assert too_far["outcome"] == "deny" and "max_step" in too_far["reason"]
    read_only = await gateway.propose_write("line1.temp", 20, "cool it down")
    assert read_only["outcome"] == "deny"
    await asyncio.sleep(0.5)
    after = (await gateway.read_tags(["line1.setpoint"]))["values"]["line1.setpoint"]["value"]
    assert after == before


async def test_history_buffer_fills(gateway):
    await asyncio.sleep(2.0)
    res = await gateway.read_history(["line1.speed"], start="-1m")
    assert len(res["series"]["line1.speed"]) >= 2


async def test_mcp_client_end_to_end(gateway):
    from mcp.client import Client

    server = build_server(gateway)
    async with Client(server) as client:
        tools = {t.name for t in (await client.list_tools()).tools}
        assert tools == {"list_assets", "list_tags", "read_tags", "read_history", "get_active_alarms",
                         "get_event_context", "propose_write"}
        result = await client.call_tool("read_tags", {"tag_ids": ["line1.temp"]})
        assert not result.is_error
        payload = result.structured_content or json.loads(result.content[0].text)
        assert "line1.temp" in payload["values"]
