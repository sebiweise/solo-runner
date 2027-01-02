"""Keep the secrets out of /proc, where a job could read them.

Removing a variable from os.environ keeps it from child processes, but not out
of /proc/<pid>/environ: that file shows the environment a process was started
with, for as long as it runs, to every process of the same user. With
RUNNER_ISOLATION=process, job steps are such processes. So before anything else
runs, the secrets go into a pipe and the process replaces itself (exec) with one
that was started without them. In the image this happens as PID 1, before tini,
because tini would keep its own copy of the environment.
"""

import ctypes
import json
import os
import shutil
import sys

from .config import SECRETS

FD_VARIABLE = "SOLO_RUNNER_SECRETS_FD"
# What a pipe takes without a reader. Keys and tokens are far below it.
PIPE_SIZE = 65536
_PR_SET_DUMPABLE = 4


def protect_memory() -> bool:
    """Make /proc/<pid>/mem and environ of this process unreadable for other
    processes of the same user (prctl, Linux). Children are not affected."""
    try:
        return ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_DUMPABLE, 0, 0, 0, 0) == 0
    except (AttributeError, OSError, TypeError):  # not Linux
        return False


def _command() -> list:
    command = [sys.executable, "-m", "solo_runner"]
    # As PID 1 this process would have to reap what jobs leave behind.
    tini = shutil.which("tini") if os.getpid() == 1 else None
    return [tini, "--", *command] if tini else command


def hand_over(env=None, execve=os.execve) -> None:
    """Replace this process with one whose initial environment has no secrets.
    Returns if there is nothing to hide (any more)."""
    env = os.environ if env is None else env
    if FD_VARIABLE in env:
        return
    secrets = {name: env[name] for name in SECRETS if env.get(name)}
    command = _command()
    if not secrets and command[0] == sys.executable:
        return
    clean = {name: value for name, value in env.items() if name not in secrets}
    data = json.dumps(secrets).encode()
    if len(data) > PIPE_SIZE:
        raise ValueError("the secrets in the environment are too long")
    reader, writer = os.pipe()
    os.write(writer, data)
    os.close(writer)
    os.set_inheritable(reader, True)
    clean[FD_VARIABLE] = str(reader)
    execve(command[0], command, clean)


def take_over(env=None) -> None:
    """Read what hand_over() left in the pipe back into env, for config.load()."""
    env = os.environ if env is None else env
    fd = env.pop(FD_VARIABLE, "")
    if fd.isdecimal():
        # Read to the end: tini has the same pipe open, and it must be empty.
        with os.fdopen(int(fd), "rb") as pipe:
            env.update(json.loads(pipe.read()))
