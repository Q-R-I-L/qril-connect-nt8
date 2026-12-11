# Content plan

Ten articles, each answering a question a NinjaTrader user actually types into a search box. The
rule for all of them: every product statement they contain must exist as a claim in
`website/claims.json` with a test or a run behind it. A topic whose evidence is missing waits.

| # | Working title | Question it answers | Product claim it may cite |
|---|---|---|---|
| 1 | Exporting NinjaTrader 8 historical data to Parquet | "How do I get NT8 bars into Python without a manual CSV step?" | `deterministic-export` |
| 2 | Tick data from NinjaTrader: last, bid, ask — and what a duplicate really is | "Why do identical timestamps not mean duplicate ticks?" | `tick-export` |
| 3 | Is my NinjaTrader history complete? Coverage, sessions and the honest answer UNKNOWN | "My export looks fine — is it complete?" | `coverage-unknown` |
| 4 | Why a market holiday is not a data gap | "Why does my validator report missing days on Christmas?" | `holiday-is-not-a-gap` |
| 5 | NinjaTrader trade history to a research dataset, without double counting | "How do I get fills out of NT8 and keep them auditable?" | `execution-dedup` |
| 6 | Reconciling a trade dataset against the broker's statement | "How do I prove the fills are the broker's fills?" | `reconcile-statement`, `reconcile-command` |
| 7 | Continuous futures without the lie of back-adjustment | "Should I back-adjust, and what breaks if I do?" | `continuous-not-adjusted`, `rollover-seam` |
| 8 | Reading NinjaTrader data in Python: a local, read-only API | "Can I query my export from a notebook?" | `api-token-every-path` |
| 9 | A local dashboard for a data pipeline that does not phone home | "Can I see my datasets without a cloud account?" | `ui-pairing-code`, `ui-self-contained` |
| 10 | Shipping a Windows-friendly Python tool: checksums, uninstall, no administrator | "How do I install this without a corporate IT ticket?" | `bundle-reproducible`, `uninstall-keeps-datasets` |

## Format

- The technical answer first, the tool second. A reader who never installs anything should still
  learn the answer.
- One reproducible example per article, run against the synthetic demo dataset (`qrconnect demo`),
  never against a licensed market dataset.
- Every number carries its measurement: machine, version, input size — the benchmark rule from
  `BENCHMARK.md`.
- No fabricated adoption figures, no testimonials, no "fastest"; the claims gate would refuse them.

## What is deliberately not written

Anything that would need a feature this release does not have: live streaming, order routing, the
`.ncd` reader, the NinjaTrader add-on. Those appear only as roadmap entries with their status —
planned — and no evidence, because a planned claim cannot carry one.
