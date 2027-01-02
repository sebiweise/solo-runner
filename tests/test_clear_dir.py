"""Work directories are emptied, whoever owns what a job left there."""

import os
import shutil
import stat
import subprocess
from types import SimpleNamespace

import pytest

from solo_runner import launcher
from solo_runner.launcher import clear_dir


@pytest.fixture
def undeletable(tmp_path, monkeypatch):
    """A work directory with an entry rmtree cannot delete, like one of root."""
    work = tmp_path / "slot-0"
    (work / "root-owned").mkdir(parents=True)
    (work / "root-owned" / "secret").write_text("repo a")
    (work / "mine").write_text("x")
    monkeypatch.setattr(launcher.shutil, "rmtree", lambda path, ignore_errors=False: None)
    monkeypatch.setattr(launcher.os, "geteuid", lambda: 1001)
    return work


def test_sudo_removes_what_the_runner_user_cannot(undeletable, monkeypatch):
    monkeypatch.setattr(launcher.shutil, "which", lambda name: "/usr/bin/sudo")
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        return subprocess.run(args[2:], check=True)  # without sudo -n

    assert clear_dir(str(undeletable), run=run)
    assert calls == [["/usr/bin/sudo", "-n", "rm", "-rf", "--", str(undeletable / "root-owned")]]
    assert os.listdir(undeletable) == []


def test_leftovers_are_logged(undeletable, monkeypatch):
    monkeypatch.setattr(launcher.shutil, "which", lambda name: None)
    lines = []
    monkeypatch.setattr(launcher, "log", lambda message, **_: lines.append(message))
    assert not clear_dir(str(undeletable))
    assert len(lines) == 1 and "1 entries left" in lines[0]


def test_a_sudo_that_hangs_or_fails_is_not_fatal(undeletable, monkeypatch):
    monkeypatch.setattr(launcher.shutil, "which", lambda name: "/usr/bin/sudo")

    def hangs(args, timeout, **_):
        raise subprocess.TimeoutExpired(args, timeout)

    assert not clear_dir(str(undeletable), run=hangs)
    assert not clear_dir(str(undeletable), run=lambda args, **_: SimpleNamespace(returncode=1))


def test_read_only_directories_are_removed_without_following_links(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher.shutil, "which", lambda name: None)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("x")
    outside.chmod(0o755)
    work = tmp_path / "slot-0"
    module = work / "go" / "pkg" / "mod"
    module.mkdir(parents=True)
    (module / "file.go").write_text("x")
    (work / "go" / "link").symlink_to(outside)
    module.chmod(0o555)
    (work / "go" / "pkg").chmod(0o555)
    if os.geteuid() == 0:  # root deletes them anyway: make the first attempt fail
        rmtree, seen = shutil.rmtree, []
        monkeypatch.setattr(
            launcher.shutil, "rmtree", lambda path, **kwargs: rmtree(path, **kwargs) if seen else seen.append(path)
        )
    assert clear_dir(str(work))
    assert (outside / "keep").exists()
    assert stat.S_IMODE(outside.stat().st_mode) == 0o755
