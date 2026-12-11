"""The agent as a double-clickable process: roots resolved, one URL, port released on exit.

The properties tested here are the ones a shortcut depends on and nobody would notice breaking:
the configuration wins over the default, a busy port is reported instead of borrowed, the browser
is opened once, and after `launch` returns the port is free again (so a restart is not "address
already in use" the second time).
"""

from __future__ import annotations

import http.client
import io
import json
import os
import pathlib
import signal
import socket
import threading
import time
import urllib.parse

import pytest

from qril_connect import agent
from qril_connect.cli import build_parser, main


def _config(state: pathlib.Path, **values: object) -> pathlib.Path:
    state.mkdir(parents=True, exist_ok=True)
    path = state / "config.json"
    path.write_text(json.dumps(values), encoding="utf-8")
    return path


def test_the_argument_wins_over_the_configuration(tmp_path, monkeypatch):
    state = tmp_path / "state"
    configured = tmp_path / "configured"
    _config(state, dataset_root=str(configured), state_dir=str(state))
    monkeypatch.setenv("QRCONNECT_CONFIG", str(state / "config.json"))

    chosen = agent.plan(root=tmp_path / "explicit")

    assert chosen.dataset_root == tmp_path / "explicit"
    assert chosen.dataset_source == "argument"


def test_the_configured_root_is_used_when_no_argument_is_given(tmp_path, monkeypatch):
    state = tmp_path / "state"
    configured = tmp_path / "configured"
    _config(state, dataset_root=str(configured), state_dir=str(state), api_port=9123)
    monkeypatch.setenv("QRCONNECT_CONFIG", str(state / "config.json"))

    chosen = agent.plan()

    assert chosen.dataset_root == configured
    assert chosen.dataset_source == "file"
    assert chosen.port == 9123
    assert chosen.jobs_root == state / "jobs"


def test_state_means_the_same_thing_as_it_does_for_serve(tmp_path, monkeypatch):
    """`--state` names the job state directory in `serve` and `jobs`; `agent` must not differ."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state-home"))
    monkeypatch.delenv("QRCONNECT_CONFIG", raising=False)

    chosen = agent.plan(state=tmp_path / "queue")

    assert chosen.jobs_root == tmp_path / "queue"


def test_a_fresh_installation_gets_a_named_default_rather_than_a_refusal(tmp_path, monkeypatch):
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.delenv("QRCONNECT_CONFIG", raising=False)

    chosen = agent.plan()

    assert chosen.dataset_root == state / "qril-connect" / "datasets"
    assert "default" in chosen.dataset_source
    assert chosen.port == 8765


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _wait_for_url(out: io.StringIO, deadline: float = 10.0) -> str:
    end = time.monotonic() + deadline
    while time.monotonic() < end:
        for line in out.getvalue().splitlines():
            if line.startswith("control centre "):
                return line.split(" ", 2)[2].strip()
        time.sleep(0.02)
    raise AssertionError(f"no pairing URL was printed:\n{out.getvalue()}")


def _pair_and_read(url: str) -> tuple[int, int, str]:
    """Open the pairing URL and read /v1/health with the cookie it hands out."""
    parsed = urllib.parse.urlsplit(url)
    host, port = parsed.hostname or "127.0.0.1", parsed.port or 0
    connection = http.client.HTTPConnection(host, port, timeout=10)
    connection.request("GET", f"{parsed.path}?{parsed.query}")
    response = connection.getresponse()
    response.read()
    status = response.status
    cookie = response.getheader("Set-Cookie") or ""
    connection.close()
    connection = http.client.HTTPConnection(host, port, timeout=10)
    health_status = 0
    body = ""
    if cookie:
        connection.request("GET", "/v1/health", headers={"Cookie": cookie.split(";")[0]})
        health = connection.getresponse()
        health_status = health.status
        body = health.read().decode("utf-8", "replace")
        connection.close()
    return (status, health_status, body)


@pytest.fixture
def running(tmp_path):
    """Start the agent in a thread, hand out the state the test needs, stop it afterwards."""
    opened: list[str] = []
    out = io.StringIO()
    stop = threading.Event()
    errors: list[BaseException] = []
    exit_codes: list[int] = []
    chosen = agent.plan(root=tmp_path / "datasets", port=_free_port(), state=tmp_path / "state")

    def run() -> None:
        try:
            exit_codes.append(
                agent.launch(
                    chosen,
                    opener=lambda url: opened.append(url) or True,
                    stop=stop,
                    out=out,
                    err=io.StringIO(),
                )
            )
        except BaseException as exc:  # pragma: no cover - surfaced by the assertion below
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    url = _wait_for_url(out)
    yield chosen, out, opened, url, stop, thread, errors, exit_codes
    stop.set()
    thread.join(timeout=10)


def test_the_agent_serves_the_control_centre_and_opens_one_url(running):
    chosen, out, opened, url, _stop, thread, errors, exit_codes = running

    assert opened == [url]
    assert url.startswith(f"http://127.0.0.1:{chosen.port}/ui/pair?code=")
    assert f"dataset root  {chosen.dataset_root}  [argument]" in out.getvalue()

    pair_status, health_status, body = _pair_and_read(url)
    assert pair_status == 303, "the pairing URL must hand out the cookie"
    assert health_status == 200, body
    assert json.loads(body)["status"] in {"ok", "degraded"}

    # the URL is single use: a second visit cannot pair again
    again_status, again_health, _ = _pair_and_read(url)
    assert (again_status, again_health) == (401, 0)

    assert thread.is_alive()
    assert not errors
    assert exit_codes == []


def test_the_port_is_free_again_after_the_agent_stops(running):
    """A restart must not hit `address already in use` — the socket is closed, not just the loop."""
    chosen, _out, _opened, _url, stop, thread, errors, exit_codes = running
    stop.set()
    thread.join(timeout=10)

    assert not errors
    assert exit_codes == [agent.EXIT_OK]
    assert not thread.is_alive()
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.bind(("127.0.0.1", chosen.port))


def test_a_busy_port_is_reported_and_no_browser_opens(tmp_path):
    port = _free_port()
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", port))
    blocker.listen(1)
    opened: list[str] = []
    out, err = io.StringIO(), io.StringIO()
    chosen = agent.plan(root=tmp_path / "datasets", port=port, state=tmp_path / "state")
    try:
        code = agent.launch(chosen, opener=lambda url: opened.append(url) or True, out=out, err=err)
    finally:
        blocker.close()

    assert code == agent.EXIT_USAGE
    assert opened == []
    assert f"127.0.0.1:{port} is already in use" in err.getvalue()
    assert "--port" in err.getvalue()
    assert "control centre" not in out.getvalue()


def test_a_headless_host_keeps_the_url_and_says_so(tmp_path):
    """`webbrowser.open` returns False with no browser — that is a note, not a failure."""
    stop = threading.Event()
    out = io.StringIO()
    chosen = agent.plan(root=tmp_path / "datasets", port=_free_port(), state=tmp_path / "state")
    result: list[int] = []

    def run() -> None:
        result.append(
            agent.launch(chosen, opener=lambda _url: False, stop=stop, out=out, err=io.StringIO())
        )

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    url = _wait_for_url(out)
    stop.set()
    thread.join(timeout=10)

    assert result == [agent.EXIT_OK]
    assert "no browser could be opened here" in out.getvalue()
    assert url in out.getvalue()


def test_the_cli_exposes_the_agent_and_defaults_to_opening_the_browser():
    parser = build_parser()
    args = parser.parse_args(["agent"])
    assert args.func.__name__ == "cmd_agent"
    assert args.no_browser is False
    assert parser.parse_args(["agent", "--no-browser"]).no_browser is True


def test_the_cli_agent_command_runs_the_same_launch(monkeypatch, tmp_path):
    """`qrconnect agent` is a thin shell over `agent.plan` + `agent.launch`, nothing else."""
    seen: dict[str, object] = {}

    def fake_launch(chosen, *, open_browser=True, **_kwargs):
        seen["root"] = chosen.dataset_root
        seen["port"] = chosen.port
        seen["open"] = open_browser
        return 0

    import qril_connect.agent as agent_module

    monkeypatch.setattr(agent_module, "launch", fake_launch)
    code = main(["agent", "--root", str(tmp_path / "datasets"), "--port", "9999", "--no-browser"])

    assert code == 0
    assert seen == {"root": tmp_path / "datasets", "port": 9999, "open": False}


@pytest.mark.skipif(not hasattr(signal, "SIGTERM"), reason="POSIX signal")
def test_sigterm_stops_the_agent_cleanly_and_says_so_in_the_log(tmp_path):
    """Closing a window sends a signal, not a KeyboardInterrupt: the log must still end cleanly."""
    import subprocess
    import sys

    state = tmp_path / "state"
    state.mkdir()
    environment = dict(os.environ)
    environment.update(
        QRCONNECT_STATE=str(state),
        XDG_STATE_HOME=str(state),
        PYTHONPATH=str(pathlib.Path(__file__).resolve().parents[1] / "src"),
        PYTHONUNBUFFERED="1",
    )
    environment.pop("QRCONNECT_CONFIG", None)
    process = subprocess.Popen(  # the interpreter that runs the tests
        [
            sys.executable,
            "-m",
            "qril_connect",
            "agent",
            "--root",
            str(tmp_path / "datasets"),
            "--port",
            "0",
            "--no-browser",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=environment,
    )
    try:
        assert process.stdout is not None
        # a reader thread, not readline(): on a loaded machine the first line can take seconds, and
        # a blocking read has no deadline — the test would hang instead of failing
        lines: list[str] = []
        reader = threading.Thread(target=lambda: lines.extend(process.stdout or []), daemon=True)
        reader.start()
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if any(line.startswith("control centre ") for line in lines):
                break
            time.sleep(0.05)
        seen = "".join(lines)
        assert "control centre http://127.0.0.1:" in seen, seen
        process.terminate()
        assert process.wait(timeout=30) == agent.EXIT_OK
        reader.join(timeout=10)
        rest = "".join(lines)
    finally:
        if process.poll() is None:  # pragma: no cover - only on a hung process
            process.kill()

    log_file = state / "logs" / "agent.log"  # JSONL behind a .log name: `LOG_NAME` in logs.py
    events = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    names = [event.get("event") for event in events]
    assert "agent.started" in names, names
    assert "agent.stopped" in names, f"the log ends without a shutdown: {names} / {rest}"
