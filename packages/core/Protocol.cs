using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace QrilConnector.Core
{
    /// <summary>
    /// Protocol v1 — the client side of the same contract that
    /// <c>connector_gateway/protocol.py</c> enforces on the server side.
    /// </summary>
    /// <remarks>
    /// Three rules are **by construction** here, not discipline:
    /// <list type="number">
    /// <item>Prices and quantities are decimal strings. There is no method that
    /// writes a <c>double</c> into a frame — conversion runs
    /// exclusively via <see cref="Dec"/>.</item>
    /// <item>Fabricated data quality is not a value: <c>synthetic</c> exists
    /// not in the enum, but only as an error.</item>
    /// <item>Sequences are monotonic per stream and are assigned here; the
    /// server checks them against the expected value.</item>
    /// </list>
    /// </remarks>
    public static class Protocol
    {
        public const int Version = 1;
        public const int MaxFrameBytes = 256 * 1024;

        // Types (identical to connector_gateway/protocol.py)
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
        /// Price definition of a bar — the DEVICE's statement of how the bar
        /// came about in price terms. The server accepts only known values;
        /// if the field is missing, it remains UNVERIFIED (no guessing: the same tag can
        /// be PROVIDER_NATIVE or TRADE_LAST on the NT8 side).
        /// </summary>
        public static class PriceDefinition
        {
            /// <summary>Built itself from the tick stream (only ``last``).</summary>
            public const string TradeLast = "TRADE_LAST";
            /// <summary>Bar as NT8 delivers it (Series/BarsRequest), unchanged.</summary>
            public const string ProviderNative = "PROVIDER_NATIVE";
        }
        //: COMPLETE SET of positions (P0-WP2 stage 2.3, additive).
        //: ``acct.position`` remains the single event. Without this frame,
        //: "position 0" is not distinguishable from "report never arrived" — exactly
        //: on this, on 28.10.2026, it was impossible to decide whether an account is flat.
        public const string PositionsSnapshot = "acct.positions_snapshot";
        //: COMPLETE SET of orders on the trading computer (package 4, additive).
        //: ``exec.order_state`` reports only changes; if a report is missing,
        //: the order remains UNKNOWN in the ledger forever (76 orders on 03.12.).
        //: This frame is the fourth witness — with identifier, completeness
        //: and report time, so that "missing" does not look like "cancelled".
        public const string OrdersSnapshot = "acct.orders_snapshot";

        //: History import: server requests, the adapter sends daily blocks.
        public const string HistRequest = "hist.request";
        public const string HistChunk = "hist.chunk";
        public const string HistDone = "hist.done";
        //: Server acknowledgment per booked block. Without it the import is
        //: blind: on 23.10. the client reported 5,86 Mio sent ticks,
        //: 1,23 Mio were booked — 3.481 blocks were silently missing.
        public const string HistAck = "hist.ack";
        //: Sign of life during an import (day requested, waiting for NT8).
        public const string HistProgress = "hist.progress";
        public const string OrderIntent = "exec.order_intent";
        public const string OrderState = "exec.order_state";
        public const string Fill = "exec.fill";
        //: Commands from the server (return path). v1 carried only intents upward.
        public const string ExecSubmit = "exec.submit";
        public const string ExecCancel = "exec.cancel";
        //: Change of an open order (price/quantity). Additive on the wire: an
        //: old server never sends the frame, an old client would
        //: discard it — therefore no version jump.
        public const string ExecModify = "exec.modify";
        public const string Ack = "ack";
        /// <summary>Server acknowledgment for DURABLE storage per stream (M7b).
        /// Was missing in the core — the server sent it, the client did not read it.</summary>
        public const string LiveAck = "live.ack";
        public const string Error = "error";

        public const string ChannelMd = "md";
        public const string ChannelAcct = "acct";
        public const string ChannelExec = "exec";

        /// <summary>Channel from the type — the same derivation as on the server side.</summary>
        public static string ChannelOf(string type)
        {
            int dot = type.IndexOf('.');
            string prefix = dot > 0 ? type.Substring(0, dot) : type;
            return prefix == ChannelMd || prefix == ChannelAcct || prefix == ChannelExec
                ? prefix
                : string.Empty;
        }

        /// <summary>
        /// Canonical decimal string. <c>double</c> is deliberately NOT
        /// accepted: <c>(double)0.01</c> is not 0.01, and a
        /// broker booking must not fail on that. The caller passes
        /// <see cref="decimal"/> or the platform's original string.
        /// </summary>
        public static string Dec(decimal value)
            => value.ToString("0.############################", CultureInfo.InvariantCulture);

        /// <summary>Validates an adopted string as a decimal number.</summary>
        public static string Dec(string value)
        {
            if (string.IsNullOrWhiteSpace(value))
                throw new ArgumentException("Preis/Menge ist leer", nameof(value));
            if (!decimal.TryParse(value, NumberStyles.Float, CultureInfo.InvariantCulture, out _))
                throw new ArgumentException($"Preis/Menge ist keine Dezimalzahl: '{value}'", nameof(value));
            return value;
        }

        /// <summary>RFC3339 in UTC with up to 7 fractional digits (NT8 delivers ticks).</summary>
        public static string Time(DateTime value)
        {
            var utc = value.Kind == DateTimeKind.Utc ? value : value.ToUniversalTime();
            return utc.ToString("yyyy-MM-dd'T'HH:mm:ss.fffffff'Z'", CultureInfo.InvariantCulture);
        }

        /// <summary>If an exchange timestamp is missing, the field remains null.</summary>
        public static string? TimeOrNull(DateTime? value)
            => value.HasValue ? Time(value.Value) : null;
    }

    /// <summary>Data quality — <c>synthetic</c> deliberately does not exist here.</summary>
    public enum DataQuality
    {
        Ok,
        Stale,
        Partial,
        Gap
    }

    /// <summary>Wire spelling of data quality (public for tests and host adapter).</summary>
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

    /// <summary>A frame on the wire. <see cref="ToJson"/> is the only output form.</summary>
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
        /// Serializes without <see cref="JsonSerializerOptions"/>.
        /// </summary>
        /// <remarks>
        /// Why not <c>ToJsonString(options)</c> (measured 30.10.2026): lists
        /// that arise via <c>Add(string)</c> (hello → <c>accounts</c>/<c>instruments</c>,
        /// md.book → <c>bids</c>/<c>asks</c>, acct.positions_snapshot →
        /// <c>flat_instruments</c>) are "customized" <c>JsonValue</c> nodes in .NET 8.
        /// If they are serialized with SELF-BUILT <see cref="JsonSerializerOptions"/>,
        /// System.Text.Json throws <c>InvalidOperationException: … must specify a
        /// TypeInfoResolver</c> — and in the RECEIVE PATH (the hello frame arises
        /// there): the session died seconds after connecting, without a single
        /// tick. A write operation that needs no serializer options
        /// cannot have this error.
        /// </remarks>
        private static string Schreiben(JsonNode root)
        {
            // NO ``using`` on the Utf8JsonWriter: the version that NT8 ships
            // implements IAsyncDisposable in addition to IDisposable. In the net48 target
            // the compiler requires Microsoft.Bcl.AsyncInterfaces for that — an
            // extra assembly in the Custom folder, exactly what the add-on
            // is meant to avoid (measured on the target system: CS0012). Calling ``Dispose()``
            // does not need the interface.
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

    /// <summary>Incoming server frames (only the fields that the connector needs).</summary>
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

    /// <summary>Assigns sequences per stream (instrument|timeframe or client_order_id).</summary>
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
