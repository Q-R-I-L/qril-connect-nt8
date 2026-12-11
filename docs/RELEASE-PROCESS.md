# Release process

What a release of this repository is, what is verified before it exists, and what
stays a human decision. Written against the state of `main`; if a command here
does not exist, this page is wrong and needs fixing before the tag.

## What a release is

A tag `vX.Y.Z` on `main`, plus a GitHub release whose assets are the artefacts
`.github/workflows/release.yml` built from that tag: the wheel, the sdist, and
`SHA256SUMS`. Nothing else. A release is not a deployment, and it is not a
statement that the add-on works — the add-on is not in the artefact set (see
below).

Versioning is semantic, in `packages/sdk-python/pyproject.toml`, and the
CHANGELOG entry for the version must exist before the tag. Today the package
version is `0.1.0.dev0`; the first tag is therefore `v0.1.0` with the version
bumped and the CHANGELOG section renamed from *Unreleased* to that number.

## Preconditions (all of them, not a selection)

| # | Condition | Check |
|---|---|---|
| 1 | `main` is green in CI on the commit being tagged | the `ci` workflow on that ref |
| 2 | Lint, types and tests pass locally through the pinned tools | `ruff check packages/sdk-python`, `mypy --strict`, `pytest -q --cov=qril_connect --cov-fail-under=85` in `packages/sdk-python` |
| 3 | The CLI contract still holds from a built wheel | install into a fresh venv; `demo`, `validate` (exit 0 on `clean`), `manifest`, exit 2 on `with_calendar` |
| 4 | Every schema parses and declares `$id` and `title` | the `contracts` job |
| 5 | Secret scan clean on working tree and history | the `secrets` job (gitleaks) |
| 6 | No NinjaTrader binaries, no data artefacts, no build output tracked | the `hygiene` job |
| 7 | CHANGELOG entry for the version exists and is honest about what is not included | read it against `KNOWN_LIMITATIONS.md` |
| 8 | Every README claim still has a test or a command that proves it | the "Why you can believe the report" table |

## Steps

```bash
# 1. version and changelog, on a branch, reviewed like any other change
#    pyproject.toml: version = "0.1.0"
#    CHANGELOG.md:   ## [Unreleased] -> ## [0.1.0] — YYYY-MM-DD
git checkout -b release/0.1.0 main
# ... edit, commit, open the pull request ...

# 2. merge to main after approval (rule 6: release artefacts and tags need a human)
git checkout main && git pull --ff-only

# 3. tag and push the tag — this is what triggers the release workflow
git tag -a v0.1.0 -m "QRIL Connect 0.1.0"
git push origin v0.1.0
```

The workflow runs the same gates as CI on the tagged commit, builds the wheel and
sdist in a job of its own, installs the wheel into a clean venv, exercises the
documented exit codes, writes `SHA256SUMS`, and creates a **draft** release with
those three files.

## What is deliberately not automated

- **Publishing the draft.** A human reads it and publishes. Notes generated from
  commits are a starting point, not the release text.
- **PyPI.** A public package is a separate decision with its own consequences
  (name ownership, yanking, support expectations). Until it is taken, the README
  must not tell anyone to `pip install qril-connect`.
- **The add-on DLL.** `apps/nt8-addon` builds only against a licensed NinjaTrader
  installation. It is built on a licensed Windows machine by the procedure in
  `COMPATIBILITY.md`; the release notes state which build was verified and when.
- **Signing.** The wheel and sdist are checksummed, not signed. `.att`/`.sig`
  files would imply a key that a reader can verify; there is no such key yet.

## Rollback

A release is a tag plus a page, not a state. Delete the tag and the draft, fix
the commit, re-tag. Do not move a published tag: a moved tag makes every
checksum that referenced it a lie. If a published release turns out to be wrong,
retract it on the release page and ship the next patch version.

## After the first publishable release

- Enable issues and discussions (the README currently says they arrive with the
  public release).
- Make the repository public, or accept that every link from the product page
  dead-ends at a 404.
- Turn on Dependabot security updates and the secret-scanning alerts.
- Add branch protection for `main` as soon as the plan allows it
  (`scripts/protect-main.sh`; on a private repository with a free plan the API
  refuses, which is a plan limit, not a misconfiguration).
