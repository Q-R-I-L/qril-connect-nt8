// The add-on side of the pipe protocol (protocol 1) — the C# half of WP-04.
//
// Why this file lives in the core and NOT in the NT8 binding: the contract
// (framing, sequence, hash, counting, abort) can be verified without NinjaTrader.
// The self-test pushes every frame through a duplex stream and compares the
// stream hash against the value computed by the PYTHON side — the proof that
// both sides mean the same bytes costs no Windows host.
//
// The contract is in `packages/sdk-python/src/qril_connect/history.py` and
// `ARCHITECTURE.md`, section "Protocol 1". Here it is implemented, not
// interpreted:
//
//   1. One JSON object per line, UTF-8, nothing length-prefixed.
//   2. The add-on greets first (`hello`), then `hist.request` arrives.
//   3. `seq` runs without gaps from 0; a gap means lost data, not a
//      shorter record.
//   4. `hist.done` is the only successful end, `hist.error` the only
//      named failure. A closed pipe is neither of them.
//   5. Prices and quantities are decimal strings. There is no method that
//      writes a `double` into a frame.
//   6. `quality` describes delivery (`ok`, `stale`, `partial`, `gap`),
//      never the verdict — only the validator assigns `PASS`/`FAIL`/`UNKNOWN`.
//   7. `truncated` says that the platform delivered less than was asked
//      for. That is reported, not smoothed over.
//
// What is NOT decided here: where the rows come from. That is
// `IHistorySource`; the NT8 binding (`apps/nt8-addon/Nt8HistorySource.cs`)
// implements it via `BarsRequest`, the self-test via a stand-in.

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
    /// <summary>Which series is requested. `tick` is a 1-tick series.</summary>
    public enum HistoryKind
    {
        Minute,
        Tick,
        Day,
    }

    /// <summary>A request as it arrives on the pipe — validated, not trusted.</summary>
    public sealed class HistoryQuery
    {
        public string RequestId = "";
        public string Instrument = "";
        public string Contract = "";
        public HistoryKind Kind = HistoryKind.Minute;
        /// <summary>First day of the window (UTC date, 00:00).</summary>
        public DateTime Start = DateTime.MinValue;
        /// <summary>Last day of the window, inclusive.</summary>
        public DateTime End = DateTime.MinValue;
        public string Timeframe = "1m";
        public string Timezone = "UTC";
        public int MaxRowsPerBlock = 5000;
        /// <summary>Optional explicit UTC window (microseconds, end inclusive) of the
        /// exchange session; the agent computes it from a session calendar. Without
        /// one, the UTC calendar day of <see cref="Start"/>..<see cref="End"/>
        /// applies as before.</summary>
        public long? WindowStartUs = null;
        public long? WindowEndUs = null;

        /// <summary>
        /// Validates a `hist.request` line. Anything that does not match the
        /// contract is rejected by name — never silently replaced.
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
    /// A row as it travels over the pipe. Prices are STRINGS — formatting
    /// happens once, at the source, and the same text goes into the hash.
    /// That is exactly why the hashes of both sides agree without anyone
    /// reformatting numbers.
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

        /// <summary>The unit of the stream hash. Order and separators are contract.</summary>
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

    /// <summary>What a source delivered — rows plus the statement about delivery.</summary>
    public sealed class HistoryBatch
    {
        public IList<HistoryRow> Rows = new List<HistoryRow>();
        /// <summary>Platform holds less than requested (master plan §5.5, decision A5).</summary>
        public bool Truncated;
        public string Source = "BarsRequest";
        public string Note = "";
    }

    /// <summary>The origin of the rows. NT8 in the binding, a stand-in in the test.</summary>
    public interface IHistorySource
    {
        HistoryBatch Fetch(HistoryQuery query);
    }

    /// <summary>A named failure — answered as `hist.error`.</summary>
    public sealed class HistoryRefused : Exception
    {
        public readonly string Code;

        public HistoryRefused(string code, string detail) : base(detail)
        {
            Code = code;
        }
    }

    /// <summary>Framing, field names and hash — the only place that knows them.</summary>
    public static class HistoryWire
    {
        public const int ProtocolVersion = 1;
        public const string Product = "QRIL Connect";

        /// <summary>
        /// 4 MiB per frame. Not the limit of the pipe, but the limit of the
        /// agent: a block that exceeds it is a memory error on the other
        /// side, not a larger record.
        /// </summary>
        public const int MaxFrameBytes = 4 * 1024 * 1024;

        /// <summary>The pipe name. The Python side forms `\\.\pipe\<name>` from it.</summary>
        public const string PipeName = "qril-connect";

        public const string TypeHello = "hello";
        public const string TypeRequest = "hist.request";
        public const string TypeBlock = "hist.block";
        public const string TypeDone = "hist.done";
        public const string TypeError = "hist.error";

        /// <summary>Price format: invariant, no thousands separator, no exponent.</summary>
        public static string Price(double value)
        {
            return Convert.ToDecimal(value).ToString(CultureInfo.InvariantCulture);
        }

        public static string Price(decimal value)
        {
            return value.ToString(CultureInfo.InvariantCulture);
        }

        /// <summary>
        /// The greeting. `features` is additive (OB-01): an older add-on omits
        /// the field, and the agent then says "not reported" instead of
        /// guessing capabilities.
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

        /// <summary>A frame is one line. Compact so that `tail -f` keeps it readable.</summary>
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

        /// <summary>Microseconds since the epoch — the unit of `bar_utc_us`.</summary>
        public static long ToUnixMicros(DateTime utc)
        {
            DateTime epoch = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc);
            long ticks = utc.ToUniversalTime().Ticks - epoch.Ticks;
            return ticks / 10;
        }
    }

    /// <summary>
    /// Serves ONE pipe connection: greeting, ONE request, then history or a quote
    /// snapshot. Runs on its own thread so the NT8 UI thread sees nothing of it.
    /// </summary>
    /// <remarks>
    /// One pipe, two capabilities — deliberately not two pipes: the agent connects
    /// once, reads the greeting and thereby knows which version it is talking to. A
    /// second pipe name would be a second thing that can be misconfigured.
    /// </remarks>
    public sealed class AddonServer
    {
        private readonly IHistorySource _source;
        private readonly IQuoteSource _quotes;
        //: Order sink (OB-07). Null means: this version offers no order command — and the
        //: greeting says so instead of keeping quiet about it.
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

        /// <summary>One pass. Returns once the connection has been served or aborted.</summary>
        public void Serve(Stream stream)
        {
            if (stream == null) throw new ArgumentNullException(nameof(stream));
            string requestId = "";
            try
            {
                //: Capabilities that THIS version offers — not the ones it would like to have.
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
                // Every unexpected exception is a named failure, not an open
                // pipe: otherwise the agent reads EOF and reports "aborted"
                // without knowing the reason.
                WriteError(stream, requestId, "NO_DATA", ex.GetType().Name + ": " + ex.Message);
            }
        }

        /// <summary>
        /// A price snapshot: ask, read, answer, finish. No batching, no
        /// retry — a snapshot is a moment, and a second attempt would be a
        /// different moment.
        /// </summary>
        /// <summary>
        /// Answers an order intent: `order.ack` (accepted) or `order.rejected` (not).
        ///
        /// The difference from an error matters: a rejection is an ANSWER to an
        /// understood intent — the agent must not read it as "unknown" and retry.
        /// Only a malformed frame is BAD_REQUEST; everything else names its reason.
        /// </summary>
        private void ServeOrder(Stream stream, JsonObject line)
        {
            string id = Text(line, "id");
            if (_orders == null)
            {
                // The greeting did not offer "orders"; whoever asks anyway gets an answer.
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
            //: Target size per frame: half the hard limit. A block that sits
            //: exactly on the limit tips into an error on the next field.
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
        /// Reads one line, with a limit. No `StreamReader`: it buffers past the
        /// limit and would only reject a giant frame after reading it.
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
                        //: The bytes were already appended one by one above; do
                        //: NOT write them again here (that duplicated the line
                        //: and the parser saw two JSON values).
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
    /// The pipe tap (`\\.\pipe\qril-connect`). One instance, one thread, one
    /// connection at a time: the agent is the only client, and two concurrent
    /// exports would have to run serially in any case.
    /// </summary>
    /// <remarks>
    /// No port, no firewall, no configuration that can be set wrong — that is the
    /// reason for a pipe instead of a socket (master plan §9.1).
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
