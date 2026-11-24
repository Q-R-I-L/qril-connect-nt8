"""The agent as something a user can double-click, not only a command.

`qrconnect serve` is the service: the dataset root is an argument, and the output is a wall of
endpoints meant for a shell. `qrconnect agent` is the same process with the parts a shortcut
needs — the roots come from the effective configuration (the same resolver every other command
uses), one single-use pairing URL is printed and handed to the default browser, and whatever this
function started is shut down when it returns.

Three things are deliberate and tested:

* **No second server and no second HTTP client.** This module calls `api.serve_in_background`,
  and the pages are `control_center.ui`. A launcher that reimplemented either would eventually
  disagree with the API about a number.
* **A busy port is reported, never reused.** Another process's pairing code expired with that
  process, so a URL borrowed from it is a dead page that looks alive. The user gets the port and
  the two options (`--port`, or stop the other process) and exit code 1.
* **The browser is opened at most once, and a machine without one keeps the URL.** A headless
  host is not an error: the URL stays in the output, and the note says it expires in 120 s.
"""

from __future__ import annotations

import errno
import pathlib
import signal
import sys
import threading
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TextIO

from . import __version__
from . import config as config_module
from .api import address_of, print_auth, serve_in_background
from .logs import EventLog, open_log

EXIT_OK = 0
EXIT_USAGE = 1

#: Where datasets live when the configuration names nothing: below the state root, next to
#: `logs/` and `jobs/`. Not a guess about the user's data — a place the control centre can show
#: and say it is empty, instead of refusing to start on a fresh installation.
DEFAULT_DATASET_DIR = "datasets"


@dataclass(frozen=True)
class Plan:
    """Everything the agent needs, and where each value came from."""

    dataset_root: pathlib.Path
    dataset_source: str
    state_root: pathlib.Path | None
    jobs_root: pathlib.Path | None
    host: str
    port: int
    pipe: str
    token_file: pathlib.Path | None


def plan(
    *,
    root: str | pathlib.Path | None = None,
    host: str = "127.0.0.1",
    port: int | None = None,
    state: str | pathlib.Path | None = None,
    token_file: str | pathlib.Path | None = None,
    pipe: str | None = None,
) -> Plan:
    """Resolve the effective configuration into a plan, with the source of the dataset root.

    Order, as everywhere else in the tool: argument > environment > file > default. The fallback
    is named (`default below the state root`) rather than presented as a configured value.
    """
    values = config_module.resolve()["values"]
    configured_state = values["state_dir"]["value"]
    # `--state` names the job state directory, exactly as it does for `serve` and `jobs`; the
    # state ROOT (`logs/`, `config.json`, the token) comes from `state_dir` in the configuration.
    # Two meanings for one flag name would be the kind of inconsistency nobody reads a help text for.
    state_root: pathlib.Path | None = (
        pathlib.Path(str(configured_state)) if configured_state else config_module.state_root()
    )

    if root is not None:
        dataset_root, dataset_source = pathlib.Path(root), "argument"
    elif values["dataset_root"]["value"]:
        dataset_root = pathlib.Path(str(values["dataset_root"]["value"]))
        dataset_source = values["dataset_root"]["source"]
    elif state_root is not None:
        dataset_root, dataset_source = state_root / DEFAULT_DATASET_DIR, "default below the state root"
    else:  # pragma: no cover - config.state_root() always answers
        dataset_root, dataset_source = pathlib.Path(DEFAULT_DATASET_DIR), "default"

    chosen_port = port if port is not None else int(values["api_port"]["value"])
    return Plan(
        dataset_root=dataset_root,
        dataset_source=dataset_source,
        state_root=state_root,
        jobs_root=(
            pathlib.Path(state)
            if state is not None
            else (state_root / "jobs" if state_root is not None else None)
        ),
        host=host,
        port=chosen_port,
        pipe=pipe or str(values["addon_pipe"]["value"]),
        token_file=pathlib.Path(token_file) if token_file is not None else None,
    )


def _log(root: pathlib.Path) -> EventLog:
    """Best effort: a log line that cannot be written must never fail the start."""
    try:
        return open_log(roots=[root])
    except Exception:  # the log is not the product
        return EventLog(level="error")


def launch(
    chosen: Plan,
    *,
    open_browser: bool = True,
    opener: Callable[[str], bool] = webbrowser.open,
    stop: threading.Event | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """Start the agent, open the control centre, and stop it again on the way out.

    `stop` exists for tests and for an embedding window: without it the call blocks until
    Ctrl-C. Returns 0 when the agent ran and was shut down, 1 when the port could not be bound.
    """
    stdout = out or sys.stdout
    stderr = err or sys.stderr

    try:
        server, thread = serve_in_background(
            chosen.dataset_root,
            chosen.host,
            chosen.port,
            chosen.token_file,
            chosen.jobs_root,
            chosen.pipe,
            state_root=chosen.state_root,
        )
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            print(f"error: {chosen.host}:{chosen.port} is already in use.", file=stderr, flush=True)
            print(
                "       Another process holds that port. Its pairing code expired with it, so a URL "
                "borrowed from it would be a dead page — pass --port, or stop that process first.",
                file=stderr,
                flush=True,
            )
            return EXIT_USAGE
        print(f"error: cannot listen on {chosen.host}:{chosen.port}: {exc}", file=stderr, flush=True)
        return EXIT_USAGE

    address = address_of(server)
    log = _log(chosen.dataset_root)
    log.info(
        "agent.started",
        "agent listening",
        address=address,
        root=chosen.dataset_root.name,
        pipe=chosen.pipe,
    )
    # Ctrl-C and a closing console both end this process without an exception the code could
    # catch: SIGINT raises KeyboardInterrupt, SIGTERM does not raise anything at all. Both become
    # one `stop` event, installed BEFORE the first line is printed — a signal that arrives between
    # printing the URL and starting to wait used to kill the process with the default action, which
    # is exactly the window a user closing the window hits.
    stopper = stop if stop is not None else threading.Event()
    restore: list[tuple[signal.Signals, Any]] = []
    if stop is None and threading.current_thread() is threading.main_thread():
        for signal_number in (signal.Signals.SIGINT, signal.Signals.SIGTERM):
            previous = signal.getsignal(signal_number)
            signal.signal(signal_number, lambda *_: stopper.set())
            restore.append((signal_number, previous))
    try:
        print(
            f"qril-connect {__version__}  agent on {address}  (read-only, loopback, bearer token required)",
            file=stdout,
            flush=True,
        )
        print(f"dataset root  {chosen.dataset_root}  [{chosen.dataset_source}]", file=stdout, flush=True)

        url = server.pair_url
        if url:
            print(f"control centre {url}", file=stdout, flush=True)
            print(
                "               single use, valid for 120 s; the page then uses a cookie",
                file=stdout,
                flush=True,
            )
            if open_browser:
                opened = False
                try:
                    opened = bool(opener(url))
                except Exception:  # a broken browser is not a broken agent
                    opened = False
                if not opened:
                    print(
                        "note: no browser could be opened here — open the URL above within 120 s",
                        file=stdout,
                        flush=True,
                    )
        print_auth(server, chosen.token_file, out=stdout)

        while not stopper.wait(0.1):
            if not thread.is_alive():  # the server died on its own; do not wait for it
                break
    finally:
        for signal_number, previous in restore:
            signal.signal(signal_number, previous)
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        log.info("agent.stopped", "agent stopped", address=address)
    return EXIT_OK
