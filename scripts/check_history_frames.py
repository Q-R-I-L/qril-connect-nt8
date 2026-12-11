#!/usr/bin/env python3
"""Read a frame file produced by the C# side with the *real* agent code.

Why this exists: `tests/test_history.py` proves the agent half against a
stand-in add-on written in Python. That is a test of the agent, not of the
contract — both sides could agree with themselves and disagree with each other.
This script closes that gap the only way available without a Windows host: the
C# side writes its frames to a file (`QrilConnector.SelfTest --emit-history`),
and the agent's own `HistoryStream` reads them, verifies the sequence, refuses a
short stream and recomputes the stream hash against what the add-on claimed.

What it does NOT prove: that `BarsRequest` returns these rows. That needs a
licensed NinjaTrader host, and it is written down in `KNOWN_LIMITATIONS.md`.

Usage:
    dotnet run --project tests/selftest/QrilConnector.SelfTest.csproj -c Release \
        -- --emit-history /tmp/history-frames.jsonl
    python3 scripts/check_history_frames.py /tmp/history-frames.jsonl
"""

from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "sdk-python" / "src"))

from qril_connect.history import (  # noqa: E402
    HistoryRequest,
    HistoryStream,
    LineChannel,
)


class ReplayChannel(LineChannel):
    """A read-only channel: the request is already in the file.

    `HistoryStream` sends the request before it reads; here the file starts with
    the add-on's greeting, so the send is recorded instead of written.
    """

    def __init__(self, handle) -> None:  # noqa: ANN001 — file object
        super().__init__(handle)
        self.sent: dict | None = None

    def send_frame(self, frame: dict) -> None:
        self.sent = frame


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 1
    path = pathlib.Path(argv[1])
    if not path.is_file():
        print(f"FAIL  {path} does not exist — run the self-test with --emit-history first")
        return 1

    request = HistoryRequest(
        instrument="ES",
        contract="ES 12-26",
        start="2026-01-02",
        end="2026-01-02",
        kind="minute",
    )
    handle = path.open("rb")
    channel = ReplayChannel(handle)
    stream = HistoryStream(channel, request, request_id="emit-1")
    try:
        hello = stream.hello()
        rows = list(stream)
    except Exception as exc:  # noqa: BLE001 — the point is to report, not to crash
        print(f"FAIL  the agent refused the C# frames: {type(exc).__name__}: {exc}")
        return 1
    finally:
        handle.close()

    summary = stream.summary
    ok = True

    def check(name: str, condition: bool, detail: str = "") -> None:
        nonlocal ok
        if condition:
            print(f"  ok   {name}")
            return
        ok = False
        print(f"  FAIL {name}{' — ' + detail if detail else ''}")

    print("agent ← C# frames")
    check("hello carries protocol 1", hello.get("protocol") == 1, str(hello.get("protocol")))
    check("hello names the product", hello.get("product") == "QRIL Connect", str(hello.get("product")))
    check(
        "hello lists the capabilities of this add-on build",
        hello.get("features") == ["history"],
        str(hello.get("features")),
    )
    check("three rows arrived", len(rows) == 3, str(len(rows)))
    check("one block", summary.blocks == 1, str(summary.blocks))
    check("the add-on's block count matched", summary.claimed_blocks == 1, str(summary.claimed_blocks))
    check("the add-on's row count matched", summary.claimed_rows == 3, str(summary.claimed_rows))
    check(
        "stream hash matched what the add-on claimed",
        summary.hash_matches is True,
        f"claimed={summary.claimed_sha256} computed={summary.computed_sha256}",
    )
    check("the stream ended with hist.done", summary.finished is True)
    check("truncated was reported as false", summary.truncated is False, str(summary.truncated))
    check(
        "prices came in as strings, not floats",
        all(isinstance(row["open"], str) for row in rows),
    )
    print(f"  sha256 {summary.computed_sha256}")
    print("\nALLE PRÜFUNGEN GRÜN" if ok else "\nFEHLER")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
