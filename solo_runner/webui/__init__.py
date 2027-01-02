"""A small, read-only web UI: status, job history, checks, settings and live logs.

Off by default. With WEBUI_PORT set, the dispatcher serves the built frontend
(web/ in the repo, built into static/ by the Dockerfile) and a JSON API under
/api/. There is no login: put a reverse proxy with authentication in front,
and publish the port on 127.0.0.1 only. Jobs run in the same container and
can always read it on localhost, which is why nothing here can change
anything.
"""

import ipaddress
import json
import mimetypes
import os
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .. import log as logmod
from . import checks, state

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
# Live log streams hold a thread each; a few browser tabs need no more.
MAX_STREAMS = 8
KEEPALIVE = 15  # seconds between comments on an idle stream, so proxies keep it open

# Everything comes from this server; no inline script, no frames.
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)

FALLBACK = b"""<!doctype html><meta charset="utf-8"><title>solo-runner</title>
<p>The web UI frontend is not built. Run <code>npm ci &amp;&amp; npm run build</code> in <code>web/</code>,
or use the image. The API is at <a href="api/status">api/status</a>.</p>
"""


def host_allowed(host: str | None, names) -> bool:
    """True if a request's Host header is an IP address, localhost or one of names.

    Against DNS rebinding: a website can point its own name at this server's
    address, and a browser that has the site open then lets it read the answers
    as if they were its own. Such a request carries the site's name. Browsers
    always send a Host header, so one without it is no such request.
    """
    if host is None:
        return True
    try:
        name = (urllib.parse.urlsplit(f"//{host.strip()}").hostname or "").rstrip(".")
    except ValueError:
        return False
    if name == "localhost" or name in names:
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


class _Handler(BaseHTTPRequestHandler):
    server_version = "solo-runner"
    sys_version = ""  # no Python version in the Server header
    dispatcher = None
    files = {}  # static_files(): URL path -> (file, content type)
    streams = None  # threading.BoundedSemaphore

    # --- plumbing ---------------------------------------------------------

    def _common_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", CSP)

    def _send(self, status: int, body: bytes, content_type: str, cache: str = "no-store") -> None:
        self.send_response(status)
        self._common_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, data, status: int = 200) -> None:
        body = json.dumps(data, default=str, allow_nan=False).encode()
        self._send(status, body, "application/json; charset=utf-8")

    def log_message(self, format, *args):  # every poll of the UI is not worth a log line
        pass

    # --- routes -----------------------------------------------------------

    def do_HEAD(self):  # name required by BaseHTTPRequestHandler
        self.do_GET()

    def do_GET(self):  # name required by BaseHTTPRequestHandler
        if not host_allowed(self.headers.get("Host"), self.dispatcher.config.webui_hosts):
            text = b"solo-runner: this host name is not allowed. Add it to WEBUI_HOSTS (README, 'Web UI').\n"
            self._send(403, text, "text/plain; charset=utf-8")
            return
        url = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(url.query)
        path = url.path
        try:
            if path == "/api/status":
                self._json(state.status(self.dispatcher))
            elif path == "/api/history":
                self._json(state.history(self.dispatcher))
            elif path == "/api/checks":
                self._json(checks.run(self.dispatcher))
            elif path == "/api/config":
                self._json(state.config_view(self.dispatcher.config))
            elif path == "/api/logs":
                self._logs(query)
            elif path == "/api/logs/stream":
                self._stream(query)
            elif path.startswith("/api/"):
                self._json({"error": "not found"}, 404)
            else:
                self._static(path)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the browser went away

    def _int(self, query, name: str, default: int = 0) -> int:
        try:
            return max(0, int(query.get(name, [default])[0]))
        except ValueError:
            return default

    def _logs(self, query) -> None:
        buffer = logmod.buffer
        if buffer is None:
            self._json({"lines": [], "last_seq": 0})
            return
        lines = buffer.since(self._int(query, "after"), self._int(query, "limit"))
        self._json({"lines": lines, "last_seq": buffer.last_seq})

    def _stream(self, query) -> None:
        """Server-sent events: one `data:` per log line, newer than ?after= or Last-Event-ID."""
        buffer = logmod.buffer
        if buffer is None:
            self._json({"error": "no log buffer"}, 503)
            return
        if not self.streams.acquire(blocking=False):
            self._json({"error": f"at most {MAX_STREAMS} live log streams"}, 503)
            return
        try:
            after = self._int(query, "after")
            last_id = self.headers.get("Last-Event-ID", "")
            if last_id.isdigit():
                after = int(last_id)
            self.send_response(200)
            self._common_headers()
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            # nginx buffers responses unless told not to, which stalls the stream.
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.wfile.write(b"retry: 3000\n\n")
            self.wfile.flush()
            while not self.server.stopping.is_set():
                lines = buffer.since(after)
                for line in lines:
                    self.wfile.write(f"id: {line['seq']}\ndata: {json.dumps(line, default=str)}\n\n".encode())
                    after = line["seq"]
                if lines:
                    self.wfile.flush()
                elif not buffer.wait(after, KEEPALIVE):
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
        finally:
            self.streams.release()

    def _static(self, path: str) -> None:
        # Only files listed when the server started are served: the request
        # path is a key into that list and never becomes a file system path.
        relative = urllib.parse.unquote(path).lstrip("/") or "index.html"
        found = self.files.get(relative)
        if found is None:
            if relative == "index.html":
                self._send(200, FALLBACK, "text/html; charset=utf-8")
            else:
                self._send(404, b"not found", "text/plain; charset=utf-8")
            return
        full, content_type = found
        with open(full, "rb") as handle:
            body = handle.read()
        # Vite puts a content hash in every file name under assets/.
        cache = "public, max-age=31536000, immutable" if relative.startswith("assets/") else "no-cache"
        self._send(200, body, content_type, cache)


def static_files(static_dir: str) -> dict:
    """URL path ("assets/index-1a2b.js") -> (file, content type) for every file under static_dir.

    The frontend is built into the image and does not change while the
    dispatcher runs, so it is listed once. Symbolic links are not followed.
    """
    files = {}
    for folder, _dirs, names in os.walk(static_dir):
        for name in names:
            full = os.path.join(folder, name)
            if os.path.islink(full) or not os.path.isfile(full):
                continue
            relative = os.path.relpath(full, static_dir).replace(os.sep, "/")
            content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
            if content_type.startswith("text/") or content_type in ("application/javascript", "image/svg+xml"):
                content_type += "; charset=utf-8"
            files[relative] = (full, content_type)
    return files


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.stopping = threading.Event()

    def shutdown(self):
        self.stopping.set()
        super().shutdown()


def serve(dispatcher, addr: str, port: int, static_dir: str = STATIC_DIR) -> Server:
    """Serve the web UI in a daemon thread. Raises OSError if the port is taken."""
    handler = type(
        "Handler",
        (_Handler,),
        {
            "dispatcher": dispatcher,
            "files": static_files(static_dir),
            "streams": threading.BoundedSemaphore(MAX_STREAMS),
        },
    )
    server = Server((addr, port), handler)
    threading.Thread(target=server.serve_forever, name="webui", daemon=True).start()
    return server
