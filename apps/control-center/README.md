# apps/control-center

**What lives here:** the launcher — two wrappers and this file. The pages are not here.

**The command it wraps is `qrconnect agent`** (`qril_connect/agent.py`). It resolves the effective
configuration the way every other command does, binds the loopback port, mints one single-use
pairing URL (`/ui/pair?code=…`, 120 s, one use), opens it in the default browser, and stops the
server it started when the window closes.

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

**What does *not* live here:** the pages. They are `qril_connect/control_center` — server-rendered
Python, in the same distribution as the API they read from. That is deliberate: a control centre
implemented a second time in another language would eventually disagree with the API about a
number, and "the page says 1,283 partitions, the API says 1,284" is the kind of disagreement that
makes an operator stop trusting both.

There is no telemetry, no auto-update and no second HTTP client here. The launcher is the smallest
thing that can be double-clicked.
