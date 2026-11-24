"""Entry point of the packaged agent — the "no Python on the machine" path.

Frozen with PyInstaller (`qril-connect-agent.spec` sits next to this file). Started with no
arguments — which is what double-clicking an `.exe` does — it runs `qrconnect agent`: bind the
configured loopback port, print one pairing URL, open it. A first argument that is an agent flag
(`--root`, `--port`, …) is treated the same way, so a shortcut can point at a dataset directory.

Anything else is passed through unchanged, so the same binary also answers `version`, `doctor`,
`export` and the rest of the CLI. That is deliberate: one binary to sign, one behaviour to test.

Where the code lives is `qril_connect/agent.py` and `qril_connect/cli.py` — this file is an entry
point, not an implementation.
"""

from __future__ import annotations

import sys

#: Flags that belong to `agent` rather than to a subcommand. A shortcut may carry them.
AGENT_FLAGS = ("--root", "--host", "--port", "--state", "--token-file", "--pipe", "--no-browser")


def agent_argv(argv: list[str]) -> list[str]:
    """Prepend `agent` when the invocation has no subcommand of its own.

    No arguments is a double-click; an agent flag is a shortcut that carries a root or a port.
    Everything else (`version`, `doctor`, `export`, …) stays untouched.
    """
    if not argv or argv[0] in AGENT_FLAGS:
        return ["agent", *argv]
    return argv


def main(argv: list[str] | None = None) -> int:
    from qril_connect.cli import main as cli_main

    args = list(sys.argv[1:] if argv is None else argv)
    return cli_main(agent_argv(args))


if __name__ == "__main__":
    raise SystemExit(main())
