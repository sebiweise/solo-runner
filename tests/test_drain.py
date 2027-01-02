"""SIGUSR1: no new runners, running jobs finish, nothing is killed."""

import os
import signal

from test_dispatcher import FakeGitHub, make_config, make_runner, queued, wait_until

from solo_runner import dispatcher as dispatcher_module
from solo_runner.dispatcher import Dispatcher
from solo_runner.github import GitHubError
from solo_runner.scaleset_mode import ScaleSetDispatcher
from solo_runner.webui import checks

IDLE = "exec sleep 60\n"
BUSY = 'echo "Running job: build"\nwhile [ ! -e "$DONE" ]; do sleep 0.1; done\n'


def start(tmp_path, monkeypatch, script, gh=None):
    monkeypatch.setenv("DONE", str(tmp_path / "done"))
    make_runner(tmp_path, script)
    gh = gh or FakeGitHub({"me/a": [queued("me/a", 1)]})
    dispatcher = Dispatcher(make_config(tmp_path), github=gh)
    dispatcher.refresh_repos(force=True)
    dispatcher.tick()
    assert wait_until(lambda: [slot["state"] for slot in dispatcher.slots()] not in ([], ["registering"]))
    return dispatcher, gh


def test_a_running_job_finishes_and_no_new_one_starts(tmp_path, monkeypatch):
    lines = []
    monkeypatch.setattr(dispatcher_module, "log", lambda message, **_: lines.append(message))
    dispatcher, _ = start(tmp_path, monkeypatch, BUSY)
    assert wait_until(lambda: dispatcher.slots()[0]["state"] == "running")
    dispatcher.toggle_drain()
    dispatcher.note_drained()
    dispatcher.tick()
    assert dispatcher.active() == 1
    assert not any(line.startswith("drained") for line in lines)
    assert [check["title"] for check in checks.loop(dispatcher, 0) if check["id"] == "draining"] == ["Draining"]

    (tmp_path / "done").touch()
    assert wait_until(lambda: dispatcher.active() == 0)
    assert dispatcher.history[-1]["outcome"] == "finished"
    dispatcher.tick()  # the job is still in the fake queue
    assert dispatcher.active() == 0
    dispatcher.note_drained()
    dispatcher.note_drained()
    assert sum(line.startswith("drained") for line in lines) == 1

    dispatcher.toggle_drain()
    dispatcher.tick()
    assert dispatcher.active() == 1
    assert wait_until(lambda: dispatcher.active() == 0)


def test_an_idle_runner_is_removed_at_once(tmp_path, monkeypatch):
    dispatcher, gh = start(tmp_path, monkeypatch, IDLE)
    dispatcher.toggle_drain()
    assert wait_until(lambda: dispatcher.active() == 0)
    assert ("me/a", 1) in gh.deleted
    assert dispatcher.history[-1]["outcome"] == "stopped"


def test_a_runner_github_has_just_given_a_job_is_kept(tmp_path, monkeypatch):
    class Busy(FakeGitHub):
        asked = 0

        def delete_runner(self, repo, runner_id):
            self.asked += 1
            if self.asked == 1:
                raise GitHubError("Runner is currently running a job and cannot be deleted", 422)
            super().delete_runner(repo, runner_id)

    gh = Busy({"me/a": [queued("me/a", 1)]})
    script = 'while [ ! -e "$DONE" ]; do sleep 0.1; done\necho "Running job: build"\n'
    dispatcher, _ = start(tmp_path, monkeypatch, script, gh)
    dispatcher.toggle_drain()
    assert wait_until(lambda: gh.asked == 1)
    assert dispatcher.active() == 1
    (tmp_path / "done").touch()
    assert wait_until(lambda: dispatcher.active() == 0)
    assert dispatcher.history[-1]["job"] == "build"


def test_the_signal_drains(tmp_path):
    dispatcher = Dispatcher(make_config(tmp_path), github=FakeGitHub({}))
    before = signal.signal(signal.SIGUSR1, dispatcher.on_drain_signal)
    try:
        os.kill(os.getpid(), signal.SIGUSR1)
        assert wait_until(dispatcher.draining)
    finally:
        signal.signal(signal.SIGUSR1, before)
    assert "solo_runner_draining 1" in dispatcher.metrics.render()


def test_scale_set_mode_offers_no_capacity(tmp_path):
    dispatcher = ScaleSetDispatcher(make_config(tmp_path), github=FakeGitHub({}))
    dispatcher.needs = lambda: [("", "me/a")]
    started = []
    dispatcher.start = started.append
    assert dispatcher.capacity_for("me/a") == 1
    dispatcher.toggle_drain()
    assert dispatcher.capacity_for("me/a") == 0
    dispatcher.schedule()
    assert started == []
