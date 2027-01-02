"""The shapes of the web UI's JSON API, as TypedDicts.

This module is the single source of truth: scripts/webui_types.py turns it
into web/src/api.gen.ts for the frontend, and tests/test_webui_schema.py
checks that the real answers of state.py and checks.py fit it. Change a shape
here, run `python3 scripts/webui_types.py`, and commit both files.

Times are Unix seconds. Every TypedDict and Literal alias named in EXPORTS becomes a
TypeScript type of the same name; a docstring becomes its JSDoc comment.
Classes with total=False have optional keys.
"""

from typing import Literal, TypedDict

Level = Literal["error", "warning", "info", "ok"]
SlotState = Literal["registering", "waiting", "running"]
LogSource = Literal["dispatcher", "runner"]


class Slot(TypedDict):
    """A runner that exists now: registering, waiting for its job, or running it."""

    index: int
    repo: str
    runner: str
    state: SlotState
    started_at: float
    job_started_at: float | None
    job: str
    queued_at: str


class HistoryEntry(TypedDict):
    """A finished runner. outcome is idle, stopped, error, finished, or the job's
    result as the runner printed it (succeeded, failed, canceled, ...)."""

    index: int
    repo: str
    runner: str
    state: SlotState
    started_at: float
    job_started_at: float | None
    job: str
    queued_at: str
    finished_at: float
    outcome: str


class RepoError(TypedDict):
    at: float
    message: str


class Repo(TypedDict):
    """A served repo; settings_from is the config file pattern that matched it."""

    name: str
    queued: int
    active: int
    labels: list[str]
    max_concurrent: int | None
    settings_from: str | None
    jobs_started: float
    jobs_finished: float
    runners_idle: float
    runner_errors: float
    error: RepoError | None


class MismatchedJob(TypedDict):
    """A queued job not taken because of its labels."""

    repo: str
    run: str
    job: str
    labels: list[str]
    reason: str


class Disk(TypedDict):
    label: str
    path: str
    total: int
    free: int


class Memory(TypedDict, total=False):
    """The host's memory; container_* only when the container has a cgroup limit."""

    total: int | None
    available: int | None
    container_limit: int | None
    container_used: int | None


class Host(TypedDict):
    hostname: str
    cpus: int | None
    load: list[float] | None
    memory: Memory
    disks: list[Disk]


class SlotSummary(TypedDict):
    max: int
    busy: int
    free: int
    items: list[Slot]


class Heartbeat(TypedDict):
    at: float
    ok: bool
    error: str


class Totals(TypedDict):
    runners_started: float
    jobs_started: float
    jobs_finished: float
    runners_idle: float
    runner_errors: float


class RateLimit(TypedDict, total=False):
    """From the X-RateLimit-* headers of the last API answer; reset is Unix time."""

    limit: int
    remaining: int
    reset: int


class GitHubInfo(TypedDict):
    """requests and errors count API answers by HTTP status ("304" = cached) or "network"."""

    auth: Literal["token", "app"]
    rate_limit: RateLimit | None
    token_expiration: str | None
    requests: dict[str, float]
    errors: dict[str, float]


class Status(TypedDict):
    """GET api/status."""

    version: str
    mode: Literal["poll", "scaleset"]
    isolation: Literal["process", "container"]
    now: float
    started_at: float
    name_prefix: str
    labels: list[str]
    poll_interval: int
    idle_timeout: int
    slots: SlotSummary
    queued_total: int
    draining: bool
    last_full_scan_at: float | None
    last_round_at: float
    heartbeat: Heartbeat | None
    totals: Totals
    github: GitHubInfo
    repos: list[Repo]
    skipped_public: list[str]
    mismatched: list[MismatchedJob]
    host: Host


class Check(TypedDict):
    """One entry of GET api/checks, most severe first."""

    id: str
    level: Level
    title: str
    detail: str
    hint: str


class Setting(TypedDict):
    name: str
    value: str | int | bool
    source: Literal["env", "default"]


class RepoSettingView(TypedDict):
    pattern: str
    labels: list[str] | None
    max_concurrent: int | None


class ConfigView(TypedDict):
    """GET api/config: the effective settings, secrets hidden."""

    settings: list[Setting]
    runner_labels: list[str]
    repo_settings: list[RepoSettingView]


class LogLine(TypedDict):
    seq: int
    time: float
    source: LogSource
    text: str
    fields: dict[str, str]


class LogPage(TypedDict):
    """GET api/logs; api/logs/stream sends one LogLine per event."""

    lines: list[LogLine]
    last_seq: int


# Names of the types in api.gen.ts, in this order.
EXPORTS = (
    "Level",
    "SlotState",
    "LogSource",
    "Slot",
    "HistoryEntry",
    "RepoError",
    "Repo",
    "MismatchedJob",
    "Disk",
    "Memory",
    "Host",
    "SlotSummary",
    "Heartbeat",
    "Totals",
    "RateLimit",
    "GitHubInfo",
    "Status",
    "Check",
    "Setting",
    "RepoSettingView",
    "ConfigView",
    "LogLine",
    "LogPage",
)
