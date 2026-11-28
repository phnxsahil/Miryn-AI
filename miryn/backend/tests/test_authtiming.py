import logging
import app.core.authtiming as at


def test_off_by_default_logs_nothing(caplog, monkeypatch):
    monkeypatch.setattr(at, "ENABLED", False)
    t = at.Timer("login")
    with t.step("x"):
        pass
    with caplog.at_level(logging.WARNING, logger="miryn.authtiming"):
        t.done()
    assert caplog.records == []


def test_on_logs_only_route_and_ms(caplog, monkeypatch):
    monkeypatch.setattr(at, "ENABLED", True)
    monkeypatch.setattr(at, "_host_logged", True)
    t = at.Timer("login")
    with t.step("verify"):
        pass
    with caplog.at_level(logging.WARNING, logger="miryn.authtiming"):
        t.done()
    msg = caplog.records[0].getMessage()
    assert msg.startswith("auth_timing route=login total_ms=")
    assert "verify=" in msg and "@" not in msg and "://" not in msg


def test_step_records_on_exception(monkeypatch):
    monkeypatch.setattr(at, "ENABLED", True)
    t = at.Timer("signup")
    try:
        with t.step("hash"):
            raise ValueError("x")
    except ValueError:
        pass
    assert "hash" in t.steps
