using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace QrilConnector.Core
{
    /// <summary>
    /// Protokoll v1 — die Client-Seite desselben Vertrags, den
    /// <c>connector_gateway/protocol.py</c> serverseitig durchsetzt.
    /// </summary>
    /// <remarks>
    /// Drei Regeln sind hier **Bauart**, nicht Disziplin:
    /// <list type="number">
    /// <item>Preise und Mengen sind Dezimalstrings. Es gibt keine Methode, die
    /// einen <c>double</c> in einen Frame schreibt — die Konvertierung läuft
    /// ausschließlich über <see cref="Dec"/>.</item>
    /// <item>Erfundene Datenqualität ist kein Wert: <c>synthetic</c> existiert
    /// nicht im Enum, sondern nur als Fehler.</item>
    /// <item>Sequenzen sind je Strom monoton und werden hier vergeben; der
    /// Server prüft sie gegen den Erwartungswert.</item>
    /// </list>
    /// </remarks>
    public static class Protocol
    {
        public const int Version = 1;
        public const int MaxFrameBytes = 256 * 1024;

        // Typen (identisch zu connector_gateway/protocol.py)
        public const string Hello = "hello";
        public const string HelloAck = "hello_ack";
        public const string Heartbeat = "heartbeat";
        public const string Status = "status";
        public const string Tick = "md.tick";
        public const string Book = "md.book";
        public const string Bar = "md.bar";
        public const string Gap = "md.gap";
        public const string Subscribe = "md.subscribe";
        public const string Unsubscribe = "md.unsubscribe";
        public const string Account = "acct.account";
        public const string Position = "acct.position";
        public const string Trade = "acct.trade";
        /// <summary>
        /// Preisdefinition eines Balkens — die Aussage des GERÄTS, wie der Balken
        /// preislich entstanden ist. Der Server übernimmt nur bekannte Werte;
        /// fehlt das Feld, bleibt es UNVERIFIED (kein Raten: derselbe Tag kann
        /// NT8-seitig PROVIDER_NATIVE oder TRADE_LAST sein).
        /// </summary>
        public static class PriceDefinition
        {
            /// <summary>Aus dem Tickstrom (nur ``last``) selbst gebaut.</summary>
            public const string TradeLast = "TRADE_LAST";
            /// <summary>Balken, wie NT8 ihn liefert (Series/BarsRequest), unverändert.</summary>
            public const string ProviderNative = "PROVIDER_NATIVE";
        }
        //: VOLLBESTAND der Positionen (P0-WP2 Stufe 2.3, additiv).
        //: ``acct.position`` bleibt das Einzelereignis. Ohne diesen Frame ist
        //: „Position 0" von „Meldung kam nie an" nicht unterscheidbar — genau
        //: daran war am 28.10.2026 nicht entscheidbar, ob ein Konto flach ist.
        public const string PositionsSnapshot = "acct.positions_snapshot";
        //: VOLLBESTAND der Orders am Handelsrechner (Paket 4, additiv).
        //: ``exec.order_state`` meldet nur Aenderungen; fehlt eine Meldung,
        //: bleibt die Order im Ledger fuer immer UNKNOWN (76 Orders am 03.12.).
        //: Dieser Frame ist der vierte Zeuge — mit Kennung, Vollstaendigkeit
        //: und Meldezeitpunkt, damit „fehlt" nicht wie „storniert" aussieht.
        public const string OrdersSnapshot = "acct.orders_snapshot";

        //: Historie-Import: Server fragt an, der Adapter schickt Tagesbloecke.
        public const string HistRequest = "hist.request";
        public const string HistChunk = "hist.chunk";
        public const string HistDone = "hist.done";
        //: Quittung des Servers je gebuchtem Block. Ohne sie ist der Import
        //: blind: am 23.10. meldete der Client 5,86 Mio gesendete Ticks,
        //: gebucht waren 1,23 Mio — 3.481 Bloecke fehlten still.
        public const string HistAck = "hist.ack";
        //: Lebenszeichen waehrend eines Imports (Tag angefragt, warte auf NT8).
        public const string HistProgress = "hist.progress";
        public const string OrderIntent = "exec.order_intent";
        public const string OrderState = "exec.order_state";
        public const string Fill = "exec.fill";
        //: Kommandos vom Server (Rueckweg). v1 trug nur Absichten nach oben.
        public const string ExecSubmit = "exec.submit";
        public const string ExecCancel = "exec.cancel";
        //: Aenderung einer offenen Order (Preis/Menge). Additiv am Draht: ein
        //: alter Server schickt den Frame nie, ein alter Client wuerde ihn
        //: verwerfen — deshalb kein Versionssprung.
        public const string ExecModify = "exec.modify";
        public const string Ack = "ack";
        /// <summary>Quittung des Servers fuer die DAUERHAFTE Ablage je Strom (M7b).
        /// Fehlte im Core — der Server sendete sie, der Client las sie nicht.</summary>
        public const string LiveAck = "live.ack";
        public const string Error = "error";

        public const string ChannelMd = "md";
        public const string ChannelAcct = "acct";
        public const string ChannelExec = "exec";

        /// <summary>Kanal aus dem Typ — dieselbe Ableitung wie serverseitig.</summary>
        public static string ChannelOf(string type)
        {
            int dot = type.IndexOf('.');
            string prefix = dot > 0 ? type.Substring(0, dot) : type;
            return prefix == ChannelMd || prefix == ChannelAcct || prefix == ChannelExec
                ? prefix
                : string.Empty;
        }

        /// <summary>
        /// Kanonischer Dezimalstring. <c>double</c> wird bewusst NICHT
        /// angenommen: <c>(double)0.01</c> ist nicht 0.01, und eine
        /// Brokerbuchung darf daran nicht scheitern. Der Aufrufer übergibt
        /// <see cref="decimal"/> oder den Originalstring der Plattform.
        /// </summary>
        public static string Dec(decimal value)
            => value.ToString("0.############################", CultureInfo.InvariantCulture);

        /// <summary>Prüft einen übernommenen String als Dezimalzahl.</summary>
        public static string Dec(string value)
        {
            if (string.IsNullOrWhiteSpace(value))
                throw new ArgumentException("Preis/Menge ist leer", nameof(value));
            if (!decimal.TryParse(value, NumberStyles.Float, CultureInfo.InvariantCulture, out _))
                throw new ArgumentException($"Preis/Menge ist keine Dezimalzahl: '{value}'", nameof(value));
            return value;
        }

        /// <summary>RFC3339 in UTC mit bis zu 7 Nachkommastellen (NT8 liefert Ticks).</summary>
        public static string Time(DateTime value)
        {
            var utc = value.Kind == DateTimeKind.Utc ? value : value.ToUniversalTime();
            return utc.ToString("yyyy-MM-dd'T'HH:mm:ss.fffffff'Z'", CultureInfo.InvariantCulture);
        }

        /// <summary>Fehlt ein Exchange-Zeitstempel, bleibt das Feld null.</summary>
        public static string? TimeOrNull(DateTime? value)
            => value.HasValue ? Time(value.Value) : null;
    }

    /// <summary>Datenqualität — <c>synthetic</c> gibt es hier absichtlich nicht.</summary>
    public enum DataQuality
    {
        Ok,
        Stale,
        Partial,
        Gap
    }

    /// <summary>Draht-Schreibweise der Datenqualität (öffentlich für Tests und Host-Adapter).</summary>
    public static class DqText
    {
        public static string ToWire(this DataQuality dq)
        {
            switch (dq)
            {
                case DataQuality.Ok: return "ok";
                case DataQuality.Stale: return "stale";
                case DataQuality.Partial: return "partial";
                case DataQuality.Gap: return "gap";
                default: throw new ArgumentOutOfRangeException(nameof(dq), dq, "unbekannte Datenqualität");
            }
        }
    }

    /// <summary>Ein Frame auf dem Draht. <see cref="ToJson"/> ist die einzige Ausgabeform.</summary>
    public sealed class Frame
    {
        public string Type { get; }
        public string Channel { get; }
        public JsonObject Body { get; }
        public long? Seq { get; }
        public string Id { get; } = Guid.NewGuid().ToString("N");
        public string Ts { get; } = Protocol.Time(DateTime.UtcNow);

        public Frame(string type, JsonObject body, long? seq = null, string? deviceId = null)
        {
            Type = type;
            Channel = Protocol.ChannelOf(type);
            Body = body;
            Seq = seq;
            DeviceId = deviceId ?? string.Empty;
        }

        public string DeviceId { get; }

        public string ToJson()
        {
            var root = new JsonObject
            {
                ["v"] = Protocol.Version,
                ["type"] = Type,
                ["id"] = Id,
                ["ts"] = Ts,
                ["seq"] = Seq.HasValue ? JsonValue.Create(Seq.Value) : null,
                ["channel"] = Channel,
                ["device_id"] = DeviceId,
                ["body"] = Body
            };
            string json = Schreiben(root);
            if (System.Text.Encoding.UTF8.GetByteCount(json) > Protocol.MaxFrameBytes)
                throw new InvalidOperationException($"Frame über {Protocol.MaxFrameBytes} Bytes");
            return json;
        }

        /// <summary>
        /// Serialisiert ohne <see cref="JsonSerializerOptions"/>.
        /// </summary>
        /// <remarks>
        /// Warum nicht <c>ToJsonString(options)</c> (gemessen 30.10.2026): Listen,
        /// die per <c>Add(string)</c> entstehen (hello → <c>accounts</c>/<c>instruments</c>,
        /// md.book → <c>bids</c>/<c>asks</c>, acct.positions_snapshot →
        /// <c>flat_instruments</c>), sind in .NET 8 „customized" <c>JsonValue</c>-Knoten.
        /// Serialisiert man sie mit SELBST gebauten <see cref="JsonSerializerOptions"/>,
        /// wirft System.Text.Json <c>InvalidOperationException: … must specify a
        /// TypeInfoResolver</c> — und zwar im EMPFANGSPFAD (der hello-Frame entsteht
        /// dort): die Sitzung starb Sekunden nach dem Verbindungsaufbau, ohne einen
        /// einzigen Tick. Ein Schreibvorgang, der keine Serialisierer-Optionen
        /// braucht, kann diesen Fehler nicht haben.
        /// </remarks>
        private static string Schreiben(JsonNode root)
        {
            // KEIN ``using`` auf dem Utf8JsonWriter: die Fassung, die NT8 mitbringt,
            // implementiert neben IDisposable auch IAsyncDisposable. Im net48-Ziel
            // verlangt der Compiler dafür Microsoft.Bcl.AsyncInterfaces — eine
            // zusätzliche Assembly im Custom-Ordner, genau das, was das Add-on
            // vermeiden soll (am Zielsystem gemessen: CS0012). ``Dispose()``
            // aufzurufen braucht die Schnittstelle nicht.
            var strom = new System.IO.MemoryStream();
            var schreiber = new Utf8JsonWriter(strom, new JsonWriterOptions { Indented = false });
            try
            {
                root.WriteTo(schreiber);
            }
            finally
            {
                schreiber.Dispose();
            }
            string json = System.Text.Encoding.UTF8.GetString(strom.ToArray(), 0, (int)strom.Length);
            strom.Dispose();
            return json;
        }
    }

    /// <summary>Eingehende Serverframes (nur die Felder, die der Connector braucht).</summary>
    public sealed class ServerMessage
    {
        public string Type { get; }
        public JsonObject Body { get; }
        public ServerMessage(string type, JsonObject body)
        {
            Type = type;
            Body = body;
        }

        public static ServerMessage Parse(string json)
        {
            JsonNode? node = JsonNode.Parse(json);
            if (node is not JsonObject root)
                throw new FormatException("Serverframe ist kein Objekt");
            int v = root["v"]?.GetValue<int>() ?? 0;
            if (v != Protocol.Version)
                throw new FormatException($"Protokollversion {v} != {Protocol.Version}");
            string type = root["type"]?.GetValue<string>() ?? string.Empty;
            var body = root["body"] as JsonObject ?? new JsonObject();
            return new ServerMessage(type, body);
        }

        public IEnumerable<string> Strings(string key)
        {
            if (Body[key] is not JsonArray arr) yield break;
            foreach (JsonNode? n in arr)
            {
                string? s = n?.GetValue<string>();
                if (!string.IsNullOrEmpty(s)) yield return s!;
            }
        }
    }

    /// <summary>Vergibt Sequenzen je Strom (Instrument|Timeframe bzw. client_order_id).</summary>
    public sealed class SequenceSource
    {
        private readonly Dictionary<string, long> _next = new Dictionary<string, long>(StringComparer.Ordinal);

        public long Next(string stream)
        {
            if (!_next.TryGetValue(stream, out long v)) v = 0;
            v += 1;
            _next[stream] = v;
            return v;
        }

        public void Reset() => _next.Clear();
    }
}
