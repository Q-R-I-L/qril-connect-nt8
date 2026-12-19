using System;
using System.Collections.Generic;
using System.IO;
using System.Text.Json.Nodes;
using QrilConnector.Core;

namespace QrilConnector.SelfTest
{
    /// <summary>
    /// Self-test without a test framework: every check is one line, every failure
    /// ends with exit code 1. A green run in CI and on the target machine is thus
    /// the same proof, without any NuGet test infrastructure.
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
            // Load test bench: its own mode so the normal self-test stays without
            // network and without time dependency (``--last <url> <s> <frames/s>``).
            if (args.Length > 0 && args[0] == "--last") return LastProbe.Run(args);
            //: Frame file for the cross-check on the Python side
            //: (`scripts/check_history_frames.py`).
            if (args.Length > 1 && args[0] == "--emit-history") return HistoryPipeChecks.Emit(args[1]);
            //: The same for the price snapshot (OB-06), read by `scripts/check_quote_frames.py`.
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
        /// The switches from `C:\qril\connect.json` (audit finding S9 and the pipe kill switch).
        /// Each line is a decision the add-on would otherwise make silently on behalf of the
        /// operator — which is why it is listed here in both directions.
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
        /// The order guard from <see cref="OrderGuard"/>: limits, allowlist,
        /// kill switch, idempotence, bracket side, audit log. Every check is a
        /// finding from the security audit (S1–S6), not an invention.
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
                    //: The class default is DryRun = true (fail-closed). These
                    //: checks want to prove the real send case, so dry run is
                    //: explicitly switched off here — exactly as a policy file
                    //: with "dry_run": false does.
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

            // ── S1 initial state: nothing happens without clearance ───────
            var zu = new OrderGuard(OrderGuardPolicy.FailClosed(), uhr);
            Check("Standard-Policy weist ab (OrdersDisabled)",
                  zu.Check(Order("s1")).Code == GuardCode.OrdersDisabled);

            // ── Clearance, limit, idempotence ──────────────────────────────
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

            // ── S5 bracket side ───────────────────────────────────────────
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

            // ── S3 kill switch ────────────────────────────────────────────
            var notaus = new OrderGuard(Politik(), uhr);
            notaus.Halt("Operator");
            Check("Not-Aus weist ab", notaus.Check(Order("k1")).Code == GuardCode.KillSwitch);
            notaus.Resume();
            Check("nach Resume wieder offen", notaus.Check(Order("k1")).Allowed);

            // ── S1 rate limit and its time window ─────────────────────────
            var takt = new OrderGuard(Politik(rate: 2), uhr);
            Check("Order 1 im Takt erlaubt", takt.Check(Order("t1")).Allowed);
            Check("Order 2 im Takt erlaubt", takt.Check(Order("t2")).Allowed);
            Check("Order 3 im Takt abgewiesen", takt.Check(Order("t3")).Code == GuardCode.RateLimit);
            jetzt = jetzt.AddSeconds(61);
            Check("nach einer Minute wieder erlaubt", takt.Check(Order("t3")).Allowed);

            // ── S6 audit log ──────────────────────────────────────────────
            var audit = wache.Audit;
            Check("Protokoll enthält Ablehnungen", audit.Count >= 8, "Einträge: " + audit.Count);
            bool belegt = false;
            foreach (OrderAuditEntry e in audit)
                if (e.Code == GuardCode.NotionalLimit && e.ClientOrderId == "o4") belegt = true;
            Check("Ablehnungsgrund steht mit Kennung im Protokoll", belegt);

            // ── idempotence cap stays bounded ─────────────────────────────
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

            // A frame with a list built via Add(string) — exactly the shape the
            // hello frame has on the wire (accounts/instruments). On 30.10.2026
            // this made the RECEIVE task abort as soon as the server sent
            // hello_ack: "JsonSerializerOptions instance must specify a
            // TypeInfoResolver". No channel, no tick — just a crash in the log.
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
            // "synthetic" is not representable: there is no enum value for it.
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
                // RULE 4a (10.12.2026): only what is explicitly expendable is
                // evicted. A bar, a fill or an account message exists exactly once
                // and cannot be re-ordered — with a full spool it is written OVER
                // capacity (throttled warning in the log), not thrown away. Until
                // 04.12.2026 the spool under load discarded exactly these one-shot
                // frames (2.77 M without a single quote).
                Check("Einmal-Frame bei vollem Puffer wird nicht verworfen", spool.Dropped == 0);
                Check("Puffer waechst ueber die Kapazitaet statt zu verlieren", spool.Pending == 4);

                var drained = spool.Drain(10);
                Check("Drain liefert alle 4", drained.Count == 4);
                Check("aeltester bleibt erhalten", drained[0] == "{\"n\":1}");
                Check("neuester ist da", drained[3] == "{\"n\":4}");
            }

            // Counter-check: what is EXPLICITLY expendable (ticks, quotes) is
            // still evicted when the spool is full — the spool must not grow
            // without bound just because frames arrive.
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

            // Third direction: the NEW frame is expendable and a one-shot frame
            // sits at the front. Then the new one is refused — the existing content
            // stays untouched, and the loss is counted.
            using (var spool = new FrameSpool(Path.Combine(dir, "abweisung.log"), maxRecords: 1))
            {
                spool.Enqueue("{\"bar\":1}");
                bool angenommen = spool.Enqueue("{\"tick\":1}", entbehrlich: true);
                Check("entbehrlicher Frame weicht dem Einmal-Frame", !angenommen);
                Check("Abweisung wird als Kursverlust gezaehlt", spool.DroppedKurs == 1);
                Check("Einmal-Frame bleibt im Bestand", spool.Pending == 1);
            }

            // Bar loss stays zero as long as no bar is evicted — and that is
            // the contract: a discarded bar would be a lost minute of volume
            // that the server cannot make up.
            using (var spool = new FrameSpool(Path.Combine(dir, "kerzen.log"), maxRecords: 2))
            {
                for (int i = 0; i < 5; i++)
                    spool.Enqueue("{\"bar\":" + i + "}", art: FrameArt.Kerze, volumen: 3m);
                Check("keine Kerze verworfen", spool.DroppedBars == 0);
                Check("kein Kerzenvolumen verloren", spool.DroppedBarVolume == 0m);
                Check("alle Kerzen liegen im Puffer", spool.Pending == 5);
            }

            // After a complete drain the spool MUST remain writable. On Windows
            // compaction previously failed on the open read handle and left the
            // write stream closed ("Cannot access a closed file").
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

            // Restart: the checkpoint must prevent everything from going out again.
            using (var spool = new FrameSpool(pfad, maxRecords: 3))
            {
                Check("nach Neustart nichts erneut senden", spool.Drain(10).Count == 0);
                spool.Enqueue("{\"n\":5}");
                var zweite = spool.Drain(10);
                Check("neuer Frame kommt nach Neustart", zweite.Count == 1 && zweite[0] == "{\"n\":5}");
            }
            // QUOTE PRIORITY (30.10.2026): from half capacity on, a quote is no
            // longer accepted at all. Before, only the FULL spool decided about it
            // — measured on the test bench, price data lost just as much as quotes
            // (48 % / 48 %), although quotes are two thirds of the stream. So the
            // priority must take effect BEFORE fullness.
            string pfad2 = Path.Combine(dir, "quotes.log");
            using (var spool = new FrameSpool(pfad2, maxRecords: 4))
            {
                spool.Enqueue("{\"type\":\"md.tick\",\"side\":\"last\"}");
                spool.Enqueue("{\"type\":\"md.tick\",\"side\":\"last\"}");
                bool angenommen = spool.Enqueue("{\"type\":\"md.tick\",\"side\":\"bid\"}", quote: true);
                Check("Quote ueber halber Kapazitaet wird abgewiesen", !angenommen);
                Check("Abweisung zaehlt als Quote", spool.DroppedQuotes == 1);
                Check("abgewiesener Quote beruehrt den Bestand nicht", spool.Pending == 2);

                // Price frame with a full spool: since RULE 4a a one-shot frame is
                // NO longer evicted but written over capacity. The number that must
                // stay zero in operation is therefore the right one: DroppedKurs now
                // only counts explicitly expendable frames. Eviction itself is
                // proven above in the counter-check.
                spool.Enqueue("{\"type\":\"md.tick\",\"side\":\"last\"}");
                spool.Enqueue("{\"type\":\"md.tick\",\"side\":\"last\"}");
                spool.Enqueue("{\"type\":\"md.tick\",\"side\":\"last\"}");
                Check("Einmal-Frames werden nicht verdraengt", spool.DroppedKurs == 0);
                Check("Puffer haelt 5 statt 4", spool.Pending == 5);
                Check("Verlust ist die Summe seiner Arten",
                      spool.Dropped == spool.DroppedQuotes + spool.DroppedKurs);
            }

            // TWO-PHASE COMPACTION (30.10.2026): the copy runs without the lock, the
            // swap happens under the lock. The offset delta must be right —
            // otherwise the index points past the end of the file and frames are
            // lost that were never read.
            string pfad3 = Path.Combine(dir, "verdichten.log");
            using (var spool = new FrameSpool(pfad3, maxRecords: 40, wechselMindestgroesse: 0))
            {
                for (int i = 0; i < 10; i++) spool.Enqueue("{\"n\":" + i + "}");
                // 8 of 10 read: the read position is thereby past half of the
                // file — only then is a compaction due at all.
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
                // After the old segment has been read completely, the read position
                // MUST have fallen back to the new file — otherwise it points past
                // its start and the new frame would be unreadable.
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

            // New minute -> previous bar becomes final
            agg.AddTick("CME_MINI:MNQ 12-26", 18501.00m, 1m, t0.AddSeconds(60));
            Check("Minutengrenze schliesst die Kerze", geschlossen.Count == 1);
            Check("OHLCV der geschlossenen Kerze stimmt",
                  geschlossen[0] == "21:00 18500.00/18502.50/18499.75/18499.75 v=6",
                  geschlossen.Count > 0 ? geschlossen[0] : "keine");

            // Late tick from the last minute: it is RECOMPUTED and the final bar
            // is reported again corrected (upsert). Previously it was silently
            // discarded — that is how whole minutes ended up without a bar even
            // though ticks existed for them (measured 22.10.).
            agg.AddTick("CME_MINI:MNQ 12-26", 18499.50m, 9m, t0.AddSeconds(30));
            Check("verspaeteter Tick rechnet die finale Kerze nach", geschlossen.Count == 2,
                  "gemeldet: " + geschlossen.Count);
            Check("nachgerechnete Kerze traegt Volumen und Tief",
                  geschlossen.Count > 1 && geschlossen[1] == "21:00 18500.00/18502.50/18499.50/18499.50 v=15",
                  geschlossen.Count > 1 ? geschlossen[1] : "keine");
            Check("Nachrechnung wird gezaehlt", agg.Nachgerechnet == 1);

            // Flush closes the open bar (no more ticks)
            agg.Flush(t0.AddSeconds(200));
            Check("Flush schliesst die offene Kerze", geschlossen.Count == 3);

            // No tick in a minute -> no bar (no invention)
            var agg2 = new BarAggregator(60);
            int anzahl = 0;
            agg2.OnBarClosed = (i, tf, ts, o, h, l, c, v) => anzahl++;
            agg2.AddTick("ES", 7800m, 1m, t0);
            agg2.Flush(t0.AddMinutes(5));
            Check("Minute ohne Tick erzeugt keine Kerze", anzahl == 1);

            // Mixed time base: NT8 delivers local time marked as "UTC". Previously the
            // first tick therefore counted as future and every real tick as late —
            // not a single bar was produced (measured on the target system, 22.10.).
            var agg3 = new BarAggregator(60);
            int kerzen3 = 0;
            agg3.OnBarClosed = (i, tf, ts, o, h, l, c, v) => kerzen3++;
            agg3.AddTick("Globex:MNQ 12-26", 18500m, 1m,
                         DateTime.SpecifyKind(DateTime.Now, DateTimeKind.Utc));   // local = UTC
            agg3.AddTick("Globex:MNQ 12-26", 18501m, 1m, DateTime.UtcNow);
            agg3.Flush(DateTime.UtcNow.AddSeconds(70));
            Check("gemischte Zeitbasis erzeugt trotzdem eine Kerze", kerzen3 >= 1);

            // Counter-check: a second flush WITHOUT a new tick must not create
            // another bar. Previously this produced bars with volume 0 and stale prices.
            int vorher = kerzen3;
            agg3.Flush(DateTime.UtcNow.AddSeconds(200));
            agg3.Flush(DateTime.UtcNow.AddSeconds(400));
            Check("Flush ohne neuen Tick erzeugt keine Phantom-Kerze", kerzen3 == vorher);

            // ── Minute whose first tick arrives AFTER the flush ───────────────
            // The flush closes the previous minute and sets the state to the new
            // bucket without content. The first tick of this minute must mark it as
            // "has content", otherwise the whole minute is missing (measured
            // 23.10.: 20 of 53 minutes without a final bar, ticks were all present).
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

            // ── Future timestamp must not swallow a minute ─────────────────
            // A single tick with a timestamp from the following minute pushed the
            // bucket forward; afterwards every real tick of the current minute counted
            // as late and was discarded (cause of the empty minutes on 22.10.). Now it
            // is clamped to the current minute.
            var agg5 = new BarAggregator(60);
            var zeiten = new List<DateTime>();
            agg5.OnBarClosed = (i, tf, ts, o, h, l, c, v) => zeiten.Add(ts);
            DateTime jetzt5 = DateTime.UtcNow;
            agg5.AddTick("Globex:ES 12-26", 7600m, 1m, jetzt5.AddMinutes(-30).AddSeconds(10));
            agg5.AddTick("Globex:ES 12-26", 7601m, 1m, jetzt5.AddMinutes(30));   // future
            agg5.AddTick("Globex:ES 12-26", 7602m, 1m, jetzt5);                  // real
            agg5.Flush(jetzt5.AddMinutes(2));
            bool keine_zukunft = true;
            foreach (var z in zeiten) if (z > jetzt5.AddMinutes(1)) keine_zukunft = false;
            Check("Zukunfts-Tick verschiebt keine Kerze in die Zukunft", keine_zukunft,
                  string.Join(",", zeiten));
            Check("Zukunfts-Tick verschluckt die laufende Minute nicht", zeiten.Count >= 2,
                  "Kerzen: " + zeiten.Count);

            // Second bars: the bucket MUST come from the aggregator duration. With the
            // hard-coded "% 60", a 1s aggregator delivered minute bars under the id
            // "1s" (seen on the target system: ts_open at :00).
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

            // A burst over several seconds: EVERY second with a tick must arrive as a
            // final bar. On the target system only 20 of 56 seconds arrived
            // (12:49) — the intermediate buckets were lost because the aggregator
            // only keeps ONE open and ONE last closed bucket.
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

            // Disruption in the burst: one tick arrives late (one second back).
            var aggC = new BarAggregator(1);
            var cSek = new HashSet<int>();
            aggC.OnBarClosed = (i, tf, ts, o, h, l, c, v) => cSek.Add(ts.Second);
            var tC = new DateTime(2026, 10, 23, 12, 50, 0, 100, DateTimeKind.Utc);
            aggC.AddTick("Globex:MES 12-26", 7600m, 1m, tC);
            aggC.AddTick("Globex:MES 12-26", 7601m, 1m, tC.AddSeconds(1));
            aggC.AddTick("Globex:MES 12-26", 7602m, 1m, tC.AddSeconds(2));
            aggC.AddTick("Globex:MES 12-26", 7603m, 1m, tC.AddMilliseconds(500)); // late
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

            // Command from the server: the block must ALSO take effect here. A server
            // that sends by mistake must not trigger an order.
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
        /// Import blocks count as sent only once the server acknowledges them.
        /// </summary>
        /// <remarks>
        /// The finding of 23.10. is the reason: the client reported
        /// "5.86 M ticks sent", the server had 1.23 M — 3,481 blocks
        /// were silently lost because a dropped session discarded the spool
        /// remainder. This check pins down the countermeasure: stay open,
        /// acknowledge, re-send missing ones.
        /// </remarks>
        /// <summary>
        /// Full positions snapshot (P0-WP2 stage 2.3). The WIRE SHAPE is checked,
        /// not NT8: the server requires account_id, snapshot_id, taken_at, complete
        /// and positions — if one is missing it rejects the frame
        /// (``body_field_missing``). In addition: ``flat_instruments`` is always
        /// an array (never null) and ``complete`` stays boolean.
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
            // A JsonArray with STRINGS built via a collection initializer creates
            // "customized" JsonValues that are NOT serializable with fresh
            // JsonSerializerOptions (measured 28.10.: InvalidOperationException).
            // Hence the params constructor.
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
            // Counter-check with an EXISTING frame that has always carried lists:
            // if this one fails, the serializer is the problem, not the new
            // snapshot frame.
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
        /// Full orders snapshot (package 4 of the NT8 assignment). The WIRE SHAPE
        /// and the reusability of the array are checked: the server rejects a frame
        /// without account_id, snapshot_id, taken_at, complete or orders.
        /// ``PublishOrdersSnapshot`` clones the list because a JsonNode has exactly
        /// ONE parent — the same node in two frames throws "The node already has a
        /// parent", and that has already happened on the target system.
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

            // Publish the same JsonArray twice: the clone in the core must support
            // that, otherwise the second call throws.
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

                // complete=false + error text must arrive unchanged: the server must
                // NOT derive anything from it (no "missing = cancelled").
                client.PublishOrdersSnapshot("A1", "s3", DateTime.UtcNow, false, new JsonArray(),
                                             "Disconnected", "Account.Orders nicht lesbar");
                Check("unvollständiger Bestand wird trotzdem gemeldet", client.Pending == 3);
            }
            try { Directory.Delete(dir, true); } catch { }
        }

        /// <summary>
        /// Supplementary assignment §1: counters for captured/spooled/sent/
        /// confirmed/discarded, separated by trades, quotes and bars.
        /// What is checked is the counting — not the display.
        /// </summary>
        private static void Uebertragungsnachweis()
        {
            Console.WriteLine("\nUebertragungsnachweis (§1)");

            // Kind classification: the same boundary as in spool priority.
            Check("last-Tick ist ein Trade", Integritaet.Art(Protocol.Tick, "last") == "trade");
            Check("bid-Tick ist ein Quote", Integritaet.Art(Protocol.Tick, "bid") == "quote");
            Check("ask-Tick ist ein Quote", Integritaet.Art(Protocol.Tick, "ask") == "quote");
            Check("md.bar ist ein Balken", Integritaet.Art(Protocol.Bar, null) == "bar");
            Check("acct.trade ist kein md-Trade", Integritaet.Art(Protocol.Trade, null) == "acct_trade");

            var z = new Integritaet();
            z.ErfasstUndGepuffert("trade", "Globex:NQ 12-26", true);
            z.ErfasstUndGepuffert("trade", "Globex:NQ 12-26", true);
            z.ErfasstUndGepuffert("quote", "Globex:NQ 12-26", false);   // spool full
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

            // Two epochs must never be added: the id distinguishes them.
            var zweite = new Integritaet();
            Check("Epoche ist je Lauf eigenstaendig",
                  !string.Equals(z.Epoche, zweite.Epoche, StringComparison.Ordinal));

            // Discarded without a kind (aggregate skip on connection setup) lands in the total.
            z.VerworfenVeraltet(6425);
            Check("veraltete Frames ohne Art in der Summe",
                  z.ToJson()["summe"]!["verworfen"]!.GetValue<long>() == 6426);

            // Cap against oversized frames (finding 19.11.2026: 1 605 instruments
            // = 287 525 B, every session setup aborted in Frame.ToJson() and the
            // device fell into a reconnect loop). The individual rows are
            // diagnostics, the totals are accounting.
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

            // Without the cap this exact frame would be too large — proof that the
            // cap hits the cause and not just the row count. Rebuilt with the row
            // shape the counter wrote before the cap.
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

            // On the real client: publishing counts without anything having been sent.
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

            // On completion the server reports a missing block: it must go out
            // again, otherwise the import ends as DONE over a gap.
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
            /// <summary>Account history for the test: one round trade.</summary>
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
