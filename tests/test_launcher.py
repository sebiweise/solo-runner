import io
import subprocess
import types

import pytest

from solo_runner import launcher as launcher_mod
from solo_runner.config import ConfigError, load
from solo_runner.dispatcher import Dispatcher, Slot
from solo_runner.launcher import (
    LABEL,
    ContainerLauncher,
    ContainerRun,
    LauncherError,
    ProcessLauncher,
    _timestamp_key,
    make_launcher,
)


def container_config(tmp_path, **extra):
    env = {
        "GITHUB_TOKEN": "t",
        "RUNNER_NAME_PREFIX": "test",
        "WORK_DIR": str(tmp_path / "work"),
        "RUNNER_ISOLATION": "container",
        "RUNNER_IMAGE": "ghcr.io/sebiweise/solo-runner:9.9.9",
        **extra,
    }
    return load(env)


class FakeDocker:
    """Answers docker CLI calls: run() for short commands, popen() for streams."""

    def __init__(self):
        self.calls = []
        self.status = "running 0"
        self.fail = {}  # first argument -> stderr
        self.ps = ""
        self.streams = []  # outputs of successive `docker logs -f`
        self.spawned = []

    def run(self, args, capture_output, text, timeout):
        assert args[0] == "docker" and capture_output and text and timeout
        self.calls.append(args[1:])
        command = args[1]
        if command in self.fail:
            return types.SimpleNamespace(returncode=1, stdout="", stderr=self.fail[command])
        out = {"inspect": self.status, "ps": self.ps, "version": "29.1.0\n", "run": "abc123\n"}.get(command, "")
        return types.SimpleNamespace(returncode=0, stdout=out, stderr="")

    def popen(self, args, stdout, stderr, text):
        self.spawned.append(args[1:])
        output = self.streams.pop(0) if args[1] == "logs" and self.streams else ""
        return types.SimpleNamespace(stdout=io.StringIO(output), wait=lambda: 0)


def make(tmp_path, **extra):
    docker = FakeDocker()
    return ContainerLauncher(container_config(tmp_path, **extra), run=docker.run, popen=docker.popen), docker


def slot(index=0, repo="me/app", name="test-app-1-0"):
    s = Slot(index, repo)
    s.name = name
    return s


# --- configuration ----------------------------------------------------------


def test_process_isolation_is_the_default_and_refuses_container_settings():
    config = load({"GITHUB_TOKEN": "t"})
    assert config.runner_isolation == "process"
    assert isinstance(make_launcher(config), ProcessLauncher)
    with pytest.raises(ConfigError, match="JOB_DOCKER, JOB_MEMORY only apply with RUNNER_ISOLATION=container"):
        load({"GITHUB_TOKEN": "t", "JOB_DOCKER": "host", "JOB_MEMORY": "2g"})


def test_container_isolation_settings(tmp_path):
    config = container_config(
        tmp_path,
        JOB_DOCKER="host",
        JOB_DOCKER_GID="988",
        JOB_TOOLCACHE_VOLUME="solo-runner-toolcache",
        JOB_CPUS="1.5",
        JOB_MEMORY="2G",
        JOB_NETWORK="ci",
    )
    assert isinstance(make_launcher(config), ContainerLauncher)
    assert (config.job_docker, config.job_docker_gid) == ("host", "988")
    assert (config.job_cpus, config.job_memory) == ("1.5", "2g")
    assert (config.job_toolcache_volume, config.job_network) == ("solo-runner-toolcache", "ci")


def test_runner_image_defaults_to_the_own_release(tmp_path):
    env = {"GITHUB_TOKEN": "t", "RUNNER_ISOLATION": "container", "SOLO_RUNNER_VERSION": "0.5.0"}
    assert load(env).runner_image == "ghcr.io/sebiweise/solo-runner:0.5.0"
    with pytest.raises(ConfigError, match="needs RUNNER_IMAGE"):
        load({"GITHUB_TOKEN": "t", "RUNNER_ISOLATION": "container", "SOLO_RUNNER_VERSION": "dev"})


@pytest.mark.parametrize(
    "extra, message",
    [
        ({"RUNNER_ISOLATION": "vm"}, "RUNNER_ISOLATION must be process or container"),
        ({"RUNNER_IMAGE_PULL": "never"}, "RUNNER_IMAGE_PULL must be missing or always"),
        ({"JOB_DOCKER": "yes"}, "JOB_DOCKER must be none or host"),
        ({"JOB_DOCKER_SOCKET": "docker.sock"}, "absolute path"),
        ({"JOB_DOCKER_GID": "docker"}, "group id"),
        ({"JOB_CPUS": "0"}, "JOB_CPUS"),
        ({"JOB_CPUS": "two"}, "JOB_CPUS"),
        ({"JOB_MEMORY": "lots"}, "JOB_MEMORY"),
        ({"JOB_TOOLCACHE_VOLUME": "/srv/cache"}, "volume name"),
        ({"JOB_NETWORK": "a b"}, "network name"),
    ],
)
def test_container_isolation_invalid(tmp_path, extra, message):
    with pytest.raises(ConfigError, match=message):
        container_config(tmp_path, **extra)


def test_job_docker_host_needs_a_gid(tmp_path, monkeypatch):
    monkeypatch.setattr("solo_runner.config.LOCAL_DOCKER_SOCKET", str(tmp_path / "missing.sock"))
    with pytest.raises(ConfigError, match="JOB_DOCKER_GID"):
        container_config(tmp_path, JOB_DOCKER="host")
    sock = tmp_path / "docker.sock"
    sock.write_text("")
    monkeypatch.setattr("solo_runner.config.LOCAL_DOCKER_SOCKET", str(sock))
    assert container_config(tmp_path, JOB_DOCKER="host").job_docker_gid.isdigit()


# --- docker run -------------------------------------------------------------


def test_run_args_without_docker_for_jobs(tmp_path, monkeypatch):
    monkeypatch.delenv("TZ", raising=False)
    launcher, _ = make(tmp_path)
    args = launcher.run_args(slot(), "JIT")
    assert args[:4] == ["run", "-d", "--name", "test-app-1-0"]
    assert args[-3:] == ["ghcr.io/sebiweise/solo-runner:9.9.9", "--jitconfig", "JIT"]
    assert f"{LABEL}=test" in args
    assert args[args.index("--entrypoint") + 1] == "/home/runner/run.sh"
    assert "--init" in args and "ACTIONS_RUNNER_PRINT_LOG_TO_STDOUT=" in args
    assert args[args.index("--network") + 1] == "bridge"
    # Nothing of the host: no socket, no work directory, no group.
    assert "--volume" not in args and "--group-add" not in args
    assert launcher.work_folder(slot()) == "/home/runner/_work"


def test_run_args_with_docker_for_jobs(tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Berlin")
    launcher, _ = make(
        tmp_path,
        JOB_DOCKER="host",
        JOB_DOCKER_GID="988",
        JOB_TOOLCACHE_VOLUME="cache",
        JOB_CPUS="2",
        JOB_MEMORY="3g",
        RUNNER_TRACE="true",
    )
    args = launcher.run_args(slot(1), "JIT")
    work = str(tmp_path / "work" / "slot-1")
    volumes = [args[i + 1] for i, arg in enumerate(args) if arg == "--volume"]
    assert volumes == ["cache:/opt/hostedtoolcache", "/var/run/docker.sock:/var/run/docker.sock", f"{work}:{work}"]
    assert args[args.index("--group-add") + 1] == "988"
    assert args[args.index("--cpus") + 1] == "2" and args[args.index("--memory") + 1] == "3g"
    assert "TZ=Europe/Berlin" in args and "ACTIONS_RUNNER_PRINT_LOG_TO_STDOUT=1" in args
    assert launcher.work_folder(slot(1)) == work


def test_prepare_and_cleanup(tmp_path):
    launcher, docker = make(tmp_path, JOB_DOCKER="host", JOB_DOCKER_GID="988")
    work = tmp_path / "work" / "slot-0"
    launcher.prepare(slot())
    assert work.is_dir()
    (work / "left-over").write_text("x")
    launcher.cleanup(slot())
    assert docker.calls[-1] == ["rm", "-f", "-v", "test-app-1-0"]
    assert list(work.iterdir()) == []
    docker.fail["rm"] = "Error: No such container: test-app-1-0"
    launcher.cleanup(slot())  # already gone: fine


def test_the_image_is_pulled_before_a_job_only_if_asked_for(tmp_path, monkeypatch):
    lines = []
    monkeypatch.setattr("solo_runner.launcher.log", lambda message, **_: lines.append(message))
    launcher, docker = make(tmp_path)
    launcher.prepare(slot())
    assert docker.calls == []

    launcher, docker = make(tmp_path, RUNNER_IMAGE="my-runner:latest", RUNNER_IMAGE_PULL="Always")
    launcher.prepare(slot())
    assert docker.calls == [["pull", "--quiet", "my-runner:latest"]]
    assert lines == []

    docker.fail["pull"] = "Error response from daemon: registry unreachable"
    launcher.prepare(slot())  # the job runs in the local image
    assert "using the local one" in lines[0] and "registry unreachable" in lines[0]


def test_start_fails_with_dockers_message(tmp_path):
    launcher, docker = make(tmp_path)
    docker.fail["run"] = "Unable to find image\ndocker: Error response from daemon: pull access denied"
    with pytest.raises(LauncherError, match="pull access denied"):
        launcher.start(slot(), "JIT")
    assert launcher.last_error.startswith("docker run:")


def test_startup_removes_leftover_containers(tmp_path):
    launcher, docker = make(tmp_path)
    docker.ps = "aaa\nbbb\n"
    launcher.startup()
    assert ["ps", "-aq", "--filter", f"label={LABEL}=test"] in docker.calls
    assert ["rm", "-f", "-v", "aaa", "bbb"] in docker.calls
    assert launcher.server_version == "29.1.0"


def test_startup_without_docker(tmp_path):
    launcher, docker = make(tmp_path)
    docker.fail["version"] = "Cannot connect to the Docker daemon at tcp://socket-proxy:2375"
    launcher.startup()
    assert "Cannot connect" in launcher.last_error
    assert not any(call[0] == "ps" for call in docker.calls)


# --- the running container --------------------------------------------------


def test_container_run_polls_the_state(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher_mod, "POLL_EVERY", 0)
    launcher, docker = make(tmp_path)
    run = ContainerRun(launcher, "c1")
    assert run.poll() is None
    docker.status = "exited 3"
    assert run.poll() == 3 and run.wait(1) == 3
    gone = ContainerRun(launcher, "c2")
    docker.fail["inspect"] = "Error: No such object: c2"
    assert gone.poll() == -1


def test_container_run_wait_times_out(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher_mod, "POLL_EVERY", 0)
    launcher, _ = make(tmp_path)
    with pytest.raises(subprocess.TimeoutExpired):
        ContainerRun(launcher, "c1").wait(0.1)


def test_container_run_terminate_and_kill(tmp_path):
    launcher, docker = make(tmp_path)
    run = ContainerRun(launcher, "c1")
    run.terminate()
    assert ["stop", "-t", "10", "c1"] in docker.spawned
    run.kill()
    assert docker.calls[-1] == ["kill", "c1"]


def test_container_logs_are_reopened_without_duplicates(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher_mod, "POLL_EVERY", 0)
    monkeypatch.setattr(launcher_mod.time, "sleep", lambda _: None)
    launcher, docker = make(tmp_path)
    docker.streams = [
        # The stream breaks (a socket proxy's idle timeout) while the job runs ...
        "2026-11-30T10:00:00.5Z Listening for Jobs\n2026-11-30T10:00:01.123456789Z Running job: build\n",
        # ... and is reopened --since the last line, which comes again.
        "2026-11-30T10:00:01.123456789Z Running job: build\n2026-11-30T10:05:00Z Job build completed\n",
    ]
    run = ContainerRun(launcher, "c1")
    lines = []
    for line in run.stdout:
        lines.append(line)
        if line.startswith("Job build completed"):
            docker.status = "exited 0"
    assert lines == ["Listening for Jobs\n", "Running job: build\n", "Job build completed\n"]
    reopened = [args for args in docker.spawned if args[0] == "logs"]
    assert reopened[1][-3:] == ["--since", "2026-11-30T10:00:01.123456789Z", "c1"]


def test_timestamp_key_orders_nanoseconds():
    assert _timestamp_key("2026-11-30T10:00:01.5Z") > _timestamp_key("2026-11-30T10:00:01.123456789Z")
    assert _timestamp_key("2026-11-30T10:00:01Z") < _timestamp_key("2026-11-30T10:00:01.000000001Z")
    assert _timestamp_key("Error:") is None


# --- in the dispatcher --------------------------------------------------------


class FakeRun:
    """A runner container that takes a job and ends."""

    def __init__(self, lines):
        self.stdout = iter(lines)
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        self.returncode = 0
        return 0

    def terminate(self):
        self.terminated = True
        self.returncode = 143

    def kill(self):
        self.returncode = -9


class FakeLauncher:
    isolation = "container"

    def __init__(self):
        self.events = []

    def work_folder(self, slot):
        return "/home/runner/_work"

    def prepare(self, slot):
        self.events.append("prepare")

    def start(self, slot, jit_config):
        self.events.append(("start", jit_config))
        run = FakeRun(["Running job: build\n", "Job build completed with result: Succeeded\n"])
        run.returncode = 0
        return run

    def cleanup(self, slot):
        self.events.append(("cleanup", slot.name))

    def startup(self):
        self.events.append("startup")


def test_dispatcher_runs_a_job_through_the_launcher(tmp_path):
    from test_dispatcher import FakeGitHub

    fake = FakeLauncher()
    config = container_config(tmp_path)
    dispatcher = Dispatcher(config, github=FakeGitHub({"me/app": []}), launcher=fake)
    s = Slot(0, "me/app")
    dispatcher.run_runner(s)
    assert fake.events[0] == "prepare" and fake.events[1] == ("start", "ZmFrZQ==")
    assert fake.events[-1] == ("cleanup", s.name)
    gh = dispatcher.github
    assert gh.registered[0][3] == "/home/runner/_work"  # the work folder inside the runner container
    assert gh.deleted == [("me/app", 1)]
    assert (s.job, s.result) == ("build", "succeeded")
    assert dispatcher.metrics.value("solo_runner_jobs_finished_total", repo="me/app") == 1
