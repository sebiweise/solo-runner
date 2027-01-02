<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.svg">
    <img alt="solo-runner: ephemeral self-hosted GitHub Actions runners for every private repo of a personal account" src="docs/assets/banner-light.svg" width="100%">
  </picture>
</p>

[![CI](https://github.com/sebiweise/solo-runner/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/sebiweise/solo-runner/actions/workflows/ci.yml)
[![E2E](https://github.com/sebiweise/solo-runner/actions/workflows/e2e.yml/badge.svg?branch=main)](https://github.com/sebiweise/solo-runner/actions/workflows/e2e.yml)
[![Quality Gate](https://sonarcloud.io/api/project_badges/measure?project=sebiweise_solo-runner&metric=alert_status)](https://sonarcloud.io/summary/new_code?id=sebiweise_solo-runner)
[![Release](https://img.shields.io/github/v/release/sebiweise/solo-runner?sort=semver)](https://github.com/sebiweise/solo-runner/releases/latest)
[![Image](https://img.shields.io/badge/image-ghcr.io-blue?logo=docker)](https://github.com/sebiweise/solo-runner/pkgs/container/solo-runner)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue?logo=python)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**Self-hosted GitHub Actions runners for all the private repos of a personal
account, from one container, without a GitHub organisation.**

GitHub only offers shared runners to organisations: on a personal account a
runner belongs to exactly one repository. With ten repos that means ten
runners, all idle most of the time, all able to run a job at once on the same
small server. solo-runner turns that around. It watches every repo for queued
jobs and starts a fresh, single-use runner for whichever job has waited
longest, never more than `MAX_CONCURRENT` at a time.

```
          GitHub                                   your server (outbound HTTPS only)
 ┌──────────────────────┐                     ┌──────────────────────────────────────┐
 │ repo-a  job queued ──┼──── poll (ETag) ───►│ solo-runner                          │
 │ repo-b  job queued   │                     │  1. oldest matching job: repo-a      │
 │ repo-c  (idle)       │◄─ generate-jitconfig│  2. just-in-time runner for repo-a   │
 │                      │◄──── runs job ──────│  3. runner takes 1 job, then exits   │
 └──────────────────────┘                     │  4. clean up, next job (repo-b)      │
                                              └──────────────────────────────────────┘
```

The step-by-step flow is in [How it works](#how-it-works).

- **No organisation needed.** Works with repos owned by your user account.
- **One container.** `docker compose up -d` with a token. No Kubernetes, no
  cloud account, no webhook, no open port.
- **Global limit.** `MAX_CONCURRENT=1` means one job on this host at a time,
  across all repos. The rest wait in GitHub's queue, as they would for a busy
  runner.
- **Fresh runner per job.** Every job gets a just-in-time runner that GitHub
  removes after one job, and an empty work directory.
- **Finds your repos itself.** `REPOS=auto` serves every private repo the
  token can see. Public repos are refused by default.
- **PAT or GitHub App**, standard library Python only, amd64 and arm64.

## Contents

- [Security](#security) (read this first)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [Settings per repo](#settings-per-repo)
- [PAT or GitHub App](#pat-or-github-app)
- [Jobs that use Docker](#jobs-that-use-docker)
- [Runner isolation](#runner-isolation)
- [Monitoring](#monitoring)
- [Updating without killing jobs](#updating-without-killing-jobs)
- [Web UI](#web-ui)
- [Several hosts and scale set mode (experimental)](#several-hosts-and-scale-set-mode-experimental)
- [Bring your own runner image](#bring-your-own-runner-image)
- [How it works](#how-it-works)
- [How it compares](#how-it-compares)
- [Troubleshooting](#troubleshooting)

## Security

A self-hosted runner runs whatever code the workflow tells it to. Decide what
you trust before you start.

- **Private repos only.** On a public repo, a pull request from a fork can run
  its code on your runner. solo-runner skips public repos unless you set
  `ALLOW_PUBLIC_REPOS=true`, and logs a warning for each one it skips (once,
  when it first sees it). Public repos get GitHub-hosted runners for free
  anyway.
- **The Docker socket is root on the host.** Without it (the default), a job
  runs as the unprivileged `runner` user inside the container. With
  `/var/run/docker.sock` mounted, any job can start a privileged container and
  own the host. Only mount it on a machine that runs nothing else, such as a
  small VPS used for CI alone. Rootless Docker or Sysbox reduce the risk.
- **Jobs share solo-runner's container, unless each gets its own.** By
  default every job step runs inside solo-runner's container: jobs on
  parallel slots share its file system (`apt`, `/tmp`, the runner user's
  home), whatever a job installs stays until the container restarts, and jobs
  reach the dispatcher on `localhost`. With `RUNNER_ISOLATION=container` each
  job runs in a fresh container of its own that is removed afterwards
  ([Runner isolation](#runner-isolation)); solo-runner then needs Docker (the
  socket, or a socket proxy), which makes the dispatcher root-equivalent on
  the host, but the jobs get no Docker unless `JOB_DOCKER=host`.
- **Only container isolation keeps your token from jobs.** The dispatcher never
  passes `GITHUB_TOKEN`, the App key or `HEARTBEAT_URL` to a runner, and keeps
  them out of `/proc`. But by default (`RUNNER_ISOLATION=process`) jobs run in
  the dispatcher's container as the same user and may use `sudo`. A hostile job
  can read a secret mounted for `GITHUB_TOKEN_FILE`, or change the
  dispatcher's code and wait for a restart. With `RUNNER_ISOLATION=container`
  jobs have no access to either. A job with the Docker socket can always read
  the token (`docker inspect`). If you do not trust every workflow in the repos
  you serve, use `RUNNER_ISOLATION=container` without `JOB_DOCKER=host`. Prefer
  a GitHub App, whose tokens expire after an hour.
- **Least privilege.** A fine-grained PAT limited to the repos you want to
  serve, with *Administration: Read and write* and *Actions: Read*, and an
  expiry date.
- **Metrics are readable by every job.** With `METRICS_PORT` set, the
  dispatcher answers `GET /metrics` without authentication. Jobs run in the same
  container (unless `RUNNER_ISOLATION=container`), so any job can read it on
  `localhost`, and so can anything that reaches the published port. It contains the names of all served repos, how
  many jobs each one ran and is waiting for, their results, when the token
  expires, and API error counts; no tokens, job names or logs. Publish the port on `127.0.0.1` or a private network only
  (`127.0.0.1:9464:9464`), and leave `METRICS_PORT` unset if one repo must not
  learn the names of the others.
- **The web UI has no login and is readable by every job.** With
  `WEBUI_PORT` set, the dispatcher serves a read-only web UI without
  authentication. Like the metrics, any job can read it on `localhost` (not
  with `RUNNER_ISOLATION=container`), and so can anything that reaches the
  published port. It shows more than the
  metrics: the names of all served repos, queued job and workflow names, the
  dispatcher's log and the runners' console output (job names and results;
  not the output of job steps, which only GitHub has), the effective settings
  and the host's free disk space and memory. Tokens, the private key and the
  `HEARTBEAT_URL` are never shown. Publish the port on `127.0.0.1` only and
  put a reverse proxy with authentication in front (Caddy, Traefik or nginx
  with basic auth, tinyauth, Authelia, ...); leave `WEBUI_PORT` unset if one
  repo must not see the logs of another. A proxy does not protect against
  jobs, which reach the port directly. Nothing in the web UI can change
  anything: it only answers `GET` requests.
- **Shared tool cache.** The optional `toolcache` volume is shared between
  repos. Leave it out if one repo must not see what another one installed.
- **The config file is readable by jobs.** A `CONFIG_FILE` mounted into the
  container can be read by every job, like any other file there. It holds
  repo names, labels and limits only; never put a token or other secret in
  it. Mount it read-only (`:ro`), so a job cannot change the settings of other
  repos for the next start.
- **Scale set mode matches labels differently.** With `MODE=scaleset`, GitHub
  decides which jobs a runner gets, not solo-runner: every job whose labels are
  all among the runner's labels can land on it, so `runs-on: self-hosted`
  alone matches even when `LABELS` is set, and so does `runs-on:` with the
  `RUNNER_NAME_PREFIX` (the scale set's name). If other self-hosted runners
  serve the same repos, give their jobs a label this host does not have. The
  dispatcher also holds a short-lived Actions service token per repo (about
  16 minutes) in memory; like `GITHUB_TOKEN`, it is never passed to runners.

Report vulnerabilities as described in [SECURITY.md](SECURITY.md).

## Quick start

1. **Token.** GitHub → Settings → Developer settings → Fine-grained tokens →
   Generate. *Repository access*: only the private repos to serve.
   *Repository permissions*: **Administration: Read and write** (registers the
   runners) and **Actions: Read** (finds queued jobs).
2. **Start it** on a Linux host with Docker:
   ```bash
   mkdir solo-runner && cd solo-runner
   curl -fsSLO https://raw.githubusercontent.com/sebiweise/solo-runner/main/compose.yaml
   curl -fsSL https://raw.githubusercontent.com/sebiweise/solo-runner/main/.env.example -o .env
   chmod 600 .env && vi .env        # GITHUB_TOKEN=..., LABELS=solo
   docker compose up -d
   docker compose logs -f           # "serving N repos"
   ```
3. **Point a workflow at it.** A job is taken when every label it asks for is
   one the runner has, including all of `LABELS`:
   ```yaml
   jobs:
     build:
       runs-on: [self-hosted, solo]   # or just: solo
   ```
   To move repos without touching workflows, use a repository variable with a
   fallback, `runs-on: ${{ vars.LINUX_RUNNER || 'ubuntu-latest' }}`, and set
   `LINUX_RUNNER=solo` in each repo that should use the runner. Deleting the
   variable sends its jobs back to GitHub.

Within `POLL_INTERVAL` seconds of a push, the log shows
`owner/repo: next job ...` and `started runner ...`.

## Configuration

All settings are environment variables. Secrets can also be read from a file
with the `_FILE` suffix (`GITHUB_TOKEN_FILE`, `GITHUB_APP_PRIVATE_KEY_FILE`).

| Variable | Default | Meaning |
| --- | --- | --- |
| `GITHUB_TOKEN` | – | Fine-grained or classic PAT. `ACCESS_TOKEN` works too. |
| `GITHUB_APP_ID` | – | GitHub App instead of a PAT, with `GITHUB_APP_PRIVATE_KEY_FILE`. |
| `GITHUB_APP_INSTALLATION_ID` | auto | Only needed if the app has more than one installation. |
| `REPOS` | `auto` | `auto`, or a list of `owner/repo` separated by spaces or commas. |
| `REPO_EXCLUDE` | – | Glob patterns matched against `owner/repo` and `repo`, e.g. `*-archive`. Upper and lower case do not matter. |
| `ALLOW_PUBLIC_REPOS` | `false` | Serve public repos too. Read [Security](#security) first. |
| `LABELS` | – | Extra labels. Jobs must ask for all of them (strongly recommended, so the runner only takes jobs meant for it). `self-hosted`, `linux` and the architecture (`x64`/`arm64`) are always set. |
| `MAX_CONCURRENT` | `1` | Jobs running at the same time on this host, across all repos. |
| `POLL_INTERVAL` | `30` | Seconds between two scans (minimum 5). |
| `IDLE_TIMEOUT` | `300` | Seconds a runner waits for its job before it is removed. |
| `DISCOVERY_INTERVAL` | `600` | Seconds between two reads of the repo list. |
| `HEARTBEAT_URL` | – | URL fetched after each successful scan, at most once a minute. |
| `METRICS_PORT` | – | Serve Prometheus metrics on this port at `/metrics`. Off when unset. See [Monitoring](#monitoring). |
| `METRICS_ADDR` | `0.0.0.0` | Address the metrics endpoint listens on inside the container. |
| `WEBUI_PORT` | – | Serve the read-only [web UI](#web-ui) on this port. Off when unset. No login: read [Security](#security) first. |
| `WEBUI_ADDR` | `0.0.0.0` | Address the web UI listens on inside the container. |
| `WEBUI_HOSTS` | – | Host names the web UI answers to, separated by spaces or commas. IP addresses and `localhost` always work; any other name, e.g. of a reverse proxy, must be listed. |
| `WEBUI_LOG_LINES` | `2000` | Log lines the web UI keeps in memory (100 to 100000). |
| `RUNNER_ISOLATION` | `process` | `process`: jobs run in solo-runner's container. `container`: each job in a fresh container of its own. See [Runner isolation](#runner-isolation). |
| `RUNNER_IMAGE` | the running release | `container` only: image of the job containers, e.g. your own (see [Bring your own runner image](#bring-your-own-runner-image)). Required for builds without a release version. |
| `RUNNER_IMAGE_PULL` | `missing` | `container` only: `missing` pulls `RUNNER_IMAGE` only if the host does not have it, `always` asks the registry before every job. Use `always` for a tag that moves, like `:latest`. |
| `JOB_DOCKER` | `none` | `container` only: `host` mounts the host's Docker socket into every job container. Read [Security](#security) first. |
| `JOB_DOCKER_SOCKET` | `/var/run/docker.sock` | `container` only: path of the Docker socket **on the host**, for `JOB_DOCKER=host`. |
| `JOB_DOCKER_GID` | of the mounted socket | `container` only: the host's docker group, for `JOB_DOCKER=host` when solo-runner reaches Docker through a proxy. |
| `JOB_TOOLCACHE_VOLUME` | – | `container` only: a named volume for `actions/setup-*` installs, shared by the job containers. |
| `JOB_CPUS`, `JOB_MEMORY` | – | `container` only: limits per job container (`--cpus 1.5`, `--memory 2g`). |
| `JOB_NETWORK` | `bridge` | `container` only: Docker network of the job containers. |
| `DOCKER_HOST` | the socket | `container` only: how solo-runner reaches Docker, e.g. `tcp://socket-proxy:2375`. |
| `LOG_FORMAT` | `text` | `text` or `json` (one object per line, runner output included). |
| `RUNNER_TRACE` | `false` | Also log the runner's internal trace (`[RUNNER ...]`/`[WORKER ...]` lines, thousands per job). For debugging the runner itself. |
| `RUNNER_NAME_PREFIX` | `solo-runner` | Runner names are `<prefix>-<repo>-<time>-<slot>`, with a long repo name cut so that they fit GitHub's 64 characters. At most 40 letters, digits, `.`, `_` and `-`. Give each host its own prefix if several run against the same repos. |
| `WORK_DIR` | `/srv/solo-runner/work` | Job work directories, one per slot, emptied after every job. |
| `RUNNER_DIR` | `/home/runner` | Where the runner installation lives (for custom images). |
| `GITHUB_API_URL` | `https://api.github.com` | For GitHub Enterprise Server. |
| `CONFIG_FILE` | – | Optional YAML file with [settings per repo](#settings-per-repo). |
| `MODE` | `poll` | `poll`, or `scaleset` for the experimental [scale set mode](#several-hosts-and-scale-set-mode-experimental), which lets several hosts serve the same repos without starting two runners for one job. |

**Rate limit.** Each scan costs about two requests per repo, but unchanged
answers come back as `304 Not Modified`, which GitHub does not count. Ten repos
at `POLL_INTERVAL=30` stay far below the 5,000 requests per hour of a PAT.
With many repos, raise `POLL_INTERVAL` or exclude repos without workflows.
When GitHub does refuse a request for its rate limit, solo-runner sends nothing
until the time GitHub names (at most an hour); running jobs are not affected.

## Settings per repo

The environment variables apply to every repo. To give single repos their own
labels or their own limit, write a `config.yaml` and point `CONFIG_FILE` at it:

```yaml
# config.yaml: only what differs from the environment
repos:
  me/heavy-build:          # owner/repo
    max_concurrent: 1      # never more than one job of this repo at a time
    labels: [solo, bigdisk]
  "*-sandbox":             # glob, matched against owner/repo and repo
    labels: [sandbox]      # quote patterns that start with *
```

```yaml
# compose.yaml
    environment:
      CONFIG_FILE: /etc/solo-runner/config.yaml
    volumes:
      - ./config.yaml:/etc/solo-runner/config.yaml:ro
```

- **`labels`** replaces `LABELS` for the repo: the runner registers with
  `self-hosted`, `linux`, the architecture and these labels, and takes only jobs
  that ask for all of them.
- **`max_concurrent`** limits how many runners the repo gets at once. The
  global `MAX_CONCURRENT` still applies on top, so a value above it has no
  effect. While a repo is at its limit, its jobs wait and younger jobs of other
  repos go first.
- A setting left out keeps the value from the environment. Which repos are
  served is still decided by `REPOS` and `REPO_EXCLUDE` alone; an entry that
  matches no served repo is logged.
- Keys are compared without case. If several entries match a repo, the first
  one in the file wins. Unknown keys are an error, so a typo stops the start
  instead of being ignored.
- The file is read once at start: `docker compose restart` after a change.

The dispatcher has no dependencies besides Python, so it reads a strict subset
of YAML: mappings, lists (`[a, b]` or `- a` lines), quoted and plain values and
comments. Anchors, multi-line strings and the like are refused with a line
number; what it accepts means the same in any YAML parser.

## PAT or GitHub App

**Fine-grained PAT**: simplest. It sees exactly the repos you select, and
`REPOS=auto` serves those. It expires: put a reminder in your calendar.

**GitHub App**: tokens are short-lived and the app is not tied to your user
session.

1. Settings → Developer settings → GitHub Apps → New GitHub App. Name it, set
   any homepage URL, **untick Webhook → Active**.
2. *Repository permissions*: **Administration: Read and write**,
   **Actions: Read**. *Where can this app be installed*: only this account.
3. Create it, note the **App ID**, and generate a **private key** (`.pem`).
4. *Install App* → your account → only the repos to serve.
5. Mount the key and configure:
   ```yaml
   environment:
     GITHUB_APP_ID: "123456"
     GITHUB_APP_PRIVATE_KEY_FILE: /run/secrets/app.pem
   volumes:
     - ./app.pem:/run/secrets/app.pem:ro   # readable by uid 1001
   ```

## Jobs that use Docker

Many workflows run `docker build`, `docker run`, `docker compose` or use
`services:`. The image contains the Docker CLI, buildx and the compose plugin
(and the GitHub CLI `gh`, as on GitHub-hosted runners);
to use the host's daemon:

```yaml
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
      - /srv/solo-runner/work:/srv/solo-runner/work
    group_add:
      - "999"   # getent group docker | cut -d: -f3
```

```bash
sudo install -d -o 1001 -g 1001 /srv/solo-runner/work
```

The work directory is mounted at the **same path** inside and outside the
container: the host's daemon resolves a job's `docker run -v "$PWD:/src"`
against the host's file system. Jobs with a `container:` key do not work this
way (the runner mounts its own `externals` directory, which exists only inside
the container); keep those on GitHub-hosted runners.

Disk fills up with images. A daily cron job helps:

```bash
17 4 * * * docker system prune -af --filter until=72h >/dev/null
```

## Runner isolation

By default (`RUNNER_ISOLATION=process`) the runner is a process in
solo-runner's own container, and so is every job step. That needs nothing
but the container, but jobs on parallel slots (`MAX_CONCURRENT` above 1) share
its file system: two jobs running `sudo apt-get install` at the same time
fail with `Could not get lock /var/lib/apt/lists/lock`, files in `/tmp` and
the runner user's home are seen by the next job, and what a job installs with
`apt` stays until the container is recreated.

With `RUNNER_ISOLATION=container`, solo-runner starts **one container per
job** from `RUNNER_IMAGE` (by default the release you run) and removes it
after the job, as GitHub-hosted runners do with their VMs:

- a fresh file system per job: `apt`, `/tmp` and the home directory are the
  job's own, nothing carries over;
- a network namespace of its own: jobs no longer reach the dispatcher, the
  web UI or the metrics on `localhost`;
- limits per job with `JOB_CPUS` and `JOB_MEMORY`;
- no Docker for jobs unless `JOB_DOCKER=host`.

solo-runner needs Docker for this, in one of two ways:

**The socket, directly.** The simplest way, fine on a host that runs nothing
but CI (`compose.yaml`, "One container per job"):

```yaml
    environment:
      RUNNER_ISOLATION: container
      JOB_TOOLCACHE_VOLUME: solo-runner-toolcache
    volumes:
      - /var/run/docker.sock:/var/run/docker.sock
    group_add:
      - "999"   # getent group docker | cut -d: -f3
```

**A socket proxy.** solo-runner gets only the parts of Docker's API it needs
(containers and images) through
[docker-socket-proxy](https://github.com/Tecnativa/docker-socket-proxy), on a
network of their own: [`examples/container-isolation`](examples/container-isolation).
This narrows what the dispatcher can do, but does not make it safe: whoever
may create containers can create a privileged one.

Jobs that use Docker set `JOB_DOCKER=host`: every job container then gets the
host's socket (`JOB_DOCKER_SOCKET`) and docker group (`JOB_DOCKER_GID`), and
its work directory as a host directory at the same path under `WORK_DIR`,
which solo-runner must have mounted at that path to prepare and empty it (see
above). Jobs with a `container:` key still do not work.

Each job container is named like its runner and labelled
`io.github.sebiweise.solo-runner.prefix=<RUNNER_NAME_PREFIX>`; solo-runner
removes the ones a crash left behind when it starts. Starting a container
costs a second or two per job. A custom `RUNNER_IMAGE` needs the runner in
`RUNNER_DIR` and its `run.sh` (the image's entrypoint is replaced).

Docker keeps the image it has for a tag. If `RUNNER_IMAGE` is a tag that moves
(`my-runner:latest`), set `RUNNER_IMAGE_PULL=always`, or the jobs stay on the
version of the first pull until GitHub refuses its runner as too old. If the
registry does not answer, the job runs in the local image and the log says so.
Old versions stay on the host until you delete them (`docker image prune`).

## Monitoring

- **Logs**: `docker compose logs`. `LOG_FORMAT=json` for Loki, Elastic and the
  like.
- **Heartbeat**: create a heartbeat monitor (Better Stack, Healthchecks.io,
  Uptime Kuma push monitor, ...) with a 5-minute period and set
  `HEARTBEAT_URL`. It goes quiet when the container is down or hung, or when
  GitHub rejects the token.
- **Watchdog**: if the main loop has not finished a round for 10 minutes (or
  10 `POLL_INTERVAL`s), solo-runner waits for running jobs and then exits with
  code 1. Keep `restart: unless-stopped` (as in `compose.yaml`) so Docker
  starts it again.
- **Prometheus**: set `METRICS_PORT=9464`, publish the port (see the comment
  in `compose.yaml`) and scrape `http://<host>:9464/metrics`. Read the
  [Security](#security) note first.

| Metric | Type | Meaning |
| --- | --- | --- |
| `solo_runner_slots_max`, `_busy`, `_free` | gauge | `MAX_CONCURRENT`, runners that exist now, slots left. |
| `solo_runner_draining` | gauge | 1 while [draining](#updating-without-killing-jobs). |
| `solo_runner_repos_served` | gauge | Repos being polled. |
| `solo_runner_jobs_queued{repo}` | gauge | Matching queued jobs in the last scan, also while all slots are busy. |
| `solo_runner_last_scan_timestamp_seconds` | gauge | Last scan in which every repo answered. |
| `solo_runner_runners_started_total{repo}` | counter | Just-in-time runners registered. |
| `solo_runner_jobs_started_total{repo}` | counter | Jobs a runner picked up. |
| `solo_runner_jobs_finished_total{repo}` | counter | Jobs whose runner exited after running them, whatever their result. |
| `solo_runner_job_results_total{repo,result}` | counter | The same jobs by result: `succeeded`, `failed`, `canceled`, or `unknown` if the runner printed none. |
| `solo_runner_job_duration_seconds` | histogram | Time from a runner starting its job to the runner's exit. |
| `solo_runner_runners_idle_total{repo}` | counter | Runners removed after `IDLE_TIMEOUT` without a job. |
| `solo_runner_runner_errors_total{repo}` | counter | Runners that failed to register or start, or ended without taking a job. |
| `solo_runner_job_wait_seconds` | histogram | Time from a job being queued to a runner being started for it. |
| `solo_runner_github_requests_total{status}` | counter | API requests by HTTP status (`304` = cached, free) or `network`. |
| `solo_runner_github_errors_total{status}` | counter | Failed API requests (status 400 and above, or `network`). |
| `solo_runner_github_rate_limit_remaining` | gauge | `X-RateLimit-Remaining` of the last answer. |
| `solo_runner_token_expiration_timestamp_seconds` | gauge | When the PAT expires. Missing for a GitHub App and for tokens without an expiry date. |
| `solo_runner_info{version}` | gauge | Always 1. |

Example alerts: `time() - solo_runner_last_scan_timestamp_seconds > 600`
(dispatcher stuck or token rejected), `rate(solo_runner_github_errors_total[15m]) > 0`,
`histogram_quantile(0.9, rate(solo_runner_job_wait_seconds_bucket[1h])) > 1800`
(jobs wait long: raise `MAX_CONCURRENT`),
`solo_runner_token_expiration_timestamp_seconds - time() < 14 * 86400`
(create a new token).

## Updating without killing jobs

`docker compose up -d` with a new image stops the container, and with it the
jobs that are running. To let them finish first, drain solo-runner:

```bash
docker compose pull
docker compose kill -s SIGUSR1 solo-runner       # no new jobs from now on
docker compose logs -f --since 10s solo-runner   # wait for "drained: ...", then Ctrl+C
docker compose up -d
```

Runners without a job are removed at once, running jobs go on to their end.
Jobs queued meanwhile wait at GitHub and run after the update. solo-runner does
not exit by itself, because Docker would then start the old image again. A
second SIGUSR1 takes it back to work. The web UI and the metric
`solo_runner_draining` show the state.

## Web UI

A small, read-only status page, off by default. Set `WEBUI_PORT=8080`,
publish the port on `127.0.0.1` (see the comment in `compose.yaml`) and open
it through an SSH tunnel, or put it behind your reverse proxy, also under a
sub-path ([Getting to the web UI](#getting-to-the-web-ui)). Read the
[Security](#security) note first: there is no login.

- **Overview**: slots and what each runner does (registering, waiting for its
  job, running which job, for how long), waiting jobs per repo, the API rate
  limit, the last full scan, free disk space and memory, and the current
  problems.
- **Repos**: every served repo with its runner labels, its limit from the
  config file, waiting, running, finished and idle runners, and whether it
  answers; queued jobs that are not taken because of their labels, with the
  reason; public repos that were skipped.
- **History**: the last 100 finished runners with the job's result
  (succeeded, failed, canceled, no job), how long the job waited and ran.
- **Logs**: the dispatcher's log and the runners' output, live, with a filter
  by text, source and slot, and a download. Only the last `WEBUI_LOG_LINES`
  lines since the container started; older ones are in `docker logs`.
- **Health**: checks for what is valid but wrong or about to break: a token
  that expires within 14 days, repos that do not answer, runners that fail to
  register (missing permission), queued jobs nobody takes, config file
  entries that match no repo, a failing heartbeat, a stuck main loop, a
  Docker socket the runner user cannot use, a `WORK_DIR` that is not
  mounted from the host while jobs can use Docker, a disk that is getting
  full.
  Below them the effective settings (secrets hidden) and where each came from.

Invalid settings still stop solo-runner before the web UI starts; those
errors are in `docker logs`. The web UI needs no Docker socket, volume or
extra permission: everything comes from the dispatcher itself. The JSON
behind it is at `/api/status`, `/api/history`, `/api/checks`, `/api/config`
and `/api/logs` (`/api/logs/stream` for server-sent events), for scripts.

### Getting to the web UI

The web UI has no login, so do not publish its port to the network. Two ways
to reach it from your own computer are below.

It answers only to IP addresses, `localhost` and the names in `WEBUI_HOSTS`,
so that a website you have open cannot read it through your browser (DNS
rebinding). If you see `this host name is not allowed`, add the name that
arrives at solo-runner to `WEBUI_HOSTS`, without `https://` and port. Behind a
reverse proxy that is usually the name in the browser; nginx sends the name from
`proxy_pass` unless you set the `Host` header.

**SSH tunnel** (nothing else to run, nothing open but SSH). Publish the port
on the server's loopback address only, as in `compose.yaml`:

```yaml
    ports:
      - "127.0.0.1:8080:8080"
```

and forward a local port to it over SSH, from your computer:

```bash
ssh -N -L 8080:127.0.0.1:8080 you@server
```

Open `http://localhost:8080/` while the command runs; `Ctrl+C` closes the
tunnel. `127.0.0.1` in the command is the server's own loopback address, as
seen from the server. If port 8080 is taken on your computer, pick another
local port (`-L 18080:127.0.0.1:8080`, then `http://localhost:18080/`). This
works with the OpenSSH client of Linux, macOS and Windows 10/11; in PuTTY it
is *Connection → SSH → Tunnels* (source port `8080`, destination
`127.0.0.1:8080`). For a shorter command, add the forward to `~/.ssh/config`:

```
Host solo-runner
    HostName server.example.com
    User you
    LocalForward 8080 127.0.0.1:8080
```

and run `ssh -N solo-runner`. SSH does the authentication (your key) and the
encryption; whoever can log in to the server can see the web UI, nobody else.

**Reverse proxy with a password** (always on, also from a phone): put HTTPS
and a login in front. [`examples/webui-caddy`](examples/webui-caddy) is a
complete Compose file with [Caddy](https://caddyserver.com): basic auth (or a
login service such as tinyauth or Authelia), a certificate from Let's
Encrypt or for the LAN, and no port of solo-runner published.

Neither keeps jobs out: they reach the web UI on `localhost` in the container
(see [Security](#security)).

## Several hosts and scale set mode (experimental)

In the default mode (`MODE=poll`), every host sees the same queued jobs. Two
hosts serving the same repos can both start a runner for one job; the second
one waits `IDLE_TIMEOUT` and is removed. That costs a slot for a few minutes,
never a job, but it is wasted capacity. With one host, nothing changes.

`MODE=scaleset` uses GitHub's runner scale sets instead, the API behind
actions-runner-controller:

- Each host keeps one scale set per repo, named after its
  `RUNNER_NAME_PREFIX`, with the runner labels. **Give every host its own
  prefix.** If two hosts share one, the one started last takes the scale sets
  over, and the other logs that its set is used by another host.
- Instead of polling, the host holds one long poll per repo and tells GitHub
  how many slots are free. GitHub assigns each job to exactly one scale set,
  so no two hosts start a runner for the same job. A job a host does not start
  within 5 minutes is taken back and assigned again, possibly to another host.
- Every set is told the same free capacity, so a host can be assigned more
  jobs than it has slots; they wait locally, and a free slot goes to the repo
  with the oldest waiting job, as in polling mode. A changed capacity reaches
  GitHub with the next long poll (at most about 50 seconds).
- On a clean shutdown the sets are deleted, so jobs stay queued until a host
  is back. After a crash, the next start rebuilds them.
- Labels are matched by GitHub; see [Security](#security) for how that
  differs from polling mode.

`max_concurrent` per repo from the [config file](#settings-per-repo) is
honoured; labels per repo become the labels of that repo's scale set. The mode
needs the same token permissions as polling mode. It is experimental: the scale
set API is in preview and may change. What it relies on was tested against
GitHub; see [the proposal](docs/proposals/runner-scale-sets.md).

## Bring your own runner image

The bundled image is the official `ghcr.io/actions/actions-runner` plus
Python, the Docker compose plugin and the GitHub CLI (`gh`). Like that image, it has far fewer tools
than GitHub's hosted runners: install what a job needs in the workflow
(`sudo apt-get install -y ...` or a `setup-*` action), so it keeps working on
`ubuntu-latest` too. If your jobs need more preinstalled tools, build on another runner
image and copy the dispatcher in:

```dockerfile
FROM your/runner-image:tag
COPY --from=ghcr.io/sebiweise/solo-runner:0.7 /opt/solo-runner /opt/solo-runner
ENV PYTHONPATH=/opt/solo-runner RUNNER_DIR=/actions-runner
ENTRYPOINT ["python3", "-m", "solo_runner"]
```

It needs `python3` (3.10 or later) and the runner's `run.sh` in `RUNNER_DIR`.
With `RUNNER_ISOLATION=container`, the job containers can come from another
image than the dispatcher: set `RUNNER_IMAGE` to any runner image with
`run.sh` in `RUNNER_DIR` (it does not need Python).

## How it works

One cycle, from a queued job to a clean slot:

```mermaid
sequenceDiagram
    autonumber
    participant GH as GitHub<br>(your private repos)
    participant SR as solo-runner<br>(your server)
    participant R as Just-in-time runner<br>(one per job)
    Note over GH,SR: Every connection goes out from your server (HTTPS).<br>No webhook, no open port.
    SR->>GH: Any queued jobs? (poll every repo, with ETag)
    GH-->>SR: repo-a: job queued, repo-b: job queued
    Note over SR: Pick the oldest matching job (repo-a),<br>if a slot is free (MAX_CONCURRENT)
    SR->>GH: generate-jitconfig for repo-a
    GH-->>SR: single-use runner config
    SR->>R: start runner in a free slot
    R->>GH: take one job and run it
    R-->>SR: exit after that one job
    Note over SR: Delete runner, empty work directory,<br>then the next job (repo-b)
```

## How it compares

| Project | Fits when |
| --- | --- |
| [actions-runner-controller](https://github.com/actions/actions-runner-controller) | You run Kubernetes. |
| [GARM](https://github.com/cloudbase/garm) | You want VMs or LXD instances per job, across clouds. |
| [terraform-aws-github-runner](https://github.com/github-aws-runners/terraform-aws-github-runner) | You run on AWS. |
| [myoung34/docker-github-actions-runner](https://github.com/myoung34/docker-github-actions-runner) | One runner per repo is fine, without a shared limit. |
| [scalerunnergh](https://github.com/emon5122/scalerunnergh) | You prefer Go and runner scale sets, and list your repos by hand. |
| **solo-runner** | One small host, many personal repos, one container, minimal setup. |

## Troubleshooting

- **Job stays "Queued"**: the job's `runs-on` asks for a label solo-runner does
  not have, or misses one of `LABELS` (logged once as `queued job ... not
  taken`); the
  repo is public, archived, excluded or not visible to the token (see the
  `serving N repos` line); all slots are busy; or the repo is at its
  `max_concurrent` from the config file, or has its own `labels` there.
- **`HTTP 401` / `403`**: the token expired or lacks a permission. `403` with
  "rate limit": raise `POLL_INTERVAL`.
- **`N failed runners in a row, next try in ...`**: runners for this repo cannot
  register (see the error above it, often a missing *Administration: Read and
  write*) or end before they take a job. The pause starts at 30 seconds and
  doubles up to 15 minutes; other repos are not affected. `GitHub refuses this
  runner version as too old`: update the image.
- **`no job after 300s, stopping runner`**: the job was cancelled, or another
  runner took it. Harmless.
- **`Permission denied` under `/srv/solo-runner/work`**: the directory on the
  host must belong to uid 1001.
- **`could not empty /srv/solo-runner/work/slot-N`**: a job left files of root
  there (`docker run -v "$PWD:..."` without `--user`, `sudo`), and the image has
  no `sudo` to delete them. Delete them on the host, and install `sudo` in a
  custom image.
- **`permission denied ... docker.sock`**: `group_add` must be the host's
  docker group id.
- **`Could not get lock /var/lib/apt/lists/lock`** with `MAX_CONCURRENT`
  above 1: two jobs ran `apt-get` at the same time in solo-runner's container.
  `RUNNER_ISOLATION=container` gives each job its own
  ([Runner isolation](#runner-isolation)).
- **Leftover offline runners** in a repo's settings: removed automatically at
  the next start if this host (its `RUNNER_NAME_PREFIX`) named them.

## Development

```bash
pip install pytest ruff
pytest -q
ruff check . && ruff format --check .
docker build -t solo-runner:dev .
```

The web UI's frontend is in `web/` (Preact, TypeScript, Vite; build-time
only, the image contains just the built files):

```bash
cd web
npm ci
npm run dev        # with made-up data from web/mock/
SOLO_RUNNER_URL=http://localhost:8080 npm run dev   # against a running solo-runner
npm run typecheck && npm test && npm run build      # build: into solo_runner/webui/static
```

An end-to-end test runs real jobs through the image against a private test
repo; see [CONTRIBUTING.md](CONTRIBUTING.md#end-to-end-test).

See [CONTRIBUTING.md](CONTRIBUTING.md). Releases: [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE)
