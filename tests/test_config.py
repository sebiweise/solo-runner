import pytest

from solo_runner.config import ConfigError, load


def test_minimal_pat_config_defaults():
    env = {"GITHUB_TOKEN": "t0k3n"}
    config = load(env)
    assert config.token == "t0k3n"
    assert config.repos == []  # autodiscovery
    assert config.max_concurrent == 1
    assert config.labels == []
    assert config.runner_labels[:2] == ["self-hosted", "linux"]
    assert config.allow_public_repos is False
    assert config.runner_trace is False
    # The secret is gone from the environment the runner will inherit.
    assert "GITHUB_TOKEN" not in env


def test_access_token_alias_and_lists():
    env = {"ACCESS_TOKEN": "x", "REPOS": "me/a, me/b me/c", "LABELS": "homelab,gpu", "MAX_CONCURRENT": "3"}
    config = load(env)
    assert config.token == "x"
    assert config.repos == ["me/a", "me/b", "me/c"]
    assert config.labels == ["homelab", "gpu"]
    assert config.runner_labels[-2:] == ["homelab", "gpu"]
    assert config.max_concurrent == 3


def test_token_from_file(tmp_path):
    secret = tmp_path / "token"
    secret.write_text("from-file\n")
    env = {"GITHUB_TOKEN_FILE": str(secret)}
    assert load(env).token == "from-file"
    assert "GITHUB_TOKEN_FILE" not in env


@pytest.mark.parametrize(
    "env, message",
    [
        ({}, "is not set"),
        ({"GITHUB_TOKEN": "a", "GITHUB_APP_ID": "1"}, "not both"),
        ({"GITHUB_APP_ID": "1"}, "PRIVATE_KEY"),
        ({"GITHUB_TOKEN": "a", "REPOS": "justaname"}, "owner/name"),
        ({"GITHUB_TOKEN": "a", "MAX_CONCURRENT": "0"}, "at least 1"),
        ({"GITHUB_TOKEN": "a", "POLL_INTERVAL": "soon"}, "whole number"),
        ({"GITHUB_TOKEN": "a", "ALLOW_PUBLIC_REPOS": "maybe"}, "true or false"),
        ({"GITHUB_TOKEN": "a", "LOG_FORMAT": "xml"}, "text or json"),
        ({"GITHUB_TOKEN": "a", "RUNNER_TRACE": "loud"}, "RUNNER_TRACE must be true or false"),
        ({"GITHUB_TOKEN": "a", "MODE": "webhook"}, "MODE must be poll or scaleset"),
    ],
)
def test_invalid(env, message):
    with pytest.raises(ConfigError, match=message):
        load(env)


def test_default_label_not_duplicated():
    config = load({"GITHUB_TOKEN": "a", "LABELS": "self-hosted,homelab"})
    assert config.runner_labels.count("self-hosted") == 1


def test_mode():
    assert load({"GITHUB_TOKEN": "t"}).mode == "poll"
    assert load({"GITHUB_TOKEN": "t", "MODE": " ScaleSet "}).mode == "scaleset"


def test_metrics_port():
    assert load({"GITHUB_TOKEN": "t"}).metrics_port == 0
    config = load({"GITHUB_TOKEN": "t", "METRICS_PORT": "9464", "METRICS_ADDR": "127.0.0.1"})
    assert (config.metrics_port, config.metrics_addr) == (9464, "127.0.0.1")
    with pytest.raises(ConfigError):
        load({"GITHUB_TOKEN": "t", "METRICS_PORT": "70000"})


def test_webui_settings():
    config = load({"GITHUB_TOKEN": "t"})
    assert (config.webui_port, config.webui_addr, config.webui_log_lines) == (0, "0.0.0.0", 2000)
    config = load({"GITHUB_TOKEN": "t", "WEBUI_PORT": "8080", "WEBUI_ADDR": "127.0.0.1", "WEBUI_LOG_LINES": "500"})
    assert (config.webui_port, config.webui_addr, config.webui_log_lines) == (8080, "127.0.0.1", 500)


@pytest.mark.parametrize(
    "extra, message",
    [
        ({"WEBUI_PORT": "70000"}, "WEBUI_PORT must be at most 65535"),
        ({"WEBUI_PORT": "web"}, "WEBUI_PORT must be a whole number"),
        ({"WEBUI_PORT": "9464", "METRICS_PORT": "9464"}, "WEBUI_PORT and METRICS_PORT must differ"),
        ({"WEBUI_HOSTS": "https://runner.example.com"}, "WEBUI_HOSTS: .* is not a host name"),
        ({"WEBUI_HOSTS": "runner.example.com:8080"}, "is not a host name"),
        ({"WEBUI_LOG_LINES": "10"}, "WEBUI_LOG_LINES must be at least 100"),
        ({"WEBUI_LOG_LINES": "1000000"}, "WEBUI_LOG_LINES must be at most 100000"),
    ],
)
def test_webui_invalid(extra, message):
    with pytest.raises(ConfigError, match=message):
        load({"GITHUB_TOKEN": "t", **extra})


def test_settings_from_env_are_recorded_before_secrets_are_removed():
    config = load({"GITHUB_TOKEN": "t", "MAX_CONCURRENT": "2", "LABELS": ""})
    assert config.from_env == {"GITHUB_TOKEN", "MAX_CONCURRENT"}


CONFIG_FILE = """\
repos:
  me/heavy:
    max_concurrent: 1
    labels: [solo, bigdisk]
  "*-sandbox":
    labels: sandbox
  me/heavy-too:
    max_concurrent: 2
"""


def write_config(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text)
    return str(path)


def test_config_file_per_repo_settings(tmp_path):
    env = {
        "GITHUB_TOKEN": "a",
        "LABELS": "solo",
        "MAX_CONCURRENT": "3",
        "CONFIG_FILE": write_config(tmp_path, CONFIG_FILE),
    }
    config = load(env)
    assert config.labels_for("me/heavy") == ["solo", "bigdisk"]
    assert config.runner_labels_for("me/heavy")[-2:] == ["solo", "bigdisk"]
    assert config.max_concurrent_for("me/heavy") == 1
    # Patterns match owner/repo and repo, ignoring case, like REPO_EXCLUDE.
    assert config.labels_for("Me/Web-Sandbox") == ["sandbox"]
    assert config.max_concurrent_for("me/web-sandbox") is None
    # Labels not set in the file: LABELS from the environment.
    assert config.labels_for("me/heavy-too") == ["solo"]
    assert config.max_concurrent_for("me/heavy-too") == 2
    assert config.labels_for("me/other") == ["solo"]
    assert config.max_concurrent_for("me/other") is None
    assert config.runner_labels == config.runner_labels_for("me/other")


def test_config_file_first_match_wins(tmp_path):
    text = 'repos:\n  me/a:\n    labels: [first]\n  "*":\n    labels: [rest]\n'
    config = load({"GITHUB_TOKEN": "a", "CONFIG_FILE": write_config(tmp_path, text)})
    assert config.labels_for("me/a") == ["first"]
    assert config.labels_for("me/b") == ["rest"]


@pytest.mark.parametrize("text", ["", "# nothing yet\n", "repos:\n"])
def test_config_file_may_be_empty(tmp_path, text):
    config = load({"GITHUB_TOKEN": "a", "CONFIG_FILE": write_config(tmp_path, text)})
    assert config.repo_settings == []


@pytest.mark.parametrize(
    "text, message",
    [
        ("defaults:\n  labels: [x]\n", "unknown top-level"),
        ("repos: [me/a]\n", "must map"),
        ("repos:\n  me/a:\n    label: [x]\n", "unknown setting"),
        ("repos:\n  me/a:\n    max_concurrent: 0\n", "at least 1"),
        ("repos:\n  me/a:\n    max_concurrent: two\n", "whole number"),
        ("repos:\n  me/a:\n    max_concurrent: true\n", "whole number"),
        ("repos:\n  me/a:\n    labels: [a b]\n", "spaces"),
        ("repos:\n  me/a: solo\n", "expected settings"),
        ("repos:\n  a/b/c:\n    labels: [x]\n", "owner/repo"),
        ("repos:\n  me/a:\n\tlabels: [x]\n", "line 3"),
    ],
)
def test_config_file_invalid(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message):
        load({"GITHUB_TOKEN": "a", "CONFIG_FILE": write_config(tmp_path, text)})


def test_config_file_missing(tmp_path):
    with pytest.raises(ConfigError, match="CONFIG_FILE"):
        load({"GITHUB_TOKEN": "a", "CONFIG_FILE": str(tmp_path / "nope.yaml")})
