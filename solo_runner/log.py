"""Minimal logging: one line per event, text or JSON, always flushed.

The runner's own output is passed through unchanged, so text lines use the
same UTC timestamp format as the runner.

With the web UI on, the last lines are also kept in memory (LogBuffer), so the
UI can show them without access to Docker's log files.
"""

import collections
import json
import sys
import threading
import time

_format = "text"
_lock = threading.Lock()


class LogBuffer:
    """The last `size` log lines, each with a sequence number, for the web UI.

    Readers ask for the lines after the last number they saw; `wait` blocks
    until a newer line exists (for the live stream).

    `first` is the number before the first line. setup() passes the time in
    milliseconds, so the numbers go on rising over a restart: a browser that
    reconnects asks for the lines after one of the previous run, and with
    numbers from 1 it would get nothing until the new run has passed it.
    """

    def __init__(self, size: int, first: int = 0):
        self._lines = collections.deque(maxlen=size)
        self._seq = first
        self._cond = threading.Condition()

    def add(self, source: str, text: str, fields: dict) -> None:
        with self._cond:
            self._seq += 1
            self._lines.append(
                {"seq": self._seq, "time": time.time(), "source": source, "text": text, "fields": fields}
            )
            self._cond.notify_all()

    @property
    def last_seq(self) -> int:
        with self._cond:
            return self._seq

    def since(self, seq: int = 0, limit: int = 0) -> list:
        """Lines with a sequence number above seq, oldest first; the newest `limit` if set."""
        with self._cond:
            lines = [line for line in self._lines if line["seq"] > seq]
        return lines[-limit:] if limit else lines

    def wait(self, seq: int, timeout: float) -> bool:
        """True as soon as a line newer than seq exists, False after timeout."""
        with self._cond:
            return self._cond.wait_for(lambda: self._seq > seq, timeout)


buffer = None  # LogBuffer while the web UI is on


def setup(fmt: str, buffer_lines: int = 0) -> None:
    global _format, buffer
    _format = fmt
    buffer = LogBuffer(buffer_lines, first=int(time.time() * 1000)) if buffer_lines else None


def log(message: str, **fields) -> None:
    now = time.gmtime()
    with _lock:
        if _format == "json":
            record = {"time": time.strftime("%Y-%m-%dT%H:%M:%SZ", now), "msg": message, **fields}
            sys.stdout.write(json.dumps(record, default=str) + "\n")
        else:
            extra = "".join(f" {key}={value}" for key, value in fields.items())
            sys.stdout.write(f"{time.strftime('%Y-%m-%d %H:%M:%SZ', now)} {message}{extra}\n")
        sys.stdout.flush()
    if buffer is not None:
        buffer.add("dispatcher", message, {key: str(value) for key, value in fields.items()})


def passthrough(line: str, **fields) -> None:
    """A line of runner output. In JSON mode it is wrapped, so every line stays valid JSON."""
    with _lock:
        if _format == "json":
            sys.stdout.write(json.dumps({"runner": line.rstrip("\n"), **fields}) + "\n")
        else:
            sys.stdout.write(line if line.endswith("\n") else line + "\n")
        sys.stdout.flush()
    if buffer is not None:
        buffer.add("runner", line.rstrip("\n"), {key: str(value) for key, value in fields.items()})
