"""The control centre: pairing, cookies, and a page that escapes what it did not create.

The security-relevant properties are tested here, not asserted in prose: /ui is closed without
proof, the pairing code is single-use and expires, the cookie is HttpOnly and SameSite=Strict, and
a dataset named `<script>…` stays text.
"""

from __future__ import annotations

import http.client
import json
import pathlib
import time
import urllib.parse

import pytest

from qril_connect.api import serve_in_background
from qril_connect.jobs import JobRequest, JobStore


@pytest.fixture
def served(exported, tmp_path):
    token_file = tmp_path / "token" / "api-token"
    server, thread = serve_in_background(exported.parent, port=0, token_file=token_file)
    host, port = server.server_address[:2]
    yield server, host, port
    server.shutdown()
    thread.join(timeout=5)


def _request(host: str, port: int, path: str, *, headers: dict[str, str] | None = None):
    connection = http.client.HTTPConnection(host, port, timeout=10)
    connection.request("GET", path, headers=headers or {})
    response = connection.getresponse()
    body = response.read().decode("utf-8", "replace")
    result = response.status, body, dict(response.getheaders())
    connection.close()
    return result


def _pair(host: str, port: int, code: str):
    return _request(host, port, f"/ui/pair?code={urllib.parse.quote(code)}")


def test_the_ui_is_closed_without_proof(served):
    _server, host, port = served
    status, body, _headers = _request(host, port, "/ui")
    assert status == 401
    assert "unauthorized" in body


def test_a_pairing_code_is_single_use_and_sets_an_httponly_cookie(served):
    server, host, port = served
    code = server.pair_code
    assert code

    status, _body, headers = _pair(host, port, code)
    assert status == 303
    assert headers["Location"] == "/ui"
    cookie = headers["Set-Cookie"]
    assert "HttpOnly" in cookie
    assert "SameSite=Strict" in cookie
    sid = cookie.split(";", 1)[0]

    status, body, _headers = _request(host, port, "/ui", headers={"Cookie": sid})
    assert status == 200
    assert "dataset" in body

    # The same code cannot mint a second session.
    status, _body, _headers = _pair(host, port, code)
    assert status == 401


def test_a_wrong_or_expired_code_is_refused(served):
    server, host, port = served
    status, _body, _headers = _pair(host, port, "not-the-code")
    assert status == 401
    assert server.pair_code  # a failed attempt does not consume it

    server.pair_expires = time.time() - 1
    status, _body, _headers = _pair(host, port, server.pair_code)
    assert status == 401


def test_a_cookie_also_opens_the_json_api(served):
    server, host, port = served
    _status, _body, headers = _pair(host, port, server.pair_code)
    sid = headers["Set-Cookie"].split(";", 1)[0]
    status, body, _headers = _request(host, port, "/v1/health", headers={"Cookie": sid})
    assert status == 200
    assert json.loads(body)["status"] == "ok"


def test_the_dataset_page_reads_manifest_and_quality(served):
    server, host, port = served
    _status, _body, headers = _pair(host, port, server.pair_code)
    sid = headers["Set-Cookie"].split(";", 1)[0]
    status, body, _headers = _request(host, port, "/ui/datasets/dataset", headers={"Cookie": sid})
    assert status == 200
    assert "Validation" in body
    assert "cells" in body


def test_a_hostile_dataset_name_stays_text(exported, tmp_path):
    hostile = exported.parent / 'evil"><img src=x onerror=alert(1)>'
    hostile.mkdir()
    (hostile / "manifest.json").write_text(json.dumps({"dataset_id": "x", "export_status": "COMPLETE"}))
    token_file = tmp_path / "token2" / "api-token"
    server, thread = serve_in_background(exported.parent, port=0, token_file=token_file)
    host, port = server.server_address[:2]
    try:
        _status, _body, headers = _pair(host, port, server.pair_code)
        sid = headers["Set-Cookie"].split(";", 1)[0]
        status, body, _headers = _request(host, port, "/ui/datasets", headers={"Cookie": sid})
        assert status == 200
        assert '<img src=x onerror=alert(1)>' not in body
        assert "&quot;&gt;&lt;img src=x onerror=alert(1)&gt;" in body
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_the_pages_reference_nothing_outside_themselves(served):
    server, host, port = served
    _status, _body, headers = _pair(host, port, server.pair_code)
    sid = headers["Set-Cookie"].split(";", 1)[0]
    for path in ("/ui", "/ui/datasets", "/ui/jobs", "/ui/limits"):
        status, body, _headers = _request(host, port, path, headers={"Cookie": sid})
        assert status == 200
        assert "<script" not in body
        assert "http://" not in body and "https://" not in body
        assert "src=" not in body


def test_the_jobs_page_shows_the_queue(exported, source_csv, tmp_path):
    source, _rows = source_csv
    state = tmp_path / "state"
    job = JobStore(state).submit(JobRequest(source=source, out=tmp_path / "queued", tz="America/New_York"))
    token_file = tmp_path / "token3" / "api-token"
    server, thread = serve_in_background(
        exported.parent, port=0, token_file=token_file, jobs_root=state
    )
    host, port = server.server_address[:2]
    try:
        _status, _body, headers = _pair(host, port, server.pair_code)
        sid = headers["Set-Cookie"].split(";", 1)[0]
        status, body, _headers = _request(host, port, "/ui/jobs", headers={"Cookie": sid})
        assert status == 200
        assert job["job_id"] in body
        assert "QUEUED" in body
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_the_limits_page_names_what_does_not_exist(served):
    server, host, port = served
    _status, _body, headers = _pair(host, port, server.pair_code)
    sid = headers["Set-Cookie"].split(";", 1)[0]
    _status, body, _headers = _request(host, port, "/ui/limits", headers={"Cookie": sid})
    for phrase in ("Live streaming", "Order routing", "Telemetry", "Completeness"):
        assert phrase in body
