"""Find queued jobs in many repos and run one just-in-time runner per job.

A personal GitHub account has no organisation-level runners: a runner belongs
to exactly one repo. The dispatcher fakes a shared pool. It polls every repo
for queued jobs that this host can take, registers a just-in-time (JIT) runner
for the repo with the oldest one and runs it in a free slot. A JIT runner
takes exactly one job and is then removed by GitHub. At most MAX_CONCURRENT
runners exist at any time, across all repos; the other jobs wait in GitHub's
queue (up to 24 h) until a slot is free.

Polling instead of webhooks: the host needs no inbound port. Unchanged answers
come back as 304 thanks to ETags, and GitHub does not count those against the
rate limit.
"""

import calendar
import collections
import fnmatch
import http.client
import os
import queue
import re
import signal
import subprocess
import threading
import time
import urllib.error
import urllib.request

from .config import Config
from .github import AppAuth, GitHub, GitHubError, TokenAuth, parse_expiration
from .launcher import (  # noqa: F401 - clear_dir, prepare_runner_copy, runner_env: re-exported
    clear_dir,
    make_launcher,
    prepare_runner_copy,
    runner_env,
)
from .log import log, passthrough
from .metrics import Metrics

HEARTBEAT_EVERY = 60
RUNNER_NAME_MAX = 64  # GitHub allows no more characters
# A scan that takes longer counts the repos that have not answered as failed.
SCAN_TIMEOUT = 120
# The main loop must finish a round at least this often (or 10 POLL_INTERVALs,
# if longer); otherwise the watchdog ends the process so Docker restarts it.
STALL_AFTER = 600
# Seconds a runner gets to end by itself before it is killed. While
# solo-runner stops, less: Docker kills the container after stop_grace_period
# (30 s in compose.yaml), and the runner must be unregistered before that.
END_TIMEOUT = 30
END_TIMEOUT_STOPPING = 15
# What run.sh prints when a job ends ("Job build completed with result: Succeeded").
_JOB_RESULT = re.compile(r"Job (.+?) completed with result: (\w+)")
# Finished runners the web UI lists, and recent runner errors it shows.
HISTORY_SIZE = 100
ERRORS_KEPT = 20
# After a runner failed, its repo waits this long for the next one; doubled with
# every further failure in a row, up to the maximum.
RETRY_FIRST = 30
RETRY_MAX = 900
# Runner.Listener's exit code when GitHub refuses it for its age
# (ACTIONS_RUNNER_RETURN_VERSION_DEPRECATED_EXIT_CODE, see launcher.py).
VERSION_DEPRECATED = 7


def job_matches(job_labels, config: Config, repo: str = None) -> bool:
    """True if every label the job asks for is one this runner has, and the job
    asks for all of the extra labels (so with LABELS set, plain `self-hosted`
    jobs are left to other runners). `runs-on: solo` alone is enough when
    LABELS=solo: GitHub hands a job to any runner that has all its labels.
    The extra labels are the repo's own from the config file, if it has any."""
    asked = {label.lower() for label in job_labels}
    ours = {label.lower() for label in config.runner_labels_for(repo)}
    wanted = {label.lower() for label in config.labels_for(repo)}
    return bool(asked) and asked <= ours and wanted <= asked


def label_mismatch(job_labels, config: Config, repo: str = None) -> str:
    """Why a job that looks meant for this host does not match, or "" if it is
    someone else's job. A job counts as meant for this host when it asks for at
    least one of the runner's labels (`self-hosted`, `linux`, an extra label):
    GitHub-hosted jobs (`ubuntu-latest`) share none and are not mentioned."""
    asked = {label.lower() for label in job_labels}
    ours = {label.lower() for label in config.runner_labels_for(repo)}
    wanted = {label.lower() for label in config.labels_for(repo)}
    if not asked & ours:
        return ""
    reasons = []
    if asked - ours:
        reasons.append(f"this host lacks {','.join(sorted(asked - ours))}")
    if wanted - asked:
        reasons.append(f"the job does not ask for {','.join(sorted(wanted - asked))} (LABELS or the config file)")
    return "; ".join(reasons)


def pick_jobs(jobs, idle_per_repo: dict, free: int, room_per_repo: dict = None) -> list:
    """The oldest jobs to start runners for, at most `free`.

    A runner that has been started but has not been handed a job yet will take
    one of its repo's queued jobs, so that many jobs per repo are skipped.
    room_per_repo holds how many more runners a repo with its own
    max_concurrent may get; the jobs of a repo at its limit wait, and younger
    jobs of other repos go first.
    """
    skipped = dict(idle_per_repo)
    room = dict(room_per_repo or {})
    picked = []
    for job in sorted(jobs, key=lambda j: (j["created_at"], j["id"])):
        repo = job["repo"]
        if skipped.get(repo, 0) > 0:
            skipped[repo] -= 1
            continue
        if len(picked) >= free:
            break
        if repo in room:
            if room[repo] <= 0:
                continue
            room[repo] -= 1
        picked.append(job)
    return picked


def filter_repos(repos, config: Config, public=None) -> list:
    """(full_name, private, archived) -> names solo-runner may serve.

    Public repos refused for lack of ALLOW_PUBLIC_REPOS are added to the
    public list if one is given, so the caller decides when to warn.
    """
    result = []
    for name, private, archived in repos:
        if archived:
            continue
        # GitHub names ignore case, so a pattern in another case must exclude too.
        lower = name.lower()
        if any(
            fnmatch.fnmatchcase(lower, pattern) or fnmatch.fnmatchcase(lower.split("/", 1)[1], pattern)
            for pattern in (pattern.lower() for pattern in config.repo_exclude)
        ):
            continue
        if not private and not config.allow_public_repos:
            if public is not None:
                public.append(name)
            continue
        result.append(name)
    return sorted(set(result))


def describe(err: BaseException) -> str:
    """An error for the log; the type is named when the message alone says little."""
    if isinstance(err, (GitHubError, OSError)):
        return str(err) or type(err).__name__
    return f"{type(err).__name__}: {err}"


def is_gone(err: GitHubError) -> bool:
    """True if an answer means the repo is not ours to serve (any more): deleted,
    or taken from the token. Rate limits are a 403 too, but say nothing about the repo."""
    return err.status == 404 or (err.status == 403 and "rate limit" not in str(err).lower())


def queued_seconds(created_at: str, now: float) -> float | None:
    """Seconds since GitHub's created_at ("2026-11-17T10:00:00Z"), None if unreadable."""
    try:
        created = calendar.timegm(time.strptime(created_at, "%Y-%m-%dT%H:%M:%SZ"))
    except (TypeError, ValueError):
        return None
    return max(0.0, now - created)


def runner_name(prefix: str, repo: str, started: int, index: int) -> str:
    """<prefix>-<repo>-<time>-<slot>, at most the 64 characters GitHub allows.

    Only the repo is shortened: time and slot make the name unique, and GitHub
    refuses a second runner with the same name (so does Docker, for its container).
    """
    tail = f"-{started}-{index}"
    return f"{prefix}-{repo.split('/', 1)[1]}"[: RUNNER_NAME_MAX - len(tail)] + tail


def is_own_runner(name: str, prefix: str, repo: str) -> bool:
    """True if this host named the runner. Comparing the prefix alone is not
    enough: `solo-runner` also starts the names of a host called `solo-runner-2`."""
    match = re.fullmatch(r".+-(\d{10,})-(\d+)", name)
    return bool(match) and name == runner_name(prefix, repo, int(match.group(1)), int(match.group(2)))


class Slot:
    """One running (or starting) JIT runner."""

    def __init__(self, index: int, repo: str, queued_at: str = ""):
        self.index = index
        self.repo = repo
        self.queued_at = queued_at  # created_at of the job that made us start it, if known
        self.name = ""
        self.runner_id = None
        self.got_job = threading.Event()
        self.process = None
        self.thread = None
        self.started_at = time.time()
        self.job_started_at = None
        self.job = ""  # name from "Running job: <name>"
        self.result = ""  # from "Job <name> completed with result: <result>"
        self.outcome = ""  # idle, stopped or error; else the job's result

    def info(self) -> dict:
        """What the web UI shows about this slot."""
        if self.got_job.is_set():
            state = "running"
        elif self.runner_id is not None:
            state = "waiting"
        else:
            state = "registering"
        return {
            "index": self.index,
            "repo": self.repo,
            "runner": self.name,
            "state": state,
            "started_at": self.started_at,
            "job_started_at": self.job_started_at,
            "job": self.job,
            "queued_at": self.queued_at,
        }

    def watch(self, line: str) -> bool:
        """Note what a line of runner output says; True when it marks the job's start."""
        if "Running job:" in line and not self.got_job.is_set():
            self.job = line.split("Running job:", 1)[1].strip()
            self.job_started_at = time.time()
            self.got_job.set()
            return True
        match = _JOB_RESULT.search(line)
        if match:
            self.result = match.group(2).lower()
        return False


class Dispatcher:
    def __init__(self, config: Config, github: GitHub = None, metrics: Metrics = None, launcher=None):
        self.config = config
        # A process in this container, or a container of its own (launcher.py).
        self.launcher = launcher or make_launcher(config)
        self.metrics = metrics or Metrics()
        self.metrics.collect = self._gauges
        if github is None:
            auth = (
                AppAuth(config.app_id, config.app_private_key, config.app_installation_id)
                if config.app_id
                else TokenAuth(config.token)
            )
            github = GitHub(auth, config.api_url, metrics=self.metrics)
        self.github = github
        self.repos = []
        self._public_skipped = set()
        self._next_discovery = 0.0
        self._slots = {}
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        # SIGUSR1: no new runners, running jobs finish (before an update).
        self._draining = threading.Event()
        self._drained_logged = False
        # Set when a slot frees up, so the next job starts without waiting
        # for the rest of POLL_INTERVAL.
        self._wake = threading.Event()
        self._last_beat = 0.0
        self._failures = {}  # repo -> (failed runners in a row, no new one before this monotonic time)
        self._queued = {}  # repo -> matching queued jobs in the last scan
        self._mismatch_logged = set()  # ids of queued jobs already logged as not matching
        self.scan_timeout = SCAN_TIMEOUT
        self.stall_after = max(STALL_AFTER, 10 * config.poll_interval)
        self._last_round = time.monotonic()  # end of the main loop's last round
        self._exit = os._exit  # replaced in tests
        self._stall_logged = False
        # For the web UI: what happened, not only what is happening now.
        self.started_at = time.time()
        self.history = collections.deque(maxlen=HISTORY_SIZE)  # finished slots, newest last
        self.runner_errors = collections.deque(maxlen=ERRORS_KEPT)  # (time, repo, message)
        self.repo_errors = {}  # repo -> (time, message) of its last failed scan, until it answers again
        self.mismatched = []  # queued jobs not taken because of their labels, from the last scan
        self.heartbeat_state = {}  # at, ok, error of the last heartbeat

    # --- repos ------------------------------------------------------------

    def refresh_repos(self, force: bool = False) -> None:
        if not force and time.monotonic() < self._next_discovery:
            return
        incomplete = False
        if self.config.repos:
            found = []
            served = {repo.lower(): repo for repo in self.repos}
            for name in self.config.repos:
                try:
                    info = self.github.repo(name)
                except GitHubError as err:
                    incomplete = True
                    if name.lower() in served and not is_gone(err):
                        # A 502 says nothing about the repo. Dropping it would
                        # leave its jobs waiting until the next discovery, and
                        # in scale set mode delete its scale set.
                        log(f"{name}: cannot read repo, still served: {err}")
                        found.append((served[name.lower()], True, False))
                        continue
                    log(f"{name}: cannot read repo, skipped: {err}")
                    continue
                found.append((info["full_name"], bool(info.get("private")), bool(info.get("archived"))))
        else:
            found = self.github.accessible_repos()
        public = []
        repos = filter_repos(found, self.config, public=public)
        self._log_public_skipped(set(public))
        if repos != self.repos:
            log(f"serving {len(repos)} repos", repos=" ".join(repos))
            for entry in self.config.repo_settings:
                if not any(entry.matches(repo) for repo in repos):
                    log(f"{self.config.config_file}: '{entry.pattern}' matches no served repo")
        self.repos = repos
        # After a failed answer, ask again soon.
        interval = self.config.poll_interval if incomplete else self.config.discovery_interval
        self._next_discovery = time.monotonic() + interval

    def rediscover(self) -> None:
        """refresh_repos() for the main loop: a failure keeps the repos known so far."""
        try:
            self.refresh_repos()
        except (GitHubError, OSError) as err:
            log(f"cannot list repos, keeping the {len(self.repos)} known ones: {describe(err)}")
            self._next_discovery = time.monotonic() + self.config.poll_interval

    def _log_public_skipped(self, public: set) -> None:
        # A fine-grained token can always read every public repo, whatever
        # repos it was granted, so with REPOS=auto the same public repos come
        # back on every discovery. Warn about a repo only when it first shows
        # up, and sum up only when the set changes.
        if public == self._public_skipped:
            return
        for name in sorted(public - self._public_skipped):
            log(
                f"{name}: public repo skipped (a pull request from a fork could run code on this host;"
                " see ALLOW_PUBLIC_REPOS)"
            )
        log(f"skipped {len(public)} public repos", repos=" ".join(sorted(public)))
        self._public_skipped = public

    # --- heartbeat --------------------------------------------------------

    def heartbeat(self) -> None:
        """GET HEARTBEAT_URL at most once a minute; a failed ping is only logged."""
        if not self.config.heartbeat_url or time.monotonic() - self._last_beat < HEARTBEAT_EVERY:
            return
        self._last_beat = time.monotonic()
        try:
            req = urllib.request.Request(self.config.heartbeat_url, headers={"User-Agent": "solo-runner"})
            with urllib.request.urlopen(req, timeout=10):
                pass
            self.heartbeat_state = {"at": time.time(), "ok": True, "error": ""}
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as err:
            # Whatever the monitoring service answers, the round goes on: this
            # runs before the round's jobs are started.
            log(f"heartbeat failed: {err}")
            self.heartbeat_state = {"at": time.time(), "ok": False, "error": str(err)}

    # --- scanning ---------------------------------------------------------

    def _scan(self, repo):
        try:
            return [dict(job, repo=repo) for job in self.github.queued_jobs(repo)]
        except Exception as err:  # noqa: BLE001 - one odd answer must not end the scan of all repos
            return err

    def _scan_all(self, repos) -> dict:
        """repo -> jobs or exception, for the repos that answered within scan_timeout.

        Daemon threads, not `with ThreadPoolExecutor`: that waits for every
        worker, so a single request that never returns (urllib has no timeout
        for the DNS lookup, and a server can trickle bytes past the read
        timeout) stopped the whole dispatcher, silently, for good.
        """
        todo = queue.SimpleQueue()
        for repo in repos:
            todo.put(repo)
        results, lock, done = {}, threading.Lock(), threading.Event()

        def work():
            while True:
                try:
                    repo = todo.get_nowait()
                except queue.Empty:
                    return
                found = self._scan(repo)
                with lock:
                    results[repo] = found
                    if len(results) == len(repos):
                        done.set()

        for _ in range(min(len(repos), 16)):
            threading.Thread(target=work, name="scan", daemon=True).start()
        done.wait(self.scan_timeout)
        with lock:
            return dict(results)

    def scan(self):
        """(matching queued jobs of all repos, True if every repo answered)."""
        jobs, ok = [], True
        if not self.repos:
            return jobs, ok
        mismatched = []
        results = self._scan_all(self.repos)
        for repo in self.repos:
            found = results.get(repo)
            if found is None:
                log(f"{repo}: no answer within {self.scan_timeout}s")
                self.repo_errors[repo] = (time.time(), f"no answer within {self.scan_timeout}s")
                ok = False
                continue
            if isinstance(found, Exception):
                log(f"{repo}: {describe(found)}")
                self.repo_errors[repo] = (time.time(), describe(found))
                ok = False
                continue
            self.repo_errors.pop(repo, None)
            for job in found:
                if job_matches(job["labels"], self.config, repo):
                    jobs.append(job)
                else:
                    mismatched.append(job)
        self._log_mismatched(mismatched, complete=ok)
        queued = {}
        for job in jobs:
            queued[job["repo"]] = queued.get(job["repo"], 0) + 1
        self._queued = queued
        if ok:
            self.metrics.set("solo_runner_last_scan_timestamp_seconds", time.time())
        return jobs, ok

    def _log_mismatched(self, jobs, complete: bool) -> None:
        # Without this, a job whose runs-on does not fit stays "Queued" in
        # GitHub while solo-runner logs nothing at all. Each job is named once,
        # not on every scan.
        seen, current = set(), []
        for job in jobs:
            reason = label_mismatch(job["labels"], self.config, job["repo"])
            if not reason:
                continue
            seen.add(job["id"])
            current.append(
                {
                    "repo": job["repo"],
                    "run": job.get("run_name", ""),
                    "job": job.get("name", ""),
                    "labels": list(job["labels"]),
                    "reason": reason,
                }
            )
            if job["id"] in self._mismatch_logged:
                continue
            log(
                f"{job['repo']}: queued job '{job['run_name']} / {job['name']}' not taken:"
                f" it asks for {','.join(job['labels'])}, {reason}"
            )
        # Forget jobs that are no longer queued; keep all after a partial scan,
        # so a repo that did not answer is not logged again.
        self._mismatch_logged = seen if complete else self._mismatch_logged | seen
        if complete:
            self.mismatched = current
        else:
            answered = {job["repo"] for job in current}
            self.mismatched = [job for job in self.mismatched if job["repo"] not in answered] + current

    # --- slots ------------------------------------------------------------

    def _free_index(self) -> int:
        index = 0
        while index in self._slots:
            index += 1
        return index

    def active(self) -> int:
        with self._lock:
            return len(self._slots)

    def active_per_repo(self) -> dict:
        with self._lock:
            counts = {}
            for slot in self._slots.values():
                counts[slot.repo] = counts.get(slot.repo, 0) + 1
            return counts

    def room_per_repo(self) -> dict:
        """Free runners for each served repo that has its own max_concurrent."""
        active = self.active_per_repo()
        room = {}
        for repo in self.repos:
            limit = self.config.max_concurrent_for(repo)
            if limit is not None:
                room[repo] = limit - active.get(repo, 0)
        return room

    def idle_per_repo(self) -> dict:
        with self._lock:
            counts = {}
            for slot in self._slots.values():
                if not slot.got_job.is_set():
                    counts[slot.repo] = counts.get(slot.repo, 0) + 1
            return counts

    def start(self, job) -> Slot:
        with self._lock:
            slot = Slot(self._free_index(), job["repo"], job.get("created_at", ""))
            self._slots[slot.index] = slot
        slot.thread = threading.Thread(target=self._run_slot, args=(slot,), name=f"slot-{slot.index}", daemon=True)
        slot.thread.start()
        return slot

    def _run_slot(self, slot: Slot) -> None:
        try:
            self.run_runner(slot)
        except Exception as err:  # noqa: BLE001 - a slot must always be freed
            self.metrics.inc("solo_runner_runner_errors_total", repo=slot.repo)
            log(f"{slot.repo}: runner {slot.name or '(not registered)'} failed: {err}", slot=slot.index)
            slot.outcome = "error"
            self.runner_errors.append((time.time(), slot.repo, describe(err)))
        finally:
            self._note_result(slot)
            with self._lock:
                self._slots.pop(slot.index, None)
            self.history.append(
                dict(slot.info(), finished_at=time.time(), outcome=slot.outcome or slot.result or "finished")
            )
            self._wake.set()

    def _note_result(self, slot: Slot) -> None:
        """Count failed runners in a row per repo; a job that started resets it.

        A freed slot wakes the main loop at once, so without a pause a missing
        permission or an outdated runner was retried without end, several
        times a minute, each time with requests that count against the rate limit.
        """
        with self._lock:
            if slot.got_job.is_set():
                self._failures.pop(slot.repo, None)
                return
            if slot.outcome != "error":
                return
            count = self._failures.get(slot.repo, (0, 0.0))[0] + 1
            wait = min(RETRY_FIRST * 2 ** min(count - 1, 10), RETRY_MAX)
            self._failures[slot.repo] = (count, time.monotonic() + wait)
        log(f"{slot.repo}: {count} failed runners in a row, next try in {wait}s at the earliest")

    def held_back(self, repo: str) -> bool:
        """True while repo gets no runner because its last one failed."""
        with self._lock:
            return time.monotonic() < self._failures.get(repo, (0, 0.0))[1]

    def register_runner(self, slot: Slot, work: str) -> dict:
        """A JIT config for slot: {"runner": {"id": ...}, "encoded_jit_config": ...}."""
        return self.github.jit_config(slot.repo, slot.name, self.config.runner_labels_for(slot.repo), work)

    def unregister_runner(self, slot: Slot) -> None:
        self.github.delete_runner(slot.repo, slot.runner_id)

    def run_runner(self, slot: Slot) -> None:
        config = self.config
        launcher = self.launcher
        try:
            launcher.prepare(slot)
            slot.name = runner_name(config.name_prefix, slot.repo, int(time.time()), slot.index)
            jit = self.register_runner(slot, launcher.work_folder(slot))
            slot.runner_id = jit["runner"]["id"]
            self.metrics.inc("solo_runner_runners_started_total", repo=slot.repo)
            slot.process = launcher.start(slot, jit["encoded_jit_config"])
            log(f"{slot.repo}: started runner {slot.name}", slot=slot.index)

            def pump():
                for line in slot.process.stdout:
                    passthrough(line, slot=slot.index)
                    if slot.watch(line):
                        self.metrics.inc("solo_runner_jobs_started_total", repo=slot.repo)

            reader = threading.Thread(target=pump, daemon=True)
            reader.start()

            deadline = time.monotonic() + config.idle_timeout
            release_tried = False
            while slot.process.poll() is None:
                if not slot.got_job.is_set() and time.monotonic() > deadline:
                    log(
                        f"{slot.repo}: no job after {config.idle_timeout}s, stopping runner {slot.name}",
                        slot=slot.index,
                    )
                    self.metrics.inc("solo_runner_runners_idle_total", repo=slot.repo)
                    slot.outcome = "idle"
                    slot.process.terminate()
                    break
                if self._draining.is_set() and not slot.got_job.is_set() and not release_tried:
                    release_tried = True
                    if self._release_idle(slot):
                        slot.outcome = "stopped"
                        slot.process.terminate()
                        break
                if self._stopping.wait(1):
                    slot.outcome = "stopped"
                    slot.process.terminate()
                    break
            try:
                slot.process.wait(timeout=END_TIMEOUT_STOPPING if self._stopping.is_set() else END_TIMEOUT)
            except subprocess.TimeoutExpired:
                slot.process.kill()
                slot.process.wait()
            reader.join(timeout=5)
            if slot.got_job.is_set():
                self.metrics.inc("solo_runner_job_results_total", repo=slot.repo, result=slot.result or "unknown")
                self.metrics.observe("solo_runner_job_duration_seconds", time.time() - slot.job_started_at)
                self.metrics.inc("solo_runner_jobs_finished_total", repo=slot.repo)
            elif not slot.outcome:
                code = slot.process.poll()
                if code == VERSION_DEPRECATED:
                    raise RuntimeError("GitHub refuses this runner version as too old; update the image")
                raise RuntimeError(f"it ended (exit code {code}) without taking a job")
        finally:
            # A runner that ran its job is gone already; one that never got a
            # job would stay listed as offline until GitHub removes it a day later.
            if slot.runner_id is not None:
                try:
                    self.unregister_runner(slot)
                except (GitHubError, OSError) as err:
                    log(f"{slot.repo}: could not remove runner {slot.name}: {err}", slot=slot.index)
            launcher.cleanup(slot)
            if slot.runner_id is not None:
                log(f"{slot.repo}: runner {slot.name} finished", slot=slot.index)

    def _release_idle(self, slot: Slot) -> bool:
        """Unregister a runner without a job, so it can be stopped. False if GitHub
        refuses, as it does for a runner it has just given a job: that job then
        runs to its end, and a runner that really is idle ends after IDLE_TIMEOUT."""
        try:
            self.unregister_runner(slot)
        except (GitHubError, OSError) as err:
            log(f"{slot.repo}: draining, but runner {slot.name} stays: {describe(err)}", slot=slot.index)
            return False
        log(f"{slot.repo}: draining, stopping idle runner {slot.name}", slot=slot.index)
        return True

    # --- metrics ----------------------------------------------------------

    def _gauges(self):
        """Gauges read at scrape time: (name, labels, value)."""
        busy = self.active()
        result = [
            ("solo_runner_slots_max", {}, self.config.max_concurrent),
            ("solo_runner_slots_busy", {}, busy),
            ("solo_runner_slots_free", {}, max(0, self.config.max_concurrent - busy)),
            ("solo_runner_repos_served", {}, len(self.repos)),
            ("solo_runner_draining", {}, int(self.draining())),
        ]
        expires = parse_expiration(getattr(self.github, "token_expiration", ""))
        if expires is not None:
            result.append(("solo_runner_token_expiration_timestamp_seconds", {}, expires))
        queued = self._queued
        result.extend(("solo_runner_jobs_queued", {"repo": repo}, queued.get(repo, 0)) for repo in self.repos)
        return result

    # --- web UI -----------------------------------------------------------

    def slots(self) -> list:
        """The slots in use now, as dicts (Slot.info), by index."""
        with self._lock:
            slots = sorted(self._slots.values(), key=lambda slot: slot.index)
        return [slot.info() for slot in slots]

    def queued(self) -> dict:
        """repo -> matching queued jobs (scale set mode: assigned jobs without a runner)."""
        return dict(self._queued)

    def last_round_at(self) -> float:
        """Unix time at which the main loop last finished a round."""
        return time.time() - (time.monotonic() - self._last_round)

    # --- cleanup ----------------------------------------------------------

    def remove_stale_runners(self) -> None:
        """Offline runners from an earlier run of this host (crash, kill -9)."""
        for repo in self.repos:
            try:
                for runner in self.github.runners(repo):
                    own = is_own_runner(runner.get("name", ""), self.config.name_prefix, repo)
                    if own and runner.get("status") == "offline":
                        self.github.delete_runner(repo, runner["id"])
                        log(f"{repo}: removed stale runner {runner['name']}")
            except (GitHubError, OSError) as err:
                log(f"{repo}: could not list runners: {describe(err)}")

    # --- main loop --------------------------------------------------------

    def on_signal(self, signum, _frame) -> None:
        # A signal handler runs on the main thread between two instructions,
        # maybe while that thread holds the lock of the log or of an Event.
        # Taking the same lock here would hang for good, so another thread does it.
        threading.Thread(target=self.stop, args=(signum,), name="stop", daemon=True).start()

    def on_drain_signal(self, _signum, _frame) -> None:
        # Not in the handler itself, for the same reason as in on_signal().
        threading.Thread(target=self.toggle_drain, name="drain", daemon=True).start()

    def draining(self) -> bool:
        return self._draining.is_set()

    def toggle_drain(self) -> None:
        """Start draining, or end it again."""
        if self._draining.is_set():
            self._draining.clear()
            log("draining ended, taking jobs again")
        else:
            self._drained_logged = False
            self._draining.set()
            log(f"draining: no new runners, waiting for {self.active()} to finish")
        self._wake.set()

    def note_drained(self) -> None:
        """Say once that nothing runs any more. Called by the main loop, which is
        also what starts runners, so none can start in between."""
        if self._draining.is_set() and not self._drained_logged and self.active() == 0:
            self._drained_logged = True
            # It does not exit: `restart: unless-stopped` would start the old image again.
            log("drained: no runner left, safe to stop or update")

    def stop(self, signum=None) -> None:
        """Ask the main loop and every slot to end; each slot stops its own runner."""
        if signum is not None:
            log(f"caught signal {signum}, stopping")
        self._stopping.set()
        self._wake.set()

    # --- watchdog ---------------------------------------------------------

    def check_stall(self) -> bool:
        """True (and the process ends) if the main loop has hung and no runner is busy."""
        stalled = time.monotonic() - self._last_round
        if stalled < self.stall_after or self._stopping.is_set():
            self._stall_logged = False
            return False
        busy = self.active()
        if busy:
            # Running jobs do not need the main loop; let them finish first.
            if not self._stall_logged:
                log(f"main loop has not finished a round for {int(stalled)}s; restarting once {busy} runners are done")
                self._stall_logged = True
            return False
        log(f"main loop has not finished a round for {int(stalled)}s; exiting so the container restarts")
        self._exit(1)
        return True

    def _watchdog(self) -> None:
        # Last line of defence against a hang nobody foresaw: compose.yaml's
        # `restart: unless-stopped` brings the container back.
        while not self._stopping.wait(30):
            self.check_stall()

    def tick(self) -> None:
        """One round: start runners for the oldest matching jobs while slots are free."""
        self.rediscover()
        # Also while all slots are busy: otherwise a long job would stop the
        # heartbeat's check of the token, and the queue and the time of the
        # last scan that the metrics and the web UI show would be out of date.
        jobs, ok = self.scan()
        if ok:
            self.heartbeat()
        free = self.config.max_concurrent - self.active()
        if free <= 0 or self._draining.is_set():
            return
        jobs = [job for job in jobs if not self.held_back(job["repo"])]
        picked = pick_jobs(jobs, self.idle_per_repo(), free, self.room_per_repo())
        now = time.time()
        for job in picked:
            waited = queued_seconds(job.get("created_at"), now)
            if waited is not None:
                self.metrics.observe("solo_runner_job_wait_seconds", waited)
            waiting = len(jobs) - len(picked)
            more = f", {waiting} more waiting" if waiting > 0 else ""
            log(f"{job['repo']}: next job '{job['run_name']} / {job['name']}' (queued {job['created_at']}{more})")
            self.start(job)

    def run(self) -> None:
        signal.signal(signal.SIGTERM, self.on_signal)
        signal.signal(signal.SIGINT, self.on_signal)
        signal.signal(signal.SIGUSR1, self.on_drain_signal)
        cfg = self.config
        log(
            f"solo-runner starting: max {cfg.max_concurrent} concurrent, labels {','.join(cfg.runner_labels)},"
            f" every {cfg.poll_interval}s, auth {self.github.auth.kind}"
        )
        if cfg.config_file:
            log(f"{cfg.config_file}: settings for {len(cfg.repo_settings)} repo entries")
        os.makedirs(cfg.work_dir, exist_ok=True)
        self.launcher.startup()
        while not self._stopping.is_set():
            self.note_drained()
            try:
                self.refresh_repos(force=True)
                break
            except Exception as err:  # noqa: BLE001 - an odd answer must not end the dispatcher
                log(f"cannot list repos: {describe(err)}; retrying in {cfg.poll_interval}s")
            self._last_round = time.monotonic()
            self._stopping.wait(cfg.poll_interval)
        threading.Thread(target=self._watchdog, name="watchdog", daemon=True).start()
        try:
            self.remove_stale_runners()
        except Exception as err:  # noqa: BLE001 - only housekeeping
            log(f"could not remove stale runners: {describe(err)}")
        while not self._stopping.is_set():
            self.note_drained()
            try:
                self.tick()
            except Exception as err:  # noqa: BLE001 - the loop must survive any single round
                log(f"error: {describe(err)}")
            self._last_round = time.monotonic()
            self._wake.wait(cfg.poll_interval)
            self._wake.clear()
        deadline = time.monotonic() + 30
        with self._lock:
            threads = [slot.thread for slot in self._slots.values() if slot.thread]
        for thread in threads:
            thread.join(timeout=max(0.0, deadline - time.monotonic()))
        log("stopped")
