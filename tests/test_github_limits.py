"""Runs with many jobs, the size of the ETag cache, and GitHub's rate limits."""

import io
import time
import urllib.error
import urllib.parse

import pytest
from test_github import FakeResponse

from solo_runner import github
from solo_runner.github import GitHub, GitHubError, TokenAuth


def test_queued_jobs_of_a_run_with_more_than_100_jobs():
    jobs = [{"id": n, "status": "completed" if n < 100 else "queued", "labels": ["solo"]} for n in range(130)]

    def opener(req, timeout):
        url = urllib.parse.urlsplit(req.full_url)
        query = urllib.parse.parse_qs(url.query)
        if url.path.endswith("/runs/7/jobs"):
            page = int(query.get("page", ["1"])[0])
            return FakeResponse({"total_count": 130, "jobs": jobs[(page - 1) * 100 : page * 100]})
        runs = [{"id": 7, "name": "CI"}] if query["status"] == ["in_progress"] else []
        return FakeResponse({"workflow_runs": runs})

    found = GitHub(TokenAuth("t"), opener=opener).queued_jobs("me/a")
    assert [job["id"] for job in found] == list(range(100, 130))


def test_the_cache_forgets_answers_nobody_asks_for(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(github.time, "monotonic", lambda: now[0])
    gh = GitHub(TokenAuth("t"), opener=lambda req, timeout: FakeResponse({}, etag='"v"'))
    gh.request("GET", "/runs/1/jobs", cache=True)
    for _ in range(8):
        now[0] += github.CACHE_KEEP / 4
        gh.request("GET", "/runs?status=queued", cache=True)
    assert [url.rsplit("/", 1)[1] for url in gh._etags] == ["runs?status=queued"]


def refused(status, headers, body=b""):
    calls = []

    def opener(req, timeout):
        calls.append(req)
        raise urllib.error.HTTPError(req.full_url, status, "refused", headers, io.BytesIO(body))

    return GitHub(TokenAuth("t"), opener=opener), calls


@pytest.mark.parametrize(
    ("status", "headers", "body", "wait"),
    [
        (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "in 900 s"}, b"", 900),
        (403, {"Retry-After": "120", "X-RateLimit-Remaining": "4000"}, b"", 120),
        (403, {}, b"You have exceeded a secondary rate limit", github.RATE_LIMIT_WAIT),
        (429, {}, b"", github.RATE_LIMIT_WAIT),
        (429, {"Retry-After": "999999"}, b"", github.RATE_LIMIT_WAIT_MAX),
    ],
)
def test_rate_limited_requests_are_held_back(status, headers, body, wait):
    if "X-RateLimit-Reset" in headers:  # from now, not from when pytest collected the tests
        headers = {**headers, "X-RateLimit-Reset": str(int(time.time()) + wait)}
    gh, calls = refused(status, headers, body)
    with pytest.raises(GitHubError, match=f"HTTP {status}"):
        gh.request("GET", "/repos/me/a")
    assert gh._blocked_until - time.time() == pytest.approx(wait, abs=20)
    with pytest.raises(GitHubError, match="not sent"):
        gh.request("GET", "/repos/me/b")
    assert len(calls) == 1
    gh._blocked_until = time.time() - 1  # the time is over
    with pytest.raises(GitHubError, match=f"HTTP {status}"):
        gh.request("GET", "/repos/me/b")
    assert len(calls) == 2


def test_a_missing_permission_holds_nothing_back():
    gh, calls = refused(403, {"X-RateLimit-Remaining": "4000"}, b"Resource not accessible by personal access token")
    for _ in range(2):
        with pytest.raises(GitHubError, match="not accessible"):
            gh.request("GET", "/repos/me/a")
    assert len(calls) == 2
