"""The one write path: creating, stopping and resuming an export from the window's point of view.

What this file is defending, in order of how much damage the failure would do:

1. **A write needs the header, not the cookie.** The browser cookie exists so a page can be
   rendered, and the browser sends it by itself on any request to this origin. If `POST /v1/jobs`
   accepted it, a page the user happens to have open could queue work on their machine — the
   classic cross-site request forgery, on a port every local process can reach.
2. **A rejected job is not queued.** The store already refuses a finished dataset, a second
   writer, a missing source and a missing zone; over HTTP that refusal has to arrive as an answer
   with a sentence, not as a record that fails later.
3. **A queued job runs.** A GUI button that only writes a record is a button that lies. The worker
   is part of the server, so the test waits for a real COMPLETE record and a real dataset.
"""

from __future__ import annotations

import http.client
import json
import pathlib
import time
import urllib.error
import urllib.request

import pytest

from qril_connect.api import serve_in_background
from qril_connect.jobs import JobStore

Json = dict


def _request(
    base: str,
    path: str,
    *,
    token: str | None = None,
    method: str = "GET",
    body: Json | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, Json]:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(base + path, data=data, method=method)
    if token:
        request.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        request.add_header("Content-Type", "application/json")
    for name, value in (headers or {}).items():
        request.add_header(name, value)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        raw = error.read() or b"{}"
        try:
            return error.code, json.loads(raw)
        except ValueError:
            return error.code, {"raw": raw.decode("utf-8", "replace")}


@pytest.fixture
def serving(exported, tmp_path: pathlib.Path):
    """A server over the fixture root, with its own token file and a worker."""
    token_file = tmp_path.parent / f"{tmp_path.name}-write-token" / "api-token"
    # worker=True: the fixture is the "window" case — a job created here has to run, otherwise the
    # GUI test would prove only that a record was written.
    server, thread = serve_in_background(
        exported.parent, port=0, token_file=token_file, worker=True
    )
    host, port = server.server_address[:2]
    yield f"http://{host}:{port}", server
    if server.job_worker is not None:
        server.job_worker.stop()
    server.shutdown()
    thread.join(timeout=5)


def _wait_for(base: str, token: str, job_id: str, *, states: tuple[str, ...], seconds: float = 60.0) -> Json:
    deadline = time.monotonic() + seconds
    record: Json = {}
    while time.monotonic() < deadline:
        status, payload = _request(base, f"/v1/jobs/{job_id}", token=token)
        assert status == 200, payload
        record = payload
        if record.get("state") in states:
            return record
        time.sleep(0.2)
    raise AssertionError(f"job {job_id} never reached {states}; last record: {record}")


# ── the credential rule ───────────────────────────────────────────────────────


def test_a_write_without_a_token_is_refused_before_routing(serving):
    base, _server = serving
    status, payload = _request(base, "/v1/jobs", method="POST", body={"csv": "/tmp/x.csv"})
    assert status == 401
    assert payload["error"] == "unauthorized"


def test_the_browse_cookie_is_not_a_write_credential(serving):
    """A cookie is attached by the browser; that is exactly why it may not create work.

    The session is real — obtained the way the browser obtains it, through the single-use pairing
    code — and the write is still refused, because the proof has to be a header. `http.client` is
    used rather than `urllib` because urllib follows the 303 itself and drops the cookie, which
    would test the wrong request.
    """
    base, server = serving
    host, port = server.server_address[:2]
    connection = http.client.HTTPConnection(host, port, timeout=10)
    connection.request("GET", f"/ui/pair?code={server.pair_code}")
    response = connection.getresponse()
    assert response.status == 303
    cookie = (response.getheader("Set-Cookie") or "").split(";", 1)[0]
    assert cookie.startswith("qrc_ui="), cookie

    # The cookie is good for a page …
    connection.request("GET", "/ui", headers={"Cookie": cookie})
    page = connection.getresponse()
    assert page.status == 200, page.read()[:200]
    page.read()

    # … and not for a write.
    status, payload = _request(
        base,
        "/v1/jobs",
        method="POST",
        body={"csv": "/tmp/x.csv"},
        headers={"Cookie": cookie},
    )
    assert status == 401
    assert payload["error"] == "unauthorized"
    connection.close()


# ── creating a job ────────────────────────────────────────────────────────────


def test_a_job_created_over_the_api_runs_to_a_real_dataset(serving, source_csv):
    base, _server = serving
    source, _rows = source_csv
    _status, health = _request(base, "/v1/health", token=serving[1].auth_token)
    assert health["worker"] is True, "the window would show a Start button that does nothing"

    status, payload = _request(
        base,
        "/v1/jobs",
        token=serving[1].auth_token,
        method="POST",
        body={"csv": str(source), "dataset": "from-the-window", "tz": "UTC", "formats": ["parquet"]},
    )
    assert status == 201, payload
    job = payload["job"]
    assert job["state"] in ("QUEUED", "RUNNING", "COMPLETE")
    assert job["out"].endswith("from-the-window")

    # `GET /v1/jobs/{id}` answers the stored record (history, request, progress); the list answers
    # the flat view. Both are documented and both are read here.
    finished = _wait_for(base, serving[1].auth_token, job["job_id"], states=("COMPLETE", "FAILED"))
    assert finished["state"] == "COMPLETE", finished.get("error")
    dataset = pathlib.Path(finished["request"]["out"])
    assert (dataset / "manifest.json").exists()
    assert finished["progress"]["rows"] > 0
    assert finished["history"][-1]["state"] == "COMPLETE"


def test_the_worker_can_be_switched_off_and_says_so(exported, tmp_path: pathlib.Path):
    """`--no-worker` is a real mode, and a client that shows Start must be able to see it."""
    token_file = tmp_path.parent / f"{tmp_path.name}-noworker" / "api-token"
    server, thread = serve_in_background(exported.parent, port=0, token_file=token_file, worker=False)
    host, port = server.server_address[:2]
    base = f"http://{host}:{port}"
    try:
        status, payload = _request(base, "/v1/health", token=server.auth_token)
        assert status == 200
        assert payload["worker"] is False
        assert payload["writes"] == "jobs"
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_a_dataset_name_may_not_climb_out_of_the_root(serving):
    base, server = serving
    for name in ("../escape", "a/b", ".hidden", "..", ""):
        status, payload = _request(
            base,
            "/v1/jobs",
            token=server.auth_token,
            method="POST",
            body={"csv": "/tmp/x.csv", "dataset": name},
        )
        assert status == 400, (name, payload)


def test_out_and_dataset_together_are_refused(serving):
    base, server = serving
    status, payload = _request(
        base,
        "/v1/jobs",
        token=server.auth_token,
        method="POST",
        body={"csv": "/tmp/x.csv", "dataset": "both", "out": "/tmp/out"},
    )
    assert status == 400
    assert "not both" in payload["error"]


def test_a_body_that_is_not_a_job_is_answered_with_a_sentence(serving):
    base, server = serving
    status, payload = _request(base, "/v1/jobs", token=server.auth_token, method="POST", body={})
    assert status == 400
    assert "missing field" in payload["error"]
    assert payload["detail"]

    request = urllib.request.Request(base + "/v1/jobs", data=b"not json", method="POST")
    request.add_header("Authorization", f"Bearer {server.auth_token}")
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(request, timeout=10)
    assert caught.value.code == 400
    assert json.loads(caught.value.read())["error"] == "body is not JSON"


def test_two_jobs_into_one_dataset_are_refused_not_queued(serving, source_csv):
    """One dataset directory has one writer. The second answer says so instead of failing later."""
    base, server = serving
    source, _rows = source_csv
    body = {"csv": str(source), "dataset": "contended", "tz": "UTC"}
    status, first = _request(base, "/v1/jobs", token=server.auth_token, method="POST", body=body)
    assert status == 201, first
    status, second = _request(base, "/v1/jobs", token=server.auth_token, method="POST", body=body)
    assert status == 409, second
    assert "one dataset directory has one writer" in second["detail"] or "already" in second["detail"]


# ── acting on a job ───────────────────────────────────────────────────────────


def test_cancel_and_resume_are_answered_with_the_record(exported, tmp_path: pathlib.Path, source_csv):
    """Without a worker: queue, cancel before it starts, resume, and read the record back."""
    token_file = tmp_path.parent / f"{tmp_path.name}-actions" / "api-token"
    server, thread = serve_in_background(
        exported.parent, port=0, token_file=token_file, worker=False
    )
    host, port = server.server_address[:2]
    base = f"http://{host}:{port}"
    source, _rows = source_csv
    try:
        status, created = _request(
            base,
            "/v1/jobs",
            token=server.auth_token,
            method="POST",
            body={"csv": str(source), "dataset": "actioned", "tz": "UTC"},
        )
        assert status == 201, created
        job_id = created["job"]["job_id"]

        status, cancelled = _request(
            base, f"/v1/jobs/{job_id}/cancel", token=server.auth_token, method="POST"
        )
        assert status == 200, cancelled
        assert cancelled["job"]["state"] == "CANCELLED"

        status, resumed = _request(
            base, f"/v1/jobs/{job_id}/resume", token=server.auth_token, method="POST"
        )
        assert status == 200, resumed
        assert resumed["job"]["state"] == "QUEUED"
        # `describe` is the flat view; the flag itself lives in the stored record.
        raw = JobStore(server.jobs_root).get(job_id)
        assert raw["request"]["resume"] is True

        status, _payload = _request(
            base, "/v1/jobs/job-does-not-exist/cancel", token=server.auth_token, method="POST"
        )
        assert status == 404

        status, _payload = _request(
            base, f"/v1/jobs/{job_id}/delete", token=server.auth_token, method="POST"
        )
        assert status == 404
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_a_get_on_an_action_route_writes_nothing(serving):
    """The action routes are POST-only; a GET is answered as a bad job id, never as an action."""
    base, server = serving
    status, payload = _request(base, "/v1/jobs/whatever/cancel", token=server.auth_token)
    assert status in (400, 404), payload
    status, payload = _request(base, "/v1/jobs", token=server.auth_token)
    assert status == 200
    assert payload["jobs"] == [], "a GET must not have created anything"


# ── the source picker ────────────────────────────────────────────────────────


def test_sources_lists_csv_files_newest_first_without_reading_them(serving, tmp_path: pathlib.Path):
    base, server = serving
    older = tmp_path / "older.csv"
    newer = tmp_path / "newer.csv"
    older.write_text("a\n1\n", encoding="utf-8")
    newer.write_text("a\n2\n", encoding="utf-8")
    ignored = tmp_path / "notes.md"
    ignored.write_text("not a source", encoding="utf-8")
    import os

    os.utime(older, (1_700_000_000, 1_700_000_000))
    os.utime(newer, (1_800_000_000, 1_800_000_000))

    status, payload = _request(base, f"/v1/sources?dir={tmp_path}", token=server.auth_token)
    assert status == 200, payload
    names = [entry["name"] for entry in payload["sources"]]
    assert names[0] == "newer.csv"
    assert "notes.md" not in names
    entry = payload["sources"][0]
    assert entry["size_bytes"] > 0
    assert entry["modified_utc_us"] == 1_800_000_000 * 1_000_000
    assert payload["truncated"] is False


def test_sources_needs_an_absolute_directory(serving):
    base, server = serving
    status, payload = _request(base, "/v1/sources?dir=relative/path", token=server.auth_token)
    assert status == 400
    assert "absolute" in payload["error"]


def test_sources_of_a_missing_directory_is_a_404_not_an_empty_list(serving, tmp_path: pathlib.Path):
    """An empty list would read as "this folder has no CSVs", which is a different fact."""
    base, server = serving
    status, payload = _request(base, f"/v1/sources?dir={tmp_path}/nope", token=server.auth_token)
    assert status == 404
    assert payload["error"] == "no such directory"
