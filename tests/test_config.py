import pytest
from pydantic import ValidationError

from machinewarden.config import Policy, load_policy

from .conftest import make_policy

BASE_SOURCES = {"plc": {"type": "opcua", "endpoint": "opc.tcp://x:4840"}}


def test_example_policy_is_valid():
    p = load_policy("examples/policy.yaml")
    assert p.tag("line1.conveyor.setpoint").access == "write"
    assert p.tag("line1.motor.current").address == 3


def test_bool_alarm_stays_bool(policy):
    assert policy.tag("line1.running").alarm.equals is False


def test_writable_tag_needs_bounds():
    with pytest.raises(ValidationError, match="bounds"):
        Policy.model_validate({"sources": BASE_SOURCES, "tags": [
            {"id": "a", "source": "plc", "node": "ns=2;s=A", "access": "write"}]})


def test_writable_tag_needs_max_step():
    with pytest.raises(ValidationError, match="max_step"):
        Policy.model_validate({"sources": BASE_SOURCES, "tags": [
            {"id": "a", "source": "plc", "node": "ns=2;s=A", "access": "write", "bounds": {"min": 0, "max": 1}}]})


def test_typo_in_key_is_rejected():
    with pytest.raises(ValidationError):
        Policy.model_validate({"sources": BASE_SOURCES, "tags": [
            {"id": "a", "source": "plc", "node": "ns=2;s=A", "acess": "write"}]})


def test_unknown_source_rejected():
    with pytest.raises(ValidationError, match="isn.t listed under .sources."):
        Policy.model_validate({"sources": BASE_SOURCES, "tags": [{"id": "a", "source": "nope", "node": "x"}]})


def test_duplicate_tag_rejected():
    tag = {"id": "a", "source": "plc", "node": "ns=2;s=A"}
    with pytest.raises(ValidationError, match="listed twice"):
        Policy.model_validate({"sources": BASE_SOURCES, "tags": [tag, tag]})


def test_modbus_tag_needs_register():
    with pytest.raises(ValidationError, match="register"):
        Policy.model_validate({"sources": {"m": {"type": "modbus", "host": "h"}}, "tags": [{"id": "a", "source": "m"}]})


def test_bad_bounds_rejected():
    with pytest.raises(ValidationError):
        make_policy(tags=[{"id": "a", "source": "plc", "node": "x", "access": "write",
                           "bounds": {"min": 10, "max": 5, "max_step": 1}}])
