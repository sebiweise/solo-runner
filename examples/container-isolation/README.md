# One container per job, through a socket proxy

solo-runner with `RUNNER_ISOLATION=container`: every job runs in a fresh
container of its own, started from the solo-runner image and removed after
the job, instead of in solo-runner's own container. solo-runner talks to
Docker through [docker-socket-proxy](https://github.com/Tecnativa/docker-socket-proxy),
which passes on only the parts of Docker's API it needs. See the main README,
[Runner isolation](../../README.md#runner-isolation).

```bash
cp ../../.env.example .env     # GITHUB_TOKEN, LABELS, MAX_CONCURRENT, ...
docker compose up -d
docker compose logs solo-runner | grep "runner containers"   # "Docker 29.x, image ..."
```

While a job runs, `docker ps` on the host lists its container, named like the
runner (`solo-runner-<repo>-<time>-<slot>`).

## What the proxy protects, and what not

- solo-runner itself has no Docker socket. A bug in it, or something that
  gets into its container, can only use what the proxy allows: containers and
  images. No `exec` into other containers, no networks, volumes, swarm,
  secrets or system API.
- It is **not** a sandbox for solo-runner: whoever may create containers can
  create a privileged one that mounts the host's `/`. The proxy narrows the
  door, it does not lock it.
- Jobs get no Docker at all here (`JOB_DOCKER=none`, the default): they cannot
  reach the proxy (another network) and have no socket. That is what keeps
  them off the host.

## Jobs that use Docker

With `JOB_DOCKER: host`, every job container gets the **host's** Docker
socket (not the proxy: jobs need far more of the API, `build`, networks,
volumes). Every job is then root on the host, as in the default setup with
the socket mounted. Add to the `solo-runner` service:

```yaml
    environment:
      JOB_DOCKER: host
      # The host's docker group: getent group docker | cut -d: -f3
      JOB_DOCKER_GID: "988"
      WORK_DIR: /srv/solo-runner/work
    volumes:
      # A job's `docker run -v "$PWD:..."` is resolved on the host, so the work
      # directories are host directories at the same path. Create it once:
      # sudo install -d -o 1001 -g 1001 /srv/solo-runner/work
      - /srv/solo-runner/work:/srv/solo-runner/work
```

## Without the proxy

On a host of its own with nothing else on it, mounting the socket directly is
simpler and gives the same isolation between jobs: see the main
[`compose.yaml`](../../compose.yaml), "One container per job".
