using System;
using System.Collections.Generic;

namespace QrilConnector.Core
{
    /// <summary>
    /// Builds candles in the connector from the tick stream.
    /// </summary>
    /// <remarks>
    /// <para><b>Why here and not in NT8.</b> Measured on the target system: via
    /// <c>BarsRequest</c>, NT8 only delivers history up to the point where it has
    /// built minute bars itself — for instruments without an open chart they do not
    /// grow any further. The tick stream, by contrast, is live (measured: last event
    /// 0.7 s old, while the bars were 84 minutes behind). Anyone who wants a fresh
    /// chart has to build the running candles from the ticks.</para>
    /// <para><b>Bucket rule.</b> Epoch-aligned (<c>floor(t / dauer) * dauer</c>), the same
    /// rule as the server's derived candles. Two different bucket rules otherwise
    /// produce a phantom candle at every boundary.</para>
    /// <para><b>Which ticks count.</b> Only trade events (<c>last</c>) contribute to
    /// OHLCV and volume. Bid/ask are quotes without turnover and must not
    /// distort the price.</para>
    /// <para><b>No invention.</b> A bucket without a tick produces NO candle. A
    /// reconstructed candle would be a claim about the market (see ARCHITECTURE.md).</para>
    /// <para><b>Order is NOT guaranteed (measured 23.10.2026).</b> NT8 delivers
    /// ticks in bursts, and within a burst a tick from second 07 can certainly
    /// arrive after one from second 09. An aggregator with ONE open and ONE
    /// last closed bucket loses everything in between: on the 1-second series only
    /// <b>20 of 56</b> seconds with turnover had a candle, and volume was 70 %
    /// incomplete. Therefore the aggregator keeps a <b>window of buckets</b> per
    /// instrument: every tick lands in ITS bucket, a bucket is closed once a newer
    /// one has been seen, and a late-arriving tick corrects its candle (the store
    /// writes by identity, i.e. upsert — no duplicate appears, only the right
    /// number).</para>
    /// </remarks>
    public sealed class BarAggregator
    {
        private sealed class Zustand
        {
            public long Bucket;
            public decimal Open, High, Low, Close, Volume;
            public DateTime LetzterTickUtc;
            //: Was a tick seen at all in this bucket? Without this flag
            //: Flush closes the same bucket multiple times and produces candles with
            //: volume 0 and unchanged prices — phantoms that look like data.
            public bool HatInhalt;
            //: Already reported as final? A later tick corrects it again.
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

        //: This many buckets stay in memory per instrument. At 1 s that is four
        //: minutes of runway for late ticks, at 60 s four hours.
        private const int FENSTER = 240;

        private readonly int _sekunden;
        private readonly Dictionary<string, SortedDictionary<long, Zustand>> _karte =
            new Dictionary<string, SortedDictionary<long, Zustand>>(StringComparer.Ordinal);
        //: Highest bucket seen per instrument — it decides what is "finished".
        private readonly Dictionary<string, long> _hoechster =
            new Dictionary<string, long>(StringComparer.Ordinal);
        private readonly object _sync = new object();

        /// <summary>A completed bar: instrument, timeframe, ts_open, OHLCV.</summary>
        public Action<string, string, DateTime, decimal, decimal, decimal, decimal, decimal> OnBarClosed;

        /// <summary>The running bar (not yet final) — optional for live display.</summary>
        public Action<string, string, DateTime, decimal, decimal, decimal, decimal, decimal> OnBarRunning;

        public BarAggregator(int sekunden = 60)
        {
            if (sekunden <= 0) throw new ArgumentOutOfRangeException(nameof(sekunden));
            _sekunden = sekunden;
        }

        public string Timeframe => _sekunden % 60 == 0 ? (_sekunden / 60) + "m" : _sekunden + "s";

        /// <summary>
        /// A trade tick. <paramref name="zeitUtc"/> is the exchange time; if it is
        /// missing, the caller takes the receive time and tells the server via
        /// <c>event_time</c> — nothing is reinterpreted here.
        /// </summary>
        public void AddTick(string instrumentId, decimal preis, decimal menge, DateTime zeitUtc)
        {
            if (string.IsNullOrEmpty(instrumentId) || preis <= 0m) return;
            zeitUtc = Normalize(zeitUtc);

            long bucket = Bucket(zeitUtc);
            // ── No bucket from the future ────────────────────────────────────
            // A tick claiming a minute that has not started yet would push
            // the bucket forward and discard the running minute entirely
            // (that is exactly how the empty minutes on 22.10. came about).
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

                // What is finished now? Everything below the highest bucket seen.
                foreach (var paar in karte)
                {
                    if (paar.Key >= hoechster) break;
                    if (!paar.Value.HatInhalt) continue;
                    if (paar.Value.Veroeffentlicht) continue;
                    paar.Value.Veroeffentlicht = true;
                    var kopie = paar.Value.Kopie();
                    fertig.Add(() => Raise(OnBarClosed, instrumentId, tf, kopie));
                }

                // A late tick in an already reported candle: report it
                // again (upsert in the store). That is the case that used to get
                // lost ("older than the last bucket, discarded").
                if (z.Veroeffentlicht)
                {
                    var kopie = z.Kopie();
                    fertig.Add(() => Raise(OnBarClosed, instrumentId, tf, kopie));
                    _nachgerechnet++;
                }

                // Limit the window: the oldest buckets that were already reported drop out.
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

            // Report outside the lock: the receiver writes to the buffer,
            // and that must not block the aggregator.
            foreach (var aktion in fertig) aktion();
        }

        /// <summary>
        /// Closes all candles whose bucket lies before <paramref name="jetztUtc"/>.
        /// Without this, the last candle of a session would stay open forever — a
        /// silent data loss at the edge (the server only writes final candles).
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
                    // Remove old buckets only after reporting them.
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

        /// <summary>How often a late tick was recalculated into a final candle.</summary>
        public long Nachgerechnet { get { return System.Threading.Interlocked.Read(ref _nachgerechnet); } }

        /// <summary>
        /// Brings a platform time to UTC — **suspiciously**.
        /// </summary>
        /// <remarks>
        /// Depending on the source, NT8 delivers times with <c>DateTimeKind.Unspecified</c> (chart/BarsRequest)
        /// or with <c>Utc</c> even though the value is local time. Measured on the target system: the first tick
        /// was thereby two hours "in the future", and afterwards every real tick counted as late —
        /// not a single candle was produced. Therefore: if the value lies more than five minutes ahead of
        /// <c>UtcNow</c>, the marker is wrong and the local-time offset is subtracted
        /// (logged once, not silently).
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
            // Epoch-aligned, like the server's derived candles: otherwise
            // a differing boundary produces a phantom candle per hour. The bucket MUST
            // come from ``_sekunden``: this used to be fixed at ``% 60``, and the 1-second
            // aggregator introduced because of it delivered minute candles under the
            // identifier ``1s`` (measured 23.10.2026: 13 frames in 5 minutes, ts_open at
            // :00) — a timeframe that lies is worse than none.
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
