// Die NT8-Hälfte von OB-06: ein Preis, ein Zeitstempel, sonst nichts.
//
// Warum `BarsRequest` mit Tick-Periode und nicht `Instrument.MarketData`: ein
// Marktdaten-Abo liefert Bid/Ask nur, wenn der Anbieter eines hat — und ohne Abo
// gar nichts. Ein `BarsRequest` ist der billige, immer vorhandene Weg zu „was war
// der letzte Preis" und trägt seinen eigenen Zeitstempel mit. Genau der wird
// gesendet; das Alter des Preises rechnet der Agent aus zwei Draht-Zahlen und
// nicht aus seiner Uhr.
//
// Was hier ABSICHTLICH nicht passiert: Bid/Ask schätzen, den letzten Preis
// „auffrischen" oder einen Snapshot wiederholen, bis er frisch aussieht. Ein
// veralteter Preis ist eine Information; ein geglätteter ist eine Falschaussage.

using System;
using System.Globalization;
using System.Threading;
using NinjaTrader.Cbi;
using NinjaTrader.Data;
using QrilConnector.Core;

namespace QrilConnector.Nt8
{
    /// <summary>Liest den letzten handelbaren Preis eines Kontrakts als Snapshot.</summary>
    public sealed class Nt8QuoteSource : IQuoteSource
    {
        /// <summary>Ein Tick-Abruf ist klein; 15 s sind grosszügig und halten das Rohr frei.</summary>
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

            //: Bid/Ask bleiben leer. Dieses Add-on haelt fuer dieses Instrument kein
            //: Buch-Abo; ein Wert hier waere erfunden. Der Agent zeigt „not reported".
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
