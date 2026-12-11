"""Read-only MCP server over stdio.

Agents need the same answers a human gets from the CLI: which datasets exist, what the
quality report says, what the manifest recorded. They do not need a write path — there is
none here. Every tool is a read, every dataset name must resolve to a direct child of the
root the operator passed on the command line, and no tool accepts a path.

Protocol: JSON-RPC 2.0, one object per line on stdin/stdout (MCP stdio transport).
Implemented without dependencies so the MCP surface does not add an install requirement
to a data tool.
"""

from __future__ import annotations

import json
import pathlib
import sys
from collections.abc import Callable
from typing import Any

from .api import datasets
from .io_parquet import read_bars_parquet_dir
from .model import TOOL_NAME, TOOL_VERSION

SERVER_NAME = "qrconnect"
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
MAX_BARS = 500
MAX_FINDINGS = 20


class ToolError(Exception):
    """A tool rejected its arguments. Reported as an MCP tool error, not a transport error."""


def _resolve(root: pathlib.Path, name: Any) -> pathlib.Path:
    if not isinstance(name, str) or not name:
        raise ToolError("'dataset' must be the name of a dataset directory")
    if "/" in name or "\\" in name or name in (".", ".."):
        raise ToolError(f"dataset name {name!r} is not a plain directory name")
    target = (root / name).resolve()
    if target.parent != root.resolve():
        raise ToolError(f"dataset {name!r} is outside the served root")
    if not target.is_dir():
        raise ToolError(f"no dataset named {name!r} under {root}")
    return target


def tool_datasets(root: pathlib.Path, _args: dict[str, Any]) -> dict[str, Any]:
    return {"datasets": datasets(root), "root": str(root)}


def tool_quality(root: pathlib.Path, args: dict[str, Any]) -> dict[str, Any]:
    target = _resolve(root, args.get("dataset"))
    path = target / "quality_report.json"
    if not path.exists():
        raise ToolError(f"no quality_report.json in {target.name} — run `qrconnect validate` first")
    report: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    findings: list[Any] = report.get("findings", [])
    return {
        "dataset_id": report.get("dataset_id"),
        "status": report.get("summary", {}).get("status"),
        "summary": report.get("summary"),
        "calendar": report.get("calendar"),
        "findings_total": len(findings),
        "findings": findings[:MAX_FINDINGS],
        "findings_truncated": max(0, len(findings) - MAX_FINDINGS),
        "cells": len(report.get("cells", [])),
    }


def tool_manifest(root: pathlib.Path, args: dict[str, Any]) -> dict[str, Any]:
    target = _resolve(root, args.get("dataset"))
    path = target / "manifest.json"
    if not path.exists():
        raise ToolError(f"no manifest.json in {target.name}")
    manifest: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return manifest


def tool_bars(root: pathlib.Path, args: dict[str, Any]) -> dict[str, Any]:
    target = _resolve(root, args.get("dataset"))
    contract = args.get("contract")
    limit = args.get("limit", 50)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_BARS:
        raise ToolError(f"'limit' must be an integer between 1 and {MAX_BARS}")
    rows = read_bars_parquet_dir(target / "bars")
    if contract is not None:
        rows = [row for row in rows if row["contract"] == contract]
        if not rows:
            raise ToolError(f"no rows for contract {contract!r} in {target.name}")
    rows.sort(key=lambda row: (row["contract"], row["bar_utc_us"]))
    return {"rows": rows[:limit], "returned": min(limit, len(rows)), "total": len(rows)}


TOOLS: list[dict[str, Any]] = [
    {
        "name": "list_datasets",
        "description": (
            "List the datasets served from this root, with export status, row count and "
            "quality verdict where a report exists."
        ),
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        "handler": tool_datasets,
    },
    {
        "name": "get_quality",
        "description": (
            "Return the quality report of one dataset: PASS/FAIL/UNKNOWN, cell counts and "
            "the findings with their evidence."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"dataset": {"type": "string", "description": "dataset directory name"}},
            "required": ["dataset"],
            "additionalProperties": False,
        },
        "handler": tool_quality,
    },
    {
        "name": "get_manifest",
        "description": (
            "Return the export manifest: source, checksums per file, counts, timestamp "
            "semantics and requested period."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"dataset": {"type": "string"}},
            "required": ["dataset"],
            "additionalProperties": False,
        },
        "handler": tool_manifest,
    },
    {
        "name": "read_bars",
        "description": (
            "Read bars from a dataset (read-only, capped). Filter by contract; the contract "
            "column always names the contract that traded."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "dataset": {"type": "string"},
                "contract": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_BARS},
            },
            "required": ["dataset"],
            "additionalProperties": False,
        },
        "handler": tool_bars,
    },
]

_HANDLERS: dict[str, Callable[[pathlib.Path, dict[str, Any]], dict[str, Any]]] = {
    tool["name"]: tool["handler"] for tool in TOOLS
}
_SPECS = [{key: tool[key] for key in ("name", "description", "inputSchema")} for tool in TOOLS]


def handle(request: dict[str, Any], root: pathlib.Path) -> dict[str, Any] | None:
    """Handle one JSON-RPC message. Returns the response, or None for a notification."""
    method = request.get("method")
    request_id = request.get("id")
    is_notification = "id" not in request

    def error(code: int, message: str) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}

    def result(payload: dict[str, Any]) -> dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "result": payload}

    if not isinstance(method, str):
        return None if is_notification else error(-32600, "invalid request: no method")

    if method == "initialize":
        asked = (request.get("params") or {}).get("protocolVersion")
        version = asked if asked in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        return result(
            {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": TOOL_VERSION},
                "instructions": (
                    "Read-only dataset access for QRIL Connect. Verdicts are PASS, FAIL or "
                    "UNKNOWN; UNKNOWN means completeness could not be judged and must never "
                    "be reported as PASS."
                ),
            }
        )
    if method in ("notifications/initialized", "initialized"):
        return None
    if is_notification:
        return None
    if method == "ping":
        return result({})
    if method == "tools/list":
        return result({"tools": _SPECS})
    if method == "tools/call":
        params = request.get("params") or {}
        name = params.get("name")
        handler = _HANDLERS.get(name) if isinstance(name, str) else None
        if handler is None:
            return error(-32602, f"unknown tool: {name!r}")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return error(-32602, "'arguments' must be an object")
        try:
            payload = handler(root, arguments)
        except ToolError as exc:
            return result(
                {"content": [{"type": "text", "text": str(exc)}], "isError": True}
            )
        except Exception as exc:  # a broken dataset must not kill the server
            return result(
                {
                    "content": [{"type": "text", "text": f"{type(exc).__name__}: {exc}"}],
                    "isError": True,
                }
            )
        return result(
            {
                "content": [{"type": "text", "text": json.dumps(payload, indent=2)}],
                "isError": False,
            }
        )
    if method in ("resources/list", "prompts/list"):
        return result({method.split("/")[0]: []})
    return error(-32601, f"method not found: {method}")


def serve_stdio(root: pathlib.Path) -> int:
    """Serve MCP over stdin/stdout until stdin closes. Read-only by construction."""
    root = pathlib.Path(root).resolve()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError as exc:
            sys.stdout.write(
                json.dumps(
                    {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": str(exc)}}
                )
                + "\n"
            )
            sys.stdout.flush()
            continue
        if not isinstance(request, dict):
            sys.stdout.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32600, "message": "invalid request"},
                    }
                )
                + "\n"
            )
            sys.stdout.flush()
            continue
        response = handle(request, root)
        if response is not None:
            sys.stdout.write(json.dumps(response) + "\n")
            sys.stdout.flush()
    return 0


__all__ = [
    "MAX_BARS",
    "SERVER_NAME",
    "SUPPORTED_PROTOCOLS",
    "TOOLS",
    "TOOL_NAME",
    "ToolError",
    "handle",
    "serve_stdio",
]
