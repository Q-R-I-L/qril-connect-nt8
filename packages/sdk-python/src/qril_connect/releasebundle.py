"""The release bundle: what a user downloads, and the two scripts that are allowed to touch a machine.

A release bundle is an installer plus the artefacts it installs. The rules that make it safe:

1. **No administrator.** Everything lives under the user's own directory; nothing writes to
   `Program Files`, the registry or a system Python. An uninstaller that needs elevation is an
   uninstaller people skip.
2. **The uninstaller never deletes data.** It removes the environment it created and offers to
   remove the *state* directory (token, job queue). Datasets are the user's; the script prints the
   paths it left alone, so "clean uninstall" cannot quietly become "deleted my research".
3. **Every file is checksummed, and the checksums are inside the bundle.** `SHA256SUMS` and
   `manifest.json` list the same set; a test asserts they agree, because a bundle whose manifest
   omits a member is a bundle where that member is unverified.
4. **Reproducible.** Fixed ZIP entry dates, sorted entries, no build timestamp in the manifest:
   two bundles from the same inputs are byte-identical. The version and the commit (when the caller
   supplies one) are the only provenance, and both come from the caller rather than from `now()`.
5. **Nothing is downloaded behind the user's back.** The installer installs the wheel in the bundle;
   dependencies come from PyPI unless `--no-index` is used, and the script says so before it runs.

The NinjaScript sources are shipped as **source**, not as a compiled DLL: NinjaTrader 8 compiles
add-ons in-process from source, and a DLL built against one NT8 version is a support case waiting
to happen. `ninjascript/IMPORT.txt` says where the files go and what to expect.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import platform
import zipfile
from collections.abc import Iterable
from typing import Any

from . import __version__
from .model import SCHEMA_VERSION, TOOL_VERSION, UsageError

ZIP_DATE = (1980, 1, 1, 0, 0, 0)
KEEP_AT_ROOT = ("LICENSE", "NOTICE", "THIRD_PARTY_NOTICES.md", "KNOWN_LIMITATIONS.md", "README.md")
NINJASCRIPT_FILES = ("AddOn.cs", "Nt8HostAdapter.cs", "QrilConnector.Nt8.csproj")

README = """QRIL Connect {version} — release bundle
=========================================

What this is
------------
`qrconnect` turns a canonical CSV of bars, ticks or executions into a partitioned Parquet dataset
with a manifest and an auditable quality report, and validates a dataset against a trading-hours
calendar. It is local-first: no account, no telemetry, no network call unless you make one.

Install (Windows, PowerShell, no administrator)
-----------------------------------------------
    powershell -ExecutionPolicy Bypass -File .\\install.ps1

The script creates a virtual environment under %LOCALAPPDATA%\\qril-connect\\venv, installs the wheel
from `dist/`, and runs `qrconnect doctor` so you can see what works before you export anything.
Dependencies (pyarrow) come from PyPI. `-NoIndex` installs only from this bundle and fails loudly
instead of reaching the network.

Install (Linux/macOS)
---------------------
    ./install.sh [prefix]

Uninstall
---------
    powershell -ExecutionPolicy Bypass -File .\\uninstall.ps1        (or ./uninstall.sh)
It removes the environment and offers to remove the state directory (API token, job queue).
**Datasets are not touched** — the script prints where they are.

What this release does not do
-----------------------------
No NinjaTrader add-on is installed by this bundle: the C# sources are in `ninjascript/` for manual
import (see `ninjascript/IMPORT.txt`). No live streaming, no order entry, no `.ncd` reader. The full
list is in KNOWN_LIMITATIONS.md — read it before you plan around a feature.

Verification
------------
    qrconnect doctor
    sha256sum -c SHA256SUMS        (Linux/macOS)
    Get-FileHash -Algorithm SHA256 -Path *   (PowerShell)
"""

IMPORT_TXT = """QRIL Connect — NinjaTrader 8 add-on sources
=============================================

These are the C# sources of the NT8 side. They are shipped as source because NinjaTrader 8 compiles
add-ons in-process; a DLL built against a different NT8 build is the classic "works on my machine"
support case.

Manual import
-------------
1. Copy `AddOn.cs` and `Nt8HostAdapter.cs` into
   `Documents\\NinjaTrader 8\\bin\\Custom\\AddOns\\` (create `AddOns` if it does not exist).
2. Copy `QrilConnector.Nt8.csproj` next to them only if you build outside the NinjaScript editor.
3. Open NinjaTrader 8 → New → NinjaScript Editor → right-click → Compile.
4. The add-on appears under Tools. It is **disabled by default** and refuses to submit an order
   until an explicit policy is configured (see SECURITY.md in the repository).

What is not here
----------------
No compiled DLL, no `.ncd` reader, and no released order path (the guard and the wire exist;
`qrconnect guard show` says whether this installation would send one). The Python package in
this bundle does not need the add-on for anything it claims to do.
"""

INSTALL_PS1 = """#Requires -Version 5.1
<#
    QRIL Connect installer. Per-user, no administrator, no registry writes.
    Everything it creates lives under -Prefix (default: %LOCALAPPDATA%\\qril-connect).
#>
[CmdletBinding()]
param(
    [string]$Prefix = (Join-Path $env:LOCALAPPDATA "qril-connect"),
    [switch]$NoIndex
)
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

$wheel = Get-ChildItem -Path (Join-Path $here "dist") -Filter "qril_connect-*.whl" -ErrorAction SilentlyContinue |
    Sort-Object Name | Select-Object -First 1
if (-not $wheel) { throw "dist/ holds no qril_connect wheel - this bundle is incomplete." }

$venv = Join-Path $Prefix "venv"
if (-not (Test-Path $venv)) {
    Write-Host "creating virtual environment in $venv"
    python -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw "python -m venv failed; install Python 3.10+ first." }
}

$python = Join-Path $venv "Scripts\\python.exe"
$pipArgs = @("-m", "pip", "install", "--upgrade", "--disable-pip-version-check")
if ($NoIndex) {
    # Only what is in this bundle: no dependency resolution, no network. Fails loudly if pyarrow
    # is not already available, which is the honest outcome rather than a silent download.
    $pipArgs += @("--no-index", "--find-links", (Join-Path $here "dist"))
} else {
    Write-Host "dependencies (pyarrow) will be fetched from PyPI; pass -NoIndex to forbid that."
}
$pipArgs += $wheel.FullName
& $python @pipArgs
if ($LASTEXITCODE -ne 0) { throw "pip install failed." }

$cli = Join-Path $venv "Scripts\\qrconnect.exe"
if (-not (Test-Path $cli)) {
    # pip can decide the distribution is "already installed" (a PYTHONPATH or a reused prefix) and
    # then install no console script. The wheel in this bundle is the thing to run: force it.
    Write-Host "console script missing - reinstalling the bundled wheel without dependencies"
    & $python -m pip install --force-reinstall --no-deps --disable-pip-version-check $wheel.FullName
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $cli)) {
        throw "installation did not produce $cli - refusing to report success."
    }
}

& $cli doctor
Write-Host ""
Write-Host "installed. The CLI is at: $(Join-Path $venv 'Scripts\\qrconnect.exe')"
Write-Host "nothing was added to PATH and nothing was written outside $Prefix."
Write-Host "datasets you create are yours - the uninstaller does not touch them."
"""

UNINSTALL_PS1 = """#Requires -Version 5.1
<#
    QRIL Connect uninstaller. Removes the environment it installed and, on request, the state
    directory. Datasets are never touched: they are your data, not the product's.
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$Prefix = (Join-Path $env:LOCALAPPDATA "qril-connect"),
    [switch]$KeepState
)
$ErrorActionPreference = "Stop"
$venv = Join-Path $Prefix "venv"
$state = Join-Path $env:USERPROFILE ".local\\state\\qril-connect"

if (Test-Path $venv) {
    if ($PSCmdlet.ShouldProcess($venv, "remove the virtual environment")) {
        Remove-Item -Recurse -Force $venv
        Write-Host "removed $venv"
    }
} else {
    Write-Host "no environment at $venv - nothing to remove."
}

if (-not $KeepState -and (Test-Path $state)) {
    Write-Host ""
    Write-Host "the state directory holds the API token and the job queue: $state"
    $answer = Read-Host "remove it too? datasets are NOT affected [y/N]"
    if ($answer -match '^(y|yes)$') {
        Remove-Item -Recurse -Force $state
        Write-Host "removed $state"
    } else {
        Write-Host "kept $state"
    }
}

Write-Host ""
Write-Host "datasets were not touched. They are wherever you wrote them (--out, dataset root)."
"""

INSTALL_SH = """#!/usr/bin/env bash
# QRIL Connect installer. Per-user, no sudo, no writes outside the prefix.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
prefix="${1:-$HOME/.local/share/qril-connect}"
no_index="${QRCONNECT_NO_INDEX:-0}"
venv="$prefix/venv"

wheel="$(find "$here/dist" -maxdepth 1 -name 'qril_connect-*.whl' | sort | head -n 1)"
if [ -z "$wheel" ]; then
    echo "dist/ holds no qril_connect wheel - this bundle is incomplete." >&2
    exit 1
fi

if [ ! -x "$venv/bin/python" ]; then
    echo "creating virtual environment in $venv"
    python3 -m venv "$venv"
fi

args=(-m pip install --upgrade --disable-pip-version-check)
if [ "$no_index" = "1" ]; then
    # Only what is in this bundle: no dependency resolution, no network.
    args+=(--no-index --find-links "$here/dist")
else
    echo "dependencies (pyarrow) will be fetched from PyPI; set QRCONNECT_NO_INDEX=1 to forbid that."
fi
"$venv/bin/python" "${args[@]}" "$wheel"

if [ ! -x "$venv/bin/qrconnect" ]; then
    # pip can decide the distribution is "already installed" (a PYTHONPATH or a reused prefix) and
    # then install no console script. The wheel in this bundle is the thing to run: force it.
    echo "console script missing - reinstalling the bundled wheel without dependencies"
    "$venv/bin/python" -m pip install --force-reinstall --no-deps --disable-pip-version-check "$wheel"
fi
if [ ! -x "$venv/bin/qrconnect" ]; then
    echo "installation did not produce $venv/bin/qrconnect - refusing to report success." >&2
    exit 1
fi

"$venv/bin/qrconnect" doctor

echo
echo "installed. The CLI is at: $venv/bin/qrconnect"
echo "nothing was added to PATH and nothing was written outside $prefix."
echo "datasets you create are yours - the uninstaller does not touch them."
"""

UNINSTALL_SH = """#!/usr/bin/env bash
# QRIL Connect uninstaller. Removes the environment and, on request, the state directory.
# Datasets are never touched.
set -euo pipefail

prefix="${1:-$HOME/.local/share/qril-connect}"
venv="$prefix/venv"
state="$HOME/.local/state/qril-connect"

if [ -d "$venv" ]; then
    rm -rf "$venv"
    echo "removed $venv"
else
    echo "no environment at $venv - nothing to remove."
fi

if [ -d "$state" ]; then
    echo
    echo "the state directory holds the API token and the job queue: $state"
    printf 'remove it too? datasets are NOT affected [y/N] '
    read -r answer
    case "$answer" in
        y|Y|yes|YES) rm -rf "$state"; echo "removed $state" ;;
        *) echo "kept $state" ;;
    esac
fi

echo
echo "datasets were not touched. They are wherever you wrote them (--out, dataset root)."
"""


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _find_wheel(explicit: pathlib.Path | None, repo_root: pathlib.Path) -> pathlib.Path:
    if explicit is not None:
        path = pathlib.Path(explicit)
        if not path.is_file():
            raise UsageError(f"{path}: no such wheel")
        return path
    candidates = sorted((repo_root / "packages/sdk-python/dist").glob("qril_connect-*.whl"))
    if not candidates:
        raise UsageError(
            "no wheel given and packages/sdk-python/dist holds none; build one first: "
            "python -m build --no-isolation --outdir dist ./packages/sdk-python"
        )
    return candidates[-1]


def _members(
    *,
    version: str,
    wheel: pathlib.Path,
    sdist: pathlib.Path | None,
    repo_root: pathlib.Path,
    commit: str | None,
    python_min: str,
) -> dict[str, bytes]:
    members: dict[str, bytes] = {
        "README.txt": README.format(version=version).encode("utf-8"),
        "install.ps1": INSTALL_PS1.encode("utf-8"),
        "uninstall.ps1": UNINSTALL_PS1.encode("utf-8"),
        "install.sh": INSTALL_SH.encode("utf-8"),
        "uninstall.sh": UNINSTALL_SH.encode("utf-8"),
        "ninjascript/IMPORT.txt": IMPORT_TXT.encode("utf-8"),
        "dist/" + wheel.name: wheel.read_bytes(),
    }
    if sdist is not None:
        members["dist/" + sdist.name] = pathlib.Path(sdist).read_bytes()

    for name in KEEP_AT_ROOT:
        source = repo_root / name
        if source.is_file():
            members[name] = source.read_bytes()

    for name in NINJASCRIPT_FILES:
        source = repo_root / "apps/nt8-addon" / name
        if source.is_file():
            members["ninjascript/" + name] = source.read_bytes()

    manifest: dict[str, Any] = {
        "tool": "qril-connect",
        "bundle_format": 1,
        "version": version,
        "tool_version": TOOL_VERSION,
        "schema_version": SCHEMA_VERSION,
        "python_min": python_min,
        "commit": commit,
        "built_on": {"system": platform.system(), "machine": platform.machine()},
        "install": {
            "windows": "install.ps1 (no administrator, per-user prefix)",
            "posix": "install.sh [prefix]",
            "network": "PyPI for dependencies unless --no-index / QRCONNECT_NO_INDEX=1",
        },
        "contains": sorted(members),
        "not_included": [
            "compiled NinjaTrader add-on (net48 build is made on Windows)",
            "reference datasets (they are the user's)",
            "documentation beyond README.md and KNOWN_LIMITATIONS.md",
        ],
        "reproducible": "fixed ZIP dates, sorted entries, no build timestamp",
    }
    members["manifest.json"] = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")

    # SHA256SUMS covers every member except itself, sorted, in the `sha256sum -c` format.
    lines = [f"{_sha256(payload)}  {name}" for name, payload in sorted(members.items())]
    members["SHA256SUMS"] = ("\n".join(lines) + "\n").encode("utf-8")
    return members


def build(
    out_dir: pathlib.Path,
    *,
    repo_root: pathlib.Path | None = None,
    wheel: pathlib.Path | None = None,
    sdist: pathlib.Path | None = None,
    version: str | None = None,
    commit: str | None = None,
    python_min: str = "3.10",
) -> dict[str, Any]:
    """Write `qril-connect-<version>-bundle.zip`; return its summary (never the contents)."""
    root = pathlib.Path(repo_root) if repo_root else pathlib.Path.cwd()
    if not (root / "LICENSE").is_file() or not (root / "apps/nt8-addon").is_dir():
        raise UsageError(
            f"{root} does not look like the repository root (no LICENSE or apps/nt8-addon); "
            "pass --root"
        )
    version = version or __version__
    wheel_path = _find_wheel(wheel, root)
    members = _members(
        version=version,
        wheel=wheel_path,
        sdist=sdist,
        repo_root=root,
        commit=commit,
        python_min=python_min,
    )

    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    archive_path = out_dir / f"qril-connect-{version}-bundle.zip"
    top = f"qril-connect-{version}/"
    with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(members):
            info = zipfile.ZipInfo(top + name, date_time=ZIP_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            # Install scripts must stay executable on POSIX; the mode is part of the artefact.
            mode = 0o755 if name.endswith(".sh") else 0o644
            info.external_attr = mode << 16
            archive.writestr(info, members[name])

    return {
        "path": str(archive_path.resolve()),
        "bytes": archive_path.stat().st_size,
        "sha256": _sha256(archive_path.read_bytes()),
        "members": sorted(members),
        "version": version,
        "wheel": wheel_path.name,
        "ninjascript": sorted(name for name in members if name.startswith("ninjascript/")),
    }


def render(summary: dict[str, Any]) -> Iterable[str]:
    yield f"bundle    {summary['path']}"
    yield f"version   {summary['version']}   wheel {summary['wheel']}"
    yield f"size      {summary['bytes'] / 1024:.1f} KiB   sha256 {summary['sha256'][:16]}…"
    yield f"members   {len(summary['members'])}"
    yield f"ninjascript {', '.join(name.rsplit('/', 1)[-1] for name in summary['ninjascript']) or 'none'}"


__all__ = ["build", "render"]
