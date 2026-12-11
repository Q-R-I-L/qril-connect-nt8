# UI-00 — Audit und Informationsarchitektur

Grundlage: `QRIL-Connect-NT8-Hermes-Enterprise-Auftrag-Windows-GUI-2026-11-24.docx`
(Enterprise-Auftrag: Windows GUI & Control Center, Version 1.0, 24.11.2026), Abschnitte 1–12,
und die drei Designvorlagen `Design 01 Dashboard`, `Design 02 Historical Data Studio`,
`Design 03 Trade & Execution Sync`.

Gemessener Stand: `integration/0.2` @ `7b3eb07`, Arbeitsbaum clean.
Dieses Dokument ist die Lieferung von **UI-00** („Audit & IA") und das Gate für UI-01…UI-07.
Es werden keine PROD-Eingriffe beschrieben und keine vorgenommen.

Der Auftrag verlangt in Abschnitt 1 ausdrücklich, den Technologiestack **vor** der
Implementierung zu validieren. Genau das ist der Inhalt von Abschnitt 2 und 3.

---

## 1. Was in diesem Schritt entschieden wird

| Frage | Antwort in diesem Dokument |
| --- | --- |
| Läuft WPF in dieser Entwicklungsumgebung? | ja, **kompiliert** — Abschnitt 2 |
| Lässt sich die Windows-App hier abnehmen? | nein, nur auf dem Windows-Host — Abschnitt 2.3 |
| Welche Datenquelle hat welche Fläche? | Screen-Inventar, Abschnitt 5 |
| Welche Flächen sind gesperrt und warum? | Abschnitt 7 (Sicherheitsgates) |
| Welche Verträge fehlen für die Oberfläche? | Abschnitt 4 — der eigentliche Befund |

---

## 2. Laufzeitentscheidung (gemessen, nicht angenommen)

### 2.1 Zwei Laufzeiten, zwei Grenzen

Der Prozess ist dreigeteilt (Auftrag §1): **NT8-Add-on ⇄ lokaler Companion Agent ⇄ Windows-GUI**.
Daraus folgen zwei völlig verschiedene Laufzeitziele:

| Teil | Ziel | Begründung |
| --- | --- | --- |
| NT8-Add-on | `net48` (NT8-Vorgabe) | NT8 8.1.8.4 lädt nur .NET-Framework-Assemblies; eine moderne Laufzeit ist dort nicht einbettbar |
| Control Center (WPF) | `net8.0-windows` | self-contained-fähig, signierbar, unabhängig vom NT8-Prozess |
| Agent (heute) | Python 3.10+ | bereits gebaut und getestet; bleibt der Vertragshalter |

Das Add-on bleibt damit auf dem Handelsrechner, das Control Center ist installierbar, und
kein Export läuft auf einem zeitkritischen NT8-Thread (Auftrag §1, Prozessgrenzen).

### 2.2 Kompilierbarkeit auf dem Entwicklungs-Host — belegt

Auf dem Linux-VPS ist .NET SDK **8.0.426** vorhanden (`~/.dotnet`, nicht im PATH). Ein
WPF-Probe-Projekt (`net8.0-windows`, `UseWPF`, `EnableWindowsTargeting`) wurde gebaut:

```
Restored /tmp/wpfprobe/probe.csproj (in 2.32 sec).
probe -> /tmp/wpfprobe/bin/Debug/net8.0-windows/probe.dll
Build succeeded.  0 Warning(s)  0 Error(s)   (19,63 s)
```

**Konsequenz:** `EnableWindowsTargeting=true` macht die WPF-**Kompilierung** (inkl.
XAML-Markup-Compile) auf Linux möglich. Das ist der Belegweg für UI-01/UI-02: jede
Änderung an XAML und C# ist hier auf 0 Fehler prüfbar, ohne den Handelsrechner anzufassen.

### 2.3 Was hier NICHT belegbar ist

* **Laufzeit** der WPF-App (Fenster, DPI-Skalierung, Screenreader): ein Linux-Host hat keine
  Desktop-Session für `net8.0-windows`. Beleg nur auf dem Windows-Host (13.140.163.28, SSH-Key,
  `administrator@`), also interaktiv über RDP.
* **`net48`-Build des Add-ons**: kompiliert auf Linux nie (CS0234/CS0246 gegen die
  NT8-Assemblies). Unverändert offen; jede Add-on-Änderung ist bis zum Windows-Build unbelegt.
* **Installer/Signierung/Uninstaller** (UI-02): braucht Windows-Toolchain (WiX/`dotnet publish`).

Diese drei Punkte gehören in jeden WP-Bericht als „nicht nachgemessen", nicht als erledigt.

---

## 3. Vertragstopologie (Ist, nicht Wunsch)

```
NinjaTrader 8
  └── Add-on (net48)                Paket: apps/nt8-addon + packages/core
        │  Named Pipe (AF_UNIX-Emulation), Protokoll 1, Name `qril-connect`
        │  Frames: hello · hist.request/hist.block/hist.done/hist.error · quote.request
        │  hello trägt `features` (["history"] bzw. ["history","quotes"])
        ▼
  Agent / `qrconnect serve|agent`   Python, loopback HTTP + token
        │  GET /v1/health · /v1/datasets · …/manifest · /v1/quality/{name} · …/ticks
        │      /v1/jobs · /v1/jobs/{job_id} · /v1/events (SSE) · /v1/openapi.json
        │  Bearer-Token auf JEDEM Pfad (auch /v1/health); UI-Cookie als gleichwertige Alternative
        ▼
  Control Center (WPF, net8.0-windows)   ← diese Linie
```

Der Control Center spricht **ausschließlich** die Loopback-API des Agenten. Er liest keine
Datensatzdateien selbst, ruft kein `qrconnect`-CLI auf und öffnet keine Pipe: eine zweite
Implementierung derselben Regeln wäre die zweite Wahrheit.

**Befund — der Vertrag deckt die Oberfläche nicht.** Die API ist heute auf Datensätze und
Jobs zugeschnitten (neun Pfade, alle lesend). Vier der zehn Flächen aus dem Auftrag haben
dort keine Quelle. Details in Abschnitt 4; die Konsequenz ist, dass die App in UI-02 entweder
Flächen leer zeigt (mit Grund) oder der Agent um Endpunkte erweitert werden muss — und das
ist ein eigener Arbeitsblock, keine Nebenarbeit.

---

## 4. Vertragslücken (Befunde, jeder mit Fundstelle)

### 4.1 `API_MAP` und `openapi.json` widersprechen sich — nachgewiesen

`api.py:55-56` behauptet: „`/openapi.json` is the contract, and a test keeps the two from
drifting apart." Dieser Test existiert nicht (weder `test_docs.py` noch `test_api.py`
vergleichen `API_MAP` gegen die Spec), und die beiden Quellen sind auseinandergelaufen:

| `API_MAP` (und damit die Seite `/ui/api`) | tatsächlich bedient / in `openapi.json` |
| --- | --- |
| `/v1/datasets/{name}/quality` | `/v1/quality/{name}` (`api.py:695`) |
| `/v1/jobs/{id}` | `/v1/jobs/{job_id}` |

Ein Client, der der Developer-Center-Seite folgt, ruft einen 404-Pfad. Das trifft die neue
Windows-App direkt: Developer Center (§6) zeigt den API-Vertrag an. Behoben in diesem WP
(Abschnitt 9), festgenagelt durch einen Test.

### 4.2 Flächen ohne Endpunkt

> **Nachtrag 2026-11-25:** Die ersten vier Zeilen dieser Tabelle sind geschlossen —
> `GET /v1/connections`, `/v1/quotes`, `/v1/diagnostics` und `/v1/integrations/qril` existieren,
> stehen in `API_MAP` und in `openapi.json` (der Test `test_ui_audit.py` hält die drei Stände
> zusammen), und das Fenster benutzt sie. Offen bleiben die drei Zeilen darunter: Trade-Sync
> braucht gelistete Datensätze, der Export-Fortschritt hat zwar jetzt einen exakten Nenner
> (`partitions_total`), aber weiterhin keine ETA und keinen Durchsatz, und der Order-Schreibpfad
> ist seit dem Merge von `wp/wp-19` vorhanden, aber nicht scharfgeschaltet.

| Fläche | braucht | heute |
| --- | --- | --- |
| Dashboard „Connections" | `connection.inspect()` (Pipe-Status, Add-on-Version, `features`) | nur CLI / `/ui/connections` (server-gerendert), **kein** `/v1`-Pfad |
| Quote Monitor | ein Preis-Snapshot mit `FRESH`/`STALE`/`UNKNOWN` (`quotes.py`) | nur CLI `qrconnect quotes`, **kein** `/v1`-Pfad |
| System Health / Diagnostics | `doctor_lines`, `resources`, `config`, Log-Events | `/ui/diagnostics` existiert, **kein** JSON-Pfad |
| QRIL Integration | Pairing-Status (`integrations/qril.py`) | nur `/ui/qril`, **kein** `/v1`-Pfad |
| Trade & Execution Sync | Accounts, Orders, Executions, Reconciliation | Datensätze `executions/`, `trades/`, `positions/`, `accounts/` werden **geschrieben**, aber nicht über die API gelistet (nur Manifest-Zählungen) |
| Historical Data Studio | Job-Fortschritt, Checkpoint, ETA | `jobs.py` liefert `progress: {partitions, rows}` — **keine** erwartete Menge, keine ETA, kein Durchsatz |
| Order Management | Order-Schreibpfad | gesperrt (Abschnitt 7) |

Empfehlung (eigener WP, **nicht** in UI-00/01/02 vermischt):
`/v1/connections`, `/v1/quotes?instrument=&contract=`, `/v1/diagnostics`,
`/v1/qril/pairing`, `/v1/datasets/{name}/executions` — je als *dieselbe* Funktion, die das
CLI schon benutzt, nicht als zweite Rechnung.

### 4.3 Vertragslücke bei „erwartete Bars"

Design 02 zeigt „Erwartete Bars 1.312.998.400" und „Vollständigkeit 99,97 %". Erwartete Bars
setzen ein **dokumentiertes Sessions-/Kalendermodell** voraus (`calendars/`, `Calendar`).
Ohne Kalender ist die Vollständigkeit **UNKNOWN** (`quality.py:249`), nicht „fast vollständig".
Die Fläche darf deshalb zwei Zustände zeigen: *mit* Kalender eine Zahl, *ohne* Kalender
`UNKNOWN` mit Grund — genau wie der Validator.

---

## 5. Screen-Inventar

Spalten: **Status** `served` = Quelle vorhanden, `partial` = Quelle reicht für die Fläche
nicht, `blocked` = durch Sicherheitsgate gesperrt. „Quelle" nennt den Pfad, der die Daten
tatsächlich liefert.

| # | Screen (Auftrag) | NAV-Route (`ui.NAV`) | Quelle | Status | Lücke |
| --- | --- | --- | --- | --- | --- |
| 1 | Dashboard / Control Center (§3) | `/ui` Overview | `/v1/health`, `/v1/datasets`, `/v1/jobs` | partial | Connections-KPI und „letzter Sync" ohne `/v1/connections`; Latenz nicht messbar |
| 2 | Historical Data Studio (§4, Design 02) | `/ui/datasets` Historical data | `/v1/datasets`, `/v1/datasets/{name}/manifest`, `/v1/quality/{name}`, `/v1/jobs` | partial | kein Job-Progress über die API, keine erwarteten Bars ohne Kalender, kein Export-Start (bewusst) |
| 3 | Data Integrity Lab (§6) | `/ui/integrity` Integrity | `/v1/quality/{name}` | partial | Coverage-Karte je Tag nur aus `cells` rekonstruierbar; Provenance = Manifest (vorhanden) |
| 4 | Trade & Execution Sync (§5, Design 03) | `/ui/orders` Orders & risk (heute leer) | Manifest-Zählungen `executions/`, `trades/` | partial | Live-Orders/Executions nicht über die API; Reconciliation nur im Datensatz |
| 5 | Quote Monitor (§6) | `/ui/quotes` Quotes | Pipe `quote.request` über den Agenten | partial | kein `/v1/quotes`; Frischeurteil rechnet der Agent, nicht die App |
| 6 | Order Management (§6) | — | — | blocked | P0-Gates offen (Abschnitt 7); Add-on-Schreibpfad existiert, ist fail-closed |
| 7 | QRIL Integration (§6) | `/ui/qril` QRIL | `integrations/qril.py` (Pairing-Datensatz) | partial | kein `/v1/qril/pairing`; Transport bewusst unimplementiert |
| 8 | Developer Center (§6) | `/ui/api` API & developer | `API_MAP`, `/v1/openapi.json`, `/v1/events` | served | Pfadfehler in `API_MAP` (4.1) |
| 9 | System Health (§6) | `/ui/diagnostics` Diagnostics | `doctor_lines`, `resources`, `config`, `logs` | partial | nur server-gerendert, kein JSON-Pfad für die App |
| 10 | Settings (§6) | `/ui/settings` Settings | `config.py` (deklarierte Schlüssel, Quelle je Wert) | served | Schreiben bewusst nicht vorhanden (nur lesend) |
| — | Limits (§6, nicht in den Designs) | `/ui/limits` Limits | `KNOWN_LIMITATIONS.md` | served | — |

**Regel für alle Flächen** (aus der bestehenden Produktlinie, nicht neu erfunden): keine Fläche
erfindet eine Zahl. Fehlt die Quelle, steht dort `UNKNOWN` bzw. „not available in this build"
**mit Grund** — kein `0`, keine leere Tabelle, kein Platzhalterdiagramm.

### 5.1 Zustandsmodell (Auftrag §2, „Zustände")

Jede Komponente muss neun Zustände darstellen können. Sie sind **nicht** dekorativ: jeder hat
eine Quelle im Vertrag.

| Zustand | Auslöser im Ist-System | Darstellung |
| --- | --- | --- |
| Loading | Request läuft | Skeleton + Text; nie ein alter Wert |
| Empty | leere Liste, kein Datensatz | Erklärung + nächster Schritt |
| Success | `PASS` / `OK` | Grün **plus** Icon/Text |
| Warning | `STALE`, `coverage: PARTIAL`, Job `PARTIAL` | Amber + Text |
| Error | `FAIL`, Job `ERROR`, HTTP 5xx | Rot + Text + „Details" |
| Offline | Port zu / kein Token / Pipe `NOT_CONNECTED` | Grau + was zu prüfen ist |
| Stale | Quote älter als `max_age`, Manifest älter als Abruf | Amber + Alter in Sekunden |
| Permission Denied | 401 (Token/Cookie) | „Token neu holen", kein Retry-Loop |
| Unknown | `UNKNOWN` aus dem Validator, fehlende Angabe | Neutral + Grund; **nie** als Success |

Status darf nie ausschließlich Farbe sein (WCAG AA, §2): jede Zustandsfarbe trägt Text
und Icon. Das ist in UI-01 als Token-Paar (`status.*.fg/.bg`) verankert und per Kontrasttest
geprüft.

---

## 6. Abweichungen von den Designvorlagen (verbindlich benannt)

Die Vorlagen sind **Konzeptbilder**; der Auftrag verbietet ausdrücklich, ihre Zahlen und
Zustände als Funktionen auszugeben. Konkret wird abgewichen:

| Design zeigt | Auftrag sagt | Umsetzung |
| --- | --- | --- |
| „Datenqualität 100 %", „99,97 %", „Erwartete Bars" | §3: niemals pauschal 100 %, nur berechnete, quellenspezifische Coverage | Zahl nur aus `quality_report.json`; ohne Kalender `UNKNOWN` |
| „Risk Limits Active", „Kill-Switch Ready", „Idempotency Active", „Audit Trail Recording" | §5/§8: das ist **kein** Nachweis | Statusfeld zeigt den **tatsächlichen** Autorisierungsstatus (heute: nicht freigegeben) |
| „New Order", „Flatten" aktiv | §5/§8: Schreibpfad deaktivieren **oder ausblenden** | Buttons erscheinen nicht; stattdessen Begründung (technisch blockiert, nicht nur ausgegraut) |
| „Export läuft … 75 %", ETA | §4: ETA nur falls belastbar | Fortschritt aus `jobs.progress`; ohne erwartete Menge keine Prozentzahl, keine ETA |
| „Quote Feed – Live", „Data Feed CME (Live)" | §5.3/§24: kein verlustfreier Livefeed | „snapshot, age, verdict"; Frische je Zeile sichtbar |
| Deutsche Oberfläche mit englischen Fragmenten | §2: englischer Default, deutsche Lokalisierung über Ressourcen | `en` Default, `de` als Ressourcenpaket; keine Sprachmischung |
| 1680×948-Dichten | §2: Abnahme 1920×1080 und 1366×768, 100–200 % | Layout mit Grid/MinWidth, `ScrollViewer` je Arbeitsbereich |

Layout und Informationshierarchie der drei Vorlagen werden übernommen: linke Navigation,
obere Verbindungsleiste, zentraler Arbeitsbereich, kontextuelle Details, Health-Bereich,
Statusleiste. Farbwelt: Navy/Anthrazit `#070B10…`, Karten `#111A24`, Blau `#2F80ED` als
Aktion/Auswahl, Grün nur bei belegtem Erfolg, Amber für Warnung, Rot für Fehler.

---

## 7. Sicherheitsgates (Auftrag §8) gegen den Ist-Code

| Gate | Zustand im Code | Konsequenz für die UI |
| --- | --- | --- |
| Lokale Risikolimits | `OrderGuard` fail-closed (`Enabled=false`, keine Konten) | Order-Fläche gesperrt |
| Account-Allowlist | in `OrderGuard` vorgesehen, nicht freigegeben | Kontoauswahl nur lesend (SIM-Anzeige) |
| Lokaler Kill-Switch | nicht freigegeben | „Flatten" nicht angeboten |
| Order-Idempotenz (Client-Order-ID) | nicht freigegeben | kein Submit |
| Dry-Run / Policy-Datei | `policy.py` + `OrderGateway.cs` liegen **nur** auf `wp/wp-19-order-gateway-rest`, **nicht** gemergt | im ausgelieferten Stand nicht vorhanden |
| Order-Endpunkt in der API | ~~existiert nicht~~ — seit dem Merge von `wp/wp-19` gibt es `GET /v1/policy` und `POST /v1/orders` (200 Vorschau, 409 abgelehnt, 202 geschrieben); die Export-Queue bleibt die zweite Schreibfläche | UI-05 ist gebaut; **scharf** ist es nicht (Regel-6-Freigabe + Windows-SIM-Matrix fehlen) |

Damit ist UI-05 („Risk-gated Orders") der einzige Arbeitsblock, der **nicht** aus der
Oberfläche heraus erreichbar ist. Er hängt an der Merge-Entscheidung des Maintainers für
`wp/wp-19` (Regel 6 der Projekt-Workflows: Orderausführung braucht Freigabe), nicht an dieser
Linie.

---

## 8. Belegstrategie je Arbeitsblock

| WP | Beleg auf diesem Host | Beleg nur auf Windows |
| --- | --- | --- |
| UI-00 | dieses Dokument + Docs-Test (Inventar, Pfade, Gates) | — |
| UI-01 | Token-Generator deterministisch; WCAG-Kontrast berechnet; XAML-Key-Auflösung; `en`/`de`-Parität | visuelle Abnahme gegen Design 01–03 |
| UI-02 | WPF-Build 0 Fehler; XAML-Markup-Compile; Shell-Logik (Navigation, Zustände) als Unit-Test | Start/Close, DPI 100–200 %, Installer/Uninstaller |
| UI-03 | Build + Zustands- und Fehlerpfade gegen gestubbte API | Export gegen echtes NT8, Parität zum Referenzexport |
| UI-04 | Build + SIM/Live-Trennung als Test | Live-Read-only gegen echtes Konto |
| UI-05 | **gesperrt** bis P0/P1-Freigabe | SIM-Matrix |
| UI-06 | Pairing-Status/Revoke offline | DataVault-Staging gegen Endpunkt |
| UI-07 | statische Prüfungen, Doku | Windows-Matrix, Crash/Reconnect, Doku-Abnahme |

---

## 9. In diesem WP geändert

* `docs/ui/UI-00-AUDIT-IA.md` — dieses Dokument.
* `packages/sdk-python/src/qril_connect/api.py` — `API_MAP` an die tatsächlich bedienten
  Pfade angeglichen (`/v1/quality/{name}`, `/v1/jobs/{job_id}`). Kein Verhalten geändert,
  nur die Karte, die die Seite anzeigt.
* `packages/sdk-python/tests/test_ui_audit.py` — nagelt fest: jeder `API_MAP`-Pfad existiert
  in `openapi.json` **und** wird bedient; das Screen-Inventar nennt jede `ui.NAV`-Fläche;
  jede zitierte API-Quelle existiert; die Order-Fläche bleibt ohne Schreibpfad.

## 10. Offene Entscheidungen (für den Auftraggeber)

1. **Agent-API erweitern** (Abschnitt 4.2) — eigener WP vor UI-03/UI-04, sonst bleiben vier
   Flächen dauerhaft „partial".
2. **Merge `wp/wp-19-order-gateway-rest`** — Voraussetzung für UI-05, Freigabe nach Regel 6.
3. **Windows-Abnahme** — wer fährt UI-02 auf dem Handelsrechner (RDP-Fenster), damit
   Screenshots, DPI- und Accessibility-Report echt sind.
