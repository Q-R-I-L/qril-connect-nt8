r"""Price snapshots from the add-on — OB-06, and not a live stream.

Why a snapshot and not a stream: the master plan's §24.4 is non-negotiable — the
NT8 delivery path adds tens of seconds of latency, and calling that "live" would be
a false claim. `KNOWN_LIMITATIONS.md` says the same in one sentence. What this module
does is the honest half: ask the add-on for the last price it can see, state *when*
that price was taken, and judge whether it is still usable — as a verdict with a
reason, not as a green light.

Three rules, inherited from the history contract and enforced the same way:

1. **One JSON object per line.** Same framing, same 4 MiB cap, same pipe name.
2. **Prices are decimal strings.** A JSON float is refused: `0.1 + 0.2` is not a price.
3. **What the add-on does not report stays absent.** A provider without a bid/ask feed
   does not get a `0.0` — the field is missing and the rendering says "not reported".
   Zero is a measurement; absent is an absence.

The age of a quote is measured between two stamps that both come off the wire
(`last_utc_us` = when the price happened, `taken_utc_us` = when the add-on read it),
never against the reader's clock. A comparison against the local clock would make the
same snapshot FRESH or STALE depending on which machine reads it, and a verdict that
changes with the reader is not a verdict.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

from .history import (
    MAX_FRAME_BYTES,
    PROTOCOL_VERSION,
    Channel,
    HistoryUnavailable,
    ProtocolError,
)
from .model import UsageError

TYPE_QUOTE_REQUEST = "quote.request"
TYPE_QUOTE_SNAPSHOT = "quote.snapshot"
TYPE_QUOTE_DONE = "quote.done"

REQUIRED_FIELDS = ("instrument", "contract", "last", "last_utc_us", "taken_utc_us")
OPTIONAL_FIELDS = ("bid", "ask")
PRICE_FIELDS = ("last", "bid", "ask")

#: Verdicts. `UNKNOWN` is a result, not a gap: it says the snapshot cannot be judged.
FRESH = "FRESH"
STALE = "STALE"
UNKNOWN = "UNKNOWN"

#: Default: a snapshot older than this at the moment it was taken is not usable.
DEFAULT_MAX_AGE_SECONDS = 60.0


@dataclass(frozen=True)
class QuoteRequest:
    """One instrument, one contract, one snapshot. No window: a snapshot has no range."""

    instrument: str
    contract: str

    def __post_init__(self) -> None:
        if not self.instrument.strip() or not self.contract.strip():
            raise UsageError("a quote request needs an instrument and a contract")

    def frame(self, request_id: str) -> dict[str, Any]:
        return {
            "protocol": PROTOCOL_VERSION,
            "type": TYPE_QUOTE_REQUEST,
            "id": request_id,
            "instrument": self.instrument,
            "contract": self.contract,
        }


@dataclass(frozen=True)
class Quote:
    """What the add-on said, plus what it did not say."""

    instrument: str
    contract: str
    last: str
    last_utc_us: int
    taken_utc_us: int
    bid: str | None = None
    ask: str | None = None
    source: str | None = None
    hello: dict[str, Any] | None = None

    # -- derived, never stored on the wire ------------------------------------

    def age_seconds(self) -> float:
        """How old the price was when the add-on read it. Both stamps are from the wire."""
        return (self.taken_utc_us - self.last_utc_us) / 1_000_000

    def missing(self) -> list[str]:
        """Fields the add-on did not report. Named so a screen can say so."""
        return [name for name in OPTIONAL_FIELDS if getattr(self, name) is None]

    def as_dict(self) -> dict[str, Any]:
        return {
            "instrument": self.instrument,
            "contract": self.contract,
            "last": self.last,
            "bid": self.bid,
            "ask": self.ask,
            "last_utc_us": self.last_utc_us,
            "taken_utc_us": self.taken_utc_us,
            "age_seconds": self.age_seconds(),
            "missing": self.missing(),
            "source": self.source,
            "hello": self.hello,
        }


@dataclass
class Verdict:
    """Fresh / stale / unknown, with the number that decided it."""

    status: str
    reason: str
    age_seconds: float = 0.0
    max_age_seconds: float = DEFAULT_MAX_AGE_SECONDS

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "age_seconds": self.age_seconds,
            "max_age_seconds": self.max_age_seconds,
        }

    @property
    def exit_code(self) -> int:
        """The CLI's interface: 0 fresh, 3 unknown, 2 stale."""
        return {FRESH: 0, UNKNOWN: 3, STALE: 2}[self.status]


def assess(quote: Quote, *, max_age_seconds: float = DEFAULT_MAX_AGE_SECONDS) -> Verdict:
    """Judge the snapshot. The only input is what the add-on reported.

    A stamp that lies (the price is newer than the reading of it) is `UNKNOWN`, not
    `FRESH`: a clock that runs backwards cannot prove that data is current.
    """
    if max_age_seconds <= 0:
        raise UsageError("max age must be greater than zero")
    age = quote.age_seconds()
    if age < 0:
        return Verdict(
            UNKNOWN,
            f"the price is stamped {abs(age):.1f} s after the snapshot that carries it — "
            "one of the two clocks is wrong, so the age cannot be judged",
            age,
            max_age_seconds,
        )
    if age > max_age_seconds:
        return Verdict(
            STALE,
            f"the price was already {age:.1f} s old when the add-on read it "
            f"(limit {max_age_seconds:.0f} s)",
            age,
            max_age_seconds,
        )
    return Verdict(FRESH, f"the price was {age:.1f} s old when the add-on read it", age, max_age_seconds)


def _validate_snapshot(frame: dict[str, Any], *, request_id: str) -> Quote:
    missing = [name for name in REQUIRED_FIELDS if name not in frame]
    if missing:
        raise ProtocolError(f"{request_id}: quote snapshot lacks {', '.join(missing)}")
    for name in PRICE_FIELDS:
        if name not in frame or frame[name] is None:
            continue
        value = frame[name]
        if not isinstance(value, str):
            raise ProtocolError(
                f"{request_id}: {name}={value!r} is not a decimal string — a JSON number is not a price"
            )
        try:
            float(value)
        except ValueError:
            raise ProtocolError(f"{request_id}: {name}={value!r} is not a decimal string") from None
    try:
        last_us = int(frame["last_utc_us"])
        taken_us = int(frame["taken_utc_us"])
    except (TypeError, ValueError):
        raise ProtocolError(f"{request_id}: the snapshot's timestamps are not integers") from None
    if not str(frame["instrument"]).strip() or not str(frame["contract"]).strip():
        raise ProtocolError(f"{request_id}: snapshot without an instrument or contract")
    return Quote(
        instrument=str(frame["instrument"]),
        contract=str(frame["contract"]),
        last=str(frame["last"]),
        last_utc_us=last_us,
        taken_utc_us=taken_us,
        bid=str(frame["bid"]) if frame.get("bid") is not None else None,
        ask=str(frame["ask"]) if frame.get("ask") is not None else None,
        source=str(frame["source"]) if frame.get("source") else None,
    )


def snapshot(
    channel: Channel,
    request: QuoteRequest,
    *,
    request_id: str | None = None,
) -> Quote:
    """Ask once, read the greeting, the snapshot and the ending. Returns the quote.

    A closed pipe before `quote.done` is a failure, exactly as on the history path: a
    half-answered request is not an answer.
    """
    rid = request_id or uuid.uuid4().hex[:12]
    hello = _read(channel, rid)
    if hello.get("type") != "hello":
        raise ProtocolError(f"expected hello on a new pipe, got {hello.get('type')!r}")
    if hello.get("protocol") != PROTOCOL_VERSION:
        raise ProtocolError(
            f"add-on speaks protocol {hello.get('protocol')!r}, this agent speaks {PROTOCOL_VERSION}"
        )

    channel.send_frame(request.frame(rid))
    quote: Quote | None = None
    while True:
        frame = _read(channel, rid)
        kind = frame.get("type")
        claimed = frame.get("id")
        if claimed is not None and claimed != rid:
            raise ProtocolError(f"{rid}: frame belongs to request {claimed!r}")
        if kind == "hist.error":
            raise HistoryUnavailable(
                str(frame.get("code") or "UNKNOWN"),
                str(frame.get("detail") or "the add-on refused the request"),
                rid,
            )
        if kind == TYPE_QUOTE_SNAPSHOT:
            if quote is not None:
                raise ProtocolError(f"{rid}: a second snapshot arrived; one request answers once")
            quote = _validate_snapshot(frame, request_id=rid)
            continue
        if kind == TYPE_QUOTE_DONE:
            if quote is None:
                raise ProtocolError(f"{rid}: the add-on finished without a snapshot")
            _check_done(frame, quote, rid)
            break
        raise ProtocolError(f"{rid}: expected {TYPE_QUOTE_SNAPSHOT} or {TYPE_QUOTE_DONE}, got {kind!r}")

    return Quote(
        instrument=quote.instrument,
        contract=quote.contract,
        last=quote.last,
        last_utc_us=quote.last_utc_us,
        taken_utc_us=quote.taken_utc_us,
        bid=quote.bid,
        ask=quote.ask,
        source=quote.source,
        hello=hello,
    )


def _read(channel: Channel, request_id: str) -> dict[str, Any]:
    frame = channel.receive_frame()
    if frame is None:
        raise ProtocolError(
            f"{request_id}: the channel closed before quote.done — a closed pipe is not an answer"
        )
    if not isinstance(frame, dict):
        raise ProtocolError(f"{request_id}: frame is not a JSON object")
    raw = json.dumps(frame)
    if len(raw.encode("utf-8")) > MAX_FRAME_BYTES:
        raise ProtocolError(f"{request_id}: frame exceeds the {MAX_FRAME_BYTES}-byte limit")
    return frame


def _check_done(frame: dict[str, Any], quote: Quote, request_id: str) -> None:
    """The ending has to agree with the snapshot; a mismatch is a broken partner."""
    if frame.get("instrument") not in (None, quote.instrument):
        raise ProtocolError(
            f"{request_id}: quote.done names {frame.get('instrument')!r}, the snapshot {quote.instrument!r}"
        )
    if frame.get("contract") not in (None, quote.contract):
        raise ProtocolError(
            f"{request_id}: quote.done names {frame.get('contract')!r}, the snapshot {quote.contract!r}"
        )
    delivered = frame.get("delivered")
    if delivered is not None and int(delivered) != 1:
        raise ProtocolError(f"{request_id}: the add-on announced {delivered} snapshots, 1 arrived")


def render(quote: Quote, verdict: Verdict) -> str:
    """The screen a user reads before trusting a price."""
    hello = quote.hello or {}
    lines = [
        f"add-on     {hello.get('product', 'unknown')} {hello.get('addon_version', '?')}"
        f"  (NT8 {hello.get('nt_version') or 'not reported'}, protocol {hello.get('protocol')})",
        f"instrument {quote.instrument} {quote.contract}",
        f"last       {quote.last}  at {_iso(quote.last_utc_us)}",
        f"taken      {_iso(quote.taken_utc_us)}  ({quote.age_seconds():.1f} s after the price)",
        "bid/ask    " + (
            f"{quote.bid} / {quote.ask}"
            if quote.bid is not None and quote.ask is not None
            else f"not reported ({', '.join(quote.missing()) or 'no field'})"
            + " — a provider without a book has no bid/ask, and zero is not a substitute"
        ),
        f"source     {quote.source or 'BarsRequest'}",
        f"verdict    {verdict.status} — {verdict.reason}",
    ]
    lines.append(
        "note       a snapshot, not a stream: nothing here is updated until you ask again"
    )
    return "\n".join(lines)


def _iso(utc_us: int) -> str:
    import datetime as _dt

    moment = _dt.datetime.fromtimestamp(utc_us / 1_000_000, tz=_dt.timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%S.") + f"{moment.microsecond // 1000:03d}Z"


__all__ = [
    "DEFAULT_MAX_AGE_SECONDS",
    "FRESH",
    "OPTIONAL_FIELDS",
    "PRICE_FIELDS",
    "REQUIRED_FIELDS",
    "STALE",
    "TYPE_QUOTE_DONE",
    "TYPE_QUOTE_REQUEST",
    "TYPE_QUOTE_SNAPSHOT",
    "UNKNOWN",
    "Quote",
    "QuoteRequest",
    "Verdict",
    "assess",
    "render",
    "snapshot",
]
