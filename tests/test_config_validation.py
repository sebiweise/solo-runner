"""Settings that used to pass the start and fail later, in the main loop."""

import http.client

import pytest
from test_dispatcher import FakeGitHub, make_config

from solo_runner import dispatcher as dispatcher_module
from solo_runner.config import ConfigError, load
from solo_runner.dispatcher import Dispatcher, filter_repos


@pytest.mark.parametrize("name", ["HEARTBEAT_URL", "GITHUB_API_URL"])
@pytest.mark.parametrize("value", ["hc-ping.com/secret", "file:///etc/passwd", "https://", "https://a b", "http://h:x"])
def test_urls_are_checked_without_repeating_them(name, value):
    with pytest.raises(ConfigError, match=f"{name} must be a URL") as err:
        load({"GITHUB_TOKEN": "t", name: value})
    assert value not in str(err.value).replace("https:// or http://", "")


def test_empty_settings_mean_the_default():
    config = load({"GITHUB_TOKEN": " t\n", "GITHUB_API_URL": "", "SLOTS_DIR": "", "HEARTBEAT_URL": ""})
    assert config.token == "t"
    assert config.api_url == "https://api.github.com"
    assert config.slots_dir == "/home/runner/_slots"
    assert config.heartbeat_url == ""


@pytest.mark.parametrize("key", ["not a key", "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----"])
def test_a_broken_app_key_stops_the_start(key):
    with pytest.raises(ConfigError, match="GITHUB_APP_PRIVATE_KEY: "):
        load({"GITHUB_APP_ID": "1", "GITHUB_APP_PRIVATE_KEY": key})


def test_repo_exclude_ignores_case(tmp_path):
    config = make_config(tmp_path, REPO_EXCLUDE="Me/Secret *-Archive")
    repos = [("me/secret", True, False), ("Me/Old-ARCHIVE", True, False), ("me/a", True, False)]
    assert filter_repos(repos, config) == ["me/a"]


@pytest.mark.parametrize("error", [http.client.BadStatusLine("x"), ValueError("unknown url type"), OSError("down")])
def test_no_heartbeat_error_reaches_the_round(tmp_path, monkeypatch, error):
    dispatcher = Dispatcher(make_config(tmp_path, HEARTBEAT_URL="https://hc.example/x"), github=FakeGitHub())
    dispatcher._last_beat = -1000.0

    def broken(req, timeout):
        raise error

    monkeypatch.setattr(dispatcher_module.urllib.request, "urlopen", broken)
    dispatcher.heartbeat()
    assert dispatcher.heartbeat_state["ok"] is False
