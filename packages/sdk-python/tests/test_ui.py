"""The control centre: pairing, cookies, and a page that escapes what it did not create.

The security-relevant properties are tested here, not asserted in prose: /ui is closed without
proof, the pairing code is single-use and expires, the cookie is HttpOnly and SameSite=Strict, and
a dataset named `<script>…` stays text.
"""

from __future__ import annotations

import http.client
import json
import time
import urllib.parse

import pytest

from qril_connect import config as config_module
from qril_connect import policy as policy_module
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


# -- the §10.2 areas that have a source in this release -----------------------


def _session(served) -> dict[str, str]:
    """Pair once and hand back the cookie header."""
    server, host, port = served
    _status, _body, headers = _pair(host, port, server.pair_code)
    return {"Cookie": headers["Set-Cookie"].split(";", 1)[0]}


def test_the_navigation_names_all_twelve_areas(served):
    """Master plan §10.2 lists twelve areas; the shell must not quietly drop one."""
    _server, host, port = served
    status, body, _headers = _request(host, port, "/ui", headers=_session(served))
    assert status == 200
    for label in (
        "Overview",
        "Connections",
        "Historical data",
        "Integrity",
        "Quotes",
        "Orders &amp; risk",
        "API &amp; developer",
        "QRIL",
        "Jobs",
        "Diagnostics",
        "Settings",
        "Limits",
    ):
        assert label in body, label


def test_the_new_areas_answer_and_say_what_they_cannot_show(served):
    cookie = _session(served)
    _server, host, port = served
    expect = {
        "/ui/connections": "start NinjaTrader with the add-on installed",
        "/ui/integrity": "Data integrity",
        "/ui/orders": "orders DISABLED",
        "/ui/api": "/v1/events",
        "/ui/qril": "QRIL integration",
        "/ui/diagnostics": "Diagnostics",
        "/ui/settings": "Read-only",
        "/ui/quotes": "ask the add-on",
    }
    for path, marker in expect.items():
        status, body, _headers = _request(host, port, path, headers=cookie)
        assert status == 200, (path, status)
        assert marker in body, (path, marker)


def test_the_orders_page_shows_the_policy_verdict_not_a_disabled_button(served):
    """The gate's state is the page: which file, which limits, and the verdict (OB-07)."""
    cookie = _session(served)
    _server, host, port = served

    status, body, _headers = _request(host, port, "/ui/orders", headers=cookie)
    assert status == 200
    assert "orders DISABLED" in body
    assert "policy file" in body
    assert "not present" in body
    assert "max_quantity" in body and "allowed_accounts" in body
    assert "every order would be refused" not in body  # nothing enabled, so no such complaint


def test_the_orders_page_reflects_a_written_policy_and_escapes_account_names(served):
    cookie = _session(served)
    _server, host, port = served

    target = config_module.state_root() / "policy.json"
    hostile = 'Sim<1><img src=x onerror=alert(1)>'
    policy_module.write(target, {"enabled": True, "dry_run": True, "allowed_accounts": [hostile]})

    status, body, _headers = _request(host, port, "/ui/orders", headers=cookie)
    assert status == 200
    assert "DRY-RUN" in body
    assert "&lt;img src=x" in body
    assert "<img src=x" not in body

    policy_module.write(target, {"enabled": True, "dry_run": False, "allowed_accounts": [hostile]})
    status, body, _headers = _request(host, port, "/ui/orders", headers=cookie)
    assert status == 200
    assert "ARMED" in body


def test_dataset_sub_pages_report_what_is_there_and_what_is_not(served):
    cookie = _session(served)
    _server, host, port = served
    status, body, _headers = _request(host, port, "/ui/datasets/dataset/executions", headers=cookie)
    assert status == 200
    assert "trades &amp; executions" in body
    assert "no file in this tree" in body  # a bar dataset holds no fills

    status, body, _headers = _request(host, port, "/ui/datasets/dataset/rolls", headers=cookie)
    assert status == 200
    assert "Roll decisions" in body


def test_a_dataset_name_cannot_become_markup_on_the_new_pages(served):
    cookie = _session(served)
    _server, host, port = served
    evil = urllib.parse.quote('evil"><img src=x onerror=alert(1)>')
    status, body, _headers = _request(host, port, f"/ui/datasets/{evil}/executions", headers=cookie)
    assert status == 404
    assert "<img src=x" not in body
    assert "&lt;img" in body or "no such dataset" in body


def test_a_snapshot_without_an_add_on_is_an_answer_not_an_error(served):
    """No pipe in the test environment: the page says so instead of showing a number."""
    cookie = _session(served)
    _server, host, port = served
    status, body, _headers = _request(
        host, port, "/ui/quotes?instrument=ES&contract=ES%2012-26", headers=cookie
    )
    assert status == 200
    assert "no snapshot" in body


def test_a_max_age_that_is_not_a_number_is_a_400(served):
    cookie = _session(served)
    _server, host, port = served
    status, body, _headers = _request(
        host, port, "/ui/quotes?instrument=ES&contract=ES%2012-26&max_age=abc", headers=cookie
    )
    assert status == 400
    assert "positive number of seconds" in body


def test_the_diagnostics_page_carries_resources_configuration_and_events(served):
    """OB-10's four ingredients on one page: state, consumption, configuration, events."""
    from qril_connect.logs import open_log

    open_log().error("cli.error", "no such source file")
    cookie = _session(served)
    _server, host, port = served

    status, body, headers = _request(host, port, "/ui/diagnostics", headers=cookie)
    assert status == 200
    for marker in ("Resources", "Configuration", "Recent events", "cli.error", "log_level"):
        assert marker in body, marker
    assert "Measured by the operating system" in body
    # A GET form to this origin has to be allowed, or the one form on /ui/quotes cannot submit.
    assert "form-action 'self'" in headers["Content-Security-Policy"]


def test_the_log_page_is_closed_filters_and_refuses_a_level_it_does_not_have(served):
    from qril_connect.logs import open_log

    log = open_log()
    log.info("export.finished", "a bar export was written")
    log.error("cli.error", "the source file is missing")
    cookie = _session(served)
    _server, host, port = served

    status, body, _headers = _request(host, port, "/ui/logs", headers=cookie)
    assert status == 200
    assert "export.finished" in body and "cli.error" in body

    status, body, _headers = _request(host, port, "/ui/logs?level=error", headers=cookie)
    assert status == 200
    assert "cli.error" in body
    assert "a bar export was written" not in body

    status, body, _headers = _request(host, port, "/ui/logs?level=loud", headers=cookie)
    assert status == 400

    # Without a session, the page is a 401 and carries none of the log.
    status, body, _headers = _request(host, port, "/ui/logs")
    assert status == 401
    assert "the source file is missing" not in body


def test_the_settings_page_shows_the_effective_configuration_not_the_flags(served):
    cookie = _session(served)
    _server, host, port = served
    status, body, _headers = _request(host, port, "/ui/settings", headers=cookie)

    assert status == 200
    assert "config log_level" in body
    assert "[default]" in body
    assert "config problems" in body
