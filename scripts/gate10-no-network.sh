#!/usr/bin/env bash
# Gate 10: "no telemetry, no network call on by default — verified with a network monitor, not by
# reading the code."
#
# Methode: jede Werkzeugaktion laeuft unter `strace -f` und protokolliert JEDEN connect/sendto/
# sendmsg-Aufruf inklusive Kindprozesse. Ausgewertet wird die Zieladresse: Loopback ist erlaubt
# (der Agent bindet dort), alles andere ist ein Befund — auch ein DNS-Paket an den Resolver.
#
# Warum nicht `ss`: ein hostweiter Socket-Snapshot faengt fremde Dienste mit (Telegram, Gitea,
# andere Container) und meldet dann "Fremdverkehr", der nicht vom Werkzeug kommt.
set -uo pipefail

PY="${PY:-/opt/qril/qcn/venv/bin/python}"
SRC="${SRC:-/opt/qril/dev/qril-connect-nt8/packages/sdk-python/src}"
WORK="$(mktemp -d /tmp/qcn-gate10-XXXXXX)"
export PYTHONPATH="$SRC"
export XDG_STATE_HOME="$WORK/state"
export QRCONNECT_STATE="$WORK/state/qril-connect"
mkdir -p "$WORK/state"

run() {
  local name="$1"; shift
  strace -f -qq -e trace=connect,sendto,sendmsg -o "$WORK/$name.trace" -- "$@" > "$WORK/$name.log" 2>&1
  echo "   $name exit=$?"
}

echo "== Aktionen unter strace"
run demo     "$PY" -m qril_connect demo --out "$WORK/demo"
run validate "$PY" -m qril_connect validate "$WORK/demo/with_calendar"
cat > "$WORK/src.csv" <<'CSV'
instrument,contract,timestamp,open,high,low,close,volume
MNQ,MNQ 12-26,2026-09-14 09:31:00,20450.25,20451.00,20449.75,20450.75,120
MNQ,MNQ 12-26,2026-09-14 09:32:00,20450.75,20452.25,20450.50,20452.00,98
CSV
run export   "$PY" -m qril_connect export --csv "$WORK/src.csv" --out "$WORK/exp" --tz America/New_York
run doctor   "$PY" -m qril_connect doctor
run calendar "$PY" -m qril_connect calendar --list
run types    "$PY" -m qril_connect types --check

echo "== Positivkontrolle: die Methode muss anschlagen"
strace -f -qq -e trace=connect -o "$WORK/control.trace" -- "$PY" -c "
import socket
try:
    socket.create_connection(('1.1.1.1', 443), timeout=2)
except Exception:
    pass
" > /dev/null 2>&1
if grep -q 'inet_addr("1.1.1.1")' "$WORK/control.trace"; then
  echo "   Kontrolle: Fremdziel wird erkannt (1.1.1.1)"
  rm -f "$WORK/control.trace"
else
  echo "   FEHLER: die Kontrolle zeigt kein Fremdziel — die Messung ist blind, Gate nicht bewertbar"
  exit 2
fi

echo "== Auswertung (jede Zieladresse, Kindprozesse inklusive)"
python3 - "$WORK" <<'PY'
import glob, re, sys

ALLOWED = ("127.0.0.1", "::1", "0.0.0.0", "::")
connect_re = re.compile(r'connect\(.*sin_addr=inet_addr\("([^"]+)"\)')
connect6_re = re.compile(r'connect\(.*inet_pton\(AF_INET6, "([^"]+)"')
send_re = re.compile(r'send(?:to|msg)\(.*sin_addr=inet_addr\("([^"]+)"\)')

total = 0
foreign = {}
for path in sorted(glob.glob(sys.argv[1] + "/*.trace")):
    name = path.rsplit("/", 1)[-1].replace(".trace", "")
    for line in open(path, encoding="utf-8", errors="replace"):
        total += 1
        target = None
        m = connect_re.search(line) or connect6_re.search(line)
        if m:
            target = m.group(1)
        else:
            m = send_re.search(line)
            if m:
                target = m.group(1)
        if target is None:
            continue
        if target in ALLOWED or target.startswith("127."):
            continue
        foreign.setdefault(name, {}).setdefault(target, 0)
        foreign[name][target] += 1

print(f"strace-Zeilen gesamt: {total}")
if foreign:
    print("FREMDVERBINDUNGEN:")
    for name, targets in foreign.items():
        for target, n in sorted(targets.items()):
            print(f"  {name:10} -> {target}  x{n}")
    sys.exit(1)
print("Verbindungen nach aussen: 0 (nur Loopback / kein Ziel)")
PY
GATE=$?
echo "== Gate 10: $([ $GATE -eq 0 ] && echo PASS || echo FAIL)"
echo "== Arbeitsverzeichnis: $WORK"
exit $GATE
