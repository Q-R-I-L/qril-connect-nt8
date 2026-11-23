"""The release bundle: an installer that stays inside the user's home and an uninstaller that cannot
eat a dataset.

These tests check the properties, not the prose: every member is checksummed, the manifest and the
checksum file agree, two builds are byte-identical, no build path leaks into the archive, and the
uninstall scripts do not remove a dataset path.
"""

from __future__ import annotations

import json
import pathlib
import zipfile

import pytest

from qril_connect import cli, releasebundle
from qril_connect.model import UsageError

REPO = pathlib.Path(__file__).resolve().parents[3]


@pytest.fixture
def bundle(tmp_path):
    wheel = tmp_path / "qril_connect-0.1.0.dev0-py3-none-any.whl"
    wheel.write_bytes(b"PK\x03\x04 not a real wheel, but bytes are all the bundler reads")
    summary = releasebundle.build(
        tmp_path / "out", repo_root=REPO, wheel=wheel, version="0.1.0.dev0", commit="deadbeef"
    )
    return summary, pathlib.Path(summary["path"])


def _members(path: pathlib.Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as archive:
        return {name.split("/", 1)[1]: archive.read(name) for name in archive.namelist() if "/" in name}


def test_the_bundle_carries_what_the_readme_promises(bundle):
    _summary, path = bundle
    names = set(_members(path))
    for required in (
        "README.txt", "install.ps1", "uninstall.ps1", "install.sh", "uninstall.sh",
        "SHA256SUMS", "manifest.json", "LICENSE", "KNOWN_LIMITATIONS.md",
        "ninjascript/IMPORT.txt", "ninjascript/AddOn.cs", "ninjascript/Nt8HostAdapter.cs",
    ):
        assert required in names, required
    assert any(name.startswith("dist/") and name.endswith(".whl") for name in names)


def test_the_checksum_file_covers_every_member_and_agrees(bundle):
    import hashlib

    _summary, path = bundle
    members = _members(path)
    lines = members["SHA256SUMS"].decode("utf-8").splitlines()
    recorded = {line.split("  ", 1)[1]: line.split("  ", 1)[0] for line in lines}
    assert set(recorded) == set(members) - {"SHA256SUMS"}
    for name, digest in recorded.items():
        assert hashlib.sha256(members[name]).hexdigest() == digest, name


def test_the_manifest_and_the_checksum_file_list_the_same_set(bundle):
    _summary, path = bundle
    members = _members(path)
    manifest = json.loads(members["manifest.json"])
    assert set(manifest["contains"]) == set(members) - {"SHA256SUMS", "manifest.json"}
    assert manifest["commit"] == "deadbeef"
    assert manifest["version"] == "0.1.0.dev0"


def test_two_builds_of_the_same_inputs_are_byte_identical(bundle, tmp_path):
    _summary, path = bundle
    wheel = tmp_path / "qril_connect-0.1.0.dev0-py3-none-any.whl"
    again = releasebundle.build(
        tmp_path / "out2", repo_root=REPO, wheel=wheel, version="0.1.0.dev0", commit="deadbeef"
    )
    assert again["sha256"] == releasebundle._sha256(path.read_bytes())


def test_zip_entry_dates_are_fixed_so_a_rebuild_is_not_a_change(bundle):
    _summary, path = bundle
    with zipfile.ZipFile(path) as archive:
        assert {info.date_time for info in archive.infolist()} == {releasebundle.ZIP_DATE}


def test_posix_scripts_are_executable_and_windows_scripts_are_not(bundle):
    _summary, path = bundle
    with zipfile.ZipFile(path) as archive:
        modes = {info.filename.split("/", 1)[1]: (info.external_attr >> 16) & 0o777 for info in archive.infolist()}
    assert modes["install.sh"] == 0o755
    assert modes["uninstall.sh"] == 0o755
    assert modes["install.ps1"] == 0o644


def test_no_build_path_leaks_into_the_bundle(bundle):
    _summary, path = bundle
    home = str(pathlib.Path.home())
    for name, payload in _members(path).items():
        if name.startswith("dist/"):
            continue  # the wheel is the artefact; its paths are its own
        text = payload.decode("utf-8", "replace")
        assert home not in text, name
        assert str(REPO) not in text, name


def test_the_uninstaller_says_out_loud_that_datasets_survive(bundle):
    _summary, path = bundle
    members = _members(path)
    for name in ("uninstall.ps1", "uninstall.sh"):
        text = members[name].decode("utf-8").lower()
        assert "dataset" in text and "not touched" in text, name
        # The state directory may be removed; a recursive delete of anything else is a red flag.
        assert "-recurse -force $state" in text or 'rm -rf "$state"' in text, name


def test_the_installer_does_not_download_by_default_without_saying_so(bundle):
    _summary, path = bundle
    members = _members(path)
    for name in ("install.ps1", "install.sh"):
        text = members[name].decode("utf-8").lower()
        assert "pypi" in text, f"{name} must say where dependencies come from"
        assert "http://" not in text and "https://" not in text, f"{name} embeds no URL"


def test_the_installer_refuses_to_report_success_without_a_console_script(bundle):
    """pip may answer "already installed" and install no `qrconnect`; the script must notice."""
    _summary, path = bundle
    members = _members(path)
    for name, exe in (("install.ps1", "Scripts\\qrconnect.exe"), ("install.sh", "bin/qrconnect")):
        text = members[name].decode("utf-8")
        assert exe in text, name
        assert "--force-reinstall" in text, name
        assert "refusing to report success" in text, name


def test_a_directory_that_is_not_the_repository_is_refused(tmp_path):
    wheel = tmp_path / "qril_connect-0.1.0.dev0-py3-none-any.whl"
    wheel.write_bytes(b"PK\x03\x04")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(UsageError) as error:
        releasebundle.build(tmp_path / "out", repo_root=empty, wheel=wheel)
    assert "repository root" in str(error.value)


def test_the_command_prints_the_artifact_and_its_hash(tmp_path, capsys):
    wheel = tmp_path / "qril_connect-0.1.0.dev0-py3-none-any.whl"
    wheel.write_bytes(b"PK\x03\x04")
    code = cli.main(
        ["release-bundle", "--out", str(tmp_path / "out"), "--root", str(REPO),
         "--wheel", str(wheel), "--version", "9.9.9", "--commit", "cafe"]
    )
    assert code == 0
    out = capsys.readouterr().out
    assert "qril-connect-9.9.9-bundle.zip" in out
    assert "sha256" in out
    assert (tmp_path / "out" / "qril-connect-9.9.9-bundle.zip").is_file()
