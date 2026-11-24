#!/usr/bin/env python3
"""Read a quote-snapshot frame file produced by the C# side with the real agent code.

Mirror of `scripts/check_history_frames.py`, for the snapshot path (OB-06). The C#
side writes what it would send (`QrilConnector.SelfTest --emit-quote`), and this reads
it through `qril_connect.quotes.snapshot()` — the same function the CLI uses. If the
framing, the field names or the optional bid/ask drifted apart on either side, this
refuses instead of exporting a snapshot that only one side understands.

Usage:
    dotnet run --project tests/selftest/QrilConnector.SelfTest.csproj -c Release \
        -- --emit-quote /tmp/quote-frames.jsonl
    python3 scripts/check_quote_frames.py /tmp/quote-frames.jsonl
"""

from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "sdk-python" / "src"))

from qril_connect.history import LineChannel  # noqa: E402
from qril_connect.quotes import FRESH, QuoteRequest, assess, snapshot  # noqa: E402


class ReplayChannel(LineChannel):
    """Read-only: the request is already answered in the file."""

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
        print(f"FAIL  {path} does not exist — run the self-test with --emit-quote first")
        return 1

    handle = path.open("rb")
    channel = ReplayChannel(handle)
    try:
        quote = snapshot(channel, QuoteRequest("ES", "ES 12-26"), request_id="quote-emit-1")
    except Exception as exc:  # noqa: BLE001 — reporting is the point
        print(f"FAIL  the agent refused the C# frames: {type(exc).__name__}: {exc}")
        return 1
    finally:
        handle.close()

    ok = True

    def check(name: str, condition: bool, detail: str = "") -> None:
        nonlocal ok
        if condition:
            print(f"  ok   {name}")
            return
        ok = False
        print(f"  FAIL {name}{' — ' + detail if detail else ''}")

    verdict = assess(quote)
    print("agent ← C# quote frames")
    check("the price arrived as a string", quote.last == "21038.5", quote.last)
    check("the contract is named", quote.contract == "ES 12-26", quote.contract)
    check("the greeting carried the NT8 version", (quote.hello or {}).get("nt_version") == "8.1.8.4")
    check(
        "the greeting lists history and quotes (OB-01 reads this)",
        (quote.hello or {}).get("features") == ["history", "quotes"],
        str((quote.hello or {}).get("features")),
    )
    check("the age comes from the two wire stamps", abs(quote.age_seconds() - 2.0) < 1e-6, f"{quote.age_seconds()}")
    check("an unreported book stays absent", quote.missing() == ["bid", "ask"], str(quote.missing()))
    check("the verdict is FRESH for a 2 s old price", verdict.status == FRESH, verdict.status)
    print(f"  verdict {verdict.status} — {verdict.reason}")
    print("\nALLE PRÜFUNGEN GRÜN" if ok else "\nFEHLER")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
