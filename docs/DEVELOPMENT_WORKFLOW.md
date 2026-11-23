# Development workflow

Status: in force since 2026-11-06. Applies to every change in this repository, including changes made
by maintainers with AI-assisted tooling. It exists so that development can be autonomous where that is
safe, and gated where a mistake is expensive.

## The rules

| # | Rule |
|---|---|
| 1 | Development happens on feature branches. |
| 2 | Tests, security scans and quality checks are run by whoever makes the change, before review. |
| 3 | Related changes are bundled into one pull request, not spread over several. |
| 4 | Ordinary development work needs no individual approval. |
| 5 | A finished pull request is prepared with a short summary and the test results. |
| 6 | **Order execution, security architecture, licences and public APIs need explicit approval before merge.** |
| 7 | **Nothing else reaches `main` without approval either** — an automated merge path for low-risk changes will be evaluated later, not assumed now. |
| 8 | **Public releases and production deployments always need explicit approval.** |
| 9 | **No force push to `main`.** |
| 10 | **Live order tests always need explicit approval**, without exception. |

## What "approval" means here

An approval is a statement from the maintainer that a specific commit may be merged. It is not implied
by an earlier approval of a related change, and not transferred by a rebase. If the diff grows after
approval, the approval is stale.

## The approval matrix

| Change touches | Approval before merge |
|---|---|
| documentation, comments, formatting | no |
| tests, fixtures, CI steps that cannot weaken a gate | no |
| data schemas in `packages/data-contracts/` | **yes** — a schema change makes stored datasets unreadable |
| security-relevant code: authentication, permissions, binding, secret handling, audit trail | **yes** |
| anything that can submit, modify or cancel an order | **yes** |
| licence, `NOTICE`, `THIRD_PARTY_NOTICES`, provenance | **yes** |
| public API surface: HTTP routes, CLI flags, exit codes, package exports | **yes** |
| release artefacts, tags, publications, deployments | **yes** |
| any test that talks to a live or funded account | **yes** |

When in doubt, treat the change as the stricter row. "It is only a small change" is not an argument:
the small changes are exactly the ones that slip through unnoticed.

## Branches and pull requests

- Branch from `main`, keep the branch narrow, rebase rather than merge from `main`.
- One pull request, one reason. A pull request that fixes a bug and reformats a file gets split.
- The pull request body carries: what changed, why, what was verified (commands and their output),
  what is deliberately not included, and which approval rows the change touches.
- A gate is only "passed" if its evidence is in the pull request or in CI. "Tested locally" without a
  command and its output is not evidence.

## Gates that are not negotiable

1. No known critical security finding.
2. No unexplained data deviation in reference tests; classified deviations are documented.
3. No export marked successful while incomplete.
4. No claim of completeness or real-time behaviour without proof.
5. No public listening socket by default.
6. No order submission reachable from a default installation.
7. Installation and removal verified for any artefact we ask a user to install.

## Why rule 7 exists

Branch protection on a private repository cannot be relied on as the only control, and an automated
merge path is a security boundary: it decides which changes skip a human. Until that boundary is
written down, tested and reviewed, every merge goes through the maintainer. Speed is not a reason to
weaken it — a data-quality product whose repository history cannot be trusted has nothing to sell.
