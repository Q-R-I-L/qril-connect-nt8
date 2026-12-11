"""The order guard: every rule the policy names, and the sentence a user sees when it says no.

The tests are written against `judge` directly because that function is where the money rules live,
and against the API for the two outcomes that matter at the boundary: a refusal must arrive as a
refusal (409 with a code), and a send that cannot reach the add-on must arrive as *unknown* (502),
never as success and never as a retry.
"""

from __future__ import annotations

import json
import pathlib
import urllib.error
import urllib.request

import pytest

from qril_connect import orders
from qril_connect import policy as policy_module
from qril_connect.api import serve_in_background
from qril_connect.history import open_pipe


def _armed(**overrides):
    values = dict(policy_module.DEFAULTS)
    values.update(
        enabled=True,
        dry_run=False,
        sim_only=True,
        allowed_accounts=["Sim101"],
        max_quantity=5,
        max_notional=0,
    )
    values.update(overrides)
    return policy_module.normalise(values)


def _order(**overrides):
    base = {
        "account": "Sim101",
        "instrument": "MNQ",
        "side": "BUY",
        "quantity": 1.0,
        "order_type": "LIMIT",
        "limit_price": 21000.0,
    }
    base.update(overrides)
    return orders.parse(base)


# ── parsing ──────────────────────────────────────────────────────────────────


def test_a_complete_order_parses():
    request = _order(client_order_id="abc-1")
    assert request.account == "Sim101"
    assert request.side == "BUY"
    assert request.client_order_id == "abc-1"


@pytest.mark.parametrize(
    "broken",
    [
        {"side": "HOLD"},
        {"quantity": 0},
        {"quantity": -1},
        {"quantity": "1"},
        {"order_type": "STOP"},
        {"order_type": "LIMIT", "limit_price": None},
        {"account": ""},
        {"instrument": ""},
    ],
)
def test_an_incomplete_order_is_refused_before_any_rule_runs(broken):
    with pytest.raises(orders.OrderRejected) as caught:
        _order(**broken)
    assert caught.value.code == orders.INVALID_ORDER
    assert caught.value.reasons


def test_a_limit_price_travels_as_a_decimal_string():
    """A JSON float is not a price; the frame carries the decimal, the same rule as a quote."""
    frame = _order(limit_price=21000.25).as_frame("rid")
    assert frame["limit_price"] == "21000.25"
    assert frame["type"] == "order.submit"
    assert frame["client_order_id"].startswith("qrc-")


# ── the rules, one by one ────────────────────────────────────────────────────


def test_no_policy_file_means_disabled_not_open():
    policy, problems, _path = orders.policy_state()
    decision = orders.judge(_order(), policy, problems)
    assert (decision.allowed, decision.would_send, decision.code) == (False, False, orders.DISABLED)


def test_a_policy_with_problems_refuses_everything():
    decision = orders.judge(_order(), _armed(), ["max_quantity: expected a number, got 'five'"])
    assert decision.code == orders.POLICY_INVALID
    assert decision.reasons == ("max_quantity: expected a number, got 'five'",)


def test_an_account_outside_the_allowlist_is_refused():
    decision = orders.judge(_order(account="Live7"), _armed(), [])
    assert decision.code == orders.ACCOUNT_NOT_ALLOWED
    assert "Live7" in decision.reasons[0]


def test_sim_only_refuses_an_account_that_does_not_prove_it_is_a_simulation():
    """The default direction of the guess: a name that does not say Sim is treated as live."""
    decision = orders.judge(
        _order(account="Apex-1"), _armed(allowed_accounts=["Apex-1"]), []
    )
    assert decision.code == orders.SIM_ONLY


def test_quantity_above_the_limit_is_refused_never_split():
    decision = orders.judge(_order(quantity=6.0), _armed(), [])
    assert decision.code == orders.QTY_LIMIT
    assert "never split" in decision.reasons[0]


def test_a_notional_limit_is_computed_from_the_limit_price():
    decision = orders.judge(_order(quantity=1.0, limit_price=10000.0), _armed(max_notional=5000), [])
    assert decision.code == orders.NOTIONAL_LIMIT
    assert "exceeds max_notional" in decision.reasons[0]


def test_a_market_order_cannot_satisfy_a_notional_limit_and_is_refused():
    """No price on the wire, no way to bound it — so it is refused, not waved through."""
    decision = orders.judge(
        _order(order_type="MARKET", limit_price=None), _armed(max_notional=5000), []
    )
    assert decision.code == orders.NOTIONAL_UNKNOWN
    assert "market order carries no price" in decision.reasons[0]


def test_a_dry_run_policy_allows_the_order_and_sends_nothing():
    decision = orders.judge(_order(), _armed(dry_run=True), [])
    assert decision.allowed is True
    assert decision.would_send is False
    assert decision.code == orders.DRY_RUN


def test_an_armed_policy_lets_a_valid_order_through():
    decision = orders.judge(_order(), _armed(), [])
    assert decision.allowed is True
    assert decision.would_send is True
    assert decision.code == orders.ALLOWED


def test_a_client_order_id_is_used_once():
    decision = orders.judge(_order(client_order_id="dup-1"), _armed(), [], seen_ids=("dup-1",))
    assert decision.code == orders.DUPLICATE_CLIENT_ID


def test_the_rate_limit_counts_accepted_sends():
    decision = orders.judge(_order(), _armed(max_orders_per_minute=2), [], recent_sends=2)
    assert decision.code == orders.RATE_LIMIT


def test_a_quantity_limit_of_zero_lets_nothing_through():
    """Fail-closed: 0 is not "unlimited". Only the notional key documents 0 as "off"."""
    decision = orders.judge(_order(quantity=4.0), _armed(max_quantity=0), [])
    assert decision.code == orders.QTY_LIMIT


def test_the_rate_limit_can_be_switched_off_deliberately():
    """`max_orders_per_minute: 0` is the documented "off", so the order passes."""
    decision = orders.judge(_order(), _armed(max_orders_per_minute=0), [], recent_sends=99)
    assert decision.code == orders.ALLOWED


# ── the register ─────────────────────────────────────────────────────────────


def test_the_register_remembers_ids_and_sends_across_a_process(tmp_path: pathlib.Path):
    registry = orders.Registry(tmp_path)
    registry.record("abc", now_us=1_000_000_000)
    second = orders.Registry(tmp_path)
    payload = second.read()
    assert payload["ids"] == ["abc"]
    assert second.recent_sends(now_us=1_000_000_000) == 1

    # A second recording of the same id is refused: that is the window between the judge's check
    # and the write, closed.
    with pytest.raises(orders.OrderRejected) as caught:
        second.record("abc", now_us=1_000_000_000)
    assert caught.value.code == orders.DUPLICATE_CLIENT_ID


def test_an_unreadable_register_refuses_rather_than_forgetting(tmp_path: pathlib.Path):
    registry = orders.Registry(tmp_path)
    registry.path.parent.mkdir(parents=True, exist_ok=True)
    registry.path.write_text("{not json", encoding="utf-8")
    with pytest.raises(orders.OrderRejected) as caught:
        registry.read()
    assert caught.value.code == orders.POLICY_INVALID


# ── the boundary ─────────────────────────────────────────────────────────────


def _post(base: str, path: str, token: str, body: dict) -> tuple[int, dict]:
    request = urllib.request.Request(
        base + path, data=json.dumps(body).encode(), method="POST"
    )
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


@pytest.fixture
def served(exported, tmp_path: pathlib.Path):
    server, thread = serve_in_background(
        exported.parent, port=0, token_file=tmp_path.parent / f"{tmp_path.name}-orders" / "api-token"
    )
    host, port = server.server_address[:2]
    yield f"http://{host}:{port}", server
    server.shutdown()
    thread.join(timeout=5)


def test_the_policy_endpoint_states_the_verdict(served):
    base, server = served
    request = urllib.request.Request(base + "/v1/policy")
    request.add_header("Authorization", f"Bearer {server.auth_token}")
    with urllib.request.urlopen(request, timeout=10) as response:
        payload = json.loads(response.read())
    assert payload["policy"]["enabled"] is False or payload["problems"]
    assert payload["verdict"].startswith(("orders DISABLED", "REFUSED", "DRY-RUN", "ARMED"))


def test_an_order_without_an_armed_policy_is_a_refusal_not_a_send(served):
    """No policy file means fail-closed: 409, a code, and a sentence. Nothing is written anywhere."""
    base, server = served
    status, payload = _post(
        base,
        "/v1/orders",
        server.auth_token,
        {"mode": "submit", "account": "Sim101", "instrument": "MNQ", "side": "BUY", "quantity": 1,
         "order_type": "LIMIT", "limit_price": 21000.0, "client_order_id": "test-1"},
    )
    assert status == 409, payload
    assert payload["decision"]["code"] == orders.DISABLED
    assert payload["decision"]["would_send"] is False


def test_an_armed_order_without_an_add_on_reports_unknown_not_success(served, tmp_path: pathlib.Path):
    """The pipe is not there. The answer must not claim the order was placed."""
    base, server = served
    policy_path = tmp_path / "policy.json"
    policy_module.write(policy_path, _armed())
    monkey_token = None  # noqa: F841 - readability: the policy is the only thing that changes

    import os

    os.environ[policy_module.POLICY_ENV] = str(policy_path)
    try:
        status, payload = _post(
            base,
            "/v1/orders",
            server.auth_token,
            {"mode": "submit", "account": "Sim101", "instrument": "MNQ", "side": "BUY",
             "quantity": 1, "order_type": "LIMIT", "limit_price": 21000.0, "client_order_id": "test-2"},
        )
    finally:
        os.environ.pop(policy_module.POLICY_ENV, None)

    assert status == 502, payload
    assert payload["decision"]["would_send"] is True
    assert payload["result"]["code"] == orders.NO_ORDER_SERVICE
    assert "nothing was sent" in payload["result"]["detail"] or "may or may not" in payload["result"]["detail"]


def test_a_malformed_order_is_a_400_with_its_reasons(served):
    base, server = served
    status, payload = _post(base, "/v1/orders", server.auth_token, {"mode": "preview", "side": "HOLD"})
    assert status == 400
    assert payload["error"] == orders.INVALID_ORDER
    assert len(payload["reasons"]) >= 4


# ── der Draht: Gruss, Frame, Antwort ─────────────────────────────────────────


def _greeting(*features: str) -> dict:
    return {
        "protocol": 1,
        "type": "hello",
        "addon_version": "0.1.0",
        "nt_version": "8.1.8.4",
        "features": list(features),
    }


def _serve_once(payloads_by_connection, errors, received):
    """Ein Rohr, das je Verbindung Gruss + genau eine Antwort schickt.

    `received` sammelt die Frames, die der Agent wirklich geschrieben hat — damit laesst sich
    pruefen, dass eine nicht unterstuetzte Order gar nicht erst auf den Draht geht.
    """

    import json
    import socket
    import threading
    import uuid

    target = pathlib.Path("/tmp") / f"qcno-{uuid.uuid4().hex[:8]}.sock"
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(target))
    server.listen(len(payloads_by_connection))

    def serve():
        try:
            for greeting, answer in payloads_by_connection:
                connection, _ = server.accept()
                with connection, connection.makefile("rwb") as handle:
                    handle.write(json.dumps(greeting).encode() + b"\n")
                    handle.flush()
                    raw = handle.readline()
                    if not raw:
                        # Der Agent hat die Verbindung ohne Frame geschlossen: genau das ist die
                        # Aussage dieses Tests, kein Fehler des Testservers.
                        continue
                    frame = json.loads(raw.decode())
                    received.append(frame)
                    answer = dict(answer)
                    answer["id"] = frame.get("id", "")
                    handle.write(json.dumps(answer).encode() + b"\n")
                    handle.flush()
        except BaseException as exc:  # pragma: no cover - only a broken test server
            errors.append(exc)
        finally:
            server.close()
            target.unlink(missing_ok=True)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return target, thread


@pytest.mark.skipif(__import__("os").name == "nt", reason="unix socket transport does not exist on Windows")
def test_an_add_on_without_the_orders_feature_gets_no_order_frame():
    """The greeting decides. "Not supported" must never look like "sent and lost"."""
    errors: list = []
    received: list = []
    target, thread = _serve_once(
        [(_greeting("history", "quotes"), {"type": "order.ack"})], errors, received
    )
    result = orders.submit(
        _order(), orders.judge(_order(), _armed(), []), open_pipe, pipe_name=str(target)
    )
    thread.join(timeout=5)
    assert result["code"] == orders.NO_ORDER_SERVICE
    assert "nothing was sent" in result["detail"]
    assert received == [], "an add-on without the feature must not receive an order frame"
    assert errors == []


@pytest.mark.skipif(__import__("os").name == "nt", reason="unix socket transport does not exist on Windows")
def test_an_ack_from_the_add_on_is_the_only_answer_that_counts_as_sent():
    errors: list = []
    received: list = []
    target, thread = _serve_once(
        [(_greeting("history", "quotes", "orders"), {"type": "order.ack", "platform_order_id": "abc-1"})],
        errors,
        received,
    )
    result = orders.submit(
        _order(), orders.judge(_order(), _armed(), []), open_pipe, pipe_name=str(target)
    )
    thread.join(timeout=5)
    assert result["code"] == orders.ALLOWED, result
    assert result["platform_order_id"] == "abc-1"
    assert received and received[0]["type"] == "order.submit"
    assert received[0]["client_order_id"]
    assert errors == []


@pytest.mark.skipif(__import__("os").name == "nt", reason="unix socket transport does not exist on Windows")
def test_a_refusal_from_the_add_on_keeps_its_own_sentence():
    errors: list = []
    received: list = []
    target, thread = _serve_once(
        [
            (
                _greeting("history", "quotes", "orders"),
                {"type": "order.rejected", "code": "ORDER_REFUSED", "detail": "Orderwache: account not allowed"},
            )
        ],
        errors,
        received,
    )
    result = orders.submit(
        _order(), orders.judge(_order(), _armed(), []), open_pipe, pipe_name=str(target)
    )
    thread.join(timeout=5)
    assert result["code"] == orders.NO_ORDER_SERVICE
    assert "Orderwache: account not allowed" in result["detail"]
    assert errors == []
