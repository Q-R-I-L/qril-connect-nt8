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

---

## 7. Nachtrag 2026-11-24 — S7 und S8 geschlossen (Branch `wp/wp-19-order-gateway-rest`)

**Nicht gemergt.** Regel 6 des Auftraggebers: Orderausführung und Sicherheitsarchitektur brauchen
eine Freigabe vor dem Merge. Der Branch liegt gepusht, die Entscheidung liegt beim Betreiber.

| Befund | Schließung | Beleg |
|---|---|---|
| **S7** kein Dry-Run | `OrderGuardPolicy.DryRun`, **Standard `true`**; eigenes Urteil `GuardCode.DryRun`; `OrderDecision.WouldSend` trennt „würde senden" von „darf senden". Der Dry-Run verbucht **nichts**: keine Kennung, kein Ratelimit — sonst blockierte die Vorschau die echte Order danach. | 10 Selbsttest-Prüfungen (Urteil, Protokoll, Kennung frei, Ratelimit unverbraucht, Regeln greifen im Dry-Run genauso) |
| **S8** kein lokales Flatten | `OrderGateway.PlanFlatten` / `ExecuteFlatten`: erst Stornos, dann je Position **eine** glattstellende Market-Order, jede durch die Wache. Kennung aus dem Inhalt, nicht aus der Uhr. Position über `max_quantity` wird **abgelehnt und benannt**, nicht still zerlegt. Pläne laufen über `OrderGuard.Preview` (urteilt, verbucht nichts), die Ausführung über `Submit`. | 14 Selbsttest-Prüfungen (Seiten, Storno zuerst, Determinismus, Doppelklick, Grenzfall, Dry-Run, ohne Freigabe) |

**Policy-Quelle (der dritte offene Punkt aus §4)** ist entschieden und gebaut: eine Datei beim
**Agenten** (`QRCONNECT_POLICY`, sonst `<state>/policy.json`; unter Windows
`%LOCALAPPDATA%\qril-connect\policy.json`). Das Add-on liest sie nur. Geschrieben wird sie mit
`qrconnect guard write` — ein deklarierter Schlüsselsatz, Typ- und Bereichsprüfung, unbekannte
Schlüssel sind Fehler, Modus 0600. Die Beispieldatei
`packages/data-contracts/policies/order-policy.example.json` ist die **gemeinsame Fixture**:
Python schreibt genau diese Bytes (`tests/test_policy.py`), der .NET-Selbsttest liest sie.

Der Reload läuft **in dieselbe Wache** (`UpdatePolicy`): Kennungsregister und Not-Aus überleben.
Eine neue Wache hätte beide vergessen — nach einem Reload wäre eine doppelte Order wieder möglich
und ein Not-Aus still aufgehoben. `OrderPolicyWatcher` liest nur bei Änderung (ein `stat` je Order),
eine gelöschte Datei zählt als Änderung und schaltet ab.

### Was ausdrücklich weiter offen ist

- **`net48`-Build der Add-on-Verdrahtung.** `Nt8HostAdapter` liest die Policy jetzt beim Start und
  vor jedem Submit — auf Linux ist das nicht kompilierbar (23× CS0234/CS0246 ohne NT8-Assemblies).
  Bis zum Build auf dem Windows-Host ist diese Änderung **unbelegt**; sie steht so in
  `KNOWN_LIMITATIONS.md`.
- **Kein Auslöser für Flatten in NT8.** Der Plan ist geprüft, es gibt aber weder Menüpunkt noch
  Pipe-Kommando, der ihn aufruft.
- **Cancel/Modify** bleiben außerhalb der Wache (eigene Regeln, eigener Schritt).
- **SIM-Ordermatrix §17.3** und der Live-Lauf: Zielsystem, Betreiberentscheidung.
