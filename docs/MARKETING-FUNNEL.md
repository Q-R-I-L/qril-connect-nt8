# QRIL Connect — Marketing-Funnel und Lead-Generierung

Stand 25.11.2026. Gilt für das Repo `Q-R-I-L/qril-connect-nt8` und die öffentlichen QRIL-Seiten.
Die Produktseite selbst wird aus `website/claims.json` generiert (`qrconnect site`): eine Aussage
ohne Test oder ohne nachvollziehbaren Befehl bricht den Build. Diese Datei ist der Funnel drumherum
— sie erfindet keine Produktaussage, sie ordnet die vorhandenen.

## 1. Ausgangslage (gemessen, nicht geschätzt)

| Vorhanden | Zustand | Konsequenz für den Funnel |
|---|---|---|
| Repo `Q-R-I-L/qril-connect-nt8` | **privat**, Deploy-Key, kein `gh`/Token auf dem VPS | GitHub ist heute **kein** Kanal. Öffentlich erst nach Lizenz-/Security-Freigabe (`open-source-release-readiness`, Gate 8). |
| `README.md` | 350 Zeilen, technisch stark, Hero seit 25.11. auf Nutzen gedreht | Der Hero ist die Verkaufsfläche, sobald das Repo öffentlich ist — vorher ist er die Fläche für Reviewer und Investoren. |
| `website/claims.json` + `qrconnect site` | 5 Seiten (index, features, download, limitations, roadmap), jede Aussage mit Evidenz | Das ist die **Produktseite** des Funnels. Sie kann so auf `qril.io/connect` liegen. |
| Windows-Control-Center (WPF) | baut, läuft nur auf Windows; Export-Studio und Order-Ticket fertig | Screenshots sind das stärkste Asset — sie existieren noch nicht als PNG (nur Konzeptbilder, die ausdrücklich **keine** Screenshots sind). |
| `qril.io` PROD | Landingpage + Login + Waitlist vorhanden (QRIL-Plattform) | Die Brücke Produkt → Plattform ist der eigentliche Funnel: kostenloses Tool → Konto → Mitgliedschaft. |
| Order-Pfad | Policy-Datei, fail-closed, Dry-Run-Default, SIM-only | Im Funnel **nicht** als Feature bewerben. „Order routing" zieht die falsche Zielgruppe und ist nicht released. |

## 2. Funnel-Modell

Fünf Stufen, jede mit genau einer Aktion. Ziel ist nicht der Download, sondern der **Kontakt**
(E-Mail), weil das Tool kostenlos und ohne Konto nutzbar ist — der Download allein ist keine Lead.

| # | Stufe | Asset | Eine Aktion (CTA) | Messpunkt |
|---|---|---|---|---|
| 1 | **Aufmerksamkeit** | Fachpost: „25 duplicated minutes, one DST shift, one missing week — and no tool told you" (Fallstudie am Demo-Datensatz) | → Produktseite | Referrer, UTM |
| 2 | **Interesse** | `qril.io/connect` (aus `claims.json` generiert) + 3 Screenshots des Control Centers | → „Kostenlos starten" | Seitenaufrufe, Scroll-Tiefe |
| 3 | **Aktivierung** | `docs/QUICKSTART.md`: in 10 Minuten zu einem validierten Datensatz, ohne NT8 | → `pip install` / Release-ZIP | Download-Zähler (GitHub Releases) |
| 4 | **Lead** | „Der Dataset-Report als E-Mail" — wöchentliche Qualitätsprüfung des eigenen Exports, dafür E-Mail + Opt-in | → Waitlist/E-Mail | Anmeldungen, Opt-in-Rate |
| 5 | **Umsatz** | QRIL-Mitgliedschaft: DataVault, Chart Terminal, SI-LE-Katalog; Pairing ist bereits ein Mitglieder-Feature (`qril_connect/integrations/qril.py`) | → Konto anlegen | Registrierungen, MRR |

**Die Brücke 4→5 ist schon im Produkt**: `qrconnect pair` verlangt eine Account-ID und einen
`https`-Endpoint auf `qril.io`; ohne aktives Nicht-Dev-Pairing verweigert `qril-prepare` das Staging.
Das ist der Punkt, an dem aus einem Tool-Nutzer ein Konto wird — er muss nur im Funnel sichtbar sein.

## 3. Copy-Deck (freigegeben zur Verwendung, nichts davon behauptet Ungemessenes)

**GitHub-Repo-Beschreibung (160 Zeichen):**
`NT8 history → partitioned Parquet with a checksum and a verdict. UNKNOWN instead of PASS. Local API, no cloud, no telemetry.`

**Topics:** `ninjatrader`, `ninjatrader8`, `futures`, `parquet`, `market-data`, `data-quality`,
`backtesting`, `quant`, `python`, `wpf`

**Produktseite — Headline:** Export NT8 history without losing a week to a broken dataset.
**Sub:** Partitioned Parquet, a SHA-256 manifest and a report that names every day you cannot
trust — and says `UNKNOWN` instead of `PASS` when it cannot know.
**Drei Belege (aus `claims.json`, nicht erfunden):**
- Two exports of the same source are byte-identical.
- A changed partition is caught against the manifest checksum.
- Without a session calendar, completeness is `UNKNOWN` — never a guess.
**CTA primär:** Kostenlos starten (Quickstart) · **CTA sekundär:** Was es (noch) nicht kann

**E-Mail (Stufe 4), Betreff:** `Dein NT8-Export, geprüft` — Inhalt: ein Befund pro Woche am eigenen
Datensatz, ein Befehl zum Nachfahren, ein Link auf die Limitationen. Kein Produkt-Pitch in Woche 1–4.

**Was nicht behauptet wird** (und warum): keine Prozentwerte zur Datenqualität, kein „live", kein
„order ready", keine Partnerschaft mit NinjaTrader. Design 01–03 sind Konzeptbilder; sie dürfen
nirgends als Screenshots der fertigen Anwendung erscheinen (Auftrag §12, letzter Absatz).

## 4. Lead-Capture: was dafür gebaut werden muss

Heute existiert keine Strecke, die eine E-Mail einsammelt. Minimal, in dieser Reihenfolge:

1. **Formular auf `qril.io/connect`** (eine Seite, ein Feld, kein Modal). Ohne JS, damit sie
   dieselbe CSP wie die übrigen QRIL-Seiten trägt.
2. **POST-Endpoint auf der Plattform**, nicht im Tool: das Tool hat bewusst **keinen** Netzwerkaufruf
   (`Limits.NoTelemetry`). Der Endpoint schreibt in die bestehende Waitlist-Tabelle.
3. **Double-Opt-in** mit Bestätigungslink — DSGVO, und ohne Opt-in ist die Liste wertlos.
4. **Zwei Listen, nicht eine**: „Tool-Updates" und „Dataset-Report". Wer nur den Report will, bekommt
   keinen Produkt-Pitch; das ist der Unterschied zwischen einer Liste und einer Last.
5. **Kein Tracking im Produkt.** Messung ausschliesslich serverseitig (nginx-Log + UTM-Parameter) und
   über GitHub-Release-Downloads. Ein Telemetrie-Häkchen würde die Kernaussage des Produkts brechen.

## 5. Messpunkte, die ohne Telemetrie funktionieren

| Frage | Quelle | Auswertung |
|---|---|---|
| Kommt der Traffic aus dem Fachpost? | `Referer`/UTM in `/var/log/nginx/access.log` | eine Zeile pro Tag, kein Cookie |
| Wird heruntergeladen? | GitHub Releases `download_count` (nach Freigabe) | API-Abfrage, manuell |
| Wird es benutzt? | **nicht messbar, und das ist Absicht** | Ersatz: Anzahl Issues/Anfragen pro Woche |
| Wird es Lead? | Waitlist-Tabelle der Plattform | Opt-in-Rate je Liste |
| Wird es Umsatz? | Pairing-Status der Konten (`integrations.qril.status`) | Konten mit aktivem Nicht-Dev-Pairing |

## 6. Reihenfolge (was zuerst, was blockiert)

1. **Screenshots des echten Control Centers** (Windows-Host, 1366×768 und 1920×1080). Ohne sie hat
   der Funnel kein Bild — und die Konzeptbilder dürfen nicht einspringen.
2. **`qril.io/connect/` ist deployt** (25.11.2026): fünf Seiten aus `qrconnect site`, erreichbar
   über `location ^~ /connect/` in `/opt/qril/shared/nginx/qril.conf` (root `/srv/static`,
   kein App-Proxy, `X-Frame-Options DENY`, 404 statt Login-Weiterleitung).

   **Veröffentlichen ist zwei Schritte, nicht einer** — sonst ist die Seite nach dem nächsten
   Rollout weg:

   ```bash
   PYTHONPATH=packages/sdk-python/src python -m qril_connect site --out /tmp/qc-site
   cp /tmp/qc-site/*.html /opt/qril/prod/src/dashboard/static/connect/   # ins Image (überlebt)
   cp /tmp/qc-site/*.html /opt/qril/shared/static/connect/               # sofort live
   ```

   `operations/sync-static.sh` löscht `/opt/qril/shared/static` und füllt es aus dem Image neu
   (`find … -delete`). Nur der erste Pfad ist dauerhaft; der zweite ist der, der heute wirkt.
   Fehlt der Ordner im Image, antwortet `/connect/` mit 404 — nicht mit der Loginmaske.
3. **Lead-Formular + Double-Opt-in** auf der Plattform; Endpoint ist Plattform-Arbeit, nicht Tool-Arbeit.
4. **Fachpost/README-Hero** veröffentlichen, sobald das Repo öffentlich ist.
5. **Repo öffentlich** — blockiert durch Lizenz-/Security-Freigabe, nicht durch Marketing.

## 7. Offene Entscheidungen (Operator)

- **Preis-Anker:** Ist QRIL Connect dauerhaft kostenlos (Wachstum über die Plattform) oder gibt es
  später ein Pro-Paket (DataVault-Grösse, Support)? Der Funnel-Text ändert sich damit.
- **Sprache:** Deutsch für die DACH-Prop-Szene, Englisch für GitHub/Reddit. Die Produktseite ist
  heute englisch; eine deutsche Fassung wäre eine zweite Seite, kein Fork.
- **Namensführung:** „QRIL Connect — NinjaTrader 8 Edition" ist die Marke, „OpenBridge" ist der
  alte Arbeitstitel und darf in keinem Asset mehr auftauchen.
