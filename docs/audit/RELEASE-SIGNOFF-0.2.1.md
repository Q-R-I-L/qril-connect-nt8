# Release sign-off — 0.2.1

This is the one-page record a maintainer signs before publishing a release. It collects the
evidence; it does not repeat it. All paths are relative to the repository root.

Committed release: `b965463` (`v0.2.1`, annotated tag), 2026-12-19.

## Evidence already measured

| Gate | State at 0.2.1 | Where |
|---|---|---|
| 3 — historical export from NT8 without a CSV step | PASS (2026-12-16) | `docs/audit/WP-04-LIVE-PULL-2026-12-16.md`, `docs/TEST-MATRIX.md` §17.4a |
| 4 — reference parity | PASS, 1,380/1,380, offset 0 | same, §7 |
| 5 — trade sync standalone export | PASS | `docs/GAP-ASSESSMENT.md` OB-05 |
| 6 — API documentation a stranger can follow | PASS, 19/19 paths | `scripts/gate6-api-contract.py` (run 2026-12-19) |
| 7 — verified release artefacts | PASS: wheel, sdist, bundle 17 members, `SHA256SUMS` 16/16; tag `v0.2.1` | `docs/TEST-MATRIX.md`, `docs/releases/v0.2.1.md` |
| 8 — website live, documentation current | PASS for the site; repository still private | `docs/TEST-MATRIX.md` |
| 9 — every website claim traceable | PASS, 23 claims, build gate green | `qrconnect site --check --root .` |
| 10 — no telemetry, no network call by default | PASS (strace, positive control) | `scripts/gate10-no-network.sh` |
| 2 — install/uninstall on a fresh Windows machine | **partial**: fresh Windows profile measured 2026-12-19; fresh VM not run (no hypervisor/ISO on `vmd210001`) | `docs/TEST-MATRIX.md` §17.4b |
| 1 — security and licence review closed | **open**: S1–S11 closed except S8 (partial, order path not armed); licence sign-off is the signature below | `docs/GAP-ASSESSMENT.md` §5, §7 |
| SIM order matrix (§17.3) | **open** — order entry is not armed and no released build exposes a writable endpoint | `KNOWN_LIMITATIONS.md` |

## Findings and their disposition

- S1–S7, S9–S11: closed; see `docs/GAP-ASSESSMENT.md` §7 and
  `docs/audit/WP-02-EXTRACTION-AUDIT.md`.
- S8 (local flatten): partial. `PlanFlatten` previews and every closing order passes the guard;
  there is no trigger inside NT8 and cancels are counted, not sent. Accepted for 0.2.1 because
  the order path is not armed and no released artefact exposes it.
- `.ncd` reader: not planned; licensing unanswered in writing.
- Market-data rights: stated in `README.md` (Licence) and on the website; data is the user's
  responsibility under their provider's licence, nothing is bundled.

## Sign-off

- [ ] Licence and rights review (`docs/GAP-ASSESSMENT.md` §5) accepted by the maintainer
- [ ] Security review (`docs/GAP-ASSESSMENT.md` §7, S8 partial accepted as described) accepted
- [ ] Fresh-VM gate 2 accepted as open for this pre-release, or closed on a fresh VM
- [ ] Order path stays unarmed (no SIM release decision in this release)

Maintainer: ____________________   Date: ____________   Commit signed: `b965463` / `v0.2.1`

Notes: ______________________________________________________________________________
