# UI-02 — Native Shell (WPF)

Lieferung zu UI-02 aus dem Enterprise-Auftrag vom 24.11.2026: „Windows-App, Installer/Uninstaller,
Navigation, Layout, Health-Service-Anbindung, Load/Offline/Error-States."

**Status: Shell gebaut und kompiliert; Laufzeit-Abnahme (Offline/Connected, en/Dark und de/Light,
Close/Reopen) am 2026-12-16 auf dem Windows-Host gefahren — siehe `docs/ui/UI-07-QA-UND-UEBERGABE.md`.**
Installer/Uninstaller, DPI-Matrix und Screenreader-Lauf stehen weiter aus (Abschnitt 5).

## 1. Was gebaut ist

```
apps/control-center/QRIL.Connect.Desktop/
  App.xaml(.cs)        Palette + Sprache setzen, bevor das Fenster existiert
  MainWindow.xaml(.cs) Verbindungsleiste · Navigationsleiste · Arbeitsbereich · Statusleiste
  Pages.cs             NavArea (11), IPage, FactRow, PathRow
  Services/AgentClient.cs   der einzige Weg zu Daten: Loopback-HTTP + Bearer
  Views/DashboardView       Kacheln + Datensatztabelle, jede Zahl aus dieser Anfrage
  Views/HistoricalView      Datensätze + Warteschlange (kein Export-Start: kein Schreibpfad)
  Views/IntegrityView       Urteil je Datensatz aus /v1/quality/{name}
  Views/DeveloperView       API-Karte aus /v1/openapi.json (gelesen, nicht eingetippt)
  Views/FactsView           Health/Settings: Wert + Quelle je Zeile
  Views/NoticeView          Flächen ohne Quelle: Grund im Klartext, keine leere Tabelle
```

Jede der elf Flächen aus `docs/ui/UI-00-AUDIT-IA.md` ist erreichbar; sechs davon sagen an dieser
Stelle ausdrücklich, warum sie noch keine Daten haben (Quotes, Trade-Sync, Orders, QRIL, Limits,
teils Settings). Das ist die Umsetzung der Statusspalte aus dem Inventar, nicht ein Platzhalter:
eine leere Tabelle liest sich als „keine Daten", und ein ausgegrauter Knopf lädt zum Workaround ein.

## 2. Der Zustandsmechanismus (eine Stelle, neun Zustände)

Der Shell besitzt die Zustände, die Ansicht besitzt die Daten. Eine Ansicht wirft `AgentException`,
der Shell rendert:

| Auslöser | Zustand | Anzeige |
| --- | --- | --- |
| Request läuft | Loading | Info-Pill + Text, alte Zahlen sind verdeckt |
| nichts lauscht / Timeout 8 s | Offline | grauer Pill, Adresse + Hinweis „qrconnect agent starten" |
| 401 | Permission Denied | roter Pill, Token-Datei im Klartext (nie der Token), **kein** Retry-Loop |
| Antwort nicht lesbar | Unknown | „nicht beurteilbar" + Grund |
| HTTP 4xx/5xx | Error | Code + Pfad |
| Erfolg | Success | grüner Pill „Connected" |

`Stale`, `Warning` und `Empty` liegen bei den Ansichten (sie kennen ihren Datensatz), die übrigen
beim Shell. Kein Zustand ist nur Farbe: jeder Pill trägt Glyph **und** Wort aus dem
String-Dictionary.

## 3. Warum die App nichts selbst rechnet

`AgentClient` liest ausschließlich `/v1/*`. Er öffnet keine Pipe, liest keine Parquet-Datei, ruft
kein `qrconnect`. Der Grund steht in `apps/control-center/README.md`: zwei Implementierungen
derselben Regel widersprechen sich irgendwann, und der Betreiber glaubt dann keiner von beiden.
Adressen außerhalb Loopback werden verworfen (`IsLoopback`), der Token wird nur in den
`Authorization`-Header gesetzt und nie angezeigt — nur der Pfad der Datei.

## 4. Belege (auf diesem Host gefahren)

```
$ scripts/check-control-center.sh
dotnet 8.0.426 on Linux
QRIL.Connect.DesignSystem -> …/QRIL.Connect.DesignSystem.dll     0 Warnungen, 0 Fehler
QRIL.Connect.Desktop      -> …/QRIL.Connect.Desktop.dll          0 Warnungen, 0 Fehler
theme in sync: 5 files
```

Der Build enthält den XAML-Markup-Compile: ein unbekannter Resource-Key, ein Syntaxfehler in einem
Template oder eine fehlende `x:Class` scheitert hier. Zusätzlich prüfen 3 Tests in
`tests/test_ui_audit.py`, dass jede `NavArea` sowohl einen Rail-Eintrag als auch eine Seite hat und
jeder Rail-Text aus dem String-Dictionary kommt.

**Was dieser Beleg nicht ist:** ein Beweis, dass das Fenster läuft. Kompilieren ist nicht starten.

## 5. Offen (Windows-Host, nicht hier belegbar)

1. **Start/Close/Reopen** auf Windows 10/11; `dotnet publish -r win-x64` (Skript:
   `apps/control-center/build.ps1`, prüft das Artefakt, nicht nur den Exit-Code).
2. **DPI 100/125/150/200 %** auf 1920×1080 und 1366×768 — `app.manifest` deklariert
   Per-Monitor-V2, geprüft ist das erst am Bildschirm.
3. **Screenreader/Tastatur** (UI-07): Fokusreihenfolge der Rail, Kontrast am echten Monitor.
4. **Installer/Uninstaller + Signierung** — eigene Windows-Aufgabe; ohne Signatur bleibt
   SmartScreen eine Betriebsentscheidung, keine Fußnote.
5. **Screenshots der echten Anwendung** für Design 01–03 (Auftrag §11/§12). Bis dahin gilt: die
   Konzeptbilder sind keine Screenshots, und dieses Dokument behauptet es nicht.
6. ~~**Agent-Endpunkte** für vier Flächen (Audit §4.2)~~ — **erledigt am 2026-11-25**: Connections,
   Quote, Diagnostics und QRIL-Pairing haben einen `/v1`-Pfad, und Health, QRIL und der Quote Monitor
   lesen ihn. `NoticeView` steht nur noch bei Trade-Sync (Datensätze sind nicht gelistet) und Limits
   (Aussage, keine Daten).

## 6. Abweichungen von Design 01–03 (bewusst)

| Vorlage | Shell |
| --- | --- |
| „New Order" / „Flatten" aktiv | nicht vorhanden, Begründung auf der Fläche (§8) |
| „Risk Limits Active", „Kill-Switch Ready" | nicht dargestellt — es gibt keinen belegten Zustand (§5) |
| „Datenqualität 100 %", ETA, Latenz 12 ms | nur berechnete Werte; Latenz gar nicht (keine Quelle) |
| Deutsche Oberfläche mit englischen Splittern | `en` Default, `de` vollständig über Ressourcen, Umschalter in der Kopfleiste |
| Feste 1680×948-Dichte | `MinWidth/MinHeight` + Scroll je Arbeitsbereich; Abnahme bei 1366×768 offen |

Layout, Hierarchie und Farbwelt folgen den Vorlagen (linke Leiste, obere Verbindungsleiste,
zentraler Arbeitsbereich, Statusleiste, Navy/Anthrazit + ein Blau).
