"""Runner names are unique, fit GitHub's limit, and tell hosts apart."""

import pytest
from test_dispatcher import FakeGitHub, make_config

from solo_runner.config import ConfigError, load
from solo_runner.dispatcher import Dispatcher, is_own_runner, runner_name

LONG = "me/" + "a-rather-long-repository-name-" * 3


def test_long_repo_names_keep_time_and_slot():
    names = {runner_name("solo-runner", LONG, 1_800_000_000 + n, slot) for n in range(2) for slot in range(2)}
    assert len(names) == 4
    assert all(len(name) == 64 for name in names)
    assert runner_name("solo-runner", "me/a", 1_800_000_000, 0) == "solo-runner-a-1800000000-0"


def test_own_runners_are_told_from_those_of_other_hosts():
    for prefix, repo in (("solo-runner", "me/a"), ("solo-runner", LONG), ("p" * 40, LONG)):
        assert is_own_runner(runner_name(prefix, repo, 1_800_000_000, 12), prefix, repo)
    assert not is_own_runner(runner_name("solo-runner-2", "me/a", 1_800_000_000, 0), "solo-runner", "me/a")
    assert not is_own_runner("solo-runner-a", "solo-runner", "me/a")
    assert not is_own_runner("", "solo-runner", "me/a")


def test_stale_runners_of_another_host_are_left_alone(tmp_path):
    gh = FakeGitHub({"me/a": []})
    gh.runners = lambda repo: [
        {"id": 1, "name": "test-a-1800000000-0", "status": "offline"},
        {"id": 2, "name": "test-a-1800000000-1", "status": "online"},
        {"id": 3, "name": "test-2-a-1800000000-0", "status": "offline"},
    ]
    dispatcher = Dispatcher(make_config(tmp_path), github=gh)
    dispatcher.refresh_repos(force=True)
    dispatcher.remove_stale_runners()
    assert gh.deleted == [("me/a", 1)]


@pytest.mark.parametrize("prefix", ["has space", "-dash", "a" * 41, "sl/ash"])
def test_invalid_prefixes_are_refused(prefix):
    with pytest.raises(ConfigError, match="RUNNER_NAME_PREFIX"):
        load({"GITHUB_TOKEN": "t", "RUNNER_NAME_PREFIX": prefix})
