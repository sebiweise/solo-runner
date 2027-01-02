"""Where a just-in-time runner runs: a process in this container, or a container of its own.

RUNNER_ISOLATION=process (the default): the runner is a child process of the
dispatcher, in a fresh copy of the runner installation. Every job step runs in
this container, so jobs on parallel slots share its file system (apt, /tmp,
the runner user's home) and reach the dispatcher on localhost.

RUNNER_ISOLATION=container: the dispatcher asks Docker (DOCKER_HOST: the
socket, or a socket proxy) for one container per runner, from RUNNER_IMAGE,
and removes it after the job. Each job gets a fresh file system and network
namespace, as on a GitHub-hosted runner. It talks to Docker through the docker
CLI, by short requests only: a socket proxy cuts idle connections after a few
minutes, so the state is polled and the log stream is reopened when it breaks.

Both return an object with the parts of subprocess.Popen that Dispatcher.run_runner
uses: stdout (lines), poll(), wait(timeout), terminate(), kill().
"""

import contextlib
import os
import re
import shutil
import signal
import subprocess
import threading
import time

from .config import SECRETS
from .log import log

_RUNNER_STATE = {".runner", ".credentials", ".credentials_rsaparams"}
# The label every runner container carries, with RUNNER_NAME_PREFIX as its value:
# containers left behind by a crash are found and removed by it at start.
LABEL = "io.github.sebiweise.solo-runner.prefix"
# A container's state is asked for at most this often (one docker inspect each).
POLL_EVERY = 2.0
# docker CLI calls that do not stream; `run` may pull the image first.
DOCKER_TIMEOUT = 60
RUN_TIMEOUT = 600
# Deleting a work directory with sudo; node_modules and the like are large.
REMOVE_TIMEOUT = 300
# Where actions/setup-* install in the image (AGENT_TOOLSDIRECTORY in the Dockerfile).
TOOLCACHE = "/opt/hostedtoolcache"
_TIMESTAMP = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)(?:\.(\d{1,9}))?Z$")


class LauncherError(RuntimeError):
    pass


def runner_env(config, base) -> dict:
    """The environment a runner (and every job step it starts) gets in process isolation."""
    env = {name: value for name, value in base.items() if name not in SECRETS}
    # ghcr.io/actions/actions-runner sets ACTIONS_RUNNER_PRINT_LOG_TO_STDOUT=1,
    # which copies the runner's internal trace (thousands of lines per job) to
    # stdout. The job's own output is in GitHub's UI anyway, so it is off
    # unless RUNNER_TRACE asks for it.
    env.pop("ACTIONS_RUNNER_PRINT_LOG_TO_STDOUT", None)
    if config.runner_trace:
        env["ACTIONS_RUNNER_PRINT_LOG_TO_STDOUT"] = "1"
    env["ACTIONS_RUNNER_RETURN_VERSION_DEPRECATED_EXIT_CODE"] = "1"  # see VERSION_DEPRECATED in dispatcher.py
    if os.geteuid() == 0:
        env["RUNNER_ALLOW_RUNASROOT"] = "1"
    return env


def _make_writable(path: str) -> None:
    """Give the owner access to every directory below path (Go's module cache is read-only)."""
    with contextlib.suppress(OSError):
        os.chmod(path, 0o700)
    for folder, dirs, _files in os.walk(path):  # does not follow symbolic links
        for name in dirs:
            full = os.path.join(folder, name)
            if not os.path.islink(full):
                with contextlib.suppress(OSError):
                    os.chmod(full, 0o700)


def _sudo_remove(paths: list, run) -> None:
    sudo = shutil.which("sudo")
    if sudo is None or os.geteuid() == 0:
        return
    with contextlib.suppress(OSError, subprocess.TimeoutExpired):
        run([sudo, "-n", "rm", "-rf", "--", *paths], capture_output=True, timeout=REMOVE_TIMEOUT)


def clear_dir(path: str, run=subprocess.run) -> bool:
    """Empty path (create it if missing), keeping the directory itself. False if something is left.

    What the runner user may not delete would be there for the next job, maybe
    one of another repo: files of root, which every `docker run -v "$PWD:..."`
    without --user and every `sudo` in a job leaves behind, and read-only
    directories. The runner image lets its user run sudo without a password,
    as GitHub-hosted runners do, so that is what removes them.
    """
    os.makedirs(path, exist_ok=True)
    for entry in os.listdir(path):
        full = os.path.join(path, entry)
        if os.path.isdir(full) and not os.path.islink(full):
            shutil.rmtree(full, ignore_errors=True)
            if os.path.isdir(full):
                _make_writable(full)
                shutil.rmtree(full, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                os.remove(full)
    left = [os.path.join(path, entry) for entry in os.listdir(path)]
    if left:
        _sudo_remove(left, run)
        left = os.listdir(path)
    if left:
        log(f"could not empty {path}: {len(left)} entries left, which the next job in this slot can read")
    return not left


def _link_or_copy(src, dst):
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def prepare_runner_copy(runner_dir: str, target: str) -> None:
    """A fresh copy of the runner installation for one job, hard-linked where possible.

    Each runner writes its own state (.runner, _diag, self-updates) into its
    directory, so concurrent runners cannot share one, and a new job should not
    see what the previous one left behind.
    """
    shutil.rmtree(target, ignore_errors=True)
    os.makedirs(target)
    for entry in os.listdir(runner_dir):
        src, dst = os.path.join(runner_dir, entry), os.path.join(target, entry)
        # _work, _diag, the slots themselves and a registered runner's identity
        # are per-runner state, not part of the installation.
        if (
            entry.startswith("_")
            or entry in _RUNNER_STATE
            or os.path.abspath(src) in (os.path.abspath(target), os.path.abspath(os.path.dirname(target)))
        ):
            continue
        if os.path.isdir(src) and not os.path.islink(src):
            shutil.copytree(src, dst, symlinks=True, copy_function=_link_or_copy)
        elif os.path.islink(src):
            os.symlink(os.readlink(src), dst)
        else:
            _link_or_copy(src, dst)


# --- process isolation --------------------------------------------------------


def _session_pids(session: int) -> list:
    """The processes of a session (setsid), from /proc; [] where there is no /proc."""
    pids = []
    with contextlib.suppress(OSError):
        for entry in os.listdir("/proc"):
            if entry.isdigit():
                with contextlib.suppress(OSError):  # ended meanwhile
                    if os.getsid(int(entry)) == session:
                        pids.append(int(entry))
    return pids


class RunnerProcess(subprocess.Popen):
    """run.sh in a session of its own, so everything it started can be found and ended.

    run.sh starts run-helper.sh, which starts Runner.Listener, which starts the
    worker and the job's steps. A signal to run.sh alone leaves the others
    running.
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, start_new_session=True, **kwargs)

    def kill(self) -> None:
        self.sweep()
        super().kill()

    def sweep(self) -> int:
        """SIGKILL what is left of the session; how many processes that were."""
        pids = _session_pids(self.pid)
        for pid in pids:
            # Gone meanwhile, or started with sudo by a job step.
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)
        return len(pids)


class ProcessLauncher:
    isolation = "process"

    def __init__(self, config, popen=RunnerProcess):
        self.config = config
        self._popen = popen

    def _copy(self, slot) -> str:
        return os.path.join(self.config.slots_dir, f"slot-{slot.index}")

    def work_folder(self, slot) -> str:
        # Same path inside and outside the container (see README): the host's
        # Docker daemon resolves a job's `docker run -v "$PWD:..."` there.
        return os.path.join(self.config.work_dir, f"slot-{slot.index}")

    def prepare(self, slot) -> None:
        clear_dir(self.work_folder(slot))
        prepare_runner_copy(self.config.runner_dir, self._copy(slot))

    def start(self, slot, jit_config: str):
        env = runner_env(self.config, os.environ)
        # Without this, run.sh has no signal handler: SIGTERM ends the shell and
        # leaves Runner.Listener running, which can still take a job. With it,
        # run.sh passes the signal on and waits for the listener.
        env["RUNNER_MANUALLY_TRAP_SIG"] = "1"
        return self._popen(
            ["./run.sh", "--jitconfig", jit_config],
            cwd=self._copy(slot),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            env=env,
        )

    def cleanup(self, slot) -> None:
        # Background processes a job left behind would go on running next to
        # the following jobs, in directories that are deleted here.
        if isinstance(slot.process, RunnerProcess) and slot.process.sweep():
            log(f"{slot.repo}: ended processes the job left behind", slot=slot.index)
        clear_dir(self.work_folder(slot))
        shutil.rmtree(self._copy(slot), ignore_errors=True)

    def startup(self) -> None:
        pass  # a runner process does not outlive this container: nothing left over


# --- container isolation ------------------------------------------------------


def _timestamp_key(value: str):
    """Sortable (seconds string, nanoseconds) of a docker logs --timestamps value, or None."""
    match = _TIMESTAMP.match(value)
    if not match:
        return None
    return match.group(1), int((match.group(2) or "0").ljust(9, "0"))


class ContainerRun:
    """A runner container, looking like the subprocess.Popen of a runner process."""

    def __init__(self, launcher, name: str):
        self.launcher = launcher
        self.name = name
        self.returncode = None
        # Reentrant: the SIGTERM handler may ask on the thread that is asking already.
        self._lock = threading.RLock()
        self._checked = 0.0
        self._failures = 0
        self.stdout = self._lines()

    def poll(self):
        with self._lock:
            if self.returncode is not None or time.monotonic() - self._checked < POLL_EVERY:
                return self.returncode
            self._checked = time.monotonic()
            try:
                state = self.launcher.docker("inspect", "-f", "{{.State.Status}} {{.State.ExitCode}}", self.name)
            except LauncherError as err:
                # Gone (removed by someone else) or Docker unreachable: give
                # Docker a minute before the runner counts as ended.
                self._failures += 1
                if "No such" in str(err) or self._failures >= 30:
                    self.returncode = -1
                return self.returncode
            self._failures = 0
            status, _, code = state.strip().partition(" ")
            if status in ("exited", "dead"):
                self.returncode = int(code) if code.lstrip("-").isdigit() else -1
            return self.returncode

    def wait(self, timeout=None):
        deadline = None if timeout is None else time.monotonic() + timeout
        while self.poll() is None:
            if deadline is not None and time.monotonic() > deadline:
                raise subprocess.TimeoutExpired(self.name, timeout)
            time.sleep(0.5)
        return self.returncode

    def terminate(self) -> None:
        # Not waited for: this also runs from the SIGTERM handler.
        self.launcher.spawn("stop", "-t", "10", self.name)

    def kill(self) -> None:
        with contextlib.suppress(LauncherError):
            self.launcher.docker("kill", self.name)

    def _lines(self):
        """The container's output, reopened with --since when the stream breaks while it runs."""
        last = None
        delay = 1
        while True:
            got = False
            args = ["logs", "-f", "--timestamps"]
            if last is not None:
                args += ["--since", last[0]]
            stream = self.launcher.spawn(*args, self.name, stdout=subprocess.PIPE)
            for raw in stream.stdout:
                stamp, _, line = raw.partition(" ")
                key = _timestamp_key(stamp)
                if key is None:  # an error of the docker CLI itself, not container output
                    yield f"[docker logs] {raw}"
                    continue
                if last is not None and key <= last[1]:
                    continue  # already seen before the stream was reopened
                last = (stamp, key)
                got = True
                yield line
            stream.wait()
            if self.wait_briefly():
                return
            # A stream that breaks right away (refused, Docker gone) is not
            # reopened every second.
            delay = 1 if got else min(delay * 2, 30)
            time.sleep(delay)

    def wait_briefly(self) -> bool:
        """True if the container has ended (asks Docker now, not the cached state)."""
        with self._lock:
            self._checked = 0.0
        return self.poll() is not None


class ContainerLauncher:
    isolation = "container"

    def __init__(self, config, run=subprocess.run, popen=subprocess.Popen):
        self.config = config
        self._run = run
        self._popen = popen
        self.last_error = ""  # of the last failed docker call, for the web UI
        self.server_version = ""

    # --- docker CLI -------------------------------------------------------

    def docker(self, *args, timeout=DOCKER_TIMEOUT) -> str:
        """Run a docker CLI command; its stdout, or LauncherError with its stderr."""
        try:
            result = self._run(["docker", *args], capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as err:
            self.last_error = f"docker {args[0]}: {err}"
            raise LauncherError(self.last_error) from None
        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip().splitlines()
            message = f"docker {args[0]}: {detail[-1] if detail else f'exit code {result.returncode}'}"
            # A container that is already gone is an answer, not a Docker problem.
            if "No such" not in message:
                self.last_error = message
            raise LauncherError(message)
        self.last_error = ""
        return result.stdout

    def spawn(self, *args, stdout=subprocess.DEVNULL):
        """Start a docker CLI command without waiting for it."""
        return self._popen(["docker", *args], stdout=stdout, stderr=subprocess.STDOUT, text=True)

    def check(self) -> bool:
        """Is Docker reachable? Logs the answer; the web UI shows last_error."""
        try:
            self.server_version = self.docker("version", "--format", "{{.Server.Version}}").strip()
        except LauncherError as err:
            log(f"runner containers: Docker is not reachable: {err}")
            return False
        log(f"runner containers: Docker {self.server_version}, image {self.config.runner_image}")
        return True

    # --- runners ----------------------------------------------------------

    def _host_work(self, slot) -> str:
        return os.path.join(self.config.work_dir, f"slot-{slot.index}")

    def work_folder(self, slot) -> str:
        if self.config.job_docker == "host":
            # The job's `docker run -v "$PWD:..."` is resolved on the host: the
            # work directory is a host directory at the same path.
            return self._host_work(slot)
        # Inside the runner container only: removed with it.
        return f"{self.config.runner_dir}/_work"

    def prepare(self, slot) -> None:
        if self.config.job_docker == "host":
            # Created here, as uid 1001, so the bind mount does not create it
            # as root on the host. Needs WORK_DIR mounted at the same path.
            clear_dir(self._host_work(slot))
        if self.config.runner_image_pull == "always":
            self._pull(slot)

    def _pull(self, slot) -> None:
        """Get the newest image of RUNNER_IMAGE's tag. Before the runner is
        registered, so a slow download does not use up its IDLE_TIMEOUT. Not
        `docker run --pull always`: that fails when the registry is down,
        although the image of the last job is still here."""
        try:
            self.docker("pull", "--quiet", self.config.runner_image, timeout=RUN_TIMEOUT)
        except LauncherError as err:
            log(f"{slot.repo}: could not pull {self.config.runner_image}, using the local one: {err}", slot=slot.index)

    def run_args(self, slot, jit_config: str) -> list:
        """The `docker run` arguments for one runner (without the leading 'docker')."""
        config = self.config
        # The image sets ACTIONS_RUNNER_PRINT_LOG_TO_STDOUT=1 (runner_env above),
        # and an image's variable cannot be removed with docker run, only
        # overwritten: empty is off however the runner reads it.
        trace = "1" if config.runner_trace else ""
        args = [
            "run",
            "-d",
            "--name",
            slot.name,
            "--label",
            f"{LABEL}={config.name_prefix}",
            "--label",
            f"{LABEL.rsplit('.', 1)[0]}.repo={slot.repo}",
            # Docker's init reaps what job steps leave behind, as tini does in
            # the dispatcher's container; the image's own entrypoint is the
            # dispatcher, so the runner's run.sh is named instead.
            "--init",
            "--entrypoint",
            f"{config.runner_dir}/run.sh",
            "--workdir",
            config.runner_dir,
            "--network",
            config.job_network,
            # Its output is read back with `docker logs`, whatever the
            # daemon's default log driver is.
            "--log-driver",
            "json-file",
            "--log-opt",
            "max-size=10m",
            "--env",
            f"ACTIONS_RUNNER_PRINT_LOG_TO_STDOUT={trace}",
            "--env",
            "ACTIONS_RUNNER_RETURN_VERSION_DEPRECATED_EXIT_CODE=1",
        ]
        if os.environ.get("TZ"):
            args += ["--env", f"TZ={os.environ['TZ']}"]
        if config.job_cpus:
            args += ["--cpus", config.job_cpus]
        if config.job_memory:
            args += ["--memory", config.job_memory]
        if config.job_toolcache_volume:
            args += ["--volume", f"{config.job_toolcache_volume}:{TOOLCACHE}"]
        if config.job_docker == "host":
            work = self._host_work(slot)
            args += [
                "--volume",
                f"{config.job_docker_socket}:/var/run/docker.sock",
                "--group-add",
                config.job_docker_gid,
                "--volume",
                f"{work}:{work}",
            ]
        return [*args, config.runner_image, "--jitconfig", jit_config]

    def start(self, slot, jit_config: str):
        self.docker(*self.run_args(slot, jit_config), timeout=RUN_TIMEOUT)
        return ContainerRun(self, slot.name)

    def cleanup(self, slot) -> None:
        if slot.name:
            try:
                self.docker("rm", "-f", "-v", slot.name)
            except LauncherError as err:
                if "No such" not in str(err):
                    log(f"{slot.repo}: could not remove container {slot.name}: {err}", slot=slot.index)
        if self.config.job_docker == "host":
            clear_dir(self._host_work(slot))

    def startup(self) -> None:
        """Say whether Docker answers, and remove what an earlier run left behind."""
        if self.check():
            self.remove_orphans()

    def remove_orphans(self) -> None:
        """Runner containers of this RUNNER_NAME_PREFIX left by a crash or kill -9."""
        try:
            found = self.docker("ps", "-aq", "--filter", f"label={LABEL}={self.config.name_prefix}").split()
            if found:
                self.docker("rm", "-f", "-v", *found)
                log(f"removed {len(found)} runner containers left from an earlier run")
        except LauncherError as err:
            log(f"could not look for leftover runner containers: {err}")


def make_launcher(config):
    if config.runner_isolation == "container":
        return ContainerLauncher(config)
    return ProcessLauncher(config)
