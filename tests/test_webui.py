import contextlib
import json
import os
import threading
import time
import urllib.error
import urllib.request

import pytest

from solo_runner import log as logmod
from solo_runner.config import load
from solo_runner.dispatcher import Dispatcher, Slot
from solo_runner.log import LogBuffer
from solo_runner.webui import checks, host_allowed, serve, state


class FakeGitHub:
    def __init__(self, repos=("me/a", "me/b")):
        self.auth = type("A", (), {"kind": "token"})()
        self._repos = list(repos)
        self.rate_limit = {}
        self.token_expiration = ""

    def accessible_repos(self):
        return [(name, True, False) for name in self._repos] + [("me/public", False, False)]

    def queued_jobs(self, repo):
        if repo == "me/b":
            return [
                {"id": 7, "name": "gpu", "labels": ["self-hosted", "gpu"], "created_at": "t", "run_name": "CI"},
            ]
        return [{"id": 1, "name": "build", "labels": ["self-hosted"], "created_at": "t", "run_name": "CI"}]


def make_dispatcher(tmp_path, **extra):
    env = {
        "GITHUB_TOKEN": "secret-token",
        "WORK_DIR": str(tmp_path / "work"),
        "RUNNER_DIR": str(tmp_path / "runner"),
        **extra,
    }
    (tmp_path / "work").mkdir(exist_ok=True)
    (tmp_path / "runner").mkdir(exist_ok=True)
    dispatcher = Dispatcher(load(env), github=FakeGitHub())
    dispatcher.refresh_repos(force=True)
    return dispatcher


# --- log buffer -------------------------------------------------------------


def test_log_buffer_keeps_the_last_lines_and_numbers_them():
    buffer = LogBuffer(3)
    for index in range(5):
        buffer.add("dispatcher", f"line {index}", {})
    assert [line["text"] for line in buffer.since()] == ["line 2", "line 3", "line 4"]
    assert [line["seq"] for line in buffer.since(4)] == [5]
    assert [line["text"] for line in buffer.since(0, limit=1)] == ["line 4"]
    assert buffer.last_seq == 5


def test_log_buffer_wait_wakes_up_on_a_new_line():
    buffer = LogBuffer(10)
    assert buffer.wait(0, 0.01) is False
    threading.Timer(0.05, buffer.add, args=("runner", "x", {})).start()
    assert buffer.wait(0, 5) is True


def test_line_numbers_rise_over_a_restart():
    # A browser reconnects with the last number of the previous run.
    try:
        logmod.setup("text", 100)
        for _ in range(3):
            logmod.passthrough("before\n")
        seen = logmod.buffer.last_seq
        time.sleep(0.01)
        logmod.setup("text", 100)
        logmod.passthrough("after\n")
        assert [line["text"] for line in logmod.buffer.since(seen)] == ["after"]
        assert logmod.buffer.last_seq < 2**53  # exact in JavaScript
    finally:
        logmod.setup("text")


def test_log_and_passthrough_fill_the_buffer(capsys):
    logmod.setup("text", 100)
    try:
        logmod.log("hello", slot=1)
        logmod.passthrough("runner output\n", slot=1)
        lines = logmod.buffer.since()
    finally:
        logmod.setup("text")
    assert [(line["source"], line["text"], line["fields"]) for line in lines] == [
        ("dispatcher", "hello", {"slot": "1"}),
        ("runner", "runner output", {"slot": "1"}),
    ]
    assert logmod.buffer is None
    assert "hello slot=1" in capsys.readouterr().out


# --- dispatcher state ---------------------------------------------------------


def test_slot_watch_reads_job_name_and_result():
    slot = Slot(0, "me/a")
    assert slot.info()["state"] == "registering"
    slot.runner_id = 5
    assert slot.info()["state"] == "waiting"
    assert slot.watch("2026-11-30 10:00:00Z: Running job: build (ubuntu)\n") is True
    assert slot.watch("2026-11-30 10:00:01Z: Running job: build (ubuntu)\n") is False
    slot.watch("2026-11-30 10:05:00Z: Job build (ubuntu) completed with result: Failed\n")
    info = slot.info()
    assert (info["state"], info["job"], slot.result) == ("running", "build (ubuntu)", "failed")


def test_status_repos_and_mismatched_jobs(tmp_path):
    dispatcher = make_dispatcher(tmp_path)
    dispatcher.scan()
    status = state.status(dispatcher)
    assert [repo["name"] for repo in status["repos"]] == ["me/a", "me/b"]
    assert status["repos"][0]["queued"] == 1
    assert status["queued_total"] == 1
    assert status["skipped_public"] == ["me/public"]
    assert status["mismatched"] == [
        {
            "repo": "me/b",
            "run": "CI",
            "job": "gpu",
            "labels": ["self-hosted", "gpu"],
            "reason": "this host lacks gpu",
        }
    ]
    assert status["slots"] == {"max": 1, "busy": 0, "free": 1, "items": []}
    json.dumps(status, allow_nan=False)


def test_scan_errors_are_kept_per_repo_until_it_answers(tmp_path):
    dispatcher = make_dispatcher(tmp_path)
    original = dispatcher.github.queued_jobs

    def failing(repo):
        if repo == "me/a":
            raise OSError("connection reset")
        return original(repo)

    dispatcher.github.queued_jobs = failing
    dispatcher.scan()
    assert dispatcher.repo_errors["me/a"][1] == "connection reset"
    assert state.status(dispatcher)["repos"][0]["error"]["message"] == "connection reset"
    dispatcher.github.queued_jobs = original
    dispatcher.scan()
    assert dispatcher.repo_errors == {}


def test_failed_runner_goes_to_history_and_errors(tmp_path):
    dispatcher = make_dispatcher(tmp_path)

    def fail(slot):
        raise RuntimeError("HTTP 403 Resource not accessible")

    dispatcher.run_runner = fail
    slot = dispatcher.start({"repo": "me/a", "created_at": "2026-11-30T10:00:00Z"})
    slot.thread.join(5)
    (entry,) = state.history(dispatcher)
    assert (entry["repo"], entry["outcome"], entry["queued_at"]) == ("me/a", "error", "2026-11-30T10:00:00Z")
    found = {check["id"]: check for check in checks.run(dispatcher)}
    assert found["runner_errors"]["level"] == "error"
    assert "Administration" in found["runner_errors"]["hint"]


def test_config_view_hides_secrets(tmp_path):
    dispatcher = make_dispatcher(tmp_path, HEARTBEAT_URL="https://hc.example/ping/abc", MAX_CONCURRENT="2")
    view = state.config_view(dispatcher.config)
    text = json.dumps(view)
    assert "secret-token" not in text and "abc" not in text
    settings = {item["name"]: item for item in view["settings"]}
    assert settings["GITHUB_TOKEN"] == {"name": "GITHUB_TOKEN", "value": state.SECRET, "source": "env"}
    assert settings["MAX_CONCURRENT"]["source"] == "env"
    assert settings["POLL_INTERVAL"] == {"name": "POLL_INTERVAL", "value": 30, "source": "default"}


# --- checks -----------------------------------------------------------------


def test_parse_expiration():
    assert checks.parse_expiration("2026-12-31 00:00:00 UTC") == 1798675200
    assert checks.parse_expiration("2026-12-31 01:00:00 +0100") == 1798675200
    assert checks.parse_expiration("soon") is None


@pytest.mark.parametrize(
    "days, level",
    [(-1, "error"), (1, "error"), (7, "warning"), (60, "ok")],
)
def test_token_expiry(tmp_path, days, level):
    dispatcher = make_dispatcher(tmp_path)
    expires = time.time() + days * 86400
    dispatcher.github.token_expiration = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(expires))
    assert checks.token(dispatcher, time.time())["level"] == level


def test_rate_limit_check(tmp_path):
    dispatcher = make_dispatcher(tmp_path)
    assert checks.rate_limit(dispatcher, 0) is None
    dispatcher.github.rate_limit = {"limit": 5000, "remaining": 100, "reset": 600}
    assert checks.rate_limit(dispatcher, 0)["level"] == "warning"
    dispatcher.github.rate_limit = {"limit": 5000, "remaining": 4000}
    assert checks.rate_limit(dispatcher, 0)["level"] == "ok"


def test_checks_for_repos_config_entries_and_heartbeat(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("repos:\n  me/gone:\n    max_concurrent: 1\n")
    dispatcher = make_dispatcher(tmp_path, CONFIG_FILE=str(path), HEARTBEAT_URL="https://hc.example/x")
    dispatcher.scan()
    dispatcher.heartbeat_state = {"at": time.time(), "ok": False, "error": "timed out"}
    found = {check["id"]: check for check in checks.run(dispatcher)}
    assert found["config_entry:me/gone"]["level"] == "warning"
    assert found["mismatched"]["level"] == "warning"
    assert found["public_skipped"]["level"] == "info"
    assert found["heartbeat"] == {
        "id": "heartbeat",
        "level": "error",
        "title": "Heartbeat failed",
        "detail": "timed out",
        "hint": "",
    }
    levels = [check["level"] for check in checks.run(dispatcher)]
    assert levels == sorted(levels, key=checks.ORDER.get)


def test_no_repos_and_stalled_loop(tmp_path):
    dispatcher = make_dispatcher(tmp_path)
    dispatcher.repos = []
    dispatcher._last_round -= 3600
    found = {check["id"]: check for check in checks.run(dispatcher)}
    assert found["repos"]["level"] == "error"
    assert found["stall"]["level"] == "error"


MOUNTINFO = """\
600 550 0:52 / / rw,relatime master:300 - overlay overlay rw,lowerdir=/x
601 600 0:55 / /proc rw,nosuid,nodev,noexec,relatime - proc proc rw
610 600 8:1 /srv/gh-runner/work /srv/gh-runner/work rw,relatime - ext4 /dev/sda1 rw
611 600 8:1 /var/run/docker.sock /run/docker.sock rw,relatime - ext4 /dev/sda1 rw
612 600 8:1 /data/with\\040space /srv/with\\040space rw,relatime - ext4 /dev/sda1 rw
"""


def test_mount_points(tmp_path):
    path = tmp_path / "mountinfo"
    path.write_text(MOUNTINFO)
    points = checks.mount_points(str(path))
    assert "/srv/gh-runner/work" in points and "/srv/with space" in points and "/" in points
    assert checks.mount_points(str(tmp_path / "missing")) is None
    assert checks._mounted("/srv/gh-runner/work", points)
    assert checks._mounted("/srv/gh-runner/work/slot-0", points)
    assert not checks._mounted("/srv/gh-runner/workspace", points)
    assert not checks._mounted("/srv/solo-runner/work", points)  # only the container's root


def test_docker_check(tmp_path):
    dispatcher = make_dispatcher(tmp_path, WORK_DIR="/srv/gh-runner/work")
    assert checks.docker(dispatcher, 0, str(tmp_path / "missing.sock"))["level"] == "info"
    sock = tmp_path / "docker.sock"
    sock.write_text("")
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(MOUNTINFO)
    # Socket and WORK_DIR mounted: the intended setup, no problem to fix.
    found = checks.docker(dispatcher, 0, str(sock), str(mountinfo))
    assert (found["level"], found["title"]) == ("info", "Jobs can use Docker")
    assert "mounted from the host" in found["detail"]
    # WORK_DIR only inside the container: jobs' docker run -v would get the wrong directory.
    other = make_dispatcher(tmp_path, WORK_DIR="/srv/solo-runner/work")
    found = checks.docker(other, 0, str(sock), str(mountinfo))
    assert (found["level"], found["title"]) == ("warning", "WORK_DIR is not mounted from the host")
    assert "/srv/solo-runner/work:/srv/solo-runner/work" in found["hint"]
    # Not Linux, mounts unknown: no guess.
    assert checks.docker(other, 0, str(sock), str(tmp_path / "missing"))["level"] == "info"


def test_disk_check(tmp_path):
    dispatcher = make_dispatcher(tmp_path)
    (found,) = checks.disks(dispatcher, 0, [str(tmp_path), str(tmp_path / "work")])
    assert found["level"] in ("ok", "warning", "error")
    assert checks.disks(dispatcher, 0, [str(tmp_path / "missing")]) == []


# --- HTTP server ------------------------------------------------------------


@pytest.fixture
def server(tmp_path):
    dispatcher = make_dispatcher(tmp_path)
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<!doctype html><title>ui</title>")
    (static / "assets" / "app-1234.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("do not serve")
    logmod.setup("text", 100)
    srv = serve(dispatcher, "127.0.0.1", 0, str(static))
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", dispatcher
    finally:
        srv.shutdown()
        srv.server_close()
        logmod.setup("text")


def get(url):
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.status, resp.headers, resp.read()


def test_api_endpoints(server):
    base, dispatcher = server
    dispatcher.scan()
    status, headers, body = get(base + "/api/status")
    assert status == 200 and headers["Content-Type"].startswith("application/json")
    assert headers["Cache-Control"] == "no-store"
    assert "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert json.loads(body)["repos"][0]["name"] == "me/a"
    assert isinstance(json.loads(get(base + "/api/checks")[2]), list)
    assert json.loads(get(base + "/api/history")[2]) == []
    assert "settings" in json.loads(get(base + "/api/config")[2])
    with pytest.raises(urllib.error.HTTPError) as err:
        get(base + "/api/nothing")
    assert err.value.code == 404


def test_logs_endpoint(server):
    base, _ = server
    logmod.log("first")
    logmod.log("second")
    data = json.loads(get(base + "/api/logs")[2])
    texts = [line["text"] for line in data["lines"]]
    assert texts[-2:] == ["first", "second"]
    after = data["lines"][-2]["seq"]
    data = json.loads(get(f"{base}/api/logs?after={after}")[2])
    assert [line["text"] for line in data["lines"]] == ["second"]
    assert json.loads(get(base + "/api/logs?after=x&limit=1")[2])["lines"][0]["text"] == "second"


def test_log_stream_sends_new_lines(server):
    base, _ = server
    start = logmod.buffer.last_seq
    with urllib.request.urlopen(f"{base}/api/logs/stream?after={start}", timeout=5) as resp:
        assert resp.headers["Content-Type"].startswith("text/event-stream")
        assert resp.readline() == b"retry: 3000\n"
        resp.readline()
        logmod.log("live line")
        assert resp.readline() == f"id: {start + 1}\n".encode()
        event = json.loads(resp.readline().decode().removeprefix("data: "))
        assert event["text"] == "live line"


def test_static_files(server):
    base, _ = server
    status, headers, body = get(base + "/")
    assert body.startswith(b"<!doctype html>") and headers["Cache-Control"] == "no-cache"
    status, headers, _ = get(base + "/assets/app-1234.js")
    assert "immutable" in headers["Cache-Control"]
    for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/assets/../../secret.txt", "/nothing.js"):
        with pytest.raises(urllib.error.HTTPError) as err:
            get(base + path)
        assert err.value.code == 404, path


def test_static_files_lists_regular_files_only(tmp_path):
    from solo_runner.webui import static_files

    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("x")
    (tmp_path / "assets" / "app.js").write_text("x")
    (tmp_path.parent / "outside.txt").write_text("secret")
    with contextlib.suppress(OSError):  # no symlinks without privileges on Windows
        (tmp_path / "link.txt").symlink_to(tmp_path.parent / "outside.txt")
    files = static_files(str(tmp_path))
    assert sorted(files) == ["assets/app.js", "index.html"]
    assert files["index.html"][1] == "text/html; charset=utf-8"


def test_fallback_page_without_a_built_frontend(tmp_path):
    dispatcher = make_dispatcher(tmp_path)
    srv = serve(dispatcher, "127.0.0.1", 0, str(tmp_path / "nowhere"))
    try:
        _, _, body = get(f"http://127.0.0.1:{srv.server_address[1]}/")
        assert b"not built" in body
    finally:
        srv.shutdown()
        srv.server_close()


def test_static_dir_matches_the_dockerfile():
    # The Dockerfile copies the built frontend here; keep both in sync.
    from solo_runner import webui

    assert webui.STATIC_DIR.replace(os.sep, "/").endswith("solo_runner/webui/static")


# --- container isolation ----------------------------------------------------


def container_dispatcher(tmp_path, **extra):
    env = {"RUNNER_ISOLATION": "container", "RUNNER_IMAGE": "ghcr.io/sebiweise/solo-runner:9.9.9", **extra}
    return make_dispatcher(tmp_path, **env)


def test_container_isolation_checks(tmp_path):
    dispatcher = container_dispatcher(tmp_path)
    dispatcher.launcher.server_version = "29.1.0"
    found = {check["id"]: check for check in checks.run(dispatcher)}
    assert found["isolation"]["level"] == "ok" and "Docker 29.1.0" in found["isolation"]["detail"]
    assert (found["docker"]["level"], found["docker"]["title"]) == ("info", "No Docker for jobs")
    assert "Anyone who reaches its port" in found["webui"]["detail"]
    dispatcher.launcher.last_error = "docker run: Cannot connect to the Docker daemon"
    found = {check["id"]: check for check in checks.run(dispatcher)}
    assert found["isolation"]["level"] == "error" and "Cannot connect" in found["isolation"]["detail"]


def test_container_isolation_with_docker_for_jobs(tmp_path):
    dispatcher = container_dispatcher(tmp_path, JOB_DOCKER="host", JOB_DOCKER_GID="988", WORK_DIR="/srv/x/work")
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text("1 0 0:1 / / rw - overlay overlay rw\n")
    (found,) = [c for c in checks.docker(dispatcher, 0, mountinfo=str(mountinfo)) if c["id"] == "docker"]
    assert (found["level"], found["title"]) == ("warning", "WORK_DIR is not mounted from the host")
    mountinfo.write_text("1 0 0:1 / / rw - overlay overlay rw\n2 1 8:1 /srv/x/work /srv/x/work rw - ext4 /dev/sda rw\n")
    (found,) = [c for c in checks.docker(dispatcher, 0, mountinfo=str(mountinfo)) if c["id"] == "docker"]
    assert (found["level"], found["title"]) == ("info", "Jobs can use Docker")


def test_container_isolation_in_status_and_settings(tmp_path):
    dispatcher = container_dispatcher(tmp_path, JOB_MEMORY="2g")
    assert state.status(dispatcher)["isolation"] == "container"
    settings = {item["name"]: item["value"] for item in state.config_view(dispatcher.config)["settings"]}
    assert settings["RUNNER_ISOLATION"] == "container" and settings["JOB_MEMORY"] == "2g"
    assert settings["RUNNER_IMAGE"] == "ghcr.io/sebiweise/solo-runner:9.9.9"
    plain = {item["name"] for item in state.config_view(make_dispatcher(tmp_path).config)["settings"]}
    assert "RUNNER_ISOLATION" in plain and "JOB_MEMORY" not in plain


# --- host names -------------------------------------------------------------


@pytest.mark.parametrize(
    "host, allowed",
    [
        (None, True),
        ("localhost:8080", True),
        ("LOCALHOST", True),
        ("192.168.1.10:8080", True),
        ("[::1]:8080", True),
        ("runner.example.com", True),
        ("Runner.Example.com.:443", True),
        ("evil.example", False),
        ("localhost.evil.example", False),
        ("127.0.0.1.evil.example:8080", False),
        ("sub.runner.example.com", False),
        ("x@localhost.evil.example", False),
        ("[::1", False),
        ("", False),
    ],
)
def test_host_allowed(host, allowed):
    assert (
        host_allowed(host, load({"GITHUB_TOKEN": "t", "WEBUI_HOSTS": "other, Runner.example.com"}).webui_hosts)
        is allowed
    )


@pytest.mark.parametrize("path", ["/", "/api/status", "/api/logs/stream"])
def test_a_foreign_host_name_gets_nothing(server, path):
    request = urllib.request.Request(server[0] + path, headers={"Host": "evil.example"})
    with pytest.raises(urllib.error.HTTPError) as refused:
        urllib.request.urlopen(request, timeout=5)
    assert refused.value.code == 403
    assert b"WEBUI_HOSTS" in refused.value.read()
