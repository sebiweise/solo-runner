"""What the web UI's JSON API returns, read from a running dispatcher.

Every function here only reads: the web UI cannot change anything. The shapes
are declared in schema.py, which also generates the frontend's TypeScript
types (scripts/webui_types.py).
"""

import os
import shutil
import socket
import time

from .. import running_version
from .schema import ConfigView, HistoryEntry, Host, Repo, Status

SECRET = "set (hidden)"


def _sum(metrics, name: str) -> dict:
    """label value -> count of one counter with a single label (repo or status)."""
    result = {}
    for labels, value in metrics.series(name):
        key = next(iter(labels.values()), "")
        result[key] = result.get(key, 0) + value
    return result


def repos(dispatcher) -> list[Repo]:
    config = dispatcher.config
    queued = dispatcher.queued()
    active = dispatcher.active_per_repo()
    metrics = dispatcher.metrics
    started = _sum(metrics, "solo_runner_jobs_started_total")
    finished = _sum(metrics, "solo_runner_jobs_finished_total")
    idle = _sum(metrics, "solo_runner_runners_idle_total")
    errors = _sum(metrics, "solo_runner_runner_errors_total")
    scan_errors = dict(dispatcher.repo_errors)
    result = []
    for repo in dispatcher.repos:
        entry = config.settings_for(repo)
        failed = scan_errors.get(repo)
        result.append(
            {
                "name": repo,
                "queued": queued.get(repo, 0),
                "active": active.get(repo, 0),
                "labels": config.runner_labels_for(repo),
                "max_concurrent": config.max_concurrent_for(repo),
                "settings_from": entry.pattern if entry is not None else None,
                "jobs_started": started.get(repo, 0),
                "jobs_finished": finished.get(repo, 0),
                "runners_idle": idle.get(repo, 0),
                "runner_errors": errors.get(repo, 0),
                "error": {"at": failed[0], "message": failed[1]} if failed else None,
            }
        )
    return result


def _disks(config) -> list:
    """Free space where jobs write: the work directory and the tool cache (once per file system)."""
    paths = [
        ("Work directory", config.work_dir),
        ("Tool cache", os.environ.get("RUNNER_TOOL_CACHE", "/opt/hostedtoolcache")),
        ("Runner", config.runner_dir),
    ]
    result, seen = [], set()
    for label, path in paths:
        try:
            device = os.stat(path).st_dev
            usage = shutil.disk_usage(path)
        except OSError:
            continue
        if device in seen:
            continue
        seen.add(device)
        result.append({"label": label, "path": path, "total": usage.total, "free": usage.free})
    return result


def _read_int(path: str):
    try:
        with open(path, encoding="ascii") as handle:
            raw = handle.read().strip()
    except OSError:
        return None
    return int(raw) if raw.isdigit() else None


def _memory() -> dict:
    """The host's memory from /proc/meminfo, and the container's limit (cgroup v2) if it has one."""
    result = {}
    try:
        with open("/proc/meminfo", encoding="ascii") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                if key in ("MemTotal", "MemAvailable"):
                    result[key] = int(rest.split()[0]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    memory = {"total": result.get("MemTotal"), "available": result.get("MemAvailable")}
    # "max" (no limit) is not a number, so _read_int returns None for it.
    limit = _read_int("/sys/fs/cgroup/memory.max")
    if limit is not None:
        memory["container_limit"] = limit
        memory["container_used"] = _read_int("/sys/fs/cgroup/memory.current")
    return memory


def host(config) -> Host:
    try:
        load = list(os.getloadavg())
    except (AttributeError, OSError):  # not on every platform
        load = None
    return {
        "hostname": socket.gethostname(),
        "cpus": os.cpu_count(),
        "load": load,
        "memory": _memory(),
        "disks": _disks(config),
    }


def status(dispatcher) -> Status:
    config = dispatcher.config
    metrics = dispatcher.metrics
    slots = dispatcher.slots()
    queued = dispatcher.queued()
    github = dispatcher.github
    last_scan = next((value for _, value in metrics.series("solo_runner_last_scan_timestamp_seconds")), None)
    totals = {}
    for key, name in (
        ("runners_started", "solo_runner_runners_started_total"),
        ("jobs_started", "solo_runner_jobs_started_total"),
        ("jobs_finished", "solo_runner_jobs_finished_total"),
        ("runners_idle", "solo_runner_runners_idle_total"),
        ("runner_errors", "solo_runner_runner_errors_total"),
    ):
        totals[key] = sum(_sum(metrics, name).values())
    return {
        "version": running_version(),
        "mode": config.mode,
        "isolation": config.runner_isolation,
        "now": time.time(),
        "started_at": dispatcher.started_at,
        "name_prefix": config.name_prefix,
        "labels": config.runner_labels,
        "poll_interval": config.poll_interval,
        "idle_timeout": config.idle_timeout,
        "slots": {
            "max": config.max_concurrent,
            "busy": len(slots),
            "free": max(0, config.max_concurrent - len(slots)),
            "items": slots,
        },
        "queued_total": sum(queued.values()),
        "draining": dispatcher.draining(),
        "last_full_scan_at": last_scan,
        "last_round_at": dispatcher.last_round_at(),
        "heartbeat": dispatcher.heartbeat_state or None,
        "totals": totals,
        "github": {
            "auth": github.auth.kind,
            "rate_limit": getattr(github, "rate_limit", {}) or None,
            "token_expiration": getattr(github, "token_expiration", "") or None,
            "requests": _sum(metrics, "solo_runner_github_requests_total"),
            "errors": _sum(metrics, "solo_runner_github_errors_total"),
        },
        "repos": repos(dispatcher),
        "skipped_public": sorted(dispatcher._public_skipped),
        "mismatched": list(dispatcher.mismatched),
        "host": host(config),
    }


def history(dispatcher) -> list[HistoryEntry]:
    """Finished runners, newest first."""
    return list(reversed(dispatcher.history))


def _from(config, *names) -> str:
    return "env" if any(name in config.from_env for name in names) else "default"


def config_view(config) -> ConfigView:
    """The effective settings, secrets hidden, and where each one came from."""
    if config.app_id:
        credential = [
            ("GITHUB_APP_ID", config.app_id, _from(config, "GITHUB_APP_ID")),
            ("GITHUB_APP_PRIVATE_KEY", SECRET, _from(config, "GITHUB_APP_PRIVATE_KEY", "GITHUB_APP_PRIVATE_KEY_FILE")),
            (
                "GITHUB_APP_INSTALLATION_ID",
                config.app_installation_id or "(the only installation)",
                _from(config, "GITHUB_APP_INSTALLATION_ID"),
            ),
        ]
    else:
        names = ("GITHUB_TOKEN", "GITHUB_TOKEN_FILE", "ACCESS_TOKEN", "ACCESS_TOKEN_FILE")
        credential = [("GITHUB_TOKEN", SECRET, _from(config, *names))]

    def plain(name, value):
        return (name, value, _from(config, name))

    settings = credential + [
        plain("REPOS", " ".join(config.repos) or "auto"),
        plain("REPO_EXCLUDE", " ".join(config.repo_exclude)),
        plain("ALLOW_PUBLIC_REPOS", config.allow_public_repos),
        plain("LABELS", " ".join(config.labels)),
        plain("MAX_CONCURRENT", config.max_concurrent),
        plain("POLL_INTERVAL", config.poll_interval),
        plain("IDLE_TIMEOUT", config.idle_timeout),
        plain("DISCOVERY_INTERVAL", config.discovery_interval),
        plain("RUNNER_NAME_PREFIX", config.name_prefix),
        plain("MODE", config.mode),
        # Ping URLs usually hold a secret check id or token, so only whether it is set.
        ("HEARTBEAT_URL", SECRET if config.heartbeat_url else "", _from(config, "HEARTBEAT_URL")),
        plain("METRICS_PORT", config.metrics_port or ""),
        plain("METRICS_ADDR", config.metrics_addr),
        plain("WEBUI_PORT", config.webui_port),
        plain("WEBUI_ADDR", config.webui_addr),
        plain("WEBUI_HOSTS", " ".join(config.webui_hosts)),
        plain("WEBUI_LOG_LINES", config.webui_log_lines),
        plain("LOG_FORMAT", config.log_format),
        plain("RUNNER_TRACE", config.runner_trace),
        plain("WORK_DIR", config.work_dir),
        plain("RUNNER_DIR", config.runner_dir),
        plain("SLOTS_DIR", config.slots_dir),
        plain("GITHUB_API_URL", config.api_url),
        plain("CONFIG_FILE", config.config_file),
        plain("RUNNER_ISOLATION", config.runner_isolation),
    ]
    if config.runner_isolation == "container":
        settings += [
            plain("RUNNER_IMAGE", config.runner_image),
            plain("RUNNER_IMAGE_PULL", config.runner_image_pull),
            (
                "DOCKER_HOST",
                os.environ.get("DOCKER_HOST", "") or "unix:///var/run/docker.sock (default)",
                _from(config, "DOCKER_HOST"),
            ),
            plain("JOB_DOCKER", config.job_docker),
            plain("JOB_DOCKER_SOCKET", config.job_docker_socket if config.job_docker == "host" else ""),
            plain("JOB_DOCKER_GID", config.job_docker_gid),
            plain("JOB_TOOLCACHE_VOLUME", config.job_toolcache_volume),
            plain("JOB_CPUS", config.job_cpus),
            plain("JOB_MEMORY", config.job_memory),
            plain("JOB_NETWORK", config.job_network),
        ]
    return {
        "settings": [{"name": name, "value": value, "source": source} for name, value, source in settings],
        "runner_labels": config.runner_labels,
        "repo_settings": [
            {"pattern": entry.pattern, "labels": entry.labels, "max_concurrent": entry.max_concurrent}
            for entry in config.repo_settings
        ],
    }
