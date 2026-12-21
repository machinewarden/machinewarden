from machinewarden.policy import PolicyEngine


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def test_unknown_tag_denied(policy):
    d = PolicyEngine(policy).check_read(["line1.speed", "secret.tag"])
    assert not d.allowed and "secret.tag" in d.reason


def test_empty_read_denied(policy):
    assert not PolicyEngine(policy).check_read([]).allowed


def test_rate_limit(policy):
    policy.limits.reads_per_minute = 3
    clock = FakeClock()
    e = PolicyEngine(policy, clock=clock)
    assert all(e.check_read(["line1.speed"]).allowed for _ in range(3))
    d = e.check_read(["line1.speed"])
    assert not d.allowed and "rate limit" in d.reason
    clock.t += 61
    assert e.check_read(["line1.speed"]).allowed


def test_too_many_tags(policy):
    policy.limits.max_tags_per_read = 2
    assert not PolicyEngine(policy).check_read(["line1.speed", "line1.temp", "line1.running"]).allowed


def test_write_to_read_only_denied(policy):
    d = PolicyEngine(policy).check_write("line1.speed", 10, 20)
    assert d.outcome == "deny" and "read-only" in d.reason


def test_write_outside_bounds_denied(policy):
    d = PolicyEngine(policy).check_write("line1.setpoint", 55, 24)
    assert d.outcome == "deny" and "outside" in d.reason


def test_write_step_too_big_denied(policy):
    d = PolicyEngine(policy).check_write("line1.setpoint", 35, 24)
    assert d.outcome == "deny" and "max_step" in d.reason


def test_valid_write_is_only_ever_pending(policy):
    d = PolicyEngine(policy).check_write("line1.setpoint", 28, 24)
    assert d.outcome == "pending" and not d.allowed


def test_write_cooldown(policy):
    clock = FakeClock()
    e = PolicyEngine(policy, clock=clock)
    e.record_proposal("line1.setpoint")
    assert "cooldown" in e.check_write("line1.setpoint", 26, 24).reason
    clock.t += 301
    assert e.check_write("line1.setpoint", 26, 24).outcome == "pending"
