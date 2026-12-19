// Self-test of the pipe side of WP-04 — the C# half of protocol 1.
//
// No NinjaTrader, no Windows, no network connection: the service runs over
// a duplex memory stream, the source is a stub. This tests the framing
// (greeting, sequence, block boundary, hash, completion, named failure)
// on THIS machine — what is still missing is the real BarsRequest, and
// that is recorded as a limit in KNOWN_LIMITATIONS.md instead of as a claim.
//
// The most important check point is the GOLDEN HASH: it was computed with the PYTHON
// side (`qril_connect.history.canonical_row`, `hashlib.sha256`) over exactly these
// three rows. If the hashes match, both implementations mean
// the same bytes — the contract is then not only described but proven.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading;
using QrilConnector.Core;

namespace QrilConnector.SelfTest
{
    internal static class HistoryPipeChecks
    {
        private static int _fehler;

        /// <summary>Computed by the Python side: hashlib.sha256 over the three
        /// canonical rows.</summary>
        private const string GoldenSha =
            "0f175c16b4f73292fe8231bad8cd32911eb715abf47371481f9e7e26b5dc86e1";

        private static void Check(string name, bool ok, string? detail = null)
        {
            if (ok) { Console.WriteLine($"  ok   {name}"); return; }
            _fehler++;
            Console.WriteLine($"  FAIL {name}{(detail is null ? "" : " — " + detail)}");
        }

        private static List<HistoryRow> DreiZeilen()
        {
            return new List<HistoryRow>
            {
                new HistoryRow
                {
                    BarUtcUs = 1767364260000000, Instrument = "ES", Contract = "ES 12-26",
                    Open = "21034.25", High = "21036", Low = "21030.5", Close = "21035.75", Volume = 137,
                },
                new HistoryRow
                {
                    BarUtcUs = 1767364320000000, Instrument = "ES", Contract = "ES 12-26",
                    Open = "21035.75", High = "21040.25", Low = "21033", Close = "21038.5", Volume = 212,
                },
                new HistoryRow
                {
                    BarUtcUs = 1767364380000000, Instrument = "ES", Contract = "ES 12-26",
                    Open = "21038.5", High = "21039", Low = "21031.25", Close = "21032.75", Volume = 98,
                },
            };
        }

        private sealed class FakeSource : IHistorySource
        {
            private readonly IList<HistoryRow> _rows;
            private readonly bool _truncated;
            public string? LetzteAnfrage;
            public int Aufrufe;

            public FakeSource(IList<HistoryRow> rows, bool truncated = false)
            {
                _rows = rows;
                _truncated = truncated;
            }

            public HistoryBatch Fetch(HistoryQuery query)
            {
                Aufrufe++;
                LetzteAnfrage = query.Kind + " " + query.Instrument + " " + query.Contract
                                + " " + query.Start.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture)
                                + ".." + query.End.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture)
                                + " max=" + query.MaxRowsPerBlock;
                return new HistoryBatch
                {
                    Rows = new List<HistoryRow>(_rows),
                    Truncated = _truncated,
                    Source = "fake",
                    Note = "selftest",
                };
            }
        }

        private static JsonObject Anfrage(string id, int maxRows = 5000, string kind = "minute")
        {
            return new JsonObject
            {
                ["protocol"] = 1,
                ["type"] = "hist.request",
                ["id"] = id,
                ["instrument"] = "ES",
                ["contract"] = "ES 12-26",
                ["kind"] = kind,
                ["start"] = "2026-01-02",
                ["end"] = "2026-01-02",
                ["timeframe"] = "1m",
                ["tz"] = "UTC",
                ["max_rows_per_block"] = maxRows,
            };
        }

        /// <summary>
        /// Writes a complete run as a frame file (one frame per line). That lets
        /// the PYTHON side read the same frames with its real `HistoryStream` —
        /// the proof across the language boundary, without an agent having to
        /// hang off a real pipe.
        /// </summary>
        public static int Emit(string path)
        {
            List<JsonObject> frames = Fahre(DreiZeilen(), Anfrage("emit-1"), out _);
            var text = new StringBuilder();
            foreach (JsonObject frame in frames) text.Append(frame.ToJsonString()).Append('\n');
            File.WriteAllText(path, text.ToString(), new UTF8Encoding(false));
            Console.WriteLine("history frames written: " + path + " (" + frames.Count + " frames)");
            return _fehler == 0 ? 0 : 1;
        }

        /// <summary>
        /// Writes a snapshot run as a frame file so the Python side can read it
        /// with its real `quotes.snapshot()` (cross-check across the language boundary).
        /// </summary>
        public static int EmitQuote(string path)
        {
            var quelle = new FakeQuoteSource(Schnappschuss());
            var server = new AddonServer(new FakeSource(DreiZeilen()), "0.2.0", "8.1.8.4", null, quelle);
            List<JsonObject> frames = Fahre(server, QuoteAnfrage("quote-emit-1"), out _);
            var text = new StringBuilder();
            foreach (JsonObject frame in frames) text.Append(frame.ToJsonString()).Append('\n');
            File.WriteAllText(path, text.ToString(), new UTF8Encoding(false));
            Console.WriteLine("quote frames written: " + path + " (" + frames.Count + " frames)");
            return _fehler == 0 ? 0 : 1;
        }

        public static int Run()
        {
            Console.WriteLine("\nPipe-Protokoll 1 (WP-04, C#-Hälfte)");
            Konstanten();
            GoldenerHash();
            GluecklicherAbruf();
            Blockgrenze();
            AbgelehnteAnfragen();
            Fenster();
            Grenzen();
            Quotes();
            Orders();
            return _fehler;
        }

        private static void Konstanten()
        {
            Check("Protokollversion ist 1", HistoryWire.ProtocolVersion == 1);
            Check("Rohrname ist 'qril-connect' (Vertrag mit der Python-Seite)",
                HistoryWire.PipeName == "qril-connect", HistoryWire.PipeName);
            Check("Framegrenze ist 4 MiB", HistoryWire.MaxFrameBytes == 4 * 1024 * 1024);
            Check("Typen stimmen mit history.py",
                HistoryWire.TypeHello == "hello" && HistoryWire.TypeRequest == "hist.request"
                && HistoryWire.TypeBlock == "hist.block" && HistoryWire.TypeDone == "hist.done"
                && HistoryWire.TypeError == "hist.error");
            Check("Preisformat ist invariant und ohne Exponent",
                HistoryWire.Price(21034.25) == "21034.25" && HistoryWire.Price(21036.0) == "21036"
                && HistoryWire.Price(0.5m) == "0.5",
                HistoryWire.Price(21034.25) + "/" + HistoryWire.Price(21036.0));
            Check("Zeit in Mikrosekunden seit der Epoche",
                HistoryWire.ToUnixMicros(new DateTime(2026, 1, 2, 14, 31, 0, DateTimeKind.Utc)) == 1767364260000000,
                HistoryWire.ToUnixMicros(new DateTime(2026, 1, 2, 14, 31, 0, DateTimeKind.Utc))
                    .ToString(CultureInfo.InvariantCulture));
        }

        private static void GoldenerHash()
        {
            List<HistoryRow> rows = DreiZeilen();
            Check("canonical row: Reihenfolge und Trenner wie in history.py",
                rows[0].Canonical() == "1767364260000000|ES|ES 12-26|21034.25|21036|21030.5|21035.75|137",
                rows[0].Canonical());
            string sha = HistoryWire.Sha256Hex(rows);
            Check("Stream-Hash == von Python berechneter Hash", sha == GoldenSha, sha);
        }

        /// <summary>A full run: greeting, request, blocks, completion.</summary>
        private static void GluecklicherAbruf()
        {
            List<JsonObject> frames = Fahre(DreiZeilen(), Anfrage("req-1"), out _);
            Check("erster Frame ist hello", frames.Count > 0 && Typ(frames[0]) == "hello",
                frames.Count > 0 ? Typ(frames[0]) : "kein Frame");
            if (frames.Count > 0)
            {
                Check("hello trägt Protokoll 1 und Produktnamen",
                    Zahl(frames[0], "protocol") == 1 && Text(frames[0], "product") == "QRIL Connect");
            }
            JsonObject? block = Finde(frames, "hist.block", 0);
            JsonObject? done = Finde(frames, "hist.done", 0);
            Check("genau ein Block", frames.FindAll(f => Typ(f) == "hist.block").Count == 1);
            Check("Block trägt seq 0 und quality ok",
                block != null && Zahl(block, "seq") == 0 && Text(block, "quality") == "ok");
            Check("Block gehört zur Anfrage (id)", block != null && Text(block, "id") == "req-1");
            JsonArray? rows = block?["rows"] as JsonArray;
            Check("Block trägt 3 Zeilen", rows != null && rows.Count == 3);
            JsonNode? ersteZahl = rows != null && rows.Count > 0 ? rows[0]?["open"] : null;
            Check("Preise reisen als STRING, nicht als JSON-Zahl",
                ersteZahl is JsonValue v && v.GetValueKind() == JsonValueKind.String,
                ersteZahl?.ToJsonString() ?? "fehlt");
            Check("Abschluss meldet blocks/rows wie geliefert",
                done != null && Zahl(done, "blocks") == 1 && Zahl(done, "rows") == 3);
            Check("Abschluss trägt den Stream-Hash", done != null && Text(done, "rows_sha256") == GoldenSha);
            Check("Abschluss trägt truncated=false", done != null && Text(done, "truncated") == "false");
            Check("Abschluss trägt die Quelle der Zeilen", done != null && Text(done, "source") == "fake");
        }

        /// <summary>`max_rows_per_block` is a limit, not a recommendation.</summary>
        private static void Blockgrenze()
        {
            List<JsonObject> frames = Fahre(DreiZeilen(), Anfrage("req-2", maxRows: 1), out _);
            List<JsonObject> blocks = frames.FindAll(f => Typ(f) == "hist.block");
            Check("drei Blöcke bei max_rows_per_block=1", blocks.Count == 3, blocks.Count.ToString(CultureInfo.InvariantCulture));
            bool seqOk = true;
            for (int i = 0; i < blocks.Count; i++)
                if (Zahl(blocks[i], "seq") != i) seqOk = false;
            Check("seq läuft lückenlos ab 0", seqOk);
            JsonObject? done = Finde(frames, "hist.done", 0);
            JsonArray? nurHistorie = frames.Count > 0 ? frames[0]["features"] as JsonArray : null;
            Check("ein Add-on ohne Quote-Quelle meldet nur 'history'",
                nurHistorie != null && nurHistorie.Count == 1 && nurHistorie[0]?.ToString() == "history",
                nurHistorie == null ? "kein features-Feld" : nurHistorie.ToJsonString());

            Check("Abschluss zählt die Blöcke, nicht die Anfrage",
                done != null && Zahl(done, "blocks") == 3);

            List<JsonObject> truncated = Fahre(DreiZeilen(), Anfrage("req-3"), out _, truncated: true);
            JsonObject? doneT = Finde(truncated, "hist.done", 0);
            Check("truncated wird durchgereicht, nicht geglättet",
                doneT != null && Text(doneT, "truncated") == "true");
        }

        /// <summary>Every rejection is a named failure — not an open pipe.</summary>
        private static void AbgelehnteAnfragen()
        {
            var source = new FakeSource(DreiZeilen());
            var server = new AddonServer(source, "0.2.0", "8.1.8.4");

            JsonObject kaputteArt = Anfrage("req-4", kind: "hour");
            List<JsonObject> frames = Fahre(server, kaputteArt, out _);
            JsonObject? error = Finde(frames, "hist.error", 0);
            Check("unbekannte kind ⇒ hist.error BAD_REQUEST",
                error != null && Text(error, "code") == "BAD_REQUEST",
                error == null ? "kein hist.error" : Text(error, "code"));

            JsonObject falscherTyp = Anfrage("req-5");
            falscherTyp["type"] = "hist.done";
            frames = Fahre(server, falscherTyp, out _);
            error = Finde(frames, "hist.error", 0);
            Check("falscher Typ ⇒ hist.error statt stillem Abschluss",
                error != null && Text(error, "code") == "BAD_REQUEST");

            var leer = new FakeSource(new List<HistoryRow>());
            var leerServer = new AddonServer(leer, "0.2.0", "8.1.8.4");
            frames = Fahre(leerServer, Anfrage("req-6"), out _);
            error = Finde(frames, "hist.error", 0);
            Check("leere Quelle ⇒ hist.error NO_DATA (kein leerer PASS)",
                error != null && Text(error, "code") == "NO_DATA",
                error == null ? "kein hist.error" : Text(error, "code"));

            JsonObject ohneDatum = Anfrage("req-7");
            ohneDatum["start"] = "02.01.2026";
            frames = Fahre(server, ohneDatum, out _);
            error = Finde(frames, "hist.error", 0);
            Check("kein ISO-Datum ⇒ BAD_REQUEST (nichts wird geraten)",
                error != null && Text(error, "code") == "BAD_REQUEST");
        }

        private static void Fenster()
        {
            JsonObject mitFenster = Anfrage("req-w1");
            mitFenster["window_start_us"] = 1796947200000000L;
            mitFenster["window_end_us"] = 1797026400000000L;
            HistoryQuery? query = null;
            try { query = HistoryQuery.FromFrame(mitFenster); }
            catch (HistoryRefused) { }
            Check("Session-Fenster wird als UTC-Mikrosekunden gelesen",
                query != null && query.WindowStartUs == 1796947200000000L
                    && query.WindowEndUs == 1797026400000000L);

            string? einzeln = null;
            try
            {
                JsonObject halb = Anfrage("req-w2");
                halb["window_start_us"] = 1796947200000000L;
                HistoryQuery.FromFrame(halb);
            }
            catch (HistoryRefused r) { einzeln = r.Code; }
            Check("halbes Fenster ⇒ BAD_REQUEST (kein stiller Ersatz)",
                einzeln == "BAD_REQUEST", einzeln);

            string? verdreht = null;
            try
            {
                JsonObject kaputt = Anfrage("req-w3");
                kaputt["window_start_us"] = 200L;
                kaputt["window_end_us"] = 100L;
                HistoryQuery.FromFrame(kaputt);
            }
            catch (HistoryRefused r) { verdreht = r.Code; }
            Check("Fensterende vor Fensteranfang ⇒ BAD_REQUEST",
                verdreht == "BAD_REQUEST", verdreht);
        }

        private static void Grenzen()
        {
            var zuGross = new JsonObject { ["x"] = new string('a', HistoryWire.MaxFrameBytes + 1) };
            bool refused = false;
            try { HistoryWire.Encode(zuGross); }
            catch (HistoryRefused r) { refused = r.Code == "BAD_REQUEST"; }
            Check("Frame über 4 MiB wird verweigert, nicht geschrieben", refused);

            //: A block that breaches half the limit must be split — otherwise the
            //: next frame tips into the error. Here the BYTE limit drives the split
            //: (max_rows_per_block is deliberately large at 5000): 300 rows with a
            //: long contract name together exceed 2 MiB, individually far below.
            string langerKontrakt = new string('X', 20000);
            var viele = new List<HistoryRow>();
            for (int i = 0; i < 300; i++)
            {
                viele.Add(new HistoryRow
                {
                    BarUtcUs = 1767364260000000 + i * 60000000L,
                    Instrument = "ES",
                    Contract = langerKontrakt,
                    Open = "2103" + i.ToString("D2", CultureInfo.InvariantCulture) + ".25",
                    High = "21040.25", Low = "21030.5", Close = "21035.75", Volume = 137,
                });
            }
            List<JsonObject> frames = Fahre(viele, Anfrage("req-8", maxRows: 5000), out _);
            List<JsonObject> blocks = frames.FindAll(f => Typ(f) == "hist.block");
            JsonObject? done = Finde(frames, "hist.done", 0);
            Check("grosse Reihe wird in mehrere Blöcke geteilt", blocks.Count > 1,
                blocks.Count.ToString(CultureInfo.InvariantCulture));
            Check("Abschluss deckt sich mit der Zeilenzahl der Quelle",
                done != null && Zahl(done, "rows") == viele.Count);
            bool hashOk = done != null && Text(done, "rows_sha256") == HistoryWire.Sha256Hex(viele);
            Check("Hash über alle Blöcke hinweg gleich dem Hash der Quelle", hashOk);
        }

        // -- Price snapshot (OB-06) ------------------------------------------------

        private sealed class FakeQuoteSource : IQuoteSource
        {
            private readonly QuoteSnapshot _snapshot;
            public int Aufrufe;

            public FakeQuoteSource(QuoteSnapshot snapshot)
            {
                _snapshot = snapshot;
            }

            public QuoteSnapshot Read(QuoteRequest request)
            {
                Aufrufe++;
                return _snapshot;
            }
        }

        private static QuoteSnapshot Schnappschuss(bool mitBuch = false)
        {
            var snapshot = new QuoteSnapshot
            {
                Instrument = "ES",
                Contract = "ES 12-26",
                Last = "21038.5",
                LastUtcUs = 1767400000000000 - 2000000,
                TakenUtcUs = 1767400000000000,
                Source = "BarsRequest",
            };
            if (mitBuch)
            {
                snapshot.Bid = "21038.25";
                snapshot.Ask = "21038.75";
            }
            return snapshot;
        }

        private static JsonObject QuoteAnfrage(string id, bool mitInstrument = true)
        {
            var frame = new JsonObject
            {
                ["protocol"] = 1,
                ["type"] = "quote.request",
                ["id"] = id,
                ["contract"] = "ES 12-26",
            };
            if (mitInstrument) frame["instrument"] = "ES";
            return frame;
        }

        private static void Quotes()
        {
            var quelle = new FakeQuoteSource(Schnappschuss());
            var server = new AddonServer(new FakeSource(DreiZeilen()), "0.2.0", "8.1.8.4", null, quelle);

            List<JsonObject> frames = Fahre(server, QuoteAnfrage("q-1"), out _);
            JsonObject? snapshot = Finde(frames, "quote.snapshot", 0);
            JsonObject? done = Finde(frames, "quote.done", 0);
            Check("Snapshot kommt als eigener Frame",
                snapshot != null, frames.Count.ToString(CultureInfo.InvariantCulture));
            Check("Snapshot trägt den letzten Preis als STRING",
                snapshot != null && Text(snapshot, "last") == "21038.5",
                snapshot == null ? "fehlt" : Text(snapshot, "last"));
            JsonArray? offered = frames.Count > 0 ? frames[0]["features"] as JsonArray : null;
            var namen = new List<string>();
            if (offered != null) foreach (JsonNode? item in offered) namen.Add(item?.ToString() ?? "");
            Check("hello meldet die Fähigkeiten dieser Fassung",
                namen.Contains("history") && namen.Contains("quotes"),
                string.Join(",", namen));

            JsonNode? bid = snapshot?["bid"];
            JsonNode? ask = snapshot?["ask"];
            Check("nicht gemeldetes Bid/Ask wird WEGGELASSEN (keine 0)",
                bid == null && ask == null,
                (bid?.ToJsonString() ?? "null") + "/" + (ask?.ToJsonString() ?? "null"));
            Check("beide Zeitstempel reisen mit",
                snapshot != null && Zahl(snapshot, "last_utc_us") > 0 && Zahl(snapshot, "taken_utc_us") > 0);
            Check("Abschluss meldet delivered=1 und nennt den Kontrakt",
                done != null && Zahl(done, "delivered") == 1 && Text(done, "contract") == "ES 12-26");
            Check("Abschluss und Snapshot gehören zur Anfrage",
                done != null && Text(done, "id") == "q-1" && snapshot != null && Text(snapshot, "id") == "q-1");
            Check("die Quelle wird genau einmal gefragt", quelle.Aufrufe == 1, quelle.Aufrufe.ToString(CultureInfo.InvariantCulture));

            var mitBuch = new FakeQuoteSource(Schnappschuss(mitBuch: true));
            var serverBuch = new AddonServer(new FakeSource(DreiZeilen()), "0.2.0", "8.1.8.4", null, mitBuch);
            List<JsonObject> framesBuch = Fahre(serverBuch, QuoteAnfrage("q-2"), out _);
            JsonObject? snapshotBuch = Finde(framesBuch, "quote.snapshot", 0);
            Check("gemeldetes Bid/Ask wird gemeldet",
                snapshotBuch != null && Text(snapshotBuch, "bid") == "21038.25"
                && Text(snapshotBuch, "ask") == "21038.75");

            //: An add-on without a quote source must not pretend it has one.
            var ohne = new AddonServer(new FakeSource(DreiZeilen()), "0.2.0", "8.1.8.4");
            var quelleOhne = new FakeSource(DreiZeilen());
            List<JsonObject> framesOhne = Fahre(ohne, QuoteAnfrage("q-3"), out _);
            JsonObject? error = Finde(framesOhne, "hist.error", 0);
            Check("ohne Quote-Quelle ⇒ hist.error NOT_SUPPORTED",
                error != null && Text(error, "code") == "NOT_SUPPORTED",
                error == null ? "kein hist.error" : Text(error, "code"));

            List<JsonObject> framesOhneInstrument = Fahre(server, QuoteAnfrage("q-4", mitInstrument: false), out _);
            error = Finde(framesOhneInstrument, "hist.error", 0);
            Check("Snapshot ohne Instrument ⇒ BAD_REQUEST",
                error != null && Text(error, "code") == "BAD_REQUEST");

            var unbekannt = new JsonObject { ["protocol"] = 1, ["type"] = "md.tick", ["id"] = "q-5" };
            List<JsonObject> framesUnbekannt = Fahre(server, unbekannt, out _);
            error = Finde(framesUnbekannt, "hist.error", 0);
            Check("unbekannter Typ nennt beide erwarteten Typen",
                error != null && Text(error, "detail").Contains("quote.request"),
                error == null ? "kein hist.error" : Text(error, "detail"));
        }

        // -- OB-07: the third command on the same pipe -----------------------------

        /// <summary>
        /// `order.submit`: the greeting decides what is offered, and a rejection is a
        /// response (order.rejected), not a connection failure. The sink here is a stub — the
        /// guard itself is checked in <see cref="OrderGatewayChecks"/>.
        /// </summary>
        private static void Orders()
        {
            var quelle = new FakeQuoteSource(Schnappschuss());
            var ohneSink = new AddonServer(new FakeSource(DreiZeilen()), "0.2.0", "8.1.8.4", null, quelle);
            List<JsonObject> gruss = Fahre(ohneSink, new JsonObject { ["protocol"] = 1, ["type"] = "quote.request", ["id"] = "o-0", ["instrument"] = "ES", ["contract"] = "ES 12-26" }, out _);
            Check("Gruss ohne Order-Sink bietet 'orders' nicht an",
                gruss.Count > 0 && !Features(gruss[0]).Contains("orders"));

            var sink = new FakeOrderSink();
            var mitSink = new AddonServer(new FakeSource(DreiZeilen()), "0.2.0", "8.1.8.4", null, quelle, sink);
            List<JsonObject> gruss2 = Fahre(mitSink, new JsonObject { ["protocol"] = 1, ["type"] = "quote.request", ["id"] = "o-1", ["instrument"] = "ES", ["contract"] = "ES 12-26" }, out _);
            Check("Gruss mit Order-Sink bietet 'orders' an",
                gruss2.Count > 0 && Features(gruss2[0]).Contains("orders"),
                gruss2.Count == 0 ? "kein Gruss" : string.Join(",", Features(gruss2[0])));

            // Without client_order_id: an order you cannot find again is not passed on.
            List<JsonObject> ohneKennung = Fahre(mitSink, OrderAnfrage(null), out _);
            JsonObject? fehler = Finde(ohneKennung, OrderWire.TypeRejected, 0);
            Check("order.submit ohne client_order_id ⇒ order.rejected BAD_REQUEST",
                fehler != null && Text(fehler, "code") == "BAD_REQUEST",
                fehler == null ? "keine Antwort" : Text(fehler, "code"));
            Check("… und der Sink wurde nicht gerufen", sink.Aufrufe == 0, sink.Aufrufe.ToString());

            // Valid intent: the sink decides, the response carries its id.
            List<JsonObject> gueltig = Fahre(mitSink, OrderAnfrage("qrc-selftest-1"), out _);
            JsonObject? ack = Finde(gueltig, OrderWire.TypeAck, 0);
            Check("order.submit ⇒ order.ack mit der Kennung der Plattform",
                ack != null && Text(ack, "platform_order_id") == "NT-SELFTEST-1",
                ack == null ? "kein ack" : Text(ack, "platform_order_id"));
            Check("… und der Sink hat genau einmal uebergeben", sink.Aufrufe == 1, sink.Aufrufe.ToString());
            Check("… die Absicht kam vollstaendig an",
                sink.Letzte != null && sink.Letzte.Quantity == 2 && sink.Letzte.Side == "BUY"
                && sink.Letzte.OrderType == "LIMIT" && sink.Letzte.LimitPrice == 21000.5m,
                sink.Letzte == null ? "nichts angekommen" : sink.Letzte.OrderType + "/" + sink.Letzte.Quantity);

            // The sink rejects: the response names the reason, the pipe stays intact.
            var abweisend = new FakeOrderSink { Allow = false };
            var mitAbweisend = new AddonServer(new FakeSource(DreiZeilen()), "0.2.0", "8.1.8.4", null, quelle, abweisend);
            List<JsonObject> abgelehnt = Fahre(mitAbweisend, OrderAnfrage("qrc-selftest-2"), out _);
            JsonObject? nein = Finde(abgelehnt, OrderWire.TypeRejected, 0);
            Check("ablehnender Sink ⇒ order.rejected mit seinem Grund",
                nein != null && Text(nein, "detail").Contains("Orderwache"),
                nein == null ? "keine Antwort" : Text(nein, "detail"));

            // Wrong side: the frame is incomplete before the host sees it.
            var falsch = OrderAnfrage("qrc-selftest-3");
            falsch["side"] = "HOLD";
            List<JsonObject> seite = Fahre(mitSink, falsch, out _);
            JsonObject? seiteFehler = Finde(seite, OrderWire.TypeRejected, 0);
            Check("order.submit mit side=HOLD ⇒ BAD_REQUEST",
                seiteFehler != null && Text(seiteFehler, "code") == "BAD_REQUEST");
        }

        private static JsonObject OrderAnfrage(string? kennung)
        {
            var frame = new JsonObject
            {
                ["protocol"] = 1,
                ["type"] = OrderWire.TypeRequest,
                ["id"] = "order-1",
                ["account"] = "Sim101",
                ["instrument"] = "ES",
                ["contract"] = "ES 12-26",
                ["side"] = "BUY",
                ["quantity"] = 2,
                ["order_type"] = "LIMIT",
                ["limit_price"] = "21000.5"
            };
            if (kennung != null) frame["client_order_id"] = kennung;
            return frame;
        }

        private static List<string> Features(JsonObject hello)
        {
            var aus = new List<string>();
            if (hello == null) return aus;
            JsonArray? array = hello["features"] as JsonArray;
            if (array == null) return aus;
            foreach (JsonNode? node in array)
            {
                if (node != null) aus.Add(node.GetValue<string>());
            }
            return aus;
        }

        /// <summary>A sink that does nothing but respond — the guard is not its concern.</summary>
        private sealed class FakeOrderSink : IOrderSink
        {
            public bool Allow = true;
            public int Aufrufe;
            public OrderIntent? Letzte;

            public OrderOutcome Submit(OrderIntent intent)
            {
                Aufrufe++;
                Letzte = intent;
                if (!Allow) return OrderOutcome.Refused("ORDER_REFUSED", "Orderwache: Test");
                return OrderOutcome.Ok("NT-SELFTEST-1");
            }
        }

        // -- Test bench: duplex memory stream -------------------------------------

        private static List<JsonObject> Fahre(List<HistoryRow> rows, JsonObject request, out FakeSource source,
                                             bool truncated = false)
        {
            source = new FakeSource(rows, truncated);
            return Fahre(new AddonServer(source, "0.2.0", "8.1.8.4"), request, out _);
        }

        private static List<JsonObject> Fahre(AddonServer server, JsonObject request, out Exception? fehler)
        {
            Exception? aufgetreten = null;
            var duplex = new DuplexStream();
            var thread = new Thread(() =>
            {
                try { server.Serve(duplex.ServerSeite()); }
                catch (Exception ex) { aufgetreten = ex; }
            }) { IsBackground = true, Name = "selftest-history-serve" };
            thread.Start();

            Stream client = duplex.ClientSeite();
            var frames = new List<JsonObject>();
            try
            {
                JsonObject? hello = Lese(client);
                if (hello != null) frames.Add(hello);
                byte[] line = Encoding.UTF8.GetBytes(request.ToJsonString() + "\n");
                client.Write(line, 0, line.Length);
                client.Flush();
                while (true)
                {
                    JsonObject? frame = Lese(client);
                    if (frame == null) break;
                    frames.Add(frame);
                    //: After completion the run is over; the service
                    //: waits for the next connection, not for more lines.
                    string type = Typ(frame);
                    if (type == "hist.done" || type == "quote.done" || type == "hist.error") break;
                }
            }
            finally
            {
                duplex.Schliesse();
                thread.Join(TimeSpan.FromSeconds(5));
            }
            fehler = aufgetreten;
            if (fehler != null) Console.WriteLine("  Hinweis: " + fehler.GetType().Name + ": " + fehler.Message);
            return frames;
        }

        private static JsonObject? Lese(Stream stream)
        {
            var buffer = new MemoryStream();
            var one = new byte[1];
            while (true)
            {
                int read = stream.Read(one, 0, 1);
                if (read <= 0) return null;
                if (one[0] == (byte)'\n')
                {
                    string text = Encoding.UTF8.GetString(buffer.ToArray());
                    return JsonNode.Parse(text) as JsonObject;
                }
                buffer.WriteByte(one[0]);
                if (buffer.Length > HistoryWire.MaxFrameBytes) return null;
            }
        }

        private static string Typ(JsonObject frame) => Text(frame, "type");

        private static string Text(JsonObject frame, string name)
        {
            JsonNode? node = frame[name];
            if (node == null) return "";
            try
            {
                if (node.GetValueKind() == JsonValueKind.String) return node.GetValue<string>() ?? "";
                return node.ToJsonString();
            }
            catch { return ""; }
        }

        private static long Zahl(JsonObject frame, string name)
        {
            JsonNode? node = frame[name];
            if (node == null) return long.MinValue;
            try { return node.GetValue<long>(); }
            catch
            {
                try { return (long)node.GetValue<double>(); }
                catch { return long.MinValue; }
            }
        }

        private static JsonObject? Finde(List<JsonObject> frames, string type, int index)
        {
            var treffer = frames.FindAll(f => Typ(f) == type);
            return index < treffer.Count ? treffer[index] : null;
        }

        /// <summary>
        /// Two memory buffers that behave like a pipe: what one side writes the other
        /// reads, and an empty buffer blocks (instead of reporting EOF). That way the
        /// same code runs as on a real pipe, just without Windows.
        /// </summary>
        private sealed class DuplexStream
        {
            private readonly MemoryStream _zumDienst = new MemoryStream();
            private readonly MemoryStream _zumClient = new MemoryStream();
            private long _gelesenDienst;
            private long _gelesenClient;
            private readonly object _lock = new object();
            private bool _zu;

            public Stream ServerSeite() => new Seite(this, true);

            public Stream ClientSeite() => new Seite(this, false);

            public int Lies(bool dienst, byte[] buffer, int offset, int count)
            {
                lock (_lock)
                {
                    DateTime grenze = DateTime.UtcNow.AddSeconds(10);
                    while (true)
                    {
                        MemoryStream quelle = dienst ? _zumDienst : _zumClient;
                        long gelesen = dienst ? _gelesenDienst : _gelesenClient;
                        if (gelesen < quelle.Length)
                        {
                            int n = (int)Math.Min(count, quelle.Length - gelesen);
                            Array.Copy(quelle.GetBuffer(), gelesen, buffer, offset, n);
                            if (dienst) _gelesenDienst += n; else _gelesenClient += n;
                            return n;
                        }
                        if (_zu) return 0;
                        if (DateTime.UtcNow > grenze) return 0;
                        Monitor.Wait(_lock, 50);
                    }
                }
            }

            public void Schreib(bool dienst, byte[] buffer, int offset, int count)
            {
                lock (_lock)
                {
                    (dienst ? _zumClient : _zumDienst).Write(buffer, offset, count);
                    Monitor.PulseAll(_lock);
                }
            }

            public void Schliesse()
            {
                lock (_lock)
                {
                    _zu = true;
                    Monitor.PulseAll(_lock);
                }
            }

            private sealed class Seite : Stream
            {
                private readonly DuplexStream _owner;
                private readonly bool _dienst;

                public Seite(DuplexStream owner, bool dienst)
                {
                    _owner = owner;
                    _dienst = dienst;
                }

                public override bool CanRead => true;
                public override bool CanSeek => false;
                public override bool CanWrite => true;
                public override long Length => throw new NotSupportedException();
                public override long Position
                {
                    get => throw new NotSupportedException();
                    set => throw new NotSupportedException();
                }

                public override void Flush() { }

                public override int Read(byte[] buffer, int offset, int count)
                    => _owner.Lies(_dienst, buffer, offset, count);

                public override void Write(byte[] buffer, int offset, int count)
                    => _owner.Schreib(_dienst, buffer, offset, count);

                public override long Seek(long offset, SeekOrigin origin) => throw new NotSupportedException();
                public override void SetLength(long value) => throw new NotSupportedException();
            }
        }
    }
}
