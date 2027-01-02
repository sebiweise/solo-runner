"""Ending a runner ends everything it started, not only run.sh."""

import os
import signal
import threading

from test_dispatcher import FakeGitHub, make_config, make_runner, queued, wait_until

from solo_runner import dispatcher as dispatcher_module
from solo_runner.dispatcher import Dispatcher

# The signal handling of the runner's own run.sh (actions/runner,
# src/Misc/layoutroot/run.sh): a trap only with RUNNER_MANUALLY_TRAP_SIG.
RUN_SH = """
if [ -n "$RUNNER_MANUALLY_TRAP_SIG" ]; then
  trap 'kill -TERM $child' INT TERM
fi
./listener & child=$!
echo $child > "$PID_FILE"
wait $child
wait $child
"""


def alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as handle:
            return handle.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def start(tmp_path, monkeypatch, run_sh, listener="exec sleep 60\n"):
    monkeypatch.setenv("PID_FILE", str(tmp_path / "pid"))
    runner = make_runner(tmp_path, run_sh)
    (runner / "listener").write_text("#!/bin/sh\n" + listener)
    (runner / "listener").chmod(0o755)
    config = make_config(tmp_path)
    gh = FakeGitHub({"me/a": [queued("me/a", 1)]})
    dispatcher = Dispatcher(config, github=gh)
    dispatcher.refresh_repos(force=True)
    return dispatcher, gh


def read_pid(tmp_path) -> int:
    assert wait_until(lambda: (tmp_path / "pid").exists() and (tmp_path / "pid").read_text().strip())
    return int((tmp_path / "pid").read_text())


def test_an_idle_runner_is_stopped_with_its_listener(tmp_path, monkeypatch):
    dispatcher, gh = start(tmp_path, monkeypatch, RUN_SH)
    dispatcher.config.idle_timeout = 1
    dispatcher.tick()
    pid = read_pid(tmp_path)
    assert alive(pid)
    assert wait_until(lambda: dispatcher.active() == 0)
    assert not alive(pid)
    assert gh.deleted == [("me/a", 1)]


def test_a_listener_that_ignores_sigterm_is_killed(tmp_path, monkeypatch):
    monkeypatch.setattr(dispatcher_module, "END_TIMEOUT", 1)
    dispatcher, _ = start(tmp_path, monkeypatch, RUN_SH, "trap '' TERM\nwhile :; do sleep 0.1; done\n")
    dispatcher.config.idle_timeout = 1
    dispatcher.tick()
    pid = read_pid(tmp_path)
    assert wait_until(lambda: dispatcher.active() == 0)
    assert wait_until(lambda: not alive(pid))


def test_what_a_job_leaves_running_is_ended(tmp_path, monkeypatch):
    script = 'echo "Running job: build"\nsleep 60 >/dev/null 2>&1 &\necho $! > "$PID_FILE"\n'
    dispatcher, _ = start(tmp_path, monkeypatch, script)
    dispatcher.tick()
    pid = read_pid(tmp_path)
    assert wait_until(lambda: dispatcher.active() == 0)
    assert wait_until(lambda: not alive(pid))


def test_a_runner_that_starts_while_stopping_is_stopped(tmp_path, monkeypatch):
    dispatcher, gh = start(tmp_path, monkeypatch, RUN_SH)
    registering, go_on = threading.Event(), threading.Event()
    register = gh.jit_config

    def slow(*args):
        registering.set()
        go_on.wait(10)
        return register(*args)

    gh.jit_config = slow
    dispatcher.tick()
    assert registering.wait(5)
    dispatcher.stop()  # the slot has no process yet
    go_on.set()
    # Well before END_TIMEOUT_STOPPING: it is asked to end, not waited for.
    assert wait_until(lambda: dispatcher.active() == 0, timeout=5)
    assert gh.deleted == [("me/a", 1)]


def test_a_signal_does_not_hang_on_a_lock_the_main_thread_holds(tmp_path):
    dispatcher = Dispatcher(make_config(tmp_path), github=FakeGitHub())
    before = signal.signal(signal.SIGUSR1, dispatcher.on_signal)
    try:
        from solo_runner import log

        with log._lock, dispatcher._lock:
            os.kill(os.getpid(), signal.SIGUSR1)
        assert dispatcher._stopping.wait(5)
    finally:
        signal.signal(signal.SIGUSR1, before)
