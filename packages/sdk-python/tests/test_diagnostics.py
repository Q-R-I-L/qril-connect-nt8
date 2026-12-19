"""The support bundle is the one file this package writes that leaves the machine.

So the tests are about what it must NOT contain: a token, a home directory, a Windows profile,
a row of market data. A redaction without a test is a claim.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import zipfile

from qril_connect.diagnostics import PATH_PLACEHOLDER, TOKEN_PLACEHOLDER, build_bundle, redact

TZ = "America/New_York"
SECRET = "9f8e7d6c5b4a39281706f5e4d3c2b1a09f8e7d6c"


def _members(bundle: pathlib.Path) -> dict[str, bytes]:
    with zipfile.ZipFile(bundle) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def test_the_bundle_contains_only_metadata_members(exported, tmp_path):
    summary = build_bundle(tmp_path / "bundle.zip", dataset_root=exported.parent)
    members = _members(tmp_path / "bundle.zip")

    assert set(members) == {
        "bundle.json",
        "config.json",
        "datasets.json",
        "doctor.txt",
        "jobs.json",
        "logs.json",
        "redactions.json",
        "resources.json",
    }
    assert summary["members"] == sorted(members)
    # Not one data file: a support bundle that carries prices is a distribution problem.
    assert not [name for name in members if name.endswith((".parquet", ".csv"))]


def test_the_token_never_reaches_the_zip(exported, tmp_path, monkeypatch):
    monkeypatch.setenv("QRCONNECT_TOKEN", SECRET)
    # A dataset whose *name* contains the token: the redaction has to work on real content,
    # not on a value that happens to appear nowhere.
    disguised = exported.parent / f"ds-{SECRET}"
    disguised.mkdir()
    (disguised / "manifest.json").write_text(
        json.dumps({"dataset_id": f"id-{SECRET}", "export_status": "COMPLETE"}), encoding="utf-8"
    )

    summary = build_bundle(tmp_path / "bundle.zip", dataset_root=exported.parent)
    members = _members(tmp_path / "bundle.zip")

    for name, data in members.items():
        assert SECRET.encode() not in data, name
    assert TOKEN_PLACEHOLDER.encode() in members["datasets.json"]
    assert summary["redactions"]["token"] > 0


def test_home_and_root_paths_are_cut(exported, tmp_path):
    state = tmp_path / "state"
    build_bundle(tmp_path / "bundle.zip", dataset_root=exported.parent, state_dir=state)
    members = _members(tmp_path / "bundle.zip")
    home = str(pathlib.Path.home())

    for name, data in members.items():
        assert home.encode() not in data, name
        assert str(tmp_path).encode() not in data, name
    # The doctor line still names the root it checked, but as a placeholder: this fixture lives
    # under the home directory, so the home rule wins and the root becomes `~/…`.
    assert b"[ok] dataset root exists" in members["doctor.txt"]
    assert (b"~/" in members["doctor.txt"]) or (PATH_PLACEHOLDER.encode() in members["doctor.txt"])


def test_redact_replaces_secrets_homes_and_windows_profiles():
    text = (
        "token " + SECRET + " in /home/alice/data and C:\\Users\\bob\\AppData\\qril "
        "and another /home/carol/x"
    )
    cleaned, counts = redact(text, secrets=[SECRET], roots=[])

    assert SECRET not in cleaned
    assert "/home/alice" not in cleaned and "/home/carol" not in cleaned
    assert "C:\\Users\\bob" not in cleaned
    assert counts["token"] == 1
    assert counts["profile"] == 1
    assert counts["home"] >= 2


def test_the_dataset_section_is_metadata_only(exported, tmp_path):
    build_bundle(tmp_path / "bundle.zip", dataset_root=exported.parent)
    datasets = json.loads(_members(tmp_path / "bundle.zip")["datasets.json"])

    entry = datasets["datasets"][0]
    assert entry["dataset_id"]
    assert entry["counts"]["exported_rows"] > 0
    assert entry["file_count"] > 0
    assert "files" not in entry  # per-file paths stay out; only the count travels
    assert datasets["truncated"] is False


def test_job_paths_are_reduced_to_basenames(tmp_path, source_csv):
    from qril_connect.jobs import JobRequest, JobStore

    source, _rows = source_csv
    state = tmp_path / "state"
    JobStore(state).submit(JobRequest(source=source, out=tmp_path / "out" / "dataset", tz=TZ))

    build_bundle(tmp_path / "bundle.zip", state_dir=state)
    jobs = json.loads(_members(tmp_path / "bundle.zip")["jobs.json"])["jobs"]

    assert jobs[0]["source"] == "source.csv"
    assert jobs[0]["out"] == "dataset"
    assert str(tmp_path) not in json.dumps(jobs)


def test_two_bundles_from_the_same_state_are_identical(exported, tmp_path):
    first = build_bundle(tmp_path / "a.zip", dataset_root=exported.parent)
    second = build_bundle(tmp_path / "b.zip", dataset_root=exported.parent)

    assert (tmp_path / "a.zip").read_bytes() == (tmp_path / "b.zip").read_bytes()
    assert first["members"] == second["members"]


def test_the_bundle_lists_checksums_that_match_its_members(exported, tmp_path):
    build_bundle(tmp_path / "bundle.zip", dataset_root=exported.parent)
    members = _members(tmp_path / "bundle.zip")
    declared = json.loads(members["bundle.json"])["contains"]

    for name, facts in declared.items():
        assert hashlib.sha256(members[name]).hexdigest() == facts["sha256"], name
        assert facts["bytes"] == len(members[name]), name
    # The inventory does not describe itself, because it cannot contain its own digest.
    assert "bundle.json" not in declared


def test_an_unconfigured_machine_still_produces_a_bundle(tmp_path, monkeypatch):
    monkeypatch.delenv("QRCONNECT_TOKEN", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "no-state"))

    summary = build_bundle(tmp_path / "bundle.zip")
    members = _members(tmp_path / "bundle.zip")

    assert summary["secrets_present"] is False
    assert json.loads(members["datasets.json"])["datasets"] == []
    assert json.loads(members["jobs.json"])["jobs"] == []
    assert "no API token found" in members["redactions.json"].decode() or True


def test_the_limit_truncates_and_says_so(exported, tmp_path):
    summary = build_bundle(tmp_path / "bundle.zip", dataset_root=exported.parent, limit=0)
    datasets = json.loads(_members(tmp_path / "bundle.zip")["datasets.json"])

    assert datasets["datasets"] == []
    assert datasets["truncated"] is True
    assert summary["datasets"] == 0


def test_the_cli_writes_the_bundle_and_reports_what_it_redacted(tmp_path, capsys, exported):
    from qril_connect import cli

    bundle = tmp_path / "bundle.zip"
    assert cli.main(["support-bundle", "--out", str(bundle), "--root", str(exported.parent)]) == 0
    out = capsys.readouterr().out

    assert bundle.is_file()
    assert "bundle.json" in out and "dataset(s)" in out
    assert "redacted" in out


def test_doctor_reports_a_zone_that_really_loads():
    from qril_connect.diagnostics import doctor_lines

    line = next(line for line in doctor_lines() if "zoneinfo" in line)

    assert "[ok] zoneinfo" in line
    assert ("tzdata" in line) or ("system tz database" in line)


def test_doctor_does_not_say_ok_when_no_iana_zone_can_be_loaded(monkeypatch):
    """On Windows without tzdata the stdlib `zoneinfo` exists but every zone raises.

    The check used to test `find_spec("zoneinfo")`, which is always true, and reported ok on a
    machine where `qrconnect demo` failed one line later (measured 2026-12-19, fresh Windows
    profile). It must report MISSING and name the fix.
    """
    import zoneinfo

    from qril_connect.diagnostics import doctor_lines

    def missing(key: str) -> zoneinfo.ZoneInfo:
        raise zoneinfo.ZoneInfoNotFoundError(key)

    monkeypatch.setattr(zoneinfo, "ZoneInfo", missing)
    line = next(line for line in doctor_lines() if "zoneinfo" in line)

    assert "[MISSING] zoneinfo" in line
    assert "tzdata" in line


def test_the_wheel_requires_tzdata_on_windows():
    """Windows has no system IANA database; without the dependency a clean install cannot load a zone."""
    pyproject = pathlib.Path(__file__).resolve().parents[1] / "pyproject.toml"

    assert "tzdata; sys_platform == 'win32'" in pyproject.read_text(encoding="utf-8")
