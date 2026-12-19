# WP-02 — Extraktion, Herkunfts-, Lizenz- und Security-Audit

**Stand:** 06.11.2026 · **Branch:** `wp/wp-02-extraction` · **Status:** Extraktion erfolgt,
Audit durchgeführt, **nicht nach `main` gemerged** (Review-Entscheidung des Maintainers)

---

## 1. Was extrahiert wurde

Quelle: das bestehende Add-on im internen Engine-Repository. Übernommen wurde **nur Code**,
keine Historie, keine Konfiguration, keine Daten.

| Ziel im Repo | Quelle | Dateien | Zeilen |
|---|---|---:|---:|
| `packages/core/` | `QrilConnector.Core` | 5 `.cs` + 1 `.csproj` | 3.359 |
| `apps/nt8-addon/` | `QrilConnector.Nt8` | 2 `.cs` + 1 `.csproj` | 2.536 |
| `tests/selftest/` | `QrilConnector.SelfTest` | 2 `.cs` + 1 `.csproj` | 900 |
| **Summe** | | **12** | **6.795** |

Anpassungen an der Extraktion: zwei `ProjectReference`-Pfade (`../QrilConnector.Core/…` →
`../../packages/core/…`). Sonst unverändert. **Keine** Verhaltensänderung, **keine** Umbenennung
von Namespaces oder Assemblynamen — beides wäre ein Bruch der laufenden QRIL-Strecke und gehört
in WP-04, nicht in eine Extraktion.

## 2. Build- und Testbeleg (neu ausgeführt, nicht übernommen)

```
dotnet build packages/core/… -c Release -f netstandard2.0   → 0 Errors
dotnet run --project tests/selftest/…                       → 102 Prüfungen, 0 Fehler
                                                              "ALLE PRÜFUNGEN GRÜN", Exit 0
```

Der Lauf fand **im neuen Baum** statt, nach allen Eingriffen aus §5. Die 102 Prüfungen decken ab:
Protokoll-Envelope, Dezimalstrings, DQ-Enum ohne `synthetic`, Puffer-Überlauf und Neustart,
Quote-Vorrang, Sequenzvergabe, Reconnect-Verhalten, Aggregator-Buckets, Übertragungsnachweis.

**Nicht belegt und nicht behauptet:** der `net48`-Build. Er bindet gegen NinjaTrader-eigene
Assemblies (`System.Text.Json`, `System.Memory`, `System.Buffers`,
`System.Runtime.CompilerServices.Unsafe`, `System.Text.Encodings.Web`), die auf Linux fehlen —
23 Compilerfehler `CS0234/CS0246`, alle ausschließlich aus diesem Grund. Der `net48`-Build läuft
nur auf einem lizenzierten Windows-Host; CI baut deshalb bewusst nur `netstandard2.0` und sagt
das im Workflow. Ein grüner CI-Lauf ist damit **kein** Beleg für den Add-on-Build.

## 3. Herkunft (Rechte)

Siehe `PROVENANCE.md` §3. Kernbefund, gemessen:

| Quelle | Lizenz | Ergebnis |
|---|---|---|
| `hunter547/ninjatrader-bridge` (Vorbild für das OCO-Bracket-Muster) | **keine Lizenzdatei → alle Rechte vorbehalten** | **Kein Fremdcode.** 0 gemeinsame 5-Zeilen-Folgen zwischen `NinjaTraderBridge.cs` (3.654 Zeilen) und `Nt8HostAdapter.cs` (1.786 nicht-leere Zeilen). 22 identische Einzelzeilen, ausschließlich NT8-Pflichtsignaturen (`OnOrderUpdate(object, OrderEventArgs)` u. ä.) und Sprachboilerplate (`try`, `catch (Exception ex)`, `return true;`). OCO-Namensschema unterschiedlich (`NTB_OCO_<guid>` vs. `oco_<client_order_id>`). |
| NinjaTrader-Assemblies | proprietär | Nur Referenz zur Compile-Zeit, `Private=false`, nichts im Repo, nichts im Release. |
| `Microsoft.NETFramework.ReferenceAssemblies` 1.0.3 | MIT | `PrivateAssets=all`. |
| `System.Text.Json` 8.0.5 (nur netstandard2.0-Pfad) | MIT | In `THIRD_PARTY_NOTICES.md`. |

Bewertung: **Apache-2.0 ist für diesen Code zulässig.** Das Risiko lag nicht im Code, sondern in
der Behauptung „abgeschaut" — die ist jetzt durch eine Messung ersetzt statt durch Vertrauen.

## 4. Security-Audit des extrahierten Codes

Der Orderpfad ist funktional sauber gebaut und **sicherheitstechnisch nicht veröffentlichbar**.
Die Schutzschicht liegt im QRIL-Server; ohne Server bleibt ein Ventil ohne Sicherung.

| # | Befund | Schwere | Ort |
|---|---|---|---|
| S1 | Keine lokalen Risk-Limits (Menge, Notional, Rate). Einzige Sperre ist das Server-Grant. | **P0** | `packages/core/ConnectorClient.cs:1317` |
| S2 | Kein Account-Allowlist: `SubmitOrder` bedient **jedes** Konto aus `Account.All`, dessen Name im Frame steht. | **P0** | `apps/nt8-addon/Nt8HostAdapter.cs:1320` |
| S3 | Kein lokaler Kill-Switch. Kanal auf/zu kommt vom Server; fällt er weg, gibt es keinen Schalter. | **P0** | `ConnectorClient.cs:1317, 1411` |
| S4 | Keine lokale Idempotenz-Tabelle. `client_order_id` geht als Order-Name an NT8; ein zweiter Submit mit gleicher Kennung ist lokal nicht abgefangen (nur serverseitig). | **P0** | `Nt8HostAdapter.cs:55, 1311 ff.` |
| S5 | Kein Vorzeichen-Check der Bracket-Preise: geprüft wird nur `sl_price != tp_price`, nicht „SL auf der richtigen Seite des Entrys". | P1 | `Nt8HostAdapter.cs:1357` |
| S6 | Kein Audit-Trail außer Logzeilen. | P1 | `AddOn.cs:643` |
| S7 | Kein Dry-Run. | P1 | — |
| S8 | Kein lokales Flatten (0 Treffer im gesamten Baum; existiert nur serverseitig). | P1 | — |
| S9 | Nebenwirkung an Nutzereinstellungen: `ConnectOnStartup=true` wird in NT8 gesetzt. Für ein öffentliches Produkt nur opt-in zulässig. | P2 | `AddOn.cs:175–177` |

**Konsequenz:** Der Build, der aus diesem Repository entsteht, darf **keinen** Order-Schreibpfad
enthalten, solange S1–S6 offen sind. Das ist kein Kommentar, sondern eine Release-Bedingung:
WP-15 schließt die Befunde, danach SIM-Ordermatrix, danach erst ein schreibender Build.

> **Nachtrag 06.11.2026:** Die vier P0-Befunde (S1–S4) und die Bracket-Seitenprüfung (S5) sind in
> `docs/audit/WP-04-ORDER-GUARDS.md` als Guard umgesetzt und mit 25 zusätzlichen Prüfungen belegt
> (Branch `wp/wp-04-order-guards`, **nicht** gemerged). Der Audit-Befund bleibt für diesen Branch
> gültig: der Stand von WP-02 enthält noch keinen Guard.

Positiv im selben Bereich: Der Pfad ist **fail-closed** gebaut (ohne `exec`-Grant wird lokal
abgewiesen, `exec_disabled` doppelt geprüft), Bracket geht als **eine** OCO-Gruppe raus (kein
ungeschütztes Fenster zwischen Fill und Schutzorder), Preise werden nur an **einer** Stelle von
`decimal` nach `double` konvertiert, und `Account.Executions` wird nicht erfunden, sondern per
Reflection gelesen mit benannter Fehlermeldung.

## 5. Interne Informationen im extrahierten Code — gefunden und behandelt

| Kategorie | Treffer | Behandlung |
|---|---|---|
| Endpunkte/Hostnamen (`qril.io`, `/connector/v1/ws`) | **0** echte | Die 3 Treffer sind Test-Fixtures auf `example.invalid` — bereits sauber. |
| Interne Modulnamen (`connector_gateway/protocol.py`) | 2 | **korrigiert** → „die Gegenstelle" |
| Interne Spezifikationsreferenzen (`Blueprint §x.y`) | 6 | **korrigiert** → `ARCHITECTURE.md` bzw. entfernt |
| Kunden-/Providername im Fixture (`LucidFlex-1`) | 2 | **korrigiert** → `PROVIDER-A` |
| Windows-Pfade `C:\qril\…` (Konfiguration, Spool, Log) | 3 | **offen, bewusst**: das ist Verhalten, nicht Prosa. Ändern hieße, laufende Strecke zu brechen → WP-04 (`%LOCALAPPDATA%\QRIL Connect\…`). |
| Kommentarsprache Deutsch | 1.607 Kommentarzeilen gesamt, davon ~979 mit deutschen Formulierungen | **offen, bewusst**: Übersetzung ist mechanisch, aber 6.795 Zeilen. Für ein internationales Open-Source-Produkt ist Englisch Pflicht → WP-04, vor dem Public Launch. |

Nach den Korrekturen lief der Self-Test erneut: **102 grün**. Die Eingriffe waren ausschließlich
Kommentare und ein Fixture-String; der Beweis dafür ist der unveränderte Prüfstand, nicht die
Behauptung „nur Kommentare".

## 6. Veröffentlichungs-Gates, die dieses Audit setzt

- [x] Order-Schreibpfad aus dem öffentlichen Build entfernen oder S1–S6 schließen (WP-15) —
      S1–S6 sind geschlossen und nach `main` gemergt (`13c8830`); der Pfad bleibt hinter der
      fail-closed Policy-Datei (`dry_run` default an) und ist in keinem Release scharf
- [x] `C:\qril\…`-Pfade auf Benutzerverzeichnis umstellen (WP-04) — Schalterdatei liegt jetzt
      unter `%LOCALAPPDATA%\QRIL Connect\connect.json`; `C:\qril\connect.json` wird nur noch
      gelesen, solange nur sie existiert (Rückwärtskompatibilität). 5 Selbsttest-Prüfungen
      (`fix/addon-config-path-userdir`). Die Konfiguration des internen Feed-Connectors
      (`C:\qril\connector.json`) ist eine separate Linie und nicht Teil des Produkts.
- [x] Kommentare in Englisch (WP-04) — all C# and Python comments/docstrings in `packages/core`, `apps/nt8-addon`, `tests/selftest`, `packages/sdk-python` and `scripts/` are English (`docs/english-comments`); code tokens verified unchanged by a comment-stripping comparison, netstandard2.0 + net48 build 0 errors, self-test 309 green. German string literals (log/reason text) are runtime behaviour and were left alone.
- [x] `net48`-Build auf einem lizenzierten Windows-Host als Release-Beleg (WP-09) — gemessen
      2026-12-16 auf `vmd210001` (NT8 8.1.9.3, 0 Fehler; `docs/TEST-MATRIX.md` §17.4a)
- [x] Kein Fremdcode ohne Lizenz
- [x] Keine NT8-Binaries im Baum
- [x] Keine echten Endpunkte, Hostnamen oder Kundennamen im Code
- [x] Lizenzinventar vollständig und Apache-2.0-kompatibel

## 7. Warum dieser Branch nicht nach `main` geht

`main` enthält Governance und Gerüst; hier liegt zum ersten Mal **Code**. Genau an dieser Stelle
soll die Review-Konvention greifen, die laut `CONTRIBUTING.md` gilt, solange Branch Protection
nicht durchsetzbar ist (privates Repo, Free-Plan). Der Branch bleibt offen, bis der Maintainer
ihn ansieht — auch wenn die Prüfungen grün sind. Ein grüner Test ersetzt keine Entscheidung über
`C:\qril`-Pfade, Kommentarsprache und Orderpfad.
