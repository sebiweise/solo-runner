# Changelog

All notable changes to this project are listed here. Versions follow
[Semantic Versioning](https://semver.org); runner base image updates are patch
releases.

## [Unreleased]

## [0.7.0] - 2027-01-02

### Security

- The web UI answers only to IP addresses, `localhost` and the names in the new
  setting `WEBUI_HOSTS`. Before, a website open in your browser could read it
  (DNS rebinding). **If you open the web UI by another name, e.g. through a
  reverse proxy, add that name to `WEBUI_HOSTS`**; otherwise it answers with 403.

## [0.6.0] - 2027-01-02

### Security

- A job could read `GITHUB_TOKEN` or the GitHub App's private key from `/proc`,
  with the default `RUNNER_ISOLATION=process`. The dispatcher now keeps them out
  of its environment. If a job you do not trust has run on this host, replace the
  token. A hostile job can still reach it through `sudo`: only
  `RUNNER_ISOLATION=container` protects against that (README, "Security").
- Jobs no longer inherit `HEARTBEAT_URL`, which usually holds a secret.
- If you build your own image, use `ENTRYPOINT ["python3", "-m", "solo_runner"]`.
  A `tini` in front of it, or `init: true`, keeps a copy that jobs can read.

### Added

- `RUNNER_IMAGE_PULL=always` pulls `RUNNER_IMAGE` before every job, for a tag
  that moves, like `:latest`. The default `missing` works as before.
- Metrics `solo_runner_job_results_total{repo,result}`,
  `solo_runner_job_duration_seconds` and
  `solo_runner_token_expiration_timestamp_seconds`.
- Draining: after the signal SIGUSR1, solo-runner starts no new runners and lets
  running jobs finish, so an update does not kill them. See "Updating without
  killing jobs" in the README. New metric `solo_runner_draining`.

### Changed

- The queue is scanned while all slots are busy too, so the heartbeat, the
  waiting jobs and the time of the last scan stay current during long jobs.
- A repo whose runners fail to start is retried after 30 seconds, then after
  twice as long each time, up to 15 minutes, instead of at once and without end.
- A runner that ends without taking a job counts as an error. If GitHub refused
  it as too old, the log says so.
- After GitHub refuses a request for its rate limit, no request is sent until
  the time GitHub names (at most an hour).
- `HEARTBEAT_URL`, `GITHUB_API_URL`, the GitHub App's private key and
  `RUNNER_NAME_PREFIX` (at most 40 letters, digits, `.`, `_`, `-`) are checked at
  the start; an invalid value ends solo-runner with exit code 2.
- `REPO_EXCLUDE` ignores upper and lower case, like GitHub and `CONFIG_FILE`.

### Fixed

- Stopping a runner that got no job ended only its start script. The runner
  itself stayed online and could still take a job, outside of `MAX_CONCURRENT`.
- Processes that a job leaves in the background are ended after the job.
- `docker stop` could hang until Docker killed the container.
- Files of root and read-only directories that a job leaves in its work
  directory are deleted. They used to stay for the next job, of any repo.
- Jobs after the 100th of a workflow run (large matrices) never got a runner.
- The memory use no longer grows with every workflow run.
- Parallel runners of a repo with a long name had the same name, and GitHub
  refused the second one.
- A host with the prefix `solo-runner` no longer removes offline runners of a
  host with the prefix `solo-runner-2` at its start.
- A failed read of the repo list no longer stops a repo from being served, or
  the scan of the known repos.
- Scale set mode: a listener no longer ends for good after a broken answer, an
  expired session is replaced, all scale sets are deleted on shutdown within
  Docker's grace period, and the watchdog covers this mode too.
- Web UI: the live log goes on after solo-runner restarts, and switching
  between browser tabs no longer multiplies the requests.
- `solo_runner_info` shows the version of the image, also for automatic patch
  releases.

## [0.5.6] - 2026-12-21

### Changed

- GitHub CLI 2.108.0 (was 2.107.0).

## [0.5.5] - 2026-12-17

### Changed

- Runner base image `actions/actions-runner` 2.339.1 (was 2.339.0).

## [0.5.4] - 2026-12-13

### Changed

- GitHub CLI 2.107.0 (was 2.106.1).

## [0.5.3] - 2026-12-11

### Changed

- Runner base image `actions/actions-runner` 2.339.0 (was 2.338.2).

## [0.5.2] - 2026-12-08

### Changed

- GitHub CLI 2.106.1 (was 2.105.0).

## [0.5.1] - 2026-12-04

### Changed

- Docker compose plugin 5.8.1 (was 5.8.0).

## [0.5.0] - 2026-11-30

### Added

- `RUNNER_ISOLATION=container`: every job runs in a fresh container of its
  own, started from `RUNNER_IMAGE` (default: the running release) and removed
  after the job, instead of in solo-runner's container. Jobs on parallel slots
  no longer share `apt`, `/tmp` or the home directory, and no longer reach
  the dispatcher on `localhost`. solo-runner reaches Docker through the
  socket or a socket proxy (`DOCKER_HOST`, `examples/container-isolation`);
  jobs get Docker only with `JOB_DOCKER=host`. New settings
  `RUNNER_ISOLATION`, `RUNNER_IMAGE`, `JOB_DOCKER`, `JOB_DOCKER_SOCKET`,
  `JOB_DOCKER_GID`, `JOB_TOOLCACHE_VOLUME`, `JOB_CPUS`, `JOB_MEMORY` and
  `JOB_NETWORK`. The default, `process`, works as before.

### Changed

- Web UI, Health: with the Docker socket mounted, "Jobs can use Docker" is
  now an info instead of a warning (it is a deliberate setup). It becomes a
  warning, "WORK_DIR is not mounted from the host", only when `WORK_DIR` is
  not a mount, so a job's `docker run -v "$PWD:..."` would get the wrong
  directory.

## [0.4.1] - 2026-11-30

### Added

- README, "Getting to the web UI": how to reach the web UI through an SSH
  tunnel, and `examples/webui-caddy`, a Compose file that puts it behind
  Caddy with HTTPS and a password.

## [0.4.0] - 2026-11-30

### Added

- A read-only web UI, off by default: set `WEBUI_PORT`. It shows the slots and
  what each runner does, waiting jobs per repo, the last 100 finished runners
  with the job's result, live logs, health checks (expiring token, repos that
  do not answer, runners that fail to register, jobs nobody takes, full disk,
  unusable Docker socket, ...) and the effective settings. It has no login and
  every job can read it; see README, "Web UI" and "Security". New settings
  `WEBUI_PORT`, `WEBUI_ADDR` and `WEBUI_LOG_LINES`.

## [0.3.3] - 2026-11-25

### Fixed

- The dispatcher no longer stops for good, silently, during GitHub outages
  (HTTP 5xx, dropped connections). A repo that does not answer within 120 s
  no longer blocks the scan of all repos, and unexpected errors (a broken
  HTTP answer such as `IncompleteRead`, an odd response body) are logged
  instead of ending the main loop. As a last line of defence, a watchdog
  exits the process when the main loop has not finished a round for 10
  minutes (or 10 `POLL_INTERVAL`s) and no runner is busy, so Docker's
  restart policy brings it back.

## [0.3.2] - 2026-11-24

### Fixed

- Queued jobs in a workflow run that GitHub reports as `pending` or `waiting`
  (concurrency groups, environments) are found and run. Before, such a job
  showed "Waiting for a runner to pick up this job" forever, with nothing in
  solo-runner's logs. Up to 100 instead of 30 runs per state are searched.

## [0.3.1] - 2026-11-24

### Changed

- A queued job that asks for some of the runner's labels but does not match
  (a label this host lacks, or one of `LABELS` missing in `runs-on`) is now
  logged once as `queued job ... not taken`. Before, it stayed "Queued" in
  GitHub with nothing in the logs.

## [0.3.0] - 2026-11-20

### Added

- The image includes the GitHub CLI (`gh`, 2.105.0), as GitHub-hosted runners
  do. Workflows that call `gh release`, `gh api` or `gh run` failed with
  "gh: command not found". `update-tools.yml` (formerly `update-compose.yml`)
  opens a pull request for each new `gh` release, like for the compose plugin.
- Experimental `MODE=scaleset`: GitHub assigns jobs to one runner scale set
  per repo and host, so several hosts can serve the same repos without
  starting two runners for one job. Polling stays the default.

### Changed

- `compose.yaml` and the README's custom image example use the `0.3` image.

## [0.2.2] - 2026-11-19

### Fixed

- The image includes `libatomic1`. Without it, Node from `actions/setup-node`
  and pnpm from `pnpm/action-setup` failed with "libatomic.so.1: cannot open
  shared object file" (exit code 127).

### Added

- A logo (`docs/assets/logo.svg`) and a README banner with light and dark
  variants.

### Changed

- New README section "How it works" with a step-by-step Mermaid diagram of
  one job cycle; the Runner Scale Sets proposal diagram is a Mermaid diagram
  instead of ASCII art.

## [0.2.1] - 2026-11-18

### Changed

- `compose.yaml` and the README's custom image example use the `0.2` image.
- A skipped public repo is logged once, when it is first seen, instead of on
  every repo discovery, plus one line such as `skipped 19 public repos` when
  the set of skipped public repos changes.

## [0.2.0] - 2026-11-18

### Added

- Issue forms (bug report, feature request), a pull request template and
  README badges.
- Ruleset for `main` and a maintainer guide to set it up
  (`docs/maintainers/branch-protection.md`).
- End-to-end test workflow: runs real jobs through the image against a private
  test repo on pull requests, weekly and on demand (`.github/workflows/e2e.yml`).
- The docker compose plugin in the image is kept current: a daily workflow opens
  a pull request for each new compose release, and a merged bump is released as
  the next patch version, like runner base image bumps.
- SonarCloud analysis, with its Quality Gate badge in the README.
- Optional `CONFIG_FILE` (YAML) with settings per repo: `labels` and
  `max_concurrent`, for single repos or glob patterns. The environment stays
  the default for everything the file leaves out.
- Optional Prometheus metrics on `METRICS_PORT` (`/metrics`): free and busy
  slots, runners and jobs started and finished per repo, idle and failed
  runners, job wait time, queued jobs, GitHub API requests, errors and rate
  limit.

### Changed

- The runner's internal trace (`[RUNNER ...]`/`[WORKER ...]` lines, about 3,900
  per job) is no longer copied to the log; `RUNNER_TRACE=true` turns it back on.

## [0.1.0] - 2026-11-18

First release, extracted from a homelab setup that ran one shared runner for
ten personal repos.

### Added

- Dispatcher that polls all served repos (with ETags) for queued jobs and starts
  one just-in-time runner per job, oldest job first.
- `MAX_CONCURRENT`: global limit of jobs on the host, across all repos; each slot
  gets its own runner copy and an empty work directory.
- `REPOS=auto`: serve every private, non-archived repo the credential can see,
  refreshed every `DISCOVERY_INTERVAL`; `REPO_EXCLUDE` patterns.
- Public repos are refused unless `ALLOW_PUBLIC_REPOS=true`.
- Authentication with a PAT or a GitHub App (RS256 JWT without extra packages);
  secrets from `*_FILE`, removed from the environment before runners start.
- Heartbeat URL, text or JSON logs, removal of stale offline runners at start.
- Image on GHCR for amd64 and arm64, based on `ghcr.io/actions/actions-runner`,
  signed with cosign, with SBOM and provenance.
