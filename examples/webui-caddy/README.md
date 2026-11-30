# Web UI behind Caddy

solo-runner with its [web UI](../../README.md#web-ui) behind
[Caddy](https://caddyserver.com): HTTPS, a password, and no port of
solo-runner itself published. Caddy is the only container with open ports,
and it never sees the GitHub token.

```bash
cp ../../.env.example .env          # GITHUB_TOKEN, LABELS, MAX_CONCURRENT, ...
cp caddy.env.example caddy.env
docker run --rm caddy:2-alpine caddy hash-password --plaintext 'your password'
# put the hash into caddy.env as WEBUI_PASSWORD_HASH='...' (single quotes),
# and set SITE_ADDRESS and TLS_MODE
docker compose up -d
```

Then open `https://<SITE_ADDRESS>/` and log in with `WEBUI_USER` and the
password.

- **LAN only** (`TLS_MODE=internal`): Caddy issues the certificate from its
  own authority, so the browser warns until you trust Caddy's root
  certificate (`docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt .`
  and import it). Publish the ports on the host's LAN address only (comment
  in `compose.yaml`).
- **Public domain** (`TLS_MODE=` your e-mail address): Caddy gets a Let's
  Encrypt certificate; ports 80 and 443 must be reachable from the internet
  and the domain must point to the host.
- **Another login**: instead of `basic_auth`, Caddy can ask a login service
  such as tinyauth or Authelia (`forward_auth`, commented out in the
  `Caddyfile`); add that service to `compose.yaml`.
- **Jobs that use Docker**: add the socket, work directory and `group_add`
  lines from the main [`compose.yaml`](../../compose.yaml) to the
  `solo-runner` service.

The proxy keeps everyone else out, but not the jobs: they run in the
solo-runner container and reach the web UI on `localhost` directly. See the
main README, [Security](../../README.md#security).

No proxy at all: publish the web UI on `127.0.0.1` and reach it through an
SSH tunnel, see [Getting to the web UI](../../README.md#getting-to-the-web-ui).
