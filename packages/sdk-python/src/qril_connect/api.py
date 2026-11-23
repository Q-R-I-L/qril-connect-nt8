"""Read-only local API.

Two properties are enforced here, not promised:

1. **Loopback only.** `make_server` refuses any host that is not a loopback address, so a user
   cannot expose their data (or, later, an order endpoint) to the network by copying a command from
   a README.
2. **A bearer token is required for every request.** Loopback is not authentication: on a shared
   machine, any local process can reach a loopback port. The token is created on first start with
   mode 0600 outside the dataset directory, so a dataset can be copied or shared without carrying
   a credential with it. There is no unauthenticated endpoint, not even `/v1/health` — one rule is
   easier to keep true than a list of exceptions.

No write endpoints exist in this version.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import os
import pathlib
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from .jobs import JobNotFound, JobStore, describe
from .model import TOOL_VERSION

LOOPBACK_ONLY_MESSAGE = (
    "refusing to listen on {host!r}: this API is loopback-only. "
    "Use 127.0.0.1 or ::1. Exposing it is a deliberate act that requires a proxy and auth."
)

TOKEN_ENV = "QRCONNECT_TOKEN"
TOKEN_BYTES = 32


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host in ("localhost",)


def default_token_path() -> pathlib.Path:
    """Where the API token lives: user state, never inside a dataset."""
    state = os.environ.get("XDG_STATE_HOME")
    base = pathlib.Path(state) if state else pathlib.Path.home() / ".local" / "state"
    return base / "qril-connect" / "api-token"


def load_or_create_token(path: pathlib.Path | None = None) -> tuple[str, bool]:
    """Return `(token, created)`.

    Precedence: `QRCONNECT_TOKEN` (for tests and CI) → existing file → newly generated file.
    The file is written with mode 0600 and never inside the dataset root.
    """
    from_env = os.environ.get(TOKEN_ENV)
    if from_env:
        return from_env, False
    target = pathlib.Path(path) if path else default_token_path()
    if target.exists():
        token = target.read_text(encoding="utf-8").strip()
        if token:
            return token, False
    token = os.urandom(TOKEN_BYTES).hex()
    target.parent.mkdir(parents=True, exist_ok=True)
    # The file mode must be restrictive from the first byte, not after the fact.
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(token + "\n")
    os.chmod(target, 0o600)
    return token, True


def datasets(root: pathlib.Path) -> list[dict[str, Any]]:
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


def make_handler(
    root: pathlib.Path, token: str, jobs_root: pathlib.Path | None = None
) -> type[BaseHTTPRequestHandler]:
    expected = token.encode()
    job_state = jobs_root

    class Handler(BaseHTTPRequestHandler):
        server_version = f"qril-connect/{TOOL_VERSION}"

        def log_message(self, fmt: str, *args: Any) -> None:  # keep stdout clean
            return

        def _authorized(self) -> bool:
            scheme, _, value = self.headers.get("Authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not value.strip():
                return False
            # Constant-time comparison: a timing oracle on a local port is still an oracle.
            return hmac.compare_digest(value.strip().encode(), expected)

        def _send(self, payload: dict[str, Any], code: int = 200) -> None:
            body = json.dumps(payload, indent=2).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _deny(self) -> None:
            # 401 before routing: an unauthenticated caller learns nothing about which paths exist.
            body = json.dumps(
                {
                    "error": "unauthorized",
                    "detail": "send 'Authorization: Bearer <token>'; the token is the file printed by "
                    "'qrconnect serve' (or $QRCONNECT_TOKEN)",
                },
                indent=2,
            ).encode()
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Bearer realm="qril-connect"')
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            if not self._authorized():
                self._deny()
                return
            path = urlparse(self.path).path.rstrip("/") or "/"
            if path == "/v1/health":
                self._send({"status": "ok", "tool": "qril-connect", "version": TOOL_VERSION})
                return
            if path == "/v1/datasets":
                self._send({"datasets": datasets(root)})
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
            if path == "/v1/jobs":
                store = JobStore(job_state)
                self._send({"state": str(store.root), "jobs": [describe(job) for job in store.jobs()]})
                return
            if path.startswith("/v1/jobs/"):
                job_id = path.split("/", 3)[3]
                # The id is a filename component here; anything with a separator or a dot is not
                # an id this queue ever wrote, so it is refused before the file system sees it.
                if not job_id or "/" in job_id or "\\" in job_id or job_id.startswith("."):
                    self._send({"error": "invalid job id"}, 400)
                    return
                try:
                    job = JobStore(job_state).get(job_id)
                except JobNotFound:
                    self._send({"error": "no such job"}, 404)
                    return
                self._send(job)
                return
            if path.startswith("/v1/datasets/") and path.endswith("/manifest"):
                name = path[len("/v1/datasets/") : -len("/manifest")]
                target = (root / name / "manifest.json").resolve()
                if root.resolve() not in target.parents:
                    self._send({"error": "invalid dataset name"}, 400)
                    return
                if not target.exists():
                    self._send({"error": "no manifest for this dataset"}, 404)
                    return
                self._send(json.loads(target.read_text(encoding="utf-8")))
                return
            if path == "/v1/openapi.json":
                spec = pathlib.Path(__file__).with_name("openapi.json")
                if spec.exists():
                    self._send(json.loads(spec.read_text(encoding="utf-8")))
                    return
            self._send({"error": "not found"}, 404)

        def do_POST(self) -> None:
            if not self._authorized():
                self._deny()
                return
            self._send(
                {"error": "this API is read-only", "detail": "no write endpoints exist in this version"},
                405,
            )

    return Handler


class APIServer(ThreadingHTTPServer):
    """`ThreadingHTTPServer` plus the credential facts a caller needs to state.

    Typed attributes instead of `setattr` so the strict type check stays meaningful: a token
    that is only attached dynamically is a token a refactor can silently drop.
    """

    auth_token: str = ""
    auth_token_created: bool = False
    auth_token_file: pathlib.Path | None = None
    jobs_root: pathlib.Path | None = None


def make_server(
    dataset_root: pathlib.Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    token_file: pathlib.Path | None = None,
    jobs_root: pathlib.Path | None = None,
) -> APIServer:
    if not _is_loopback(host):
        raise SystemExit(LOOPBACK_ONLY_MESSAGE.format(host=host))
    token, created = load_or_create_token(token_file)
    server = APIServer(
        (host, port),
        make_handler(pathlib.Path(dataset_root), token, pathlib.Path(jobs_root) if jobs_root else None),
    )
    server.auth_token = token
    server.auth_token_created = created
    server.auth_token_file = token_file
    server.jobs_root = pathlib.Path(jobs_root) if jobs_root else None
    return server


def serve_in_background(
    dataset_root: pathlib.Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    token_file: pathlib.Path | None = None,
    jobs_root: pathlib.Path | None = None,
) -> tuple[APIServer, threading.Thread]:
    server = make_server(dataset_root, host, port, token_file, jobs_root)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread
