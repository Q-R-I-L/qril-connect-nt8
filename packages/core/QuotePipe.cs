// Price snapshot over the same pipe (OB-06) — the add-on side.
//
// Why a snapshot and not a stream: master plan §24.4 is non-negotiable. The
// NT8 delivery path measurably costs dozens of seconds, and calling that "live"
// would be a false statement. What emerges here is the honest half: ONE price, with
// the time at which it arose, and the time at which the add-on read it. The verdict
// (fresh/stale/unknown) is made by the agent — from exactly these two numbers, not from
// its own clock.
//
// The same rules as on the history path (history.py, ARCHITECTURE.md):
//   * one JSON object per line, the same frame limit, the same pipe;
//   * prices are decimal strings, there is no way for a double into a frame;
//   * what the platform does not report is absent — `bid`/`ask` are OMITTED, not
//     written as 0. Zero is a measurement, absence is not.

using System;
using System.Globalization;
using System.Text.Json.Nodes;

namespace QrilConnector.Core
{
    /// <summary>A snapshot request: one instrument, one contract, one moment.</summary>
    public sealed class QuoteRequest
    {
        public string RequestId = "";
        public string Instrument = "";
        public string Contract = "";

        public static QuoteRequest FromFrame(JsonObject frame)
        {
            var request = new QuoteRequest
            {
                RequestId = Text(frame, "id"),
                Instrument = Text(frame, "instrument").Trim(),
                Contract = Text(frame, "contract").Trim(),
            };
            if (request.Instrument.Length == 0 || request.Contract.Length == 0)
                throw new HistoryRefused("BAD_REQUEST", "a quote request needs an instrument and a contract");
            return request;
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
    /// What the source has read. `Bid`/`Ask` are `null` when there is no book feed
    /// — that is the normal case for a provider without market depth.
    /// </summary>
    public sealed class QuoteSnapshot
    {
        public string Instrument = "";
        public string Contract = "";
        public string Last = "";
        public long LastUtcUs;
        public long TakenUtcUs;
        public string Bid;
        public string Ask;
        public string Source = "BarsRequest";
    }

    /// <summary>The origin of the prices. NT8 in the binding, a dummy in the test.</summary>
    public interface IQuoteSource
    {
        QuoteSnapshot Read(QuoteRequest request);
    }

    /// <summary>Field names and frame of the snapshot response.</summary>
    public static class QuoteWire
    {
        public const string TypeRequest = "quote.request";
        public const string TypeSnapshot = "quote.snapshot";
        public const string TypeDone = "quote.done";

        public static JsonObject Snapshot(QuoteRequest request, QuoteSnapshot snapshot)
        {
            var frame = new JsonObject
            {
                ["protocol"] = HistoryWire.ProtocolVersion,
                ["type"] = TypeSnapshot,
                ["id"] = request.RequestId,
                ["instrument"] = snapshot.Instrument,
                ["contract"] = snapshot.Contract,
                ["last"] = snapshot.Last,
                ["last_utc_us"] = snapshot.LastUtcUs,
                ["taken_utc_us"] = snapshot.TakenUtcUs,
                ["source"] = string.IsNullOrEmpty(snapshot.Source) ? "BarsRequest" : snapshot.Source,
            };
            //: An absent field stays absent. A 0 at this point would be the
            //: claim "the provider reported 0" — and that is false.
            if (!string.IsNullOrEmpty(snapshot.Bid)) frame["bid"] = snapshot.Bid;
            if (!string.IsNullOrEmpty(snapshot.Ask)) frame["ask"] = snapshot.Ask;
            return frame;
        }

        /// <summary>The completion. Without it a snapshot is not a completed job.</summary>
        public static JsonObject Done(QuoteRequest request, QuoteSnapshot snapshot)
        {
            return new JsonObject
            {
                ["protocol"] = HistoryWire.ProtocolVersion,
                ["type"] = TypeDone,
                ["id"] = request.RequestId,
                ["instrument"] = snapshot.Instrument,
                ["contract"] = snapshot.Contract,
                ["delivered"] = 1,
            };
        }
    }

    /// <summary>
    /// Price formatting for snapshots: invariant, no exponent, no thousands separator.
    /// </summary>
    public static class QuoteFormat
    {
        public static string Price(double value)
        {
            return Convert.ToDecimal(value).ToString(CultureInfo.InvariantCulture);
        }
    }
}
