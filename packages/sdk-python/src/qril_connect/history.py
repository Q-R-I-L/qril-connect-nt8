r"""The named pipe between the NT8 add-on and the agent: protocol version 1.

Why a pipe and not a port: the add-on must not open a socket. Every port is a
configuration someone can get wrong, and the product promise is "no public port by
default". A named pipe is a property of the design (`\\.\pipe\qril-connect`).

Why this module exists before the add-on does: the protocol is the contract. The C#
side can only be built on a licensed Windows host, but the contract can be written,
refused and tested here — every rule below is asserted by `tests/test_history.py`
against a stand-in add-on. What is *not* proven until the add-on exists is written in
`KNOWN_LIMITATIONS.md`, not implied by a green suite.

The rules, and why each one is a rule:

1. **One JSON object per line.** A frame is a line, a line is a frame. Nothing is
   length-prefixed, so a truncated write is a truncated line and is refused instead of
   being read as the next frame.
2. **`seq` must start at 0 and rise by one.** A gap is a lost block, and a lost block
   must stop the export, not shrink the dataset quietly.
3. **No block is accepted after `hist.done`.** A late block is a bug on the other side;
   accepting it would make the manifest describe rows the counter never saw.
4. **The stream ends with `hist.done` or `hist.error`, never with EOF.** "The pipe
   closed" is not "I am finished" — treating it as such is how a half-transfer becomes
   a PASS.
5. **Prices and quantities travel as decimal strings.** A JSON float is refused, as on
   the order path: `0.1 + 0.2` is not a price.
6. **A block says what it is.** `quality` is one of `ok`, `stale`, `partial`, `gap`.
   These describe the delivery, never the verdict — `PASS`/`FAIL`/`UNKNOWN` belong to
   the validator, and no wire flag becomes `PASS` on its own.
7. **Unknown depth is `UNKNOWN`.** `hist.done` carries `truncated`; when the platform
   returned less than was asked for, the pull records it instead of presenting a short
   series as complete.

On POSIX the same framing runs over a unix socket. That exists so this contract can be
tested on the machines the rest of the suite runs on; it is not a supported
deployment and the docs say so.
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import socket
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any, Protocol

from .model import UsageError

PROTOCOL_VERSION = 1

TYPE_HELLO = "hello"
TYPE_REQUEST = "hist.request"
TYPE_BLOCK = "hist.block"
TYPE_DONE = "hist.done"
TYPE_ERROR = "hist.error"

KINDS = ("minute", "tick", "day")
QUALITIES = ("ok", "stale", "partial", "gap")
ERROR_CODES = ("NO_DATA", "NOT_SUPPORTED", "BAD_REQUEST", "BUSY", "SHUTDOWN")

#: A frame larger than this is a broken partner, not a big block. 4 MiB holds ~20k
#: minute rows; the reference exporter writes ~50k rows/day, so a block that exceeds
#: this means someone forgot `max_rows_per_block`.
MAX_FRAME_BYTES = 4 * 1024 * 1024

PRICE_FIELDS = ("open", "high", "low", "close")
ROW_FIELDS = ("bar_utc_us", "instrument", "contract", *PRICE_FIELDS, "volume")


class HistoryError(RuntimeError):
    """Base for everything that can go wrong between the agent and the add-on."""


class ProtocolError(HistoryError):
    """The other side sent something the contract does not allow."""


class HistoryUnavailable(HistoryError):
    """The add-on answered `hist.error`: it cannot deliver what was asked for."""

    def __init__(self, code: str, detail: str, request_id: str | None = None) -> None:
        self.code = code
        self.detail = detail
        self.request_id = request_id
        super().__init__(f"{code}: {detail}")


class Channel(Protocol):
    """A duplex line channel. Implementations: pipe (Windows), socket (tests/Posix)."""

    def send_frame(self, frame: dict[str, Any]) -> None: ...

    def receive_frame(self) -> dict[str, Any] | None: ...

    def close(self) -> None: ...


def _validate_row(row: Any, *, request_id: str, seq: int) -> dict[str, Any]:
    """Every row is checked before it reaches a writer. Refusing beats repairing."""
    if not isinstance(row, dict):
        raise ProtocolError(f"{request_id}: block {seq} carries a row that is not an object")
    missing = [name for name in ROW_FIELDS if name not in row]
    if missing:
        raise ProtocolError(f"{request_id}: block {seq} row lacks {', '.join(missing)}")
    for name in PRICE_FIELDS:
        value = row[name]
        if not isinstance(value, str):
            raise ProtocolError(
                f"{request_id}: block {seq} row has {name}={value!r}; prices travel as "
                "decimal strings, a JSON number is not a price"
            )
        try:
            float(value)
        except ValueError:
            raise ProtocolError(
                f"{request_id}: block {seq} row has {name}={value!r}, which is not a decimal string"
            ) from None
    try:
        int(row["bar_utc_us"])
        int(row["volume"])
    except (TypeError, ValueError):
        raise ProtocolError(f"{request_id}: block {seq} row has a non-integer timestamp or volume") from None
    return row


@dataclass(frozen=True)
class HistoryRequest:
    """What the agent asks for: one contract, one kind, one inclusive day window."""

    instrument: str
    contract: str
    start: str
    end: str
    kind: str = "minute"
    timeframe: str = "1m"
    tz: str = "UTC"
    max_rows_per_block: int = 5000
    #: Optional explicit UTC window (microseconds, end inclusive) of the exchange
    #: session(s). When set, the add-on trims to exactly this window instead of a
    #: UTC calendar day; computed from a session calendar by the CLI.
    window_start_us: int | None = None
    window_end_us: int | None = None

    def __post_init__(self) -> None:
        if not self.instrument.strip() or not self.contract.strip():
            raise UsageError("a history request needs an instrument and a contract")
        if self.kind not in KINDS:
            raise UsageError(f"kind must be one of {', '.join(KINDS)}")
        if (self.window_start_us is None) != (self.window_end_us is None):
            raise UsageError("window_start_us and window_end_us come together")
        if (
            self.window_start_us is not None
            and self.window_end_us is not None
            and self.window_end_us <= self.window_start_us
        ):
            raise UsageError("window_end_us is not after window_start_us")
        import datetime as _dt

        try:
            first = _dt.date.fromisoformat(self.start)
            last = _dt.date.fromisoformat(self.end)
        except ValueError as exc:
            raise UsageError(f"start and end must be ISO dates (YYYY-MM-DD): {exc}") from None
        if last < first:
            raise UsageError("end is before start")
        if self.max_rows_per_block < 1:
            raise UsageError("max_rows_per_block must be at least 1")

    def frame(self, request_id: str) -> dict[str, Any]:
        frame: dict[str, Any] = {
            "protocol": PROTOCOL_VERSION,
            "type": TYPE_REQUEST,
            "id": request_id,
            "instrument": self.instrument,
            "contract": self.contract,
            "kind": self.kind,
            "start": self.start,
            "end": self.end,
            "timeframe": self.timeframe,
            "tz": self.tz,
            "max_rows_per_block": self.max_rows_per_block,
        }
        if self.window_start_us is not None and self.window_end_us is not None:
            frame["window_start_us"] = self.window_start_us
            frame["window_end_us"] = self.window_end_us
        return frame

    def as_dict(self) -> dict[str, Any]:
        return self.frame("request")


@dataclass
class PullSummary:
    """What the add-on claimed and what actually arrived. Both, side by side."""

    request_id: str
    request: dict[str, Any]
    blocks: int = 0
    rows: int = 0
    quality: dict[str, int] = field(default_factory=dict)
    claimed_blocks: int | None = None
    claimed_rows: int | None = None
    claimed_sha256: str | None = None
    computed_sha256: str = ""
    hash_matches: bool | None = None
    source: str | None = None
    truncated: bool | None = None
    note: str | None = None
    hello: dict[str, Any] | None = None
    finished: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "request": self.request,
            "blocks": self.blocks,
            "rows": self.rows,
            "quality": self.quality,
            "claimed_blocks": self.claimed_blocks,
            "claimed_rows": self.claimed_rows,
            "claimed_sha256": self.claimed_sha256,
            "computed_sha256": self.computed_sha256,
            "hash_matches": self.hash_matches,
            "source": self.source,
            "truncated": self.truncated,
            "note": self.note,
            "hello": self.hello,
            "finished": self.finished,
        }


def canonical_row(row: dict[str, Any]) -> str:
    """One row, one string — the unit the stream hash is computed over."""
    return "|".join(
        [
            str(int(row["bar_utc_us"])),
            str(row["instrument"]),
            str(row["contract"]),
            str(row["open"]),
            str(row["high"]),
            str(row["low"]),
            str(row["close"]),
            str(int(row["volume"])),
        ]
    )


class HistoryStream:
    """Pull rows from the add-on, and keep the evidence of what happened.

    `HistoryStream` is an iterator of rows, so it can feed `export_rows` directly. When
    the iterator is exhausted, `summary` says how many blocks and rows arrived, what the
    add-on claimed, and whether the stream hash matched.
    """

    def __init__(self, channel: Channel, request: HistoryRequest, *, request_id: str | None = None) -> None:
        self._channel = channel
        self._request = request
        self._request_id = request_id or uuid.uuid4().hex[:12]
        self._digest = hashlib.sha256()
        self.summary = PullSummary(request_id=self._request_id, request=request.frame(self._request_id))
        self._sent = False
        self._closed = False

    # -- frames ---------------------------------------------------------------

    def _expect(self, frame: dict[str, Any], allowed: tuple[str, ...]) -> str:
        kind = frame.get("type")
        if kind not in allowed:
            raise ProtocolError(
                f"{self._request_id}: expected {' or '.join(allowed)}, got {kind!r}"
            )
        claimed = frame.get("id")
        if claimed is not None and claimed != self._request_id:
            raise ProtocolError(
                f"{self._request_id}: frame belongs to request {claimed!r} — interleaved requests "
                "cannot be told apart, so this stream stops"
            )
        return str(kind)

    def _next_frame(self) -> dict[str, Any]:
        frame = self._channel.receive_frame()
        if frame is None:
            raise ProtocolError(
                f"{self._request_id}: the channel closed before hist.done — a closed pipe is not "
                "a finished transfer"
            )
        return frame

    def hello(self) -> dict[str, Any]:
        """Read the greeting the add-on sends when the pipe opens."""
        frame = self._next_frame()
        kind = frame.get("type")
        if kind != TYPE_HELLO:
            raise ProtocolError(f"expected hello on a new pipe, got {kind!r}")
        version = frame.get("protocol")
        if version != PROTOCOL_VERSION:
            raise ProtocolError(
                f"add-on speaks protocol {version!r}, this agent speaks {PROTOCOL_VERSION}; "
                "an older agent cannot read a newer block format"
            )
        self.summary.hello = frame
        return frame

    # -- the row iterator -----------------------------------------------------

    def __iter__(self) -> Iterator[dict[str, Any]]:
        if not self._sent:
            self._channel.send_frame(self._request.frame(self._request_id))
            self._sent = True
        expected_seq = 0
        while True:
            frame = self._next_frame()
            kind = self._expect(frame, (TYPE_BLOCK, TYPE_DONE, TYPE_ERROR))
            if kind == TYPE_ERROR:
                raise HistoryUnavailable(
                    str(frame.get("code") or "UNKNOWN"),
                    str(frame.get("detail") or "the add-on refused the request"),
                    self._request_id,
                )
            if kind == TYPE_DONE:
                self._finish(frame)
                return
            seq = frame.get("seq")
            if not isinstance(seq, int):
                raise ProtocolError(f"{self._request_id}: block without an integer seq")
            if seq != expected_seq:
                raise ProtocolError(
                    f"{self._request_id}: expected block {expected_seq}, got {seq} — a gap is lost "
                    "data, not a shorter series"
                )
            quality = frame.get("quality", "ok")
            if quality not in QUALITIES:
                raise ProtocolError(f"{self._request_id}: block {seq} has quality {quality!r}")
            rows = frame.get("rows")
            if not isinstance(rows, list):
                raise ProtocolError(f"{self._request_id}: block {seq} has no row list")
            if len(rows) > self._request.max_rows_per_block:
                raise ProtocolError(
                    f"{self._request_id}: block {seq} holds {len(rows)} rows, more than the "
                    f"{self._request.max_rows_per_block} that were asked for — the agent cannot "
                    "buffer an unbounded block"
                )
            validated = [_validate_row(row, request_id=self._request_id, seq=seq) for row in rows]
            self.summary.blocks += 1
            self.summary.rows += len(validated)
            self.summary.quality[quality] = self.summary.quality.get(quality, 0) + 1
            expected_seq += 1
            for row in validated:
                self._digest.update(canonical_row(row).encode("utf-8"))
                yield row

    def _finish(self, frame: dict[str, Any]) -> None:
        self.summary.computed_sha256 = self._digest.hexdigest()
        claimed = frame.get("rows_sha256")
        self.summary.claimed_sha256 = str(claimed) if claimed else None
        if claimed:
            self.summary.hash_matches = claimed == self.summary.computed_sha256
            if not self.summary.hash_matches:
                raise ProtocolError(
                    f"{self._request_id}: stream hash differs from what the add-on claimed "
                    f"({claimed[:12]}… vs {self.summary.computed_sha256[:12]}…) — rows were lost or "
                    "changed on the way"
                )
        self.summary.claimed_blocks = _as_int(frame.get("blocks"))
        self.summary.claimed_rows = _as_int(frame.get("rows"))
        if self.summary.claimed_blocks is not None and self.summary.claimed_blocks != self.summary.blocks:
            raise ProtocolError(
                f"{self._request_id}: add-on announced {self.summary.claimed_blocks} blocks, "
                f"{self.summary.blocks} arrived"
            )
        if self.summary.claimed_rows is not None and self.summary.claimed_rows != self.summary.rows:
            raise ProtocolError(
                f"{self._request_id}: add-on announced {self.summary.claimed_rows} rows, "
                f"{self.summary.rows} arrived"
            )
        self.summary.source = str(frame.get("source") or "BarsRequest")
        self.summary.truncated = bool(frame.get("truncated", False))
        self.summary.note = str(frame["note"]) if frame.get("note") else None
        self.summary.finished = True

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            self._channel.close()


def render_summary(summary: dict[str, Any], request: HistoryRequest) -> str:
    """What happened on the pipe, in the form a user reads before a slow job."""
    hello = summary.get("hello") or {}
    lines = [
        f"add-on    {hello.get('product', 'unknown')} {hello.get('addon_version', '?')}"
        f"  (NT8 {hello.get('nt_version') or 'not reported'}, protocol {hello.get('protocol')})",
        f"request   {request.instrument} {request.contract!r} {request.kind} {request.start}..{request.end}",
    ]
    quality = summary.get("quality") or {}
    quality_text = ", ".join(f"{name}={count}" for name, count in sorted(quality.items())) or "none"
    lines.append(f"blocks    {summary['blocks']}   rows {summary['rows']:,}   quality {quality_text}")
    claimed_blocks = summary.get("claimed_blocks")
    claimed_rows = summary.get("claimed_rows")
    if claimed_blocks is not None or claimed_rows is not None:
        lines.append(
            f"claimed   blocks {claimed_blocks if claimed_blocks is not None else '?'}"
            f"   rows {claimed_rows if claimed_rows is not None else '?'}"
        )
    if summary.get("hash_matches") is True:
        lines.append(f"hash      matches ({summary['computed_sha256'][:12]}…)")
    elif summary.get("hash_matches") is False:
        lines.append("hash      MISMATCH — the stream is not what the add-on said it delivered")
    else:
        lines.append("hash      not claimed by the add-on (no stream checksum)")
    lines.append(f"source    {summary.get('source') or 'BarsRequest'}")
    if summary.get("truncated"):
        lines.append(
            "truncated yes — the platform delivered less than was asked for; completeness is "
            "UNKNOWN, not PASS"
        )
    if summary.get("note"):
        lines.append(f"note      {summary['note']}")
    if summary.get("quality") and any(name != "ok" for name in summary["quality"]):
        lines.append(
            "delivery  at least one block was not `ok`; that is a statement about the transfer, "
            "the verdict still comes from `qrconnect validate`"
        )
    return "\n".join(lines)


def _as_int(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        raise ProtocolError(f"expected an integer, got {value!r}") from None


# -- channels ----------------------------------------------------------------


class LineChannel:
    """A byte stream that carries one JSON object per line (Windows named pipe)."""

    def __init__(self, handle: Any, *, max_frame_bytes: int = MAX_FRAME_BYTES) -> None:
        self._handle = handle
        self._max = max_frame_bytes

    def send_frame(self, frame: dict[str, Any]) -> None:
        line = json.dumps(frame, separators=(",", ":"), sort_keys=True) + "\n"
        self._handle.write(line.encode("utf-8"))
        self._handle.flush()

    def receive_frame(self) -> dict[str, Any] | None:
        raw = self._handle.readline()
        if not raw:
            return None
        if len(raw) > self._max:
            raise ProtocolError(f"frame of {len(raw)} bytes exceeds the {self._max}-byte limit")
        try:
            frame = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProtocolError(f"frame is not a JSON line: {exc}") from None
        if not isinstance(frame, dict):
            raise ProtocolError("frame is not a JSON object")
        return frame

    def close(self) -> None:
        self._handle.close()


class SocketChannel:
    """The same framing over a unix socket. Tests and local development only."""

    def __init__(self, sock: socket.socket, *, max_frame_bytes: int = MAX_FRAME_BYTES) -> None:
        self._socket = sock
        self._buffer = b""
        self._max = max_frame_bytes

    def send_frame(self, frame: dict[str, Any]) -> None:
        self._socket.sendall(json.dumps(frame, separators=(",", ":")).encode("utf-8") + b"\n")

    def receive_frame(self) -> dict[str, Any] | None:
        while b"\n" not in self._buffer:
            chunk = self._socket.recv(65536)
            if not chunk:
                return None
            self._buffer += chunk
            if len(self._buffer) > self._max:
                raise ProtocolError(f"frame exceeds the {self._max}-byte limit")
        line, self._buffer = self._buffer.split(b"\n", 1)
        try:
            frame = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ProtocolError(f"frame is not a JSON line: {exc}") from None
        if not isinstance(frame, dict):
            raise ProtocolError("frame is not a JSON object")
        return frame

    def close(self) -> None:
        try:
            self._socket.close()
        finally:
            self._buffer = b""


def pipe_path(name: str) -> str:
    """Where the add-on's pipe lives. A full path wins over a bare name."""
    if name.startswith("\\\\") or os.sep in name or (os.altsep and os.altsep in name):
        return name
    if os.name == "nt":
        return f"\\\\.\\pipe\\{name}"
    directory = pathlib.Path(os.environ.get("QRCONNECT_PIPE_DIR", "/tmp/qril-connect"))
    return str(directory / name)


def open_pipe(name: str, *, timeout: float | None = 30.0) -> Channel:
    """Connect to the add-on. On Windows this is a real named pipe, elsewhere a socket."""
    target = pipe_path(name)
    if os.name == "nt":
        try:
            handle = open(target, "r+b", buffering=0)  # noqa: SIM115 — closed by Channel.close()
        except OSError as exc:
            raise HistoryUnavailable(
                "NO_PIPE",
                f"cannot open {target}: {exc}. Is the add-on running with the pipe enabled?",
            ) from None
        return LineChannel(handle)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    if timeout is not None:
        sock.settimeout(timeout)
    try:
        sock.connect(target)
    except OSError as exc:
        sock.close()
        raise HistoryUnavailable(
            "NO_PIPE",
            f"cannot connect to {target}: {exc}. On this platform the pipe is a unix socket "
            "(QRCONNECT_PIPE_DIR); it exists for tests, not for a real add-on.",
        ) from None
    return SocketChannel(sock)


def pull(channel: Channel, request: HistoryRequest, *, request_id: str | None = None) -> HistoryStream:
    """Start a pull. The greeting is read immediately; rows follow on iteration."""
    stream = HistoryStream(channel, request, request_id=request_id)
    stream.hello()
    return stream


__all__ = [
    "ERROR_CODES",
    "KINDS",
    "MAX_FRAME_BYTES",
    "PROTOCOL_VERSION",
    "QUALITIES",
    "Channel",
    "HistoryError",
    "HistoryRequest",
    "HistoryStream",
    "HistoryUnavailable",
    "LineChannel",
    "ProtocolError",
    "PullSummary",
    "SocketChannel",
    "canonical_row",
    "open_pipe",
    "pipe_path",
    "pull",
]
