"""What happens when a machine can't be read, or can only be read in part.

The rule throughout: "unknown" must never look like "fine".
"""

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from asyncua import Server, ua

from machinewarden.cli import main
from machinewarden.config import Policy
from machinewarden.connectors import Connector
from machinewarden.console import build_state
from machinewarden.gateway import CONTEXT_TRANSITIONS, Gateway
from machinewarden.history import HistoryBuffer, thin
from machinewarden.policy import PolicyEngine
from machinewarden.sim.plant import add_variable_with_id

from .conftest import free_port, make_policy


class FakeConnector(Connector):
    def __init__(self, values=None, delay=0.0):
        self.name, self.values, self.delay, self.reads = "fake", values or {}, delay, 0

    async def connect(self): ...
    async def close(self): ...

    async def read(self, tags):
        self.reads += 1
        await asyncio.sleep(self.delay)
        return {t.id: self.values.get(t.id) for t in tags}

    @property
    def connected(self):
        return True


GOOD = {"line1.speed": 24.0, "line1.setpoint": 24.0, "line1.temp": 60.0, "line1.running": True, "line1.fault": 0}


def fake_gateway(tmp_path, plc=None, mb=None, **overrides):
    policy = make_policy(storage=str(tmp_path), **overrides)
    return Gateway(policy, connectors={"plc": plc or FakeConnector(GOOD), "mb": mb or FakeConnector()})


# ---------------------------------------------------------------- alarms
async def test_unreadable_alarms_are_not_reported_as_clear(tmp_path):
    gw = fake_gateway(tmp_path, FakeConnector({**GOOD, "line1.temp": None, "line1.fault": float("nan")}))
    r = await gw.get_active_alarms()
    assert r["active"] == [] and r["checked"] == 1
    assert r["not_checked"] == ["line1.temp", "line1.fault"] and "warning" in r
    row = gw.audit.query(limit=1)[0]
    assert row["outcome"] == "partial" and "2 could not be checked" in row["reason"]


async def test_no_warning_when_everything_was_read(tmp_path):
    r = await fake_gateway(tmp_path).get_active_alarms()
    assert r["checked"] == 3 and r["not_checked"] == [] and "warning" not in r


def test_console_says_which_alarms_have_no_reading(tmp_path):
    policy, now = make_policy(storage=str(tmp_path)), datetime.now(timezone.utc)
    h = HistoryBuffer(tmp_path / "history.db")
    h.add({"line1.temp": 60.0, "line1.running": 1.0, "line1.fault": None}, at=now - timedelta(seconds=1))
    assert build_state(policy, now)["unchecked"] == ["line1.fault"]
    assert len(build_state(policy, now + timedelta(minutes=2))["unchecked"]) == 3  # readings are out of date


# ---------------------------------------------------------------- OPC UA
@pytest.fixture
async def opc():
    server = Server()
    await server.init()
    port = free_port()
    server.set_endpoint(f"opc.tcp://127.0.0.1:{port}/")
    server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
    idx = await server.register_namespace("urn:test")
    obj = await server.nodes.objects.add_object(idx, "Line")
    nodes = {}
    for name, value, vt in (("speed", 24.0, ua.VariantType.Double), ("running", False, ua.VariantType.Boolean),
                            ("fault", 0, ua.VariantType.Int32), ("recipe", "A7", ua.VariantType.String)):
        nodes[name] = await add_variable_with_id(obj, ua.NodeId(name, idx), name, ua.Variant(value, vt))
    await server.start()
    yield server, f"opc.tcp://127.0.0.1:{port}/", idx, nodes
    try:
        await server.stop()
    except Exception:
        pass


def opc_policy(endpoint, idx, tmp_path, extra=()):
    alarms = {"running": {"equals": False}, "fault": {"not_equals": 0}}
    tags = [{"id": n, "source": "plc", "node": f"ns={idx};s={n}", "alarm": alarms.get(n)}
            for n in ("speed", "running", "fault")]
    return Policy.model_validate({
        "sources": {"plc": {"type": "opcua", "endpoint": endpoint}}, "tags": [*tags, *extra],
        "history": {"poll_seconds": 0.2}, "storage": {"path": str(tmp_path)}})


async def set_status(server, node, value, vt, status):
    dv = ua.DataValue(ua.Variant(value, vt), ua.StatusCode(status))
    await server.iserver.isession.write(
        ua.WriteParameters([ua.WriteValue(node.nodeid, ua.AttributeIds.Value, None, dv)]))


@pytest.mark.parametrize("status", ["BadCommunicationError", "UncertainLastUsableValue"])
async def test_opcua_bad_quality_is_unreadable_not_a_value(opc, tmp_path, status):
    server, endpoint, idx, nodes = opc
    gw = Gateway(opc_policy(endpoint, idx, tmp_path))
    await gw.start(poll=False)
    assert [a["tag"] for a in (await gw.get_active_alarms())["active"]] == ["running"]
    code = getattr(ua.StatusCodes, status)
    await set_status(server, nodes["running"], False, ua.VariantType.Boolean, code)
    await set_status(server, nodes["fault"], 0, ua.VariantType.Int32, code)
    values = (await gw.read_tags(["speed", "running", "fault"]))["values"]
    assert values["speed"]["value"] == 24.0
    assert values["fault"]["value"] is None and "error" in values["fault"] and "alarm" not in values["fault"]
    r = await gw.get_active_alarms()
    assert r["active"] == [] and r["not_checked"] == ["running", "fault"]
    await gw.stop()


async def test_wrong_nodes_and_text_do_not_stop_history(opc, tmp_path):
    _, endpoint, idx, _ = opc
    extra = [{"id": "missing", "source": "plc", "node": f"ns={idx};s=nope"},
             {"id": "garbled", "source": "plc", "node": "not a node id"},
             {"id": "recipe", "source": "plc", "node": f"ns={idx};s=recipe"}]
    gw = Gateway(opc_policy(endpoint, idx, tmp_path, extra))
    await gw.start()
    await asyncio.sleep(1.2)
    h = await gw.read_history(["speed", "missing", "garbled", "recipe"])
    assert [p["value"] for p in h["series"]["speed"]][:2] == [24.0, 24.0]
    assert all("error" in p for t in ("missing", "garbled") for p in h["series"][t])
    assert h["series"]["recipe"] == [] and h["no_history"] == ["recipe"]
    assert (await gw.read_tags(["recipe"]))["values"]["recipe"]["value"] == "A7"
    await gw.stop()


async def test_opcua_server_going_away_is_noticed_and_recovered_from(opc, tmp_path):
    server, endpoint, idx, _ = opc
    gw = Gateway(opc_policy(endpoint, idx, tmp_path))
    await gw.start(poll=False)
    assert (await gw.list_assets())["assets"][0]["connected"] is True
    await server.stop()
    for _ in range(30):
        if not (await gw.list_assets())["assets"][0]["connected"]:
            break
        await asyncio.sleep(0.1)
    assert (await gw.list_assets())["assets"][0]["connected"] is False
    await server.start()
    assert (await gw.read_tags(["speed"]))["values"]["speed"]["value"] == 24.0
    await gw.stop()


# ---------------------------------------------------------------- Modbus
async def test_silent_modbus_device_is_given_up_on(tmp_path):
    from machinewarden.connectors import ModbusConnector

    async def swallow(reader, writer):
        while await reader.read(100):
            pass
        writer.close()

    port = free_port()
    server = await asyncio.start_server(swallow, "127.0.0.1", port)
    policy = Policy.model_validate({
        "sources": {"mb": {"type": "modbus", "host": "127.0.0.1", "port": port}},
        "tags": [{"id": f"t{i}", "source": "mb", "register": i} for i in range(20)]})
    conn = ModbusConnector("mb", policy.sources["mb"], timeout=0.3)
    t0 = time.monotonic()
    values = await conn.read(policy.tags)
    assert time.monotonic() - t0 < 2  # 20 tags at 0.3 s each would be 6 s
    assert values == {f"t{i}": None for i in range(20)}
    server.close()


async def test_one_refused_register_does_not_affect_the_rest(tmp_path):
    from machinewarden.connectors import ModbusConnector
    from machinewarden.sim.plant import Line, MiniModbusServer

    port = free_port()
    sim = MiniModbusServer(Line(seed=1))
    await sim.start(port)
    policy = Policy.model_validate({
        "sources": {"mb": {"type": "modbus", "host": "127.0.0.1", "port": port}},
        "tags": [{"id": f"t{r}", "source": "mb", "register": r} for r in (90, 91, 92, 0)]})
    conn = ModbusConnector("mb", policy.sources["mb"])
    values = await conn.read(policy.tags)
    assert values["t90"] is None and values["t92"] is None and values["t0"] == 240
    await conn.close()
    sim.server.close()


# ---------------------------------------------------------------- polling
async def test_slow_source_does_not_hold_up_the_others(tmp_path):
    gw = fake_gateway(tmp_path, mb=FakeConnector(delay=5), history={"poll_seconds": 0.1})
    await gw.start()
    await asyncio.sleep(0.8)
    assert len((await gw.read_history(["line1.speed"]))["series"]["line1.speed"]) >= 3
    await gw.stop()


@pytest.mark.parametrize("offset", [0, 0.15])
async def test_two_processes_share_one_poll(tmp_path, offset):
    a, b = FakeConnector(GOOD), FakeConnector(GOOD)
    ga = fake_gateway(tmp_path, a, history={"poll_seconds": 0.4})
    gb = fake_gateway(tmp_path, b, history={"poll_seconds": 0.4})
    await ga.start()
    await asyncio.sleep(offset)
    await gb.start()
    await asyncio.sleep(3.0)
    assert 6 <= a.reads + b.reads <= 11  # polling separately would be about 15
    await ga.stop()  # the other one takes over
    before = b.reads
    await asyncio.sleep(1.2)
    assert b.reads >= before + 2
    await gb.stop()


async def test_still_connects_when_another_process_is_recording(tmp_path):
    class Late(FakeConnector):
        attempts = 0

        async def connect(self):
            self.attempts += 1
            if self.attempts == 1:
                raise ConnectionError("not up yet")

        @property
        def connected(self):
            return self.attempts > 1

    a, b = fake_gateway(tmp_path, history={"poll_seconds": 0.3}), Late(GOOD)
    gb = fake_gateway(tmp_path, b, history={"poll_seconds": 0.3})
    await a.start()
    await asyncio.sleep(0.1)
    await gb.start()
    await asyncio.sleep(0.3)
    assert b.connected
    await a.stop()
    await gb.stop()


# ---------------------------------------------------------------- proposals
async def test_proposal_refused_when_current_value_is_unknown(tmp_path):
    gw = fake_gateway(tmp_path, FakeConnector({}))
    r = await gw.propose_write("line1.setpoint", 40, "x")
    assert r["outcome"] == "deny" and "can't be read" in r["reason"]


async def test_proposals_are_rate_limited_before_reaching_the_plc(tmp_path):
    plc = FakeConnector(GOOD)
    gw = fake_gateway(tmp_path, plc, limits={"reads_per_minute": 3, "write_cooldown_seconds": 0})
    outcomes = [(await gw.propose_write("line1.setpoint", 26, "x"))["outcome"] for _ in range(6)]
    assert outcomes == ["pending"] * 3 + ["deny"] * 3 and plc.reads == 3
    assert len(gw.audit.query(tool="propose_write")) == 6


async def test_cooldown_starts_when_a_change_is_recorded(tmp_path):
    gw = fake_gateway(tmp_path)
    assert (await gw.propose_write("line1.setpoint", 45, "x"))["outcome"] == "deny"  # refused: no cooldown
    assert (await gw.propose_write("line1.setpoint", 26, "x"))["outcome"] == "pending"
    r = await gw.propose_write("line1.setpoint", 27, "x")
    assert r["outcome"] == "deny" and "cooldown" in r["reason"]


def test_slack_is_not_claimed_to_have_been_told(tmp_path, capsys):
    policy = make_policy(approvals={"channel": "slack"})
    reason = PolicyEngine(policy).check_write("line1.setpoint", 26, 24).reason
    assert "slack" not in reason.lower() and "Nobody has been notified" in reason
    from importlib import resources
    text = resources.files("machinewarden").joinpath("templates/demo_policy.yaml").read_text()
    p = tmp_path / "policy.yaml"
    p.write_text(text.replace("channel: none", "channel: slack"))
    assert main(["check", "--policy", str(p)]) == 0
    assert "can't send approval" in capsys.readouterr().out


# ---------------------------------------------------------------- event context
def fill(gw, tag, values, seconds=2, end=None):
    end = end or datetime.now(timezone.utc)
    rows = [(tag, (end - timedelta(seconds=seconds * (len(values) - i))).isoformat(timespec="milliseconds"), v, 1)
            for i, v in enumerate(values)]
    gw.history._db.executemany("INSERT INTO samples VALUES (?, ?, ?, ?)", rows)
    gw.history._db.commit()


async def test_every_short_stop_is_found_in_a_long_window(tmp_path):
    gw = fake_gateway(tmp_path)
    n = 14400  # 8 hours at 2 s
    down = {200 + i * 350 for i in range(40)}  # forty stops, one sample each
    fill(gw, "line1.running", [0.0 if i in down else 1.0 for i in range(n)])
    fill(gw, "line1.speed", [24.123456] * n)
    r = await gw.get_event_context(at="-4h", minutes_before=240, minutes_after=240)
    assert sum(e["event"] == "alarm_started" for e in r["alarm_transitions"]) == 40
    assert r["summary"]["line1.running"]["samples"] > 14000
    assert "line1.temp" in r["no_readings"]
    assert len(json.dumps(r)) < 60_000


async def test_event_context_respects_the_tag_limit_alarms_first(tmp_path):
    gw = fake_gateway(tmp_path, limits={"max_tags_per_read": 3})
    r = await gw.get_event_context()
    assert set(r["series"]) == {"line1.temp", "line1.running", "line1.fault"}
    assert set(r["tags_left_out"]) == {"line1.speed", "line1.setpoint", "line1.current", "line1.running_mb"}


async def test_flapping_alarm_keeps_the_nearest_transitions(tmp_path):
    gw = fake_gateway(tmp_path)
    fill(gw, "line1.running", [float(i % 2) for i in range(600)])
    r = await gw.get_event_context(at="-10m", minutes_before=10, minutes_after=10)
    times = [e["ts"] for e in r["alarm_transitions"]]
    assert len(times) == CONTEXT_TRANSITIONS and times == sorted(times) and "nearest" in r["note"]


async def test_absurd_time_is_refused_not_a_crash(tmp_path):
    r = await fake_gateway(tmp_path).read_history(["line1.speed"], start="-99999999999d")
    assert r["outcome"] == "deny" and "too far back" in r["reason"]


def test_thinning_keeps_spikes_and_the_limit():
    rows = [(str(i), 50.0 if i == 777 else (None if i % 10 == 0 else 1.0), 1) for i in range(5000)]
    for limit in (1, 2, 5, 10, 120):
        out = thin(rows, limit)
        assert len(out) <= limit and out[-1] == rows[-1]
        assert limit < 4 or 50.0 in [r[1] for r in out]
