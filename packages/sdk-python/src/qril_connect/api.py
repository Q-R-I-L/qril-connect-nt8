"""Read-only local API.

Loopback only, by construction and by test: `make_server` refuses any host that is not a
loopback address mapping to 127.0.0.1, so a user cannot accidentally expose their data or
(worse, later) an order endpoint to the network by copying a command from a README.
No write endpoints exist in this version.
"""

from __future__ import annotations

import ipaddress
import json
import pathlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from .model import TOOL_VERSION

LOOPBACK_ONLY_MESSAGE = (
    "refusing to listen on {host!r}: this API is loopback-only. "
    "Use 127.0.0.1 or ::1. Exposing it is a deliberate act that requires a proxy and auth."
)


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host in ("localhost",)


def _datasets(root: pathlib.Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not root.exists():
        return out
    for entry in sorted(root.iterdir()):
        if not entry.is_dir():
            continue
        manifest = entry / "manifest.json"
        item: dict[str, Any] = {"name": entry.name, "path": str(entry), "has_manifest": manifest.exists()}
        if manifest.exists():
            data = json.loads(manifest.read_text(encoding="utf-8"))
            item.update(
                {
                    "dataset_id": data.get("dataset_id"),
                    "exported_rows": data.get("counts", {}).get("exported_rows"),
                    "status": data.get("coverage", {}).get("status"),
                    "created_at": data.get("created_at"),
                }
            )
        quality = entry / "quality_report.json"
        if quality.exists():
            report = json.loads(quality.read_text(encoding="utf-8"))
            item["quality_status"] = report.get("summary", {}).get("status")
        out.append(item)
    return out


def make_handler(root: pathlib.Path) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = f"qril-connect/{TOOL_VERSION}"

        def log_message(self, fmt: str, *args: Any) -> None:  # keep stdout clean
            return

        def _send(self, payload: dict[str, Any], code: int = 200) -> None:
            body = json.dumps(payload, indent=2).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path.rstrip("/") or "/"
            if path == "/v1/health":
                self._send({"status": "ok", "tool": "qril-connect", "version": TOOL_VERSION})
                return
            if path == "/v1/datasets":
                self._send({"datasets": _datasets(root)})
                return
            if path.startswith("/v1/quality/"):
                name = path.split("/", 3)[3]
                target = (root / name / "quality_report.json").resolve()
                if root.resolve() not in target.parents:
                    self._send({"error": "invalid dataset name"}, 400)
                    return
                if not target.exists():
                    self._send({"error": "no quality report for this dataset"}, 404)
                    return
                self._send(json.loads(target.read_text(encoding="utf-8")))
                return
            if path == "/v1/openapi.json":
                spec = pathlib.Path(__file__).with_name("openapi.json")
                if spec.exists():
                    self._send(json.loads(spec.read_text(encoding="utf-8")))
                    return
            self._send({"error": "not found"}, 404)

        def do_POST(self) -> None:  # noqa: N802
            self._send(
                {"error": "this API is read-only", "detail": "no write endpoints exist in this version"},
                405,
            )

    return Handler


def make_server(dataset_root: pathlib.Path, host: str = "127.0.0.1", port: int = 8765) -> ThreadingHTTPServer:
    if not _is_loopback(host):
        raise SystemExit(LOOPBACK_ONLY_MESSAGE.format(host=host))
    return ThreadingHTTPServer((host, port), make_handler(pathlib.Path(dataset_root)))


def serve_in_background(dataset_root: pathlib.Path, host: str = "127.0.0.1", port: int = 8765) -> tuple[ThreadingHTTPServer, threading.Thread]:
    server = make_server(dataset_root, host, port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread
