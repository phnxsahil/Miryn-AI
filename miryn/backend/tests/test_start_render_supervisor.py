"""Supervisor decisions in start-render.py.

The API is the service: its exit still stops the container. The Celery worker
is background maintenance, so its exit is logged and the worker is restarted
with a bounded backoff instead of taking the API down. These tests cover the
restart decision itself, without spawning processes.
"""

import importlib.util
from pathlib import Path

MODULE_PATH = Path(__file__).resolve().parents[1] / "start-render.py"
spec = importlib.util.spec_from_file_location("start_render_supervisor", MODULE_PATH)
start_render = importlib.util.module_from_spec(spec)
spec.loader.exec_module(start_render)


def test_first_worker_exit_restarts_after_the_base_delay():
    policy = start_render.WorkerRestartPolicy()
    assert policy.next_action(1.0) == ("restart", 2.0)


def test_delays_back_off_then_stop_at_the_limit():
    policy = start_render.WorkerRestartPolicy()
    delays = [policy.next_action(1.0)[1] for _ in range(5)]
    assert delays == [2.0, 4.0, 8.0, 16.0, 32.0]
    assert policy.next_action(1.0) == ("give_up", 0.0)


def test_delay_is_capped():
    policy = start_render.WorkerRestartPolicy(limit=10, base_delay=10.0, max_delay=20.0)
    delays = [policy.next_action(1.0)[1] for _ in range(4)]
    assert delays == [10.0, 20.0, 20.0, 20.0]


def test_a_worker_that_stays_up_resets_the_count():
    policy = start_render.WorkerRestartPolicy()
    for _ in range(5):
        assert policy.next_action(1.0)[0] == "restart"
    assert policy.consecutive_exits == 5
    # Uptime past the stable window: earlier quick exits no longer count.
    assert policy.next_action(600.0) == ("restart", 2.0)
    assert policy.consecutive_exits == 1


def test_giving_up_is_sticky():
    policy = start_render.WorkerRestartPolicy(limit=1)
    assert policy.next_action(1.0)[0] == "restart"
    assert policy.next_action(1.0) == ("give_up", 0.0)
    assert policy.next_action(1.0) == ("give_up", 0.0)


def test_worker_command_is_one_solo_worker():
    argv = start_render.worker_argv()
    assert argv[1:3] == ["-m", "celery"]
    assert "--pool=solo" in argv
    assert argv[argv.index("--concurrency") + 1] == "1"
    assert argv[argv.index("--pidfile") + 1] == "/tmp/miryn-celery.pid"
