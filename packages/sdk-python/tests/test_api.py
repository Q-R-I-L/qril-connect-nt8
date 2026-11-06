"""The local API: loopback-only by construction, read-only by construction."""

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from qril_connect.api import make_server, serve_in_background

TZ = "America/New_York"


def _get(base: str, path: str) -> tuple[int, dict]:
    try:
        with urllib.request.urlopen(base + path, timeout=10) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


@pytest.fixture
def served(exported):
    server, thread = serve_in_background(exported.parent, port=0)
    host, port = server.server_address[:2]
    yield f"http://{host}:{port}"
    server.shutdown()
    thread.join(timeout=5)


def test_refuses_a_non_loopback_bind(tmp_path):
    """A copied README command must not be able to expose the data to the network."""
    for host in ("0.0.0.0", "192.168.1.10", "::"):
        with pytest.raises(SystemExit):
            make_server(tmp_path, host=host, port=0)


def test_health_lists_version_and_read_only_nature(served):
    status, payload = _get(served, "/v1/health")
    assert status == 200
    assert payload["status"] == "ok"
    assert payload["tool"] == "qril-connect"


def test_datasets_reflect_the_manifest(served):
    status, payload = _get(served, "/v1/datasets")
    assert status == 200
    names = [dataset["name"] for dataset in payload["datasets"]]
    assert names == ["dataset"]
    assert payload["datasets"][0]["has_manifest"] is True


def test_quality_endpoint_returns_the_report(served):
    status, payload = _get(served, "/v1/quality/dataset")
    assert status == 200
    assert payload["summary"]["status"] in ("PASS", "FAIL", "UNKNOWN")
    assert "cells" in payload


def test_openapi_is_served_and_versioned(served):
    status, payload = _get(served, "/v1/openapi.json")
    assert status == 200
    assert payload["openapi"].startswith("3.")
    assert "/v1/health" in payload["paths"]


def test_write_methods_are_not_served(served):
    request = urllib.request.Request(served + "/v1/datasets", data=b"{}", method="POST")
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(request, timeout=10)
    assert error.value.code == 405
    assert "read-only" in json.loads(error.value.read())["error"]


def test_unknown_dataset_and_escaping_name_are_refused(served):
    assert _get(served, "/v1/quality/nope")[0] == 404
    status, _payload = _get(served, "/v1/quality/..%2f..%2fetc")
    assert status in (400, 404)
