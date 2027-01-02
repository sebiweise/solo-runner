"""Health and configuration checks for the web UI.

Invalid settings stop solo-runner before the web UI starts (exit code 2, see
`docker logs`); these checks find what is valid but wrong or about to break:
an expiring token, missing permissions, a Docker socket jobs cannot use, a
full disk, jobs nobody takes. Each returns a dict with id, level (error,
warning, info, ok), title, detail and hint.
"""

import os
import re
import shutil
import time

from ..github import parse_expiration
from .schema import Check

DOCKER_SOCKET = "/var/run/docker.sock"
MOUNTINFO = "/proc/self/mountinfo"
TOKEN_WARN_DAYS = 14
TOKEN_ERROR_DAYS = 3
DISK_WARN = 0.10  # free share
DISK_ERROR = 0.05
RATE_LIMIT_WARN = 0.10  # remaining share
RECENT = 3600  # runner errors within this many seconds count


def _check(id_, level, title, detail="", hint=""):
    return {"id": id_, "level": level, "title": title, "detail": detail, "hint": hint}


def token(dispatcher, now):
    github = dispatcher.github
    if github.auth.kind == "app":
        return _check("token", "ok", "GitHub App", "Installation tokens are renewed automatically.")
    expiration = getattr(github, "token_expiration", "")
    if not expiration:
        return _check(
            "token",
            "ok",
            "Token",
            "GitHub reports no expiry date for this token (or no API answer has come yet).",
        )
    expires = parse_expiration(expiration)
    if expires is None:
        return _check("token", "info", "Token", f"Expires {expiration}.")
    days = (expires - now) / 86400
    hint = "Create a new token with the same permissions and restart solo-runner with it."
    if days <= 0:
        return _check("token", "error", "Token has expired", f"Expired {expiration}.", hint)
    if days < TOKEN_ERROR_DAYS:
        return _check("token", "error", "Token expires soon", f"Expires {expiration} (in {days:.1f} days).", hint)
    if days < TOKEN_WARN_DAYS:
        return _check("token", "warning", "Token expires soon", f"Expires {expiration} (in {int(days)} days).", hint)
    return _check("token", "ok", "Token", f"Expires {expiration} (in {int(days)} days).")


def rate_limit(dispatcher, now):
    limits = getattr(dispatcher.github, "rate_limit", {}) or {}
    if "remaining" not in limits or not limits.get("limit"):
        return None
    remaining, limit = limits["remaining"], limits["limit"]
    detail = f"{remaining} of {limit} requests left"
    if limits.get("reset"):
        detail += f", resets in {max(0, int((limits['reset'] - now) / 60))} min"
    if remaining / limit < RATE_LIMIT_WARN:
        return _check(
            "rate_limit",
            "warning",
            "GitHub API rate limit almost used up",
            detail + ".",
            "Raise POLL_INTERVAL, serve fewer repos (REPOS, REPO_EXCLUDE) or use a GitHub App,"
            " which has a separate limit.",
        )
    return _check("rate_limit", "ok", "GitHub API rate limit", detail + ".")


def repos(dispatcher, _now):
    result = []
    config = dispatcher.config
    if not dispatcher.repos:
        result.append(
            _check(
                "repos",
                "error",
                "No repos served",
                "The credential sees no private repo that is not archived or excluded.",
                "Give the token access to the repos (fine-grained PAT: Repository access), check REPOS and"
                " REPO_EXCLUDE, or set ALLOW_PUBLIC_REPOS for public repos.",
            )
        )
    else:
        result.append(_check("repos", "ok", f"{len(dispatcher.repos)} repos served"))
    for repo, (_at, message) in sorted(dispatcher.repo_errors.items()):
        hint = ""
        if "HTTP 403" in message or "HTTP 404" in message:
            hint = "The credential needs Actions: Read on this repo."
        result.append(_check(f"repo_error:{repo}", "warning", f"{repo} does not answer", message, hint))
    for entry in config.repo_settings:
        if dispatcher.repos and not any(entry.matches(repo) for repo in dispatcher.repos):
            result.append(
                _check(
                    f"config_entry:{entry.pattern}",
                    "warning",
                    f"Config file entry '{entry.pattern}' matches no served repo",
                    config.config_file,
                    "Check the spelling, or whether the repo is excluded or public.",
                )
            )
    if dispatcher._public_skipped:
        names = sorted(dispatcher._public_skipped)
        result.append(
            _check(
                "public_skipped",
                "info",
                f"{len(names)} public repos skipped",
                ", ".join(names),
                "Public repos are refused unless ALLOW_PUBLIC_REPOS=true; see README, Security.",
            )
        )
    if config.allow_public_repos:
        result.append(
            _check(
                "allow_public",
                "warning",
                "Public repos are served",
                "ALLOW_PUBLIC_REPOS=true: a pull request from a fork can run code on this host.",
            )
        )
    return result


def jobs(dispatcher, now):
    result = []
    if dispatcher.mismatched:
        detail = "; ".join(
            f"{job['repo']}: '{job['run']} / {job['job']}' asks for {','.join(job['labels'])}, {job['reason']}"
            for job in dispatcher.mismatched[:10]
        )
        result.append(
            _check(
                "mismatched",
                "warning",
                f"{len(dispatcher.mismatched)} queued jobs not taken because of their labels",
                detail,
                "Change the job's runs-on, or LABELS / the repo's labels in the config file.",
            )
        )
    recent = [(at, repo, message) for at, repo, message in dispatcher.runner_errors if now - at < RECENT]
    if recent:
        at, repo, message = recent[-1]
        hint = ""
        if "HTTP 403" in message:
            hint = "Registering a runner needs Administration: Read and write on the repo."
        result.append(
            _check(
                "runner_errors",
                "error",
                f"{len(recent)} runners failed to start in the last hour",
                f"Last: {repo}: {message}",
                hint,
            )
        )
    return result


def loop(dispatcher, now):
    result = []
    if dispatcher.draining():
        left = dispatcher.active()
        result.append(
            _check(
                "draining",
                "info",
                "Draining" if left else "Drained",
                f"No new runners are started; {left} still running."
                if left
                else "No runner is left: safe to stop or update.",
                "Send SIGUSR1 again to take jobs again.",
            )
        )
    config = dispatcher.config
    behind = now - dispatcher.last_round_at()
    # A round is at most POLL_INTERVAL plus one scan (SCAN_TIMEOUT); the
    # watchdog acts after stall_after.
    if behind > max(3 * config.poll_interval, 180):
        result.append(
            _check(
                "stall",
                "error",
                "The main loop is not running",
                f"Last round finished {int(behind)} s ago.",
                "solo-runner exits and restarts when this lasts and no job is running; see the logs.",
            )
        )
    beat = dispatcher.heartbeat_state
    if config.heartbeat_url and beat and not beat.get("ok"):
        result.append(_check("heartbeat", "error", "Heartbeat failed", beat.get("error", "")))
    elif config.heartbeat_url and beat:
        result.append(_check("heartbeat", "ok", "Heartbeat"))
    elif not config.heartbeat_url:
        result.append(
            _check(
                "heartbeat",
                "info",
                "No heartbeat",
                "Nothing tells you when solo-runner stops.",
                "Set HEARTBEAT_URL to a ping URL of a monitoring service (healthchecks.io, Uptime Kuma, ...).",
            )
        )
    return result


def _unescape(field: str) -> str:
    # mountinfo writes space, tab, newline and backslash as octal escapes (\040).
    return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match.group(1), 8)), field)


def mount_points(path: str = MOUNTINFO):
    """Mount points of this container's mount namespace, or None if unknown (not Linux)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return None
    # Field 5 of each line is the mount point (proc(5), /proc/pid/mountinfo).
    return {_unescape(parts[4]) for parts in (line.split() for line in lines) if len(parts) > 4}


def _mounted(path: str, points) -> bool:
    """True if path is a mount point or lies below one (other than the container's root)."""
    path = path.rstrip("/") or "/"
    return any(point != "/" and (path == point or path.startswith(point.rstrip("/") + "/")) for point in points)


def _container_isolation(dispatcher, mountinfo) -> list:
    config, launcher = dispatcher.config, dispatcher.launcher
    result = []
    if launcher.last_error:
        result.append(
            _check(
                "isolation",
                "error",
                "Docker does not answer for the runner containers",
                launcher.last_error,
                "Check DOCKER_HOST and that the socket or socket proxy allows CONTAINERS, IMAGES and POST"
                " (README, 'Runner isolation').",
            )
        )
    else:
        version = f", Docker {launcher.server_version}" if launcher.server_version else ""
        detail = f"Image {config.runner_image}{version}."
        result.append(_check("isolation", "ok", "Every job runs in a container of its own", detail))
    if config.job_docker == "none":
        result.append(
            _check(
                "docker",
                "info",
                "No Docker for jobs",
                "JOB_DOCKER=none: the job containers get no Docker socket; jobs cannot use docker, services:"
                " or container:.",
                "Set JOB_DOCKER=host if jobs need Docker (README, 'Runner isolation').",
            )
        )
        return result
    work_dir = config.work_dir
    points = mount_points(mountinfo)
    if points is not None and not _mounted(work_dir, points):
        result.append(
            _check(
                "docker",
                "warning",
                "WORK_DIR is not mounted from the host",
                f"JOB_DOCKER=host: each job container gets its work directory from the host under {work_dir},"
                " but solo-runner cannot prepare and empty it: it is not mounted here.",
                f"Mount it at the same path on both sides, e.g. {work_dir}:{work_dir} in compose.yaml.",
            )
        )
    else:
        result.append(
            _check(
                "docker",
                "info",
                "Jobs can use Docker",
                "JOB_DOCKER=host: every job container gets the host's Docker socket; every job is root on this host.",
                f"WORK_DIR must have the same path on the host as in the container ({work_dir}).",
            )
        )
    return result


def docker(dispatcher, _now, socket_path=DOCKER_SOCKET, mountinfo=MOUNTINFO):
    if dispatcher.config.runner_isolation == "container":
        return _container_isolation(dispatcher, mountinfo)
    if not os.path.exists(socket_path):
        return _check(
            "docker",
            "info",
            "No Docker for jobs",
            f"{socket_path} is not mounted; jobs cannot use docker, services: or container:.",
            "See README, 'Jobs that use Docker', if jobs need it.",
        )
    if not os.access(socket_path, os.R_OK | os.W_OK):
        return _check(
            "docker",
            "error",
            "Docker socket not usable",
            f"{socket_path} is mounted, but the runner user (uid {os.getuid()}) may not use it.",
            "Add the host's docker group to group_add in compose.yaml (getent group docker | cut -d: -f3).",
        )
    work_dir = dispatcher.config.work_dir
    points = mount_points(mountinfo)
    if points is not None and not _mounted(work_dir, points):
        # The host's daemon resolves a job's `docker run -v "$PWD:..."` on the
        # host, where a WORK_DIR that only exists in the container is missing.
        return _check(
            "docker",
            "warning",
            "WORK_DIR is not mounted from the host",
            f"Jobs can use Docker, but WORK_DIR ({work_dir}) exists only in the container: a job's"
            ' `docker run -v "$PWD:/src"` would get an empty directory of the host.',
            f"Mount it at the same path on both sides, e.g. {work_dir}:{work_dir} in compose.yaml"
            " (README, 'Jobs that use Docker').",
        )
    # A deliberate setup (README, Security), not a problem to fix: info, not warning.
    detail = "The Docker socket is mounted: every job is root on this host."
    if points is not None:
        detail += f" WORK_DIR ({work_dir}) is mounted from the host."
    return _check(
        "docker",
        "info",
        "Jobs can use Docker",
        detail,
        f"WORK_DIR must have the same path on the host as in the container ({work_dir}).",
    )


def disks(dispatcher, _now, paths=None):
    config = dispatcher.config
    if paths is None:
        paths = [config.work_dir, os.environ.get("RUNNER_TOOL_CACHE", "/opt/hostedtoolcache")]
    result, seen = [], set()
    for path in paths:
        try:
            device = os.stat(path).st_dev
            usage = shutil.disk_usage(path)
        except OSError:
            continue
        if device in seen or not usage.total:
            continue
        seen.add(device)
        share = usage.free / usage.total
        detail = f"{path}: {usage.free / 2**30:.1f} GiB of {usage.total / 2**30:.1f} GiB free"
        hint = "Clean up Docker (docker system prune) or the tool cache volume."
        if share < DISK_ERROR:
            result.append(_check(f"disk:{path}", "error", "Disk almost full", detail, hint))
        elif share < DISK_WARN:
            result.append(_check(f"disk:{path}", "warning", "Disk getting full", detail, hint))
        else:
            result.append(_check(f"disk:{path}", "ok", "Disk space", detail))
    return result


def exposure(dispatcher, _now):
    config = dispatcher.config
    result = []
    if config.mode == "scaleset":
        result.append(
            _check(
                "mode",
                "info",
                "Scale set mode is experimental",
                "GitHub decides which jobs a runner gets; see README.",
            )
        )
    # Runner containers have a network namespace of their own: localhost there is not this container.
    isolated = config.runner_isolation == "container"
    if config.metrics_port:
        result.append(
            _check(
                "metrics",
                "info",
                "Metrics answer without authentication" if isolated else "Metrics are readable by every job",
                f"Port {config.metrics_port}: anyone who reaches it can read them"
                + ("." if isolated else ", every job on localhost."),
                "Publish it on 127.0.0.1 or a private network only.",
            )
        )
    result.append(
        _check(
            "webui",
            "info",
            "This web UI has no login",
            "Anyone who reaches its port can read it, including the logs of all repos."
            if isolated
            else "Every job can read it on localhost, including the logs of other repos.",
            "Publish the port on 127.0.0.1 only and put a reverse proxy with authentication in front.",
        )
    )
    return result


ORDER = {"error": 0, "warning": 1, "info": 2, "ok": 3}


def run(dispatcher, now=None) -> list[Check]:
    """All checks, most severe first."""
    now = time.time() if now is None else now
    result = []
    for check in (token, rate_limit, repos, jobs, loop, docker, disks, exposure):
        found = check(dispatcher, now)
        if found is None:
            continue
        result.extend(found if isinstance(found, list) else [found])
    return sorted(result, key=lambda item: ORDER[item["level"]])
