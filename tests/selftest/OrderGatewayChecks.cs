// Selbsttest der Policy-Datei, des Dry-Runs und des Flattens — die drei Teile aus
// OB-07, die ohne NinjaTrader prüfbar sind.
//
// Der wichtigste Punkt ist die FIXTURE: `packages/data-contracts/policies/order-policy.example.json`
// wird von der Python-Seite (`qril_connect.policy.canonical_bytes`) erzeugt und hier gelesen.
// Stimmen beide überein, ist der Dateivertrag nicht beschrieben, sondern belegt — und zwar in
// den Bytes, die der Betreiber auf der Maschine hat.
//
// Was hier NICHT belegt wird: der echte NT8-Send. Der Sender ist ein Delegat, im Test ein Zähler.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using QrilConnector.Core;

namespace QrilConnector.SelfTest
{
    internal static class OrderGatewayChecks
    {
        private static int _fehler;

        private static void Check(string name, bool ok, string? detail = null)
        {
            if (ok) { Console.WriteLine($"  ok   {name}"); return; }
            _fehler++;
            Console.WriteLine($"  FAIL {name}{(detail is null ? "" : " — " + detail)}");
        }

        /// <summary>Das Repo-Verzeichnis, aus dem Build-Verzeichnis heraus gesucht.</summary>
        private static string? RepoRoot()
        {
            DirectoryInfo? dir = new DirectoryInfo(AppContext.BaseDirectory);
            while (dir != null)
            {
                if (Directory.Exists(Path.Combine(dir.FullName, "packages", "data-contracts", "schema")))
                    return dir.FullName;
                dir = dir.Parent;
            }
            return null;
        }

        private static string Json(string body) => body;

        public static int Run()
        {
            Console.WriteLine("\nOrder-Policy, Dry-Run und Flatten (OB-07)");

            PolicyDatei();
            DryRun();
            PolicyWechsel();
            Bestellweg();
            Flatten();

            return _fehler;
        }

        // ── Die Datei ────────────────────────────────────────────────────────────
        private static void PolicyDatei()
        {
            // Fehlende Datei ist kein Fehler, sondern der fail-closed Grundzustand.
            OrderPolicyLoad fehlt = OrderPolicyFile.Load(Path.Combine(Path.GetTempPath(),
                "qcn-gibt-es-nicht-" + Guid.NewGuid().ToString("N") + ".json"));
            Check("fehlende Policy-Datei: Status 'missing'", fehlt.Status == "missing", fehlt.Status);
            Check("fehlende Policy-Datei: Orders aus", !fehlt.Policy.Enabled);
            Check("fehlende Policy-Datei: keine Konten", fehlt.Policy.AllowedAccounts.Count == 0);

            // Die Fixture, die die Python-Seite schreibt.
            string? wurzel = RepoRoot();
            string? pfad = wurzel == null
                ? null
                : Path.Combine(wurzel, "packages", "data-contracts", "policies", "order-policy.example.json");
            Check("Fixture gefunden (packages/data-contracts/policies)", pfad != null && File.Exists(pfad), pfad);
            if (pfad != null && File.Exists(pfad))
            {
                OrderPolicyLoad geladen = OrderPolicyFile.Load(pfad);
                string details = geladen.Status + ": " + string.Join(" | ", geladen.Errors);
                Check("Python-Fixture wird gelesen", geladen.Ok, details);
                Check("Fixture: Schema 1", geladen.Policy.MaxQuantity == 5m, geladen.Policy.MaxQuantity.ToString(CultureInfo.InvariantCulture));
                Check("Fixture: ein Konto (Sim101)", geladen.Policy.AllowedAccounts.Count == 1
                      && geladen.Policy.AllowedAccounts.Contains("Sim101"));
                Check("Fixture: dry_run = true", geladen.Policy.DryRun);
                Check("Fixture: sim_only = true", geladen.Policy.SimOnly);
                Check("Fixture: max_notional 5000", geladen.Policy.MaxNotional == 5000m);
                Check("Fixture: enabled = false", !geladen.Policy.Enabled);
            }

            // Jeder Fehler führt zu fail-closed, nicht zu „nahezu gültig".
            OrderPolicyLoad unbekannt = OrderPolicyFile.ParseText(Json("{\"schema\":1,\"enabled\":true,\"allowed_accounts\":[\"Sim101\"],\"max_notinal\":100}"));
            Check("unbekannter Schlüssel: invalid", unbekannt.Status == "invalid", unbekannt.Status);
            Check("unbekannter Schlüssel: wird benannt",
                  unbekannt.Errors.Any(e => e.Contains("max_notinal")), string.Join(" | ", unbekannt.Errors));
            Check("unbekannter Schlüssel: fail-closed", !unbekannt.Policy.Enabled);

            OrderPolicyLoad typ = OrderPolicyFile.ParseText(Json("{\"schema\":1,\"enabled\":\"true\"}"));
            Check("enabled als Zeichenkette: invalid", typ.Status == "invalid", typ.Status);

            OrderPolicyLoad schema = OrderPolicyFile.ParseText(Json("{\"schema\":2,\"enabled\":false}"));
            Check("Schema 2: invalid", schema.Status == "invalid", schema.Status);

            OrderPolicyLoad ohneKonten = OrderPolicyFile.ParseText(Json("{\"schema\":1,\"enabled\":true}"));
            Check("enabled ohne allowed_accounts: invalid", ohneKonten.Status == "invalid", ohneKonten.Status);

            OrderPolicyLoad menge = OrderPolicyFile.ParseText(Json("{\"schema\":1,\"max_quantity\":0}"));
            Check("max_quantity 0: invalid", menge.Status == "invalid", menge.Status);

            OrderPolicyLoad kaputt = OrderPolicyFile.ParseText("{ das ist kein json");
            Check("kaputtes JSON: invalid", kaputt.Status == "invalid", kaputt.Status);

            OrderPolicyLoad kontoTyp = OrderPolicyFile.ParseText(Json("{\"schema\":1,\"allowed_accounts\":\"Sim101\"}"));
            Check("allowed_accounts als Zeichenkette: invalid", kontoTyp.Status == "invalid", kontoTyp.Status);

            // Fehlende Schlüssel nehmen die fail-closed Vorgaben an.
            OrderPolicyLoad minimal = OrderPolicyFile.ParseText(Json("{\"schema\":1}"));
            Check("minimales Dokument ist gültig", minimal.Ok, string.Join(" | ", minimal.Errors));
            Check("minimal: Orders aus", !minimal.Policy.Enabled);
            Check("minimal: Dry-Run an", minimal.Policy.DryRun);
            Check("minimal: SimOnly an", minimal.Policy.SimOnly);
        }

        // ── Der Dry-Run ──────────────────────────────────────────────────────────
        private static OrderGuardPolicy Politik(bool dryRun, bool enabled = true)
        {
            OrderGuardPolicy p = new OrderGuardPolicy
            {
                Enabled = enabled,
                DryRun = dryRun,
                SimOnly = true,
                MaxQuantity = 3m,
                MaxNotional = 10000m,
                MaxOrdersPerMinute = 100
            };
            p.AllowedAccounts.Add("Sim101");
            return p;
        }

        private static OrderIntentView Order(string id, decimal menge = 1m, decimal preis = 100m)
            => new OrderIntentView
            {
                AccountId = "Sim101",
                InstrumentId = "CME_MINI:MNQ 12-26",
                Side = "BUY",
                OrderType = preis > 0 ? "LIMIT" : "MARKET",
                ClientOrderId = id,
                Quantity = menge,
                Price = preis,
                IsSimAccount = true
            };

        private static void DryRun()
        {
            DateTime jetzt = new DateTime(2026, 11, 24, 12, 0, 0, DateTimeKind.Utc);
            OrderGuard wache = new OrderGuard(Politik(dryRun: true), () => jetzt);

            OrderDecision d = wache.Check(Order("d1"));
            Check("Dry-Run: Urteil ist DryRun", d.Code == GuardCode.DryRun, d.Code.ToString());
            Check("Dry-Run: nicht senden", !d.Allowed);
            Check("Dry-Run: würde senden", d.WouldSend);
            Check("Dry-Run: Kennung NICHT verbucht", !wache.Seen("d1"));
            Check("Dry-Run: Protokoll nennt das Urteil",
                  wache.Audit.Any(a => a.Code == GuardCode.DryRun && a.ClientOrderId == "d1"));

            // Ein Dry-Run darf die echte Order danach nicht blockieren.
            for (int n = 0; n < 120; n++) wache.Check(Order("dry-" + n.ToString(CultureInfo.InvariantCulture)));
            wache.UpdatePolicy(Politik(dryRun: false));
            OrderDecision echt = wache.Check(Order("d1"));
            Check("nach dem Dry-Run ist das Ratelimit unverbraucht", echt.Allowed, echt.ToString());
            Check("nach dem Dry-Run ist die Kennung frei", wache.Seen("d1"));

            // Regeln gelten im Dry-Run genauso: ein Dry-Run, der alles durchwinkt, wäre eine Attrappe.
            OrderGuard trocken = new OrderGuard(Politik(dryRun: true), () => jetzt);
            Check("Dry-Run prüft die Menge", trocken.Check(Order("d2", menge: 4m)).Code == GuardCode.QuantityLimit);
            Check("Dry-Run prüft das Konto",
                  trocken.Check(new OrderIntentView { AccountId = "Live-9", ClientOrderId = "d3", Quantity = 1m, Price = 10m }).Code == GuardCode.AccountNotAllowed);
        }

        // ── Policy-Wechsel in dieselbe Wache ─────────────────────────────────────
        private static void PolicyWechsel()
        {
            DateTime jetzt = new DateTime(2026, 11, 24, 12, 0, 0, DateTimeKind.Utc);
            OrderGuard wache = new OrderGuard(Politik(dryRun: false), () => jetzt);
            Check("erste Order erlaubt", wache.Check(Order("w1")).Allowed);

            wache.Halt("Not-Aus im Test");
            wache.UpdatePolicy(Politik(dryRun: false));

            OrderDecision nachReload = wache.Check(Order("w2"));
            Check("Policy-Reload hebt den Not-Aus NICHT auf", nachReload.Code == GuardCode.KillSwitch, nachReload.ToString());
            Check("Policy-Reload behält das Kennungsregister", wache.Seen("w1"));

            wache.Resume();
            wache.UpdatePolicy(Politik(dryRun: false, enabled: false));
            Check("Policy-Reload kann abschalten",
                  wache.Check(Order("w3")).Code == GuardCode.OrdersDisabled);

            wache.UpdatePolicy(Politik(dryRun: false));
            Check("und wieder einschalten (ohne Neustart)", wache.Check(Order("w4")).Allowed);

            // Datei-Wächter: nur bei Änderung neu lesen, Verschwinden ist eine Änderung.
            string datei = Path.Combine(Path.GetTempPath(), "qcn-watch-" + Guid.NewGuid().ToString("N") + ".json");
            try
            {
                OrderPolicyWatcher waechter = new OrderPolicyWatcher(datei);
                OrderPolicyLoad? erster = waechter.Poll();
                Check("Wächter: fehlende Datei wird gemeldet", erster != null && erster.Status == "missing");
                Check("Wächter: unverändert → null", waechter.Poll() == null);

                File.WriteAllText(datei, "{\"schema\":1,\"enabled\":true,\"allowed_accounts\":[\"Sim101\"],\"dry_run\":false,\"max_quantity\":2}");
                OrderPolicyLoad? zweiter = waechter.Poll();
                Check("Wächter: neue Datei wird gelesen", zweiter != null && zweiter.Ok, zweiter?.Status ?? "null");
                Check("Wächter: Werte stehen", (zweiter?.Policy.Enabled ?? false) && zweiter!.Policy.MaxQuantity == 2m);
                Check("Wächter: danach wieder ruhig", waechter.Poll() == null);

                File.Delete(datei);
                OrderPolicyLoad? dritter = waechter.Poll();
                Check("Wächter: gelöschte Datei → missing (fail-closed)",
                      dritter != null && dritter.Status == "missing" && !dritter.Policy.Enabled);
            }
            finally
            {
                try { File.Delete(datei); } catch { }
            }
        }

        // ── Bestellweg ───────────────────────────────────────────────────────────
        private static void Bestellweg()
        {
            DateTime jetzt = new DateTime(2026, 11, 24, 12, 0, 0, DateTimeKind.Utc);

            // Kein Sender verdrahtet: die Order ist nicht draussen, und das wird gesagt.
            OrderGateway ohneSender = new OrderGateway(Geladen(Politik(dryRun: false)), null, () => jetzt);
            OrderDecision keine = ohneSender.Submit(Order("g1"));
            Check("ohne Sender: HostRefused", keine.Code == GuardCode.HostRefused, keine.ToString());
            Check("ohne Sender: nichts gesendet", ohneSender.Sent == 0);

            int gesendet = 0;
            List<string> gesehen = new List<string>();
            OrderGateway tor = new OrderGateway(Geladen(Politik(dryRun: false)), o =>
            {
                gesendet++;
                gesehen.Add(o.ClientOrderId);
                return true;
            }, () => jetzt);

            Check("Submit sendet bei Allow", tor.Submit(Order("g2")).Allowed);
            Check("Submit hat genau einmal gesendet", gesendet == 1, gesendet.ToString(CultureInfo.InvariantCulture));
            Check("Submit: Kennung am Sender", gesehen.Count == 1 && gesehen[0] == "g2");

            OrderDecision doppelt = tor.Submit(Order("g2"));
            Check("Submit: Doppel wird nicht gesendet", doppelt.Code == GuardCode.DuplicateClientOrderId && gesendet == 1);

            // Der Host lehnt ab: für den Aufrufer ist das kein Allow.
            OrderGateway ablehnend = new OrderGateway(Geladen(Politik(dryRun: false)), _ => false, () => jetzt);
            OrderDecision host = ablehnend.Submit(Order("g3"));
            Check("NT8 lehnt ab: HostRefused", host.Code == GuardCode.HostRefused, host.ToString());
            Check("NT8 lehnt ab: Zähler", ablehnend.RefusedByHost == 1 && ablehnend.Sent == 0);
            Check("NT8 lehnt ab: Protokoll trägt die Zeile",
                  ablehnend.Guard.Audit.Any(a => a.Code == GuardCode.HostRefused && a.ClientOrderId == "g3"));

            // Der Sender wirft: dieselbe Antwort, kein Absturz.
            OrderGateway werfend = new OrderGateway(Geladen(Politik(dryRun: false)),
                _ => throw new InvalidOperationException("Verbindung weg"), () => jetzt);
            OrderDecision geworfen = werfend.Submit(Order("g4"));
            Check("Sender wirft: HostRefused statt Ausnahme", geworfen.Code == GuardCode.HostRefused, geworfen.ToString());
            Check("Sender wirft: nichts gesendet", werfend.Sent == 0);

            // Dry-Run am Gateway: der Sender wird nie gerufen.
            int trockenGesendet = 0;
            OrderGateway trocken = new OrderGateway(Geladen(Politik(dryRun: true)), _ => { trockenGesendet++; return true; }, () => jetzt);
            OrderDecision trockenUrteil = trocken.Submit(Order("g5"));
            Check("Gateway im Dry-Run: DryRun-Urteil", trockenUrteil.Code == GuardCode.DryRun);
            Check("Gateway im Dry-Run: Sender blieb unbenutzt", trockenGesendet == 0 && trocken.Sent == 0);

            // Reload auf eine kaputte Datei schaltet ab, nicht halb an.
            string kaputt = Path.Combine(Path.GetTempPath(), "qcn-policy-" + Guid.NewGuid().ToString("N") + ".json");
            File.WriteAllText(kaputt, "{ \"schema\": 1, \"enabled\": true, \"max_quantity\": \"viel\" }");
            try
            {
                OrderGateway ladend = new OrderGateway(Geladen(Politik(dryRun: false)), _ => true, () => jetzt);
                OrderPolicyLoad nachher = ladend.ReloadPolicy(kaputt);
                Check("Reload auf kaputte Datei: invalid", nachher.Status == "invalid", nachher.Status);
                Check("Reload auf kaputte Datei: Orders aus",
                      ladend.Submit(Order("g6")).Code == GuardCode.OrdersDisabled);
            }
            finally
            {
                try { File.Delete(kaputt); } catch { }
            }
        }

        private static OrderPolicyLoad Geladen(OrderGuardPolicy politik)
            => new OrderPolicyLoad("ok", "(test)", politik, Array.Empty<string>());

        // ── Flatten ──────────────────────────────────────────────────────────────
        private static void Flatten()
        {
            DateTime jetzt = new DateTime(2026, 11, 24, 12, 0, 0, DateTimeKind.Utc);
            int gesendet = 0;
            List<string> kennungen = new List<string>();
            OrderGateway tor = new OrderGateway(Geladen(Politik(dryRun: false)), o =>
            {
                gesendet++;
                kennungen.Add(o.ClientOrderId);
                return true;
            }, () => jetzt);

            List<PositionView> positionen = new List<PositionView>
            {
                new PositionView { AccountId = "Sim101", InstrumentId = "MNQ 12-26", Quantity = 2m },
                new PositionView { AccountId = "Sim101", InstrumentId = "MES 12-26", Quantity = -1m },
                new PositionView { AccountId = "Sim101", InstrumentId = "NQ 12-26", Quantity = 0m },
            };
            List<WorkingOrderView> arbeitend = new List<WorkingOrderView>
            {
                new WorkingOrderView { AccountId = "Sim101", InstrumentId = "MNQ 12-26", OrderId = "77",
                                       ClientOrderId = "c-77", Side = "SELL", Quantity = 1m },
            };

            FlattenPlan plan = tor.PlanFlatten(positionen, arbeitend);
            Check("Flatten: zwei Schliessungen (Position 0 ist kein Schritt)", plan.Closes.Count() == 2, plan.Closes.Count().ToString(CultureInfo.InvariantCulture));
            Check("Flatten: ein Storno", plan.Cancels.Count() == 1);
            Check("Flatten: Storno steht VOR den Schliessungen",
                  plan.Steps.Count > 0 && plan.Steps[0].Kind == FlattenStepKind.Cancel);
            Check("Flatten: Storno ohne Wachen-Urteil", plan.Steps[0].Decision == null);

            FlattenStep lang = plan.Closes.First(s => s.InstrumentId == "MNQ 12-26");
            FlattenStep kurz = plan.Closes.First(s => s.InstrumentId == "MES 12-26");
            Check("Flatten: Long 2 wird mit SELL 2 geschlossen", lang.Side == "SELL" && lang.Quantity == 2m,
                  lang.ToString());
            Check("Flatten: Short 1 wird mit BUY 1 geschlossen", kurz.Side == "BUY" && kurz.Quantity == 1m,
                  kurz.ToString());
            Check("Flatten: Plan ist vollständig erlaubt", plan.Complete);

            // Determinismus: derselbe Zustand ergibt dieselben Kennungen.
            FlattenPlan zweiter = tor.PlanFlatten(positionen, arbeitend);
            Check("Flatten: Kennungen sind deterministisch",
                  plan.Closes.Select(s => s.ClientOrderId).SequenceEqual(zweiter.Closes.Select(s => s.ClientOrderId)),
                  string.Join(",", plan.Closes.Select(s => s.ClientOrderId)));

            FlattenExecution lauf = tor.ExecuteFlatten(plan);
            Check("Flatten: zwei Orders gesendet", gesendet == 2, gesendet.ToString(CultureInfo.InvariantCulture));
            Check("Flatten: Storno wird gezählt, nicht gesendet", lauf.Cancelled == 1 && lauf.Closed == 2);
            Check("Flatten: Kennungen tragen 'flatten-'", kennungen.All(k => k.StartsWith("flatten-", StringComparison.Ordinal)));

            // Zweiter Lauf mit unveränderter Position: Doppel, keine zweite Schliessung.
            FlattenExecution wieder = tor.ExecuteFlatten(tor.PlanFlatten(positionen, arbeitend));
            Check("Flatten: zweiter Lauf schliesst nicht doppelt", gesendet == 2, gesendet.ToString(CultureInfo.InvariantCulture));
            Check("Flatten: zweiter Lauf meldet die Blocker", wieder.Blocked == 2, wieder.Blocked.ToString(CultureInfo.InvariantCulture));

            // Position über der Grenze: gemeldet, nicht still zerlegt.
            List<PositionView> gross = new List<PositionView>
            {
                new PositionView { AccountId = "Sim101", InstrumentId = "MNQ 12-26", Quantity = 9m },
            };
            FlattenPlan zuGross = tor.PlanFlatten(gross, null);
            Check("Flatten über max_quantity: nicht vollständig", !zuGross.Complete);
            Check("Flatten über max_quantity: genau EIN Schritt (nicht zerlegt)", zuGross.Closes.Count() == 1);
            Check("Flatten über max_quantity: MengeLimit genannt",
                  zuGross.Blocked.Single().Decision?.Code == GuardCode.QuantityLimit);

            // Dry-Run: Plan wird gezeigt, nichts gesendet.
            int vorher = gesendet;
            OrderGateway trocken = new OrderGateway(Geladen(Politik(dryRun: true)), o => { gesendet++; return true; }, () => jetzt);
            FlattenExecution trockenLauf = trocken.ExecuteFlatten(trocken.PlanFlatten(positionen, arbeitend));
            Check("Flatten im Dry-Run: nichts gesendet", gesendet == vorher);
            Check("Flatten im Dry-Run: als blockiert gezählt", trockenLauf.Closed == 0 && trockenLauf.Blocked == 2);

            // Ohne Freigabe: Flatten ist keine Hintertür.
            OrderGateway zu = new OrderGateway(OrderPolicyLoad.Invalid("(test)", new[] { "abgeschaltet" }), _ => { gesendet++; return true; }, () => jetzt);
            FlattenExecution zuLauf = zu.ExecuteFlatten(zu.PlanFlatten(positionen, arbeitend));
            Check("Flatten ohne Freigabe: nichts gesendet", gesendet == vorher && zuLauf.Closed == 0);
            Check("Flatten ohne Freigabe: OrdersDisabled",
                  zu.PlanFlatten(positionen, arbeitend).Blocked.All(s => s.Decision?.Code == GuardCode.OrdersDisabled));
        }
    }
}
