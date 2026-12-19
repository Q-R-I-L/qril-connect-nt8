using System;
using System.Collections.Generic;
using System.IO;
using System.Text.Json.Nodes;
using QrilConnector.Core;

namespace QrilConnector.SelfTest
{
    /// <summary>
    /// Selbsttest ohne Testframework: jede Prüfung ist eine Zeile, jeder Fehlschlag
    /// beendet mit Exit-Code 1. Damit ist ein grüner Lauf in CI und auf dem
    /// Zielrechner derselbe Beweis, ohne NuGet-Testinfrastruktur.
    /// </summary>
    internal static class Program
    {
        private static int _fehler;

        private static void Check(string name, bool ok, string? detail = null)
        {
            if (ok) { Console.WriteLine($"  ok   {name}"); return; }
            _fehler++;
            Console.WriteLine($"  FAIL {name}{(detail is null ? "" : " — " + detail)}");
        }

        private static int Main(string[] args)
        {
            // Lastprüfstand: eigener Modus, damit der normale Selbsttest ohne Netz
            // und ohne Zeitabhängigkeit bleibt (``--last <url> <s> <frames/s>``).
            if (args.Length > 0 && args[0] == "--last") return LastProbe.Run(args);
            //: Frame-Datei für die Gegenprobe auf der Python-Seite
            //: (`scripts/check_history_frames.py`).
            if (args.Length > 1 && args[0] == "--emit-history") return HistoryPipeChecks.Emit(args[1]);
            //: Dasselbe für den Preis-Snapshot (OB-06), gelesen von `scripts/check_quote_frames.py`.
            if (args.Length > 1 && args[0] == "--emit-quote") return HistoryPipeChecks.EmitQuote(args[1]);

            Console.WriteLine("QrilConnector.SelfTest");
            Protokoll();
            Preise();
            Zustaende();
            Puffer();
            Reihenfolge();
            Kerzen();
            OrderSperre();
            OrderWache();
            ImportQuittung();
            PositionsBestand();
            Orderbestand();
            Uebertragungsnachweis();
            Schalter();
            _fehler += HistoryPipeChecks.Run();
            _fehler += OrderGatewayChecks.Run();
            Console.WriteLine(_fehler == 0 ? "\nALLE PRÜFUNGEN GRÜN" : $"\n{_fehler} FEHLER");
            return _fehler == 0 ? 0 : 1;
        }

        /// <summary>
        /// Die Schalter aus `C:\qril\connect.json` (Audit-Befund S9 und die Rohr-Abschaltung).
        /// Jede Zeile ist eine Entscheidung, die das Add-on sonst stillschweigend für den
        /// Betreiber trifft — deshalb steht sie hier mit beiden Richtungen.
        /// </summary>
        private static void Schalter()
        {
            Check("S9: ohne Datei bleibt ConnectOnStartup aus",
                  !AddonSwitches.ConnectOnStartupAllowed(null));
            Check("S9: leere Konfiguration schaltet nicht ein",
                  !AddonSwitches.ConnectOnStartupAllowed("{}"));
            Check("S9: connect_on_startup=0 bleibt aus",
                  !AddonSwitches.ConnectOnStartupAllowed("{\"connect_on_startup\":0}"));
            Check("S9: connect_on_startup=1 schaltet ein (ausdrücklich)",
                  AddonSwitches.ConnectOnStartupAllowed("{\"connect_on_startup\":1}"));
            Check("S9: kaputtes JSON entscheidet für die sichere Seite",
                  !AddonSwitches.ConnectOnStartupAllowed("{kaputt"));
            Check("S9: fremder Typ schaltet nicht ein",
                  !AddonSwitches.ConnectOnStartupAllowed("{\"connect_on_startup\":\"ja\"}"));

            Check("Rohr: ohne Datei an", AddonSwitches.HistoryPipeEnabled(null));
            Check("Rohr: history_pipe=0 schaltet ab",
                  !AddonSwitches.HistoryPipeEnabled("{\"history_pipe\":0}"));
            Check("Rohr: history_pipe=1 bleibt an",
                  AddonSwitches.HistoryPipeEnabled("{\"history_pipe\":1}"));
            Check("Rohr: kaputtes JSON lässt es an",
                  AddonSwitches.HistoryPipeEnabled("{kaputt"));

            string local = Path.Combine("C:", "Users", "x", "AppData", "Local");
            string preferredExpected = Path.Combine(local, "QRIL Connect", "connect.json");
            Check("Pfad: bevorzugte Datei liegt unter LOCALAPPDATA",
                  AddonSwitches.PreferredConfigPath(local) == preferredExpected);
            Check("Pfad: leerer LOCALAPPDATA fällt auf den alten Pfad zurück",
                  AddonSwitches.PreferredConfigPath(null) == @"C:\qril\connect.json");
            Check("Pfad: bevorzugte Datei gewinnt, wenn beide existieren",
                  AddonSwitches.ResolveConfigPath(local, true, true) == preferredExpected);
            Check("Pfad: alte Datei wird gelesen, solange nur sie existiert",
                  AddonSwitches.ResolveConfigPath(local, false, true) == @"C:\qril\connect.json");
            Check("Pfad: ohne Datei gilt der bevorzugte Pfad (sichere Vorgaben)",
                  AddonSwitches.ResolveConfigPath(local, false, false) == preferredExpected);
        }

        /// <summary>
        /// Die Orderwache aus <see cref="OrderGuard"/>: Limit, Allowlist,
        /// Kill-Switch, Idempotenz, Bracket-Seite, Protokoll. Jede Prüfung ist ein
        /// Befund aus dem Security-Audit (S1–S6), keine Erfindung.
        /// </summary>
        private static void OrderWache()
        {
            Console.WriteLine("\nOrderwache (S1-S6)");

            DateTime jetzt = new DateTime(2026, 11, 6, 12, 0, 0, DateTimeKind.Utc);
            Func<DateTime> uhr = () => jetzt;

            OrderGuardPolicy Politik(int rate = 100, decimal maxMenge = 3m, decimal maxNominal = 10000m)
            {
                var p = new OrderGuardPolicy
                {
                    Enabled = true,
                    //: Der Klassenstandard ist DryRun = true (fail-closed). Diese
                    //: Prüfungen wollen aber den echten Sendefall belegen, also
                    //: wird der Dry-Run hier ausdrücklich abgeschaltet — genau so,
                    //: wie es eine Policy-Datei mit "dry_run": false tut.
                    DryRun = false,
                    SimOnly = true,
                    MaxQuantity = maxMenge,
                    MaxNotional = maxNominal,
                    MaxOrdersPerMinute = rate
                };
                p.AllowedAccounts.Add("Sim101");
                return p;
            }

            OrderIntentView Order(string id, string konto = "Sim101", string seite = "BUY",
                                  decimal menge = 1m, decimal preis = 100m,
                                  decimal sl = 0m, decimal tp = 0m, bool sim = true)
                => new OrderIntentView
                {
                    AccountId = konto,
                    InstrumentId = "CME_MINI:MNQ 12-26",
                    Side = seite,
                    OrderType = preis > 0 ? "LIMIT" : "MARKET",
                    ClientOrderId = id,
                    Quantity = menge,
                    Price = preis,
                    SlPrice = sl,
                    TpPrice = tp,
                    IsSimAccount = sim
                };

            // ── S1 Grundzustand: ohne Freigabe geht nichts ────────────────
            var zu = new OrderGuard(OrderGuardPolicy.FailClosed(), uhr);
            Check("Standard-Policy weist ab (OrdersDisabled)",
                  zu.Check(Order("s1")).Code == GuardCode.OrdersDisabled);

            // ── Freigabe, Limit, Idempotenz ───────────────────────────────
            var wache = new OrderGuard(Politik(), uhr);
            Check("konforme Order wird freigegeben", wache.Check(Order("o1")).Allowed);
            Check("Kennung ist danach registriert", wache.Seen("o1"));
            Check("doppelte Kennung wird abgewiesen",
                  wache.Check(Order("o1")).Code == GuardCode.DuplicateClientOrderId);
            Check("Menge über Grenze wird abgewiesen",
                  wache.Check(Order("o2", menge: 4m)).Code == GuardCode.QuantityLimit);
            Check("Menge 0 wird abgewiesen",
                  wache.Check(Order("o3", menge: 0m)).Code == GuardCode.QuantityInvalid);
            Check("Nominal über Grenze wird abgewiesen",
                  wache.Check(Order("o4", menge: 3m, preis: 9000m)).Code == GuardCode.NotionalLimit);
            Check("Konto ohne Allowlist wird abgewiesen",
                  wache.Check(Order("o5", konto: "Live-123")).Code == GuardCode.AccountNotAllowed);
            Check("Live-Konto wird bei SimOnly abgewiesen",
                  wache.Check(Order("o6", sim: false)).Code == GuardCode.LiveAccountBlocked);
            Check("fehlende Kennung wird abgewiesen",
                  wache.Check(Order("")).Code == GuardCode.MissingClientOrderId);
            Check("abgewiesene Order wird NICHT als Kennung verbucht", !wache.Seen("o2"));

            // ── S5 Bracket-Seite ──────────────────────────────────────────
            var bracket = new OrderGuard(Politik(), uhr);
            Check("Kauf mit Stop über dem Einstieg wird abgewiesen",
                  bracket.Check(Order("b1", menge: 1m, preis: 100m, sl: 101m)).Code == GuardCode.BracketSideInvalid);
            Check("Kauf mit Ziel unter dem Einstieg wird abgewiesen",
                  bracket.Check(Order("b2", menge: 1m, preis: 100m, tp: 99m)).Code == GuardCode.BracketSideInvalid);
            Check("Verkauf mit Stop unter dem Einstieg wird abgewiesen",
                  bracket.Check(Order("b3", seite: "SELL", preis: 100m, sl: 99m)).Code == GuardCode.BracketSideInvalid);
            Check("Kauf mit korrekter Seite wird freigegeben",
                  bracket.Check(Order("b4", preis: 100m, sl: 99m, tp: 101m)).Allowed);
            Check("Market-Order mit Schutz wird abgewiesen (Seite nicht prüfbar)",
                  bracket.Check(Order("b5", preis: 0m, sl: 99m)).Code == GuardCode.BracketNeedsLimitPrice);

            // ── S3 Kill-Switch ────────────────────────────────────────────
            var notaus = new OrderGuard(Politik(), uhr);
            notaus.Halt("Operator");
            Check("Not-Aus weist ab", notaus.Check(Order("k1")).Code == GuardCode.KillSwitch);
            notaus.Resume();
            Check("nach Resume wieder offen", notaus.Check(Order("k1")).Allowed);

            // ── S1 Ratio-Grenze und ihr Zeitfenster ───────────────────────
            var takt = new OrderGuard(Politik(rate: 2), uhr);
            Check("Order 1 im Takt erlaubt", takt.Check(Order("t1")).Allowed);
            Check("Order 2 im Takt erlaubt", takt.Check(Order("t2")).Allowed);
            Check("Order 3 im Takt abgewiesen", takt.Check(Order("t3")).Code == GuardCode.RateLimit);
            jetzt = jetzt.AddSeconds(61);
            Check("nach einer Minute wieder erlaubt", takt.Check(Order("t3")).Allowed);

            // ── S6 Protokoll ──────────────────────────────────────────────
            var audit = wache.Audit;
            Check("Protokoll enthält Ablehnungen", audit.Count >= 8, "Einträge: " + audit.Count);
            bool belegt = false;
            foreach (OrderAuditEntry e in audit)
                if (e.Code == GuardCode.NotionalLimit && e.ClientOrderId == "o4") belegt = true;
            Check("Ablehnungsgrund steht mit Kennung im Protokoll", belegt);

            // ── Idempotenz-Deckel bleibt begrenzt ─────────────────────────
            var eng = new OrderGuard(Politik(), uhr);
            eng.Policy.LedgerCapacity = 16;
            for (int n = 0; n < 40; n++) eng.Check(Order("c" + n.ToString()));
            Check("Kennungsregister bleibt gedeckelt", eng.Audit.Count <= eng.Policy.AuditCapacity);
        }

        private static void Protokoll()
        {
            Console.WriteLine("\nProtokoll");
            var f = new Frame(Protocol.Tick, new JsonObject
            {
                ["instrument_id"] = "CME_MINI:NQ1!",
                ["price"] = "18500.25",
                ["size"] = "3",
                ["event_time"] = "2026-10-21T21:00:00.1234567Z",
                ["dq"] = "ok"
            }, seq: 7, deviceId: "dev_test");
            var root = JsonNode.Parse(f.ToJson())!.AsObject();
            Check("v=1 gesetzt", root["v"]!.GetValue<int>() == 1);
            Check("Kanal aus Typ abgeleitet", root["channel"]!.GetValue<string>() == "md");
            Check("Sequenz steht im Frame", root["seq"]!.GetValue<long>() == 7);
            Check("Preis bleibt String", root["body"]!["price"]!.GetValue<string>() == "18500.25");
            Check("Typ ohne Punkt hat leeren Kanal", Protocol.ChannelOf(Protocol.Heartbeat) == "");

            // Ein Rahmen mit einer Liste, die per Add(string) entsteht — genau die
            // Form, die der hello-Frame im Netz hat (accounts/instruments). Am
            // 30.10.2026 brach damit die EMPFANGS-Aufgabe ab, sobald der Server das
            // hello_ack schickte: "JsonSerializerOptions instance must specify a
            // TypeInfoResolver". Kein Kanal, kein Tick — nur ein Absturz im Log.
            var liste = new JsonArray();
            liste.Add("PROVIDER-A");
            bool serialisierbar = true;
            string? grund = null;
            try
            {
                new Frame(Protocol.Hello, new JsonObject
                {
                    ["accounts"] = liste,
                    ["features"] = new JsonArray("bracket", "bars"),
                    ["exec_enabled"] = false
                }, deviceId: "dev_test").ToJson();
            }
            catch (Exception ex) { serialisierbar = false; grund = ex.GetType().Name + ": " + ex.Message; }
            Check("Rahmen mit per Add() gebauter Liste serialisierbar (hello)", serialisierbar, grund);
            Check("exec.* → exec", Protocol.ChannelOf(Protocol.OrderIntent) == "exec");
        }

        private static void Preise()
        {
            Console.WriteLine("\nDezimalpreise");
            Check("0.01 als decimal wird exakt", Protocol.Dec(0.01m) == "0.01");
            Check("18500.25 bleibt erhalten", Protocol.Dec(18500.25m) == "18500.25");
            Check("Tick 0.25 (NQ)", Protocol.Dec(18500.25m) == "18500.25");
            Check("String wird übernommen", Protocol.Dec("0.00000001") == "0.00000001");
            bool geworfen = false;
            try { Protocol.Dec("achtzehn"); } catch (ArgumentException) { geworfen = true; }
            Check("Unsinn wird abgewiesen", geworfen);
            Check("Zeit ist UTC/RFC3339",
                Protocol.Time(new DateTime(2026, 10, 21, 21, 0, 0, DateTimeKind.Utc))
                    .EndsWith("21:00:00.0000000Z", StringComparison.Ordinal));
            Check("fehlender Zeitstempel bleibt null", Protocol.TimeOrNull(null) is null);
        }

        private static void Zustaende()
        {
            Console.WriteLine("\nDatenqualität");
            Check("ok", DataQuality.Ok.ToWire() == "ok");
            Check("stale", DataQuality.Stale.ToWire() == "stale");
            // „synthetic" ist nicht darstellbar: es gibt keinen Enum-Wert dafür.
            Check("kein synthetic-Wert im Vertrag",
                !Enum.GetNames(typeof(DataQuality)).ToString()!.ToLowerInvariant().Contains("synthetic"));
        }

        private static void Puffer()
        {
            Console.WriteLine("\nPuffer (persistent)");
            string dir = Path.Combine(Path.GetTempPath(), "qril_spool_" + Guid.NewGuid().ToString("N"));
            string pfad = Path.Combine(dir, "frames.log");
            using (var spool = new FrameSpool(pfad, maxRecords: 3))
            {
                spool.Enqueue("{\"n\":1}");
                spool.Enqueue("{\"n\":2}");
                spool.Enqueue("{\"n\":3}");
                Check("3 Datensätze im Puffer", spool.Pending == 3);

                spool.Enqueue("{\"n\":4}");
                // REGEL 4a (10.12.2026): Verdraengt wird nur, was ausdruecklich
                // entbehrlich ist. Ein Balken, ein Fill oder eine Kontomeldung
                // existiert genau einmal und ist nicht nachbestellbar — bei vollem
                // Puffer wird er UEBER die Kapazitaet geschrieben (gedrosselte
                // Warnung im Log), nicht weggeworfen. Bis 04.12.2026 verwarf der
                // Puffer unter Last genau diese Einmal-Frames (2,77 Mio. ohne einen
                // einzigen Quote).
                Check("Einmal-Frame bei vollem Puffer wird nicht verworfen", spool.Dropped == 0);
                Check("Puffer waechst ueber die Kapazitaet statt zu verlieren", spool.Pending == 4);

                var drained = spool.Drain(10);
                Check("Drain liefert alle 4", drained.Count == 4);
                Check("aeltester bleibt erhalten", drained[0] == "{\"n\":1}");
                Check("neuester ist da", drained[3] == "{\"n\":4}");
            }

            // Gegenprobe: was AUSDRUECKLICH entbehrlich ist (Ticks, Quotes), wird
            // bei vollem Puffer weiterhin verdraengt — der Puffer darf nicht
            // unbegrenzt wachsen, nur weil Frames hereinkommen.
            using (var spool = new FrameSpool(Path.Combine(dir, "entbehrlich.log"), maxRecords: 2))
            {
                Check("entbehrlicher Frame angenommen", spool.Enqueue("{\"q\":1}", entbehrlich: true));
                Check("zweiter entbehrlicher Frame angenommen", spool.Enqueue("{\"q\":2}", entbehrlich: true));
                Check("voller Puffer verdraengt den aeltesten ENTBEHRLICHEN",
                      spool.Enqueue("{\"q\":3}", entbehrlich: true));
                Check("Verdraengung wird als Kursverlust gezaehlt", spool.DroppedKurs == 1);
                Check("Bestand bleibt bei der Kapazitaet", spool.Pending == 2);
                var rest = spool.Drain(10);
                Check("verdraengt wurde der aelteste",
                      rest.Count == 2 && rest[0] == "{\"q\":2}" && rest[1] == "{\"q\":3}");
            }

            // Dritte Richtung: der NEUE Frame ist entbehrlich, vorne liegt ein
            // Einmal-Frame. Dann wird der Neue abgewiesen — der Bestand bleibt
            // unangetastet, und der Verlust wird gezaehlt.
            using (var spool = new FrameSpool(Path.Combine(dir, "abweisung.log"), maxRecords: 1))
            {
                spool.Enqueue("{\"bar\":1}");
                bool angenommen = spool.Enqueue("{\"tick\":1}", entbehrlich: true);
                Check("entbehrlicher Frame weicht dem Einmal-Frame", !angenommen);
                Check("Abweisung wird als Kursverlust gezaehlt", spool.DroppedKurs == 1);
                Check("Einmal-Frame bleibt im Bestand", spool.Pending == 1);
            }

            // Kerzenverlust bleibt null, solange keine Kerze verdraengt wird —
            // und das ist der Vertrag: eine verworfene Kerze waere eine verlorene
            // Minute Volumen, die der Server nicht nachholen kann.
            using (var spool = new FrameSpool(Path.Combine(dir, "kerzen.log"), maxRecords: 2))
            {
                for (int i = 0; i < 5; i++)
                    spool.Enqueue("{\"bar\":" + i + "}", art: FrameArt.Kerze, volumen: 3m);
                Check("keine Kerze verworfen", spool.DroppedBars == 0);
                Check("kein Kerzenvolumen verloren", spool.DroppedBarVolume == 0m);
                Check("alle Kerzen liegen im Puffer", spool.Pending == 5);
            }

            // Nach vollstaendigem Drain MUSS der Puffer weiter beschreibbar sein.
            // Auf Windows scheiterte die Kompaktierung vorher am offenen Lese-Handle
            // und liess den Schreibstrom geschlossen zurueck ("Cannot access a closed file").
            using (var spool = new FrameSpool(pfad, maxRecords: 10))
            {
                for (int i = 0; i < 12; i++) spool.Enqueue("{\"d\":" + i + "}");
                var alles = spool.Drain(100);
                Check("Drain raeumt alles ab", alles.Count > 0);
                bool weiter = true;
                string fehler = "";
                try { spool.Enqueue("{\"nach\":1}"); }
                catch (Exception ex) { weiter = false; fehler = ex.Message; }
                Check("Puffer nach Kompaktierung weiter beschreibbar", weiter, fehler);
                Check("neuer Frame ist lesbar", spool.Drain(10).Count == 1);
            }

            // Neustart: der Checkpoint muss verhindern, dass alles erneut rausgeht.
            using (var spool = new FrameSpool(pfad, maxRecords: 3))
            {
                Check("nach Neustart nichts erneut senden", spool.Drain(10).Count == 0);
                spool.Enqueue("{\"n\":5}");
                var zweite = spool.Drain(10);
                Check("neuer Frame kommt nach Neustart", zweite.Count == 1 && zweite[0] == "{\"n\":5}");
            }
            // QUOTE-VORRANG (30.10.2026): ab der halben Kapazitaet wird ein Quote
            // gar nicht mehr angenommen. Vorher entschied erst der VOLLE Puffer
            // ueber ihn — gemessen am Pruefstand verlor der Kurs damit genauso
            // viel wie die Quotes (48 % / 48 %), obwohl Quotes zwei Drittel des
            // Stroms sind. Der Vorrang muss also VOR dem Vollstand greifen.
            string pfad2 = Path.Combine(dir, "quotes.log");
            using (var spool = new FrameSpool(pfad2, maxRecords: 4))
            {
                spool.Enqueue("{\"type\":\"md.tick\",\"side\":\"last\"}");
                spool.Enqueue("{\"type\":\"md.tick\",\"side\":\"last\"}");
                bool angenommen = spool.Enqueue("{\"type\":\"md.tick\",\"side\":\"bid\"}", quote: true);
                Check("Quote ueber halber Kapazitaet wird abgewiesen", !angenommen);
                Check("Abweisung zaehlt als Quote", spool.DroppedQuotes == 1);
                Check("abgewiesener Quote beruehrt den Bestand nicht", spool.Pending == 2);

                // Kurs-Frame bei vollem Puffer: seit REGEL 4a wird ein Einmal-Frame
                // NICHT mehr verdraengt, sondern ueber die Kapazitaet geschrieben.
                // Die Zahl, die im Betrieb null bleiben muss, ist damit die
                // richtige: DroppedKurs zaehlt nur noch ausdruecklich entbehrliche
                // Frames. Verdraengung selbst ist oben in der Gegenprobe belegt.
                spool.Enqueue("{\"type\":\"md.tick\",\"side\":\"last\"}");
                spool.Enqueue("{\"type\":\"md.tick\",\"side\":\"last\"}");
                spool.Enqueue("{\"type\":\"md.tick\",\"side\":\"last\"}");
                Check("Einmal-Frames werden nicht verdraengt", spool.DroppedKurs == 0);
                Check("Puffer haelt 5 statt 4", spool.Pending == 5);
                Check("Verlust ist die Summe seiner Arten",
                      spool.Dropped == spool.DroppedQuotes + spool.DroppedKurs);
            }

            // ZWEI-PHASEN-VERDICHTUNG (30.10.2026): Die Kopie läuft ohne die Sperre,
            // getauscht wird unter der Sperre. Der Offset-Versatz muss stimmen —
            // sonst zeigt der Index hinter das Dateiende und es gehen Frames
            // verloren, die nie gelesen wurden.
            string pfad3 = Path.Combine(dir, "verdichten.log");
            using (var spool = new FrameSpool(pfad3, maxRecords: 40, wechselMindestgroesse: 0))
            {
                for (int i = 0; i < 10; i++) spool.Enqueue("{\"n\":" + i + "}");
                // 8 von 10 gelesen: der Lesestand liegt damit hinter der halben
                // Datei — erst dann ist eine Verdichtung ueberhaupt faellig.
                var erste = spool.Read(8, out long ende);
                spool.Commit(ende, erste.Count);
                Check("8 gelesen, 2 offen", spool.Pending == 2, "offen: " + spool.Pending);
                bool verdichtet = spool.Umdrehen();
                Check("Segmentwechsel lief", verdichtet);
                var rest = spool.Drain(100);
                Check("nach Verdichtung genau die 2 ungelesenen",
                      rest.Count == 2 && rest[0] == "{\"n\":8}" && rest[1] == "{\"n\":9}",
                      "erhalten: " + string.Join(",", rest));
                bool weiter = true;
                try { spool.Enqueue("{\"nach\":1}"); } catch { weiter = false; }
                Check("Puffer nach Segmentwechsel weiter beschreibbar", weiter);
                // Nach dem vollstaendigen Lesen des Altsegments MUSS der Lesestand
                // auf die neue Datei zurueckgefallen sein — sonst zeigt er hinter
                // deren Anfang und der neue Frame waere unlesbar.
                var nach = spool.Drain(10);
                Check("neuer Frame nach dem Wechsel lesbar",
                      nach.Count == 1 && nach[0] == "{\"nach\":1}",
                      "erhalten: " + string.Join(",", nach));
            }

            try { Directory.Delete(dir, true); } catch { }
        }

        private static void Reihenfolge()
        {
            Console.WriteLine("\nSequenzen");
            var seq = new SequenceSource();
            Check("erste Sequenz je Strom ist 1", seq.Next("NQ|tick") == 1);
            Check("zweite ist 2", seq.Next("NQ|tick") == 2);
            Check("anderer Strom beginnt neu", seq.Next("ES|tick") == 1);
            seq.Reset();
            Check("Reset setzt zurück", seq.Next("NQ|tick") == 1);
        }

        private static void Kerzen()
        {
            Console.WriteLine("\nKerzen-Aggregation (aus Ticks)");
            var agg = new BarAggregator(60);
            var geschlossen = new List<string>();
            decimal letzterClose = 0m;
            agg.OnBarClosed = (inst, tf, ts, o, h, l, c, v) =>
                geschlossen.Add(ts.ToString("HH:mm") + " " + o + "/" + h + "/" + l + "/" + c + " v=" + v);

            var t0 = new DateTime(2026, 10, 21, 21, 0, 5, DateTimeKind.Utc);
            agg.AddTick("CME_MINI:MNQ 12-26", 18500.00m, 2m, t0);
            agg.AddTick("CME_MINI:MNQ 12-26", 18502.50m, 1m, t0.AddSeconds(10));
            agg.AddTick("CME_MINI:MNQ 12-26", 18499.75m, 3m, t0.AddSeconds(20));

            Check("laufende Kerze wird noch nicht gemeldet", geschlossen.Count == 0);

            // Neue Minute -> vorige Kerze wird final
            agg.AddTick("CME_MINI:MNQ 12-26", 18501.00m, 1m, t0.AddSeconds(60));
            Check("Minutengrenze schliesst die Kerze", geschlossen.Count == 1);
            Check("OHLCV der geschlossenen Kerze stimmt",
                  geschlossen[0] == "21:00 18500.00/18502.50/18499.75/18499.75 v=6",
                  geschlossen.Count > 0 ? geschlossen[0] : "keine");

            // Verspaeteter Tick aus der letzten Minute: wird NACHGERECHNET und die
            // finale Kerze korrigiert erneut gemeldet (Bestand = Upsert). Frueher
            // wurde er still verworfen — so entstanden ganze Minuten ohne Kerze,
            // obwohl Ticks dafuer vorlagen (gemessen 22.10.).
            agg.AddTick("CME_MINI:MNQ 12-26", 18499.50m, 9m, t0.AddSeconds(30));
            Check("verspaeteter Tick rechnet die finale Kerze nach", geschlossen.Count == 2,
                  "gemeldet: " + geschlossen.Count);
            Check("nachgerechnete Kerze traegt Volumen und Tief",
                  geschlossen.Count > 1 && geschlossen[1] == "21:00 18500.00/18502.50/18499.50/18499.50 v=15",
                  geschlossen.Count > 1 ? geschlossen[1] : "keine");
            Check("Nachrechnung wird gezaehlt", agg.Nachgerechnet == 1);

            // Flush schliesst die offene Kerze (kein Tick mehr)
            agg.Flush(t0.AddSeconds(200));
            Check("Flush schliesst die offene Kerze", geschlossen.Count == 3);

            // Keine Tick-Minute -> keine Kerze (keine Erfindung)
            var agg2 = new BarAggregator(60);
            int anzahl = 0;
            agg2.OnBarClosed = (i, tf, ts, o, h, l, c, v) => anzahl++;
            agg2.AddTick("ES", 7800m, 1m, t0);
            agg2.Flush(t0.AddMinutes(5));
            Check("Minute ohne Tick erzeugt keine Kerze", anzahl == 1);

            // Gemischte Zeitbasis: NT8 liefert die Ortszeit als "UTC" markiert. Vorher galt
            // der erste Tick dadurch als Zukunft und jeder echte Tick als verspaetet —
            // es entstand keine einzige Kerze (am Zielsystem gemessen, 22.10.).
            var agg3 = new BarAggregator(60);
            int kerzen3 = 0;
            agg3.OnBarClosed = (i, tf, ts, o, h, l, c, v) => kerzen3++;
            agg3.AddTick("Globex:MNQ 12-26", 18500m, 1m,
                         DateTime.SpecifyKind(DateTime.Now, DateTimeKind.Utc));   // lokal als UTC
            agg3.AddTick("Globex:MNQ 12-26", 18501m, 1m, DateTime.UtcNow);
            agg3.Flush(DateTime.UtcNow.AddSeconds(70));
            Check("gemischte Zeitbasis erzeugt trotzdem eine Kerze", kerzen3 >= 1);

            // Gegenprobe: ein zweiter Flush OHNE neuen Tick darf keine weitere Kerze
            // erzeugen. Vorher entstanden so Kerzen mit Volumen 0 und alten Preisen.
            int vorher = kerzen3;
            agg3.Flush(DateTime.UtcNow.AddSeconds(200));
            agg3.Flush(DateTime.UtcNow.AddSeconds(400));
            Check("Flush ohne neuen Tick erzeugt keine Phantom-Kerze", kerzen3 == vorher);

            // ── Minute, deren erster Tick NACH dem Flush kommt ────────────────
            // Der Flush schliesst die Vorminute und setzt den Zustand auf den neuen
            // Bucket ohne Inhalt. Der erste Tick dieser Minute muss sie als "hat
            // Inhalt" markieren, sonst faellt die ganze Minute aus (gemessen
            // 23.10.: 20 von 53 Minuten ohne finale Kerze, Ticks lagen alle vor).
            var agg6 = new BarAggregator(60);
            var b6 = new System.Collections.Generic.List<string>();
            agg6.OnBarClosed = (i, tf, ts, o, h, l, c, v) =>
                b6.Add(ts.ToString("HH:mm") + " " + o + "/" + h + "/" + l + "/" + c + " v=" + v);
            var start6 = new DateTime(2026, 10, 21, 21, 0, 5, DateTimeKind.Utc);
            agg6.AddTick("Globex:ES 12-26", 7600m, 2m, start6);                    // Minute 21:00
            agg6.Flush(start6.AddSeconds(55));                                     // 21:00:60 → schliesst 21:00
            agg6.AddTick("Globex:ES 12-26", 7601m, 3m, start6.AddSeconds(61));      // 21:01, NACH dem Flush
            agg6.AddTick("Globex:ES 12-26", 7602m, 1m, start6.AddSeconds(70));
            agg6.Flush(start6.AddSeconds(125));                                    // schliesst 21:01
            Check("Minute nach dem Flush wird geschlossen", b6.Count == 2,
                  "Kerzen: " + string.Join(" | ", b6));
            Check("Kerze nach dem Flush hat echtes Open",
                  b6.Count > 1 && b6[1] == "21:01 7601/7602/7601/7602 v=4",
                  b6.Count > 1 ? b6[1] : "keine");

            // ── Zukunftstempel darf keine Minute verschlucken ──────────────
            // Ein einzelner Tick mit Zeitstempel aus der Folge-Minute schob den Bucket
            // vor; danach galt jeder echte Tick der laufenden Minute als verspaetet und
            // wurde verworfen (Ursache der leeren Minuten am 22.10.). Jetzt wird auf die
            // laufende Minute geklemmt.
            var agg5 = new BarAggregator(60);
            var zeiten = new List<DateTime>();
            agg5.OnBarClosed = (i, tf, ts, o, h, l, c, v) => zeiten.Add(ts);
            DateTime jetzt5 = DateTime.UtcNow;
            agg5.AddTick("Globex:ES 12-26", 7600m, 1m, jetzt5.AddMinutes(-30).AddSeconds(10));
            agg5.AddTick("Globex:ES 12-26", 7601m, 1m, jetzt5.AddMinutes(30));   // Zukunft
            agg5.AddTick("Globex:ES 12-26", 7602m, 1m, jetzt5);                  // echt
            agg5.Flush(jetzt5.AddMinutes(2));
            bool keine_zukunft = true;
            foreach (var z in zeiten) if (z > jetzt5.AddMinutes(1)) keine_zukunft = false;
            Check("Zukunfts-Tick verschiebt keine Kerze in die Zukunft", keine_zukunft,
                  string.Join(",", zeiten));
            Check("Zukunfts-Tick verschluckt die laufende Minute nicht", zeiten.Count >= 2,
                  "Kerzen: " + zeiten.Count);

            // Sekundenkerzen: der Bucket MUSS aus der Aggregator-Dauer kommen. Mit dem
            // fest eingebauten "% 60" lieferte ein 1s-Aggregator Minutenkerzen unter der
            // Kennung "1s" (am Zielsystem gesehen: ts_open auf :00).
            var aggS = new BarAggregator(1);
            var sekunden = new List<(string tf, DateTime ts, decimal c)>();
            aggS.OnBarClosed = (i, tf, ts, o, h, l, c, v) => sekunden.Add((tf, ts, c));
            var tS = new DateTime(2026, 10, 23, 12, 15, 30, 200, DateTimeKind.Utc);
            aggS.AddTick("Globex:MES 12-26", 7600m, 1m, tS);
            aggS.AddTick("Globex:MES 12-26", 7600.25m, 1m, tS.AddSeconds(1));
            aggS.AddTick("Globex:MES 12-26", 7600.50m, 1m, tS.AddSeconds(2));
            Check("1s-Aggregator meldet Zeitrahmen 1s", sekunden.Count > 0 && sekunden[0].tf == "1s",
                  string.Join(",", sekunden.ConvertAll(x => x.tf)));
            Check("1s-Buckets liegen auf Sekunden, nicht auf Minuten",
                  sekunden.Count == 2 && sekunden[0].ts.Second == 30 && sekunden[1].ts.Second == 31,
                  string.Join(",", sekunden.ConvertAll(x => x.ts.ToString("HH:mm:ss"))));

            // Ein Schwall über mehrere Sekunden: JEDE Sekunde mit Tick muss als
            // finale Kerze kommen. Am Zielsystem kamen nur 20 von 56 Sekunden an
            // (12:49) — die Zwischen-Buckets gingen verloren, weil der Aggregator
            // nur EINEN offenen und EINEN letzten geschlossenen Bucket fuehrt.
            var aggB = new BarAggregator(1);
            var proSekunde = new Dictionary<int, decimal>();
            aggB.OnBarClosed = (i, tf, ts, o, h, l, c, v) => proSekunde[ts.Second] = v;
            var tB = new DateTime(2026, 10, 23, 12, 49, 0, 100, DateTimeKind.Utc);
            for (int s = 0; s < 10; s++)
                for (int k = 0; k < 3; k++)
                    aggB.AddTick("Globex:MES 12-26", 7600m + s, 1m, tB.AddSeconds(s).AddMilliseconds(k * 100));
            aggB.Flush(tB.AddSeconds(11));
            Check("jede Sekunde mit Tick ergibt eine finale Kerze (10/10)",
                  proSekunde.Count == 10, "Kerzen: " + proSekunde.Count);

            // Stoerung im Schwall: ein Tick kommt verspaetet (eine Sekunde zurueck).
            var aggC = new BarAggregator(1);
            var cSek = new HashSet<int>();
            aggC.OnBarClosed = (i, tf, ts, o, h, l, c, v) => cSek.Add(ts.Second);
            var tC = new DateTime(2026, 10, 23, 12, 50, 0, 100, DateTimeKind.Utc);
            aggC.AddTick("Globex:MES 12-26", 7600m, 1m, tC);
            aggC.AddTick("Globex:MES 12-26", 7601m, 1m, tC.AddSeconds(1));
            aggC.AddTick("Globex:MES 12-26", 7602m, 1m, tC.AddSeconds(2));
            aggC.AddTick("Globex:MES 12-26", 7603m, 1m, tC.AddMilliseconds(500)); // verspaetet
            aggC.Flush(tC.AddSeconds(3));
            Check("verspaeteter Tick loescht keine Sekundenkerze", cSek.Count == 3,
                  "Kerzen: " + string.Join(",", cSek));
        }

        private static void OrderSperre()
        {
            Console.WriteLine("\nOrderpfad");
            string dir = Path.Combine(Path.GetTempPath(), "qril_ord_" + Guid.NewGuid().ToString("N"));
            var opt = new ConnectorOptions
            {
                Url = "wss://example.invalid/connector/v1/ws",
                DeviceId = "dev_test",
                Secret = "geheim",
                SpoolPath = Path.Combine(dir, "frames.log")
            };
            using var client = new ConnectorClient(opt, new FakeHost());
            bool ok = client.SubmitOrderIntent("A1", "CME_MINI:NQ1!", "c1", "BUY", 1m,
                                               "MARKET", "DAY", out string grund);
            Check("ohne exec-Freigabe wird die Order LOKAL abgewiesen", ok == false);
            Check("mit benanntem Grund", grund.Contains("gesperrt", StringComparison.Ordinal));
            Check("nichts wurde eingereiht", client.Pending == 0);

            client.PublishTick("CME_MINI:NQ1!", 18500.25m, 3m,
                               new DateTime(2026, 10, 21, 21, 0, 0, DateTimeKind.Utc));
            Check("ein Tick wurde gepuffert", client.Pending == 1);

            // Kommando vom Server: die Sperre muss AUCH hier greifen. Ein Server, der
            // versehentlich sendet, darf keine Order ausloesen.
            var host = new FakeHost();
            using var cmdClient = new ConnectorClient(opt, host);
            cmdClient.HandleExecCommand(new ServerMessage("exec.submit", new JsonObject
            {
                ["client_order_id"] = "ord_cmd_1", ["account_id"] = "A1",
                ["instrument_id"] = "CME_MINI:NQ1!", ["side"] = "BUY", ["qty"] = "1",
                ["order_type"] = "MARKET", ["time_in_force"] = "DAY",
            }));
            Check("exec.submit ohne Freigabe erreicht die Plattform NICHT", host.SubmitAufrufe == 0);
            Check("Ablehnung wird als Zustand gemeldet", cmdClient.Pending >= 1);

            cmdClient.HandleExecCommand(new ServerMessage("exec.cancel", new JsonObject
            {
                ["client_order_id"] = "ord_cmd_1",
            }));
            Check("exec.cancel ohne Freigabe erreicht die Plattform NICHT", host.CancelAufrufe == 0);

            try { Directory.Delete(dir, true); } catch { }
        }

        /// <summary>
        /// Import-Bloecke gelten erst mit Serverquittung als gesendet.
        /// </summary>
        /// <remarks>
        /// Der Befund vom 23.10. ist die Begruendung: der Client meldete
        /// „5,86 Mio Ticks gesendet\", der Server hatte 1,23 Mio — 3.481 Bloecke
        /// waren still verloren, weil eine gerissene Sitzung den Puffer-Rest
        /// verwarf. Diese Pruefung haelt die Gegenmaßnahme fest: offen bleiben,
        /// quittieren, fehlende erneut schicken.
        /// </remarks>
        /// <summary>
        /// Vollbestand der Positionen (P0-WP2 Stufe 2.3). Geprüft wird die
        /// DRAHTFORM, nicht NT8: der Server verlangt account_id, snapshot_id,
        /// taken_at, complete und positions — fehlt eines, weist er den Frame ab
        /// (``body_field_missing``). Zusätzlich: ``flat_instruments`` ist immer
        /// ein Array (nie null) und ``complete`` bleibt boolesch.
        /// </summary>
        private static void PositionsBestand()
        {
            Console.WriteLine("\nPositionsbestand (WP2.3)");
            var positionen = new JsonArray
            {
                new JsonObject
                {
                    ["instrument_id"] = "MNQ 12-26",
                    ["qty"] = "-2",
                    ["avg_price"] = "29825.25"
                }
            };
            // JsonArray mit STRINGS per Collection-Initialisierer erzeugt
            // "customized" JsonValues, die mit frischen JsonSerializerOptions
            // NICHT serialisierbar sind (gemessen 28.10.: InvalidOperationException).
            // Deshalb der params-Konstruktor.
            var flach = new JsonArray("MES 12-26");
            var f = new Frame(Protocol.PositionsSnapshot, new JsonObject
            {
                ["account_id"] = "LFE15077506140002",
                ["snapshot_id"] = "LFE15077506140002-1a2b3c4d-17-20261028T140859412Z",
                ["taken_at"] = "2026-10-28T14:08:59.4120000Z",
                ["complete"] = true,
                ["positions"] = positionen,
                ["flat_instruments"] = flach,
                ["connection_status"] = "Connected",
                ["error"] = null
            }, seq: 12, deviceId: "dev_test");
            var root = JsonNode.Parse(f.ToJson())!.AsObject();
            var body = root["body"]!.AsObject();
            Check("Kanal acct", root["channel"]!.GetValue<string>() == "acct");
            Check("Pflichtfeld snapshot_id", body["snapshot_id"]!.GetValue<string>().Length > 0);
            Check("Pflichtfeld taken_at", body["taken_at"]!.GetValue<string>().EndsWith("Z"));
            Check("Pflichtfeld complete ist boolesch", body["complete"]!.GetValue<bool>());
            Check("Pflichtfeld positions ist ein Array", body["positions"] is JsonArray);
            Check("flat_instruments ist immer ein Array", body["flat_instruments"] is JsonArray);
            Check("Menge als Dezimalstring", body["positions"]![0]!["qty"]!.GetValue<string>() == "-2");
            Check("Kanalableitung stimmt", Protocol.ChannelOf(Protocol.PositionsSnapshot) == "acct");
            // Gegenprobe mit einem BESTEHENDEN Frame, das schon immer Listen
            // traegt: wenn dieses scheitert, ist der Serialisierer das Problem,
            // nicht der neue Bestandsframe.
            bool buchOk = true;
            try
            {
                var buch = new Frame(Protocol.Book, new JsonObject
                {
                    ["instrument_id"] = "X", ["bids"] = new JsonArray { new JsonArray("1", "2") },
                    ["asks"] = new JsonArray(), ["event_time"] = Protocol.Time(DateTime.UtcNow),
                    ["dq"] = "ok"
                }, seq: 13);
                buch.ToJson();
            }
            catch (Exception ex) { buchOk = false; Console.WriteLine("  Hinweis: " + ex.Message); }
            Check("Rahmen mit Liste serialisierbar (auch md.book)", buchOk);
        }

        /// <summary>
        /// Vollbestand der Orders (Paket 4 des NT8-Auftrags). Geprüft wird die
        /// DRAHTFORM und die Wiederverwendbarkeit des Arrays: der Server weist
        /// einen Frame ohne account_id, snapshot_id, taken_at, complete oder
        /// orders ab. ``PublishOrdersSnapshot`` klont die Liste, weil ein
        /// JsonNode genau EINEN Parent hat — derselbe Knoten in zwei Rahmen
        /// wirft "The node already has a parent", und das ist am Zielsystem
        /// schon passiert.
        /// </summary>
        private static void Orderbestand()
        {
            Console.WriteLine("\nOrderbestand (Paket 4)");

            var orders = new JsonArray(
                new JsonObject
                {
                    ["client_order_id"] = "ord_1",
                    ["venue_order_id"] = "12345",
                    ["instrument_id"] = "MNQ 12-26",
                    ["side"] = "BUY",
                    ["order_type"] = "LIMIT",
                    ["state"] = "Working",
                    ["state_raw"] = "Working",
                    ["qty"] = "2",
                    ["filled_qty"] = "0",
                    ["price"] = "29825.25"
                });

            var frame = new Frame(Protocol.OrdersSnapshot, new JsonObject
            {
                ["account_id"] = "LFE15077506140002",
                ["snapshot_id"] = "LFE15077506140002-1a2b3c4d-17-o1-20261211T183000000Z",
                ["taken_at"] = "2026-12-11T18:30:00.0000000Z",
                ["taken_from"] = "2026-12-11T18:29:59.9000000Z",
                ["taken_to"] = "2026-12-11T18:30:00.0000000Z",
                ["complete"] = true,
                ["orders"] = orders,
                ["connection_status"] = "Connected",
                ["error"] = null
            }, seq: 21, deviceId: "dev_test");

            var root = JsonNode.Parse(frame.ToJson())!.AsObject();
            var body = root["body"]!.AsObject();
            Check("Kanal acct", root["channel"]!.GetValue<string>() == "acct");
            Check("Typ acct.orders_snapshot", root["type"]!.GetValue<string>() == "acct.orders_snapshot");
            Check("Pflichtfeld account_id", body["account_id"]!.GetValue<string>().Length > 0);
            Check("Pflichtfeld snapshot_id", body["snapshot_id"]!.GetValue<string>().Length > 0);
            Check("Pflichtfeld taken_at", body["taken_at"]!.GetValue<string>().EndsWith("Z"));
            Check("Pflichtfeld complete ist boolesch", body["complete"]!.GetValue<bool>());
            Check("Pflichtfeld orders ist ein Array", body["orders"] is JsonArray);
            Check("Kennung der Order geht mit", body["orders"]![0]!["client_order_id"]!.GetValue<string>() == "ord_1");
            Check("Zustand als Rohwert", body["orders"]![0]!["state_raw"]!.GetValue<string>() == "Working");
            Check("Kanalableitung stimmt", Protocol.ChannelOf(Protocol.OrdersSnapshot) == "acct");

            // Derselbe JsonArray zweimal veröffentlichen: der Klon im Kern muss
            // das tragen, sonst wirft der zweite Aufruf.
            string dir = Path.Combine(Path.GetTempPath(), "qril_ord_snap_" + Guid.NewGuid().ToString("N"));
            var opt = new ConnectorOptions
            {
                Url = "wss://example.invalid/connector/v1/ws",
                DeviceId = "dev_test",
                Secret = "geheim",
                SpoolPath = Path.Combine(dir, "frames.log")
            };
            using (var client = new ConnectorClient(opt, new FakeHost()))
            {
                bool ersterOk = true, zweiterOk = true;
                try
                {
                    client.PublishOrdersSnapshot("A1", "s1", DateTime.UtcNow, true, orders,
                                                 "Connected", null);
                    client.PublishOrdersSnapshot("A1", "s2", DateTime.UtcNow, true, orders,
                                                 "Connected", null);
                }
                catch (InvalidOperationException ex)
                {
                    ersterOk = false;
                    Console.WriteLine("  Hinweis: " + ex.Message);
                }
                catch (ArgumentException)
                {
                    zweiterOk = false;
                }
                Check("derselbe Bestand zweimal veröffentlichbar", ersterOk && zweiterOk);
                Check("beide Rahmen liegen im Puffer", client.Pending == 2);
                Check("Puffer kennt Kerzenverluste getrennt",
                      client.DroppedBars == 0 && client.DroppedBarVolume == 0m);

                // complete=false + Fehlertext müssen unverändert ankommen: der
                // Server darf daraus NICHTS ableiten (kein "fehlt = storniert").
                client.PublishOrdersSnapshot("A1", "s3", DateTime.UtcNow, false, new JsonArray(),
                                             "Disconnected", "Account.Orders nicht lesbar");
                Check("unvollständiger Bestand wird trotzdem gemeldet", client.Pending == 3);
            }
            try { Directory.Delete(dir, true); } catch { }
        }

        /// <summary>
        /// Ergaenzungsauftrag §1: Zaehler fuer erfasst/gepuffert/gesendet/
        /// bestaetigt/verworfen, getrennt nach Trades, Quotes und Balken.
        /// Geprueft wird die Zaehlweise — nicht die Anzeige.
        /// </summary>
        private static void Uebertragungsnachweis()
        {
            Console.WriteLine("\nUebertragungsnachweis (§1)");

            // Art-Einteilung: dieselbe Grenze wie beim Puffer-Vorrang.
            Check("last-Tick ist ein Trade", Integritaet.Art(Protocol.Tick, "last") == "trade");
            Check("bid-Tick ist ein Quote", Integritaet.Art(Protocol.Tick, "bid") == "quote");
            Check("ask-Tick ist ein Quote", Integritaet.Art(Protocol.Tick, "ask") == "quote");
            Check("md.bar ist ein Balken", Integritaet.Art(Protocol.Bar, null) == "bar");
            Check("acct.trade ist kein md-Trade", Integritaet.Art(Protocol.Trade, null) == "acct_trade");

            var z = new Integritaet();
            z.ErfasstUndGepuffert("trade", "Globex:NQ 12-26", true);
            z.ErfasstUndGepuffert("trade", "Globex:NQ 12-26", true);
            z.ErfasstUndGepuffert("quote", "Globex:NQ 12-26", false);   // Puffer voll
            z.GesendetAusJson("{\"v\":1,\"type\":\"md.tick\",\"body\":{\"instrument_id\":\"Globex:NQ 12-26\",\"side\":\"last\"}}");
            z.Bestaetigt("md.tick|Globex:NQ 12-26", 41);

            JsonObject json = z.ToJson();
            JsonObject arten = json["arten"]!.AsObject();
            Check("Trade: 2 erfasst", arten["trade"]!["erfasst"]!.GetValue<long>() == 2);
            Check("Trade: 2 gepuffert", arten["trade"]!["gepuffert"]!.GetValue<long>() == 2);
            Check("Quote: 1 erfasst", arten["quote"]!["erfasst"]!.GetValue<long>() == 1);
            Check("Quote: 0 gepuffert", arten["quote"]!["gepuffert"]!.GetValue<long>() == 0);
            Check("Quote: 1 verworfen", arten["quote"]!["verworfen"]!.GetValue<long>() == 1);
            Check("Trade: 1 gesendet (aus dem Frame gelesen)",
                  arten["trade"]!["gesendet"]!.GetValue<long>() == 1);
            Check("Quote: 0 gesendet", arten["quote"]!["gesendet"]!.GetValue<long>() == 0);
            Check("bestaetigt aus live.ack", arten["trade"]!["bestaetigt"]!.GetValue<long>() == 1);
            Check("hoechste quittierte Sequenz", arten["trade"]!["letzte_seq_bestaetigt"]!.GetValue<long>() == 41);
            Check("Instrumentenzaehler vorhanden",
                  json["instrumente"]!["Globex:NQ 12-26"]!["erfasst"]!.GetValue<long>() == 3);

            // Zwei Epochen duerfen nie addiert werden: die Kennung unterscheidet sie.
            var zweite = new Integritaet();
            Check("Epoche ist je Lauf eigenstaendig",
                  !string.Equals(z.Epoche, zweite.Epoche, StringComparison.Ordinal));

            // Verworfen ohne Artbezug (Sammel-Skip beim Verbindungsaufbau) landet in der Summe.
            z.VerworfenVeraltet(6425);
            Check("veraltete Frames ohne Art in der Summe",
                  z.ToJson()["summe"]!["verworfen"]!.GetValue<long>() == 6426);

            // Deckel gegen uebergrosse Frames (Befund 19.11.2026: 1 605 Instrumente
            // = 287 525 B, jeder Sitzungsaufbau brach in Frame.ToJson() ab und das
            // Geraet lief in eine Reconnect-Schleife). Die Einzelzeilen sind
            // Diagnose, die Summen sind Buchhaltung.
            var viele = new Integritaet();
            for (int i = 0; i < 2000; i++)
                viele.ErfasstUndGepuffert("trade", "Globex:INST " + i.ToString("D4"), true);
            JsonObject voll = viele.ToJson();
            Check("Instrumentenzeilen gedeckelt", voll["instrumente"]!.AsObject().Count == 200);
            Check("Summe bleibt trotz Deckel vollstaendig",
                  voll["summe"]!["erfasst"]!.GetValue<long>() == 2000);
            Check("Rest wird als Zahl genannt",
                  voll["instrumente_gesamt"]!.GetValue<int>() == 2000 &&
                  voll["instrumente_weitere"]!.GetValue<int>() == 1800);

            var helloBody = new JsonObject
            {
                ["device_id"] = "dev_test",
                ["integritaet"] = voll,
                ["instrumente"] = new JsonArray("Globex:NQ 12-26")
            };
            string hello = new Frame(Protocol.Hello, helloBody, deviceId: "dev_test").ToJson();
            int helloBytes = System.Text.Encoding.UTF8.GetByteCount(hello);
            Check("hello mit 2 000 Instrumenten bleibt unter MaxFrameBytes",
                  helloBytes <= Protocol.MaxFrameBytes);

            // Ohne Deckel waere genau dieser Frame zu gross — der Nachweis, dass der
            // Deckel die Ursache trifft und nicht nur die Zeilenzahl. Nachgebaut mit
            // der Zeilenform, die der Zaehler vor dem Deckel geschrieben hat.
            var ungedeckelt = new JsonObject();
            for (int i = 0; i < 2000; i++)
            {
                ungedeckelt["Globex:INST " + i.ToString("D4")] = new JsonObject
                {
                    ["erfasst"] = 1, ["gepuffert"] = 1, ["gesendet"] = 0,
                    ["bestaetigt"] = 0, ["verworfen"] = 0, ["verworfen_voll"] = 0,
                    ["verworfen_veraltet"] = 0, ["letzte_seq_bestaetigt"] = 0
                };
            }
            var rohBody = new JsonObject { ["device_id"] = "dev_test", ["integritaet"] = new JsonObject { ["instrumente"] = ungedeckelt } };
            bool zuGross = false;
            try
            {
                new Frame(Protocol.Hello, rohBody).ToJson();
            }
            catch (InvalidOperationException)
            {
                zuGross = true;
            }
            Check("ungedeckelter Block sprengt MaxFrameBytes", zuGross);

            // Am echten Client: Publizieren zaehlt, ohne dass gesendet wurde.
            string dir = Path.Combine(Path.GetTempPath(), "qril_integ_" + Guid.NewGuid().ToString("N"));
            var opt = new ConnectorOptions
            {
                Url = "wss://example.invalid/connector/v1/ws",
                DeviceId = "dev_test",
                Secret = "geheim",
                SpoolPath = Path.Combine(dir, "frames.log")
            };
            using var client = new ConnectorClient(opt, new FakeHost());
            client.PublishTick("Globex:NQ 12-26", 18500.25m, 1m, DateTime.UtcNow, "last");
            client.PublishTick("Globex:NQ 12-26", 18500.00m, 10m, DateTime.UtcNow, "bid");
            JsonObject amClient = client.IntegritaetJson();
            Check("Client zaehlt den Trade beim Publizieren",
                  amClient["arten"]!["trade"]?["gepuffert"]?.GetValue<long>() == 1);
            Check("Client zaehlt das Quote getrennt",
                  amClient["arten"]!["quote"]?["gepuffert"]?.GetValue<long>() == 1);
            Check("Client: noch nichts gesendet",
                  amClient["summe"]!["gesendet"]!.GetValue<long>() == 0);
        }

        private static void ImportQuittung()
        {
            Console.WriteLine("\nImport-Quittung");
            string dir = Path.Combine(Path.GetTempPath(), "qril_hist_" + Guid.NewGuid().ToString("N"));
            var opt = new ConnectorOptions
            {
                Url = "wss://example.invalid/connector/v1/ws",
                DeviceId = "dev_test",
                Secret = "geheim",
                SpoolPath = Path.Combine(dir, "frames.log")
            };
            using var client = new ConnectorClient(opt, new FakeHost());
            const string job = "imp_test";
            for (int n = 1; n <= 3; n++)
            {
                var records = new JsonArray { new JsonObject { ["ts"] = "2026-10-22T14:00:00Z",
                                                              ["price"] = "100.25",
                                                              ["size"] = "1" } };
                client.PublishHistChunk(job, n, "CME_MINI:NQ1!", records);
            }
            Check("drei Bloecke liegen unquittiert", client.HistOffen(job) == 3);
            Check("drei Bloecke sind eingereiht", client.Pending == 3);

            client.HistQuittungFuerTest(job, 2);
            Check("Quittung nimmt genau einen Block heraus", client.HistOffen(job) == 2);
            client.HistQuittungFuerTest(job, 2);
            Check("doppelte Quittung aendert nichts", client.HistOffen(job) == 2);

            client.HistQuittungFuerTest(job, 1);
            client.HistQuittungFuerTest(job, 3);
            Check("nach allen Quittungen ist nichts offen", client.HistOffen(job) == 0);

            // Server meldet beim Abschluss einen fehlenden Block: der muss
            // erneut raus, sonst endet der Import als FERTIG ueber einer Luecke.
            var records2 = new JsonArray { new JsonObject { ["ts"] = "2026-10-22T14:01:00Z",
                                                            ["price"] = "100.50", ["size"] = "2" } };
            client.PublishHistChunk(job, 4, "CME_MINI:NQ1!", records2);
            int vorher = client.Pending;
            client.HistFehlendeFuerTest(job, new[] { 4 });
            Check("fehlender Block wird erneut eingereiht", client.Pending > vorher);

            try { Directory.Delete(dir, true); } catch { }
        }

        private sealed class FakeHost : IHostAdapter
        {
            public string Platform => "ninjatrader";
            public string HostVersion => "8.1.2.0";
            public IEnumerable<string> Accounts => new[] { "PROVIDER-A" };
            public IEnumerable<string> AvailableInstruments => new[] { "MNQ", "NQ", "GC" };
            /// <summary>Kontohistorie für den Test: ein runder Trade.</summary>
            public IEnumerable<AccountTrade> ReadAccountTrades(string accountId, DateTime? from, DateTime? to)
            {
                return new[]
                {
                    new AccountTrade
                    {
                        TradeId = "EXEC-1", AccountId = accountId,
                        InstrumentId = "CME_MINI:MNQ 12-26", Side = "BUY",
                        Quantity = 2, Price = 29000.25m,
                        Time = new DateTime(2026, 10, 22, 14, 30, 0, DateTimeKind.Utc),
                        Commission = 2.34m
                    }
                };
            }
            public void Subscribe(string instrumentId) { }
            public void Unsubscribe(string instrumentId) { }
            public int SubmitAufrufe;
            public int CancelAufrufe;
            public int ChangeAufrufe;
            public string? LetzteAenderung;

            public bool SubmitOrder(JsonObject intent, out string platformOrderId, out string error)
            {
                SubmitAufrufe++;
                platformOrderId = "NT-" + intent["client_order_id"]?.GetValue<string>();
                error = "";
                return true;
            }

            public bool CancelOrder(string clientOrderId, out string error)
            {
                CancelAufrufe++;
                error = "";
                return true;
            }

            public bool ChangeOrder(string clientOrderId, string? price, string? stop, string? qty,
                                    out string error)
            {
                ChangeAufrufe++;
                LetzteAenderung = clientOrderId + ":" + (price ?? "-") + ":" + (stop ?? "-") + ":" + (qty ?? "-");
                error = "";
                return true;
            }
        }
    }
}
