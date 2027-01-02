"""Scale set mode gets over broken answers, expired sessions and slow shutdowns."""

import http.client
import threading
import time

import pytest
from test_dispatcher import wait_until
from test_scaleset import FakeService, Resp, jobs_message, make_dispatcher, service

from solo_runner import scaleset_mode
from solo_runner.github import GitHubError
from solo_runner.scaleset_mode import Listener


@pytest.fixture
def listening(tmp_path):
    """start(service) -> a running Listener that retries at once."""
    dispatcher, _ = make_dispatcher(tmp_path)
    dispatcher.config.poll_interval = 0.01
    listeners = []

    def start(svc):
        listener = Listener(dispatcher, "me/a", svc)
        listeners.append(listener)
        listener.start()
        return listener

    yield start
    for listener in listeners:
        listener.close()


def failing_once(svc, error):
    poll, errors = svc.get_message, [error]

    def get_message(*args):
        if errors:
            raise errors.pop()
        return poll(*args)

    svc.get_message = get_message
    return svc


def test_a_broken_answer_is_a_github_error():
    svc, _ = service({})

    class Broken(Resp):
        def read(self):
            raise http.client.IncompleteRead(b"{", 10)

    svc._open = lambda req, timeout: Broken(200, None)
    with pytest.raises(GitHubError, match="IncompleteRead") as err:
        svc._http("GET", "https://queue.example/messages?token=secret")
    assert "secret" not in str(err.value)


@pytest.mark.parametrize("error", [http.client.IncompleteRead(b"", 1), AttributeError("odd"), OSError("reset")])
def test_a_listener_survives_any_error(listening, error):
    svc = failing_once(FakeService([jobs_message(1, ("JobAssigned", "j1", "1"))]), error)
    listener = listening(svc)
    assert wait_until(lambda: listener.counts()[0] == 1)
    assert [call[0] for call in svc.calls].count("session") == 1  # the session is kept


def test_an_expired_session_is_replaced(listening):
    svc = failing_once(FakeService(), GitHubError("refresh session: HTTP 401", 401))
    listening(svc)
    assert wait_until(lambda: [call[0] for call in svc.calls].count("session") == 2)
    assert [call[0] for call in svc.calls] == ["ensure", "session", "delete-session", "ensure", "session"]


def test_an_expired_session_that_cannot_be_deleted_is_rebuilt(listening):
    svc = failing_once(FakeService(), GitHubError("refresh session: HTTP 401", 401))

    def refused(*_):
        svc.conflict = 1  # GitHub still has the old session
        svc.delete_session = lambda *_: None
        raise GitHubError("HTTP 500", 500)

    svc.delete_session = refused
    listening(svc)
    assert wait_until(lambda: [call[0] for call in svc.calls].count("session") == 2)
    assert "delete-set" in [call[0] for call in svc.calls]


def test_scale_sets_are_deleted_at_the_same_time(tmp_path, monkeypatch):
    dispatcher, _ = make_dispatcher(tmp_path)
    together = threading.Barrier(3, timeout=5)

    class Slow:
        def close(self):
            together.wait()

    class Hangs:
        def close(self):
            time.sleep(30)

    dispatcher.listeners = {f"me/{n}": Slow() for n in range(3)}
    dispatcher.close_listeners()
    assert not together.broken
    monkeypatch.setattr(scaleset_mode, "CLOSE_TIMEOUT", 0.2)
    dispatcher.listeners = {"me/a": Hangs()}
    started = time.monotonic()
    dispatcher.close_listeners()
    assert time.monotonic() - started < 5


def test_the_main_loop_has_a_watchdog_and_survives_errors(tmp_path, monkeypatch):
    dispatcher, _ = make_dispatcher(tmp_path, repos=())
    monkeypatch.setattr("solo_runner.scaleset_mode.signal.signal", lambda *_: None)
    watched, rounds = threading.Event(), []
    dispatcher._watchdog = watched.set

    def broken():
        rounds.append(1)
        if len(rounds) == 2:
            dispatcher.stop()
        dispatcher._wake.set()
        raise TypeError("odd answer")

    dispatcher.sync_listeners = broken
    thread = threading.Thread(target=dispatcher.run, daemon=True)
    thread.start()
    thread.join(10)
    assert not thread.is_alive() and len(rounds) == 2 and watched.is_set()
