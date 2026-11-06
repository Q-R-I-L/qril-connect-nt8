# Compatibility

Everything in this file is **verified**, not assumed. If a row is not verified, it
says so. Nothing is listed as supported because it "should" work.

## Verified environment (reference installation)

| Item | Value | Verification |
|---|---|---|
| NinjaTrader 8 | **8.1.8.4** | `NinjaTrader.Core.dll` file version read on the host, 06.11.2026 |
| .NET Framework | 4.8 | add-on target framework; loaded by NinjaTrader |
| Windows | Windows Server, no desktop session needed for build | build + self-test run |
| Add-on target | `net48` | builds against the installed NinjaTrader assemblies |
| Core library target | `netstandard2.0` + `net48` | builds and self-tests on Linux with .NET SDK 8 |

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
