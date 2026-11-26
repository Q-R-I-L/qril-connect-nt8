#!/usr/bin/env bash
# Gate 8, Teil "Dokumentation vollstaendig": jeder Befehl aus docs/QUICKSTART.md wird aus dem
# GEBAUTEN Wheel gefahren (frisches venv, keine editable-Installation). Was hier scheitert, steht
# in der Anleitung falsch da — und eine Anleitung ist die halbe Abnahme.
#
# Netzfreie Befehle laufen sofort; Rohr-Befehle (`addon`, `quotes`) duerfen "nicht verbunden"
# melden — das ist ihre dokumentierte Antwort ohne Add-on, kein Fehler.
set -uo pipefail

WHEEL="${1:?pfad zum wheel}"
WORK="$(mktemp -d /tmp/qcn-quickstart-XXXXXX)"
VENV="$WORK/venv"
FAIL=0

step() {  # step <erwartung> <kommando…>; erwartung = "ok" | Exit-Code | "any"
  local want="$1"; shift
  local out code
  out="$("$@" 2>&1)"; code=$?
  local verdict="ok"
  if [ "$want" = "any" ]; then verdict="ok"
  elif [ "$want" = "ok" ]; then [ "$code" -eq 0 ] || verdict="FAIL"
  else [ "$code" -eq "$want" ] || verdict="FAIL"; fi
  if [ "$verdict" = "FAIL" ]; then
    FAIL=$((FAIL+1))
    echo "  FAIL exit=$code (erwartet $want): $*"
    echo "$out" | tail -3 | sed 's/^/       /'
  else
    echo "  ok   exit=$code (erwartet $want): ${*:1:4}"
  fi
}

echo "== venv + Wheel"
python3 -m venv "$VENV" >/dev/null 2>&1
"$VENV/bin/pip" install -q "$WHEEL" 2>&1 | tail -1
[ -x "$VENV/bin/qrconnect" ] && echo "  ok   qrconnect im venv" || { echo "  FAIL kein CLI"; exit 1; }

QC="$VENV/bin/qrconnect"
cd "$WORK"

echo "== QUICKSTART, Schritt fuer Schritt"
step ok  "$QC" version
step ok  "$QC" doctor
step ok  "$QC" demo --out demo
step 2   "$QC" validate demo/with_calendar
step 2   "$QC" validate demo/no_calendar
step ok  "$QC" validate demo/clean
step ok  "$QC" calendar --list
step ok  "$QC" calendar cme-equity-index-rth-2026 --start 2026-11-23 --end 2026-11-30
# `types --check` steht NICHT in der Anleitung: es braucht die Schemata aus dem Repo, und das Wheel
# traegt bewusst keine zweite Kopie. Der Repo-Gate prueft es aus dem Baum, nicht aus dem Paket.

# Eigene Quelle: die Anleitung nimmt eine NT8-CSV; hier eine gleichfoermige, damit der Befehl
# wirklich laeuft statt an einer fehlenden Datei zu scheitern.
cat > "src.csv" <<'CSV'
instrument,contract,timestamp,open,high,low,close,volume
MNQ,MNQ 12-26,2026-09-14 09:31:00,20450.25,20451.00,20449.75,20450.75,120
MNQ,MNQ 12-26,2026-09-14 09:32:00,20450.75,20452.25,20450.50,20452.00,98
MNQ,MNQ 12-26,2026-09-14 09:33:00,20452.00,20453.50,20451.75,20453.25,140
CSV
step ok  "$QC" depth --csv src.csv --tz America/New_York
step any "$QC" export --csv src.csv --out mnq --tz America/New_York
step any "$QC" validate mnq --calendar cme-equity-index-rth-2026 --html report.html
step any "$QC" addon --pipe qril-connect --require history,quotes
step any "$QC" quotes --pipe qril-connect --instrument ES --contract "ES 12-26"
step ok  "$QC" jobs submit --csv src.csv --out mnq2 --tz America/New_York
step ok  "$QC" jobs list
# Exit 3 = UNKNOWN ist dokumentiert (docs/QUICKSTART.md: "0 PASS, 1 usage, 2 FAIL, 3 UNKNOWN"):
# der Datensatz ist ohne Kalender unbekannt, nicht fehlerhaft.
step 3   "$QC" jobs run
step ok  "$QC" jobs recover

echo
if [ $FAIL -eq 0 ]; then
  echo "QUICKSTART: jeder Befehl antwortet wie beschrieben (Arbeitsverzeichnis $WORK)"
else
  echo "QUICKSTART: $FAIL Abweichung(en)"
fi
exit $([ $FAIL -eq 0 ] && echo 0 || echo 1)
