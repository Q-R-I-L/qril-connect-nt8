# PROVENANCE — origin of every file in this repository

Purpose: before any public release, each file must have an answer to three
questions: **who wrote it, from what, under which rights.** This file is that
answer. It is updated whenever code enters the repository.

## 1. Rights chain

The code in this repository was written for QRIL by its maintainers with
AI-assisted development tooling (Hermes Agent). No third-party source files were
imported. Where an external project influenced a design decision, that influence
is recorded in §3 — a pattern is not a copy, and the distinction is documented
rather than assumed.

Rights holder: QRIL. Licence granted to the public: Apache-2.0 (see `LICENSE`),
effective with the first public release.

## 2. Files

| Path | Origin | Status |
|---|---|---|
| `README.md`, `NOTICE`, `AUTHORS`, `PROVENANCE.md`, `LICENSE` | written for this project | original |
| `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, `SUPPORT.md`, `CHANGELOG.md`, `ROADMAP.md`, `ARCHITECTURE.md`, `COMPATIBILITY.md`, `THIRD_PARTY_NOTICES.md` | written for this project | original |
| `.github/**`, `.gitignore`, `.gitattributes`, `.editorconfig`, `.gitleaks.toml` | written for this project | original |
| `docs/GITHUB_SETUP.md` | written for this project | original |
| `scripts/protect-main.sh` | written for this project | original |

Code files (WP-02) are listed in `docs/audit/WP-02-EXTRACTION-AUDIT.md` with the
same three answers per file.

## 3. External influence, checked

| Source | Licence | How it influenced us | Copy? |
|---|---|---|---|
| `hunter547/ninjatrader-bridge` | **none declared** (all rights reserved) | The OCO bracket pattern: submit entry, stop and target as three orders sharing one OCO id, so the position is never unprotected between fill and protective orders. The upstream example was read; our implementation was written independently. | **No.** Measured 06.11.2026: 0 shared 5-line sequences between `NinjaTraderBridge.cs` (3.654 lines) and our adapter (1.786 non-empty lines). 22 identical single lines, all of them NT8-mandated event signatures (`OnOrderUpdate(object, OrderEventArgs)`) or language boilerplate (`try`, `catch (Exception ex)`, `return true;`). OCO naming differs (`NTB_OCO_<guid>` vs `oco_<client_order_id>`). |
| NinjaTrader 8 API documentation and reflection dump of the installed assembles | proprietary, documented for use | API surface: `BarsRequest`, `Account.CreateOrder/Submit/Cancel/Change`, `Instrument.MarketDataUpdate`. Signatures were read from the installed assemblies, never guessed. | No source code taken. |
| .NET / System.Text.Json | MIT | library use | No. |

Rule for the future: a file may only be added if this table can name its origin.
"I found it somewhere" is not an origin.

## 4. What must never enter this repository

- NinjaTrader assemblies or decompiled NinjaTrader source
- Licensed market data or exports produced from it
- Credentials, tokens, account numbers, host names, internal infrastructure
- Code from a project without a compatible licence — including "just a snippet"

## 5. Pre-publication checks

Repeated immediately before the first public release, with output attached to the
release notes:

1. `git log -p` scanned for secrets and internal identifiers.
2. Dependency licences re-read, `THIRD_PARTY_NOTICES.md` re-checked.
3. `grep` for internal host names, paths, URLs.
4. Confirmation that no NT8 binary is tracked (`git ls-files | grep -i ninjatrader`).
