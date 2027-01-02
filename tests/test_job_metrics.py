"""Metrics about finished jobs, the token's expiry date and the running version."""

from test_dispatcher import FakeGitHub, make_config, make_runner, queued, wait_until

from solo_runner import __version__
from solo_runner.dispatcher import Dispatcher


def run_job(tmp_path, script):
    make_runner(tmp_path, script)
    dispatcher = Dispatcher(make_config(tmp_path), github=FakeGitHub({"me/a": [queued("me/a", 1)]}))
    dispatcher.refresh_repos(force=True)
    dispatcher.tick()
    assert wait_until(lambda: dispatcher.active() == 0)
    return dispatcher


def test_results_and_duration(tmp_path):
    dispatcher = run_job(tmp_path, 'echo "Running job: a"\necho "Job a completed with result: Failed"\n')
    text = dispatcher.metrics.render()
    assert 'solo_runner_job_results_total{repo="me/a",result="failed"} 1' in text
    assert "solo_runner_job_duration_seconds_count 1" in text


def test_a_job_without_a_printed_result_is_unknown(tmp_path):
    dispatcher = run_job(tmp_path, 'echo "Running job: a"\n')
    assert dispatcher.metrics.value("solo_runner_job_results_total", repo="me/a", result="unknown") == 1


def test_token_expiration(tmp_path):
    github = FakeGitHub()
    dispatcher = Dispatcher(make_config(tmp_path), github=github)
    assert "token_expiration" not in dispatcher.metrics.render()
    github.token_expiration = "2027-03-01 00:00:00 UTC"
    assert "solo_runner_token_expiration_timestamp_seconds 1803859200" in dispatcher.metrics.render()


def test_the_version_is_the_images(tmp_path, monkeypatch):
    dispatcher = Dispatcher(make_config(tmp_path), github=FakeGitHub())
    monkeypatch.delenv("SOLO_RUNNER_VERSION", raising=False)
    assert f'solo_runner_info{{version="{__version__}"}} 1' in dispatcher.metrics.render()
    monkeypatch.setenv("SOLO_RUNNER_VERSION", "9.8.7")
    assert 'solo_runner_info{version="9.8.7"} 1' in dispatcher.metrics.render()
