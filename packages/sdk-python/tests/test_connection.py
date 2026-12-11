"""Opening the pipe and reading the greeting (OB-01, the terminal half).

The interesting cases are the unhappy ones, because a greeting is the only place where
an add-on can be *older* than the agent and still answer. Three outcomes must not be
confused: not connected (no pipe answered), incompatible (an answer that does not fit),
and capabilities unknown (an older add-on that does not report a feature list).
"""

from __future__ import annotations

import json
import os
import pathlib
import socket
import threading
from typing import Any

import pytest

from qril_connect import cli
from qril_connect.connection import (
    HISTORY,
    INCOMPATIBLE,
    NOT_CONNECTED,
    OK,
    QUOTES,
    UNKNOWN,
    Hello,
    inspect,
)
from qril_connect.connection import render as render_report
from qril_connect.history import ProtocolError
from qril_connect.model import UsageError


def _hello(**extra: Any) -> dict[str, Any]:
    frame = {
        "protocol": 1,
        "type": "hello",
        "product": "QRIL Connect",
        "addon_version": "0.2.0",
        "nt_version": "8.1.8.4",
        "features": ["history", "quotes"],
    }
    frame.update(extra)
    return frame


def _short_socket() -> pathlib.Path:
    import uuid

    return pathlib.Path("/tmp") / f"qcna-{uuid.uuid4().hex[:8]}.sock"


def _serve_once(target: pathlib.Path, frames: list[dict[str, Any]]) -> tuple[socket.socket, threading.Thread, list[BaseException]]:
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(target))
    server.listen(1)
    errors: list[BaseException] = []

    def serve() -> None:
        try:
            connection, _ = server.accept()
            with connection, connection.makefile("rwb") as handle:
                for frame in frames:
                    handle.write(json.dumps(frame).encode("utf-8") + b"\n")
                handle.flush()
        except BaseException as exc:  # pragma: no cover - only on a broken test server
            errors.append(exc)

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    return server, worker, errors


# -- the greeting, parsed strictly --------------------------------------------


def test_a_full_greeting_reports_its_capabilities() -> None:
    greeting = Hello.from_frame(_hello())
    assert greeting.product == "QRIL Connect"
    assert greeting.protocol == 1
    assert greeting.nt_version == "8.1.8.4"
    assert greeting.offers(HISTORY) is True
    assert greeting.offers("orders") is False
    assert greeting.unknown_features() == []


def test_an_older_add_on_says_nothing_rather_than_guessing() -> None:
    frame = _hello()
    del frame["features"]
    greeting = Hello.from_frame(frame)
    assert greeting.features is None
    assert greeting.offers(QUOTES) is None
    assert greeting.unknown_features() == []


def test_a_newer_capability_is_kept_and_reported_not_refused() -> None:
    greeting = Hello.from_frame(_hello(features=["history", "quotes", "orders"]))
    assert greeting.unknown_features() == ["orders"]


def test_a_non_numeric_protocol_is_refused() -> None:
    with pytest.raises(ProtocolError):
        Hello.from_frame(_hello(protocol="one"))


def test_a_feature_list_that_is_not_a_list_is_refused() -> None:
    with pytest.raises(ProtocolError):
        Hello.from_frame(_hello(features="history,quotes"))


def test_a_missing_nt_version_is_reported_as_missing() -> None:
    frame = _hello(nt_version=None)
    assert Hello.from_frame(frame).nt_version is None


# -- the verdict --------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="unix socket transport does not exist on Windows")
def test_a_matching_add_on_is_ok(tmp_path: pathlib.Path) -> None:
    target = _short_socket()
    server, worker, errors = _serve_once(target, [_hello()])
    try:
        report = inspect(str(target), required=(HISTORY, QUOTES))
    finally:
        worker.join(timeout=10)
        server.close()
        target.unlink(missing_ok=True)
    assert not errors
    assert report.status == OK
    assert report.exit_code == 0
    assert report.hello is not None and report.hello.addon_version == "0.2.0"


@pytest.mark.skipif(os.name == "nt", reason="unix socket transport does not exist on Windows")
def test_an_old_protocol_is_incompatible_not_negotiated(tmp_path: pathlib.Path) -> None:
    target = _short_socket()
    server, worker, errors = _serve_once(target, [_hello(protocol=0)])
    try:
        report = inspect(str(target))
    finally:
        worker.join(timeout=10)
        server.close()
        target.unlink(missing_ok=True)
    assert not errors
    assert report.status == INCOMPATIBLE
    assert report.exit_code == 2
    assert "not negotiated silently" in report.reason


@pytest.mark.skipif(os.name == "nt", reason="unix socket transport does not exist on Windows")
def test_a_missing_capability_is_incompatible_and_named(tmp_path: pathlib.Path) -> None:
    target = _short_socket()
    server, worker, _ = _serve_once(target, [_hello(features=["history"])])
    try:
        report = inspect(str(target), required=(QUOTES,))
    finally:
        worker.join(timeout=10)
        server.close()
        target.unlink(missing_ok=True)
    assert report.status == INCOMPATIBLE
    assert report.missing == (QUOTES,)
    assert "does not offer quotes" in report.reason


@pytest.mark.skipif(os.name == "nt", reason="unix socket transport does not exist on Windows")
def test_an_old_add_on_leaves_the_capability_unconfirmed(tmp_path: pathlib.Path) -> None:
    target = _short_socket()
    frame = _hello()
    del frame["features"]
    server, worker, _ = _serve_once(target, [frame])
    try:
        report = inspect(str(target), required=(QUOTES,))
    finally:
        worker.join(timeout=10)
        server.close()
        target.unlink(missing_ok=True)
    assert report.status == UNKNOWN
    assert report.exit_code == 3
    assert report.unconfirmed == (QUOTES,)
    assert "cannot be confirmed" in report.reason


def test_no_pipe_is_not_connected_and_says_what_to_do(tmp_path: pathlib.Path) -> None:
    report = inspect(str(tmp_path / "absent.sock"), timeout=1)
    assert report.status == NOT_CONNECTED
    assert report.exit_code == 1
    assert "NinjaTrader" in report.reason
    assert report.hello is None


def test_a_capability_this_agent_does_not_know_is_a_usage_error() -> None:
    with pytest.raises(UsageError) as excinfo:
        inspect("qril-connect", required=("orders",), timeout=0.1)
    assert "unknown capability" in str(excinfo.value)


def test_the_rendering_states_what_it_is_not() -> None:
    report = inspect("qril-connect", timeout=0.1)
    text = render_report(report)
    assert "not reached" in text or "NinjaTrader" in text
    assert "status" in text


@pytest.mark.skipif(os.name == "nt", reason="unix socket transport does not exist on Windows")
def test_an_unknown_capability_is_shown_but_not_used(tmp_path: pathlib.Path) -> None:
    target = _short_socket()
    server, worker, _ = _serve_once(target, [_hello(features=["history", "quotes", "orders"])])
    try:
        report = inspect(str(target))
    finally:
        worker.join(timeout=10)
        server.close()
        target.unlink(missing_ok=True)
    text = render_report(report)
    assert "newer than this agent: orders" in text
    assert "a greeting is not a promise" in text


# -- end to end through the CLI ----------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="unix socket transport does not exist on Windows")
def test_cli_exits_with_the_verdict_and_writes_the_report(tmp_path: pathlib.Path) -> None:
    target = _short_socket()
    server, worker, errors = _serve_once(target, [_hello()])
    out = tmp_path / "addon.json"
    try:
        code = cli.main(["addon", "--pipe", str(target), "--require", "history,quotes", "--json", str(out)])
    finally:
        worker.join(timeout=10)
        server.close()
        target.unlink(missing_ok=True)
    assert not errors
    assert code == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["status"] == OK
    assert payload["addon"]["features"] == ["history", "quotes"]
    assert payload["agent"]["protocol"] == 1
