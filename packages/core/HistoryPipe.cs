// Die Add-on-Seite des Pipe-Protokolls (Protokoll 1) — die C#-Hälfte von WP-04.
//
// Warum diese Datei in der Core liegt und NICHT in der NT8-Bindung: der Vertrag
// (Rahmung, Sequenz, Hash, Zählung, Abbruch) ist ohne NinjaTrader prüfbar. Der
// Selbsttest fährt jeden Frame über einen Duplex-Strom und vergleicht den
// Stream-Hash gegen den Wert, den die PYTHON-Seite berechnet — der Beweis, dass
// beide Seiten dieselben Bytes meinen, kostet keinen Windows-Host.
//
// Der Vertrag steht in `packages/sdk-python/src/qril_connect/history.py` und
// `ARCHITECTURE.md`, Abschnitt „Protocol 1". Hier wird er umgesetzt, nicht
// ausgelegt:
//
//   1. Ein JSON-Objekt je Zeile, UTF-8, nichts längenpräfixiert.
//   2. Das Add-on grüsst zuerst (`hello`), dann kommt `hist.request`.
//   3. `seq` läuft lückenlos ab 0; eine Lücke ist verlorene Daten, kein
//      kürzerer Datensatz.
//   4. `hist.done` ist der einzige erfolgreiche Abschluss, `hist.error` der
//      einzige benannte Fehlschlag. Ein geschlossenes Rohr ist keins von beidem.
//   5. Preise und Mengen sind Dezimalstrings. Es gibt keine Methode, die einen
//      `double` in einen Frame schreibt.
//   6. `quality` beschreibt die Lieferung (`ok`, `stale`, `partial`, `gap`),
//      nie das Urteil — `PASS`/`FAIL`/`UNKNOWN` vergibt nur der Validator.
//   7. `truncated` sagt, dass die Plattform weniger geliefert hat als gefragt
//      war. Das wird berichtet, nicht geglättet.
//
// Was hier NICHT entschieden wird: woher die Zeilen kommen. Das ist
// `IHistorySource`; die NT8-Bindung (`apps/nt8-addon/Nt8HistorySource.cs`)
// implementiert sie über `BarsRequest`, der Selbsttest über eine Attrappe.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.IO.Pipes;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;
using System.Threading;

namespace QrilConnector.Core
{
    /// <summary>Was für eine Reihe gefragt ist. `tick` ist eine 1-Tick-Reihe.</summary>
    public enum HistoryKind
    {
        Minute,
        Tick,
        Day,
    }

    /// <summary>Eine Anfrage, wie sie auf dem Rohr ankommt — geprüft, nicht geglaubt.</summary>
    public sealed class HistoryQuery
    {
        public string RequestId = "";
        public string Instrument = "";
        public string Contract = "";
        public HistoryKind Kind = HistoryKind.Minute;
        /// <summary>Erster Tag des Fensters (UTC-Datum, 00:00).</summary>
        public DateTime Start = DateTime.MinValue;
        /// <summary>Letzter Tag des Fensters, einschliesslich.</summary>
        public DateTime End = DateTime.MinValue;
        public string Timeframe = "1m";
        public string Timezone = "UTC";
        public int MaxRowsPerBlock = 5000;
        /// <summary>Optionales explizites UTC-Fenster (Mikrosekunden, Ende inklusiv) der
        /// Börsensession; der Agent rechnet es aus einem Session-Kalender. Ohne Fenster
        /// gilt wie bisher der UTC-Kalendertag von <see cref="Start"/>..<see cref="End"/>.</summary>
        public long? WindowStartUs = null;
        public long? WindowEndUs = null;

        /// <summary>
        /// Prüft eine `hist.request`-Zeile. Alles, was nicht dem Vertrag
        /// entspricht, wird benannt abgelehnt — nie stillschweigend ersetzt.
        /// </summary>
        public static HistoryQuery FromFrame(JsonObject frame)
        {
            var query = new HistoryQuery
            {
                RequestId = Str(frame, "id"),
                Instrument = Str(frame, "instrument").Trim(),
                Contract = Str(frame, "contract").Trim(),
                Timeframe = Str(frame, "timeframe"),
                Timezone = Str(frame, "tz"),
            };
            if (query.Timeframe.Length == 0) query.Timeframe = "1m";
            if (query.Timezone.Length == 0) query.Timezone = "UTC";

            if (query.Instrument.Length == 0 || query.Contract.Length == 0)
                throw new HistoryRefused("BAD_REQUEST", "a history request needs an instrument and a contract");

            switch (Str(frame, "kind"))
            {
                case "minute": query.Kind = HistoryKind.Minute; break;
                case "tick": query.Kind = HistoryKind.Tick; break;
                case "day": query.Kind = HistoryKind.Day; break;
                default:
                    throw new HistoryRefused(
                        "BAD_REQUEST", "kind must be one of minute, tick, day");
            }

            query.Start = Date(frame, "start");
            query.End = Date(frame, "end");
            if (query.End < query.Start)
                throw new HistoryRefused("BAD_REQUEST", "end is before start");

            JsonNode windowStart = frame["window_start_us"];
            JsonNode windowEnd = frame["window_end_us"];
            if (windowStart != null || windowEnd != null)
            {
                if (windowStart == null || windowEnd == null)
                    throw new HistoryRefused(
                        "BAD_REQUEST", "window_start_us and window_end_us come together");
                long startUs, endUs;
                try
                {
                    startUs = windowStart.AsValue().GetValue<long>();
                    endUs = windowEnd.AsValue().GetValue<long>();
                }
                catch
                {
                    throw new HistoryRefused(
                        "BAD_REQUEST", "window_start_us/window_end_us are not integers");
                }
                if (endUs <= startUs)
                    throw new HistoryRefused(
                        "BAD_REQUEST", "window_end_us is not after window_start_us");
                query.WindowStartUs = startUs;
                query.WindowEndUs = endUs;
            }

            JsonNode max = frame["max_rows_per_block"];
            if (max != null)
            {
                int value;
                try { value = (int)max.AsValue().GetValue<int>(); }
                catch { throw new HistoryRefused("BAD_REQUEST", "max_rows_per_block is not an integer"); }
                if (value < 1)
                    throw new HistoryRefused("BAD_REQUEST", "max_rows_per_block must be at least 1");
                query.MaxRowsPerBlock = value;
            }
            return query;
        }

        private static string Str(JsonObject frame, string name)
        {
            JsonNode node = frame[name];
            if (node == null) return "";
            try { return node.AsValue().GetValue<string>() ?? ""; }
            catch { return ""; }
        }

        private static DateTime Date(JsonObject frame, string name)
        {
            string text = Str(frame, name);
            DateTime parsed;
            if (!DateTime.TryParseExact(
                    text, "yyyy-MM-dd", CultureInfo.InvariantCulture,
                    DateTimeStyles.None, out parsed))
                throw new HistoryRefused(
                    "BAD_REQUEST",
                    "start and end must be ISO dates (YYYY-MM-DD), got " + (text.Length == 0 ? "nothing" : text));
            return DateTime.SpecifyKind(parsed.Date, DateTimeKind.Utc);
        }
    }

    /// <summary>
    /// Eine Zeile, wie sie über das Rohr geht. Preise sind STRINGS — die
    /// Formatierung passiert einmal, an der Quelle, und derselbe Text geht in den
    /// Hash. Genau deshalb stimmen die Hashes beider Seiten überein, ohne dass
    /// jemand Zahlen neu formatiert.
    /// </summary>
    public sealed class HistoryRow
    {
        public long BarUtcUs;
        public string Instrument = "";
        public string Contract = "";
        public string Open = "";
        public string High = "";
        public string Low = "";
        public string Close = "";
        public long Volume;

        /// <summary>Die Einheit des Stream-Hashes. Reihenfolge und Trenner sind Vertrag.</summary>
        public string Canonical()
        {
            return string.Concat(
                BarUtcUs.ToString(CultureInfo.InvariantCulture), "|",
                Instrument, "|",
                Contract, "|",
                Open, "|",
                High, "|",
                Low, "|",
                Close, "|",
                Volume.ToString(CultureInfo.InvariantCulture));
        }

        public JsonObject ToJson()
        {
            return new JsonObject
            {
                ["bar_utc_us"] = BarUtcUs,
                ["instrument"] = Instrument,
                ["contract"] = Contract,
                ["open"] = Open,
                ["high"] = High,
                ["low"] = Low,
                ["close"] = Close,
                ["volume"] = Volume,
            };
        }
    }

    /// <summary>Was eine Quelle geliefert hat — Zeilen plus die Aussage über die Lieferung.</summary>
    public sealed class HistoryBatch
    {
        public IList<HistoryRow> Rows = new List<HistoryRow>();
        /// <summary>Die Plattform hält weniger, als gefragt war (Masterplan §5.5, Entscheidung A5).</summary>
        public bool Truncated;
        public string Source = "BarsRequest";
        public string Note = "";
    }

    /// <summary>Die Herkunft der Zeilen. NT8 in der Bindung, eine Attrappe im Test.</summary>
    public interface IHistorySource
    {
        HistoryBatch Fetch(HistoryQuery query);
    }

    /// <summary>Ein benannter Fehlschlag — wird als `hist.error` beantwortet.</summary>
    public sealed class HistoryRefused : Exception
    {
        public readonly string Code;

        public HistoryRefused(string code, string detail) : base(detail)
        {
            Code = code;
        }
    }

    /// <summary>Rahmung, Feldnamen und Hash — die einzige Stelle, die sie kennt.</summary>
    public static class HistoryWire
    {
        public const int ProtocolVersion = 1;
        public const string Product = "QRIL Connect";

        /// <summary>
        /// 4 MiB je Frame. Nicht die Grenze des Rohrs, sondern die Grenze des
        /// Agenten: ein Block, der sie reisst, ist ein Speicherfehler auf der
        /// Gegenseite, kein grösserer Datensatz.
        /// </summary>
        public const int MaxFrameBytes = 4 * 1024 * 1024;

        /// <summary>Der Rohrname. Die Python-Seite bildet daraus `\\.\pipe\<name>`.</summary>
        public const string PipeName = "qril-connect";

        public const string TypeHello = "hello";
        public const string TypeRequest = "hist.request";
        public const string TypeBlock = "hist.block";
        public const string TypeDone = "hist.done";
        public const string TypeError = "hist.error";

        /// <summary>Preisformat: invariant, ohne Tausendertrenner, ohne Exponent.</summary>
        public static string Price(double value)
        {
            return Convert.ToDecimal(value).ToString(CultureInfo.InvariantCulture);
        }

        public static string Price(decimal value)
        {
            return value.ToString(CultureInfo.InvariantCulture);
        }

        /// <summary>
        /// Der Gruss. `features` ist additiv (OB-01): ein älteres Add-on lässt das Feld
        /// weg, und der Agent sagt dann „nicht gemeldet", statt Fähigkeiten zu raten.
        /// </summary>
        public static JsonObject Hello(string addonVersion, string ntVersion, string[] features = null)
        {
            var frame = new JsonObject
            {
                ["protocol"] = ProtocolVersion,
                ["type"] = TypeHello,
                ["product"] = Product,
                ["addon_version"] = addonVersion ?? "",
                ["nt_version"] = ntVersion ?? "",
            };
            if (features != null)
            {
                var array = new JsonArray();
                foreach (string feature in features) array.Add(feature);
                frame["features"] = array;
            }
            return frame;
        }

        /// <summary>Ein Frame ist eine Zeile. Kompakt, damit `tail -f` ihn lesbar hält.</summary>
        public static byte[] Encode(JsonObject frame)
        {
            string line = frame.ToJsonString();
            if (Encoding.UTF8.GetByteCount(line) > MaxFrameBytes)
                throw new HistoryRefused(
                    "BAD_REQUEST",
                    "frame of " + Encoding.UTF8.GetByteCount(line) + " bytes exceeds the "
                    + MaxFrameBytes + "-byte limit");
            return Encoding.UTF8.GetBytes(line + "\n");
        }

        public static string Sha256Hex(IEnumerable<HistoryRow> rows)
        {
            using (var sha = SHA256.Create())
            {
                var builder = new StringBuilder();
                foreach (HistoryRow row in rows) builder.Append(row.Canonical());
                byte[] digest = sha.ComputeHash(Encoding.UTF8.GetBytes(builder.ToString()));
                var hex = new StringBuilder(digest.Length * 2);
                foreach (byte b in digest) hex.Append(b.ToString("x2", CultureInfo.InvariantCulture));
                return hex.ToString();
            }
        }

        /// <summary>Mikrosekunden seit der Epoche — die Einheit von `bar_utc_us`.</summary>
        public static long ToUnixMicros(DateTime utc)
        {
            DateTime epoch = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc);
            long ticks = utc.ToUniversalTime().Ticks - epoch.Ticks;
            return ticks / 10;
        }
    }

    /// <summary>
    /// Bedient EINE Pipe-Verbindung: Gruss, EINE Anfrage, dann Historie oder Preis-Snapshot.
    /// Läuft auf einem eigenen Faden, damit der NT8-UI-Faden nichts davon sieht.
    /// </summary>
    /// <remarks>
    /// Ein Rohr, zwei Fähigkeiten — bewusst nicht zwei Rohre: der Agent verbindet einmal,
    /// liest den Gruss und weiss damit, mit welcher Fassung er spricht. Ein zweiter
    /// Rohrname wäre eine zweite Sache, die man falsch konfigurieren kann.
    /// </remarks>
    public sealed class AddonServer
    {
        private readonly IHistorySource _source;
        private readonly IQuoteSource _quotes;
        //: Order-Sink (OB-07). Null heisst: diese Fassung bietet keinen Orderbefehl an — und der
        //: Gruss sagt das, statt es zu verschweigen.
        private readonly IOrderSink _orders;
        private readonly string _addonVersion;
        private readonly string _ntVersion;
        private readonly Action<string> _log;

        public AddonServer(IHistorySource source, string addonVersion, string ntVersion,
                           Action<string> log = null, IQuoteSource quoteSource = null,
                           IOrderSink orderSink = null)
        {
            _source = source ?? throw new ArgumentNullException(nameof(source));
            _addonVersion = addonVersion ?? "";
            _ntVersion = ntVersion ?? "";
            _log = log ?? (_ => { });
            _quotes = quoteSource;
            _orders = orderSink;
        }

        /// <summary>Ein Durchlauf. Kehrt zurück, wenn die Verbindung bedient oder abgebrochen ist.</summary>
        public void Serve(Stream stream)
        {
            if (stream == null) throw new ArgumentNullException(nameof(stream));
            string requestId = "";
            try
            {
                //: Fähigkeiten, die DIESE Fassung anbietet — nicht die, die sie gern hätte.
                var angeboten = new System.Collections.Generic.List<string> { "history" };
                if (_quotes != null) angeboten.Add("quotes");
                if (_orders != null) angeboten.Add("orders");
                string[] features = angeboten.ToArray();
                Write(stream, HistoryWire.Hello(_addonVersion, _ntVersion, features));
                JsonObject line = ReadFrame(stream);
                if (line == null)
                {
                    _log("history: pipe closed before a request — nothing was delivered");
                    return;
                }
                string type = Text(line, "type");
                requestId = Text(line, "id");
                if (type == OrderWire.TypeRequest)
                {
                    ServeOrder(stream, line);
                    return;
                }
                if (type == QuoteWire.TypeRequest)
                {
                    ServeQuote(stream, line);
                    return;
                }
                if (type != HistoryWire.TypeRequest)
                    throw new HistoryRefused(
                        "BAD_REQUEST",
                        "expected " + HistoryWire.TypeRequest + " or " + QuoteWire.TypeRequest
                        + ", got " + (type.Length == 0 ? "nothing" : type));

                HistoryQuery query = HistoryQuery.FromFrame(line);
                HistoryBatch batch = _source.Fetch(query);
                if (batch == null)
                    throw new HistoryRefused("NO_DATA", "the source returned nothing");
                Deliver(stream, query, batch);
            }
            catch (HistoryRefused refused)
            {
                WriteError(stream, requestId, refused.Code, refused.Message);
            }
            catch (Exception ex)
            {
                // Jede unerwartete Ausnahme ist ein benannter Fehlschlag, kein
                // offenes Rohr: sonst liest der Agent EOF und meldet „abgebrochen",
                // ohne den Grund zu kennen.
                WriteError(stream, requestId, "NO_DATA", ex.GetType().Name + ": " + ex.Message);
            }
        }

        /// <summary>
        /// Ein Preis-Snapshot: fragen, lesen, antworten, abschliessen. Kein Bündeln, keine
        /// Wiederholung — ein Snapshot ist ein Moment, und ein zweiter Versuch wäre ein
        /// anderer Moment.
        /// </summary>
        /// <summary>
        /// Eine Orderabsicht beantworten: `order.ack` (uebergeben) oder `order.rejected` (nicht).
        ///
        /// Der Unterschied zu einem Fehler ist wichtig: eine Ablehnung ist eine ANTWORT auf eine
        /// verstandene Absicht — der Agent darf sie nicht als "unbekannt" lesen und wiederholen.
        /// Nur ein kaputter Rahmen ist BAD_REQUEST; alles andere nennt seinen Grund.
        /// </summary>
        private void ServeOrder(Stream stream, JsonObject line)
        {
            string id = Text(line, "id");
            if (_orders == null)
            {
                // Der Gruss hat "orders" nicht angeboten; wer trotzdem fragt, bekommt eine Antwort.
                Write(stream, OrderWire.Rejected(id, "NO_ORDER_SERVICE",
                    "this add-on build does not offer order.submit; features in the hello say what it can do"));
                return;
            }

            OrderIntent intent;
            try
            {
                intent = OrderIntent.FromFrame(line);
            }
            catch (HistoryRefused refused)
            {
                Write(stream, OrderWire.Rejected(id, refused.Code, refused.Message));
                return;
            }

            OrderOutcome outcome;
            try
            {
                outcome = _orders.Submit(intent);
            }
            catch (Exception ex)
            {
                Write(stream, OrderWire.Rejected(id, "ORDER_FAILED", ex.GetType().Name + ": " + ex.Message));
                return;
            }
            if (outcome == null)
            {
                Write(stream, OrderWire.Rejected(id, "ORDER_FAILED", "the order sink returned nothing"));
                return;
            }

            Write(stream, outcome.Accepted
                ? OrderWire.Ack(id, outcome.PlatformOrderId, intent.ClientOrderId)
                : OrderWire.Rejected(id, outcome.Code, outcome.Detail));
        }

        private void ServeQuote(Stream stream, JsonObject frame)
        {
            if (_quotes == null)
                throw new HistoryRefused(
                    "NOT_SUPPORTED", "this add-on has no quote source — it can deliver history only");

            QuoteRequest request = QuoteRequest.FromFrame(frame);
            QuoteSnapshot snapshot = _quotes.Read(request);
            if (snapshot == null)
                throw new HistoryRefused(
                    "NO_DATA", "the add-on could not read a price for " + request.Instrument + " " + request.Contract);
            if (string.IsNullOrEmpty(snapshot.Last))
                throw new HistoryRefused(
                    "NO_DATA", "the quote source returned no price for " + request.Instrument + " " + request.Contract);

            _log("quote: " + request.Instrument + " " + request.Contract + " = " + snapshot.Last
                 + " (age " + ((snapshot.TakenUtcUs - snapshot.LastUtcUs) / 1000L) + " ms)");
            Write(stream, QuoteWire.Snapshot(request, snapshot));
            Write(stream, QuoteWire.Done(request, snapshot));
        }

        private void Deliver(Stream stream, HistoryQuery query, HistoryBatch batch)
        {
            IList<HistoryRow> rows = batch.Rows ?? new List<HistoryRow>();
            if (rows.Count == 0)
                throw new HistoryRefused(
                    "NO_DATA",
                    "the platform holds no rows for " + query.Instrument + " " + query.Contract
                    + " " + query.Start.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture)
                    + ".." + query.End.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture));

            int seq = 0;
            var block = new List<HistoryRow>();
            int blockBytes = 0;
            //: Zielgrösse je Frame: die Hälfte der harten Grenze. Ein Block, der
            //: genau an der Grenze liegt, kippt beim nächsten Feld in einen Fehler.
            int budget = HistoryWire.MaxFrameBytes / 2;

            foreach (HistoryRow row in rows)
            {
                int size = Encoding.UTF8.GetByteCount(row.ToJson().ToJsonString()) + 1;
                bool fullByRows = block.Count >= query.MaxRowsPerBlock;
                bool fullByBytes = block.Count > 0 && blockBytes + size > budget;
                if (fullByRows || fullByBytes)
                {
                    WriteBlock(stream, query, seq++, block);
                    block = new List<HistoryRow>();
                    blockBytes = 0;
                }
                if (size > budget)
                    throw new HistoryRefused(
                        "BAD_REQUEST", "a single row of " + size + " bytes exceeds the block budget");
                block.Add(row);
                blockBytes += size;
            }
            if (block.Count > 0) WriteBlock(stream, query, seq++, block);

            var done = new JsonObject
            {
                ["protocol"] = HistoryWire.ProtocolVersion,
                ["type"] = HistoryWire.TypeDone,
                ["id"] = query.RequestId,
                ["blocks"] = seq,
                ["rows"] = rows.Count,
                ["rows_sha256"] = HistoryWire.Sha256Hex(rows),
                ["source"] = string.IsNullOrEmpty(batch.Source) ? "BarsRequest" : batch.Source,
                ["truncated"] = batch.Truncated,
            };
            if (!string.IsNullOrEmpty(batch.Note)) done["note"] = batch.Note;
            Write(stream, done);
        }

        private void WriteBlock(Stream stream, HistoryQuery query, int seq, IList<HistoryRow> rows)
        {
            var array = new JsonArray();
            foreach (HistoryRow row in rows) array.Add(row.ToJson());
            Write(stream, new JsonObject
            {
                ["protocol"] = HistoryWire.ProtocolVersion,
                ["type"] = HistoryWire.TypeBlock,
                ["id"] = query.RequestId,
                ["seq"] = seq,
                ["quality"] = "ok",
                ["rows"] = array,
            });
        }

        private void WriteError(Stream stream, string requestId, string code, string detail)
        {
            try
            {
                Write(stream, new JsonObject
                {
                    ["protocol"] = HistoryWire.ProtocolVersion,
                    ["type"] = HistoryWire.TypeError,
                    ["id"] = requestId ?? "",
                    ["code"] = code,
                    ["detail"] = detail ?? "",
                });
            }
            catch (Exception ex)
            {
                _log("history: could not report the refusal: " + ex.Message);
            }
        }

        private void Write(Stream stream, JsonObject frame)
        {
            byte[] bytes = HistoryWire.Encode(frame);
            stream.Write(bytes, 0, bytes.Length);
            stream.Flush();
        }

        /// <summary>
        /// Eine Zeile lesen, mit Grenze. Kein `StreamReader`: der puffert über die
        /// Grenze hinaus und würde einen Riesenframe erst nach dem Lesen ablehnen.
        /// </summary>
        private static JsonObject ReadFrame(Stream stream)
        {
            var buffer = new MemoryStream();
            var chunk = new byte[8192];
            while (true)
            {
                int read = stream.Read(chunk, 0, chunk.Length);
                if (read <= 0)
                {
                    if (buffer.Length == 0) return null;
                    throw new HistoryRefused("BAD_REQUEST", "frame is not terminated by a newline");
                }
                for (int i = 0; i < read; i++)
                {
                    if (chunk[i] == (byte)'\n')
                    {
                        //: Die Bytes sind oben bereits einzeln angehaengt; hier
                        //: NICHT noch einmal schreiben (das verdoppelte die Zeile
                        //: und der Parser sah zwei JSON-Werte).
                        string text = Encoding.UTF8.GetString(buffer.ToArray());
                        JsonNode node;
                        try { node = JsonNode.Parse(text); }
                        catch (Exception ex)
                        {
                            throw new HistoryRefused("BAD_REQUEST", "frame is not a JSON line: " + ex.Message);
                        }
                        var obj = node as JsonObject;
                        if (obj == null) throw new HistoryRefused("BAD_REQUEST", "frame is not a JSON object");
                        return obj;
                    }
                    buffer.WriteByte(chunk[i]);
                    if (buffer.Length > HistoryWire.MaxFrameBytes)
                        throw new HistoryRefused(
                            "BAD_REQUEST", "frame exceeds the " + HistoryWire.MaxFrameBytes + "-byte limit");
                }
            }
        }

        private static string Text(JsonObject frame, string name)
        {
            JsonNode node = frame[name];
            if (node == null) return "";
            try { return node.AsValue().GetValue<string>() ?? ""; }
            catch { return ""; }
        }
    }

    /// <summary>
    /// Der Rohrhahn (`\\.\pipe\qril-connect`). Eine Instanz, ein Faden, eine
    /// Verbindung zur Zeit: der Agent ist der einzige Client, und zwei gleichzeitige
    /// Exporte würden sich in jedem Fall seriell abarbeiten müssen.
    /// </summary>
    /// <remarks>
    /// Kein Port, keine Firewall, keine Konfiguration, die man falsch setzen kann —
    /// das ist der Grund für ein Rohr statt eines Sockets (Masterplan §9.1).
    /// </remarks>
    public sealed class HistoryPipeHost : IDisposable
    {
        private readonly AddonServer _server;
        private readonly string _pipeName;
        private readonly Action<string> _log;
        private Thread _thread;
        private volatile bool _stopping;
        private NamedPipeServerStream _current;

        public HistoryPipeHost(AddonServer server, string pipeName = HistoryWire.PipeName, Action<string> log = null)
        {
            _server = server ?? throw new ArgumentNullException(nameof(server));
            _pipeName = string.IsNullOrEmpty(pipeName) ? HistoryWire.PipeName : pipeName;
            _log = log ?? (_ => { });
        }

        public string PipeName
        {
            get { return _pipeName; }
        }

        public void Start()
        {
            if (_thread != null) return;
            _stopping = false;
            _thread = new Thread(Loop)
            {
                IsBackground = true,
                Name = "qril-history-pipe",
            };
            _thread.Start();
            _log("history: pipe \\\\.\\pipe\\" + _pipeName + " listening");
        }

        private void Loop()
        {
            while (!_stopping)
            {
                NamedPipeServerStream pipe = null;
                try
                {
                    pipe = new NamedPipeServerStream(
                        _pipeName, PipeDirection.InOut, 1, PipeTransmissionMode.Byte, PipeOptions.None);
                    _current = pipe;
                    pipe.WaitForConnection();
                    if (_stopping) break;
                    _server.Serve(pipe);
                }
                catch (Exception ex)
                {
                    if (!_stopping) _log("history: pipe error: " + ex.GetType().Name + ": " + ex.Message);
                }
                finally
                {
                    _current = null;
                    try { pipe?.Dispose(); } catch { }
                }
            }
        }

        public void Dispose()
        {
            _stopping = true;
            try { _current?.Dispose(); } catch { }
            Thread thread = _thread;
            _thread = null;
            if (thread != null) thread.Join(TimeSpan.FromSeconds(5));
            _log("history: pipe stopped");
        }
    }
}
