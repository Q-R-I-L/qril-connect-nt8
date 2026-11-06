# WP-04 — Order Guards: die vier P0-Befunde, geschlossen

**Stand:** 06.11.2026 · **Branch:** `wp/wp-04-order-guards` (auf `wp/wp-02-extraction`)
**Status:** Logik implementiert und getestet; **kein** Merge, **kein** Deployment, **kein** Live-Pfad

---

## 1. Was gebaut wurde

Ein Guard in `packages/core/OrderGuard.cs`, **vor** jedem Submit aufgerufen. Kein optionaler
Filter, den man umgehen kann: `SubmitOrder` fragt ihn als Erstes und gibt bei Ablehnung `false`
zurück, ohne NT8 zu berühren.

| Befund | Schließung | Ort |
|---|---|---|
| **S1** keine Risk-Limits | Menge je Order, Nominal (Menge × Preis), Order-Rate je Minute | `OrderGuard.Check` |
| **S2** kein Account-Allowlist | explizite Kontenliste; leere Liste = kein Konto. Zusätzlich `SimOnly`: alles, was nicht eindeutig Simulation ist, gilt als live | `OrderGuardPolicy.AllowedAccounts`, `Nt8HostAdapter.IstSimKonto` |
| **S3** kein Kill-Switch | `Halt(reason)` / `Resume()`; Not-Aus wird **zuerst** geprüft, vor allen anderen Regeln | `OrderGuard.Halt` |
| **S4** keine Idempotenz | zwei Schichten: Kennungsregister im Guard (im selben Schritt wie die Freigabe) **und** Abgleich gegen `Account.Orders` in NT8, weil das Register einen Neustart nicht überlebt | `OrderGuard._ledger`, `Nt8HostAdapter.SubmitOrder` |
| S5 Bracket-Seite | Stop/Ziel müssen auf der richtigen Seite des Einstiegs liegen; Market-Order mit Schutz wird abgewiesen, weil die Seite dann nicht prüfbar ist | `OrderGuard.PruefeBracket` |
| S6 Audit-Trail | jede Entscheidung mit Zeit, Kennung, Konto und Grund; gedeckelt, damit es kein Speicherleck wird | `OrderGuard._audit` |

Grundzustand: `OrderGuardPolicy.FailClosed()` — `Enabled = false`, keine Konten. **Ein frisch
installiertes Add-on sendet keine Order, nur weil es läuft.**

## 2. Beleg

```
Selbsttest (Linux, .NET 8)              127 Prüfungen grün, 0 Fehler   (vorher 102, +25 für WP-04)
net48-Build auf dem Windows-Host        0 Fehler, beide DLLs erzeugt
                                        (Core net48 + QrilConnector.Nt8)
```

Die 25 neuen Prüfungen decken jede Regel einzeln ab, inklusive der Fälle, die man gern vergisst:
abgewiesene Order wird **nicht** als Kennung verbucht; nach `Resume` ist der Kanal wieder offen;
das Ratelimit öffnet nach 61 Sekunden wieder; das Kennungsregister bleibt gedeckelt.

Der net48-Build lief auf dem Zielsystem in einem eigenen Scratch-Verzeichnis (danach gelöscht);
NinjaTrader lief dabei ununterbrochen weiter (1 Prozess vorher, 1 nachher). Kein DLL-Tausch, kein
Neustart, keine Änderung an der laufenden Strecke.

## 3. Zwei Befunde, die nur der echte Build liefert

1. **`Account.Provider` ist kein `string`.** Der erste Wurf schrieb `konto.Provider ?? string.Empty`
   → `CS0019`. Auf Linux wäre das nie aufgefallen, weil der Add-on dort nicht kompiliert. Jetzt
   `Convert.ToString(konto.Provider)`, mit Kommentar, damit es niemand „zurückvereinfacht".
   Genau dafür ist die Regel „keine geratene Plattform-API" da — sie hat hier 30 Sekunden gekostet
   statt eines Feldausfalls.
2. **`Account.CreateOrder(...)` ist als veraltet markiert** (`CS0612`, 3 Aufrufe). Kein Fehler,
   aber ein Hinweis auf eine neuere Signatur. Das gehört in WP-15 (Ordermatrix), nicht in eine
   Sicherheitskorrektur — eine API-Umstellung im selben Schritt würde den getesteten Pfad
   ungetestet machen.

## 4. Was ausdrücklich **nicht** geschlossen ist

| Offen | Warum es offen bleibt |
|---|---|
| Policy kommt noch nicht aus der Konfiguration | Der Guard ist fail-closed verdrahtet; woher Allowlist und Limits kommen (Datei, API, UI), ist eine Produktentscheidung für WP-07/WP-14 |
| Kein End-to-End-Ordertest gegen ein echtes SIM-Konto | Braucht eine Sitzung am Zielsystem mit Orderfreigabe; gehört in WP-15 mit der Ordermatrix aus §17.3 |
| Cancel und Modify sind ungeprüft | Die Wache sitzt im Submit. Ein Storno/Change braucht andere Regeln (kein Limit, aber Audit) — eigener Schritt |
| Reconciliation nach unklarem Status | Weiterhin serverseitig; für OpenBridge ohne Server ein eigener Baustein (WP-15) |
| Live-Konto-Freigabe im Doppelbeschluss | `SimOnly` ist ein Schalter, keine Zwei-Personen-Freigabe. Bewusst: erst SIM, dann sieht man weiter |

## 5. Verhaltensänderung — und was sie für die laufende QRIL-Strecke bedeutet

Mit diesem Branch lehnt das Add-on **jede** Order ab, bis eine Policy gesetzt ist. Das ist für
OpenBridge richtig (SIM-Default, kein stiller Schreibpfad) und es ist **keine** Eigenschaft, die in
die QRIL-Produktionslinie zurückwandern darf, ohne dass dort eine Policy konfiguriert wird.

Deshalb: eigener Branch, kein Merge, kein Deployment. Die QRIL-Strecke läuft weiter aus dem
internen Repository; dieser Baum ist das Produkt, nicht die Produktion.

## 6. Nächster Schritt in diesem Bereich

1. Policy-Quelle festlegen (Konfigurationsdatei des Agenten, nicht des Add-ons) — WP-07.
2. Cancellation/Modify unter dieselbe Wache ziehen.
3. SIM-Ordermatrix §17.3 als Abnahme, auf dem Zielsystem, mit Belegen.
4. Erst danach: schreibender Build, und auch dann nur SIM.
