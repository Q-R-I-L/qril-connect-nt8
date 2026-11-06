"""The MCP surface: four read tools, no writes, no paths, one JSON-RPC line per message."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

from qril_connect import mcp


def _call(root: pathlib.Path, name: str, arguments: dict | None = None) -> dict:
    response = mcp.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments or {}},
        },
        root,
    )
    assert response is not None
    return response


def _payload(response: dict) -> dict:
    assert "result" in response, response
    return json.loads(response["result"]["content"][0]["text"])


def test_initialize_negotiates_a_known_protocol(tmp_path):
    response = mcp.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}},
        },
        tmp_path,
    )
    assert response is not None
    result = response["result"]
    assert result["protocolVersion"] == "2025-06-18"
    assert result["capabilities"]["tools"]["listChanged"] is False
    assert result["serverInfo"]["name"] == "qrconnect"


def test_unknown_protocol_falls_back_to_a_supported_one(tmp_path):
    response = mcp.handle(
        {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "1999"}},
        tmp_path,
    )
    assert response is not None
    assert response["result"]["protocolVersion"] in mcp.SUPPORTED_PROTOCOLS


def test_tools_are_listed_and_all_read_only(tmp_path):
    response = mcp.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}, tmp_path)
    assert response is not None
    names = sorted(tool["name"] for tool in response["result"]["tools"])
    assert names == ["get_manifest", "get_quality", "list_datasets", "read_bars"]
    forbidden = {"write", "export", "delete", "submit", "order", "save"}
    assert not forbidden & {part for name in names for part in name.split("_")}


def test_notifications_get_no_response(tmp_path):
    assert mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, tmp_path) is None


def test_list_datasets_reads_the_root(tmp_path, exported):
    payload = _payload(_call(exported.parent, "list_datasets"))
    assert [dataset["name"] for dataset in payload["datasets"]] == ["dataset"]


def test_quality_tool_reports_verdict_and_evidence(tmp_path, exported):
    payload = _payload(_call(exported.parent, "get_quality", {"dataset": "dataset"}))
    assert payload["status"] in ("PASS", "FAIL", "UNKNOWN")
    assert payload["summary"]["cells_total"] >= 1


def test_quality_tool_explains_a_missing_report(tmp_path):
    (tmp_path / "empty").mkdir()
    response = _call(tmp_path, "get_quality", {"dataset": "empty"})
    assert response["result"]["isError"] is True
    assert "validate" in response["result"]["content"][0]["text"]


def test_read_bars_honours_the_limit(tmp_path, exported):
    payload = _payload(_call(exported.parent, "read_bars", {"dataset": "dataset", "limit": 5}))
    assert payload["returned"] == 5
    assert payload["total"] > 5


def test_read_bars_rejects_an_unbounded_limit(tmp_path, exported):
    response = _call(exported.parent, "read_bars", {"dataset": "dataset", "limit": 10_000})
    assert response["result"]["isError"] is True


def test_path_traversal_is_refused(tmp_path, exported):
    for name in ("..", "../etc", "/etc", "a/b"):
        response = _call(exported.parent, "get_quality", {"dataset": name})
        assert response["result"]["isError"] is True, name


def test_unknown_tool_and_method_are_protocol_errors(tmp_path):
    unknown_tool = _call(tmp_path, "drop_tables")
    assert unknown_tool["error"]["code"] == -32602
    unknown_method = mcp.handle({"jsonrpc": "2.0", "id": 9, "method": "orders/submit"}, tmp_path)
    assert unknown_method is not None
    assert unknown_method["error"]["code"] == -32601


def test_stdio_transport_end_to_end(exported):
    """The transport is proven by a subprocess, not by a mock."""
    source_root = pathlib.Path(__file__).resolve().parents[1] / "src"
    environment = dict(os.environ, PYTHONPATH=str(source_root))
    messages = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "list_datasets", "arguments": {}},
        },
    ]
    stdin = "\n".join(json.dumps(message) for message in messages) + "\n"
    completed = subprocess.run(
        [sys.executable, "-m", "qril_connect", "mcp", str(exported.parent)],
        input=stdin,
        capture_output=True,
        text=True,
        timeout=120,
        env=environment,
    )
    assert completed.returncode == 0, completed.stderr
    replies = [json.loads(line) for line in completed.stdout.splitlines() if line.strip()]
    assert [reply["id"] for reply in replies] == [1, 2, 3]
    assert replies[2]["result"]["isError"] is False
