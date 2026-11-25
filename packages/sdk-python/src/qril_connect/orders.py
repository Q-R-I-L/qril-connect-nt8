"""The order guard on the agent side: judge first, send second, and say which happened.

Why this exists here and not only in the add-on: the window talks to the agent, not to
NinjaTrader. If the agent forwarded whatever it was handed, the rules would live in one place (C#,
inside NT8) and the UI could not show a decision before the order left. So the same policy file is
judged twice — here, where the user can read the reason, and in the add-on, where the order is
actually placed. Two judges with one policy is not a second opinion; it is the same rule set read
at the two points where an order can still be stopped.

What this module does NOT do:

* It never places an order itself. It writes one frame to the add-on's pipe and reads the answer.
* It never guesses a price for a market order. A notional limit that cannot be computed is a
  refusal (`NOTIONAL_UNKNOWN`), not a pass.
* It never treats "the pipe is gone" as success. An unconfirmed submit is the worst state there
  is, and the code says so (`NO_ORDER_SERVICE`), so nothing retries it silently.
"""

from __future__ import annotations

import contextlib
import json
import pathlib
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from . import policy as policy_module
from .config import state_root

SIDES = ("BUY", "SELL")
ORDER_TYPES = ("MARKET", "LIMIT")

#: Rahmentypen auf dem Rohr. Dieselben Zeichenketten wie `OrderWire` in `packages/core`.
TYPE_ORDER_REQUEST = "order.submit"
TYPE_ORDER_ACK = "order.ack"
TYPE_ORDER_REJECTED = "order.rejected"
TYPE_HELLO = "hello"
FEATURE_ORDERS = "orders"

#: An NT8 simulation account starts with "Sim" (Sim101, Sim102 …). `sim_only` accepts nothing else:
#: a name that does not prove it is a simulation is treated as a live account, because guessing the
#: other way round is how a test order lands on real money.
SIM_PREFIX = "sim"

#: Codes. A verdict is one word the UI can style, and `reasons` says why — never the other way
#: round, because a sentence in a code field is a code nobody can test.
POLICY_INVALID = "POLICY_INVALID"
DISABLED = "DISABLED"
INVALID_ORDER = "INVALID_ORDER"
ACCOUNT_NOT_ALLOWED = "ACCOUNT_NOT_ALLOWED"
SIM_ONLY = "SIM_ONLY"
QTY_LIMIT = "QTY_LIMIT"
NOTIONAL_LIMIT = "NOTIONAL_LIMIT"
NOTIONAL_UNKNOWN = "NOTIONAL_UNKNOWN"
RATE_LIMIT = "RATE_LIMIT"
DUPLICATE_CLIENT_ID = "DUPLICATE_CLIENT_ID"
DRY_RUN = "DRY_RUN"
ALLOWED = "ALLOWED"
NO_ORDER_SERVICE = "NO_ORDER_SERVICE"

#: Codes that mean "this order was not sent, and not because of the market".
REFUSED_CODES = (
    POLICY_INVALID,
    DISABLED,
    INVALID_ORDER,
    ACCOUNT_NOT_ALLOWED,
    SIM_ONLY,
    QTY_LIMIT,
    NOTIONAL_LIMIT,
    NOTIONAL_UNKNOWN,
    RATE_LIMIT,
    DUPLICATE_CLIENT_ID,
)


@dataclass(frozen=True)
class OrderRequest:
    """One order as the window submits it. Strings, numbers, no defaults that could be wrong."""

    account: str
    instrument: str
    side: str
    quantity: float
    order_type: str = "MARKET"
    limit_price: float | None = None
    client_order_id: str | None = None
    contract: str | None = None

    def as_frame(self, request_id: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "type": TYPE_ORDER_REQUEST,
            # `id` ist der Name, den das Rohrprotokoll fuer die Anfragekennung fuehrt; ein zweiter
            # Name (`request_id`) waere eine zweite Wahrheit auf demselben Draht.
            "id": request_id,
            "account": self.account,
            "instrument": self.instrument,
            "side": self.side,
            # Ganzzahlig, wenn es ganzzahlig ist: das Rohr kennt Futures-Mengen als int, und ein
            # "1.0" waere dort ein Rahmenfehler, obwohl die Absicht eindeutig ist.
            "quantity": int(self.quantity) if float(self.quantity).is_integer() else self.quantity,
            "order_type": self.order_type,
            "client_order_id": self.client_order_id or f"qrc-{request_id[:12]}",
        }
        if self.contract:
            payload["contract"] = self.contract
        if self.limit_price is not None:
            # A price is a decimal string on this wire, the same rule as a quote: 0.1 + 0.2 is not
            # a price, and a float in JSON is exactly that risk.
            payload["limit_price"] = repr(float(self.limit_price))
        return payload


@dataclass(frozen=True)
class Decision:
    allowed: bool
    would_send: bool
    code: str
    reasons: tuple[str, ...] = ()
    order: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "would_send": self.would_send,
            "code": self.code,
            "reasons": list(self.reasons),
            "order": self.order,
        }


def _number(value: Any) -> float | None:
    """A JSON number that is neither bool nor NaN. Everything else is `None`, never 0."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")):  # NaN / infinity
        return None
    return float(value)


def parse(payload: dict[str, Any]) -> OrderRequest:
    """Read a request off the wire, refusing anything that is not a complete order.

    A missing price on a limit order is refused here rather than in the judge: an order type that
    cannot be built is a malformed request, not a policy decision.
    """
    account = str(payload.get("account") or "").strip()
    instrument = str(payload.get("instrument") or "").strip()
    side = str(payload.get("side") or "").strip().upper()
    order_type = str(payload.get("order_type") or "MARKET").strip().upper()
    quantity = _number(payload.get("quantity"))
    limit_price = _number(payload.get("limit_price")) if payload.get("limit_price") is not None else None
    client_order_id = payload.get("client_order_id")
    contract = payload.get("contract")

    problems: list[str] = []
    if not account:
        problems.append("account is required: an order without an account is not an order")
    if not instrument:
        problems.append("instrument is required")
    if side not in SIDES:
        problems.append(f"side must be one of {', '.join(SIDES)}, got {payload.get('side')!r}")
    if order_type not in ORDER_TYPES:
        problems.append(f"order_type must be one of {', '.join(ORDER_TYPES)}, got {payload.get('order_type')!r}")
    if quantity is None or quantity <= 0:
        problems.append(f"quantity must be a positive number, got {payload.get('quantity')!r}")
    if order_type == "LIMIT" and limit_price is None:
        problems.append("a LIMIT order needs a limit_price; this build does not invent one")
    if client_order_id is not None and not isinstance(client_order_id, str):
        problems.append("client_order_id must be a string")
    if contract is not None and not isinstance(contract, str):
        problems.append("contract must be a string")
    if problems:
        raise OrderRejected(INVALID_ORDER, problems)
    # Narrowed for the type check: a quantity that is None already produced a problem above.
    assert quantity is not None  # the refusal above is the guard; this is the proof for mypy

    return OrderRequest(
        account=account,
        instrument=instrument,
        side=side,
        quantity=float(quantity),
        order_type=order_type,
        limit_price=limit_price,
        client_order_id=client_order_id.strip() if isinstance(client_order_id, str) else None,
        contract=contract.strip() if isinstance(contract, str) else None,
    )


class OrderRejected(Exception):
    """A request that cannot be judged at all. Carries a code and the reasons, like a Decision."""

    def __init__(self, code: str, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.code = code
        self.reasons = tuple(reasons)


class Registry:
    """The two things a guard has to remember: which ids it accepted, and when.

    A file, not a set in memory: a restart in the middle of an order is exactly the moment an
    agent stops being reliable, and forgetting an accepted id there is how one click becomes two
    orders. Rate-limit timestamps live in the same file for the same reason.
    """

    def __init__(self, root: pathlib.Path | None = None) -> None:
        self.path = pathlib.Path(root) / "orders" / "registry.json" if root else default_registry_path()

    def read(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"ids": [], "sends_utc_us": []}
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # An unreadable register is not a blank one: refusing is the only safe reading.
            raise OrderRejected(
                POLICY_INVALID,
                [f"the order register at {self.path} is unreadable; refusing until it is fixed"],
            ) from None
        if not isinstance(payload, dict):
            raise OrderRejected(POLICY_INVALID, [f"{self.path} must hold a JSON object"])
        raw_ids = payload.get("ids")
        raw_sends = payload.get("sends_utc_us")
        ids: list[Any] = raw_ids if isinstance(raw_ids, list) else []
        sends: list[Any] = raw_sends if isinstance(raw_sends, list) else []
        return {
            "ids": [str(item) for item in ids],
            "sends_utc_us": [int(item) for item in sends if isinstance(item, int)],
        }

    def recent_sends(self, window_seconds: float = 60.0, *, now_us: int | None = None) -> int:
        now = now_us if now_us is not None else int(time.time() * 1_000_000)
        horizon = now - int(window_seconds * 1_000_000)
        return sum(1 for stamp in self.read()["sends_utc_us"] if stamp >= horizon)

    def record(self, client_order_id: str, *, now_us: int | None = None) -> None:
        """Remember an accepted id. A second recording of the same id is a refusal, not a no-op.

        The judge checks the register before the order is built into a frame; this check is the one
        that closes the window between that check and the write. Two processes, one id: exactly one
        of them gets past here.
        """
        now = now_us if now_us is not None else int(time.time() * 1_000_000)
        payload = self.read()
        if client_order_id in payload["ids"]:
            raise OrderRejected(
                DUPLICATE_CLIENT_ID,
                [f"client_order_id {client_order_id!r} was already accepted; an id is used once"],
            )
        payload["ids"].append(client_order_id)
        horizon = now - 3_600 * 1_000_000  # an hour of sends is enough to enforce a minute window
        payload["sends_utc_us"] = [stamp for stamp in payload["sends_utc_us"] if stamp >= horizon] + [now]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)
        with contextlib.suppress(OSError):
            self.path.chmod(0o600)


def default_registry_path() -> pathlib.Path:
    return state_root() / "orders" / "registry.json"


def judge(
    request: OrderRequest,
    policy: dict[str, Any],
    problems: list[str],
    *,
    seen_ids: tuple[str, ...] = (),
    recent_sends: int = 0,
    price: float | None = None,
) -> Decision:
    """Every rule the policy names, in the order that makes the reason readable.

    `price` is the reference for the notional limit: the limit price of a limit order, or a price
    the caller measured itself. The judge does not fetch one — a guard that asks the market for a
    number before it decides is a guard that can be starved.
    """
    if problems:
        return Decision(False, False, POLICY_INVALID, tuple(problems))
    if not policy.get("enabled"):
        return Decision(False, False, DISABLED, ("the policy is disabled; the guard is fail-closed",))

    accounts = [str(account) for account in policy.get("allowed_accounts") or []]
    if request.account not in accounts:
        return Decision(
            False,
            False,
            ACCOUNT_NOT_ALLOWED,
            (f"account {request.account!r} is not in allowed_accounts ({', '.join(accounts) or 'empty list'})",),
        )

    if policy.get("sim_only") and not request.account.lower().startswith(SIM_PREFIX):
        return Decision(
            False,
            False,
            SIM_ONLY,
            (f"sim_only is on and {request.account!r} does not start with {SIM_PREFIX.title()!r}",),
        )

    max_quantity = _number(policy.get("max_quantity"))
    # A quantity limit of 0 is not "no limit": it is "no order passes". The notional key is the one
    # where 0 is documented as "off", because a notional of zero is meaningless — a quantity of
    # zero is a thinkable (if useless) policy, so it stays fail-closed.
    if max_quantity is not None and (max_quantity <= 0 or request.quantity > max_quantity):
        return Decision(
            False,
            False,
            QTY_LIMIT,
            (f"quantity {request.quantity:g} exceeds max_quantity {max_quantity:g}; refused, never split",),
        )

    max_notional = _number(policy.get("max_notional")) or 0.0
    if max_notional > 0:
        reference = request.limit_price if request.limit_price is not None else price
        if reference is None:
            return Decision(
                False,
                False,
                NOTIONAL_UNKNOWN,
                (
                    "a market order carries no price here, so the notional limit cannot be computed. "
                    "Use a limit order, or set max_notional to 0 to drop that limit deliberately",
                ),
            )
        notional = request.quantity * reference
        if notional > max_notional:
            return Decision(
                False,
                False,
                NOTIONAL_LIMIT,
                (f"quantity x price = {notional:,.2f} exceeds max_notional {max_notional:,.2f}",),
            )

    client_order_id = request.client_order_id
    if client_order_id and client_order_id in seen_ids:
        return Decision(
            False,
            False,
            DUPLICATE_CLIENT_ID,
            (f"client_order_id {client_order_id!r} was already accepted; an id is used once",),
        )

    limit = int(policy.get("max_orders_per_minute") or 0)
    if limit > 0 and recent_sends >= limit:
        return Decision(
            False,
            False,
            RATE_LIMIT,
            (f"{recent_sends} orders in the last minute, max_orders_per_minute is {limit}",),
        )

    if policy.get("dry_run"):
        # Allowed to be sent, and deliberately not sent. The distinction matters: a refusal says
        # the order is wrong, a dry run says the order is fine and the policy is not armed.
        return Decision(True, False, DRY_RUN, ("dry_run is on: judged and logged, nothing leaves",))

    return Decision(True, True, ALLOWED, ())


def submit(
    request: OrderRequest,
    decision: Decision,
    channel_factory: Any,
    *,
    pipe_name: str = "qril-connect",
    timeout: float = 5.0,
) -> dict[str, Any]:
    """Send one frame and read one answer. Nothing is retried, ever.

    The greeting is read first and its `features` decide whether the frame is written at all: an
    add-on that does not offer `orders` gets no order frame, so "not supported" never looks like
    "sent and lost". After the write, an unconfirmed submit is the worst outcome in this module —
    it is reported as a code with the sentence that says what is unknown, never as an exception the
    caller could swallow, and never as a retry.
    """
    request_id = uuid.uuid4().hex
    frame = request.as_frame(request_id)

    try:
        channel = channel_factory(pipe_name, timeout=timeout)
    except Exception as exc:  # the pipe's failure type lives in history.py
        return {
            "code": NO_ORDER_SERVICE,
            "detail": f"the add-on's pipe is not reachable ({exc}); nothing was sent",
            "order": frame,
        }

    written = False
    try:
        greeting = channel.receive_frame()
        if not isinstance(greeting, dict) or greeting.get("type") != TYPE_HELLO:
            return {
                "code": NO_ORDER_SERVICE,
                "detail": "the add-on did not greet; this pipe is not a qril-connect add-on",
                "order": frame,
            }
        offered = [str(feature) for feature in (greeting.get("features") or [])]
        if FEATURE_ORDERS not in offered:
            return {
                "code": NO_ORDER_SERVICE,
                "detail": (
                    f"this add-on offers {offered or 'no features'} and not {FEATURE_ORDERS!r}; "
                    "nothing was sent. Update the add-on from the release bundle"
                ),
                "order": frame,
            }
        written = True
        channel.send_frame(frame)
        answer = channel.receive_frame()
    except Exception as exc:
        if not written:
            return {
                "code": NO_ORDER_SERVICE,
                "detail": f"the pipe failed before the order frame was written ({exc}); nothing was sent",
                "order": frame,
            }
        # The frame may have arrived. Saying "not sent" would be a guess about money.
        return {
            "code": NO_ORDER_SERVICE,
            "detail": (
                f"the pipe failed after the order frame was written ({exc}). The add-on may or may "
                "not have accepted it — check NinjaTrader before resubmitting"
            ),
            "order": frame,
        }
    finally:
        with contextlib.suppress(Exception):
            channel.close()

    if not isinstance(answer, dict):
        return {"code": NO_ORDER_SERVICE, "detail": "the add-on closed without an answer", "order": frame}
    kind = answer.get("type")
    if kind == TYPE_ORDER_ACK:
        return {
            "code": ALLOWED,
            "detail": str(answer.get("detail") or "acknowledged by the add-on"),
            "platform_order_id": answer.get("platform_order_id"),
            "answer": answer,
            "order": frame,
        }
    if kind == TYPE_ORDER_REJECTED:
        return {
            "code": NO_ORDER_SERVICE,
            "detail": str(answer.get("detail") or answer.get("code") or "rejected by the add-on"),
            "answer": answer,
            "order": frame,
        }
    return {
        "code": NO_ORDER_SERVICE,
        "detail": f"the add-on answered {kind!r}, which this agent does not understand",
        "answer": answer,
        "order": frame,
    }


def policy_state() -> tuple[dict[str, Any], list[str], str]:
    """The policy as the agent sees it, plus a one-line verdict for any surface that shows it."""
    try:
        policy, problems, path = policy_module.read()
    except policy_module.PolicyError as exc:
        return policy_module.normalise({}), [str(exc)], str(policy_module.default_policy_path())
    return policy, problems, path


__all__ = [
    "ACCOUNT_NOT_ALLOWED",
    "ALLOWED",
    "DISABLED",
    "DRY_RUN",
    "DUPLICATE_CLIENT_ID",
    "INVALID_ORDER",
    "NOTIONAL_LIMIT",
    "NOTIONAL_UNKNOWN",
    "NO_ORDER_SERVICE",
    "ORDER_TYPES",
    "POLICY_INVALID",
    "QTY_LIMIT",
    "RATE_LIMIT",
    "REFUSED_CODES",
    "SIDES",
    "SIM_ONLY",
    "Decision",
    "OrderRejected",
    "OrderRequest",
    "Registry",
    "default_registry_path",
    "judge",
    "parse",
    "policy_state",
    "submit",
]
