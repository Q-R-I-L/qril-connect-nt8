"""Determinism, manifest integrity and the loopback guard.

Three promises that are easy to claim and cheap to fake — so they are tested here.
"""

from __future__ import annotations

import json
import pathlib
import urllib.request

import pytest

from qril_connect.api import make_server
from qril_connect.demo import build_demo
from qril_connect.io_parquet import sha256_file, write_bars_parquet
from qril_connect.manifest import verify_manifest
from qril_connect.model import Bar


def _bars() -> list[Bar]:
    return [
        Bar(
            instrument="MNQ",
            contract="MNQ 12-26",
            timeframe="1m",
            timestamp_semantics="close",
            bar_utc_us=1_760_000_000_000_000 + i * 60_000_000,
            open=21000.0 + i,
            high=21001.0 + i,
            low=20999.0 + i,
            close=21000.5 + i,
            volume=10 + i,
        )
        for i in range(100)
    ]


def test_two_exports_are_byte_identical(tmp_path):
    first = write_bars_parquet(tmp_path / "a.parquet", _bars())
    second = write_bars_parquet(tmp_path / "b.parquet", _bars())
    assert first["sha256"] == second["sha256"], "an export is only auditable if it is reproducible"


def test_row_order_does_not_change_the_file(tmp_path):
    first = write_bars_parquet(tmp_path / "a.parquet", _bars())
    second = write_bars_parquet(tmp_path / "b.parquet", list(reversed(_bars())))
    assert first["sha256"] == second["sha256"]


def test_manifest_verifies_and_detects_tampering(tmp_path):
    paths = build_demo(tmp_path)
    dataset = paths["with_calendar"]
    assert verify_manifest(dataset) == []

    target = min((dataset / "bars").glob("*.parquet"))
    original = target.read_bytes()
    target.write_bytes(original[:-8] + b"tampered")
    problems = verify_manifest(dataset)
    assert problems and "checksum mismatch" in problems[0]
    assert sha256_file(target)


def test_manifest_verifies_an_execution_dataset_that_keeps_files_at_the_root(tmp_path):
    """`executions/` and `trades/` sit at the dataset root, not under `bars/` — the manifest says so."""
    import csv

    from qril_connect.executions import read_executions_csv, write_executions

    source = tmp_path / "fills.csv"
    with source.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "account_id", "instrument", "contract", "execution_id", "order_id", "side",
                "quantity", "price", "utc_us", "commission", "commission_source",
            ],
        )
        writer.writeheader()
        writer.writerow(
            {
                "account_id": "SIM-1", "instrument": "MNQ", "contract": "MNQ 12-26",
                "execution_id": "e1", "order_id": "o1", "side": "buy", "quantity": 1,
                "price": 21000.0, "utc_us": 1_789_000_000_000_000, "commission": 1.25,
                "commission_source": "broker",
            }
        )
    dataset = tmp_path / "exec"
    write_executions(dataset, read_executions_csv(source, tz="UTC"), source_path=source, tz="UTC")

    assert verify_manifest(dataset) == []
    target = min((dataset / "executions").rglob("*.parquet"))
    target.write_bytes(target.read_bytes()[:-8] + b"tampered")
    assert "checksum mismatch" in verify_manifest(dataset)[0]


def test_api_refuses_non_loopback_bind(tmp_path):
    with pytest.raises(SystemExit) as exc:
        make_server(pathlib.Path(tmp_path), host="0.0.0.0", port=0)
    assert "loopback" in str(exc.value)


def test_api_serves_health_and_datasets(tmp_path):
    build_demo(tmp_path)
    server = make_server(tmp_path, host="127.0.0.1", port=0, token_file=tmp_path.parent / "api-token-integrity")
    host, port = server.server_address[:2]
    import threading

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    auth = {"Authorization": f"Bearer {server.auth_token}"}
    try:
        with urllib.request.urlopen(
            urllib.request.Request(f"http://{host}:{port}/v1/health", headers=auth)
        ) as resp:
            body = json.loads(resp.read())
        assert body["status"] == "ok"
        assert body["tool"] == "qril-connect"

        with urllib.request.urlopen(
            urllib.request.Request(f"http://{host}:{port}/v1/datasets", headers=auth)
        ) as resp:
            datasets = json.loads(resp.read())["datasets"]
        assert {d["name"] for d in datasets} == {"with_calendar", "no_calendar", "clean"}
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_api_has_exactly_one_write_endpoint(tmp_path):
    """The queue is the only thing a POST may create; this is the audit's version of that rule."""
    server = make_server(tmp_path, host="127.0.0.1", port=0, token_file=tmp_path.parent / "api-token-integrity2")
    host, port = server.server_address[:2]
    import threading

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        request = urllib.request.Request(
            f"http://{host}:{port}/v1/datasets",
            data=b"{}",
            method="POST",
            headers={"Authorization": f"Bearer {server.auth_token}"},
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(request)
        assert exc.value.code == 404
    finally:
        server.shutdown()
        thread.join(timeout=5)
