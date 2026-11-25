# apps/control-center

**What lives here:** three things, and they are not alternatives to each other.

| Path | What it is | Runs on |
|---|---|---|
| `launcher.sh` / `launcher.cmd` | the installer-free path — wraps `qrconnect agent` and nothing else | macOS, Linux, Windows |
| `QRIL.Connect.DesignSystem/` | tokens, generated XAML dictionaries, component styles (`docs/ui/UI-01-DESIGN-SYSTEM.md`) | compiled anywhere, rendered on Windows |
| `QRIL.Connect.Desktop/` | the native Windows control centre (WPF, `net8.0-windows`) | Windows |

**The command the launcher wraps is `qrconnect agent`** (`qril_connect/agent.py`). It resolves the
effective configuration the way every other command does, binds the loopback port, mints one
single-use pairing URL (`/ui/pair?code=…`, 120 s, one use), opens it in the default browser, and
stops the server it started when the window closes.

| File | Platform | What it does |
|---|---|---|
| `launcher.sh` | macOS, Linux | `exec qrconnect agent "$@"` — the agent *becomes* the process, so Ctrl-C or closing the terminal stops exactly what was started |
| `launcher.cmd` | Windows | `qrconnect agent %*`, then `pause` on a non-zero exit so an error stays readable in a window that is about to close |

That is the whole launcher. It parses no arguments, knows no port and opens nothing itself: a
second place that decided any of that would eventually disagree with the CLI, and the visible
symptom would be two different ports or a dead pairing URL. `tests/test_launcher.py` fails if
either wrapper grows a command of its own.

With the packaged build, point the shortcut at `qril-connect-agent.exe` (see `apps/local-agent/`)
instead of these wrappers; a wheel installation uses them.

## Two clients, one source of truth

The pages in `qril_connect/control_center` are server-rendered Python: no installation, reachable
from any browser on the machine. The Windows app is the *same data* through the *same* loopback
API with the same bearer token — so the failure this file used to warn about ("the page says 1,283
partitions, the API says 1,284") cannot happen in either direction. The Windows app computes
nothing: it does not read dataset files, does not shell out to `qrconnect`, and does not open the
add-on pipe. What it owns is presentation and the nine states in `docs/ui/UI-00-AUDIT-IA.md` §5.1.

## Building the Windows app

```bash
# compile-check on any host, Linux included — XAML markup-compile runs too
scripts/check-control-center.sh

# publish on Windows (the only platform that can produce and run the binary)
pwsh apps/control-center/build.ps1 -Runtime win-x64
```

The app reads the agent's address and token the way the agent prints them: `QRCONNECT_URL`
(default `http://127.0.0.1:8765`), `QRCONNECT_TOKEN` or `QRCONNECT_TOKEN_FILE` (default
`%USERPROFILE%\.local\state\qril-connect\api-token`). A non-loopback address is refused — the
token must not travel over a network.

`--theme Dark|Light` and `--lang en|de` are the only switches. There is no telemetry, no
auto-update and no second HTTP client.
