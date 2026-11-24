# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller recipe for one executable agent (the installer-free path of §11).

Build, from this directory:

    pyinstaller --clean --noconfirm qril-connect-agent.spec

The result is `dist/qril-connect-agent` (`dist/qril-connect-agent.exe` on Windows). It carries
Python, pyarrow and the package data (`templates/calendars/*.json`, `openapi.json`) — so the
target machine needs neither Python nor .NET for the agent. The NinjaTrader add-on stays a
separate `.dll`; it has to run inside NinjaTrader.

Two deliberate choices:

* `console=True`: the pairing URL is printed, and a URL the user cannot see is a URL that expires
  unseen. A windowed build would have to invent a dialog.
* `upx=False`: a compressed executable that antivirus products flag is not an easier install.
"""

from PyInstaller.utils.hooks import collect_data_files

datas = collect_data_files("qril_connect")

analysis = Analysis(  # noqa: F821 - PyInstaller injects these names
    ["main.py"],
    pathex=["../../packages/sdk-python/src"],
    binaries=[],
    datas=datas,
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "unittest", "pytest", "mypy", "ruff"],
    noarchive=False,
)
pyz = PYZ(analysis.pure)  # noqa: F821

exe = EXE(  # noqa: F821
    pyz,
    analysis.scripts,
    analysis.binaries,
    analysis.datas,
    [],
    name="qril-connect-agent",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
