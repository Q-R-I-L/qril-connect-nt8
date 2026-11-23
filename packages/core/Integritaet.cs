using System;
using System.Collections.Generic;
using System.Text.Json.Nodes;

namespace QrilConnector.Core
{
    /// <summary>
    /// Übertragungsnachweis je Ereignisart und Instrument (Ergänzungsauftrag §1).
    ///
    /// **Warum das im Add-on entstehen muss.** Ein serverseitig erst beim Empfang
    /// vergebener Zähler beweist nur, was ANGEKOMMEN ist — nicht, was NT8 geliefert
    /// und der Client verworfen hat. Genau diese Lücke war am 02.11.2026 der
    /// Befund: „Puffer: 10.361 veraltete Frames (&gt;30 s) uebersprungen" stand im
    /// Log, aber keine Zahl sagte, WIE VIELE Ticks, Quotes und Balken das je
    /// Instrument waren. Ohne sie ist „Daten fehlen" nicht von „Daten kamen nie"
    /// zu unterscheiden.
    ///
    /// **Zählweise (je Art und je Instrument):**
    /// <list type="bullet">
    /// <item><c>erfasst</c> — der Adapter hat das Ereignis an den Client gegeben.</item>
    /// <item><c>gepuffert</c> — im FrameSpool angenommen (überlebt einen Abbruch).</item>
    /// <item><c>gesendet</c> — über den Kanal gegangen (Bündel quittiert).</item>
    /// <item><c>bestaetigt</c> — der Server hat die dauerhafte Ablage per
    /// <c>live.ack</c>/<c>hist.ack</c> quittiert.</item>
    /// <item><c>verworfen</c> — nicht angenommen: Puffer voll (Quote/Kurs) oder
    /// beim Verbindungsaufbau als veraltet übersprungen.</item>
    /// </list>
    ///
    /// Die **Epoche** ist die Sitzungskennung dieses Client-Laufs: Zähler aus zwei
    /// Epochen dürfen nie addiert werden, sonst behauptet die Summe eine
    /// Vollständigkeit über einen Neustart hinweg.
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

        /// <summary>Sitzungskennung dieses Laufs (12 Hex-Zeichen, stabil je Start).</summary>
        public string Epoche { get; } = Guid.NewGuid().ToString("N").Substring(0, 12);

        /// <summary>Startzeit der Epoche (UTC).</summary>
        public DateTime StartUtc { get; } = DateTime.UtcNow;

        /// <summary>Art eines Frames aus Typ und Seite — dieselbe Einteilung wie im Server.</summary>
        public static string Art(string typ, string? side)
        {
            switch (typ)
            {
                case Protocol.Tick:
                    // Quote = alles, was nicht ``last`` ist. Dieselbe Regel wie beim
                    // Puffer-Vorrang (Quotes zuerst opfern).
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

        /// <summary>Baut auf „Erfassung ist immer der erste Schritt" auf.</summary>
        public void ErfasstUndGepuffert(string art, string instrument, bool angenommen)
        {
            if (angenommen) Gepuffert(art, instrument);
            else
            {
                Erfasst(art, instrument);
                Verworfen(art, instrument, voll: true);
            }
        }

        /// <summary>Verworfene Frames ohne Artbezug (z. B. Sammel-Skip beim Aufbau).</summary>
        public void VerworfenVeraltet(long anzahl)
        {
            if (anzahl <= 0) return;
            lock (_sync) _verworfenOhneArt += anzahl;
        }

        /// <summary>Quittung des Servers: höchste dauerhaft abgelegte Sequenz je Strom.</summary>
        public void Bestaetigt(string strom, long seq, long anzahl = 1)
        {
            // ``strom`` kommt als "md.tick|Globex:NQ 12-26" bzw. "md.tick|INSTR".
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

        /// <summary>Art und Instrument direkt aus dem Frame-Text lesen (ohne JSON-Parser).</summary>
        /// <remarks>
        /// Der Sender hat nur den fertigen Text in der Hand. Ein vollständiger
        /// <c>JsonNode.Parse</c> je Frame wäre bei ~1 700 Frames/s messbar teuer —
        /// die beiden Felder stehen aber früh und fest im Kopf des Frames.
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

        /// <summary>Obergrenze der je Instrument einzeln gemeldeten Zeilen.</summary>
        /// <remarks>
        /// Der Block reist in <c>hello</c>/<c>heartbeat</c> mit und faellt damit unter
        /// <see cref="Protocol.MaxFrameBytes"/> (262 144 B). Gemessen: 1 605
        /// Instrumente = <b>287 525 B</b> — jeder Sitzungsaufbau brach in
        /// <c>Frame.ToJson()</c> ab, das Geraet kam in eine 2,5-s-Reconnect-Schleife
        /// (1 450 Sitzungen/h). Die Einzelzeilen sind Diagnose, nicht Buchhaltung:
        /// die Summen bleiben vollstaendig, die aktivsten 200 Instrumente werden
        /// genannt, der Rest als Zahl.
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
                //: Gedeckelt und nach Aktivitaet sortiert: die Zeilen sind Diagnose,
                //: und ein Frame ueber MaxFrameBytes ist kein gueltiger Frame. Die
                //: Auswahl ist damit deterministisch (Aktivitaet, dann Reihenfolge).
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
