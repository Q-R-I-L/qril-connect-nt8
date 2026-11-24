"""The quote snapshot contract (OB-06), tested against a stand-in add-on.

Two things are asserted here and they are different in kind:

* the *framing* — greeting, one request, one snapshot, one ending, and the refusal
  paths (a closed pipe, a float price, a second snapshot, a lying `quote.done`);
* the *verdict* — `FRESH` / `STALE` / `UNKNOWN` with the number that decided it.

What is not asserted, because no test can: that NinjaTrader reports these prices. That
needs a licensed host and is written down in `KNOWN_LIMITATIONS.md`, not implied here.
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
from qril_connect.history import HistoryUnavailable, ProtocolError, open_pipe
from qril_connect.model import UsageError
from qril_connect.quotes import (
    FRESH,
    STALE,
    UNKNOWN,
    Quote,
    QuoteRequest,
    assess,
    render,
    snapshot,
)

REQ_ID = "quote-1"
TAKEN_US = 1_767_400_000_000_000


class FakeChannel:
    """Answers from a script and records what was sent."""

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


def _hello(**extra: Any) -> dict[str, Any]:
    frame = {
        "protocol": 1,
        "type": "hello",
        "product": "QRIL Connect",
        "addon_version": "0.2.0",
        "nt_version": "8.1.8.4",
    }
    frame.update(extra)
    return frame


def _snap(**extra: Any) -> dict[str, Any]:
    frame = {
        "protocol": 1,
        "type": "quote.snapshot",
        "id": REQ_ID,
        "instrument": "ES",
        "contract": "ES 12-26",
        "last": "21038.5",
        "last_utc_us": TAKEN_US - 2_000_000,
        "taken_utc_us": TAKEN_US,
        "source": "BarsRequest",
    }
    frame.update(extra)
    return frame


def _done(**extra: Any) -> dict[str, Any]:
    frame = {
        "protocol": 1,
        "type": "quote.done",
        "id": REQ_ID,
        "instrument": "ES",
        "contract": "ES 12-26",
        "delivered": 1,
    }
    frame.update(extra)
    return frame


def _request() -> QuoteRequest:
    return QuoteRequest(instrument="ES", contract="ES 12-26")


def _fetch(frames: list[dict[str, Any]]) -> Quote:
    channel = FakeChannel(frames)
    return snapshot(channel, _request(), request_id=REQ_ID)


# -- happy path ---------------------------------------------------------------


def test_snapshot_is_read_with_the_greeting_and_the_ending() -> None:
    quote = _fetch([_hello(), _snap(), _done()])
    assert quote.last == "21038.5"
    assert quote.instrument == "ES"
    assert quote.contract == "ES 12-26"
    assert quote.source == "BarsRequest"
    assert quote.hello is not None and quote.hello["nt_version"] == "8.1.8.4"
    assert quote.age_seconds() == pytest.approx(2.0)


def test_the_request_is_sent_after_the_greeting() -> None:
    channel = FakeChannel([_hello(), _snap(), _done()])
    snapshot(channel, _request(), request_id=REQ_ID)
    assert channel.sent[0]["type"] == "quote.request"
    assert channel.sent[0]["id"] == REQ_ID
    assert channel.sent[0]["contract"] == "ES 12-26"


def test_age_comes_from_the_two_wire_stamps_not_from_the_reader_clock() -> None:
    quote = _fetch([_hello(), _snap(last_utc_us=TAKEN_US - 90_000_000), _done()])
    assert quote.age_seconds() == pytest.approx(90.0)
    assert assess(quote, max_age_seconds=60).status == STALE
    assert assess(quote, max_age_seconds=120).status == FRESH


# -- what the add-on does not report stays absent -----------------------------


def test_missing_bid_ask_stays_absent_and_is_named() -> None:
    quote = _fetch([_hello(), _snap(), _done()])
    assert quote.bid is None and quote.ask is None
    assert quote.missing() == ["bid", "ask"]
    text = render(quote, assess(quote))
    assert "not reported" in text
    assert "zero is not a substitute" in text


def test_a_reported_book_is_shown_as_reported() -> None:
    quote = _fetch([_hello(), _snap(bid="21038.25", ask="21038.75"), _done()])
    assert (quote.bid, quote.ask) == ("21038.25", "21038.75")
    assert quote.missing() == []
    assert "21038.25 / 21038.75" in render(quote, assess(quote))


def test_the_rendering_says_it_is_not_a_stream() -> None:
    quote = _fetch([_hello(), _snap(), _done()])
    text = render(quote, assess(quote))
    assert "a snapshot, not a stream" in text


# -- refusals -----------------------------------------------------------------


def test_a_json_number_is_not_a_price() -> None:
    with pytest.raises(ProtocolError) as excinfo:
        _fetch([_hello(), _snap(last=21038.5), _done()])
    assert "not a decimal string" in str(excinfo.value)


def test_a_missing_field_is_refused_not_defaulted() -> None:
    frame = _snap()
    del frame["taken_utc_us"]
    with pytest.raises(ProtocolError) as excinfo:
        _fetch([_hello(), frame, _done()])
    assert "lacks taken_utc_us" in str(excinfo.value)


def test_a_closed_pipe_is_not_an_answer() -> None:
    with pytest.raises(ProtocolError) as excinfo:
        _fetch([_hello()])
    assert "closed pipe is not an answer" in str(excinfo.value)


def test_an_older_protocol_is_refused_not_negotiated() -> None:
    with pytest.raises(ProtocolError) as excinfo:
        _fetch([_hello(protocol=0), _snap(), _done()])
    assert "speaks protocol" in str(excinfo.value)


def test_hist_error_becomes_a_named_failure() -> None:
    frame = {"protocol": 1, "type": "hist.error", "id": REQ_ID, "code": "NO_DATA", "detail": "no ticks"}
    with pytest.raises(HistoryUnavailable) as excinfo:
        _fetch([_hello(), frame])
    assert excinfo.value.code == "NO_DATA"
    assert "no ticks" in str(excinfo.value)


def test_two_snapshots_for_one_request_are_refused() -> None:
    with pytest.raises(ProtocolError) as excinfo:
        _fetch([_hello(), _snap(), _snap(), _done()])
    assert "one request answers once" in str(excinfo.value)


def test_an_ending_without_a_snapshot_is_refused() -> None:
    with pytest.raises(ProtocolError) as excinfo:
        _fetch([_hello(), _done()])
    assert "finished without a snapshot" in str(excinfo.value)


def test_an_ending_that_counts_two_snapshots_is_refused() -> None:
    with pytest.raises(ProtocolError) as excinfo:
        _fetch([_hello(), _snap(), _done(delivered=2)])
    assert "announced 2 snapshots" in str(excinfo.value)


def test_an_ending_for_another_contract_is_refused() -> None:
    with pytest.raises(ProtocolError) as excinfo:
        _fetch([_hello(), _snap(), _done(contract="ES 03-27")])
    assert "the snapshot" in str(excinfo.value)


def test_an_unknown_frame_type_is_refused() -> None:
    frame = {"protocol": 1, "type": "md.tick", "id": REQ_ID}
    with pytest.raises(ProtocolError) as excinfo:
        _fetch([_hello(), frame])
    assert "expected quote.snapshot" in str(excinfo.value)


# -- the verdict --------------------------------------------------------------


def _quote(age_us: int) -> Quote:
    return Quote(
        instrument="ES",
        contract="ES 12-26",
        last="21038.5",
        last_utc_us=TAKEN_US - age_us,
        taken_utc_us=TAKEN_US,
    )


def test_fresh_stale_and_the_boundary() -> None:
    assert assess(_quote(0)).status == FRESH
    assert assess(_quote(60_000_000), max_age_seconds=60).status == FRESH
    assert assess(_quote(60_500_000), max_age_seconds=60).status == STALE
    assert assess(_quote(600_000_000)).status == STALE


def test_a_price_newer_than_the_snapshot_is_unknown_not_fresh() -> None:
    """A clock that runs backwards cannot prove that data is current."""
    verdict = assess(_quote(-5_000_000))
    assert verdict.status == UNKNOWN
    assert "one of the two clocks is wrong" in verdict.reason


def test_a_max_age_of_zero_is_a_usage_error() -> None:
    with pytest.raises(UsageError):
        assess(_quote(0), max_age_seconds=0)


def test_the_verdict_is_an_exit_code() -> None:
    assert assess(_quote(0)).exit_code == 0
    assert assess(_quote(600_000_000)).exit_code == 2
    assert assess(_quote(-1_000_000)).exit_code == 3


def test_a_request_without_an_instrument_is_refused() -> None:
    with pytest.raises(UsageError):
        QuoteRequest(instrument=" ", contract="ES 12-26")


# -- end to end over the real transport ---------------------------------------


def _short_socket() -> pathlib.Path:
    import uuid

    return pathlib.Path("/tmp") / f"qcnq-{uuid.uuid4().hex[:8]}.sock"


@pytest.mark.skipif(os.name == "nt", reason="unix socket transport does not exist on Windows")
def test_cli_reads_a_snapshot_and_exits_with_the_verdict(tmp_path: pathlib.Path) -> None:
    """One listener, three connections: fresh, stale, and a refusal."""
    target = _short_socket()
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(target))
    server.listen(3)
    payloads = [
        _snap(last_utc_us=TAKEN_US - 1_000_000),
        _snap(last_utc_us=TAKEN_US - 600_000_000),
        {"protocol": 1, "type": "hist.error", "code": "NOT_SUPPORTED", "detail": "no quote source"},
    ]
    errors: list[BaseException] = []

    def serve() -> None:
        try:
            for payload in payloads:
                connection, _ = server.accept()
                with connection, connection.makefile("rwb") as handle:
                    handle.write(json.dumps(_hello()).encode("utf-8") + b"\n")
                    handle.flush()
                    request = json.loads(handle.readline().decode("utf-8"))
                    assert request["type"] == "quote.request"
                    answer = dict(payload)
                    answer["id"] = request["id"]
                    handle.write(json.dumps(answer).encode("utf-8") + b"\n")
                    if answer["type"] == "quote.snapshot":
                        done = _done()
                        done["id"] = request["id"]
                        handle.write(json.dumps(done).encode("utf-8") + b"\n")
                    handle.flush()
        except BaseException as exc:  # pragma: no cover - only on a broken test server
            errors.append(exc)

    worker = threading.Thread(target=serve, daemon=True)
    worker.start()
    common = ["quotes", "--pipe", str(target), "--instrument", "ES", "--contract", "ES 12-26"]
    out = tmp_path / "quote.json"
    try:
        assert cli.main([*common, "--json", str(out)]) == 0
        assert cli.main([*common, "--max-age", "60"]) == 2
        assert cli.main(common) == 1  # a named refusal is a usage/configuration error
    finally:
        worker.join(timeout=10)
        server.close()
        target.unlink(missing_ok=True)
    assert not errors
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["quote"]["last"] == "21038.5"
    assert written["quote"]["missing"] == ["bid", "ask"]
    assert written["verdict"]["status"] == FRESH


@pytest.mark.skipif(os.name == "nt", reason="unix socket transport does not exist on Windows")
def test_a_missing_pipe_says_what_to_do(tmp_path: pathlib.Path) -> None:
    with pytest.raises(HistoryUnavailable) as excinfo:
        open_pipe(str(tmp_path / "absent.sock"), timeout=1)
    assert excinfo.value.code == "NO_PIPE"
