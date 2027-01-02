"""Configuration from environment variables, plus an optional config file.

Secrets can also come from files (`*_FILE`), so they work with Docker secrets
and never show up in `docker inspect`. The environment holds the defaults;
CONFIG_FILE can change `labels` and `max_concurrent` for single repos.
"""

import fnmatch
import os
import platform
import re
import urllib.parse
from dataclasses import dataclass, field

from . import miniyaml
from .appauth import parse_private_key


class ConfigError(Exception):
    pass


def _arch_label() -> str:
    machine = platform.machine().lower()
    return {"x86_64": "x64", "amd64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(machine, machine)


@dataclass
class RepoSettings:
    """One entry under `repos:` in the config file. None = use the environment's value."""

    pattern: str
    labels: list = None
    max_concurrent: int = None

    def matches(self, repo: str) -> bool:
        # Like REPO_EXCLUDE: against owner/repo and repo. GitHub names ignore case.
        repo, pattern = repo.lower(), self.pattern.lower()
        return fnmatch.fnmatchcase(repo, pattern) or fnmatch.fnmatchcase(repo.split("/", 1)[-1], pattern)


@dataclass
class Config:
    token: str = ""
    app_id: str = ""
    app_private_key: str = ""
    app_installation_id: str = ""
    repos: list = field(default_factory=list)  # empty = autodiscovery
    repo_exclude: list = field(default_factory=list)
    allow_public_repos: bool = False
    labels: list = field(default_factory=list)
    max_concurrent: int = 1
    poll_interval: int = 30
    idle_timeout: int = 300
    discovery_interval: int = 600
    name_prefix: str = ""
    work_dir: str = "/srv/solo-runner/work"
    runner_dir: str = "/home/runner"
    slots_dir: str = "/home/runner/_slots"
    heartbeat_url: str = ""
    metrics_port: int = 0  # 0 = no metrics endpoint
    metrics_addr: str = "0.0.0.0"
    log_format: str = "text"
    runner_trace: bool = False
    api_url: str = "https://api.github.com"
    arch: str = field(default_factory=_arch_label)
    config_file: str = ""
    repo_settings: list = field(default_factory=list)  # RepoSettings, first match wins
    mode: str = "poll"  # poll (REST API) or scaleset (experimental, runner scale sets)
    webui_port: int = 0  # 0 = no web UI
    webui_addr: str = "0.0.0.0"
    webui_hosts: list = field(default_factory=list)  # names the web UI answers to, besides IPs and localhost
    webui_log_lines: int = 2000
    # RUNNER_ISOLATION=container (launcher.py): one container per runner.
    runner_isolation: str = "process"
    runner_image: str = ""
    runner_image_pull: str = "missing"  # missing, or always: ask the registry before every job
    job_docker: str = "none"  # none, or host: the host's Docker socket in every job container
    job_docker_socket: str = "/var/run/docker.sock"
    job_docker_gid: str = ""
    job_toolcache_volume: str = ""
    job_cpus: str = ""
    job_memory: str = ""
    job_network: str = "bridge"
    from_env: set = field(default_factory=set)  # settings given in the environment (not defaults), for the web UI

    @property
    def default_labels(self) -> list:
        return ["self-hosted", "linux", self.arch]

    @property
    def runner_labels(self) -> list:
        return self.runner_labels_for(None)

    def settings_for(self, repo):
        """The first config file entry that matches repo, or None."""
        if repo is None:
            return None
        return next((entry for entry in self.repo_settings if entry.matches(repo)), None)

    def labels_for(self, repo) -> list:
        """The extra labels for repo: its config file entry's, else LABELS."""
        entry = self.settings_for(repo)
        return entry.labels if entry is not None and entry.labels is not None else self.labels

    def runner_labels_for(self, repo) -> list:
        return self.default_labels + [
            label for label in self.labels_for(repo) if label.lower() not in self.default_labels
        ]

    def max_concurrent_for(self, repo):
        """The repo's own limit, or None if only MAX_CONCURRENT applies."""
        entry = self.settings_for(repo)
        return entry.max_concurrent if entry is not None else None


# Variables whose value must not reach a job: see handover.py and runner_env().
# A ping URL usually holds a secret id.
SECRETS = ("GITHUB_TOKEN", "ACCESS_TOKEN", "GITHUB_APP_PRIVATE_KEY", "HEARTBEAT_URL")
# Every environment variable load() reads; the web UI lists them.
SETTINGS = (
    "GITHUB_TOKEN",
    "GITHUB_TOKEN_FILE",
    "ACCESS_TOKEN",
    "ACCESS_TOKEN_FILE",
    "GITHUB_APP_ID",
    "GITHUB_APP_PRIVATE_KEY",
    "GITHUB_APP_PRIVATE_KEY_FILE",
    "GITHUB_APP_INSTALLATION_ID",
    "REPOS",
    "REPO_EXCLUDE",
    "ALLOW_PUBLIC_REPOS",
    "LABELS",
    "MAX_CONCURRENT",
    "POLL_INTERVAL",
    "IDLE_TIMEOUT",
    "DISCOVERY_INTERVAL",
    "RUNNER_NAME_PREFIX",
    "WORK_DIR",
    "RUNNER_DIR",
    "SLOTS_DIR",
    "HEARTBEAT_URL",
    "METRICS_PORT",
    "METRICS_ADDR",
    "LOG_FORMAT",
    "RUNNER_TRACE",
    "MODE",
    "GITHUB_API_URL",
    "CONFIG_FILE",
    "WEBUI_PORT",
    "WEBUI_ADDR",
    "WEBUI_HOSTS",
    "WEBUI_LOG_LINES",
    "RUNNER_ISOLATION",
    "RUNNER_IMAGE",
    "RUNNER_IMAGE_PULL",
    "JOB_DOCKER",
    "JOB_DOCKER_SOCKET",
    "JOB_DOCKER_GID",
    "JOB_TOOLCACHE_VOLUME",
    "JOB_CPUS",
    "JOB_MEMORY",
    "JOB_NETWORK",
    "DOCKER_HOST",
)
# Settings that only apply to RUNNER_ISOLATION=container.
CONTAINER_SETTINGS = (
    "RUNNER_IMAGE",
    "RUNNER_IMAGE_PULL",
    "JOB_DOCKER",
    "JOB_DOCKER_SOCKET",
    "JOB_DOCKER_GID",
    "JOB_TOOLCACHE_VOLUME",
    "JOB_CPUS",
    "JOB_MEMORY",
    "JOB_NETWORK",
)
IMAGE_REPOSITORY = "ghcr.io/sebiweise/solo-runner"
# The dispatcher's own socket, if it has one: JOB_DOCKER_GID's default.
LOCAL_DOCKER_SOCKET = "/var/run/docker.sock"


def _secret(env, name: str) -> str:
    """NAME, or the contents of the file named in NAME_FILE. Removed from env either way."""
    value = env.pop(name, "").strip()
    path = env.pop(f"{name}_FILE", "")
    if value and path:
        raise ConfigError(f"set {name} or {name}_FILE, not both")
    if path:
        try:
            with open(path, encoding="utf-8") as handle:
                value = handle.read().strip()
        except OSError as err:
            raise ConfigError(f"{name}_FILE: {err}") from None
    return value


def _int(env, name: str, default: int, minimum: int) -> int:
    raw = env.get(name, "") or str(default)
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a whole number, got {raw!r}") from None
    if value < minimum:
        raise ConfigError(f"{name} must be at least {minimum}, got {value}")
    return value


def _bool(env, name: str, default: bool) -> bool:
    raw = (env.get(name, "") or str(default)).strip().lower()
    if raw in ("1", "true", "yes", "on"):
        return True
    if raw in ("0", "false", "no", "off"):
        return False
    raise ConfigError(f"{name} must be true or false, got {raw!r}")


def _split(raw: str) -> list:
    return [item for item in raw.replace(",", " ").split() if item]


def _url(env, name: str, default: str = "") -> str:
    """An http(s) URL, or default if unset or empty. The value itself stays out of
    the message: a ping URL holds a secret."""
    value = env.get(name, "").strip() or default
    if not value:
        return ""
    try:
        parts = urllib.parse.urlsplit(value)
        valid = parts.scheme in ("http", "https") and bool(parts.hostname)
        _ = parts.port  # raises on a port that is no number
    except ValueError:
        valid = False
    if not valid or any(char.isspace() for char in value):
        raise ConfigError(f"{name} must be a URL starting with https:// or http://")
    return value


_REPO_KEYS = {"labels", "max_concurrent"}


def _labels(value, where: str) -> list:
    if isinstance(value, str):
        value = _split(value)
    if not isinstance(value, list) or not all(isinstance(item, (str, int)) and str(item) for item in value):
        raise ConfigError(f"{where}: labels must be a list of names, e.g. [solo, gpu]")
    labels = [str(item).strip() for item in value]
    if any(not label or " " in label or "," in label for label in labels):
        raise ConfigError(f"{where}: a label must not be empty or contain spaces or commas")
    return labels


def parse_repo_settings(text: str, source: str = "config file") -> list:
    """The `repos:` entries of a config file, in file order."""
    try:
        data = miniyaml.loads(text)
    except miniyaml.YAMLError as err:
        raise ConfigError(f"{source}: {err}") from None
    if data is None:
        return []
    if not isinstance(data, dict):
        raise ConfigError(f"{source}: expected a mapping with 'repos:' at the top")
    unknown = sorted(str(key) for key in data if key != "repos")
    if unknown:
        raise ConfigError(f"{source}: unknown top-level key(s) {', '.join(unknown)}; only 'repos' is supported")
    repos = data.get("repos")
    if repos is None:
        return []
    if not isinstance(repos, dict):
        raise ConfigError(f"{source}: 'repos' must map repo names or patterns to settings")
    result = []
    for pattern, settings in repos.items():
        where = f"{source}: repos.{pattern}"
        if not isinstance(pattern, str) or not pattern.strip() or pattern.count("/") > 1:
            raise ConfigError(f"{where}: key must be owner/repo, repo or a glob pattern")
        if settings is None:
            settings = {}
        if not isinstance(settings, dict):
            raise ConfigError(f"{where}: expected settings (labels, max_concurrent)")
        unknown = sorted(str(key) for key in settings if key not in _REPO_KEYS)
        if unknown:
            raise ConfigError(f"{where}: unknown setting(s) {', '.join(unknown)}; use labels, max_concurrent")
        entry = RepoSettings(pattern.strip())
        if settings.get("labels") is not None:
            entry.labels = _labels(settings["labels"], where)
        if settings.get("max_concurrent") is not None:
            value = settings["max_concurrent"]
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ConfigError(f"{where}: max_concurrent must be a whole number of at least 1")
            entry.max_concurrent = value
        result.append(entry)
    return result


def load_config_file(path: str) -> list:
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except OSError as err:
        raise ConfigError(f"CONFIG_FILE: {err}") from None
    return parse_repo_settings(text, os.path.basename(path))


def load(env=None) -> Config:
    """Read the configuration. Secrets are removed from env (default: os.environ),
    so the runner and every job step it starts do not inherit them."""
    env = os.environ if env is None else env
    config = Config()
    # Before the secrets are popped: the web UI shows which settings were given.
    config.from_env = {name for name in SETTINGS if str(env.get(name, "")).strip()}

    # GITHUB_TOKEN is the documented name; ACCESS_TOKEN keeps the
    # myoung34/github-runner name working for people coming from there.
    config.token = _secret(env, "GITHUB_TOKEN") or _secret(env, "ACCESS_TOKEN")
    config.app_id = env.get("GITHUB_APP_ID", "").strip()
    config.app_private_key = _secret(env, "GITHUB_APP_PRIVATE_KEY")
    config.app_installation_id = env.get("GITHUB_APP_INSTALLATION_ID", "").strip()
    if config.token and config.app_id:
        raise ConfigError("set GITHUB_TOKEN or GITHUB_APP_ID, not both")
    if not config.token and not config.app_id:
        raise ConfigError("GITHUB_TOKEN (or GITHUB_APP_ID with GITHUB_APP_PRIVATE_KEY_FILE) is not set")
    if config.app_id and not config.app_private_key:
        raise ConfigError("GITHUB_APP_ID is set, but GITHUB_APP_PRIVATE_KEY_FILE is not")
    if config.app_id:
        try:
            parse_private_key(config.app_private_key)
        except ValueError as err:  # KeyFormatError, or broken base64
            raise ConfigError(f"GITHUB_APP_PRIVATE_KEY: {err}") from None

    repos = env.get("REPOS", "auto").strip()
    if repos.lower() not in ("", "auto"):
        config.repos = _split(repos)
        for repo in config.repos:
            if repo.count("/") != 1 or repo.startswith("/") or repo.endswith("/"):
                raise ConfigError(f"REPOS: {repo!r} is not owner/name")
    config.repo_exclude = _split(env.get("REPO_EXCLUDE", ""))
    config.allow_public_repos = _bool(env, "ALLOW_PUBLIC_REPOS", False)

    config.labels = _split(env.get("LABELS", ""))
    config.max_concurrent = _int(env, "MAX_CONCURRENT", 1, 1)
    config.poll_interval = _int(env, "POLL_INTERVAL", 30, 5)
    config.idle_timeout = _int(env, "IDLE_TIMEOUT", 300, 30)
    config.discovery_interval = _int(env, "DISCOVERY_INTERVAL", 600, 60)
    config.name_prefix = env.get("RUNNER_NAME_PREFIX", "").strip() or "solo-runner"
    # It starts the names of runners (at most 64 characters, with repo, time and
    # slot behind it) and containers, and is the name of the scale sets.
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,39}", config.name_prefix):
        raise ConfigError(
            "RUNNER_NAME_PREFIX must be 1 to 40 letters, digits, '.', '_' or '-' and start with a letter or digit,"
            f" got {config.name_prefix!r}"
        )
    config.work_dir = env.get("WORK_DIR", config.work_dir).rstrip("/") or config.work_dir
    config.runner_dir = env.get("RUNNER_DIR", config.runner_dir).rstrip("/") or config.runner_dir
    config.slots_dir = env.get("SLOTS_DIR", "").rstrip("/") or config.runner_dir + "/_slots"
    config.heartbeat_url = _url(env, "HEARTBEAT_URL")
    config.metrics_port = _int(env, "METRICS_PORT", 0, 0)
    if config.metrics_port > 65535:
        raise ConfigError(f"METRICS_PORT must be at most 65535, got {config.metrics_port}")
    config.metrics_addr = env.get("METRICS_ADDR", "").strip() or config.metrics_addr
    config.log_format = env.get("LOG_FORMAT", "text").strip().lower()
    if config.log_format not in ("text", "json"):
        raise ConfigError(f"LOG_FORMAT must be text or json, got {config.log_format!r}")
    config.runner_trace = _bool(env, "RUNNER_TRACE", False)
    config.mode = env.get("MODE", "").strip().lower() or "poll"
    if config.mode not in ("poll", "scaleset"):
        raise ConfigError(f"MODE must be poll or scaleset, got {config.mode!r}")
    config.webui_port = _int(env, "WEBUI_PORT", 0, 0)
    if config.webui_port > 65535:
        raise ConfigError(f"WEBUI_PORT must be at most 65535, got {config.webui_port}")
    if config.webui_port and config.webui_port == config.metrics_port:
        raise ConfigError(f"WEBUI_PORT and METRICS_PORT must differ, both are {config.webui_port}")
    config.webui_addr = env.get("WEBUI_ADDR", "").strip() or config.webui_addr
    config.webui_hosts = [name.lower().rstrip(".") for name in _split(env.get("WEBUI_HOSTS", ""))]
    for name in config.webui_hosts:
        if not re.fullmatch(r"[a-z0-9_]([a-z0-9_.-]*[a-z0-9_])?", name):
            raise ConfigError(f"WEBUI_HOSTS: {name!r} is not a host name (no https://, port, path or wildcard)")
    config.webui_log_lines = _int(env, "WEBUI_LOG_LINES", 2000, 100)
    if config.webui_log_lines > 100000:
        raise ConfigError(f"WEBUI_LOG_LINES must be at most 100000, got {config.webui_log_lines}")
    _load_isolation(env, config)
    config.api_url = _url(env, "GITHUB_API_URL", config.api_url).rstrip("/")
    config.config_file = env.get("CONFIG_FILE", "").strip()
    if config.config_file:
        config.repo_settings = load_config_file(config.config_file)
    return config


def _socket_gid(path: str) -> str:
    try:
        return str(os.stat(path).st_gid)
    except OSError:
        return ""


def _load_isolation(env, config: Config) -> None:
    config.runner_isolation = env.get("RUNNER_ISOLATION", "").strip().lower() or "process"
    if config.runner_isolation not in ("process", "container"):
        raise ConfigError(f"RUNNER_ISOLATION must be process or container, got {config.runner_isolation!r}")
    given = [name for name in CONTAINER_SETTINGS if env.get(name, "").strip()]
    if config.runner_isolation == "process":
        if given:
            raise ConfigError(f"{', '.join(given)} only apply with RUNNER_ISOLATION=container")
        return

    # The runner containers come from the dispatcher's own release unless told
    # otherwise; a dev or CI build has no published image to point to.
    version = env.get("SOLO_RUNNER_VERSION", "").strip()
    default_image = f"{IMAGE_REPOSITORY}:{version}" if re.fullmatch(r"\d+\.\d+\.\d+", version) else ""
    config.runner_image = env.get("RUNNER_IMAGE", "").strip() or default_image
    if not config.runner_image:
        raise ConfigError("RUNNER_ISOLATION=container needs RUNNER_IMAGE (this build has no release version)")
    config.runner_image_pull = env.get("RUNNER_IMAGE_PULL", "").strip().lower() or "missing"
    if config.runner_image_pull not in ("missing", "always"):
        raise ConfigError(f"RUNNER_IMAGE_PULL must be missing or always, got {config.runner_image_pull!r}")

    config.job_docker = env.get("JOB_DOCKER", "").strip().lower() or "none"
    if config.job_docker not in ("none", "host"):
        raise ConfigError(f"JOB_DOCKER must be none or host, got {config.job_docker!r}")
    config.job_docker_socket = env.get("JOB_DOCKER_SOCKET", "").strip() or config.job_docker_socket
    if not config.job_docker_socket.startswith("/"):
        raise ConfigError(f"JOB_DOCKER_SOCKET must be an absolute path on the host, got {config.job_docker_socket!r}")
    config.job_docker_gid = env.get("JOB_DOCKER_GID", "").strip()
    if config.job_docker_gid and not config.job_docker_gid.isdigit():
        raise ConfigError(f"JOB_DOCKER_GID must be a group id (a number), got {config.job_docker_gid!r}")
    if config.job_docker == "host" and not config.job_docker_gid:
        # The socket mounted into this container belongs to the host's docker group.
        config.job_docker_gid = _socket_gid(LOCAL_DOCKER_SOCKET)
        if not config.job_docker_gid:
            raise ConfigError(
                "JOB_DOCKER=host needs JOB_DOCKER_GID, the host's docker group (getent group docker | cut -d: -f3)"
            )

    config.job_toolcache_volume = env.get("JOB_TOOLCACHE_VOLUME", "").strip()
    if config.job_toolcache_volume and not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", config.job_toolcache_volume):
        raise ConfigError(f"JOB_TOOLCACHE_VOLUME must be a volume name, got {config.job_toolcache_volume!r}")
    config.job_cpus = env.get("JOB_CPUS", "").strip()
    if config.job_cpus and (not re.fullmatch(r"\d+(\.\d+)?", config.job_cpus) or float(config.job_cpus) == 0):
        raise ConfigError(f"JOB_CPUS must be a number of CPUs above 0, e.g. 1.5, got {config.job_cpus!r}")
    config.job_memory = env.get("JOB_MEMORY", "").strip().lower()
    if config.job_memory and not re.fullmatch(r"\d+[bkmg]?", config.job_memory):
        raise ConfigError(f"JOB_MEMORY must be a size such as 2g or 1536m, got {config.job_memory!r}")
    config.job_network = env.get("JOB_NETWORK", "").strip() or config.job_network
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]*", config.job_network):
        raise ConfigError(f"JOB_NETWORK must be a network name, got {config.job_network!r}")
