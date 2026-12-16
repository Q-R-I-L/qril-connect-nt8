# UI-07 — QA & Übergabe (Windows-Lauf 2026-12-16)

Lieferung zu UI-07 („QA & handover") aus dem Windows-GUI-Auftrag vom 24.11.2026, soweit er auf
dem Handelsrechner gefahren werden konnte. Gemessen auf `vmd210001` (Windows Server, Sitzung 2 des
Bediener-Logins, RDP-Auflösung 1024×768, 100 %), NT8 8.1.9.3 lief weiter auf seinem eigenen Pfad.

## 1. Was gefahren wurde

- **Publish:** `apps/control-center/build.ps1 -Runtime win-x64` auf dem Windows-Host mit
  `.NET SDK 8.0.426` und `Microsoft.WindowsDesktop.App 8.0.32`; Ergebnis
  `dist/control-center/QRIL.Connect.Desktop.exe`, 152 576 B, Exit 0.
- **Agent:** `qrconnect serve C:\qril\ui-qa --port 8765` in Sitzung 2, Root mit den beiden echten
  Live-Pull-Datasets `qcn-v2-20261211-a` und `qcn-v2-20261215-a` (je 1 380 Zeilen, Quality
  `UNKNOWN`/`CALENDAR_MISSING`); Token unter `C:\Users\Administrator\.local\state\qril-connect\api-token`.
- **App:** Start in Sitzung 2 über den interaktiven Aufgabenweg
  (`winhost-gui-interactive.ps1 -Script`), Fenstergröße auf die Arbeitsfläche geklemmt
  (`8,8 .. 1016,712` auf 1024×768).

## 2. Geprüfte Zustände (Belege als Screenshots)

| Fall | Ergebnis | Bild |
|---|---|---|
| Agent aus → App | `Offline`-Zustand: „nothing is listening on http://127.0.0.1:8765/", Handlungsanweisung `qrconnect agent`, Knopf `Check connection`, kein Retry-Loop | `evidence/2026-12-16/control-center-offline-en-dark.png` |
| Agent an → App (en, Dark) | Status-Pill `Connected`, Verbindungskachel `Connected / qril-connect 0.2.0.dev0`, Datensätze `2`, `Quality: 0 / 0 / 2`, Tabelle mit beiden Datasets und 1 380 Zeilen, 11 Navigationsflächen | `evidence/2026-12-16/control-center-connected-en-dark.png` |
| Start mit `--lang de --theme Light` | Alle Navigations- und Kacheltexte deutsch, Light-Palette, Status `Verbunden` | `evidence/2026-12-16/control-center-connected-de-light.png` |
| Close / Reopen | App mehrfach beendet und neu gestartet (auch nach Neupublish): Prozess lebt, Titel `QRIL Connect`, jeweils Zustand korrekt neu gelesen | im Lauf belegt (PIDs 5448 → 3332 → 6480 → 4352 → 6072 → 432 → 5044) |

## 3. In diesem Lauf gefundene und behobene Fehler

1. **Fußzeile zeigte `en · Dark` trotz `--lang de --theme Light`.** `MainWindow` initialisierte
   `_language`/`_theme` aus den Konstanten statt aus dem tatsächlich angewandten Zustand;
   `ThemeResources.Apply` merkt sich jetzt `CurrentTheme`/`CurrentLanguage`, der Konstruktor liest
   sie. Nach Neupublish zeigt die Fußzeile `de · Light` (Beleg oben).
2. **Spalte „Exportstatus" wurde bei 1024 px beschnitten.** Spaltenbreiten in
   `DashboardView.xaml`: Status `1.3*`, Qualität `1.1*` (vorher beide `*`); Header vollständig.

## 4. Offen (nicht auf diesem Host belegbar)

- **DPI-Matrix** 125/150/200 % auf 1920×1080 und 1366×768: nur 1024×768 bei 100 % gefahren; die
  Klemmung hielt das Fenster in der Arbeitsfläche.
- **Screenreader/Tastatur**: `AutomationProperties.SetName` je Rail-Eintrag ist im Code gesetzt;
  ein Lauf mit Narrator/NVDA und die Tabulatorreihenfolge stehen aus.
- **Installer/Uninstaller und Signatur** (SmartScreen bleibt Betriebsentscheidung).
- **Design-Screenshots 01–03**: die drei Bilder hier sind QA-Belege der echten App, keine
  freigegebenen Design-Motive.
