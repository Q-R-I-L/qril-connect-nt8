// The NT8 half of WP-04: `BarsRequest` as the source for the pipe protocol.
//
// This file contains ONLY the translation NinjaTrader → `IHistorySource`. The
// contract (framing, sequence, hash, count) lives in `packages/core/HistoryPipe.cs`
// and is tested there without Windows; here is the one thing that needs a
// licensed NT8 host.
//
// VERIFICATION BASIS (read via reflection on the target system, NT8 8.1.8.4):
//   * Data.BarsRequest: new BarsRequest(Instrument, DateTime from, DateTime to),
//     BarsPeriod, Request(Action<BarsRequest, ErrorCode, string>), Bars,
//     BarsSeries
//   * Data.BarsSeries: GetOpen/GetHigh/GetLow/GetClose/GetVolume/GetTime(int)
//   * Data.BarsPeriod: BarsPeriodType + Value
//   * Cbi.Instrument: GetInstrument(string, bool), GetInstrument(string)
//
// Why day by day for ticks and in one go for minutes: a tick request over
// 30 days loads millions of bars into memory and runs on the platform's callback thread.
// The import therefore works day by day, waits for the
// response per day and only then passes on — the live stream remains untouched.
// 1-minute series, on the other hand, are small enough for one go over the whole
// window (one week ≈ 7,000 candles).
//
// Why nothing is "smoothed" here: what the platform does not have is
// `truncated` — not a shorter series that looks like a complete one.
// That is master plan §5.5 and decision A5 in `docs/GAP-ASSESSMENT.md`.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Threading;
using NinjaTrader.Cbi;
using NinjaTrader.Data;
using QrilConnector.Core;

namespace QrilConnector.Nt8
{
    /// <summary>Fetches candles (minute/day) or 1-tick bars from NinjaTrader.</summary>
    public sealed class Nt8HistorySource : IHistorySource
    {
        /// <summary>One day of 1-tick bars measures 60–90 s; 180 s is the cap.</summary>
        private const int DayTimeoutSeconds = 180;

        /// <summary>A minute window across the whole pipe: generous, but finite.</summary>
        private const int WindowTimeoutSeconds = 240;

        private readonly Action<string> _log;

        public Nt8HistorySource(Action<string> log)
        {
            _log = log ?? (_ => { });
        }

        public HistoryBatch Fetch(HistoryQuery query)
        {
            Instrument instrument = Resolve(query);
            if (instrument == null)
                throw new HistoryRefused(
                    "NOT_SUPPORTED",
                    "NinjaTrader does not know the instrument "
                    + (query.Instrument + " " + query.Contract).Trim()
                    + "; nothing was guessed");

            if (query.Kind == HistoryKind.Tick) return FetchTicks(instrument, query);
            return FetchBars(instrument, query);
        }

        // -- Minutes / daily candles ----------------------------------------------

        private HistoryBatch FetchBars(Instrument instrument, HistoryQuery query)
        {
            BarsPeriod period = PeriodFor(query);
            if (period == null)
                throw new HistoryRefused(
                    "NOT_SUPPORTED", "unknown timeframe " + query.Timeframe + " (expected e.g. 1m, 5m, 1h, 1D)");

            bool dayBased = period.BarsPeriodType == BarsPeriodType.Day
                            || period.BarsPeriodType == BarsPeriodType.Week
                            || period.BarsPeriodType == BarsPeriodType.Month;

            //: With an explicit session window (computed by the agent from the calendar), the
            //: cut is exactly to it; without a window the UTC day of
            //: ``Start``..``End`` applies as before.
            bool hatFenster = query.WindowStartUs.HasValue && query.WindowEndUs.HasValue;
            long startUs = hatFenster
                ? query.WindowStartUs.Value
                : HistoryWire.ToUnixMicros(query.Start.Date);
            long endUs = hatFenster
                ? query.WindowEndUs.Value
                : HistoryWire.ToUnixMicros(query.End.Date.AddDays(1));
            DateTime fromDate = hatFenster ? FromUnixMicros(startUs) : query.Start;
            DateTime toDate = hatFenster ? FromUnixMicros(endUs) : query.End.AddDays(1);

            Bars bars = RequestBars(
                instrument,
                period,
                fromDate,
                toDate,
                WindowTimeoutSeconds,
                query);

            var rows = new List<HistoryRow>(bars.Count);
            DateTime firstLocalDate = default(DateTime), lastLocalDate = default(DateTime);
            long firstUs = 0, lastUs = 0;
            int skipped = 0, ausserhalb = 0;
            for (int i = 0; i < bars.Count; i++)
            {
                DateTime time = bars.GetTime(i);
                DateTime utc = dayBased
                    ? DateTime.SpecifyKind(time.Date, DateTimeKind.Utc)
                    : time.ToUniversalTime();
                double open = bars.GetOpen(i);
                if (open <= 0) { skipped++; continue; }
                long barUs = HistoryWire.ToUnixMicros(utc);
                //: For days, NT8 delivers the WHOLE series in its cached live series
                //: (measured 2026-12-16: request 2026-12-15 → 2,529 rows
                //: from three calendar days). What lies outside the requested window
                //: is discarded and named — not silently passed along.
                //: A session window is inclusive at both edges (the last candle
                //: carries the closing time), the UTC day was open at the end.
                bool draussen = hatFenster
                    ? (barUs < startUs || barUs > endUs)
                    : (barUs < startUs || barUs >= endUs);
                if (draussen) { ausserhalb++; continue; }
                DateTime lokal = utc.ToLocalTime();
                if (rows.Count == 0) { firstLocalDate = lokal.Date; firstUs = barUs; }
                lastLocalDate = lokal.Date;
                lastUs = barUs;
                var row = new HistoryRow
                {
                    BarUtcUs = barUs,
                    Instrument = query.Instrument,
                    Contract = query.Contract,
                    Open = HistoryWire.Price(open),
                    High = HistoryWire.Price(bars.GetHigh(i)),
                    Low = HistoryWire.Price(bars.GetLow(i)),
                    Close = HistoryWire.Price(bars.GetClose(i)),
                    Volume = AlsGanzzahl(bars.GetVolume(i)),
                };
                rows.Add(row);
            }

            if (rows.Count == 0)
                throw new HistoryRefused(
                    "NO_DATA",
                    "BarsRequest returned " + bars.Count + " bars for "
                    + query.Instrument + " " + query.Contract + ", none usable");

            //: "The platform holds less than was asked for": with a session window measured
            //: at the edges (one candle length tolerance, because the first candle begins with the
            //: closing time of the first minute); without a window on a daily basis as
            //: before, because a full trading day never fills the UTC midnight boundaries.
            bool truncated;
            if (hatFenster)
            {
                long periodUs = PeriodUs(query);
                truncated = firstUs > startUs + periodUs
                            || lastUs < endUs - periodUs;
            }
            else
            {
                truncated = firstLocalDate.Date > query.Start.Date
                            || lastLocalDate.Date < query.End.Date;
            }

            string note = "BarsRequest " + query.Timeframe + ", " + rows.Count + " rows";
            if (skipped > 0) note += ", " + skipped + " rows without a price skipped";
            if (ausserhalb > 0) note += ", " + ausserhalb + " rows outside the window dropped";
            if (truncated) note += ", the platform did not cover the whole window";

            _log("history: " + query.Instrument + " " + query.Contract + " " + query.Timeframe
                 + " " + query.Start.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture)
                 + ".." + query.End.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture)
                 + " → " + rows.Count + " rows" + (truncated ? " (truncated)" : ""));

            return new HistoryBatch
            {
                Rows = rows,
                Truncated = truncated,
                Source = "BarsRequest",
                Note = note,
            };
        }

        // -- 1-tick bars ----------------------------------------------------------

        private HistoryBatch FetchTicks(Instrument instrument, HistoryQuery query)
        {
            var period = new BarsPeriod { BarsPeriodType = BarsPeriodType.Tick, Value = 1 };
            var rows = new List<HistoryRow>();
            int daysWithData = 0, daysEmpty = 0, skipped = 0, ausserhalb = 0;
            long firstUs = 0, lastUs = 0;

            bool hatFenster = query.WindowStartUs.HasValue && query.WindowEndUs.HasValue;
            long winStartUs = hatFenster ? query.WindowStartUs.Value : 0;
            long winEndUs = hatFenster ? query.WindowEndUs.Value : 0;
            DateTime firstDay = hatFenster ? FromUnixMicros(winStartUs).Date : query.Start.Date;
            DateTime lastDay = hatFenster ? FromUnixMicros(winEndUs).Date : query.End.Date;
            DateTime winStartUtc = hatFenster ? FromUnixMicros(winStartUs) : DateTime.MinValue;
            DateTime winEndUtc = hatFenster ? FromUnixMicros(winEndUs) : DateTime.MaxValue;

            for (DateTime day = firstDay; day <= lastDay; day = day.AddDays(1))
            {
                DateTime segFrom = day;
                DateTime segTo = day.AddDays(1);
                if (hatFenster)
                {
                    if (winStartUtc > segFrom) segFrom = winStartUtc;
                    if (winEndUtc < segTo) segTo = winEndUtc;
                }
                Bars bars;
                try
                {
                    bars = RequestBars(instrument, period, segFrom, segTo, DayTimeoutSeconds, query);
                }
                catch (HistoryRefused)
                {
                    //: A day without a response is a day without data — not the end
                    //: of the whole fetch. It is still counted (see `truncated`).
                    daysEmpty++;
                    continue;
                }
                if (bars.Count == 0) { daysEmpty++; continue; }
                daysWithData++;

                BarsSeries series = bars.BarsSeries;
                for (int i = 0; i < bars.Count; i++)
                {
                    double price = series != null ? series.GetClose(i) : bars.GetClose(i);
                    if (price <= 0) { skipped++; continue; }
                    DateTime utc = (series != null ? series.GetTime(i) : bars.GetTime(i)).ToUniversalTime();
                    string text = HistoryWire.Price(price);
                    long barUs = HistoryWire.ToUnixMicros(utc);
                    if (hatFenster && (barUs < winStartUs || barUs > winEndUs))
                    {
                        ausserhalb++;
                        continue;
                    }
                    var row = new HistoryRow
                    {
                        BarUtcUs = barUs,
                        Instrument = query.Instrument,
                        Contract = query.Contract,
                        //: A 1-tick bar has ONE price: open = high = low = close.
                        //: Inventing four different values would be a statement about
                        //: a progression this bar does not have.
                        Open = text,
                        High = text,
                        Low = text,
                        Close = text,
                        Volume = AlsGanzzahl(series != null ? series.GetVolume(i) : bars.GetVolume(i)),
                    };
                    if (rows.Count == 0) firstUs = row.BarUtcUs;
                    lastUs = row.BarUtcUs;
                    rows.Add(row);
                }
            }

            if (rows.Count == 0)
                throw new HistoryRefused(
                    "NO_DATA",
                    "no ticks for " + query.Instrument + " " + query.Contract + " in "
                    + query.Start.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture)
                    + ".." + query.End.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture)
                    + " (" + daysEmpty + " days without data)");

            bool truncated = daysEmpty > 0;
            string note = "BarsRequest tick=1, " + rows.Count + " ticks from " + daysWithData
                          + " days, " + daysEmpty + " days without data";
            if (skipped > 0) note += ", " + skipped + " ticks without a price skipped";
            if (ausserhalb > 0) note += ", " + ausserhalb + " ticks outside the window dropped";

            _log("history: " + query.Instrument + " " + query.Contract + " tick "
                 + query.Start.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture)
                 + ".." + query.End.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture)
                 + " → " + rows.Count + " ticks (" + daysEmpty + " days empty)");

            return new HistoryBatch
            {
                Rows = rows,
                Truncated = truncated,
                Source = "BarsRequest",
                Note = note,
            };
        }

        // -- Request and resolution -----------------------------------------------

        /// <summary>
        /// Issue a `BarsRequest` and wait for the response. NT8 responds
        /// asynchronously on its own thread; without waiting the frame would be empty, and
        /// without a cap the pipe thread would hang forever.
        /// </summary>
        private Bars RequestBars(Instrument instrument, BarsPeriod period, DateTime from, DateTime to,
                                 int timeoutSeconds, HistoryQuery query)
        {
            Bars bars = null;
            string failure = null;
            using (var done = new ManualResetEventSlim(false))
            {
                var request = new BarsRequest(instrument, from, to) { BarsPeriod = period };
                request.Request((r, error, text) =>
                {
                    try
                    {
                        if (error != ErrorCode.NoError)
                        {
                            failure = error + " " + text;
                            return;
                        }
                        bars = r.Bars;
                    }
                    catch (Exception ex)
                    {
                        failure = ex.GetType().Name + ": " + ex.Message;
                    }
                    finally
                    {
                        done.Set();
                    }
                });

                if (!done.Wait(TimeSpan.FromSeconds(timeoutSeconds)))
                    throw new HistoryRefused(
                        "NO_DATA",
                        "NinjaTrader did not answer the BarsRequest for "
                        + query.Instrument + " " + query.Contract + " within "
                        + timeoutSeconds + " s");
            }

            if (failure != null)
                throw new HistoryRefused("NO_DATA", "BarsRequest refused: " + failure);
            if (bars == null)
                throw new HistoryRefused("NO_DATA", "BarsRequest returned no series");
            return bars;
        }

        private Instrument Resolve(HistoryQuery query)
        {
            string contract = (query.Contract ?? "").Trim();
            string instrument = (query.Instrument ?? "").Trim();
            //: Two allowed spellings: contract alone (``ES 12-26``) or
            //: root + contract (``ES`` + ``ES 12-26``). Both are tried,
            //: and what cannot be resolved is rejected NAMED.
            foreach (string name in new[] { contract, instrument + " " + contract, instrument })
            {
                string trimmed = (name ?? "").Trim();
                if (trimmed.Length == 0) continue;
                try
                {
                    Instrument found = Instrument.GetInstrument(trimmed)
                                       ?? Instrument.GetInstrument(trimmed, false)
                                       ?? Instrument.GetInstrument(trimmed, true);
                    if (found != null) return found;
                }
                catch (Exception ex)
                {
                    _log("history: instrument " + trimmed + " not resolvable: " + ex.Message);
                }
            }
            return null;
        }

        private static DateTime FromUnixMicros(long us)
        {
            return new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc).AddTicks(us * 10L);
        }

        /// <summary>Length of a candle in microseconds — for the edge tolerance of
        /// ``truncated``.</summary>
        private static long PeriodUs(HistoryQuery query)
        {
            if (query.Kind == HistoryKind.Day) return 24L * 3600 * 1000000;
            string text = (query.Timeframe ?? "").Trim();
            if (text.Length >= 2)
            {
                char unit = char.ToLowerInvariant(text[text.Length - 1]);
                int value;
                if (int.TryParse(text.Substring(0, text.Length - 1), NumberStyles.Integer,
                                 CultureInfo.InvariantCulture, out value) && value > 0)
                {
                    if (unit == 's') return value * 1000000L;
                    if (unit == 'm') return value * 60L * 1000000;
                    if (unit == 'h') return value * 3600L * 1000000;
                    if (unit == 'd') return value * 86400L * 1000000;
                }
            }
            return 60L * 1000000;
        }

        /// <summary>
        /// Volume as an integer. NT8 types the return value differently per version
        /// (`int`/`double` depending on bar type) — `Convert.ToDouble` makes it
        /// a type that matches exactly one of the two `Math.Round` overloads,
        /// instead of letting the compiler choose between `double` and `decimal`
        /// (CS0121 measured on the target system).
        /// </summary>
        private static long AlsGanzzahl(object wert)
        {
            return (long)Math.Round(Convert.ToDouble(wert, CultureInfo.InvariantCulture));
        }

        /// <summary>`1m` / `5m` / `1h` / `1D` → NT8 period. No guessing: unknown ⇒ null.</summary>
        private static BarsPeriod PeriodFor(HistoryQuery query)
        {
            if (query.Kind == HistoryKind.Day)
                return new BarsPeriod { BarsPeriodType = BarsPeriodType.Day, Value = 1 };

            string text = (query.Timeframe ?? "").Trim();
            if (text.Length < 2) return null;
            int value;
            if (!int.TryParse(text.Substring(0, text.Length - 1), NumberStyles.Integer,
                               CultureInfo.InvariantCulture, out value) || value <= 0)
                return null;
            switch (text[text.Length - 1])
            {
                case 'm': return new BarsPeriod { BarsPeriodType = BarsPeriodType.Minute, Value = value };
                case 'h': return new BarsPeriod { BarsPeriodType = BarsPeriodType.Minute, Value = value * 60 };
                case 'D': return new BarsPeriod { BarsPeriodType = BarsPeriodType.Day, Value = value };
                case 'W': return new BarsPeriod { BarsPeriodType = BarsPeriodType.Week, Value = value };
                case 'M': return new BarsPeriod { BarsPeriodType = BarsPeriodType.Month, Value = value };
                default: return null;
            }
        }
    }
}
