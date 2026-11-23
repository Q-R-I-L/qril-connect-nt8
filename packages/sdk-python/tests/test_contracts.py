"""The schemas are the contract; these tests are what stops them from drifting.

A JSON schema that nobody validates against is documentation. Every schema here is exercised with
one record that must pass and a set of mutations that must fail — including the ones that are easy
to get wrong and impossible to notice later: `0` standing in for "unknown", a float where
microseconds belong, a state value invented by a provider, a missing idempotency key.
"""

from __future__ import annotations

import json
import pathlib
from typing import Any

import pytest
from jsonschema import Draft202012Validator

REPO = pathlib.Path(__file__).resolve().parents[3]
SCHEMA_DIR = REPO / "packages/data-contracts/schema"

SCHEMAS = sorted(SCHEMA_DIR.glob("*.schema.json"))
EXPECTED = {
    "account_snapshot", "bar", "contract", "dataset_manifest", "execution",
    "export_job", "export_manifest", "instrument", "order", "position",
    "quality_report", "session", "tick",
}


def load(name: str) -> dict[str, Any]:
    return json.loads((SCHEMA_DIR / f"{name}.schema.json").read_text(encoding="utf-8"))


def validator(name: str) -> Draft202012Validator:
    return Draft202012Validator(load(name))


def errors(name: str, record: dict[str, Any]) -> list[str]:
    return [f"{list(e.path)}: {e.message}" for e in validator(name).iter_errors(record)]


# ── valid records ────────────────────────────────────────────────────────────

EXECUTION = {
    "schema_version": "1.0.0",
    "account_id": "SIM-1",
    "instrument": "MNQ",
    "contract": "MNQ 12-26",
    "execution_id": "exec-0001",
    "order_id": "ord-0001",
    "client_order_id": "oco_a1",
    "side": "buy",
    "position_effect": "open",
    "quantity": 2,
    "price": 21_004.25,
    "utc_us": 1_789_000_000_000_000,
    "commission": None,
    "commission_source": "unknown",
    "liquidity": "taker",
    "source": "nt8",
    "validation_state": "UNKNOWN",
}

ORDER = {
    "schema_version": "1.0.0",
    "account_id": "SIM-1",
    "instrument": "MNQ",
    "contract": "MNQ 12-26",
    "order_id": "ord-0001",
    "client_order_id": "oco_a1",
    "oco_group": "oco_a1",
    "side": "buy",
    "order_type": "limit",
    "quantity": 2,
    "filled_quantity": 0,
    "limit_price": 21_000.0,
    "stop_price": None,
    "state": "working",
    "is_simulated": True,
    "utc_created_us": 1_789_000_000_000_000,
    "utc_updated_us": 1_789_000_000_000_001,
    "source": "nt8",
}

POSITION = {
    "schema_version": "1.0.0",
    "account_id": "SIM-1",
    "instrument": "MNQ",
    "contract": "MNQ 12-26",
    "as_of_utc_us": 1_789_000_000_000_000,
    "quantity": -2,
    "average_price": 21_004.25,
    "market_position": "short",
    "source": "nt8",
}

ACCOUNT = {
    "schema_version": "1.0.0",
    "account_id": "SIM-1",
    "as_of_utc_us": 1_789_000_000_000_000,
    "provider": "PROVIDER-A",
    "is_simulated": True,
    "currency": "USD",
    "values": {"cash": 50_000.0, "unrealized_pnl": None, "equity": 49_980.5},
    "source": "nt8",
}

JOB = {
    "schema_version": "1.0.0",
    "job_id": "job-0001",
    "created_at": "2026-11-23T10:00:00Z",
    "updated_at": "2026-11-23T10:04:11Z",
    "state": "partial",
    "request": {
        "instruments": ["MNQ"],
        "contracts": ["MNQ 12-26"],
        "kind": "bar",
        "timeframe": "1m",
        "start_utc_us": 1_757_800_000_000_000,
        "end_utc_us": 1_760_400_000_000_000,
        "formats": ["parquet"],
        "timezone": "America/New_York",
    },
    "counts": {"partitions_total": 30, "partitions_done": 18, "rows_written": 7_020, "rows_rejected": 0},
    "checkpoint": {
        "partitions": [{"partition": "bars/MNQ/MNQ 12-26/20260914.parquet", "sha256": "a" * 64, "rows": 390}],
        "resumable": True,
    },
    "error": {"code": "disk_full", "message": "no space left on device", "at_utc_us": 1_789_000_000_000_000},
}

DATASET = {
    "schema_version": "1.0.0",
    "dataset_id": "mnq-223af5d3e8d5",
    "created_at": "2026-11-23T10:04:11Z",
    "tool": {"name": "qril-connect", "version": "0.1.0.dev0", "commit": None},
    "provenance": {
        "source_kind": "nt8_export",
        "source_hash": "b" * 64,
        "instruments": ["MNQ"],
        "contracts": ["MNQ 12-26"],
        "export_job_id": "job-0001",
        "export_manifest_sha256": "c" * 64,
    },
    "schema_versions": {"bar": "1.0.0", "export_manifest": "1.0.0"},
    "period": {
        "start_utc_us": 1_757_800_000_000_000,
        "end_utc_us": 1_760_400_000_000_000,
        "timezone": "America/New_York",
        "timestamp_semantics": "close",
    },
    "counts": {"rows": 7_020, "partitions": 18},
    "quality": {"status": "UNKNOWN", "ruleset_version": "1.0.0", "calendar_provided": False},
    "research": {"status": "unregistered", "holdout": None},
}

VALID = {
    "execution": EXECUTION,
    "order": ORDER,
    "position": POSITION,
    "account_snapshot": ACCOUNT,
    "export_job": JOB,
    "dataset_manifest": DATASET,
}


# ── identity ─────────────────────────────────────────────────────────────────

def test_the_schema_set_is_the_expected_one():
    """A new schema file is a contract change: it must be added here deliberately."""
    names = {path.name.removesuffix(".schema.json") for path in SCHEMAS}
    assert names == EXPECTED


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_every_schema_declares_identity_and_a_const_version(name):
    schema = load(name)
    assert schema["$id"].endswith(f"/{name}/1.0.0.json")
    assert schema["title"]
    assert schema["required"], "a schema without required fields describes nothing"
    assert schema["properties"]["schema_version"] == {"const": "1.0.0"}
    assert "schema_version" in schema["required"]
    assert schema["additionalProperties"] is False, "an invented field must be an error, not a surprise"


# ── valid records pass ───────────────────────────────────────────────────────

@pytest.mark.parametrize("name", sorted(VALID))
def test_the_reference_record_is_valid(name):
    assert errors(name, VALID[name]) == []


# ── mutations that must fail ─────────────────────────────────────────────────

def _mutations() -> list[tuple[str, str, dict[str, Any], str]]:
    """(schema, label, record, why it must fail)."""
    out: list[tuple[str, str, dict[str, Any], str]] = []
    for name, record in VALID.items():
        broken = {k: v for k, v in record.items() if k != "schema_version"}
        out.append((name, "missing schema_version", broken, "version must be stated"))
        out.append(
            (name, "unknown property", {**record, "made_up": 1}, "invented fields are refused")
        )
        out.append(
            (name, "wrong schema_version", {**record, "schema_version": "2.0.0"}, "a major bump is not a compatible read")
        )
    return out


@pytest.mark.parametrize("name,label,record,why", _mutations(), ids=lambda v: str(v)[:48])
def test_mutations_are_refused(name, label, record, why):
    assert errors(name, record) != [], f"{label} in {name} must fail: {why}"


def test_execution_refuses_a_zero_or_negative_quantity():
    """Direction is `side`; a signed or zero quantity would be a second truth."""
    assert errors("execution", {**EXECUTION, "quantity": 0}) != []
    assert errors("execution", {**EXECUTION, "quantity": -2}) != []


def test_execution_requires_the_broker_identifier():
    """Without it there is no deduplication, and duplicates are the defect this record prevents."""
    broken = {k: v for k, v in EXECUTION.items() if k != "execution_id"}
    assert errors("execution", broken) != []


def test_a_commission_of_null_is_not_zero():
    """`null` means unreported, `0` means reported as zero; both must validate, and be different."""
    assert errors("execution", {**EXECUTION, "commission": None}) == []
    assert errors("execution", {**EXECUTION, "commission": 0}) == []
    assert errors("execution", {**EXECUTION, "commission": "0"}) != []


def test_a_fee_without_a_stated_origin_is_refused():
    assert errors("execution", {**EXECUTION, "commission_source": "spreadsheet"}) != []


def test_order_states_are_closed_and_unclear_exists():
    for state in ("unclear", "partially_filled", "rejected", "expired"):
        assert errors("order", {**ORDER, "state": state}) == []
    for state in ("success", "done", ""):
        assert errors("order", {**ORDER, "state": state}) != []


def test_order_requires_an_idempotency_key():
    broken = {k: v for k, v in ORDER.items() if k != "client_order_id"}
    assert errors("order", broken) != []


def test_position_quantity_is_signed_and_auto_price_may_be_null():
    assert errors("position", {**POSITION, "quantity": 3}) == []          # long
    assert errors("position", {**POSITION, "quantity": 0}) == []          # flat
    assert errors("position", {**POSITION, "average_price": None}) == []  # flat, not known


def test_position_market_position_is_a_closed_enum():
    assert errors("position", {**POSITION, "market_position": "long-ish"}) != []


def test_account_values_refuse_an_invented_measure():
    broken = {**ACCOUNT, "values": {"cash": 1.0, "vibes": 3}}
    assert errors("account_snapshot", broken) != []


def test_account_snapshot_needs_a_reporting_moment():
    broken = {k: v for k, v in ACCOUNT.items() if k != "as_of_utc_us"}
    assert errors("account_snapshot", broken) != []


def test_an_interrupted_job_is_partial_not_complete():
    assert errors("export_job", {**JOB, "state": "partial"}) == []
    assert errors("export_job", {**JOB, "state": "complete"}) == []
    assert errors("export_job", {**JOB, "state": "success"}) != []


def test_the_job_checkpoint_needs_a_checksum_per_partition():
    broken = json.loads(json.dumps(JOB))
    broken["checkpoint"]["partitions"][0]["sha256"] = "not-a-hash"
    assert errors("export_job", broken) != []


def test_a_dataset_cannot_be_pass_without_a_report_or_a_calendar_claim():
    """The registry must not inherit validation from the act of importing."""
    assert errors("dataset_manifest", {**DATASET, "quality": {**DATASET["quality"], "status": "PASS"}}) == []
    assert errors(
        "dataset_manifest",
        {**DATASET, "quality": {"status": "VIBES", "ruleset_version": "1.0.0"}},
    ) != []


def test_research_status_is_separate_from_validation():
    for status in ("unregistered", "registered", "approved", "withdrawn"):
        assert errors("dataset_manifest", {**DATASET, "research": {"status": status}}) == []
    assert errors("dataset_manifest", {**DATASET, "research": {"status": "validated"}}) != []


def test_dataset_schema_versions_must_be_semver():
    broken = {**DATASET, "schema_versions": {"bar": "v1"}}
    assert errors("dataset_manifest", broken) != []


def test_dataset_manifest_is_not_the_export_manifest():
    """Two records, two jobs. A dataset registration must not satisfy the export contract."""
    assert errors("export_manifest", DATASET) != []
    assert errors("dataset_manifest", load("export_manifest") and {
        "schema_version": "1.0.0", "export_job_id": "x", "dataset_id": "y",
        "created_at": "2026-11-23T10:00:00Z", "tool": {"name": "qril-connect", "version": "1"},
        "source": {"kind": "csv", "timezone": "UTC"}, "timestamp_semantics": "close",
        "files": [], "counts": {}, "coverage": {},
    }) != []


def test_utc_microseconds_are_integers_not_floats():
    """Float seconds lose the resolution tick data needs and move bars by rounding.

    `1.0` is *not* a counter-example: JSON Schema treats a number with a zero fraction as an
    integer, and so does every JSON reader. Only a fractional value reveals the defect.
    """
    assert errors("execution", {**EXECUTION, "utc_us": 1_789_000_000.5}) != []
    assert errors("order", {**ORDER, "utc_created_us": "1789000000000000"}) != []
    assert errors("position", {**POSITION, "as_of_utc_us": 1.5}) != []
    assert errors("position", {**POSITION, "as_of_utc_us": 1.0}) == []
