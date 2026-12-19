# Test matrix — master plan §17

§17 of the plan asks for thirteen test levels, sixteen critical cases and nine release gates. This
file is the inventory: every row names either the artefact that proves it or says **open** and why.
`tests/test_docs.py::test_the_test_matrix_names_only_tests_that_exist` fails the build when a
reference in this file stops resolving, so the matrix cannot rot into a list of tests that were
renamed two releases ago.

Rules for reading it:

- A **test** means a `tests/test_*.py::test_*` name — runnable here, on Linux, without NinjaTrader.
- A **selftest** means a check in `tests/selftest/` — .NET, runnable here.
- **open** is an answer, not a gap in the document: it names what is missing and what would close it.
- Anything that needs a licensed Windows host with NinjaTrader is marked open, because on this
  machine it cannot be run — and an unrun test that is claimed as evidence is worse than none.

## §17.1 Test levels

| Level | Evidence | State |
|---|---|---|
| Unit tests | 723 tests across `tests/test_*.py` on `docs/status-2026-12-19` (720 on `main` @ `8217a1a`, 2026-12-17); `pytest -q` in CI on Linux, macOS and Windows, Python 3.10 and 3.13 | done |
| Contract tests | `tests/test_contracts.py` (13 schemas, negative mutations), `tests/test_contracts_generated.py`, `qrconnect types --check`, `node packages/sdk-typescript/scripts/check.mjs`, `check-client.mjs` | done |
| Export parity | `tests/test_verify.py` (independent reference in, findings out), `tests/test_integrity.py::test_two_exports_are_byte_identical`; against real NT8 output: **measured 2026-12-16** — MNQ 12-26 1m, trade day 2026-12-11, 1,380/1,380 rows, offset 0, PASS (`docs/audit/WP-04-LIVE-PULL-2026-12-16.md` §7) | done |
| Data integrity | `tests/test_integrity.py`, `tests/test_demo.py` (exactly three deliberate defects), `tests/test_tick.py`, `tests/test_snapshots.py`, `tests/test_rollover.py` | done |
| Import/export round-trip | `tests/test_tick.py::test_read_back_roundtrip`, `tests/test_examples.py`, `tests/test_depth.py` | done |
| API tests | `tests/test_api.py` (28 checks: token on every path, paging, SSE, no write methods), `tests/test_mcp.py`, `tests/test_ui.py` | done |
| GUI tests | the control centre is server-rendered, so its pages are asserted over HTTP in `tests/test_ui.py` (navigation, escaping, filters, 401); the rendered result is additionally inspected in a real browser (screenshots, manual) | partial — no browser automation in CI |
| Upgrade / rollback | wheel and sdist build, install into a clean venv, `qrconnect` script present, uninstall leaves nothing (CI `package` job); **upgrade from a previous release: open** — there is no previous release yet | partial |
| Security tests | `tests/test_api.py` (no token → 401 before routing, non-loopback refused), `tests/test_ui.py` (single-use pairing, HttpOnly cookie, hostile names), `tests/test_report.py` (escaping), `tests/test_logs.py` + `tests/test_diagnostics.py` (redaction), gitleaks job, `dependencies` job (pip-audit over the declared runtime deps) | done |
| Performance tests | `benchmarks/benchmark.py`, numbers and machine in `BENCHMARK.md`, memory regression held by `tests/test_sorter.py` (byte-equality, not a threshold); **no CI threshold** — a slow runner would fail an honest build | partial |
| Soak tests | **open** — no multi-hour run has been recorded; it needs the NT8 history path to be live, otherwise it soaks a synthetic loop | open |
| NT8 version compatibility | `COMPATIBILITY.md` names **8.1.8.4** (net48 build 0 errors) and **8.1.9.3** (net48 build 0 errors, live history pull + reference export 2026-12-16); **a matrix over several NT8 versions: open** — each version needs a licensed host | partial |
| SIM order end-to-end | **open** — needs a licensed Windows host, a SIM account and the operator's approval (§17.3) | open |

## §17.2 Critical cases

| Case | Evidence | State |
|---|---|---|
| NT8 closed during an export | the pipe closing before `hist.done` is a named failure, not a short dataset: `tests/test_history.py::test_closed_channel_before_done_is_a_failure_not_a_short_dataset`; a real NT8 shutdown: **open** (host) | partial |
| Agent killed during an export | `tests/test_jobs.py::test_a_killed_worker_is_interrupted_not_complete_and_resume_finishes_it`, `tests/test_export.py::test_aborted_export_is_partial_and_says_so`, `test_resume_completes_what_the_abort_left` | done |
| Network interrupted | the product has no network path: the API is loopback, and `tests/test_qril.py::test_the_commands_that_must_not_touch_the_network_do_not` proves the QRIL commands open no socket | done (not applicable) |
| Disk full | pre-flight: `tests/test_jobs.py::test_submit_refuses_insufficient_space`; during the write: `tests/test_export.py::test_a_full_disk_leaves_a_partial_manifest` (ENOSPC injected at the write, manifest says `PARTIAL`) | done |
| File changed while reading offline | the manifest records the source checksum and `qrconnect verify` refuses a dataset whose partitions no longer match (`tests/test_integrity.py::test_manifest_verifies_and_detects_tampering`); a *source* that changes between two runs produces two different dataset ids by construction | partial — the source is hashed, not re-checked mid-stream |
| Duplicate timestamps | `tests/test_depth.py::test_a_repeated_timestamp_is_counted_not_hidden`, `tests/test_tick.py::test_exact_repeat_is_a_duplicate_but_same_microsecond_is_not`, `tests/test_executions.py::test_an_exact_repeat_is_collapsed_and_counted` | done |
| DST change | `TIME_SHIFT_DST` is one of the three deliberate defects of the demo dataset and is asserted by name in `tests/test_demo.py::test_demo_with_calendar_reports_exactly_three_defects`; zone handling in `tests/test_calendars.py` | done |
| Provider returns incomplete history | `tests/test_history.py::test_truncated_stream_is_reported_not_hidden`; coverage is `UNKNOWN`, never `PASS`, without a calendar: `tests/test_demo.py::test_demo_without_calendar_is_unknown_not_pass` | done |
| Contract change inside the export period | `tests/test_continuous.py`, `tests/test_rollover.py` (double-covered days, seams, unadjusted gap), `roll_plan` in the manifest | done |
| Missing commission information | `tests/test_executions.py::test_an_unknown_commission_keeps_net_pnl_null_and_the_dataset_unknown`, `tests/test_contracts.py::test_a_commission_of_null_is_not_zero`, `tests/test_reconcile.py::test_a_commission_only_one_side_reports_leaves_the_net_figure_unsettled` | done |
| Partial fill followed by a cancellation | `tests/test_executions.py::test_two_partial_fills_make_one_closed_round_trip`, `test_an_open_position_is_reported_as_open_not_invented_as_closed` (`UNCLOSED_TRADE`) | done |
| Order confirmation lost | the gate answers `HostRefused` and writes the audit line (`tests/selftest/OrderGatewayChecks.cs`, merged to `main` in `13c8830`); reconciliation after an unclear status: **open** (ticketed in `KNOWN_LIMITATIONS.md`) | partial |
| Duplicate order request | identifier ledger + NT8 order-name check (`tests/selftest/Program.cs`, `OrderGatewayChecks.cs` — merged to `main` in `13c8830`) | done |
| Order state unclear after reconnect | the state enum keeps `unclear` as a closed value (`tests/test_contracts.py::test_order_states_are_closed_and_unclear_exists`); the reconciliation itself: **open** | partial |
| Stale quote snapshot | `tests/test_quotes.py::test_fresh_stale_and_the_boundary`, `test_a_price_newer_than_the_snapshot_is_unknown_not_fresh`; the binding calls it a snapshot, never a stream (`test_the_rendering_says_it_is_not_a_stream`) | done |
| Wrong instrument mapping | a source mixing instruments is refused rather than guessed (`tests/test_export.py::test_mixed_instruments_are_refused`); the instrument is derived from the contract when the column is absent (`tests/test_snapshots.py::test_an_instrument_is_derived_from_the_contract_when_the_column_is_absent`) | done |

## §17.3 Release gates

| Gate | State | Evidence or reason |
|---|---|---|
| No known critical security findings | closed for what was audited | `docs/audit/WP-02-EXTRACTION-AUDIT.md` (S1–S11 closed or accepted), gitleaks, pip-audit; the order path is merged to `main` but not armed (release decision open) |
| No unexplained deviations in reference tests | **closed (measured 2026-12-16)** | MNQ 12-26 1m, trade day 2026-12-11: NT8 Historical Data Manager export vs the pipe pull — reference rows 1,380, dataset rows 1,380, matched 1,380 (100.0 %), best offset 0 min, status PASS, `summary {}`; OHLCV row comparison 0 mismatches (`docs/audit/WP-04-LIVE-PULL-2026-12-16.md` §7) |
| No unprotected external order endpoints | closed | no order endpoint exists in any released build; the guard is fail-closed and `DryRun` defaults to on (merged to `main` in `13c8830`, still not armed) |
| No unauthorised data uploads | closed | nothing leaves the machine by default; the QRIL transport is unimplemented and refuses with exit 1 (`tests/test_qril.py`) |
| No export marked successful when incomplete | closed | `COMPLETE` only after the last partition, `PARTIAL` + `interrupted_by` on any exception (`tests/test_export.py`) |
| No false real-time or completeness claims | closed | `UNKNOWN` is the default verdict without a calendar; quotes are a snapshot and say so; the website build refuses a claim without evidence (`tests/test_website.py`, `qrconnect site --check`) |
| Documented NT8 compatibility | partial | `COMPATIBILITY.md` names 8.1.8.4 and 8.1.9.3 as verified; a wider matrix needs licensed hosts |
| Install and uninstall test passed | partial | clean-venv install and uninstall are in the CI `package` job; the installer-free path is the CI `executable` job plus `tests/test_agent.py` and `tests/test_launcher.py`; the PowerShell installer ran on Windows 2026-12-16 (`C:\qril\qcn-install-test`) and in a **fresh Windows profile** 2026-12-19 (`docs/TEST-MATRIX.md` §17.4b, after fixing the missing `tzdata` dependency). Still open: a fresh Windows **VM** and the signed `.exe` / SmartScreen |
| SIM order matrix passed | **open** | requires the licensed Windows host and the operator's explicit approval — no order function may be released before it |

## §17.4 Measured runs — 2026-11-26 (Windows maintenance window + gate proofs)

Three items that used to be "believed" are now measured. Each line names the command, so the next
person repeats the measurement instead of the sentence.

| What | Result | How it was measured |
|---|---|---|
| **No network call by default** (GAP §12 gate 10) | **PASS** — zero outbound connections | `scripts/gate10-no-network.sh`: every action (`demo`, `validate`, `export`, `doctor`, `calendar`, `types`) runs under `strace -f -e trace=connect,sendto,sendmsg`, kinds included; the parser rejects every target that is not loopback. The run carries a **positive control** (a connect to `1.1.1.1` must be reported) — without it "0 findings" would be indistinguishable from a blind measurement. A host-wide `ss` snapshot was tried first and is wrong: it reports other services' traffic as if it were the tool's |
| **Verified release artefacts** (GAP §12 gate 7) | wheels/sdist build, bundle complete, sums match | `python -m build --no-isolation --outdir packages/sdk-python/dist ./packages/sdk-python` → wheel 238 716 B + sdist; `qrconnect release-bundle` → **17 members** (wheel, install/uninstall `.ps1`+`.sh`, NinjaScript sources, `SHA256SUMS`, `manifest.json`); `sha256sum -c SHA256SUMS` → **16/16 OK**; fresh venv + `pip install <wheel>` → `qrconnect doctor` ok and `qrconnect validate` on the installed demo → **PASS** |
| **API documentation a stranger can follow** (GAP §12 gate 6) | **PASS** — 19 von 19 dokumentierten Pfaden antworten wie dokumentiert | `scripts/gate6-api-contract.py --base … --token-file …`: liest `/v1/openapi.json` und ruft jeden dort genannten Pfad gegen den laufenden Agenten. Maßstab ist **das Dokument selbst** — ein Status, den die Spec für diesen Pfad nennt, ist dokumentiert; ein nicht genannter ist der Befund. Schreibpfade werden mit einem Rumpf geprüft, der abgelehnt werden muss, damit die Probe nichts anlegt. Erster Lauf meldete 5 "Befunde", die alle dokumentierte 404 waren: falscher Maßstab im Prüfer, nicht in der API |
| **Documentation complete** (GAP §12 gate 8, "the quickstart was run from the wheel") | **PASS** — every documented command answers as described | `scripts/gate8-quickstart.sh <wheel>`: fresh venv, `pip install <wheel>`, then each command from `docs/QUICKSTART.md` with its **documented** exit code (`0` PASS / `2` FAIL / `3` UNKNOWN). Measured: 17 of 17 steps as documented. Two first-run "findings" were wrong expectations in the checker, not defects: `types --check` is not in the quickstart at all (it needs the schemas from the repo, and the wheel deliberately carries no second copy), and `jobs run` returns **3 (UNKNOWN)** because the dataset has no calendar — which the quickstart states one paragraph earlier |
| **net48 add-on build** | **0 errors**, both DLLs | built on the Windows host from a `tar` of the repo (`apps`, `packages`, `tests`), **without** `NinjaTraderDllDir`: `QrilConnector.Core.dll` 123 392 B, `QrilConnector.Nt8.dll` 71 168 B. The first run failed with `CS0103` (a helper in the wrong class) — that is the class of defect only a net48 build finds |

**Not measured, and why (as of 2026-11-26):** the add-on was **not** installed into NinjaTrader
then. `bin\Custom` on that host carried the internal connector under the **same assembly names**;
a copy would have replaced the feed that serves production. On 2026-12-16 the operator approved
the swap: the add-on built from this tree was installed into that host (backup kept, see the
report) and now runs next to the live channel. The SIM order matrix and the reference-parity
window therefore stay open — they need a separate NinjaTrader installation or an explicit
operator decision, not another build.

## §17.4a Measured run — 2026-12-16, first live NT8 history pull (WP-04 / gate 3)

Host `vmd210001`, NT8 8.1.9.3, add-on from `main` @ `b467fa2` (net48 0 errors, self-test green
on Windows; `QrilConnector.Core.dll` 125 952 B `AEBABE57…`, `QrilConnector.Nt8.dll` 75 776 B
`46BC136E…`), agent wheel 0.2.0.dev0 in a venv on the same host (717 Python tests pass), pipe
`\\.\pipe\qril-connect`.

| What | Result | Evidence |
|---|---|---|
| Protocol 1 pull of one trade day | **1,380 rows, hash matched, exit 0** | `qrconnect history --pipe qril-connect --instrument MNQ --contract "MNQ 12-26" --start 2026-12-11 --end 2026-12-11 --kind minute --timeframe 1m --tz America/New_York`: session window 2026-12-10 23:00 UTC .. 2026-12-11 22:00 UTC sent and echoed; claimed rows 1,380, `truncated false`, claimed/computed SHA-256 `c35dd04b505a…` equal (identical to the original full-session hash); 1,380 cached rows outside the window dropped |
| Recent day inside NT8's cached series | **1,380 rows, trimmed, exit 0** | same command with `2026-12-15`: window 2026-12-14 23:00 UTC .. 2026-12-15 22:00 UTC; 1,380 rows (1,380 cached rows outside the window dropped; before the fix 2,529 rows over three calendar days), `truncated false`, SHA-256 `40647aef28de…` equal |
| Tick pull with session window | **238 ticks, all inside, `truncated false`** | `--kind tick` via `HistoryRequest` window 2026-12-16 21:44–21:48 UTC: 238 ticks, first/last inside the window, 309,318 cached ticks outside dropped; a 2026-12-11 tick request answers NO_DATA (no tick history loaded in NT8) |
| Two runs, byte comparison | data partitions and source CSV **byte-identical** | `20261210.parquet` 10 024 B `0C535C9B…`, `20261211.parquet` 22 078 B `DE658AFB…`, source CSV 97 668 B `EF0C422C…`; `20261214.parquet` 9 407 B `8157373C…`, `20261215.parquet` 20 487 B `4D3BE486…`, source CSV 95 986 B `A3026A59…`; `manifest.json` differs only in `created_at`, request id and staging path; `quality_report.json` only in `generated_at` |
| Live quote snapshot (OB-06) | `FRESH`, age 2.4 s | `qrconnect quotes --pipe qril-connect --instrument MNQ --contract "MNQ 12-26"` — last 26026.25, bid/ask absent and named `missing` |
| PowerShell bundle install/uninstall (WP-09) | **exit 0 both ways** | `install.ps1 -Prefix C:\qril\qcn-install-test` on `vmd210001`: venv created, pyarrow 26.0.1 + qril-connect 0.2.0.dev0 installed, `qrconnect doctor` ok; `uninstall.ps1 -KeepState`: venv removed. Not a fresh VM (gate 2 stays open) |
| WPF control centre runtime (UI-02/UI-07) | **Offline, Connected en/Dark, Verbunden de/Light, Close/Reopen** | `build.ps1 -Runtime win-x64` on `vmd210001` (152 576 B exe), `qrconnect serve C:\qril\ui-qa` loopback with 2 live-pull datasets (1 380 rows each); screenshots `docs/ui/evidence/2026-12-16/`; footer/header bugs found and fixed (`de · Light`, Exportstatus visible); DPI matrix + screenreader remain open |
| Quality report | day cells `PASS` (presence), summary `UNKNOWN` | no session calendar supplied to `validate` → `CALENDAR_MISSING`, `COVERAGE_UNKNOWN`; completeness is never claimed without a calendar |
| Gate 4 reference parity (NT8 HDM export) | **PASS, 1,380/1,380 (100.0 %), offset 0** | NT8 Tools → Export → Historical Data on `vmd210001`: MNQ 12-26, 11.12.2026, Minute → headerless `20261210 230100;…` CSV (74,131 B, 1,380 rows, UTC stamps); `qrconnect verify --tz UTC` after headerless-loader fix: matched 1,380, `summary {}`, findings `[]`; row-by-row OHLCV comparison 0 mismatches |

Full record: `docs/audit/WP-04-LIVE-PULL-2026-12-16.md`.

## §17.4b Measured run — 2026-12-19, fresh Windows profile install/uninstall (gate 2, partial)

Host `vmd210001` (Windows Server 2025 Datacenter, NT8 8.1.9.3 running in the operator profile,
production feed untouched), bundle from `fix/windows-tzdata-dependency` (wheel 0.2.0, 240,530 B),
a **new local user** `qcnaccept` with its own profile (`C:\Users\qcnaccept.VMD210001`) and no prior
state. This is a clean *profile*, not a clean VM — gate 2's fresh-VM half stays open (no hypervisor
image/ISO on the host).

| What | Result | Evidence |
|---|---|---|
| First run, wheel from `main` (`8217a1a`) | **finding: `demo` fails** | `install.ps1` exit 0, `qrconnect doctor` ok — and `qrconnect demo` exit 1: `ModuleNotFoundError: No module named 'tzdata'` from `zoneinfo\_common.py`. Windows has no system IANA database; the wheel declared no `tzdata`. `doctor` reported `[ok] zoneinfo` because it only tested `find_spec("zoneinfo")` (stdlib, always true) |
| Fix | dependency + honest doctor line | `pyproject.toml`: `tzdata; sys_platform == "win32"`; `diagnostics._zoneinfo_check()` loads `America/Chicago` and reports `tzdata <version>` or `[MISSING] … install tzdata`; 3 tests added |
| Second run, rebuilt wheel | **install → doctor → demo → validate → uninstall all as documented** | pip installed pyarrow 26.0.1, tzdata 2026.6, qril-connect 0.2.0; `install.ps1` exit 0; `doctor` `[ok] zoneinfo tzdata 2026.6` exit 0; `demo` exit 0; `validate` clean 0 / with_calendar 2 / no_calendar 2; `uninstall.ps1 -KeepState` exit 0, venv removed, dataset still present; nothing added to PATH or written outside `%LOCALAPPDATA%\qril-connect` |
| Test fixture cleanup | task + user + profile registration removed | `QCN-Fresh-Accept` unregistered, `qcnaccept` removed, batch-logon right restored from `sec-before.inf`; the locked `NTUSER.DAT` shell of the profile directory needs a reboot to vanish (left in place, contains no product data) |
