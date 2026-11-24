# apps/control-center

**What lives here:** a launcher. Nothing else. Open question, honestly stated: this directory
currently holds only this file, and it is listed as open work in `ROADMAP.md`.

**What does *not* live here:** the pages. They are `qril_connect/control_center` — server-rendered
Python, in the same distribution as the API they read from. That is deliberate: a control centre
implemented a second time in another language would eventually disagree with the API about a
number, and "the page says 1,283 partitions, the API says 1,284" is the kind of disagreement that
makes an operator stop trusting both.

**What the launcher has to do** (and nothing more):

1. Resolve the state root and the dataset root the same way the CLI does (`qrconnect config`).
2. Start `qrconnect serve` on loopback, if it is not already running.
3. Open the single-use pairing URL (`/ui/pair?code=…`, 120 s, one use) in the default browser.
4. Keep running until the window closes, then stop the server it started.

Steps 1–3 are one call to `qril_connect.api.serve_in_background` plus `webbrowser.open`; the
reason this is an app and not a CLI flag is that an installer needs a stable target to point a
shortcut at, and a user should never have to read a port number.

There is no telemetry, no auto-update and no second HTTP client here. The launcher is the smallest
thing that can be double-clicked.
