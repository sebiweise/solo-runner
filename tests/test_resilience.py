"""Failing runners, failing discovery, and scans while all slots are busy."""

import pytest
from test_dispatcher import FakeGitHub, make_config, make_runner, queued, wait_until

from solo_runner import dispatcher as dispatcher_module
from solo_runner.dispatcher import Dispatcher
from solo_runner.github import GitHubError


@pytest.fixture
def lines(monkeypatch):
    result = []
    monkeypatch.setattr("solo_runner.dispatcher.log", lambda message, **_: result.append(message))
    return result


def ready(tmp_path, gh, **extra):
    dispatcher = Dispatcher(make_config(tmp_path, **extra), github=gh)
    dispatcher.refresh_repos(force=True)
    return dispatcher


def run_round(dispatcher):
    dispatcher.tick()
    assert wait_until(lambda: dispatcher.active() == 0)


def test_a_repo_whose_runners_fail_waits_longer_each_time(tmp_path, lines):
    make_runner(tmp_path, 'echo "Running job: x"\n')
    gh = FakeGitHub({"me/a": [queued("me/a", 1)], "me/b": []})
    register, attempts = gh.jit_config, []

    def refused(repo, *args):
        attempts.append(repo)
        raise GitHubError("HTTP 403 Resource not accessible", 403)

    gh.jit_config = refused
    dispatcher = ready(tmp_path, gh)
    run_round(dispatcher)
    run_round(dispatcher)
    assert attempts == ["me/a"]  # held back, although a slot is free and the job waits
    assert dispatcher.held_back("me/a") and not dispatcher.held_back("me/b")

    dispatcher._failures["me/a"] = (1, 0.0)  # the pause is over
    run_round(dispatcher)
    assert attempts == ["me/a", "me/a"]
    assert [line for line in lines if "in a row" in line] == [
        "me/a: 1 failed runners in a row, next try in 30s at the earliest",
        "me/a: 2 failed runners in a row, next try in 60s at the earliest",
    ]

    gh.jit_config = register
    dispatcher._failures["me/a"] = (2, 0.0)
    run_round(dispatcher)
    assert dispatcher._failures == {}


@pytest.mark.parametrize(("code", "message"), [(1, "without taking a job"), (7, "too old")])
def test_a_runner_that_ends_without_a_job_is_an_error(tmp_path, code, message):
    make_runner(tmp_path, f"exit {code}\n")
    gh = FakeGitHub({"me/a": [queued("me/a", 1)]})
    dispatcher = ready(tmp_path, gh)
    run_round(dispatcher)
    assert dispatcher.history[-1]["outcome"] == "error"
    assert message in dispatcher.runner_errors[-1][2]
    assert dispatcher.held_back("me/a")
    assert gh.deleted == [("me/a", 1)]


def test_the_queue_is_scanned_while_all_slots_are_busy(tmp_path):
    gh = FakeGitHub({"me/a": [queued("me/a", 1)]})
    dispatcher = ready(tmp_path, gh)
    beats = []
    dispatcher.heartbeat = lambda: beats.append(1)
    dispatcher.active = lambda: 1
    dispatcher.tick()
    assert dispatcher.queued() == {"me/a": 1} and beats == [1]
    assert gh.registered == []


def test_a_listed_repo_survives_a_failed_discovery(tmp_path, lines):
    gh = FakeGitHub()
    dispatcher = ready(tmp_path, gh, REPOS="me/a me/b")
    assert dispatcher.repos == ["me/a", "me/b"]
    answers = {"me/a": GitHubError("HTTP 502", 502), "me/b": GitHubError("HTTP 404", 404)}

    def broken(name):
        raise answers[name]

    gh.repo = broken
    dispatcher.refresh_repos(force=True)
    assert dispatcher.repos == ["me/a"]  # me/b is gone, me/a only did not answer
    answers["me/a"] = GitHubError("HTTP 403 API rate limit exceeded", 403)
    dispatcher.refresh_repos(force=True)
    assert dispatcher.repos == ["me/a"]


def test_jobs_are_served_while_the_repo_list_fails(tmp_path, lines, monkeypatch):
    gh = FakeGitHub({"me/a": [queued("me/a", 1)]})
    dispatcher = ready(tmp_path, gh)
    started = []
    dispatcher.start = started.append

    def broken():
        raise OSError("timed out")

    gh.accessible_repos = broken
    dispatcher._next_discovery = 0.0
    dispatcher.tick()
    assert [job["repo"] for job in started] == ["me/a"]
    assert any("keeping the 1 known ones: timed out" in line for line in lines)
    assert dispatcher._next_discovery - dispatcher_module.time.monotonic() <= dispatcher.config.poll_interval
