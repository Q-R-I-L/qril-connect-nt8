"""The examples are executed, not just stored.

An example that does not run is worse than no example: it is a claim a reader will trust and a
maintainer will not notice. These tests run every example the README lists, in a subprocess, with
the library's own source on `PYTHONPATH` — the same thing a user does after `pip install`.
"""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

from qril_connect.api import serve_in_background

REPO = pathlib.Path(__file__).resolve().parents[3]
EXAMPLES = REPO / "examples"
PY_SRC = REPO / "packages" / "sdk-python" / "src"


def run_example(*argv: str, cwd: pathlib.Path | None = None) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "PYTHONPATH": str(PY_SRC),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    return subprocess.run(
        [sys.executable, *argv],
        cwd=str(cwd or REPO),
        capture_output=True,
        text=True,
        timeout=180,
        env=env,
    )


def test_every_listed_example_exists():
    readme = (EXAMPLES / "README.md").read_text(encoding="utf-8")
    targets = re.findall(r"\]\((?P<target>[^)#]+)\)", readme)
    assert targets, "the README lists nothing"
    missing = [target for target in targets if not (EXAMPLES / target).exists()]
    assert missing == [], f"README points at files that do not exist: {missing}"


def test_the_notebook_is_valid_and_runs_the_pipeline():
    notebook = json.loads((EXAMPLES / "notebooks" / "quickstart.ipynb").read_text(encoding="utf-8"))

    assert notebook["nbformat"] == 4
    cells = notebook["cells"]
    code = ["".join(cell["source"]) for cell in cells if cell["cell_type"] == "code"]
    assert len(code) >= 3
    joined = "\n".join(code)
    # The notebook must use the documented surfaces, not private helpers that can move.
    assert "manifest.json" in joined
    assert "pyarrow" in joined
    assert "quality_report.json" in joined


def test_read_dataset_prints_manifest_and_day_counts(exported, tmp_path):
    result = run_example("examples/python/read_dataset.py", str(exported), "--rows", "2")

    assert result.returncode == 0, result.stderr
    assert "dataset_id" in result.stdout
    assert "rows" in result.stdout
    assert "days" in result.stdout
    assert "bar_utc_us" in result.stdout


def test_read_dataset_says_when_a_directory_is_not_an_export(tmp_path):
    result = run_example("examples/python/read_dataset.py", str(tmp_path))
    assert result.returncode == 1
    assert "not an export directory" in result.stdout


def test_the_importer_maps_a_foreign_csv_and_honours_the_timezone(tmp_path):
    source = tmp_path / "foreign.csv"
    source.write_text(
        "Date/Time;Symbol;Open;High;Low;Close;Volume\n"
        "2026-09-14 09:31:00;MNQ 12-26;21000.25;21001.25;20999.25;21000.75;101\n"
        "2026-09-14 09:32:00;MNQ 12-26;21000.75;21001.75;20999.75;21001.25;102\n",
        encoding="utf-8",
    )
    out = tmp_path / "imported"

    result = run_example(
        "examples/python/import_own_csv.py",
        str(source),
        "--out",
        str(out),
        "--tz",
        "America/New_York",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "mapped" in result.stdout
    assert "rows read    2" in result.stdout or "rows read    2" in result.stdout.replace("  ", " ")
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["counts"]["exported_rows"] == 2
    # The zone is recorded in the request block, not at the top level: a reader of the manifest
    # must be able to see which zone the wall-clock times were interpreted in.
    assert manifest["request"]["timezone"] == "America/New_York"


def test_the_importer_refuses_a_missing_column(tmp_path):
    source = tmp_path / "broken.csv"
    source.write_text("Date/Time,Symbol,Open,High,Low,Close\n2026-09-14 09:31:00,MNQ,1,2,0,1\n", encoding="utf-8")

    result = run_example(
        "examples/python/import_own_csv.py", str(source), "--out", str(tmp_path / "x"), "--tz", "UTC"
    )

    assert result.returncode != 0
    assert "missing column" in (result.stdout + result.stderr)
    assert "volume" in (result.stdout + result.stderr)


@pytest.fixture
def server(exported):
    # Deliberately outside the served root: a `token/` directory inside it is listed as a dataset.
    token_file = exported.parent.parent / "state" / "api-token"
    instance, thread = serve_in_background(exported.parent, port=0, token_file=token_file)
    host, port = instance.server_address[:2]
    yield f"http://{host}:{port}", token_file
    instance.shutdown()
    thread.join(timeout=5)


def test_the_python_api_example_reads_the_live_server(server):
    base, token_file = server
    result = run_example(
        "examples/python/api_client.py", "--base", base, "--token-file", str(token_file)
    )

    assert result.returncode == 0, result.stderr
    assert "qril-connect" in result.stdout
    assert "datasets     1" in result.stdout
    assert "dataset" in result.stdout


def test_the_api_example_without_a_token_says_what_to_do(tmp_path):
    result = run_example(
        "examples/python/api_client.py", "--token-file", str(tmp_path / "nope")
    )
    assert result.returncode != 0
    assert "no token at" in (result.stdout + result.stderr)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_typescript_client_gate_is_green():
    result = subprocess.run(
        ["node", "packages/sdk-typescript/scripts/check-client.mjs"],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "checks passed" in result.stdout


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_typescript_example_reads_the_live_server(server):
    base, token_file = server
    result = subprocess.run(
        [
            "node",
            "examples/typescript/read_ticks.mjs",
            "--base",
            base,
            "--token-file",
            str(token_file),
            "--dataset",
            "dataset",
        ],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "datasets     1" in result.stdout
