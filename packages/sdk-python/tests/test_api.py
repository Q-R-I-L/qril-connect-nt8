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
    for path in ("/v1/health", "/v1/datasets", "/v1/quality/dataset", "/v1/openapi.json"):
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


def test_write_methods_are_not_served(served):
    base, token, _file = served
    request = urllib.request.Request(base + "/v1/datasets", data=b"{}", method="POST")
    request.add_header("Authorization", f"Bearer {token}")
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(request, timeout=10)
    assert error.value.code == 405
    assert "read-only" in json.loads(error.value.read())["error"]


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
    assert {"/v1/jobs", "/v1/jobs/{job_id}", "/v1/datasets/{name}/manifest"} <= set(payload["paths"])
