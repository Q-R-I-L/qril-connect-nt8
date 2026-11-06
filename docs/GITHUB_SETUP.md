# GitHub connection setup — QRIL Connect for NinjaTrader 8

Status: prepared; connection verified, first push pending
Stand: 2026-11-06

## 1. Namespace

| Target | Result (checked 2026-11-06) |
|---|---|
| `qril-code` | **user account**, not an organisation |
| `qril-code/qril-connect-nt8` | user-owned repository |

A user-owned repository cannot use team permissions or organisation-level
rulesets. Acceptable for this project; access management simply stays manual.

## 2. Key material

| Item | Value |
|---|---|
| Type | ED25519, no passphrase (unattended deploy key) |
| Private key | stays on the authorised development machine, mode 600, never in this repo |
| Fingerprint | `SHA256:UWq6t15kB9oqH71bB8s1kTAC1cxD7SAH9rI6nrY/Jhw` |

Public key — the only part that is ever shared:

```
ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIBNAL98yc8toE/Ka05nqZW91XgDwbMyRZR5ypxAvMA8h qril-connect-nt8 deploy key (dev, 2026-11-06)
```

## 3. SSH host alias

`~/.ssh/config`:

```
Host gh-qril-connect
    HostName github.com
    User git
    IdentityFile ~/.ssh/<deploy-key>
    IdentitiesOnly yes
    ForwardAgent no
```

`IdentitiesOnly yes` binds the alias to exactly one identity: no other key is
ever offered to this host.

## 4. Remote

```
git remote add origin git@gh-qril-connect:qril-code/qril-connect-nt8.git
```

## 5. Deploy key on GitHub (repository admin)

Settings → **Deploy keys → Add deploy key**

- **Allow write access: required** — without it the key is read-only and no push works

A deploy key is scoped to exactly one repository and grants no settings access.

## 6. Verification

```bash
ssh -T git@gh-qril-connect
# → "Hi <owner>/qril-connect-nt8! You've successfully authenticated, but GitHub
#    does not provide shell access."
git ls-remote origin
# → no output on an empty repository, exit code 0
```

An authenticated deploy key is greeted with **owner/repo**, not with the account
name. That greeting is the proof that the key is bound to this repository.

## 7. Branch protection: what is actually available

Per GitHub's plan matrix, protected branches exist

- in **public** repositories on GitHub Free, and
- in public **and private** repositories on GitHub Pro, Team and Enterprise.

A **private** repository on a free personal account therefore refuses branch
protection and rulesets (HTTP 403, "Upgrade to GitHub Pro or make this repository
public"). Consequence for this project:

- While the repo is private on Free, `main` cannot be enforced by the platform.
  The pull-request workflow is then a **convention**, not a gate: anyone with
  write access can push to `main` directly.
- Enforcement needs one of: GitHub Pro, an organisation plan, or a public repo.
- Until then the project defends itself with the pull request template, a written
  review discipline, and the rule that nothing reaches `main` unreviewed.

`scripts/protect-main.sh` applies the rule via the API as soon as one of those
conditions holds. It needs a personal access token with admin rights on the
repository — a deploy key can never change settings.

Nothing in this setup enables GitHub Actions, Pages, packages, or any paid or
automatic publication.
