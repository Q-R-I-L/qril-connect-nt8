"""WP-16, local half: off by default, explicit, revocable — and no transport at all.

The tests that matter here are the negative ones: a fresh state sends nothing, the token is never
printed, a plain-http endpoint is refused, an unknown scope is refused, revocation works without a
network, and staging is not an upload.
"""

from __future__ import annotations

import json
import socket

import pytest

from qril_connect import cli, qril
from qril_connect.demo import build_demo
from qril_connect.model import UsageError

TOKEN = "qr_test_" + "a1b2c3d4e5f6" * 3


@pytest.fixture
def state(tmp_path):
    directory = tmp_path / "state"
    directory.mkdir()
    return directory


def test_a_fresh_install_is_not_paired_and_sends_nothing(state):
    record = qril.status(state=state)
    assert record["paired"] is False
    assert record["path"].endswith("pairing.json")
    assert "off by default" in record["note"]
    assert not (state / "pairing.json").exists()


def test_adopting_a_token_writes_a_600_file_with_a_fingerprint_not_the_token_in_status(state):
    token_file = state.parent / "token.txt"
    token_file.write_text(TOKEN, encoding="utf-8")
    token_file.chmod(0o600)
    record = qril.adopt(
        endpoint="https://qril.example/api", token=qril.read_token_file(token_file), state=state
    )
    assert record["paired"] is True
    assert record["token_fingerprint"] == qril.fingerprint(TOKEN)
    assert TOKEN not in json.dumps(record)
    assert record["scopes"] == ["datasets:read"]
    assert record["file_mode"] == "0o600"
    assert (state / "pairing.json").stat().st_mode & 0o777 == 0o600


def test_plain_http_to_a_remote_host_is_refused(state):
    with pytest.raises(UsageError) as error:
        qril.adopt(endpoint="http://qril.example/api", token=TOKEN, state=state)
    assert "https" in str(error.value)


def test_loopback_http_is_accepted_for_local_development(state):
    record = qril.adopt(endpoint="http://127.0.0.1:8501", token=TOKEN, state=state)
    assert record["endpoint"] == "http://127.0.0.1:8501"


def test_an_unknown_scope_is_refused_so_an_order_token_cannot_be_stored(state):
    with pytest.raises(UsageError) as error:
        qril.adopt(endpoint="https://x.example", token=TOKEN, scopes=("orders:write",), state=state)
    assert "not known in this release" in str(error.value)
    assert not (state / "pairing.json").exists()


def test_a_pairing_must_expire(state):
    with pytest.raises(UsageError):
        qril.adopt(endpoint="https://x.example", token=TOKEN, ttl_days=0, state=state)


def test_revocation_works_without_a_network_and_deletes_the_record(state):
    qril.adopt(endpoint="https://x.example", token=TOKEN, state=state)
    assert (state / "pairing.json").exists()
    result = qril.revoke(state=state)
    assert result["revoked"] is True
    assert result["paired"] is False
    assert not (state / "pairing.json").exists()
    assert "revoke it in the QRIL account as well" in result["note"]


def test_an_expired_record_is_reported_as_not_usable_not_as_paired(state):
    qril.adopt(endpoint="https://x.example", token=TOKEN, ttl_days=1, state=state)
    path = state / "pairing.json"
    record = json.loads(path.read_text())
    record["expires_at"] = "2020-01-01T00:00:00+00:00"
    path.write_text(json.dumps(record))
    status = qril.status(state=state)
    assert status["paired"] is False
    assert "expired" in (status["problem"] or "")


def test_the_bare_pair_command_refuses_instead_of_inventing_a_handshake(capsys):
    """Exit 1 with the reason: the transport does not exist, and the command says so."""
    assert cli.main(["pair"]) == 1
    error = capsys.readouterr().err
    assert "not implemented" in error
    assert "nothing was sent" in error


def test_the_status_command_prints_nothing_secret(state, capsys):
    token_file = state.parent / "token.txt"
    token_file.write_text(TOKEN, encoding="utf-8")
    assert cli.main(["pair", "adopt", "--endpoint", "https://x.example",
                     "--token-file", str(token_file), "--state", str(state)]) == 0
    captured = capsys.readouterr().out
    assert TOKEN not in captured
    assert "sha256:" in captured
    assert "not implemented" in captured


def test_the_cli_status_of_an_unpaired_state_says_off_by_default(state, capsys):
    assert cli.main(["pair", "status", "--state", str(state)]) == 0
    out = capsys.readouterr().out
    assert "off by default" in out


# ── staging ─────────────────────────────────────────────────────────────────

def test_staging_writes_metadata_and_checksums_but_no_data_by_default(tmp_path):
    dataset = build_demo(tmp_path)["with_calendar"]
    summary = qril.prepare(dataset, tmp_path / "stage")
    assert summary["sent"] is False
    assert summary["data_included"] is False
    record = json.loads((tmp_path / "stage" / "prepare.json").read_text())
    assert record["sent"] is False
    assert record["dataset"]["dataset_id"]
    assert record["files"] and all("sha256" in entry for entry in record["files"])
    assert not (tmp_path / "stage" / "data").exists()
    assert "nothing has been sent" in (tmp_path / "stage" / "README.txt").read_text().lower()


def test_including_the_data_copies_and_verifies_every_partition(tmp_path):
    dataset = build_demo(tmp_path)["with_calendar"]
    summary = qril.prepare(dataset, tmp_path / "stage", include_data=True)
    assert summary["data_included"] is True
    record = json.loads((tmp_path / "stage" / "prepare.json").read_text())
    copied = sorted((tmp_path / "stage" / "data").rglob("*.parquet"))
    assert len(copied) == len(record["files"])
    for entry in record["files"]:
        target = tmp_path / "stage" / "data" / entry["path"]
        assert target.exists() and entry["sha256"]


def test_staging_into_a_non_empty_directory_is_refused(tmp_path):
    dataset = build_demo(tmp_path)["with_calendar"]
    out = tmp_path / "stage"
    out.mkdir()
    (out / "already.txt").write_text("x", encoding="utf-8")
    with pytest.raises(UsageError) as error:
        qril.prepare(dataset, out)
    assert "not empty" in str(error.value)


def test_staging_refuses_a_dataset_without_manifest(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(UsageError) as error:
        qril.prepare(empty, tmp_path / "stage")
    assert "manifest" in str(error.value)


def test_the_prepare_command_prints_that_nothing_was_sent(tmp_path, capsys):
    dataset = build_demo(tmp_path)["with_calendar"]
    code = cli.main(["qril-prepare", "--dataset", str(dataset), "--out", str(tmp_path / "stage")])
    assert code == 0
    assert "nothing sent" in capsys.readouterr().out


# ── the network guard ───────────────────────────────────────────────────────

def test_the_commands_that_must_not_touch_the_network_do_not(tmp_path, monkeypatch, capsys):
    """Replace the socket layer: if any of these commands connects, the test fails here."""
    connects: list[object] = []

    real_connect = socket.socket.connect
    real_create = socket.create_connection

    def spy_connect(self, address):  # type: ignore[no-untyped-def]
        connects.append(address)
        raise AssertionError(f"unexpected network connection to {address!r}")

    def spy_create(address, *args, **kwargs):  # type: ignore[no-untyped-def]
        connects.append(address)
        raise AssertionError(f"unexpected network connection to {address!r}")

    monkeypatch.setattr(socket.socket, "connect", spy_connect)
    monkeypatch.setattr(socket, "create_connection", spy_create)

    dataset = build_demo(tmp_path)["clean"]
    assert cli.main(["version"]) == 0
    assert cli.main(["doctor"]) == 0
    assert cli.main(["pair", "status", "--state", str(tmp_path / "state")]) == 0
    assert cli.main(["qril-prepare", "--dataset", str(dataset), "--out", str(tmp_path / "stage")]) == 0
    assert cli.main(["manifest", str(dataset)]) == 0
    assert connects == []
    assert real_connect and real_create  # the spies replaced real functions
