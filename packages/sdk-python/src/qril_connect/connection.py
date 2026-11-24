r"""What is on the other end of the pipe — OB-01, the part a terminal can answer.

The master plan's Connection Center is a screen with NT8 version detection, account
overview, heartbeat and settings. Most of that needs a GUI and a licensed host. What
this module does is the part that is honest without either: **connect, greet, and say
what the add-on can do** — and refuse to say more than that.

Why it matters before anything else works: every other capability is negotiated through
one greeting. If the add-on on the machine speaks an older protocol, or has no quote
source, that is a fact the user should learn in one command instead of from a failure
in the middle of an export.

Three states, and they are not the same thing:

* **not connected** — no pipe, or nothing listening. That is a configuration state, and
  the message says what to check (is NinjaTrader running, is the add-on installed).
* **connected but incompatible** — the pipe answered and the answer does not fit: a
  protocol this agent cannot read, or a capability that was required and is missing.
* **connected, capabilities unknown** — an older add-on that does not report its
  features. "I cannot confirm this" is an answer; assuming the best is not.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from . import __version__
from .history import (
    PROTOCOL_VERSION,
    Channel,
    HistoryError,
    HistoryUnavailable,
    ProtocolError,
    open_pipe,
)
from .model import UsageError

#: Capability tokens a hello may carry. Unknown tokens are kept and reported, never
#: treated as an error: a newer add-on may offer more than this agent knows.
HISTORY = "history"
QUOTES = "quotes"
KNOWN_FEATURES = (HISTORY, QUOTES)

#: Verdicts. `UNKNOWN` again is a result, not a gap.
OK = "OK"
INCOMPATIBLE = "INCOMPATIBLE"
UNKNOWN = "UNKNOWN"
NOT_CONNECTED = "NOT_CONNECTED"


@dataclass(frozen=True)
class Hello:
    """The greeting, as far as this agent understands it."""

    product: str
    addon_version: str
    nt_version: str | None
    protocol: int
    features: tuple[str, ...] | None
    raw: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_frame(cls, frame: dict[str, Any]) -> Hello:
        protocol = frame.get("protocol")
        if not isinstance(protocol, int):
            raise ProtocolError(f"hello carries protocol {protocol!r}, which is not a version number")
        features: tuple[str, ...] | None
        raw_features = frame.get("features")
        if raw_features is None:
            features = None
        elif isinstance(raw_features, list) and all(isinstance(item, str) for item in raw_features):
            features = tuple(raw_features)
        else:
            raise ProtocolError(f"hello carries features {raw_features!r}, which is not a list of names")
        return cls(
            product=str(frame.get("product") or "unknown"),
            addon_version=str(frame.get("addon_version") or "?"),
            nt_version=str(frame["nt_version"]) if frame.get("nt_version") else None,
            protocol=protocol,
            features=features,
            raw=frame,
        )

    def offers(self, feature: str) -> bool | None:
        """True/False when the add-on said so, `None` when it did not say."""
        if self.features is None:
            return None
        return feature in self.features

    def unknown_features(self) -> list[str]:
        if self.features is None:
            return []
        return [name for name in self.features if name not in KNOWN_FEATURES]


@dataclass
class Report:
    """Everything one `qrconnect addon` call learned, including the failure."""

    status: str
    reason: str
    pipe: str
    hello: Hello | None = None
    required: tuple[str, ...] = ()
    missing: tuple[str, ...] = ()
    unconfirmed: tuple[str, ...] = ()
    agent_version: str = __version__
    agent_protocol: int = PROTOCOL_VERSION

    @property
    def exit_code(self) -> int:
        """0 compatible · 1 not connected · 2 connected but incompatible · 3 unknown."""
        return {OK: 0, NOT_CONNECTED: 1, INCOMPATIBLE: 2, UNKNOWN: 3}[self.status]

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "reason": self.reason,
            "pipe": self.pipe,
            "agent": {"version": self.agent_version, "protocol": self.agent_protocol},
            "addon": (
                None
                if self.hello is None
                else {
                    "product": self.hello.product,
                    "version": self.hello.addon_version,
                    "nt_version": self.hello.nt_version,
                    "protocol": self.hello.protocol,
                    "features": list(self.hello.features) if self.hello.features is not None else None,
                    "unknown_features": self.hello.unknown_features(),
                }
            ),
            "required": list(self.required),
            "missing": list(self.missing),
            "unconfirmed": list(self.unconfirmed),
        }


def hello(channel: Channel) -> Hello:
    """Read the greeting. The add-on speaks first, on every connection."""
    frame = channel.receive_frame()
    if frame is None:
        raise ProtocolError("the pipe closed before the greeting — nothing is answering on it")
    if not isinstance(frame, dict) or frame.get("type") != "hello":
        raise ProtocolError(f"expected hello on a new pipe, got {frame.get('type') if isinstance(frame, dict) else frame!r}")
    return Hello.from_frame(frame)


def inspect(pipe: str, *, required: tuple[str, ...] = (), timeout: float | None = 10.0) -> Report:
    """Connect, greet, and judge. Never raises: the failure is the report."""
    for name in required:
        if name not in KNOWN_FEATURES:
            raise UsageError(f"unknown capability {name!r}; this agent knows {', '.join(KNOWN_FEATURES)}")

    try:
        channel = open_pipe(pipe, timeout=timeout)
    except HistoryUnavailable as exc:
        return Report(
            NOT_CONNECTED,
            f"{exc}. Start NinjaTrader with the QRIL Connect add-on installed, then try again.",
            pipe,
            required=required,
        )
    except (OSError, HistoryError) as exc:  # pragma: no cover - defensive, open_pipe raises the above
        return Report(NOT_CONNECTED, str(exc), pipe, required=required)

    try:
        greeting = hello(channel)
    except ProtocolError as exc:
        return Report(INCOMPATIBLE, str(exc), pipe, required=required)
    finally:
        channel.close()

    if greeting.protocol != PROTOCOL_VERSION:
        return Report(
            INCOMPATIBLE,
            f"the add-on speaks protocol {greeting.protocol}, this agent speaks {PROTOCOL_VERSION}; "
            "update the add-on (or the agent) — an older protocol is not negotiated silently",
            pipe,
            hello=greeting,
            required=required,
        )

    missing: list[str] = []
    unconfirmed: list[str] = []
    for name in required:
        offered = greeting.offers(name)
        if offered is False:
            missing.append(name)
        elif offered is None:
            unconfirmed.append(name)

    if missing:
        return Report(
            INCOMPATIBLE,
            "the add-on does not offer " + ", ".join(missing) + " — ask it for something it has",
            pipe,
            hello=greeting,
            required=required,
            missing=tuple(missing),
        )
    if unconfirmed:
        return Report(
            UNKNOWN,
            "the add-on does not report its capabilities (older than the feature list), so "
            + ", ".join(unconfirmed)
            + " cannot be confirmed; try the capability itself instead of trusting this line",
            pipe,
            hello=greeting,
            required=required,
            unconfirmed=tuple(unconfirmed),
        )
    described = ", ".join(greeting.features or ()) or "nothing reported"
    return Report(
        OK,
        f"protocol {greeting.protocol}, offered: {described}",
        pipe,
        hello=greeting,
        required=required,
    )


def render(report: Report) -> str:
    """The screen a user reads before installing anything."""
    lines = [f"pipe       {report.pipe}"]
    if report.hello is None:
        lines.append(f"add-on     not reached — {report.reason}")
        lines.append(f"agent      {report.agent_version}  (protocol {report.agent_protocol})")
        lines.append(f"status     {report.status}")
        return "\n".join(lines)

    greeting = report.hello
    lines = [
        f"pipe       {report.pipe}  (answered)",
        f"add-on     {greeting.product} {greeting.addon_version}"
        f"  (NT8 {greeting.nt_version or 'not reported'}, protocol {greeting.protocol})",
        f"agent      {report.agent_version}  (protocol {report.agent_protocol})",
        "features   "
        + (", ".join(greeting.features) if greeting.features else "not reported (older add-on)"),
    ]
    if greeting.unknown_features():
        lines.append(
            "           newer than this agent: " + ", ".join(greeting.unknown_features())
            + " — kept in the report, not used"
        )
    if report.required:
        lines.append(f"required   {', '.join(report.required)}")
    if report.missing:
        lines.append(f"missing    {', '.join(report.missing)}")
    if report.unconfirmed:
        lines.append(f"unconfirmed {', '.join(report.unconfirmed)}")
    lines.append(f"status     {report.status} — {report.reason}")
    lines.append(
        "note       a greeting is not a promise: this says what the add-on can do, not that a "
        "pull will succeed"
    )
    return "\n".join(lines)


__all__ = [
    "HISTORY",
    "INCOMPATIBLE",
    "KNOWN_FEATURES",
    "NOT_CONNECTED",
    "OK",
    "QUOTES",
    "UNKNOWN",
    "Hello",
    "Report",
    "hello",
    "inspect",
    "render",
]
