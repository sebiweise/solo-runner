# Security policy

## Reporting a vulnerability

Please do **not** open a public issue. Use GitHub's private reporting instead:
*Security* tab → *Report a vulnerability*. You will get an answer within a
week. Fixes are released as a new patch version and noted in the changelog.

## Scope

In scope: the dispatcher (`solo_runner/`), the image as published on GHCR, the
example `compose.yaml` and the documented defaults.

Known and documented, not vulnerabilities: a job on a runner with the Docker
socket mounted has root on the host, and can read the container's
configuration including environment variables. The metrics endpoint and the
web UI (both off by default) answer without authentication, and every job can
read them on `localhost`, including the logs of other repos' runners; the web
UI is read-only and never shows tokens or keys. By default jobs run in
solo-runner's container and share its file system on parallel slots, and a
hostile job can get at the dispatcher's token through files or `sudo`. With
`RUNNER_ISOLATION=container` the dispatcher itself needs Docker (the socket or
a socket proxy) and is root-equivalent on the host; a socket proxy narrows but
does not remove that, and `JOB_DOCKER=host` gives every job the host's socket.
See the "Security" and "Runner isolation" sections of the README.

## Supported versions

Only the latest minor release gets fixes. The image follows the
`actions/runner` releases; run a recent tag.
