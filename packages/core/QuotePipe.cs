// Preis-Snapshot über dasselbe Rohr (OB-06) — die Add-on-Seite.
//
// Warum ein Snapshot und kein Strom: Masterplan §24.4 ist nicht verhandelbar. Der
// NT8-Zustellweg kostet gemessen Dutzende Sekunden, und das „live" zu nennen wäre
// eine Falschaussage. Was hier entsteht, ist die ehrliche Hälfte: EIN Preis, mit
// dem Zeitpunkt, zu dem er entstand, und dem Zeitpunkt, zu dem das Add-on ihn
// gelesen hat. Das Urteil (frisch/veraltet/unbekannt) fällt der Agent — aus genau
// diesen beiden Zahlen, nicht aus seiner eigenen Uhr.
//
// Dieselben Regeln wie auf dem Historienweg (history.py, ARCHITECTURE.md):
//   * ein JSON-Objekt je Zeile, dieselbe Framegrenze, dasselbe Rohr;
//   * Preise sind Dezimalstrings, es gibt keinen Weg für einen double in einen Frame;
//   * was die Plattform nicht meldet, fehlt — `bid`/`ask` werden WEGGELASSEN, nicht
//     als 0 geschrieben. Null ist eine Messung, Abwesenheit ist keine.

using System;
using System.Globalization;
using System.Text.Json.Nodes;

namespace QrilConnector.Core
{
    /// <summary>Eine Snapshot-Anfrage: ein Instrument, ein Kontrakt, ein Moment.</summary>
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
    /// Was die Quelle gelesen hat. `Bid`/`Ask` sind `null`, wenn es keinen Buch-Feed
    /// gibt — das ist der Normalfall bei einem Anbieter ohne Markttiefe.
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

    /// <summary>Die Herkunft der Preise. NT8 in der Bindung, eine Attrappe im Test.</summary>
    public interface IQuoteSource
    {
        QuoteSnapshot Read(QuoteRequest request);
    }

    /// <summary>Feldnamen und Rahmen der Snapshot-Antwort.</summary>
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
            //: Abwesendes Feld bleibt abwesend. Eine 0 an dieser Stelle wäre die
            //: Behauptung „der Anbieter hat 0 gemeldet" — und die ist falsch.
            if (!string.IsNullOrEmpty(snapshot.Bid)) frame["bid"] = snapshot.Bid;
            if (!string.IsNullOrEmpty(snapshot.Ask)) frame["ask"] = snapshot.Ask;
            return frame;
        }

        /// <summary>Der Abschluss. Ohne ihn ist ein Snapshot kein abgeschlossener Auftrag.</summary>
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
    /// Preisformatierung für Snapshots: invariant, ohne Exponent, ohne Tausendertrenner.
    /// </summary>
    public static class QuoteFormat
    {
        public static string Price(double value)
        {
            return Convert.ToDecimal(value).ToString(CultureInfo.InvariantCulture);
        }
    }
}
