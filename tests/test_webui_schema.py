"""The web UI's API answers fit schema.py, and web/src/api.gen.ts is generated from it."""

import time
import types
import typing

import pytest
from test_webui import make_dispatcher

from scripts import webui_types
from solo_runner import log as logmod
from solo_runner.dispatcher import Slot
from solo_runner.webui import checks, schema, state


def conforms(value, hint, path="$") -> None:
    """Raise AssertionError where value does not fit the type hint (JSON-shaped values only)."""
    if webui_types.is_typeddict(hint):
        assert isinstance(value, dict), f"{path}: expected an object, got {type(value).__name__}"
        hints = typing.get_type_hints(hint)
        missing = hint.__required_keys__ - value.keys()
        assert not missing, f"{path}: missing {sorted(missing)}"
        unknown = value.keys() - hints.keys()
        assert not unknown, f"{path}: not in schema.{hint.__name__}: {sorted(unknown)}"
        for key, item in value.items():
            conforms(item, hints[key], f"{path}.{key}")
        return
    origin, args = typing.get_origin(hint), typing.get_args(hint)
    if origin is typing.Literal:
        assert value in args, f"{path}: {value!r} is not one of {args}"
    elif origin in (typing.Union, types.UnionType):
        errors = []
        for arg in args:
            try:
                conforms(value, arg, path)
                return
            except AssertionError as err:
                errors.append(str(err))
        raise AssertionError(" / ".join(errors))
    elif origin is list:
        assert isinstance(value, list), f"{path}: expected a list, got {type(value).__name__}"
        for index, item in enumerate(value):
            conforms(item, args[0], f"{path}[{index}]")
    elif origin is dict:
        assert isinstance(value, dict), f"{path}: expected an object, got {type(value).__name__}"
        for key, item in value.items():
            assert isinstance(key, str), f"{path}: key {key!r} is not a string"
            conforms(item, args[1], f"{path}.{key}")
    elif hint is type(None):
        assert value is None, f"{path}: expected null, got {value!r}"
    elif hint is float:
        # JSON has one number type; an int is a fine float.
        assert isinstance(value, (int, float)) and not isinstance(value, bool), f"{path}: expected a number"
    elif hint is int:
        assert isinstance(value, int) and not isinstance(value, bool), f"{path}: expected an integer, got {value!r}"
    elif hint in (str, bool):
        assert isinstance(value, hint), f"{path}: expected {hint.__name__}, got {value!r}"
    else:
        raise TypeError(f"{path}: conforms() does not know {hint!r}")


def busy_dispatcher(tmp_path):
    """A dispatcher with something in every part of the answers."""
    path = tmp_path / "config.yaml"
    path.write_text("repos:\n  me/a:\n    labels: [solo]\n    max_concurrent: 1\n")
    dispatcher = make_dispatcher(tmp_path, CONFIG_FILE=str(path), HEARTBEAT_URL="https://hc.example/x")
    dispatcher.scan()
    dispatcher.github.rate_limit = {"limit": 5000, "remaining": 4000, "reset": int(time.time()) + 600}
    dispatcher.github.token_expiration = "2026-12-31 00:00:00 UTC"
    dispatcher.heartbeat_state = {"at": time.time(), "ok": False, "error": "timed out"}
    dispatcher.repo_errors["me/b"] = (time.time(), "HTTP 502")
    dispatcher.runner_errors.append((time.time(), "me/a", "HTTP 403"))
    dispatcher.metrics.inc("solo_runner_jobs_finished_total", repo="me/a")
    dispatcher.metrics.inc("solo_runner_github_requests_total", status="304")
    dispatcher.metrics.set("solo_runner_last_scan_timestamp_seconds", time.time())
    running = Slot(0, "me/a", "2026-11-30T10:00:00Z")
    running.runner_id, running.name = 1, "test-a-1-0"
    running.watch("Running job: build")
    dispatcher._slots[0] = running
    dispatcher._slots[1] = Slot(1, "me/b")
    dispatcher.history.append(dict(running.info(), finished_at=time.time(), outcome="succeeded"))
    return dispatcher


def test_status_fits_the_schema(tmp_path):
    dispatcher = busy_dispatcher(tmp_path)
    status = state.status(dispatcher)
    assert status["slots"]["items"] and status["repos"][1]["error"] and status["mismatched"]
    conforms(status, schema.Status)


def test_status_of_an_idle_dispatcher_fits_the_schema(tmp_path):
    conforms(state.status(make_dispatcher(tmp_path)), schema.Status)


def test_history_checks_and_config_fit_the_schema(tmp_path, monkeypatch):
    dispatcher = busy_dispatcher(tmp_path)
    conforms(state.history(dispatcher), list[schema.HistoryEntry])
    conforms(checks.run(dispatcher), list[schema.Check])
    conforms(state.config_view(dispatcher.config), schema.ConfigView)
    monkeypatch.setattr("solo_runner.config.parse_private_key", lambda pem: None)  # not a real key
    app = make_dispatcher(tmp_path, GITHUB_TOKEN="", GITHUB_APP_ID="1", GITHUB_APP_PRIVATE_KEY="key")
    conforms(state.config_view(app.config), schema.ConfigView)


def test_log_lines_fit_the_schema():
    logmod.setup("text", 10)
    try:
        logmod.log("hello", slot=1)
        logmod.passthrough("runner line\n", slot=1)
        lines = logmod.buffer.since()
    finally:
        logmod.setup("text")
    conforms({"lines": lines, "last_seq": lines[-1]["seq"]}, schema.LogPage)


def test_conforms_finds_mistakes():
    with pytest.raises(AssertionError, match="missing"):
        conforms({"at": 1}, schema.RepoError)
    with pytest.raises(AssertionError, match="not in schema"):
        conforms({"at": 1, "message": "x", "extra": 1}, schema.RepoError)
    with pytest.raises(AssertionError, match="not one of"):
        conforms("busy", schema.SlotState)
    with pytest.raises(AssertionError, match="expected an integer"):
        conforms(True, int)


def test_generated_typescript_is_up_to_date():
    assert webui_types.OUTPUT.read_text(encoding="utf-8") == webui_types.render(), (
        "web/src/api.gen.ts is out of date: run python3 scripts/webui_types.py"
    )


def test_typescript_rendering():
    aliases = {"SlotState": schema.SlotState}
    assert webui_types.ts_type(list[str] | None, aliases) == "string[] | null"
    assert webui_types.ts_type(list[str | int], aliases) == "(string | number)[]"
    assert webui_types.ts_type(dict[str, float], aliases) == "Record<string, number>"
    assert webui_types.ts_type(schema.SlotState, aliases) == "SlotState"
    assert webui_types.ts_type(schema.Slot, aliases) == "Slot"
    with pytest.raises(TypeError):
        webui_types.ts_type(set, aliases)
    text = webui_types.render()
    assert "export interface Memory {\n  total?: number | null;" in text
    assert "export type Level = " in text


def test_container_isolation_answers_fit_the_schema(tmp_path):
    from test_webui import container_dispatcher

    dispatcher = container_dispatcher(tmp_path, JOB_DOCKER="host", JOB_DOCKER_GID="988")
    conforms(state.status(dispatcher), schema.Status)
    conforms(checks.run(dispatcher), list[schema.Check])
    conforms(state.config_view(dispatcher.config), schema.ConfigView)
