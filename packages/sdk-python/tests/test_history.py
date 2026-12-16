"""The pipe contract, tested against a stand-in add-on.

Everything asserted here is a rule the C# side must obey. The tests run on Linux and
Windows because the protocol is framing, not platform: the framing is exercised through
an in-memory channel, and the unix-socket transport is exercised where it exists.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import pathlib
import socket
import threading
from typing import Any

import pytest

from qril_connect import cli
from qril_connect.history import (
    HistoryRequest,
    HistoryStream,
    HistoryUnavailable,
    LineChannel,
    ProtocolError,
    canonical_row,
    open_pipe,
    pipe_path,
    pull,
)
from qril_connect.model import UsageError

REQ_ID = "test-request"


def _short_socket() -> pathlib.Path:
    """A unix socket path short enough for the 108-byte sockaddr limit."""
    import uuid

    return pathlib.Path("/tmp") / f"qcn-{uuid.uuid4().hex[:8]}.sock"


def _request(**overrides: Any) -> HistoryRequest:
    values: dict[str, Any] = {
        "instrument": "ES",
        "contract": "ES 12-26",
        "start": "2026-11-03",
        "end": "2026-11-05",
    }
    values.update(overrides)
    return HistoryRequest(**values)


def _rows(count: int, *, start_us: int = 1_793_000_000_000_000) -> list[dict[str, Any]]:
    minute = 60 * 1_000_000
    return [
        {
            "bar_utc_us": start_us + index * minute,
            "instrument": "ES",
            "contract": "ES 12-26",
            "open": "18234.25",
            "high": "18240.00",
            "low": "18230.50",
            "close": "18238.75",
            "volume": "1234",
        }
        for index in range(count)
    ]


def _hello(**overrides: Any) -> dict[str, Any]:
    frame: dict[str, Any] = {
        "protocol": 1,
        "type": "hello",
        "product": "QRIL Connect",
        "addon_version": "0.1.0",
        "nt_version": "8.1.4.1",
    }
    frame.update(overrides)
    return frame


def _block(seq: int, rows: list[dict[str, Any]], *, quality: str = "ok") -> dict[str, Any]:
    return {
        "protocol": 1,
        "type": "hist.block",
        "id": REQ_ID,
        "seq": seq,
        "rows": rows,
        "quality": quality,
    }


def _done(rows: list[dict[str, Any]], *, blocks: int = 1, claim_hash: bool = True, **extra: Any) -> dict[str, Any]:
    frame: dict[str, Any] = {
        "protocol": 1,
        "type": "hist.done",
        "id": REQ_ID,
        "blocks": blocks,
        "rows": len(rows),
        "source": "BarsRequest",
    }
    if claim_hash:
        digest = hashlib.sha256()
        for row in rows:
            digest.update(canonical_row(row).encode("utf-8"))
        frame["rows_sha256"] = digest.hexdigest()
    frame.update(extra)
    return frame


class FakeChannel:
    """A channel that answers from a script and records what was sent."""

    def __init__(self, frames: list[dict[str, Any]]) -> None:
        self.sent: list[dict[str, Any]] = []
        self._frames = list(frames)
        self.closed = False

    def send_frame(self, frame: dict[str, Any]) -> None:
        self.sent.append(frame)

    def receive_frame(self) -> dict[str, Any] | None:
        if not self._frames:
            return None
        return self._frames.pop(0)

    def close(self) -> None:
        self.closed = True


def _stream(frames: list[dict[str, Any]], request: HistoryRequest | None = None) -> tuple[HistoryStream, FakeChannel]:
    channel = FakeChannel(frames)
    return pull(channel, request or _request(), request_id=REQ_ID), channel


# -- happy path ---------------------------------------------------------------


def test_pull_reads_blocks_and_reports_what_arrived() -> None:
    rows = _rows(3)
    first, second = rows[:2], rows[2:]
    stream, channel = _stream([_hello(), _block(0, first), _block(1, second), _done(rows, blocks=2)])
    received = list(stream)

    assert received == rows
    assert channel.sent[0]["type"] == "hist.request"
    assert channel.sent[0]["id"] == REQ_ID
    summary = stream.summary
    assert summary.blocks == 2
    assert summary.rows == 3
    assert summary.quality == {"ok": 2}
    assert summary.finished is True
    assert summary.hash_matches is True
    assert summary.source == "BarsRequest"
    assert summary.truncated is False
    assert summary.claimed_blocks == 2
    assert summary.claimed_rows == 3


def test_rows_survive_as_the_writer_needs_them() -> None:
    """The row shape is the shape `export_rows` consumes; that is the whole point."""
    rows = _rows(2)
    stream, _ = _stream([_hello(), _block(0, rows), _done(rows)])
    received = list(stream)
    assert {"bar_utc_us", "instrument", "contract", "open", "high", "low", "close", "volume"} <= set(
        received[0]
    )
    assert received[0]["open"] == "18234.25"


def test_truncated_stream_is_reported_not_hidden() -> None:
    rows = _rows(1)
    stream, _ = _stream(
        [_hello(), _block(0, rows), _done(rows, truncated=True, note="NT8 held 1 of 3 days")]
    )
    assert len(list(stream)) == 1
    assert stream.summary.truncated is True
    assert stream.summary.note == "NT8 held 1 of 3 days"


# -- refusals -----------------------------------------------------------------


def test_sequence_gap_is_refused() -> None:
    rows = _rows(2)
    stream, _ = _stream([_hello(), _block(0, rows[:1]), _block(2, rows[1:]), _done(rows, blocks=2)])
    with pytest.raises(ProtocolError, match="expected block 1, got 2"):
        list(stream)


def test_closed_channel_before_done_is_a_failure_not_a_short_dataset() -> None:
    rows = _rows(1)
    stream, _ = _stream([_hello(), _block(0, rows)])  # no hist.done
    with pytest.raises(ProtocolError, match=r"closed before hist\.done"):
        list(stream)


def test_error_frame_becomes_a_named_unavailability() -> None:
    stream, _ = _stream(
        [
            _hello(),
            {"protocol": 1, "type": "hist.error", "id": REQ_ID, "code": "NO_DATA", "detail": "nothing stored"},
        ]
    )
    with pytest.raises(HistoryUnavailable) as excinfo:
        list(stream)
    assert excinfo.value.code == "NO_DATA"
    assert "nothing stored" in str(excinfo.value)


def test_stream_hash_mismatch_is_refused() -> None:
    rows = _rows(2)
    frame = _done(rows)
    frame["rows_sha256"] = "0" * 64
    stream, _ = _stream([_hello(), _block(0, rows), frame])
    with pytest.raises(ProtocolError, match="stream hash differs"):
        list(stream)


def test_claimed_block_count_must_match() -> None:
    rows = _rows(1)
    stream, _ = _stream([_hello(), _block(0, rows), _done(rows, blocks=2)])
    with pytest.raises(ProtocolError, match="announced 2 blocks"):
        list(stream)


def test_claimed_row_count_must_match() -> None:
    rows = _rows(2)
    frame = _done(rows)
    frame["rows"] = 5
    stream, _ = _stream([_hello(), _block(0, rows), frame])
    with pytest.raises(ProtocolError, match="announced 5 rows"):
        list(stream)


def test_float_price_is_refused() -> None:
    rows = _rows(1)
    rows[0]["open"] = 18234.25
    stream, _ = _stream([_hello(), _block(0, rows), _done(rows)])
    with pytest.raises(ProtocolError, match="decimal strings"):
        list(stream)


def test_row_without_required_field_is_refused() -> None:
    rows = _rows(1)
    del rows[0]["volume"]
    stream, _ = _stream([_hello(), _block(0, rows), _done(rows, claim_hash=False)])
    with pytest.raises(ProtocolError, match="lacks volume"):
        list(stream)


def test_block_larger_than_requested_is_refused() -> None:
    rows = _rows(4)
    stream, _ = _stream([_hello(), _block(0, rows), _done(rows)], _request(max_rows_per_block=2))
    with pytest.raises(ProtocolError, match="more than the 2"):
        list(stream)


def test_unknown_quality_value_is_refused() -> None:
    rows = _rows(1)
    stream, _ = _stream([_hello(), _block(0, rows, quality="excellent"), _done(rows)])
    with pytest.raises(ProtocolError, match="quality 'excellent'"):
        list(stream)


def test_delivery_quality_is_counted_and_nothing_is_dropped() -> None:
    rows = _rows(3)
    stream, _ = _stream(
        [
            _hello(),
            _block(0, rows[:1], quality="ok"),
            _block(1, rows[1:2], quality="partial"),
            _block(2, rows[2:], quality="gap"),
            _done(rows, blocks=3),
        ]
    )
    assert len(list(stream)) == 3
    assert stream.summary.quality == {"ok": 1, "partial": 1, "gap": 1}


def test_hello_with_another_protocol_version_is_refused() -> None:
    channel = FakeChannel([_hello(protocol=2)])
    with pytest.raises(ProtocolError, match="protocol 2"):
        pull(channel, _request(), request_id=REQ_ID)


def test_frame_for_another_request_is_refused() -> None:
    rows = _rows(1)
    block = _block(0, rows)
    block["id"] = "someone-else"
    stream, _ = _stream([_hello(), block, _done(rows)])
    with pytest.raises(ProtocolError, match="belongs to request"):
        list(stream)


# -- request validation -------------------------------------------------------


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"kind": "weekly"}, "kind must be one of"),
        ({"start": "03.11.2026"}, "ISO dates"),
        ({"start": "2026-11-06", "end": "2026-11-01"}, "end is before start"),
        ({"contract": "  "}, "needs an instrument and a contract"),
        ({"max_rows_per_block": 0}, "at least 1"),
    ],
)
def test_request_validation(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(UsageError, match=message):
        _request(**overrides)


def test_request_frame_carries_everything_the_add_on_needs() -> None:
    frame = _request(kind="tick", timeframe="1s").frame("abc")
    assert frame["type"] == "hist.request"
    assert frame["protocol"] == 1
    assert frame["id"] == "abc"
    assert frame["kind"] == "tick"
    assert frame["timeframe"] == "1s"
    assert frame["start"] == "2026-11-03"
    assert frame["max_rows_per_block"] == 5000


# -- transport ----------------------------------------------------------------


def test_pipe_path_names_the_windows_pipe_from_a_bare_name() -> None:
    path = pipe_path("qril-connect")
    if os.name == "nt":
        assert path == "\\\\.\\pipe\\qril-connect"
    else:
        assert path.endswith(os.path.join("qril-connect"))


def test_full_pipe_path_wins_over_the_default_location() -> None:
    assert pipe_path("/tmp/custom.sock") == "/tmp/custom.sock"


@pytest.mark.skipif(os.name == "nt", reason="unix socket transport does not exist on Windows")
def test_socket_transport_carries_the_same_frames(tmp_path: pathlib.Path) -> None:
    """The real transport, end to end against a stand-in add-on."""
    rows = _rows(4)
    target = _short_socket()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(target))
    server.listen(1)
    errors: list[BaseException] = []

    def serve() -> None:
        try:
            connection, _ = server.accept()
            with connection, connection.makefile("rwb") as handle:
                handle.write(json.dumps(_hello()).encode("utf-8") + b"\n")
                handle.flush()
                request = json.loads(handle.readline().decode("utf-8"))
                assert request["type"] == "hist.request"
                for seq, chunk in enumerate([rows[:2], rows[2:]]):
                    block = _block(seq, chunk)
                    block["id"] = request["id"]
                    handle.write(json.dumps(block).encode("utf-8") + b"\n")
                done = _done(rows, blocks=2)
                done["id"] = request["id"]
                handle.write(json.dumps(done).encode("utf-8") + b"\n")
                handle.flush()
        except BaseException as exc:  # pragma: no cover - only on a broken test server
            errors.append(exc)

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    try:
        channel = open_pipe(str(target), timeout=10)
        stream = pull(channel, _request())
        received = list(stream)
        stream.close()
    finally:
        worker.join(timeout=10)
        server.close()
        target.unlink(missing_ok=True)
    assert not errors
    assert received == rows
    assert stream.summary.hash_matches is True


@pytest.mark.skipif(os.name == "nt", reason="unix socket transport does not exist on Windows")
def test_missing_pipe_says_what_to_do(tmp_path: pathlib.Path) -> None:
    with pytest.raises(HistoryUnavailable) as excinfo:
        open_pipe(str(tmp_path / "absent.sock"), timeout=1)
    assert excinfo.value.code == "NO_PIPE"


# -- line framing (the Windows pipe, testable everywhere) ---------------------


class _Buffer:
    """A file-like object with the two methods LineChannel uses."""

    def __init__(self, incoming: bytes = b"") -> None:
        self._incoming = incoming
        self.written = b""
        self.closed = False

    def write(self, data: bytes) -> int:
        self.written += data
        return len(data)

    def flush(self) -> None:
        return None

    def readline(self) -> bytes:
        line, _, rest = self._incoming.partition(b"\n")
        if not line and not rest:
            return b""
        self._incoming = rest
        return line + b"\n" if rest or line else b""

    def close(self) -> None:
        self.closed = True


def test_line_channel_writes_one_json_object_per_line() -> None:
    handle = _Buffer()
    channel = LineChannel(handle)
    channel.send_frame({"type": "hist.request", "id": "x"})
    assert handle.written.endswith(b"\n")
    assert handle.written.count(b"\n") == 1
    assert json.loads(handle.written.decode("utf-8")) == {"type": "hist.request", "id": "x"}


def test_line_channel_returns_none_on_eof() -> None:
    assert LineChannel(_Buffer()).receive_frame() is None


def test_line_channel_refuses_a_broken_line() -> None:
    with pytest.raises(ProtocolError, match="not a JSON line"):
        LineChannel(_Buffer(b"{not json}\n")).receive_frame()


def test_line_channel_refuses_a_non_object() -> None:
    with pytest.raises(ProtocolError, match="not a JSON object"):
        LineChannel(_Buffer(b"[1, 2]\n")).receive_frame()


def test_line_channel_refuses_an_oversized_frame() -> None:
    with pytest.raises(ProtocolError, match="exceeds the 32-byte limit"):
        LineChannel(_Buffer(b'{"a":"' + b"x" * 64 + b'"}\n'), max_frame_bytes=32).receive_frame()


def test_line_channel_close_closes_the_handle() -> None:
    handle = _Buffer()
    LineChannel(handle).close()
    assert handle.closed


# -- CLI ----------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="unix socket transport does not exist on Windows")
def test_cli_history_pulls_and_exports_a_dataset(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows = _rows(6)
    target = _short_socket()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(target))
    server.listen(1)
    errors: list[BaseException] = []

    def serve() -> None:
        try:
            connection, _ = server.accept()
            with connection, connection.makefile("rwb") as handle:
                handle.write(json.dumps(_hello()).encode("utf-8") + b"\n")
                handle.flush()
                request = json.loads(handle.readline().decode("utf-8"))
                block = _block(0, rows)
                block["id"] = request["id"]
                handle.write(json.dumps(block).encode("utf-8") + b"\n")
                done = _done(rows)
                done["id"] = request["id"]
                handle.write(json.dumps(done).encode("utf-8") + b"\n")
                handle.flush()
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    dataset = tmp_path / "dataset"
    try:
        code = cli.main(
            [
                "history",
                "--pipe",
                str(target),
                "--instrument",
                "ES",
                "--contract",
                "ES 12-26",
                "--start",
                "2026-11-03",
                "--end",
                "2026-11-05",
                "--out",
                str(dataset),
            ]
        )
    finally:
        worker.join(timeout=10)
        server.close()
        target.unlink(missing_ok=True)
    assert not errors
    assert code == 0
    out = capsys.readouterr().out
    assert "rows 6" in out
    assert "hash      matches" in out
    assert (dataset / "manifest.json").exists()
    assert list((dataset / "source").glob("*.csv")), "the raw source rows stay with the dataset"
    manifest = json.loads((dataset / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["source"]["kind"] == "pipe"
    assert manifest["source"]["nt8_version"] == "8.1.4.1"


@pytest.mark.skipif(os.name == "nt", reason="unix socket transport does not exist on Windows")
def test_cli_history_partitions_by_the_given_timezone(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    """`--tz` is the zone for day partitions: 2026-11-03 23:30 UTC is still 3 Nov in New York."""
    base = int(dt.datetime(2026, 11, 3, 23, 30, tzinfo=dt.timezone.utc).timestamp()) * 1_000_000
    rows = _rows(3, start_us=base)          # 23:30, 23:31 UTC (3 Nov) and 23:32 UTC
    rows.append({**rows[0], "bar_utc_us": base + 60 * 60 * 1_000_000})  # 00:30 UTC on 4 Nov
    target = _short_socket()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(target))
    server.listen(1)
    errors: list[BaseException] = []

    def serve() -> None:
        try:
            connection, _ = server.accept()
            with connection, connection.makefile("rwb") as handle:
                handle.write(json.dumps(_hello()).encode("utf-8") + b"\n")
                handle.flush()
                request = json.loads(handle.readline().decode("utf-8"))
                block = _block(0, rows)
                block["id"] = request["id"]
                handle.write(json.dumps(block).encode("utf-8") + b"\n")
                done = _done(rows)
                done["id"] = request["id"]
                handle.write(json.dumps(done).encode("utf-8") + b"\n")
                handle.flush()
        except BaseException as exc:  # pragma: no cover
            errors.append(exc)

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    dataset = tmp_path / "dataset"
    try:
        code = cli.main(
            [
                "history", "--pipe", str(target),
                "--instrument", "ES", "--contract", "ES 12-26",
                "--start", "2026-11-03", "--end", "2026-11-05",
                "--tz", "America/New_York",
                "--out", str(dataset),
            ]
        )
    finally:
        worker.join(timeout=10)
        server.close()
        target.unlink(missing_ok=True)
    assert not errors
    assert code == 0
    capsys.readouterr()
    names = sorted(path.name for path in (dataset / "bars").rglob("*.parquet"))
    assert names == ["20261103.parquet"], f"expected one New York day partition, got {names}"


@pytest.mark.skipif(os.name == "nt", reason="unix socket transport does not exist on Windows")
def test_cli_history_without_out_only_measures(tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows = _rows(2)
    target = _short_socket()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(target))
    server.listen(1)

    def serve() -> None:
        connection, _ = server.accept()
        with connection, connection.makefile("rwb") as handle:
            handle.write(json.dumps(_hello()).encode("utf-8") + b"\n")
            handle.flush()
            request = json.loads(handle.readline().decode("utf-8"))
            block = _block(0, rows)
            block["id"] = request["id"]
            handle.write(json.dumps(block).encode("utf-8") + b"\n")
            done = _done(rows, truncated=True)
            done["id"] = request["id"]
            handle.write(json.dumps(done).encode("utf-8") + b"\n")
            handle.flush()

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    try:
        code = cli.main(
            [
                "history",
                "--pipe",
                str(target),
                "--instrument",
                "ES",
                "--contract",
                "ES 12-26",
                "--start",
                "2026-11-03",
                "--end",
                "2026-11-05",
            ]
        )
    finally:
        worker.join(timeout=10)
        server.close()
        target.unlink(missing_ok=True)
    assert code == 3, "a truncated pull is UNKNOWN, not OK"
    out = capsys.readouterr().out
    assert "truncated yes" in out


def test_cli_history_refuses_without_a_pipe(capsys: pytest.CaptureFixture[str]) -> None:
    code = cli.main(
        [
            "history",
            "--pipe",
            "/nonexistent/pipe.sock",
            "--instrument",
            "ES",
            "--contract",
            "ES 12-26",
            "--start",
            "2026-11-03",
            "--end",
            "2026-11-05",
            "--timeout",
            "1",
        ]
    )
    assert code == 1
    assert "cannot connect" in capsys.readouterr().err


def test_request_frame_carries_an_explicit_session_window_only_when_set():
    plain = _request().frame("req-1")
    assert "window_start_us" not in plain and "window_end_us" not in plain
    framed = _request(window_start_us=1_796_947_200_000_000, window_end_us=1_797_026_400_000_000).frame("req-2")
    assert framed["window_start_us"] == 1_796_947_200_000_000
    assert framed["window_end_us"] == 1_797_026_400_000_000


def test_request_refuses_half_a_window_and_an_inverted_window():
    from qril_connect.model import UsageError

    with pytest.raises(UsageError):
        _request(window_start_us=1_796_947_200_000_000)
    with pytest.raises(UsageError):
        _request(window_start_us=200, window_end_us=100)


@pytest.mark.skipif(os.name == "nt", reason="unix socket transport does not exist on Windows")
@pytest.mark.parametrize("kind", ["minute", "tick"])
def test_cli_history_sends_the_session_window_for_equity_index_roots(
    tmp_path: pathlib.Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    """Both bar and tick pulls carry the calendar's session window, not a bare date."""
    import datetime as _dt

    from qril_connect.calendars import trade_day_window
    from qril_connect.model import Calendar

    rows = _rows(2, start_us=int(_dt.datetime(2026, 11, 3, 12, 0, tzinfo=_dt.timezone.utc).timestamp()) * 1_000_000)
    target = _short_socket()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(target))
    server.listen(1)
    seen: dict[str, Any] = {}

    def serve() -> None:
        connection, _ = server.accept()
        with connection, connection.makefile("rwb") as handle:
            handle.write(json.dumps(_hello()).encode("utf-8") + b"\n")
            handle.flush()
            request = json.loads(handle.readline().decode("utf-8"))
            seen.update(request)
            block = _block(0, rows)
            block["id"] = request["id"]
            handle.write(json.dumps(block).encode("utf-8") + b"\n")
            done = _done(rows)
            done["id"] = request["id"]
            handle.write(json.dumps(done).encode("utf-8") + b"\n")
            handle.flush()

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    try:
        code = cli.main(
            [
                "history", "--pipe", str(target),
                "--instrument", "ES", "--contract", "ES 12-26",
                "--start", "2026-11-03", "--end", "2026-11-03",
                "--kind", kind,
            ]
        )
    finally:
        worker.join(timeout=10)
        server.close()
        target.unlink(missing_ok=True)
    assert code == 0
    capsys.readouterr()
    calendar = Calendar.from_dict(
        json.loads(
            (pathlib.Path(__file__).resolve().parents[1] / "src" / "qril_connect" / "templates" / "calendars" / "cme-equity-index-eth-2026.json").read_text(encoding="utf-8")
        )
    )
    expected = trade_day_window(calendar, _dt.date(2026, 11, 3), _dt.date(2026, 11, 3))
    assert expected is not None
    assert seen["window_start_us"] == expected[0]
    assert seen["window_end_us"] == expected[1]
