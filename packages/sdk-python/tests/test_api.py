"""The local API: loopback-only, read-only, and never reachable without a token.

Loopback alone is not authentication — any local process can reach a loopback port. That is why
these tests exist: the difference between "it runs on 127.0.0.1" and "it cannot be read by another
local user" is a token, and a claim about a token needs a test that fails when it is missing.
"""

from __future__ import annotations

import json
import pathlib
import stat
import urllib.error
import urllib.request

import pytest

from qril_connect.api import load_or_create_token, make_server, serve_in_background

TZ = "America/New_York"


def _get(base: str, path: str, token: str | None = None) -> tuple[int, dict]:
    request = urllib.request.Request(base + path)
    if token is not None:
        request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


@pytest.fixture
def served(exported, tmp_path: pathlib.Path):
    # Deliberately outside the served root: the credential must not travel with the data.
    token_file = tmp_path.parent / f"{tmp_path.name}-state" / "api-token"
    server, thread = serve_in_background(exported.parent, port=0, token_file=token_file)
    host, port = server.server_address[:2]
    yield f"http://{host}:{port}", server.auth_token, token_file
    server.shutdown()
    thread.join(timeout=5)


def test_refuses_a_non_loopback_bind(tmp_path):
    """A copied README command must not be able to expose the data to the network."""
    for host in ("0.0.0.0", "192.168.1.10", "::"):
        with pytest.raises(SystemExit):
            make_server(tmp_path, host=host, port=0, token_file=tmp_path / "t")


def test_every_path_needs_a_token(served):
    base, _token, _file = served
    for path in (
        "/v1/health",
        "/v1/datasets",
        "/v1/quality/dataset",
        "/v1/openapi.json",
        "/v1/connections",
        "/v1/quotes?instrument=MNQ&contract=MNQ%2012-26",
        "/v1/diagnostics",
        "/v1/integrations/qril",
        "/v1/executions",
    ):
        status, payload = _get(base, path)
        assert status == 401, path
        assert payload["error"] == "unauthorized"
        # An unauthenticated caller must not learn which paths exist.
        assert "no quality report" not in json.dumps(payload)


def test_a_wrong_token_is_refused(served):
    base, _token, _file = served
    assert _get(base, "/v1/datasets", token="0" * 64)[0] == 401
    assert _get(base, "/v1/datasets", token="")[0] == 401


def test_the_token_opens_the_api(served):
    base, token, _file = served
    assert _get(base, "/v1/health", token=token)[0] == 200
    assert _get(base, "/v1/datasets", token=token)[0] == 200


def test_the_token_is_a_file_outside_the_dataset_with_mode_600(exported, tmp_path):
    """A dataset must be copyable and shareable without carrying a credential with it."""
    token_file = tmp_path.parent / f"{tmp_path.name}-state" / "api-token"
    server = make_server(exported.parent, port=0, token_file=token_file)
    try:
        assert token_file.exists()
        assert token_file.read_text(encoding="utf-8").strip() == server.auth_token
        assert stat.S_IMODE(token_file.stat().st_mode) == 0o600
        assert exported == tmp_path / "dataset"
        assert exported.parent not in token_file.parents
    finally:
        server.server_close()


def test_an_existing_token_is_reused_and_not_rewritten(tmp_path):
    target = tmp_path / "api-token"
    first, created_first = load_or_create_token(target)
    second, created_second = load_or_create_token(target)
    assert created_first is True
    assert created_second is False
    assert first == second
    assert len(first) >= 32


def test_the_environment_overrides_the_file(tmp_path, monkeypatch):
    """CI and the test suite set $QRCONNECT_TOKEN; the file must then stay untouched."""
    target = tmp_path / "api-token"
    monkeypatch.setenv("QRCONNECT_TOKEN", "from-the-environment")
    token, created = load_or_create_token(target)
    assert (token, created) == ("from-the-environment", False)
    assert not target.exists()


def test_health_lists_version_and_read_only_nature(served):
    base, token, _file = served
    status, payload = _get(base, "/v1/health", token)
    assert status == 200
    assert payload["status"] == "ok"
    assert payload["tool"] == "qril-connect"


def test_datasets_reflect_the_manifest(served):
    base, token, _file = served
    status, payload = _get(base, "/v1/datasets", token)
    assert status == 200
    names = [dataset["name"] for dataset in payload["datasets"]]
    assert names == ["dataset"]
    assert payload["datasets"][0]["has_manifest"] is True


def test_quality_endpoint_returns_the_report(served):
    base, token, _file = served
    status, payload = _get(base, "/v1/quality/dataset", token)
    assert status == 200
    assert payload["summary"]["status"] in ("PASS", "FAIL", "UNKNOWN")
    assert "cells" in payload


def test_openapi_is_served_versioned_and_declares_the_token(served):
    base, token, _file = served
    status, payload = _get(base, "/v1/openapi.json", token)
    assert status == 200
    assert payload["openapi"].startswith("3.")
    assert "/v1/health" in payload["paths"]
    assert payload["components"]["securitySchemes"]["bearerAuth"]["scheme"] == "bearer"
    assert {"bearerAuth": []} in payload["security"]


def test_write_methods_are_not_served_outside_the_queue(served):
    """`POST /v1/jobs` is the only write path; every other path refuses a POST.

    404 rather than 405 because an unlisted write target must not confirm that the path exists —
    the same reasoning as the 401 before routing.
    """
    base, token, _file = served
    for path in ("/v1/datasets", "/v1/health", "/v1/accounts"):
        request = urllib.request.Request(base + path, data=b"{}", method="POST")
        request.add_header("Authorization", f"Bearer {token}")
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(request, timeout=10)
        assert error.value.code == 404, path
        assert json.loads(error.value.read())["error"] == "not found"


def test_write_methods_are_refused_before_authentication(served):
    base, _token, _file = served
    request = urllib.request.Request(base + "/v1/datasets", data=b"{}", method="POST")
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(request, timeout=10)
    assert error.value.code == 401


def test_unknown_dataset_and_escaping_name_are_refused(served):
    base, token, _file = served
    assert _get(base, "/v1/quality/nope", token)[0] == 404
    status, _payload = _get(base, "/v1/quality/..%2f..%2fetc", token)
    assert status in (400, 404)


@pytest.fixture
def served_with_queue(exported, source_csv, tmp_path: pathlib.Path):
    """A server that also exposes a state directory with one queued job."""
    from qril_connect.jobs import JobRequest, JobStore

    source, _rows = source_csv
    state = tmp_path / "state"
    job = JobStore(state).submit(JobRequest(source=source, out=tmp_path / "queued", tz=TZ))
    token_file = tmp_path.parent / f"{tmp_path.name}-queue-api" / "api-token"
    server, thread = serve_in_background(
        exported.parent, port=0, token_file=token_file, jobs_root=state
    )
    host, port = server.server_address[:2]
    yield f"http://{host}:{port}", server.auth_token, job
    server.shutdown()
    thread.join(timeout=5)


def test_the_queue_is_visible_over_the_api(served_with_queue, tmp_path):
    base, token, job = served_with_queue
    status, payload = _get(base, "/v1/jobs", token)
    assert status == 200
    assert payload["state"] == str(tmp_path / "state")
    assert [entry["job_id"] for entry in payload["jobs"]] == [job["job_id"]]
    assert payload["jobs"][0]["state"] == "QUEUED"
    # Progress is measured, not predicted: a queued job reports zero, not an estimate.
    assert payload["jobs"][0]["rows"] == 0
    assert payload["jobs"][0]["partitions"] == 0


def test_one_job_keeps_its_history(served_with_queue):
    base, token, job = served_with_queue
    status, payload = _get(base, f"/v1/jobs/{job['job_id']}", token)
    assert status == 200
    assert payload["job_id"] == job["job_id"]
    assert payload["history"][0]["state"] == "QUEUED"
    assert payload["request"]["out"].endswith("queued")


def test_an_unknown_or_hostile_job_id_is_refused(served_with_queue):
    base, token, _job = served_with_queue
    assert _get(base, "/v1/jobs/job-doesnotexist", token)[0] == 404
    # A path separator never reaches the file system as part of an id.
    assert _get(base, "/v1/jobs/..%2f..%2fapi-token", token)[0] in (400, 404)


def test_the_manifest_endpoint_serves_the_export_manifest(served):
    base, token, _file = served
    status, payload = _get(base, "/v1/datasets/dataset/manifest", token)
    assert status == 200
    assert payload["dataset_id"]
    assert payload["files"]
    assert payload["export_status"] == "COMPLETE"


def test_the_manifest_endpoint_refuses_an_unknown_or_escaping_name(served):
    base, token, _file = served
    assert _get(base, "/v1/datasets/nope/manifest", token)[0] == 404
    assert _get(base, "/v1/datasets/..%2f..%2fetc/manifest", token)[0] in (400, 404)


def test_openapi_declares_the_queue_and_manifest_paths(served):
    base, token, _file = served
    _status, payload = _get(base, "/v1/openapi.json", token)
    assert {"/v1/jobs", "/v1/jobs/{job_id}", "/v1/datasets/{name}/manifest"} <= set(
        payload["paths"]
    )


# ── OB-08 rest: ticks and the event stream ────────────────────────────────────


@pytest.fixture
def served_with_ticks(tmp_path: pathlib.Path):
    """A served root holding one tick dataset (two days, one contract) plus a bar dataset."""
    import datetime as dt
    from zoneinfo import ZoneInfo

    from qril_connect.exporters.tick import export_ticks

    root = tmp_path / "roots"
    root.mkdir()
    rows = []
    for day in (dt.date(2026, 11, 19), dt.date(2026, 11, 20)):
        start = dt.datetime.combine(day, dt.time(9, 30), tzinfo=ZoneInfo(TZ))
        for index in range(6):
            moment = start + dt.timedelta(seconds=index * 5)
            rows.append(
                {
                    "instrument": "MNQ",
                    "contract": "MNQ 12-26",
                    "price_type": "last",
                    "utc_us": int(moment.timestamp() * 1_000_000),
                    "price": 21_000.0 + index * 0.25,
                    "volume": 1,
                    "sequence": index + 1,
                }
            )
    source = tmp_path / "ticks.csv"
    source.write_text("synthetic\n", encoding="utf-8")
    export_ticks(rows, root / "tickds", source=source, tz=TZ)
    token_file = tmp_path.parent / f"{tmp_path.name}-ticks" / "api-token"
    server, thread = serve_in_background(root, port=0, token_file=token_file)
    host, port = server.server_address[:2]
    yield f"http://{host}:{port}", server.auth_token
    server.shutdown()
    thread.join(timeout=5)


def test_ticks_are_paged_in_time_order_and_paging_does_not_repeat(served_with_ticks):
    base, token = served_with_ticks
    status, first = _get(base, "/v1/datasets/tickds/ticks?limit=4", token)
    assert status == 200
    assert first["count"] == 4 and first["has_more"] is True
    assert [row["utc_us"] for row in first["ticks"]] == sorted(
        row["utc_us"] for row in first["ticks"]
    )

    _status, second = _get(
        base, f"/v1/datasets/tickds/ticks?limit=4&after={first['next_after']}", token
    )
    assert second["count"] == 4
    assert second["ticks"][0]["utc_us"] > first["next_after"]
    # No row appears on both pages: `after` is exclusive, ties included.
    seen = {row["utc_us"] for row in first["ticks"]} & {row["utc_us"] for row in second["ticks"]}
    assert seen == set()


def test_ticks_refuse_a_dataset_without_ticks_and_a_bad_limit(served_with_ticks):
    base, token = served_with_ticks
    status, _payload = _get(base, "/v1/datasets/nope/ticks", token)
    assert status == 404
    assert _get(base, "/v1/datasets/tickds/ticks?limit=0", token)[0] == 400
    assert _get(base, "/v1/datasets/tickds/ticks?limit=abc", token)[0] == 400
    assert _get(base, "/v1/datasets/tickds/ticks?after=abc", token)[0] == 400


def test_ticks_can_be_filtered_by_contract(served_with_ticks):
    base, token = served_with_ticks
    _status, page = _get(base, "/v1/datasets/tickds/ticks?limit=50&contract=MNQ%2012-26", token)
    assert page["count"] == 12
    assert {row["contract"] for row in page["ticks"]} == {"MNQ 12-26"}
    _status, none = _get(base, "/v1/datasets/tickds/ticks?contract=ES%2012-26", token)
    assert none["count"] == 0 and none["has_more"] is False


def test_ticks_and_events_need_a_token(served_with_ticks):
    base, _token = served_with_ticks
    assert _get(base, "/v1/datasets/tickds/ticks")[0] == 401
    assert _get(base, "/v1/events")[0] == 401


def _sse_events(
    base: str, token: str, query: str, stop_after: int = 1, timeout_s: float = 8.0
) -> list[tuple[str, dict]]:
    """Read a finite stream until `stop_after` events arrived or the budget is spent."""
    import http.client
    import time
    from urllib.parse import urlparse

    parsed = urlparse(base)
    conn = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
    conn.request("GET", f"/v1/events?{query}", headers={"Authorization": f"Bearer {token}"})
    response = conn.getresponse()
    assert response.status == 200
    assert response.getheader("Content-Type", "").startswith("text/event-stream")
    events: list[tuple[str, dict]] = []
    name = ""
    deadline = time.monotonic() + timeout_s
    try:
        while len(events) < stop_after and time.monotonic() < deadline:
            line = response.readline()
            if not line:
                break
            text = line.decode().rstrip("\n")
            if text.startswith("event: "):
                name = text[len("event: ") :]
            elif text.startswith("data: "):
                events.append((name, json.loads(text[len("data: ") :])))
    finally:
        conn.close()
    return events


def test_the_event_stream_greets_with_the_current_picture(served_with_queue):
    base, token, _job = served_with_queue
    events = _sse_events(base, token, "max_events=1&heartbeat=0.1")
    assert [name for name, _payload in events] == ["hello"]
    hello = events[0][1]
    assert hello["tool"] == "qril-connect"
    assert hello["jobs"] == 1  # exactly the one queued job
    assert hello["state"]


def test_a_job_that_changes_while_the_stream_is_open_is_reported(tmp_path, source_csv):
    """The stream is the queue's state, not a file watcher — and it must see a change live."""
    import threading
    import time

    from qril_connect.jobs import JobRequest, JobStore

    source, _rows = source_csv
    state = tmp_path / "events-state"
    store = JobStore(state)
    token_file = tmp_path.parent / f"{tmp_path.name}-events" / "api-token"
    root = tmp_path / "events-root"
    root.mkdir()
    server, thread = serve_in_background(root, port=0, token_file=token_file, jobs_root=state)
    host, port = server.server_address[:2]
    base = f"http://{host}:{port}"

    def submit_later() -> None:
        time.sleep(0.4)
        store.submit(JobRequest(source=source, out=tmp_path / "out-events", tz=TZ))

    threading.Thread(target=submit_later, daemon=True).start()
    try:
        events = _sse_events(base, server.auth_token, "max_events=2&heartbeat=0.1", stop_after=2)
    finally:
        server.shutdown()
        thread.join(timeout=5)

    names = [name for name, _payload in events]
    assert names == ["hello", "job"]
    job_event = events[1][1]
    assert job_event["state"] == "QUEUED"
    assert job_event["job_id"].startswith("job-")


def test_the_pairing_window_can_be_widened_but_not_to_forever(monkeypatch):
    """Vorschau hinter Basic-Auth braucht ein längeres Fenster; der Code bleibt einmalig."""
    from qril_connect.api import PAIR_TTL_MAX, PAIR_TTL_SECONDS, pair_ttl

    monkeypatch.delenv("QRCONNECT_PAIR_TTL", raising=False)
    assert pair_ttl() == PAIR_TTL_SECONDS
    monkeypatch.setenv("QRCONNECT_PAIR_TTL", "1800")
    assert pair_ttl() == 1800
    monkeypatch.setenv("QRCONNECT_PAIR_TTL", "10")
    assert pair_ttl() == 30
    monkeypatch.setenv("QRCONNECT_PAIR_TTL", str(PAIR_TTL_MAX * 10))
    assert pair_ttl() == PAIR_TTL_MAX
    monkeypatch.setenv("QRCONNECT_PAIR_TTL", "keine Zahl")
    assert pair_ttl() == PAIR_TTL_SECONDS


def test_connections_reports_a_missing_add_on_instead_of_an_error(served):
    """No pipe is a state, not a 500: the window must be able to say what is missing."""
    base, token, _file = served
    status, payload = _get(base, "/v1/connections?required=history", token=token)
    assert status == 200
    assert payload["status"] != "OK"
    assert payload["reason"]
    assert payload["pipe"]
    assert payload["addon"] is None
    # Without a greeting there is no capability list to hold anything against; the request is echoed.
    assert payload["required"] == ["history"]
    # The agent's own half is always stated, so a client can compare protocol versions.
    assert payload["agent"]["version"]


def test_a_quote_without_a_pipe_is_unknown_not_zero(served):
    base, token, _file = served
    status, payload = _get(base, "/v1/quotes?instrument=MNQ&contract=MNQ%2012-26", token=token)
    assert status == 503
    assert payload["verdict"] == "UNKNOWN"
    assert payload["quote"] is None


def test_a_quote_needs_an_instrument_and_a_contract(served):
    base, token, _file = served
    assert _get(base, "/v1/quotes", token=token)[0] == 400
    status, payload = _get(base, "/v1/quotes?instrument=MNQ&contract=MNQ&max_age=nope", token=token)
    assert status == 400
    assert "positive number of seconds" in payload["error"]


def test_diagnostics_is_metadata_only_and_hides_the_token(served):
    base, token, token_file = served
    status, payload = _get(base, "/v1/diagnostics", token=token)
    assert status == 200
    assert payload["version"]
    assert payload["doctor"]  # the lines the doctor prints, not a summary of them
    assert isinstance(payload["resources"], dict)
    assert isinstance(payload["config"], dict)
    # The credential is a path here, never a value — this is the whole point of the endpoint.
    body = json.dumps(payload)
    assert token not in body
    assert str(token_file) in body or "api-token" in body


def test_the_qril_endpoint_reports_no_pairing_without_sending_anything(served):
    base, token, _file = served
    status, payload = _get(base, "/v1/integrations/qril", token=token)
    assert status == 200
    assert payload["paired"] is False
    assert "not implemented" in payload["transport"]


def _journal(tmp_path: pathlib.Path) -> pathlib.Path:
    """Ein Trade-Sync-Datensatz, wie ihn `qrconnect executions|positions` schreibt."""
    journal = tmp_path / "journal"
    for tree, _rows in (("executions", 12), ("trades", 3)):
        directory = journal / tree / "Sim101"
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "20260914.parquet").write_bytes(b"")
    manifest = {
        "dataset_id": "journal-1",
        "counts": {"source_rows": 15, "exported_rows": 15, "rejected_rows": 0},
        "files": [
            {"path": "executions/Sim101/20260914.parquet", "rows": 12},
            {"path": "trades/Sim101/20260914.parquet", "rows": 3},
        ],
    }
    (journal / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return journal


def test_executions_lists_the_trade_sync_trees_with_manifest_counts(served, tmp_path):
    """The files existed; the list did not. Counts come from the manifest, never from a file size."""
    base, token, _file = served
    _journal(tmp_path)

    status, payload = _get(base, "/v1/executions", token=token)
    assert status == 200
    names = [entry["name"] for entry in payload["datasets"]]
    assert names == ["journal"]  # the bars dataset from the export fixture is not in this list

    entry = payload["datasets"][0]
    assert entry["by_tree"]["executions"] == {"files": 1, "rows": 12}
    assert entry["by_tree"]["trades"] == {"files": 1, "rows": 3}
    assert entry["dataset_id"] == "journal-1"


def test_datasets_says_which_trees_a_dataset_carries(served, tmp_path):
    base, token, _file = served
    _journal(tmp_path)

    status, payload = _get(base, "/v1/datasets", token=token)
    assert status == 200
    trees = {entry["name"]: entry["trees"] for entry in payload["datasets"]}
    assert trees["journal"] == ["executions", "trades"]
    assert "bars" in trees["dataset"]
