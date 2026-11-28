"""Temporary, removable auth step timing. Off unless AUTH_TIMING_LOG=1.

Logs only route name and per-step durations in ms, plus the DB host name
once (host only, never the URL, user, password, or query). No request data.
"""
import logging
import os
import time
from contextlib import contextmanager

_log = logging.getLogger("miryn.authtiming")
ENABLED = os.getenv("AUTH_TIMING_LOG") == "1"
_host_logged = False


class Timer:
    def __init__(self, route: str):
        self.route = route
        self.t0 = time.perf_counter()
        self.steps: dict[str, float] = {}

    @contextmanager
    def step(self, name: str):
        s = time.perf_counter()
        try:
            yield
        finally:
            self.steps[name] = self.steps.get(name, 0.0) + (time.perf_counter() - s) * 1000

    def done(self):
        if not ENABLED:
            return
        _log_db_host_once()
        total = (time.perf_counter() - self.t0) * 1000
        parts = " ".join(f"{k}={v:.0f}" for k, v in self.steps.items())
        other = total - sum(self.steps.values())
        _log.warning("auth_timing route=%s total_ms=%.0f %s other=%.0f", self.route, total, parts, other)


def _log_db_host_once():
    global _host_logged
    if _host_logged:
        return
    _host_logged = True
    try:
        from app.core.database import get_sql_engine
        _log.warning("auth_timing db_host=%s", get_sql_engine().url.host)
    except Exception:
        pass
