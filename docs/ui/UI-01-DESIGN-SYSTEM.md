# UI-01 — Designsystem (Tokens, Komponenten, Lokalisierung)

Lieferung zu UI-01 aus dem Enterprise-Auftrag vom 24.11.2026. Maßstab ist
`docs/ui/UI-00-AUDIT-IA.md` (Abschnitt 3–6), nicht die Designvorlagen selbst — deren Zahlen und
Statusangaben sind Konzeptbilder.

## Eine Quelle, generierte Dictionaries

```
design/tokens/qril-connect.tokens.json   ← Farben, Typografie, Abstände, Radien, Größen, Glyphen
design/i18n/strings.json                 ← jede sichtbare Zeichenkette, en + de
        │
        └─ design/tools/gen_theme.py ──► apps/control-center/QRIL.Connect.DesignSystem/Themes/
                                            Tokens.Dark.xaml     (Palette dunkel)
                                            Tokens.Light.xaml    (Palette hell)
                                            Tokens.Common.xaml   (Typo, Abstände, Formen, Glyphen)
                                            Strings.en.xaml      (Default)
                                            Strings.de.xaml      (Ressourcenpaket)
```

`Themes/Controls.xaml` ist handgeschrieben und benutzt ausschließlich Token-Keys.
`Themes/Dark.xaml` / `Themes/Light.xaml` sind die Aggregat-Dictionaries (Common + Palette + Controls);
`ThemeResources.Apply(host, theme, language)` hängt zur Laufzeit Palette und Sprachpaket ein — Sprache
und Theme sind zwei Achsen, damit ein deutschsprachiges dunkles Fenster kein Sonderfall in einer View ist.

```bash
python3 design/tools/gen_theme.py            # schreiben
python3 design/tools/gen_theme.py --check    # Drift -> Exit 1 (CI)
```

## Regeln, die der Test erzwingt

`packages/sdk-python/tests/test_design_system.py` (34 Tests) prüft:

| Regel | Warum |
| --- | --- |
| Kein roher Hex-Wert außerhalb der generierten Token-Dictionaries | eine Farbe, die zweimal existiert, widerspricht sich innerhalb einer Woche |
| Jedes deklarierte fg/bg-Paar erreicht seine Schwelle (Text 4.5:1, UI-Grenze 3:1) — für **beide** Paletten | der Auftrag fordert WCAG AA; ein helles Theme ist dort, wo ein Dark-first-Design bricht |
| Jede `StaticResource`-Referenz löst auf | ein unbekannter Key rendert ein ungestyltes Control, ohne Build-Fehler |
| Jede Statusfamilie hat `fg`, `bg`, `onTint`, ein Glyph **und** ein Wort | Status nie nur über Farbe (Auftrag §2) |
| Beide Sprachen vollständig, Englisch als Default ohne deutsche Reste | „keine willkürliche Sprachmischung" (§2) |
| Die committeten XAML-Dateien sind byte-gleich mit der Generator-Ausgabe | „generiert" heißt nicht „einmal im März generiert" |

Zwei Befunde hat der Kontrasttest beim ersten Lauf erzwungen, und sie sind der Grund, warum er da ist:

* `border.strong` war `#334155` — **1,69:1** auf der Karte. Als Control-Grenze (Sekundärbutton,
  Eingabefeld) ist das unsichtbar; jetzt `#556A82` (3,15:1).
* `unknown.onTint` fehlte in beiden Paletten; ein „Unbekannt"-Pill hätte die Textfarbe der
  Nachbarfamilie geerbt.

## Komponenten (Controls.xaml)

Text: `Text.Display/H1/H2/H3/Body/Small/Muted/Label/Metric/Mono/Number/Glyph`.
Flächen: `Card`, `Panel`, `Divider`, `Header.Bar`, `Status.Bar`.
Status: `Pill` + `Pill.Ok/Warn/Bad/Unknown/Offline/Info` und `Pill.Text` (Glyph + Wort liefert der Aufrufer).
Aktionen: `Button.Primary/Secondary/Danger` (Template mit Fokusring aus `border.focus`, Hover/Pressed
über Opacity statt über eine zweite Blau-Nuance), `Nav.Item` (RadioButton-Template, Auswahl aus
`state.nav.selected.*`), `Input.Text`, `Grid.Base` inkl. Header-/Cell-Style für `DataGrid`.

`Danger` bleibt eine rote Kontur statt einer roten Fläche: Gefahr soll erkennbar sein, nicht zum Klick
einladen (Auftrag §5/§8).

## Farbherkunft

Die Paletten stammen aus den drei Designvorlagen (Navy `#070B10`, Karte `#111A24`, Blau als einzige
Aktionsfarbe) und wurden dort korrigiert, wo die Vorlage AA verletzt: das kräftige `#2F80ED` trägt
weiße Schrift nur mit 3,87:1 und ist deshalb `accent.fill = #1F6FEB` (4,63:1); als Linktext dient
`accent.text = #58A6FF` (6,94:1). Die helle Palette folgt der bestehenden Web-Oberfläche
(`#0550AE`/`#1F2328`), damit Desktop und Control Center dieselbe Sprache sprechen.

## Beleg

* `dotnet build apps/control-center/QRIL.Connect.DesignSystem/QRIL.Connect.DesignSystem.csproj`
  → 0 Fehler, 0 Warnungen, XAML-Markup-Compile inklusive (Linux-Host, .NET SDK 8.0.426).
* `python3 design/tools/gen_theme.py --check` → „theme in sync: 5 files".
* 34 Tests grün (`tests/test_design_system.py`).
* **Nicht belegt:** wie es auf dem Bildschirm aussieht. Visuelle Abnahme, DPI-Skalierung und
  Screenreader-Prüfung brauchen den Windows-Host (UI-02/UI-07).
