"""The audit document and the API map must not lie — that is the whole point of UI-00.

Two things about this project's style make a documentation test worthwhile here: the control
centre prints `API_MAP` to the user as *the* list of endpoints, and the Windows client (UI-02)
will be built from that list. Before this file existed, `API_MAP` advertised
`/v1/datasets/{name}/quality` while the server answered `/v1/quality/{name}` — every client
following the Developer Center page would have called a 404 and blamed the agent.

So the tests below compare three surfaces that can drift apart independently:
`API_MAP` (what the page shows), `openapi.json` (what the contract says) and the handler
(what is actually answered). A fourth test keeps the screen inventory honest: every page the
server-rendered control centre has must appear in the audit, with a source that exists.
"""

from __future__ import annotations

import json
import pathlib
import re
import urllib.error
import urllib.request

import pytest

from qril_connect.api import API_MAP, WRITE_MAP, serve_in_background
from qril_connect.control_center import ui

REPO = pathlib.Path(__file__).resolve().parents[3]
AUDIT = REPO / "docs" / "ui" / "UI-00-AUDIT-IA.md"
SPEC = REPO / "packages" / "sdk-python" / "src" / "qril_connect" / "openapi.json"


def _template(path: str) -> str:
    """A path with its query string and its placeholder names normalised away."""
    bare = path.split("?", 1)[0]
    return re.sub(r"\{[a-z_]+\}", "{}", bare)


def _spec_paths() -> set[str]:
    return set(json.loads(SPEC.read_text(encoding="utf-8"))["paths"])


def _spec_methods() -> dict[str, set[str]]:
    """path → the HTTP methods the specification declares for it."""
    paths = json.loads(SPEC.read_text(encoding="utf-8"))["paths"]
    return {path: {name for name in methods if name in ("get", "post", "put", "patch", "delete")} for path, methods in paths.items()}


def _get(base: str, path: str, token: str) -> tuple[int, dict]:
    request = urllib.request.Request(base + path)
    request.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


def _post(base: str, path: str, token: str, body: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(body if body is not None else {}).encode()
    request = urllib.request.Request(base + path, data=data, method="POST")
    request.add_header("Authorization", f"Bearer {token}")
    request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read() or b"{}")


@pytest.fixture
def served(exported, tmp_path: pathlib.Path):
    token_file = tmp_path.parent / f"{tmp_path.name}-ui-audit-token" / "api-token"
    server, thread = serve_in_background(exported.parent, port=0, token_file=token_file)
    host, port = server.server_address[:2]
    yield f"http://{host}:{port}", server.auth_token
    server.shutdown()
    thread.join(timeout=5)


# ── the three surfaces ────────────────────────────────────────────────────────


def test_the_api_map_names_exactly_the_documented_paths():
    """Every *read* path the spec declares appears in the map, and nothing else does.

    The POST-only paths (`/v1/jobs/{id}/cancel|resume`) are not reads and live in `WRITE_MAP`;
    they are checked by the test below, against the same specification.
    """
    methods = _spec_methods()
    documented = {_template(path) for path, names in methods.items() if "get" in names}
    mapped = {_template(path) for path, _why in API_MAP}
    # `/v1/openapi.json` serves the specification itself and is deliberately not advertised as
    # part of the data API; everything else has to appear in both places.
    documented.discard("/v1/openapi.json")
    assert mapped - documented == set(), f"API_MAP advertises paths the spec does not declare: {mapped - documented}"
    assert documented - mapped == set(), f"the spec declares paths API_MAP hides: {documented - mapped}"


def test_every_advertised_path_is_actually_answered(served):
    base, token = served
    for path, _why in API_MAP:
        if path == "/v1/events":
            # A server-sent stream never ends, so a plain GET would hang here. Its framing is
            # covered in `tests/test_api.py`; this file only guards the routing table.
            continue
        asked = (
            path.replace("{name}", "dataset")
            .replace("{job_id}", "no-such-job")
            .replace("?limit=&after=&contract=", "?limit=1")
        )
        status, payload = _get(base, asked, token)
        assert status != 500, (path, payload)
        # A resource-specific 404 ("no such job") is an answer. The catch-all 404 is not:
        # it means the router never matched, which is exactly the drift this file prevents.
        assert payload.get("error") != "not found", f"{path} is advertised but not routed"


def test_the_write_map_names_only_paths_the_spec_declares():
    """The write paths are a different promise, not a second contract.

    A GUI built from this page sends exactly these; a path that is advertised here and missing in
    `openapi.json` is a caller that gets a 404 it cannot explain.
    """
    documented = _spec_paths()
    methods = _spec_methods()
    for entry in WRITE_MAP:
        method, path = entry[0].split()[:2]
        bare = path.split("?")[0]
        assert bare in documented, (method, bare)
        assert method.lower() in methods[bare], (method, bare, methods[bare])


def test_the_api_has_exactly_two_write_paths_and_both_are_guarded(served):
    """Two writes: the export queue, and an order that the policy has to allow first.

    This replaces the earlier "read-only" guard and then the "one write" guard, and keeps their
    purpose: a third write path — accounts, flatten, datasets — has to be added here on purpose,
    by someone who read this comment.
    """
    base, token = served
    for path in ("/v1/accounts", "/v1/flatten", "/v1/datasets"):
        status, _payload = _post(base, path, token, body={})
        assert status == 404, path
    # The order path exists and refuses: no policy file, so it is fail-closed.
    status, payload = _post(base, "/v1/orders", token, body={"mode": "submit"})
    assert status == 400, payload
    # PUT/PATCH/DELETE are not implemented at all: 501 from the base handler, nothing written.
    for method in ("PUT", "PATCH", "DELETE"):
        request = urllib.request.Request(base + "/v1/jobs", method=method)
        request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=10) as response:  # pragma: no cover
                pytest.fail(f"{method} /v1/jobs answered {response.status}")
        except urllib.error.HTTPError as error:
            assert error.code in (405, 501), (method, error.code)


# ── the audit document ───────────────────────────────────────────────────────


def test_the_audit_covers_every_page_the_control_centre_has():
    text = AUDIT.read_text(encoding="utf-8")
    missing = [label for _href, label in ui.NAV if label not in text]
    assert missing == [], f"ui.NAV pages with no line in the inventory: {missing}"


def test_the_audit_names_every_state_the_brief_requires():
    """§2 of the order lists nine states. A page that cannot render them is unwritten."""
    text = AUDIT.read_text(encoding="utf-8")
    for state in (
        "Loading",
        "Empty",
        "Success",
        "Warning",
        "Error",
        "Offline",
        "Stale",
        "Permission Denied",
        "Unknown",
    ):
        assert state in text, state


def test_the_audit_cites_only_sources_that_exist():
    """Every /v1 path the inventory names must be served — the doc is an address book."""
    text = AUDIT.read_text(encoding="utf-8")
    cited = set(re.findall(r"`(/v1/[a-z0-9{}/_.\-]+)", text))
    assert cited, "the inventory names no API source at all"
    documented = {_template(path) for path in _spec_paths()}
    unknown = {path for path in cited if _template(path) not in documented}
    assert "/v1/quality/{name}" in cited
    # Two sections may name paths that do not exist, and only those two: §4.1 documents the
    # drift that was just fixed (it has to show the wrong path to explain it), §4.2 lists the
    # endpoints the client still needs. Anywhere else, a cited source is a promise.
    allowed = text.split("### 4.1")[1].split("### 4.3")[0]
    for path in unknown:
        assert path in allowed, f"{path} is cited as a source but neither exists nor is a named gap"


def test_the_audit_keeps_the_order_area_blocked():
    """A UI document that quietly reopens the order path is a security regression."""
    text = AUDIT.read_text(encoding="utf-8")
    assert "blocked" in text
    assert "wp/wp-19-order-gateway-rest" in text
    # §8 of the order: the demo "Risk Limits Active" badges are not evidence, and the audit has
    # to say so rather than adopt the design's claim.
    assert "Nachweis" in text


def test_the_order_page_still_refuses_to_route_orders():
    page = ui.orders_page("0.1.0.dev0")
    assert "Order routing is not in this release" in page
    assert "disabled button" in page


# ── the shell that implements the inventory ─────────────────────────────────

SHELL = REPO / "apps" / "control-center" / "QRIL.Connect.Desktop" / "MainWindow.xaml.cs"
PAGES = REPO / "apps" / "control-center" / "QRIL.Connect.Desktop" / "Pages.cs"
CLIENT = REPO / "apps" / "control-center" / "QRIL.Connect.Desktop" / "Services" / "AgentClient.cs"


def _nav_areas() -> list[str]:
    text = PAGES.read_text(encoding="utf-8")
    block = text.split("enum NavArea", 1)[1].split("}", 1)[0]
    return [line.strip().rstrip(",") for line in block.splitlines() if line.strip() and not line.strip().startswith("{")]


def test_every_nav_area_has_a_rail_entry_and_a_page():
    """A rail entry without a page is a click that does nothing; a page without an entry is dead code."""
    text = SHELL.read_text(encoding="utf-8")
    areas = _nav_areas()
    assert len(areas) == 11, areas
    for area in areas:
        assert f"(NavArea.{area}, " in text, f"{area} has no rail entry"
        assert f"NavArea.{area} =>" in text, f"{area} has no page"


def _strings() -> dict:
    payload = json.loads((REPO / "design" / "i18n" / "strings.json").read_text(encoding="utf-8"))
    payload.pop("meta", None)
    return payload


def test_every_rail_label_and_pill_comes_from_the_string_dictionary():
    text = SHELL.read_text(encoding="utf-8")
    strings = _strings()
    keys = set(re.findall(r'\(NavArea\.\w+, "([A-Za-z.]+)",', text))
    assert keys, "the rail names no label key at all"
    missing = sorted(key for key in keys if key not in strings)
    assert missing == [], missing


def test_the_client_refuses_a_non_loopback_agent():
    """The credential travels over the loopback API; a desktop client must not lift that rule."""
    text = CLIENT.read_text(encoding="utf-8")
    assert "IsLoopback" in text
    assert "refusing a non-loopback address" in text
    assert 'http://127.0.0.1:8765' in text, "the default address must itself be loopback"


def test_the_client_never_prints_a_token():
    """A token in a log is a token in a ticket. Only the file path may be shown."""
    text = CLIENT.read_text(encoding="utf-8")
    # The token may only be handed to the Authorization header. Any use in a message would put it
    # into a screenshot or a support bundle.
    for forbidden in ("Console.", "MessageBox.", "{token}", "+ token", "token +"):
        assert forbidden not in text, forbidden
