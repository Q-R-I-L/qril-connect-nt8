"""WP-16, local half: a members-only connection that is off by default, scoped, revocable — and has
no transport at all.

The tests that matter are the negative ones: a fresh state sends nothing, an account is required,
a non-qril.io endpoint is refused, a development pairing cannot stage data for the DataVault, the
token is never printed, revocation works without a network, and the commands that must not connect
do not.
"""

from __future__ import annotations

import json
import socket

import pytest

from qril_connect import cli
from qril_connect.demo import build_demo
from qril_connect.integrations import qril
from qril_connect.model import UsageError

TOKEN = "qr_test_" + "a1b2c3d4e5f6" * 3
ACCOUNT = "marius@qril.io"
ENDPOINT = "https://api.qril.io"


@pytest.fixture
def state(tmp_path):
    directory = tmp_path / "state"
    directory.mkdir()
    return directory


def pair(state, **over):
    base = {"endpoint": ENDPOINT, "token": TOKEN, "account_id": ACCOUNT, "state": state}
    base.update(over)
    return qril.adopt(**base)  # type: ignore[arg-type]


# ── off by default ──────────────────────────────────────────────────────────

def test_a_fresh_install_is_not_paired_and_sends_nothing(state):
    record = qril.status(state=state)
    assert record["paired"] is False
    assert record["path"].endswith("pairing.json")
    assert "off by default" in record["note"]
    assert not (state / "pairing.json").exists()


def test_the_bare_pair_command_refuses_instead_of_inventing_a_handshake(capsys):
    """Exit 1 with the reason: the transport does not exist, and the command says so."""
    assert cli.main(["pair"]) == 1
    error = capsys.readouterr().err
    assert "not implemented" in error
    assert "nothing was sent" in error


# ── membership is the gate ──────────────────────────────────────────────────

def test_pairing_without_an_account_is_refused(state):
    with pytest.raises(UsageError) as error:
        qril.adopt(endpoint=ENDPOINT, token=TOKEN, account_id="  ", state=state)
    assert "membership feature" in str(error.value)
    assert not (state / "pairing.json").exists()


def test_an_endpoint_that_is_not_qril_io_is_refused(state):
    """The connection is a qril.io membership feature, not a generic remote."""
    with pytest.raises(UsageError) as error:
        qril.adopt(endpoint="https://example.com", token=TOKEN, account_id=ACCOUNT, state=state)
    assert "qril.io only" in str(error.value)
    assert not (state / "pairing.json").exists()


def test_a_lookalike_host_does_not_pass_the_allowlist(state):
    with pytest.raises(UsageError):
        qril.adopt(endpoint="https://qril.io.evil.example", token=TOKEN, account_id=ACCOUNT, state=state)


def test_plain_http_to_qril_io_is_refused(state):
    with pytest.raises(UsageError) as error:
        qril.adopt(endpoint="http://api.qril.io", token=TOKEN, account_id=ACCOUNT, state=state)
    assert "https" in str(error.value)


def test_loopback_http_needs_the_dev_flag_and_is_marked_as_not_a_member_pairing(state):
    with pytest.raises(UsageError):
        qril.adopt(endpoint="http://127.0.0.1:8501", token=TOKEN, account_id=ACCOUNT, state=state)
    record = qril.adopt(
        endpoint="http://127.0.0.1:8501", token=TOKEN, account_id=ACCOUNT, dev=True, state=state
    )
    assert record["membership"] == "local-dev"
    assert record["endpoint_kind"] == "local-dev"


def test_an_unknown_scope_is_refused_so_an_order_token_cannot_be_stored(state):
    with pytest.raises(UsageError) as error:
        pair(state, scopes=("orders:write",))
    assert "not known in this release" in str(error.value)
    assert not (state / "pairing.json").exists()


def test_a_pairing_must_expire(state):
    with pytest.raises(UsageError):
        pair(state, ttl_days=0)


# ── the record ──────────────────────────────────────────────────────────────

def test_adopting_a_token_writes_a_600_file_with_a_fingerprint_not_the_token(state):
    token_file = state.parent / "token.txt"
    token_file.write_text(TOKEN, encoding="utf-8")
    token_file.chmod(0o600)
    record = qril.adopt(
        endpoint=ENDPOINT,
        token=qril.read_token_file(token_file),
        account_id=ACCOUNT,
        state=state,
    )
    assert record["paired"] is True
    assert record["account_id"] == ACCOUNT
    assert record["membership"] == "unverified"
    assert record["token_fingerprint"] == qril.fingerprint(TOKEN)
    assert TOKEN not in json.dumps(record)
    assert record["scopes"] == ["datasets:read"]
    assert record["file_mode"] == "0o600"
    assert (state / "pairing.json").stat().st_mode & 0o777 == 0o600


def test_an_expired_record_is_reported_as_not_usable_not_as_paired(state):
    pair(state, ttl_days=1)
    path = state / "pairing.json"
    record = json.loads(path.read_text())
    record["expires_at"] = "2020-01-01T00:00:00+00:00"
    path.write_text(json.dumps(record))
    status = qril.status(state=state)
    assert status["paired"] is False
    assert "expired" in (status["problem"] or "")


def test_revocation_works_without_a_network_and_deletes_the_record(state):
    pair(state)
    assert (state / "pairing.json").exists()
    result = qril.revoke(state=state)
    assert result["revoked"] is True
    assert result["paired"] is False
    assert not (state / "pairing.json").exists()
    assert "revoke it in the QRIL account as well" in result["note"]


def test_the_status_command_prints_nothing_secret(state, capsys):
    token_file = state.parent / "token.txt"
    token_file.write_text(TOKEN, encoding="utf-8")
    assert cli.main(["pair", "adopt", "--endpoint", ENDPOINT, "--account", ACCOUNT,
                     "--token-file", str(token_file), "--state", str(state)]) == 0
    captured = capsys.readouterr().out
    assert TOKEN not in captured
    assert "sha256:" in captured
    assert ACCOUNT in captured
    assert "unverified until the QRIL API answers" in captured
    assert "not implemented" in captured


def test_the_cli_status_of_an_unpaired_state_says_off_by_default(state, capsys):
    assert cli.main(["pair", "status", "--state", str(state)]) == 0
    assert "off by default" in capsys.readouterr().out


# ── staging is members-only ─────────────────────────────────────────────────

def test_staging_without_a_pairing_is_refused(tmp_path):
    dataset = build_demo(tmp_path)["with_calendar"]
    with pytest.raises(UsageError) as error:
        qril.prepare(dataset, tmp_path / "stage", state=tmp_path / "state")
    message = str(error.value)
    assert "registered qril.io members only" in message
    assert "nothing can be staged" in message
    assert not (tmp_path / "stage").exists()


def test_staging_with_a_development_pairing_is_refused(tmp_path):
    dataset = build_demo(tmp_path)["with_calendar"]
    state = tmp_path / "state"
    state.mkdir()
    qril.adopt(endpoint="http://127.0.0.1:8501", token=TOKEN, account_id=ACCOUNT, dev=True, state=state)
    with pytest.raises(UsageError) as error:
        qril.prepare(dataset, tmp_path / "stage", state=state)
    assert "local development" in str(error.value)


def test_staging_with_a_member_pairing_writes_metadata_and_checksums_but_no_data(tmp_path):
    dataset = build_demo(tmp_path)["with_calendar"]
    state = tmp_path / "state"
    state.mkdir()
    pair(state)
    summary = qril.prepare(dataset, tmp_path / "stage", state=state)
    assert summary["sent"] is False
    assert summary["data_included"] is False
    record = json.loads((tmp_path / "stage" / "prepare.json").read_text())
    assert record["sent"] is False
    assert record["account_id"] == ACCOUNT
    assert record["dataset"]["dataset_id"]
    assert record["files"] and all("sha256" in entry for entry in record["files"])
    assert not (tmp_path / "stage" / "data").exists()
    assert "nothing has been sent" in (tmp_path / "stage" / "README.txt").read_text().lower()


def test_including_the_data_copies_and_verifies_every_partition(tmp_path):
    dataset = build_demo(tmp_path)["with_calendar"]
    state = tmp_path / "state"
    state.mkdir()
    pair(state)
    summary = qril.prepare(dataset, tmp_path / "stage", include_data=True, state=state)
    assert summary["data_included"] is True
    record = json.loads((tmp_path / "stage" / "prepare.json").read_text())
    copied = sorted((tmp_path / "stage" / "data").rglob("*.parquet"))
    assert len(copied) == len(record["files"])
    for entry in record["files"]:
        assert (tmp_path / "stage" / "data" / entry["path"]).exists()


def test_staging_into_a_non_empty_directory_is_refused(tmp_path):
    dataset = build_demo(tmp_path)["with_calendar"]
    state = tmp_path / "state"
    state.mkdir()
    pair(state)
    out = tmp_path / "stage"
    out.mkdir()
    (out / "already.txt").write_text("x", encoding="utf-8")
    with pytest.raises(UsageError) as error:
        qril.prepare(dataset, out, state=state)
    assert "not empty" in str(error.value)


def test_staging_refuses_a_dataset_without_manifest(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    pair(state)
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(UsageError) as error:
        qril.prepare(empty, tmp_path / "stage", state=state)
    assert "manifest" in str(error.value)


def test_the_prepare_command_prints_that_nothing_was_sent(tmp_path, capsys):
    dataset = build_demo(tmp_path)["with_calendar"]
    state = tmp_path / "state"
    state.mkdir()
    pair(state)
    code = cli.main(["qril-prepare", "--dataset", str(dataset), "--out", str(tmp_path / "stage"),
                     "--state", str(state)])
    assert code == 0
    assert "nothing sent" in capsys.readouterr().out


# ── the network guard ───────────────────────────────────────────────────────

def test_the_commands_that_must_not_touch_the_network_do_not(tmp_path, monkeypatch, capsys):
    """Replace the socket layer: if any of these commands connects, the test fails here."""
    connects: list[object] = []

    def spy_connect(self, address):  # type: ignore[no-untyped-def]
        connects.append(address)
        raise AssertionError(f"unexpected network connection to {address!r}")

    def spy_create(address, *args, **kwargs):  # type: ignore[no-untyped-def]
        connects.append(address)
        raise AssertionError(f"unexpected network connection to {address!r}")

    monkeypatch.setattr(socket.socket, "connect", spy_connect)
    monkeypatch.setattr(socket, "create_connection", spy_create)

    dataset = build_demo(tmp_path)["clean"]
    state = tmp_path / "state"
    state.mkdir()
    pair(state)
    assert cli.main(["version"]) == 0
    assert cli.main(["doctor"]) == 0
    assert cli.main(["pair", "status", "--state", str(state)]) == 0
    assert cli.main(["qril-prepare", "--dataset", str(dataset), "--out", str(tmp_path / "stage"),
                     "--state", str(state)]) == 0
    assert cli.main(["manifest", str(dataset)]) == 0
    assert connects == []
