using System;
using System.Collections.Generic;
using System.Text.Json.Nodes;

namespace QrilConnector.Core
{
    /// <summary>
    /// Transfer record per event type and instrument (supplementary order §1).
    ///
    /// **Why this must arise in the add-on.** A counter assigned server-side only on receipt
    /// proves only what ARRIVED — not what NT8 delivered
    /// and the client discarded. Exactly this gap was the finding on 02.11.2026:
    /// "Puffer: 10.361 veraltete Frames (&gt;30 s) uebersprungen" stood in the
    /// log, but no number said HOW MANY ticks, quotes and bars that was per
    /// instrument. Without it, "data is missing" cannot be distinguished from "data never came".
    ///
    /// **Counting scheme (per type and per instrument):**
    /// <list type="bullet">
    /// <item><c>erfasst</c> — the adapter handed the event to the client.</item>
    /// <item><c>gepuffert</c> — accepted into the frame spool (survives a crash).</item>
    /// <item><c>gesendet</c> — went over the channel (bundle acknowledged).</item>
    /// <item><c>bestaetigt</c> — the server acknowledged the durable storage via
    /// <c>live.ack</c>/<c>hist.ack</c>.</item>
    /// <item><c>verworfen</c> — not accepted: buffer full (quote/price) or
    /// skipped as stale during connection setup.</item>
    /// </list>
    ///
    /// The **epoch** is the session identifier of this client run: counters from two
    /// epochs must never be added, otherwise the sum claims
    /// completeness across a restart.
    /// </summary>
    public sealed class Integritaet
    {
        private sealed class Zaehler
        {
            public long Erfasst;
            public long Gepuffert;
            public long Gesendet;
            public long Bestaetigt;
            public long Verworfen;
            public long VerworfenVoll;
            public long VerworfenVeraltet;
            public long LetzteSeqBestaetigt;
        }

        private readonly object _sync = new object();
        private readonly Dictionary<string, Zaehler> _arten = new Dictionary<string, Zaehler>();
        private readonly Dictionary<string, Zaehler> _instrumente = new Dictionary<string, Zaehler>();
        private long _verworfenOhneArt;

        /// <summary>Session identifier of this run (12 hex characters, stable per start).</summary>
        public string Epoche { get; } = Guid.NewGuid().ToString("N").Substring(0, 12);

        /// <summary>Start time of the epoch (UTC).</summary>
        public DateTime StartUtc { get; } = DateTime.UtcNow;

        /// <summary>Type of a frame from type and side — the same classification as in the server.</summary>
        public static string Art(string typ, string? side)
        {
            switch (typ)
            {
                case Protocol.Tick:
                    // Quote = everything that is not ``last``. The same rule as in the
                    // buffer priority (sacrifice quotes first).
                    return string.Equals(side, "bid", StringComparison.OrdinalIgnoreCase)
                        || string.Equals(side, "ask", StringComparison.OrdinalIgnoreCase)
                        ? "quote" : "trade";
                case Protocol.Book: return "book";
                case Protocol.Bar: return "bar";
                case Protocol.Gap: return "gap";
                case Protocol.HistChunk: return "hist";
                case Protocol.Trade: return "acct_trade";
                case Protocol.Fill: return "fill";
                case Protocol.OrderState: return "order_state";
                default: return "sonst";
            }
        }

        private Zaehler Fach(Dictionary<string, Zaehler> fach, string schluessel)
        {
            Zaehler z;
            if (!fach.TryGetValue(schluessel, out z))
            {
                z = new Zaehler();
                fach[schluessel] = z;
            }
            return z;
        }

        private void Beide(string art, string instrument, Action<Zaehler> aenderung)
        {
            lock (_sync)
            {
                aenderung(Fach(_arten, string.IsNullOrEmpty(art) ? "sonst" : art));
                if (!string.IsNullOrEmpty(instrument))
                    aenderung(Fach(_instrumente, instrument));
            }
        }

        public void Erfasst(string art, string instrument)
            => Beide(art, instrument, z => z.Erfasst++);

        public void Gepuffert(string art, string instrument)
            => Beide(art, instrument, z => { z.Erfasst++; z.Gepuffert++; });

        public void Gesendet(string art, string instrument)
            => Beide(art, instrument, z => z.Gesendet++);

        public void Verworfen(string art, string instrument, bool voll)
            => Beide(art, instrument, z =>
            {
                z.Verworfen++;
                if (voll) z.VerworfenVoll++; else z.VerworfenVeraltet++;
            });

        /// <summary>Builds on "recording is always the first step".</summary>
        public void ErfasstUndGepuffert(string art, string instrument, bool angenommen)
        {
            if (angenommen) Gepuffert(art, instrument);
            else
            {
                Erfasst(art, instrument);
                Verworfen(art, instrument, voll: true);
            }
        }

        /// <summary>Discarded frames without a type reference (e.g. batch skip during setup).</summary>
        public void VerworfenVeraltet(long anzahl)
        {
            if (anzahl <= 0) return;
            lock (_sync) _verworfenOhneArt += anzahl;
        }

        /// <summary>Server acknowledgment: highest durably stored sequence per stream.</summary>
        public void Bestaetigt(string strom, long seq, long anzahl = 1)
        {
            // ``strom`` comes as "md.tick|Globex:NQ 12-26" or "md.tick|INSTR".
            string art = strom;
            string instrument = string.Empty;
            int trenner = strom.IndexOf('|');
            if (trenner >= 0)
            {
                art = strom.Substring(0, trenner);
                instrument = strom.Substring(trenner + 1);
            }
            string artName = Art(art, null);
            if (art == Protocol.Bar) artName = "bar";
            if (art == Protocol.HistChunk) artName = "hist";
            lock (_sync)
            {
                Zaehler z = Fach(_arten, artName);
                z.Bestaetigt += anzahl;
                if (seq > z.LetzteSeqBestaetigt) z.LetzteSeqBestaetigt = seq;
                if (!string.IsNullOrEmpty(instrument))
                {
                    Zaehler zi = Fach(_instrumente, instrument);
                    zi.Bestaetigt += anzahl;
                    if (seq > zi.LetzteSeqBestaetigt) zi.LetzteSeqBestaetigt = seq;
                }
            }
        }

        /// <summary>Read type and instrument directly from the frame text (without a JSON parser).</summary>
        /// <remarks>
        /// The sender only has the finished text in hand. A full
        /// <c>JsonNode.Parse</c> per frame would be measurably expensive at ~1 700 frames/s —
        /// but the two fields sit early and fixed in the frame's head.
        /// </remarks>
        public void GesendetAusJson(string json)
        {
            if (string.IsNullOrEmpty(json)) return;
            int grenze = Math.Min(json.Length, 400);
            string typ = Feld(json, "type", grenze);
            string side = Feld(json, "side", grenze);
            string instrument = Feld(json, "instrument_id", grenze);
            Gesendet(Art(typ, side), instrument);
        }

        private static string Feld(string json, string name, int grenze)
        {
            string muster = "\"" + name + "\":";
            int i = json.IndexOf(muster, 0, StringComparison.Ordinal);
            if (i < 0 || i > grenze) return string.Empty;
            int p = i + muster.Length;
            while (p < json.Length && (json[p] == ' ' || json[p] == '"')) p++;
            int e = p;
            while (e < json.Length && json[e] != '"' && json[e] != ',' && json[e] != '}')
                e++;
            return e > p ? json.Substring(p, e - p) : string.Empty;
        }

        /// <summary>Upper limit of the lines reported individually per instrument.</summary>
        /// <remarks>
        /// The block travels along in <c>hello</c>/<c>heartbeat</c> and thus falls under
        /// <see cref="Protocol.MaxFrameBytes"/> (262 144 B). Measured: 1 605
        /// instruments = <b>287 525 B</b> — every session setup aborted in
        /// <c>Frame.ToJson()</c>, the device entered a 2,5-s reconnect loop
        /// (1 450 sessions/h). The individual lines are diagnostics, not bookkeeping:
        /// the totals remain complete, the 200 most active instruments are
        /// named, the rest as a number.
        /// </remarks>
        private const int MaxInstrumente = 200;

        public JsonObject ToJson()
        {
            var arten = new JsonObject();
            var instrumente = new JsonObject();
            long gesendet = 0, erfasst = 0, verworfen = 0, bestaetigt = 0;
            int gesamt;
            lock (_sync)
            {
                foreach (KeyValuePair<string, Zaehler> kv in _arten)
                {
                    arten[kv.Key] = Eintrag(kv.Value);
                    gesendet += kv.Value.Gesendet;
                    erfasst += kv.Value.Erfasst;
                    verworfen += kv.Value.Verworfen;
                    bestaetigt += kv.Value.Bestaetigt;
                }
                //: Capped and sorted by activity: the lines are diagnostics,
                //: and a frame over MaxFrameBytes is not a valid frame. The
                //: selection is therefore deterministic (activity, then order).
                var sortiert = new List<KeyValuePair<string, Zaehler>>(_instrumente);
                sortiert.Sort((a, b) => Aktivitaet(b.Value).CompareTo(Aktivitaet(a.Value)));
                gesamt = sortiert.Count;
                for (int i = 0; i < sortiert.Count && i < MaxInstrumente; i++)
                    instrumente[sortiert[i].Key] = Eintrag(sortiert[i].Value);
                verworfen += _verworfenOhneArt;
            }
            return new JsonObject
            {
                ["epoche"] = Epoche,
                ["seit"] = Protocol.Time(StartUtc),
                ["arten"] = arten,
                ["instrumente"] = instrumente,
                ["instrumente_gesamt"] = gesamt,
                ["instrumente_weitere"] = Math.Max(0, gesamt - MaxInstrumente),
                ["summe"] = new JsonObject
                {
                    ["erfasst"] = erfasst,
                    ["gesendet"] = gesendet,
                    ["bestaetigt"] = bestaetigt,
                    ["verworfen"] = verworfen,
                    ["verworfen_ohne_art"] = _verworfenOhneArt
                }
            };
        }

        private static long Aktivitaet(Zaehler z) =>
            z.Erfasst + z.Gesendet + z.Verworfen + z.Gepuffert;

        private static JsonObject Eintrag(Zaehler z) => new JsonObject
        {
            ["erfasst"] = z.Erfasst,
            ["gepuffert"] = z.Gepuffert,
            ["gesendet"] = z.Gesendet,
            ["bestaetigt"] = z.Bestaetigt,
            ["verworfen"] = z.Verworfen,
            ["verworfen_voll"] = z.VerworfenVoll,
            ["verworfen_veraltet"] = z.VerworfenVeraltet,
            ["letzte_seq_bestaetigt"] = z.LetzteSeqBestaetigt
        };
    }
}
