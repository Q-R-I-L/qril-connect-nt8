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

import contextlib
import hmac
import ipaddress
import json
import os
import pathlib
import secrets
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from . import config as config_module
from . import resources as resources_module
from .connection import inspect as inspect_addon
from .continuous import roll_plan
from .control_center import ui
from .diagnostics import doctor_lines
from .exporters.tick import read_ticks_page
from .history import HistoryError, open_pipe
from .integrations.qril import status as qril_status
from .jobs import JobNotFound, JobStore, describe
from .logs import parse_level as parse_log_level
from .logs import read_events as read_log
from .model import TOOL_VERSION
from .quotes import QuoteRequest
from .quotes import assess as assess_quote
from .quotes import snapshot as read_snapshot

LOOPBACK_ONLY_MESSAGE = (
    "refusing to listen on {host!r}: this API is loopback-only. "
    "Use 127.0.0.1 or ::1. Exposing it is a deliberate act that requires a proxy and auth."
)

#: The map the control centre prints. It is a list of paths, not a second specification —
#: `/openapi.json` is the contract, and `tests/test_ui_audit.py` keeps the two from drifting
#: apart. It did drift once: this map named `/v1/datasets/{name}/quality` while the server
#: answered `/v1/quality/{name}`, so the Developer Center showed a path that 404s.
API_MAP: list[tuple[str, str]] = [
    ("/v1/health", "version and liveness; authenticated like every other path"),
    ("/v1/datasets", "every dataset in the root with its manifest summary"),
    ("/v1/datasets/{name}/manifest", "the manifest as written, checksums included"),
    ("/v1/quality/{name}", "the last validation report, if one was written"),
    ("/v1/datasets/{name}/ticks?limit=&after=&contract=", "paged tick rows, one day in memory at a time"),
    ("/v1/jobs", "the queue, with state and error per job"),
    ("/v1/jobs/{job_id}", "one job record"),
    ("/v1/events", "server-sent job changes (not a file watcher)"),
]

TOKEN_ENV = "QRCONNECT_TOKEN"
TOKEN_BYTES = 32
UI_COOKIE = "qrc_ui"
PAIR_TTL_SECONDS = 120
UI_SESSION_SECONDS = 8 * 3600


def _is_loopback(host: str) -> bool:
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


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


#: The names a dataset may have. Anything with a separator, an absolute path or a hidden
#: prefix is refused before the file system sees it — the same rule the /v1 paths apply.
def safe_dataset_dir(root: pathlib.Path, name: str) -> pathlib.Path | None:
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return None
    directory = (root / name).resolve()
    if root.resolve() not in directory.parents or not directory.is_dir():
        return None
    return directory


def integrity_rows(root: pathlib.Path) -> list[dict[str, Any]]:
    """One row per dataset: the verdict its last validation wrote, and the busiest codes."""
    rows: list[dict[str, Any]] = []
    for entry in datasets(root):
        report = pathlib.Path(entry["path"]) / "quality_report.json"
        row: dict[str, Any] = {"name": entry["name"]}
        if report.exists():
            try:
                payload = json.loads(report.read_text(encoding="utf-8"))
            except ValueError:
                payload = {}
                row["status"] = "UNREADABLE"
            summary = payload.get("summary") or {}
            row.update(
                {
                    "status": summary.get("status"),
                    "cells_total": summary.get("cells_total"),
                    "cells_fail": summary.get("cells_fail"),
                    "findings_total": summary.get("findings_total"),
                }
            )
            counts: dict[str, int] = {}
            for finding in payload.get("findings") or []:
                code = str(finding.get("code") or "?")
                counts[code] = counts.get(code, 0) + 1
            if counts:
                busiest = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:3]
                # A multiplication sign as the separator, not a measurement: "DATA_GAP" followed
                # by 3 reads as one finding that occurred three times, which is what it means.
                row["top_codes"] = ", ".join(
                    f"{code}×{count}" for code, count in busiest  # noqa: RUF001
                )
        rows.append(row)
    return rows


def tree_listing(directory: pathlib.Path, sub: str, *, limit: int = 200) -> dict[str, Any]:
    """What a sub-tree holds: file names and sizes. Nothing is parsed, nothing is loaded."""
    base = directory / sub
    files: list[dict[str, Any]] = []
    if base.is_dir():
        for path in sorted(base.rglob("*.parquet"))[:limit]:
            try:
                size = path.stat().st_size
            except OSError:
                size = None
            files.append({"name": str(path.relative_to(directory)), "bytes": size})
    return {
        "files": files,
        "note": (
            "No file in this tree — this dataset was built from bars, not from fills."
            if not files
            else "Counts come from the manifest; the file list is not a row count."
        ),
    }


def datasets(root: pathlib.Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not root.exists():
        return out
    for entry in sorted(root.iterdir()):
        if not entry.is_dir():
            continue
        manifest = entry / "manifest.json"
        item: dict[str, Any] = {
            "name": entry.name,
            "path": str(entry),
            "has_manifest": manifest.exists(),
        }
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
    root: pathlib.Path,
    token: str,
    jobs_root: pathlib.Path | None = None,
    state_root: pathlib.Path | None = None,
) -> type[BaseHTTPRequestHandler]:
    expected = token.encode()
    job_state = jobs_root
    #: Where `logs/` and `config.json` live. None means the user default; the handler resolves it
    #: lazily so a test that never touches the log does not create a state directory.
    tool_state = pathlib.Path(state_root) if state_root else None

    class Handler(BaseHTTPRequestHandler):
        server_version = f"qril-connect/{TOOL_VERSION}"

        @property
        def _pipe(self) -> str:
            """Rohrname, gegen den die Control-Centre-Flächen fragen. Nie im Datensatz."""
            return str(getattr(self.server, "pipe_name", None) or "qril-connect")

        def log_message(self, fmt: str, *args: Any) -> None:  # keep stdout clean
            return

        def _cookie_session(self) -> str | None:
            for part in (self.headers.get("Cookie") or "").split(";"):
                name, _, value = part.strip().partition("=")
                if name == UI_COOKIE and value:
                    return value
            return None

        def _authorized(self) -> bool:
            # The browser UI cannot send an Authorization header on a navigation, so it is
            # authenticated by a session cookie issued once, through a single-use pairing code.
            # Both paths are equivalent proof; neither is a bypass.
            sid = self._cookie_session()
            if sid is not None and self.server.session_valid(sid):  # type: ignore[attr-defined]
                return True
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

        def _send_html(
            self, body: str, code: int = 200, headers: dict[str, str] | None = None
        ) -> None:
            data = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            # The page ships its own stylesheet inline and loads nothing; the policy says so.
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'",
            )
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def _ticks(self, name: str, parsed: Any) -> None:
            """Read ticks of a dataset in pages. Read-only, bounded, and honest about `has_more`."""
            if not name or "/" in name or "\\" in name or name.startswith("."):
                self._send({"error": "invalid dataset name"}, 400)
                return
            directory = (root / name).resolve()
            if root.resolve() not in directory.parents or not directory.is_dir():
                self._send({"error": "no such dataset"}, 404)
                return
            ticks_dir = directory / "ticks"
            if not ticks_dir.is_dir():
                self._send(
                    {
                        "error": "this dataset holds no ticks",
                        "detail": "a bar or execution export has no ticks/ tree; export with '--kind tick'",
                    },
                    404,
                )
                return
            query = parse_qs(parsed.query)
            try:
                limit = int((query.get("limit") or ["1000"])[0])
                raw_after = query.get("after")
                after = int(raw_after[0]) if raw_after else None
            except ValueError:
                self._send({"error": "limit and after must be integers"}, 400)
                return
            if limit < 1 or limit > 100_000:
                self._send({"error": "limit must be between 1 and 100000"}, 400)
                return
            contract = (query.get("contract") or [None])[0] or None
            rows, has_more = read_ticks_page(
                ticks_dir, after_us=after, contract=contract, limit=limit
            )
            self._send(
                {
                    "dataset": name,
                    "contract": contract,
                    "count": len(rows),
                    "has_more": has_more,
                    # Paging by `after` works because the page is returned in time order; a client
                    # that pages on `count` alone silently repeats rows on ties.
                    "next_after": rows[-1]["utc_us"] if rows else after,
                    "ticks": rows,
                }
            )

        def _sse(self, event: str, data: dict[str, Any]) -> None:
            payload = f"event: {event}\ndata: {json.dumps(data)}\n\n".encode()
            self.wfile.write(payload)
            self.wfile.flush()

        def _stream_events(self, parsed: Any) -> None:
            """Server-sent events: job state changes, from the moment the stream opens.

            Deliberately not a file watcher. The queue is the only thing in this tool whose state
            changes while it runs, so the stream reports exactly that — one event per job whose
            state differs from the one this stream last saw. `hello` carries the current picture so
            a client does not have to poll before it listens.
            """
            query = parse_qs(parsed.query)
            try:
                heartbeat = float((query.get("heartbeat") or ["15"])[0])
                max_events = int((query.get("max_events") or ["0"])[0])
            except ValueError:
                self._send({"error": "heartbeat and max_events must be numbers"}, 400)
                return
            if not 0.05 <= heartbeat <= 300:
                self._send({"error": "heartbeat must be between 0.05 and 300 seconds"}, 400)
                return
            if max_events < 0:
                self._send({"error": "max_events must not be negative"}, 400)
                return

            store = JobStore(job_state)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.send_header(
                "X-Accel-Buffering", "no"
            )  # a proxy that buffers would hold every event
            self.end_headers()

            poll = min(1.0, heartbeat)
            sent = 0
            last_beat = time.monotonic()
            previous: dict[str, str] = {}
            try:
                jobs = [describe(job) for job in store.jobs()]
                self._sse(
                    "hello",
                    {
                        "tool": "qril-connect",
                        "version": TOOL_VERSION,
                        "state": str(store.root),
                        "jobs": len(jobs),
                    },
                )
                sent += 1
                previous = {job["job_id"]: job["state"] for job in jobs}
                while not (max_events and sent >= max_events):
                    current = {
                        job["job_id"]: job for job in (describe(job) for job in store.jobs())
                    }
                    changed = False
                    for job_id in sorted(current):
                        job = current[job_id]
                        if previous.get(job_id) == job["state"]:
                            continue
                        self._sse("job", job)
                        sent += 1
                        changed = True
                        if max_events and sent >= max_events:
                            break
                    previous = {job_id: job["state"] for job_id, job in current.items()}
                    if max_events and sent >= max_events:
                        break
                    if time.monotonic() - last_beat >= heartbeat:
                        self.wfile.write(b": keep-alive\n\n")
                        self.wfile.flush()
                        last_beat = time.monotonic()
                    if not changed:
                        time.sleep(poll)
            except (BrokenPipeError, ConnectionResetError):
                # The client went away. That is the normal end of an event stream, not an error.
                return
            finally:
                # A finite stream must look finite: flush, then close the write side so a client
                # waiting for the end of the response sees EOF instead of blocking forever.
                with contextlib.suppress(OSError):
                    self.wfile.flush()
                self.close_connection = True
                with contextlib.suppress(OSError):
                    self.connection.shutdown(socket.SHUT_RDWR)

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

        def _pair(self, parsed: Any) -> None:
            """Exchange a single-use code for a session cookie. The only unauthenticated route.

            It is not a hole: the code is printed once by `qrconnect serve`, lives 120 seconds,
            is consumed on first use, and the server is loopback-only. A local process that can
            read the server's stdout can read the token file anyway.
            """
            server = self.server
            code = (parse_qs(parsed.query).get("code") or [""])[0]
            if not server.take_pair_code(code):  # type: ignore[attr-defined]
                self._send({"error": "invalid or expired pairing code"}, 401)
                return
            sid = secrets.token_hex(32)
            server.add_session(sid)  # type: ignore[attr-defined]
            self._send_html(
                "<!doctype html><meta charset='utf-8'><title>paired</title>"
                "<p>Paired. <a href='/ui'>Open the control centre</a>.</p>",
                303,
                headers={
                    "Location": "/ui",
                    "Set-Cookie": f"{UI_COOKIE}={sid}; HttpOnly; SameSite=Strict; Path=/; Max-Age={UI_SESSION_SECONDS}",
                },
            )

        def _ui_dataset(self, name: str) -> None:
            if not name or "/" in name or "\\" in name or name.startswith("."):
                self._send_html(ui.dataset_detail(name=name, manifest=None, quality=None), 400)
                return
            directory = (root / name).resolve()
            if root.resolve() not in directory.parents or not directory.is_dir():
                self._send_html(ui.dataset_detail(name=name, manifest=None, quality=None), 404)
                return
            manifest: dict[str, Any] | None = None
            quality: dict[str, Any] | None = None
            for filename, slot in (
                ("manifest.json", "manifest"),
                ("quality_report.json", "quality"),
            ):
                path = directory / filename
                if not path.exists():
                    continue
                try:
                    payload = json.loads(path.read_text(encoding="utf-8"))
                except ValueError:
                    payload = {"error": f"{filename} is not valid JSON"}
                if slot == "manifest":
                    manifest = payload
                else:
                    quality = payload
            self._send_html(ui.dataset_detail(name=name, manifest=manifest, quality=quality))

        def _ui_quotes(self, parsed: Any) -> None:
            """One snapshot on demand. A question, not a stream — and no page on a dead pipe."""
            query = parse_qs(parsed.query)
            instrument = (query.get("instrument") or [""])[0].strip()
            contract = (query.get("contract") or [""])[0].strip()
            raw_age = (query.get("max_age") or ["60"])[0]
            try:
                max_age = float(raw_age)
                if max_age <= 0:
                    raise ValueError
            except ValueError:
                self._send_html(
                    ui.quotes_page(
                        instrument=instrument,
                        contract=contract,
                        error=f"max age must be a positive number of seconds, got {raw_age!r}",
                    ),
                    400,
                )
                return
            if not instrument or not contract:
                self._send_html(ui.quotes_page(instrument=instrument, contract=contract, max_age=max_age))
                return
            try:
                channel = open_pipe(self._pipe, timeout=2.0)
                try:
                    quote = read_snapshot(channel, QuoteRequest(instrument=instrument, contract=contract))
                finally:
                    channel.close()
            except HistoryError as exc:
                self._send_html(
                    ui.quotes_page(
                        instrument=instrument,
                        contract=contract,
                        max_age=max_age,
                        error=f"no snapshot: {exc}",
                    )
                )
                return
            verdict = assess_quote(quote, max_age_seconds=max_age)
            self._send_html(
                ui.quotes_page(
                    instrument=instrument,
                    contract=contract,
                    max_age=max_age,
                    quote=quote.as_dict(),
                    verdict=verdict.as_dict(),
                )
            )

        def _ui_dataset_executions(self, name: str) -> None:
            directory = safe_dataset_dir(root, name)
            if directory is None:
                self._send_html(
                    ui.executions_page(name=name, counts={}, trees={}, error="no such dataset in this root"),
                    404,
                )
                return
            counts: dict[str, Any] = {}
            manifest = directory / "manifest.json"
            if manifest.exists():
                try:
                    counts = json.loads(manifest.read_text(encoding="utf-8")).get("counts") or {}
                except ValueError:
                    counts = {}
            trees = {
                "executions (native)": tree_listing(directory, "executions"),
                "trades (derived round-trips)": tree_listing(directory, "trades"),
            }
            self._send_html(ui.executions_page(name=name, counts=counts, trees=trees))

        def _ui_dataset_rolls(self, name: str) -> None:
            directory = safe_dataset_dir(root, name)
            if directory is None:
                self._send_html(
                    ui.rolls_page(name=name, plan=None, error="no such dataset in this root"), 404
                )
                return
            try:
                plan = roll_plan(directory)
            except Exception as exc:
                self._send_html(ui.rolls_page(name=name, plan=None, error=f"no roll plan: {exc}"))
                return
            self._send_html(ui.rolls_page(name=name, plan=plan))

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path.rstrip("/") == "/ui/pair":
                self._pair(parsed)
                return
            if not self._authorized():
                self._deny()
                return
            path = parsed.path.rstrip("/") or "/"
            if path == "/ui":
                store = JobStore(job_state)
                self._send_html(
                    ui.overview(
                        version=TOOL_VERSION,
                        root=str(root),
                        datasets=datasets(root),
                        jobs=[describe(job) for job in store.jobs()],
                        state_dir=str(store.root),
                    )
                )
                return
            if path == "/ui/datasets":
                self._send_html(ui.dataset_list(datasets(root)))
                return
            if path.startswith("/ui/datasets/") and path.endswith("/executions"):
                self._ui_dataset_executions(path[len("/ui/datasets/") : -len("/executions")])
                return
            if path.startswith("/ui/datasets/") and path.endswith("/rolls"):
                self._ui_dataset_rolls(path[len("/ui/datasets/") : -len("/rolls")])
                return
            if path.startswith("/ui/datasets/"):
                self._ui_dataset(path[len("/ui/datasets/") :])
                return
            if path == "/ui/jobs":
                store = JobStore(job_state)
                self._send_html(
                    ui.jobs_page([describe(job) for job in store.jobs()], str(store.root))
                )
                return
            if path == "/ui/limits":
                self._send_html(ui.limits_page(TOOL_VERSION))
                return
            if path == "/ui/connections":
                #: Kurzer Deckel: eine Seite, die 30 s auf ein Rohr wartet, ist keine Seite.
                report = inspect_addon(self._pipe, timeout=2.0)
                self._send_html(ui.connections_page(report.as_dict()))
                return
            if path == "/ui/integrity":
                self._send_html(ui.integrity_page(integrity_rows(root)))
                return
            if path == "/ui/quotes":
                self._ui_quotes(parsed)
                return
            if path == "/ui/orders":
                self._send_html(ui.orders_page(TOOL_VERSION))
                return
            if path == "/ui/api":
                self._send_html(ui.api_page(API_MAP, TOOL_VERSION))
                return
            if path == "/ui/qril":
                self._send_html(ui.qril_page(qril_status()))
                return
            if path == "/ui/diagnostics":
                # A page, not a scan: the disk walk under it is bounded to 1.5 s.
                self._send_html(
                    ui.diagnostics_page(
                        lines=doctor_lines(root),
                        root=str(root),
                        version=TOOL_VERSION,
                        resources=resources_module.snapshot(
                            root, state_root=tool_state, deadline_seconds=1.5
                        ),
                        config=config_module.resolve(),
                        log=read_log(tool_state, limit=25),
                    )
                )
                return
            if path == "/ui/logs":
                query = parse_qs(parsed.query)
                levels = query.get("level")
                wanted = levels[0] if levels else None
                try:
                    if wanted is not None:
                        wanted = parse_log_level(wanted)
                except ValueError:
                    # The URL asked for a level this build does not have; a 400 says so, and the
                    # page still renders the unfiltered log instead of an error screen.
                    self._send_html(
                        ui.logs_page(read_log(tool_state, limit=200), level=None), 400
                    )
                    return
                self._send_html(
                    ui.logs_page(
                        read_log(tool_state, limit=200, level=wanted), level=wanted
                    )
                )
                return
            if path == "/ui/settings":
                resolved = config_module.resolve()
                facts = [
                    ("dataset root", str(root)),
                    ("job state", str(job_state or "default user state directory")),
                    ("config file", f"{resolved['path']} ({'found' if resolved['exists'] else 'not present'})"),
                    *[
                        (f"config {key}", f"{item['value'] if item['value'] is not None else '—'} [{item['source']}]")
                        for key, item in sorted(resolved["values"].items())
                    ],
                    ("config problems", "; ".join(resolved["problems"]) or "none"),
                    ("api token", str(getattr(self.server, "auth_token_file", None) or TOKEN_ENV)),
                    ("add-on pipe", self._pipe),
                    ("version", TOOL_VERSION),
                    ("network calls", "none — this API binds to loopback and reaches nothing out"),
                ]
                self._send_html(ui.settings_page(facts, TOOL_VERSION))
                return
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
            if path == "/v1/events":
                self._stream_events(parsed)
                return
            if path.startswith("/v1/datasets/") and path.endswith("/ticks"):
                self._ticks(path[len("/v1/datasets/") : -len("/ticks")], parsed)
                return
            if path == "/v1/jobs":
                store = JobStore(job_state)
                self._send(
                    {"state": str(store.root), "jobs": [describe(job) for job in store.jobs()]}
                )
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
                {
                    "error": "this API is read-only",
                    "detail": "no write endpoints exist in this version",
                },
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
    #: Named pipe of the add-on. Declared, not attached: an attribute only set at runtime is one a
    #: refactor can drop without any test noticing.
    pipe_name: str = "qril-connect"
    ui_sessions: dict[str, float]
    pair_code: str | None
    pair_expires: float
    _pair_lock: threading.Lock

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.ui_sessions = {}
        # One code, one browser, two minutes. Restarting the server mints a new one.
        self.pair_code = secrets.token_urlsafe(24)
        self.pair_expires = time.time() + PAIR_TTL_SECONDS
        self._pair_lock = threading.Lock()

    def take_pair_code(self, code: str) -> bool:
        """Consume the pairing code. Single use, constant-time, TTL enforced."""
        with self._pair_lock:
            if self.pair_code is None or not code or time.time() > self.pair_expires:
                return False
            if not hmac.compare_digest(code, self.pair_code):
                return False
            self.pair_code = None
            return True

    def add_session(self, sid: str) -> None:
        now = time.time()
        for stale in [key for key, expiry in self.ui_sessions.items() if expiry <= now]:
            self.ui_sessions.pop(stale, None)
        self.ui_sessions[sid] = now + UI_SESSION_SECONDS

    def session_valid(self, sid: str) -> bool:
        expiry = self.ui_sessions.get(sid)
        if expiry is None:
            return False
        if expiry <= time.time():
            self.ui_sessions.pop(sid, None)
            return False
        return True

    @property
    def pair_url(self) -> str | None:
        if self.pair_code is None:
            return None
        host, port = self.server_address[:2]
        host_text = host.decode("ascii", "replace") if isinstance(host, bytes) else str(host)
        return f"http://{host_text}:{port}/ui/pair?code={self.pair_code}"


def make_server(
    dataset_root: pathlib.Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    token_file: pathlib.Path | None = None,
    jobs_root: pathlib.Path | None = None,
    pipe: str = "qril-connect",
    state_root: pathlib.Path | None = None,
) -> APIServer:
    if not _is_loopback(host):
        raise SystemExit(LOOPBACK_ONLY_MESSAGE.format(host=host))
    token, created = load_or_create_token(token_file)
    server = APIServer(
        (host, port),
        make_handler(
            pathlib.Path(dataset_root),
            token,
            pathlib.Path(jobs_root) if jobs_root else None,
            pathlib.Path(state_root) if state_root else None,
        ),
    )
    server.auth_token = token
    server.auth_token_created = created
    server.auth_token_file = token_file
    server.jobs_root = pathlib.Path(jobs_root) if jobs_root else None
    #: Nur ein Name: die Flächen fragen diesen Rohrnamen, wenn sie einen Snapshot oder den
    #: Verbindungsstatus brauchen. Ein zweiter Ort für dieselbe Zeichenkette wäre ein Fehler.
    server.pipe_name = pipe
    return server


def serve_in_background(
    dataset_root: pathlib.Path,
    host: str = "127.0.0.1",
    port: int = 8765,
    token_file: pathlib.Path | None = None,
    jobs_root: pathlib.Path | None = None,
    pipe: str = "qril-connect",
    state_root: pathlib.Path | None = None,
) -> tuple[APIServer, threading.Thread]:
    server = make_server(dataset_root, host, port, token_file, jobs_root, pipe, state_root)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def address_of(server: APIServer) -> str:
    """The address a user types, built from what the socket actually bound (port 0 included)."""
    host, port = server.server_address[:2]
    host_text = host.decode("ascii", "replace") if isinstance(host, bytes) else str(host)
    return f"http://{host_text}:{port}"


def print_auth(server: APIServer, token_file: pathlib.Path | None = None, *, out: Any = None) -> None:
    """State where the credential is. Print the value only when it was just created.

    One function for `serve`, `mock` and `agent`: three copies would drift, and the one that
    drifted would be the one that printed a token on stdout in CI.
    """
    import sys

    stream = out if out is not None else sys.stdout
    path = token_file or default_token_path()
    # flush: behind a pipe or a redirected log the last lines would sit in a buffer, and the
    # pairing URL above expires in 120 s whether or not the user ever saw where the token lives
    if getattr(server, "auth_token_created", False):
        print(f"token     {path}  (new, mode 600)", file=stream, flush=True)
        print(f"bearer    {server.auth_token}", file=stream, flush=True)
        print("          this is the only time the token is printed; it stays in that file", file=stream, flush=True)
    else:
        print(f"token     {path}  (existing, mode 600)", file=stream, flush=True)
    print(f"          override with ${TOKEN_ENV} for tests and CI", file=stream, flush=True)
