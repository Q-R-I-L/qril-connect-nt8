#!/usr/bin/env bash
# Setzt die Branch-Protection für `main`.
#
# Warum ein PAT und kein Deploy Key: Branch-Protection ist eine Settings-Operation
# über die REST-API. Ein Deploy Key authentifiziert nur Git-Transport, er kann
# keine Repository-Einstellungen ändern.
#
# Nutzung:
#   GITHUB_TOKEN=<dein-PAT> ./scripts/protect-main.sh
#
# ACHTUNG: Ein privates Repository auf einem kostenlosen Benutzerkonto lehnt
# Branch-Protection ab (HTTP 403, "Upgrade to GitHub Pro or make this repository
# public"). Das Skript sagt das dann auch so — es ist keine Fehlkonfiguration.
#
# Der Token wird nur an api.github.com gesendet, nie geloggt, nie in eine Datei
# geschrieben. Nach dem Lauf widerrufen, wenn er nicht weiter gebraucht wird.

set -euo pipefail

OWNER="${OWNER:-qril-code}"
REPO="${REPO:-qril-connect-nt8}"
BRANCH="${BRANCH:-main}"

if [ -z "${GITHUB_TOKEN:-}" ]; then
  echo "FEHLER: GITHUB_TOKEN fehlt (PAT mit 'repo'-Scope und Admin-Recht am Repo)." >&2
  echo "Der Token wird als Umgebungsvariable übergeben, nicht als Argument." >&2
  exit 2
fi

echo "Setze Schutz für ${OWNER}/${REPO}:${BRANCH} …"

read -r -d '' PAYLOAD <<'JSON' || true
{
  "required_status_checks": null,
  "enforce_admins": true,
  "required_pull_request_reviews": {
    "dismiss_stale_reviews": true,
    "require_code_owner_reviews": false,
    "required_approving_review_count": 0
  },
  "restrictions": null,
  "allow_force_pushes": false,
  "allow_deletions": false,
  "required_conversation_resolution": true
}
JSON

antwort="$(curl -sS -w '\n%{http_code}' -X PUT \
  -H "Authorization: Bearer ${GITHUB_TOKEN}" \
  -H "Accept: application/vnd.github+json" \
  -H "X-GitHub-Api-Version: 2022-11-28" \
  "https://api.github.com/repos/${OWNER}/${REPO}/branches/${BRANCH}/protection" \
  -d "${PAYLOAD}")"

code="$(printf '%s' "${antwort}" | tail -n1)"
koerper="$(printf '%s' "${antwort}" | sed '$d')"

case "${code}" in
  200) echo "OK: Schutz aktiv (HTTP 200)." ;;
  401|403|404)
       echo "FEHLGESCHLAGEN (HTTP ${code}). Häufigste Ursachen:" >&2
       echo "  - Token ohne Admin-Recht am Repo (Deploy Key kann das nie)" >&2
       echo "  - Namespace/Repo falsch: ${OWNER}/${REPO}" >&2
       echo "  - Branch existiert noch nicht (main erst nach dem ersten Push)" >&2
       printf '%s\n' "${koerper}" | head -20 >&2
       exit 1 ;;
  *)   echo "UNERWARTET (HTTP ${code}):" >&2; printf '%s\n' "${koerper}" | head -20 >&2; exit 1 ;;
esac
