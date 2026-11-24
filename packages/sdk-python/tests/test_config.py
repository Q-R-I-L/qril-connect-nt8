"""The configuration file: declared keys, checked values, and a named source for each.

A configuration is only worth having if a mistake in it is visible. These tests are therefore
mostly about refusals: an unknown key, a string where a number belongs, a relative path, a port
of one, a level this build does not have.
"""

from __future__ import annotations

import json
import pathlib

import pytest

from qril_connect import cli, config


def write_config(tmp_path: pathlib.Path, payload: object) -> pathlib.Path:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_no_file_means_defaults_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    resolved = config.resolve()

    assert resolved["exists"] is False
    assert resolved["problems"] == []
    assert resolved["values"]["log_level"] == {"value": "info", "source": "default"}
    assert resolved["values"]["api_port"]["value"] == 8765


def test_a_valid_file_is_applied_and_marked_as_such(tmp_path):
    path = write_config(
        tmp_path,
        {
            "dataset_root": str(tmp_path / "data"),
            "log_level": "warning",
            "log_keep": 3,
            "api_port": 9100,
            "addon_pipe": "qril-test",
        },
    )
    resolved = config.resolve(path=path)

    assert resolved["problems"] == []
    assert resolved["values"]["log_level"] == {"value": "warning", "source": "file"}
    assert resolved["values"]["api_port"] == {"value": 9100, "source": "file"}
    # A path is stored expanded, so two spellings of the same directory cannot disagree.
    assert resolved["values"]["dataset_root"]["value"] == str(tmp_path / "data")


def test_an_unknown_key_is_a_problem_not_a_silent_default(tmp_path):
    path = write_config(tmp_path, {"log_levels": "debug"})
    resolved = config.resolve(path=path)

    assert len(resolved["problems"]) == 1
    assert "unknown key" in resolved["problems"][0]
    assert "log_levels" in resolved["problems"][0]
    assert resolved["values"]["log_level"]["source"] == "default"


@pytest.mark.parametrize(
    "payload,needle",
    [
        ({"api_port": "8765"}, "expected an integer"),
        ({"api_port": True}, "expected an integer"),
        ({"api_port": 80}, "outside 1024..65535"),
        ({"log_keep": 0}, "outside 1..50"),
        ({"log_keep": 5.5}, "expected an integer"),
        ({"log_level": "loud"}, "not one of debug, info, warning, error"),
        ({"dataset_root": "data/relative"}, "is relative"),
        ({"state_dir": ""}, "non-empty string"),
        ({"addon_pipe": "C:\\qril\\pipe"}, "looks like a path"),
    ],
)
def test_every_invalid_value_is_refused_with_a_reason(tmp_path, payload, needle):
    path = write_config(tmp_path, payload)
    resolved = config.resolve(path=path)

    assert any(needle in problem for problem in resolved["problems"]), resolved["problems"]


def test_a_file_that_is_not_an_object_is_an_error_not_a_default(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")
    with pytest.raises(config.ConfigError):
        config.resolve(path=path)

    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(config.ConfigError):
        config.resolve(path=path)


def test_environment_beats_the_file_and_an_argument_beats_the_environment(tmp_path, monkeypatch):
    path = write_config(tmp_path, {"log_level": "error"})
    monkeypatch.setenv("QRCONNECT_LOG_LEVEL", "debug")

    from_env = config.resolve(path=path)
    assert from_env["values"]["log_level"] == {"value": "debug", "source": "environment"}

    from_argument = config.resolve(path=path, overrides={"log_level": "warning"})
    assert from_argument["values"]["log_level"] == {"value": "warning", "source": "argument"}


def test_an_invalid_environment_value_is_reported_not_swallowed(tmp_path, monkeypatch):
    monkeypatch.setenv("QRCONNECT_LOG_LEVEL", "loud")
    resolved = config.resolve(path=write_config(tmp_path, {}))

    assert any("QRCONNECT_LOG_LEVEL" in problem for problem in resolved["problems"])
    assert resolved["values"]["log_level"] == {"value": "info", "source": "default"}


def test_the_state_root_is_one_resolver(tmp_path, monkeypatch):
    monkeypatch.setenv("QRCONNECT_STATE", str(tmp_path / "explicit"))
    assert config.state_root() == tmp_path / "explicit"

    monkeypatch.delenv("QRCONNECT_STATE")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    # The queue lives one level below the state root; the root is its parent, never a sibling.
    assert config.state_root() == tmp_path / "xdg" / "qril-connect"
    assert config.default_config_path() == tmp_path / "xdg" / "qril-connect" / "config.json"


def test_render_names_every_key_and_every_problem(tmp_path):
    path = write_config(tmp_path, {"api_port": 80, "log_level": "debug"})
    lines = config.render(config.resolve(path=path))
    text = "\n".join(lines)

    for key in config.DEFAULTS:
        assert key in text
    assert "[file]" in text
    assert "outside 1024..65535" in text


def test_the_cli_exit_code_is_the_verdict(tmp_path, capsys):
    good = write_config(tmp_path, {"log_level": "debug"})
    assert cli.main(["config", "--config", str(good)]) == 0

    bad = write_config(tmp_path, {"log_level": "loud"})
    assert cli.main(["config", "--config", str(bad)]) == 1
    assert "not one of" in capsys.readouterr().out

    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    assert cli.main(["config", "--config", str(broken)]) == 1


def test_the_cli_json_form_carries_the_source(tmp_path, capsys):
    path = write_config(tmp_path, {"log_keep": 7})
    assert cli.main(["config", "--config", str(path), "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)

    assert payload["values"]["log_keep"] == {"value": 7, "source": "file"}
    assert payload["problems"] == []
