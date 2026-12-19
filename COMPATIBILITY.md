# Compatibility

Everything in this file is **verified**, not assumed. If a row is not verified, it
says so. Nothing is listed as supported because it "should" work.

## Verified environment (reference installation)

| Item | Value | Verification |
|---|---|---|
| NinjaTrader 8 | **8.1.8.4** | `NinjaTrader.Core.dll` file version read on the host, 06.11.2026; `net48` add-on build 0 errors |
| NinjaTrader 8 | **8.1.9.3** | `vmd210001`, 2026-12-16: `net48` add-on build 0 errors, live history + tick pull over protocol 1 and reference comparison PASS (`docs/audit/WP-04-LIVE-PULL-2026-12-16.md`) |
| .NET Framework | 4.8 | add-on target framework; loaded by NinjaTrader |
| Windows | Windows Server, no desktop session needed for build | build + self-test run |
| Add-on target | `net48` | builds against the installed NinjaTrader assemblies |
| Core library target | `netstandard2.0` + `net48` | builds and self-tests on Linux with .NET SDK 8 |

## History actually present on the reference host

Measured 2026-11-06 on the NinjaTrader host (`vmd210001`), read-only, by counting files. This is
the shape a future ingest path has to cope with — it is **not** a claim that any of it was read:

| Folder | Files | Size | Layout |
|---|---|---|---|
| `db\minute` | 8,339 `.ncd` | 60.0 MB | `<instrument> <MM-YY>\` → one file per contract-day |
| `db\tick` | 2,142 `.ncd` | 492.5 MB | `<instrument> <MM-YY>\` → per contract-day; tick history is ~8× the size of minute history here |
| `db\day` | 148 `.ncd` | 0.3 MB |  |
| `db\cache` | 170 | 54.3 MB |  |
| `db\messages`, `db\replay`, `db\snapshot` | 0 | 0 | empty on this installation |

Instruments with minute history include `MNQ`, `MES`, `ES`, `CL`, `GC`, `MGC`, `MCL`, `MBT`, `M2K`;
tick history exists for `ES 12-26`, `MES 12-26`, `MNQ 12-26` and `MNQ 06-26` (501, 501, 501 and 46
contract-day files). No CSV export exists anywhere under `Documents\NinjaTrader 8` or `C:\qril` —
the reference window has not been used yet.

## API surface used

Only members confirmed by reflection on the installed assemblies are used. The
list lives in the header of `apps/nt8-addon/Nt8HostAdapter.cs`; a member that is
not in that list is not used, even if it "obviously" exists.

One known gap: `Account.Executions` is **not** part of the reflected surface. It is
read at runtime via reflection and the code reports when the running build does
not expose it. `Account.Executions` availability therefore varies by build and
must be checked, not assumed.

## Not verified

| Item | Status |
|---|---|
| NinjaTrader 8.0.x | untested |
| NinjaTrader 9.x | does not exist as of this writing; no claim either way |
| Windows 10 / 11 desktop | expected to work, **not** verified in this project |
| 32-bit installations | not supported |
| Mono / Wine | not supported |
| Other trading platforms | out of scope for this repository |

## What "supported" will mean at release

A version is supported when, for that version:

1. the add-on builds against its assemblies,
2. the self-test suite passes,
3. one export of minute and tick data was produced and validated end-to-end,
4. the result is recorded in the release notes with date and version.

Until then, the compatibility matrix lists the reference version only. A user on a
different build is not told "it works" — they are told "not verified".

## Data source limits (measured, not assumed)

The depth of history is a property of the provider, not of this software. On the
reference installation (one provider, one account):

| Instrument | Minute | Tick |
|---|---|---|
| NQ | 2006-01 … 2026-11 (20 years) | 2026-09-28 … 2026-11-04 |
| MNQ | 2019-05 … 2026-11 | 2026-10-06 … 2026-11-04 |
| ES | 2026-10-06 … 2026-11-06 (3 weeks) | 2026-10-06 … 2026-11-04 |

The same installation, the same account, three wildly different depths. Any
statement about "available history" must therefore be measured per instrument and
reported to the user before an export starts — and never generalised.
