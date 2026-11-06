using System;
using System.Collections.Generic;

namespace QrilConnector.Core
{
    /// <summary>
    /// Baut Kerzen im Connector aus dem Tick-Strom.
    /// </summary>
    /// <remarks>
    /// <para><b>Warum hier und nicht bei NT8.</b> Gemessen am Zielsystem: NT8 liefert
    /// über den <c>BarsRequest</c> nur die Historie bis zu dem Punkt, an dem es selbst
    /// Minutenbars gebaut hat — für Instrumente ohne offenen Chart wachsen sie nicht
    /// weiter. Der Tick-Strom ist dagegen live (gemessen: letztes Ereignis 0,7 s alt,
    /// während die Bars 84 Minuten zurücklagen). Wer den Chart frisch haben will, muss
    /// die laufenden Kerzen aus den Ticks bauen.</para>
    /// <para><b>Bucket-Regel.</b> Epoche-aligned (<c>floor(t / dauer) * dauer</c>), dieselbe
    /// Regel wie die abgeleiteten Kerzen des Servers. Zwei verschiedene Bucket-Regeln
    /// erzeugen sonst pro Grenze eine Phantom-Kerze.</para>
    /// <para><b>Welche Ticks zählen.</b> Nur Handelsereignisse (<c>last</c>) tragen in
    /// OHLCV und Volumen ein. Bid/Ask sind Quotes ohne Umsatz und dürfen den Kurs
    /// nicht verfälschen.</para>
    /// <para><b>Keine Erfindung.</b> Ein Bucket ohne Tick erzeugt KEINE Kerze. Eine
    /// rekonstruierte Kerze wäre eine Behauptung über den Markt (siehe ARCHITECTURE.md).</para>
    /// <para><b>Reihenfolge ist NICHT garantiert (gemessen 23.10.2026).</b> NT8 liefert
    /// Ticks in Schüben, und innerhalb eines Schubs kommt ein Tick der Sekunde 07
    /// durchaus nach einem der Sekunde 09. Ein Aggregator mit EINEM offenen und EINEM
    /// letzten geschlossenen Bucket verliert dabei alles dazwischen: bei der
    /// 1-Sekunden-Serie hatten nur <b>20 von 56</b> Sekunden mit Umsatz eine Kerze, das
    /// Volumen war zu 70 % unvollständig. Deshalb führt der Aggregator ein
    /// <b>Fenster von Buckets</b> je Instrument: jeder Tick landet in SEINEM Bucket,
    /// geschlossen wird ein Bucket, sobald ein neuerer gesehen wurde, und ein später
    /// eintreffender Tick korrigiert seine Kerze (der Bestand schreibt per Identität,
    /// also Upsert — es entsteht kein Duplikat, sondern die richtige Zahl).</para>
    /// </remarks>
    public sealed class BarAggregator
    {
        private sealed class Zustand
        {
            public long Bucket;
            public decimal Open, High, Low, Close, Volume;
            public DateTime LetzterTickUtc;
            //: Wurde in diesem Bucket ueberhaupt ein Tick gesehen? Ohne dieses Flag
            //: schliesst Flush denselben Bucket mehrfach und erzeugt Kerzen mit
            //: Volumen 0 und unveraenderten Preisen — Phantome, die wie Daten aussehen.
            public bool HatInhalt;
            //: Schon als final gemeldet? Ein spaeter Tick korrigiert sie erneut.
            public bool Veroeffentlicht;

            public Zustand Kopie()
            {
                return new Zustand
                {
                    Bucket = Bucket, Open = Open, High = High, Low = Low, Close = Close,
                    Volume = Volume, LetzterTickUtc = LetzterTickUtc, HatInhalt = HatInhalt,
                    Veroeffentlicht = Veroeffentlicht,
                };
            }
        }

        //: So viele Buckets bleiben je Instrument im Gedächtnis. Bei 1 s sind das vier
        //: Minuten Nachlauf für verspätete Ticks, bei 60 s vier Stunden.
        private const int FENSTER = 240;

        private readonly int _sekunden;
        private readonly Dictionary<string, SortedDictionary<long, Zustand>> _karte =
            new Dictionary<string, SortedDictionary<long, Zustand>>(StringComparer.Ordinal);
        //: Höchster gesehener Bucket je Instrument — er entscheidet, was „fertig" ist.
        private readonly Dictionary<string, long> _hoechster =
            new Dictionary<string, long>(StringComparer.Ordinal);
        private readonly object _sync = new object();

        /// <summary>Ein fertig gewordener Bar: instrument, timeframe, ts_open, OHLCV.</summary>
        public Action<string, string, DateTime, decimal, decimal, decimal, decimal, decimal> OnBarClosed;

        /// <summary>Der laufende Bar (noch nicht final) — optional für Live-Anzeigen.</summary>
        public Action<string, string, DateTime, decimal, decimal, decimal, decimal, decimal> OnBarRunning;

        public BarAggregator(int sekunden = 60)
        {
            if (sekunden <= 0) throw new ArgumentOutOfRangeException(nameof(sekunden));
            _sekunden = sekunden;
        }

        public string Timeframe => _sekunden % 60 == 0 ? (_sekunden / 60) + "m" : _sekunden + "s";

        /// <summary>
        /// Ein Handels-Tick. <paramref name="zeitUtc"/> ist die Börsenzeit; fehlt sie,
        /// nimmt der Aufrufer die Empfangszeit und sagt das dem Server über
        /// <c>event_time</c> — hier wird nichts umgedeutet.
        /// </summary>
        public void AddTick(string instrumentId, decimal preis, decimal menge, DateTime zeitUtc)
        {
            if (string.IsNullOrEmpty(instrumentId) || preis <= 0m) return;
            zeitUtc = Normalize(zeitUtc);

            long bucket = Bucket(zeitUtc);
            // ── Kein Bucket aus der Zukunft ──────────────────────────────────
            // Ein Tick, der eine Minute behauptet, die noch nicht begonnen hat,
            // würde den Bucket vorschieben und die laufende Minute komplett
            // verwerfen (genau so entstanden die leeren Minuten am 22.10.).
            long jetztBucket = Bucket(DateTime.UtcNow);
            if (bucket > jetztBucket)
            {
                if ((DateTime.UtcNow - _letzteZukunftswarnung).TotalSeconds >= 60)
                {
                    _letzteZukunftswarnung = DateTime.UtcNow;
                    Logger.Warn("BarAggregator: Tick mit Zeitstempel aus der Zukunft ("
                                + zeitUtc.ToString("HH:mm:ss") + ") für " + instrumentId
                                + " — auf die laufende Minute geklemmt");
                }
                bucket = jetztBucket;
                if (Bucket(zeitUtc) > jetztBucket) zeitUtc = DateTime.UtcNow;
            }

            string tf = Timeframe;
            var fertig = new List<Action>();

            lock (_sync)
            {
                SortedDictionary<long, Zustand> karte;
                if (!_karte.TryGetValue(instrumentId, out karte))
                {
                    karte = new SortedDictionary<long, Zustand>();
                    _karte[instrumentId] = karte;
                }

                long hoechster;
                bool hatHoechsten = _hoechster.TryGetValue(instrumentId, out hoechster);
                if (!hatHoechsten || bucket > hoechster)
                {
                    hoechster = bucket;
                    _hoechster[instrumentId] = hoechster;
                }

                Zustand z;
                if (!karte.TryGetValue(bucket, out z))
                {
                    z = new Zustand { Bucket = bucket };
                    karte[bucket] = z;
                }

                if (!z.HatInhalt)
                {
                    z.Open = z.High = z.Low = z.Close = preis;
                    z.Volume = menge;
                    z.HatInhalt = true;
                    z.LetzterTickUtc = zeitUtc;
                }
                else
                {
                    if (preis > z.High) z.High = preis;
                    if (preis < z.Low) z.Low = preis;
                    z.Close = preis;
                    z.Volume += menge;
                    z.LetzterTickUtc = zeitUtc;
                }

                // Was ist jetzt fertig? Alles unter dem höchsten gesehenen Bucket.
                foreach (var paar in karte)
                {
                    if (paar.Key >= hoechster) break;
                    if (!paar.Value.HatInhalt) continue;
                    if (paar.Value.Veroeffentlicht) continue;
                    paar.Value.Veroeffentlicht = true;
                    var kopie = paar.Value.Kopie();
                    fertig.Add(() => Raise(OnBarClosed, instrumentId, tf, kopie));
                }

                // Ein verspäteter Tick in einer schon gemeldeten Kerze: korrigiert
                // erneut melden (Upsert im Bestand). Das ist der Fall, der vorher
                // verloren ging („älter als der letzte Bucket, verworfen").
                if (z.Veroeffentlicht)
                {
                    var kopie = z.Kopie();
                    fertig.Add(() => Raise(OnBarClosed, instrumentId, tf, kopie));
                    _nachgerechnet++;
                }

                // Fenster begrenzen: die ältesten, bereits gemeldeten Buckets fallen raus.
                while (karte.Count > FENSTER)
                {
                    long aeltester = -1;
                    foreach (var k in karte.Keys) { aeltester = k; break; }
                    if (aeltester < 0) break;
                    karte.Remove(aeltester);
                }

                Zustand laufend;
                if (karte.TryGetValue(hoechster, out laufend) && laufend.HatInhalt)
                    fertig.Add(() => Raise(OnBarRunning, instrumentId, tf, laufend));
            }

            // Ausserhalb des Locks melden: der Empfänger schreibt in den Puffer,
            // das darf den Aggregator nicht blockieren.
            foreach (var aktion in fertig) aktion();
        }

        /// <summary>
        /// Schliesst alle Kerzen, deren Bucket vor <paramref name="jetztUtc"/> liegt.
        /// Ohne das bliebe die letzte Kerze einer Session für immer offen — ein
        /// stiller Datenverlust am Rand (der Server schreibt nur finale Kerzen).
        /// </summary>
        public void Flush(DateTime jetztUtc)
        {
            jetztUtc = Normalize(jetztUtc);
            long jetztBucket = Bucket(jetztUtc);
            var raus = new List<Action>();
            lock (_sync)
            {
                foreach (var eintrag in _karte)
                {
                    string instrumentId = eintrag.Key;
                    foreach (var paar in eintrag.Value)
                    {
                        if (paar.Key >= jetztBucket) break;
                        Zustand z = paar.Value;
                        if (!z.HatInhalt || z.Veroeffentlicht) continue;
                        z.Veroeffentlicht = true;
                        var kopie = z.Kopie();
                        raus.Add(() => Raise(OnBarClosed, instrumentId, Timeframe, kopie));
                    }
                    // Alte Buckets erst nach dem Melden entfernen.
                    while (eintrag.Value.Count > FENSTER)
                    {
                        long aeltester = -1;
                        foreach (var k in eintrag.Value.Keys) { aeltester = k; break; }
                        if (aeltester < 0) break;
                        eintrag.Value.Remove(aeltester);
                    }
                }
            }
            foreach (var aktion in raus) aktion();
        }

        private DateTime _letzteZukunftswarnung = DateTime.MinValue;
        private bool _zeitbasisKorrigiert;
        private long _nachgerechnet;

        /// <summary>Wie oft ein verspaeteter Tick in eine finale Kerze nachgerechnet wurde.</summary>
        public long Nachgerechnet { get { return System.Threading.Interlocked.Read(ref _nachgerechnet); } }

        /// <summary>
        /// Bringt eine Plattformzeit auf UTC — **misstrauisch**.
        /// </summary>
        /// <remarks>
        /// NT8 liefert Zeiten je nach Quelle mit <c>DateTimeKind.Unspecified</c> (Chart-/BarsRequest)
        /// oder mit <c>Utc</c>, obwohl der Wert Ortszeit ist. Gemessen am Zielsystem: der erste Tick
        /// lag dadurch zwei Stunden „in der Zukunft", und danach galt jeder echte Tick als verspätet —
        /// es entstand keine einzige Kerze. Deshalb: liegt der Wert mehr als fünf Minuten vor
        /// <c>UtcNow</c>, ist die Markierung falsch und der Ortszeit-Versatz wird herausgerechnet
        /// (einmal protokolliert, nicht still).
        /// </remarks>
        private DateTime Normalize(DateTime zeit)
        {
            DateTime utc = zeit.Kind == DateTimeKind.Utc ? zeit : zeit.ToUniversalTime();
            DateTime jetzt = DateTime.UtcNow;
            if (utc > jetzt.AddMinutes(5))
            {
                var versatz = TimeZoneInfo.Local.GetUtcOffset(DateTime.Now);
                utc = utc - versatz;
                if (!_zeitbasisKorrigiert)
                {
                    _zeitbasisKorrigiert = true;
                    Logger.Warn("BarAggregator: Zeitbasis korrigiert — Plattformzeit war als UTC markiert, "
                                + "ist aber Ortszeit (Versatz " + versatz + "); Ticks werden umgerechnet");
                }
            }
            return DateTime.SpecifyKind(utc, DateTimeKind.Utc);
        }

        private long Bucket(DateTime utc)
        {
            // Epoche-aligned, wie die abgeleiteten Kerzen des Servers: sonst erzeugt
            // eine abweichende Grenze pro Stunde eine Phantom-Kerze. Der Bucket MUSS
            // aus ``_sekunden`` kommen: hier stand fest ``% 60``, und der daher neu
            // eingeführte 1-Sekunden-Aggregator lieferte damit Minutenkerzen unter der
            // Kennung ``1s`` (gemessen 23.10.2026: 13 Frames in 5 Minuten, ts_open auf
            // :00) — ein Zeitrahmen, der lügt, ist schlimmer als keiner.
            long unix = (long)(utc - new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc)).TotalSeconds;
            return unix - (unix % _sekunden);
        }

        private static void Raise(Action<string, string, DateTime, decimal, decimal, decimal, decimal, decimal> handler,
                                  string instrumentId, string timeframe, Zustand z)
        {
            if (handler == null) return;
            var tsOpen = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc).AddSeconds(z.Bucket);
            try
            {
                handler(instrumentId, timeframe, tsOpen, z.Open, z.High, z.Low, z.Close, z.Volume);
            }
            catch (Exception ex)
            {
                Logger.Warn("BarAggregator: Empfaenger warf " + ex.GetType().Name + ": " + ex.Message);
            }
        }
    }
}
