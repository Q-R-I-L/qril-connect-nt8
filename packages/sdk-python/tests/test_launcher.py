"""The installer-free path and the launcher are three files; they must agree.

Nothing here starts a server — `tests/test_agent.py` does that. These checks exist because the
artefacts that make §11 true (a frozen entry point, a spec, two shortcut wrappers) are the kind
that rot silently: a renamed binary or a wrapper that grows its own argument parsing still
"looks" finished. Each assertion names the contract, not the file's length.
"""

from __future__ import annotations

import importlib.util
import os
import pathlib

import pytest

REPO = pathlib.Path(__file__).resolve().parents[3]
FROZEN_ENTRY = REPO / "apps" / "local-agent" / "main.py"
SPEC = REPO / "apps" / "local-agent" / "qril-connect-agent.spec"
LAUNCH_SH = REPO / "apps" / "control-center" / "launcher.sh"
LAUNCH_CMD = REPO / "apps" / "control-center" / "launcher.cmd"


def _load_entry():
    spec = importlib.util.spec_from_file_location("qril_connect_agent_entry", FROZEN_ENTRY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_double_click_starts_the_agent():
    entry = _load_entry()
    assert entry.agent_argv([]) == ["agent"]
    assert entry.agent_argv(["--root", "D:/data"]) == ["agent", "--root", "D:/data"]
    assert entry.agent_argv(["--no-browser"]) == ["agent", "--no-browser"]


def test_the_same_binary_still_answers_the_cli():
    entry = _load_entry()
    assert entry.agent_argv(["version"]) == ["version"]
    assert entry.agent_argv(["doctor", "--root", "."]) == ["doctor", "--root", "."]


def test_the_spec_builds_one_executable_and_carries_the_package_data():
    text = SPEC.read_text(encoding="utf-8")
    assert 'name="qril-connect-agent"' in text.replace(" ", "")
    assert "main.py" in text
    # package data: the calendar templates and openapi.json are not code, so a plain freeze
    # would leave `qrconnect calendar` empty in the shipped binary
    assert 'collect_data_files("qril_connect")' in text
    assert "console=True" in text.replace(" ", ""), "the pairing URL needs a console to be visible"
    assert "upx=False" in text.replace(" ", ""), "a packed executable that AV flags is not simpler"


def test_the_posix_launcher_only_forwards_to_the_agent():
    assert LAUNCH_SH.exists()
    assert os.access(LAUNCH_SH, os.X_OK), "a double-click target has to be executable"
    commands = [
        line.strip()
        for line in LAUNCH_SH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    assert commands == ["exec qrconnect agent \"$@\""], commands


def test_the_windows_launcher_only_forwards_to_the_agent():
    text = LAUNCH_CMD.read_text(encoding="utf-8")
    body = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().startswith("rem") and line.strip() != "@echo off"
    ]
    assert body[0] == "qrconnect agent %*"
    # a failure has to stay on screen: the window closes on double-click, and a closing window
    # with an error nobody read is the same as no error at all
    assert "if errorlevel 1 pause" in body


@pytest.mark.parametrize("app", ["local-agent", "control-center"])
def test_both_app_readmes_stop_claiming_to_be_empty(app):
    text = (REPO / "apps" / app / "README.md").read_text(encoding="utf-8")
    assert "README only" not in text, f"apps/{app}/README.md still calls itself documentation only"
    assert "qrconnect agent" in text, f"apps/{app}/README.md does not name the command that exists"
