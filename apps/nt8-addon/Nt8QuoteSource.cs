// The NT8 half of OB-06: one price, one timestamp, nothing else.
//
// Why `BarsRequest` with tick period and not `Instrument.MarketData`: a
// market data subscription delivers Bid/Ask only if the provider has one — and without a
// subscription nothing at all. A `BarsRequest` is the cheap, always available way to "what was
// the last price" and carries its own timestamp. Exactly that is
// sent; the age of the price is computed by the agent from two wire numbers and
// not from its clock.
//
// What deliberately does NOT happen here: estimating Bid/Ask, "refreshing" the last price
// or repeating a snapshot until it looks fresh. A
// stale price is information; a smoothed one is a false statement.

using System;
using System.Globalization;
using System.Threading;
using NinjaTrader.Cbi;
using NinjaTrader.Data;
using QrilConnector.Core;

namespace QrilConnector.Nt8
{
    /// <summary>Reads the last tradable price of a contract as a snapshot.</summary>
    public sealed class Nt8QuoteSource : IQuoteSource
    {
        /// <summary>A tick request is small; 15 s is generous and keeps the pipe free.</summary>
        private const int TimeoutSeconds = 15;

        private readonly Action<string> _log;

        public Nt8QuoteSource(Action<string> log)
        {
            _log = log ?? (_ => { });
        }

        public QuoteSnapshot Read(QuoteRequest request)
        {
            Instrument instrument = Resolve(request);
            if (instrument == null)
                throw new HistoryRefused(
                    "NOT_SUPPORTED",
                    "NinjaTrader does not know the instrument "
                    + (request.Instrument + " " + request.Contract).Trim() + "; nothing was guessed");

            Bars bars = LastTickBar(instrument, request);
            if (bars == null || bars.Count == 0)
                throw new HistoryRefused(
                    "NO_DATA",
                    "no price for " + request.Instrument + " " + request.Contract
                    + " within " + TimeoutSeconds + " s — the platform has no recent tick");

            int index = bars.Count - 1;
            BarsSeries series = bars.BarsSeries;
            double price = series != null ? series.GetClose(index) : bars.GetClose(index);
            if (price <= 0)
                throw new HistoryRefused(
                    "NO_DATA",
                    "the platform's newest bar for " + request.Instrument + " " + request.Contract
                    + " carries no price");

            DateTime time = series != null ? series.GetTime(index) : bars.GetTime(index);
            long lastUs = HistoryWire.ToUnixMicros(time.ToUniversalTime());
            long takenUs = HistoryWire.ToUnixMicros(DateTime.UtcNow);

            //: Bid/Ask remain empty. This add-on holds no book subscription for this
            //: instrument; a value here would be invented. The agent shows "not reported".
            return new QuoteSnapshot
            {
                Instrument = request.Instrument,
                Contract = request.Contract,
                Last = HistoryWire.Price(price),
                LastUtcUs = lastUs,
                TakenUtcUs = takenUs,
                Bid = null,
                Ask = null,
                Source = "BarsRequest",
            };
        }

        private Bars LastTickBar(Instrument instrument, QuoteRequest request)
        {
            Bars bars = null;
            string failure = null;
            using (var done = new ManualResetEventSlim(false))
            {
                var period = new BarsPeriod { BarsPeriodType = BarsPeriodType.Tick, Value = 1 };
                var request_ = new BarsRequest(instrument, 1) { BarsPeriod = period };
                request_.Request((r, error, text) =>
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
                if (!done.Wait(TimeSpan.FromSeconds(TimeoutSeconds)))
                {
                    _log("quote: no answer for " + request.Instrument + " " + request.Contract
                         + " within " + TimeoutSeconds + " s");
                    return null;
                }
            }
            if (failure != null)
                _log("quote: BarsRequest refused: " + failure);
            return bars;
        }

        private Instrument Resolve(QuoteRequest request)
        {
            string contract = (request.Contract ?? "").Trim();
            string instrument = (request.Instrument ?? "").Trim();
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
                    _log("quote: instrument " + trimmed + " not resolvable: " + ex.Message);
                }
            }
            return null;
        }
    }
}
