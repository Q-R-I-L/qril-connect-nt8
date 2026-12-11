# Release process

A release here is a sequence of checks, not a push. Every step names the command that performs it,
and a test asserts that every command in this document exists in the CLI — a process document that
points at a command the tool does not have is worse than no document.

## 0. Preconditions

- `main` is green: lint, types, tests, coverage gate and the claims gate (see `.github/workflows/ci.yml`).
- No open finding of severity `error` in `docs/GAP-ASSESSMENT.md` that the release claims to close.
- `KNOWN_LIMITATIONS.md` is current: what a release does not do is part of the release.

## 1. Decide the version

Semantic versioning, with one local rule: a new finding code is a **minor** bump of
`RULESET_VERSION`, a changed meaning of an existing code is a **major** bump, because every report
ever produced becomes ambiguous otherwise (see `rules.py`).

## 2. Write the changelog entry

`CHANGELOG.md`, `## [Unreleased]` → the version. Each entry says what changed and, where it matters,
what it does **not** do. No entry without a test or a measured run behind it.

## 3. Prove the tree

```bash
qrconnect doctor
qrconnect demo --out /tmp/release-demo
qrconnect validate /tmp/release-demo/clean
qrconnect manifest /tmp/release-demo/clean
qrconnect site --check --root .
```

`validate` on the deliberately defective demo dataset must exit 2 — the exit code is the interface,
so a smoke test that only checks "no traceback" proves nothing.

## 4. Build the artefacts

```bash
python -m build --no-isolation --outdir dist ./packages/sdk-python
qrconnect release-bundle --out dist --wheel dist/qril_connect-<version>-py3-none-any.whl --commit <sha>
```

The bundle is reproducible: two builds from the same inputs are byte-identical, and `SHA256SUMS`
covers every member. Record the bundle's SHA-256 in the release notes; do not retype it by hand.

## 5. Verify the artefacts as a user would

```bash
sha256sum -c SHA256SUMS          # inside the extracted bundle
./install.sh /tmp/prefix         # or install.ps1 on Windows
/tmp/prefix/venv/bin/qrconnect doctor
```

An artefact that was only tested from the source tree is untested.

## 6. Tag and publish

Tag the commit, attach the wheel, the sdist and the bundle, and copy the SHA-256 sums into the
release body. The release notes list: what is new, what is still open, the compatibility line from
`COMPATIBILITY.md`, and the known limitations. No marketing claim that the claims gate would refuse.

## 7. After the release

- Announce in GitHub Discussions with the same wording as the release notes.
- Open a `## [Unreleased]` section in `CHANGELOG.md` immediately, so the next change has a home.
- Run the migration check for existing datasets: `qrconnect manifest <dataset>` on one dataset from
  the previous release.

## Rollback

Artefacts are immutable once published: a broken release is superseded, not edited. Keep the
previous bundle, its sums and its changelog entry; a user must be able to move back with the file
they already have. Datasets are never rewritten by an upgrade — `qrconnect manifest` and
`qrconnect validate` tell a user whether an older dataset still passes.

## What is deliberately not automated

- **Publishing the draft release.** A human reads it and publishes it. Notes generated from the
  commit list are a starting point, not the release text.
- **PyPI.** A public package is its own decision with its own consequences (name ownership,
  yanking, support expectations). Until it is taken, no README may say `pip install qril-connect`;
  the wheel is attached to the release instead.
- **The add-on DLL.** `apps/nt8-addon` compiles only against a licensed NinjaTrader installation.
  It is built on a licensed Windows machine by the procedure in `COMPATIBILITY.md`, and the
  release notes name the build that was verified and when.
- **Signing.** The artefacts are checksummed, not signed. A `.sig` file implies a key a reader can
  verify against; there is no such key yet.

## PyPI — prepared, not published

The `pypi` job in `.github/workflows/release.yml` is inert unless someone dispatches the workflow
with `publish_pypi: true`. It refuses any version that is not final (`X.Y.Z`) and publishes through
the environment `pypi`, so a reviewer sees the run before it happens. Three switch-ons are needed
outside this repository, in this order:

1. **Claim the name.** Create the project `qril-connect` on PyPI (or reserve it). Whoever claims a
   name owns it; a version cannot be deleted, only yanked.
2. **Register the trusted publisher.** PyPI → project → *Publishing* → add a GitHub publisher with
   owner `Q-R-I-L`, repository `qril-connect-nt8`, workflow `release.yml`, environment `pypi`. No
   API token is created or stored — the job authenticates with an OIDC token.
3. **Protect the environment.** Repository → Settings → Environments → `pypi` → required reviewer.
   Without this the job would run unattended.

Then, and only then, is `pip install qril-connect` a sentence a README may contain. Until all three
exist, the install instruction stays "from a checkout".

The same questions apply to npm (nothing is published there either) and are deliberately left open:
a JavaScript package name is as irreversible as a Python one.

## Repository settings that are not part of a release

While the repository is private on a free plan, `main` cannot be protected by the platform (HTTP
403 on the branch-protection API — a plan limit, not a misconfiguration). `scripts/protect-main.sh`
applies the rule as soon as the plan or the visibility allows it. Secret scanning and Dependabot
security updates are switched on per repository and belong in the checklist of whichever change
makes the repository public.
