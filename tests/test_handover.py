"""The token is not in /proc while jobs run (solo_runner/handover.py)."""

import os
import subprocess
import sys
import textwrap

import pytest

from solo_runner import handover
from solo_runner.config import load
from solo_runner.launcher import runner_env

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs /proc")
def test_the_initial_environment_has_no_secret_after_the_hand_over(tmp_path):
    # Runs the real exec; a stand-in for the dispatcher reports what it sees.
    (tmp_path / "solo_runner_main.py").write_text(
        textwrap.dedent("""
        import os, sys
        python = sys.executable
        from solo_runner import handover
        handover._command = lambda: [python, __file__]
        handover.hand_over()
        before = open(f"/proc/{os.getpid()}/environ").read()
        handover.take_over()
        print("s3cret" in before, os.environ["GITHUB_TOKEN"], os.environ["OTHER"], handover.FD_VARIABLE in os.environ)
        """)
    )
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": ROOT, "GITHUB_TOKEN": "s3cret", "OTHER": "x"}
    result = subprocess.run(
        [sys.executable, str(tmp_path / "solo_runner_main.py")], env=env, capture_output=True, text=True, timeout=30
    )
    assert result.stdout.split() == ["False", "s3cret", "x", "False"], result.stderr


def test_nothing_to_hide_starts_nothing():
    calls = []
    handover.hand_over({"GITHUB_TOKEN_FILE": "/run/secrets/token"}, execve=lambda *args: calls.append(args))
    handover.hand_over({handover.FD_VARIABLE: "3"}, execve=lambda *args: calls.append(args))
    assert calls == []


def test_as_pid_1_it_starts_under_tini(monkeypatch):
    monkeypatch.setattr(handover.os, "getpid", lambda: 1)
    monkeypatch.setattr(handover.shutil, "which", lambda name: "/usr/bin/tini")
    calls = []
    handover.hand_over({"A": "b"}, execve=lambda *args: calls.append(args))
    path, command, env = calls[0]
    assert path == "/usr/bin/tini" and command[1:] == ["--", sys.executable, "-m", "solo_runner"]
    handover.take_over(env)
    assert env == {"A": "b"}


def test_runners_get_no_secret():
    env = runner_env(load({"GITHUB_TOKEN": "t"}), {"HEARTBEAT_URL": "https://hc/secret", "GITHUB_TOKEN": "t", "A": "b"})
    assert "HEARTBEAT_URL" not in env and "GITHUB_TOKEN" not in env and env["A"] == "b"
