// QrilConnector.Nt8 — the binding to NinjaTrader 8.
//
// VERIFICATION BASIS (not assumed, read on the target system on 22.10.2026 via
// reflection; NT8 8.1.8.4, NinjaTrader.Core in the bin folder):
//   * Cbi.Account: All, Name, Provider, ConnectionStatus, AccountStatus,
//     Events OrderUpdate / ExecutionUpdate / PositionUpdate / AccountItemUpdate,
//     CreateOrder(Instrument, OrderAction, OrderType, TimeInForce, int qty,
//                 double limit, double stop, string oco, string name, CustomOrder),
//     Submit(IEnumerable<Order>), Cancel, Change
//   * Cbi.Order: OrderId, ClientId, Name, OrderState, Filled, AverageFillPrice,
//     Quantity, LimitPrice, StopPrice, Instrument, OrderAction, OrderType
//   * Cbi.Instrument: GetInstrument(string, bool), FullName, Exchange,
//     Event MarketDataUpdate -> Data.MarketDataEventArgs
//     (Bid, Ask, Last, Price, Volume, Time, MarketDataType, Instrument)
//   * Data.BarsRequest: new BarsRequest(Instrument, int barsBack),
//     BarsPeriod, Request(Action<BarsRequest, ErrorCode, string>),
//     Update -> Data.BarsUpdateEventArgs (BarsSeries, MinIndex, MaxIndex)
//   * Data.BarsSeries: GetOpen/GetHigh/GetLow/GetClose/GetVolume/GetTime(int)
//   * Data.BarsPeriod: BarsPeriodType + Value (Setters)
//   * Enums: OrderState (16 values), OrderAction (Buy/BuyCover/Sell/SellShort),
//     OrderType (Limit/Market/MIT/StopLimit/StopMarket), TimeInForce (Day/Gtc/Ioc/Opg/Gtd),
//     MarketDataType (Ask/Bid/Last/...), BarsPeriodType (Tick/Second/Minute/Day/...)
//
// Everything that does NOT depend on NT8 lives in QrilConnector.Core and is built
// and tested there. This file only translates.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text.Json.Nodes;
using NinjaTrader.Cbi;
using NinjaTrader.Data;
using QrilConnector.Core;

namespace QrilConnector.Nt8
{
    /// <summary>The NT8 → QRIL bridge. Implements <see cref="IHostAdapter"/>.</summary>
    public sealed class Nt8HostAdapter : IHostAdapter, IDisposable
    {
        private readonly Action<string> _log;
        private readonly List<Account> _konten = new List<Account>();
        private readonly Dictionary<string, Instrument> _instrumente = new Dictionary<string, Instrument>();
        private readonly Dictionary<string, BarsRequest> _requests = new Dictionary<string, BarsRequest>();
        //: Pure real-time subscriptions (tick period). Separate from ``_requests``: these
        //: requests carry NO history and do not hang off the update handler.
        private readonly Dictionary<string, BarsRequest> _tickAbos = new Dictionary<string, BarsRequest>();
        private readonly HashSet<string> _abonniert = new HashSet<string>(StringComparer.Ordinal);
        //: Identifier → order object as NT8 returns it to us after ``Submit``.
        //: Searching via ``Account.All`` alone was unreliable (finding E7:
        //: ``modify`` failed with "Order nicht gefunden" even though the order was
        //: live): ``Account.Orders`` is filtered per account and a freshly
        //: submitted order is not necessarily there immediately. This map
        //: is NOT a second order state — it only holds the reference that NT8
        //: requires for changing/canceling.
        private readonly Dictionary<string, Order> _orders =
            new Dictionary<string, Order>(StringComparer.Ordinal);
        //: Same identifier → account, because ``Account.Cancel/Change`` needs the account
        //: and ``Order`` does not carry it reliably.
        private readonly Dictionary<string, Account> _orderKonto =
            new Dictionary<string, Account>(StringComparer.Ordinal);

        //: The order guard (audit S1–S4, S6). Sits BEFORE every submit, not beside it:
        //: a guard that can also be skipped is not a boundary. The
        //: default state is "everything off" — a running add-on must not be
        //: able to send orders for that reason alone.
        private readonly OrderGuard _wache = new OrderGuard(OrderGuardPolicy.FailClosed());

        /// <summary>Configuration of the order guard (allowlist, limits, approval).</summary>
        public OrderGuard Wache => _wache;

        //: Where the guard gets its limits: from the AGENT's policy file.
        //: The add-on only reads it — it is written by `qrconnect guard write`.
        //: That gives exactly one place where order dispatch is approved, and
        //: it is a file with path, checksum and diff.
        private readonly OrderPolicyWatcher _policyWatcher = new OrderPolicyWatcher();
        private OrderPolicyLoad _policy = OrderPolicyLoad.Missing(OrderPolicyFile.DefaultPath());

        /// <summary>Last-read policy (state, path, error) — for diagnostics and UI.</summary>
        public OrderPolicyLoad Policy => _policy;

        /// <summary>Re-read the policy file and apply it to the existing guard.</summary>
        public OrderPolicyLoad ReloadPolicy()
        {
            PolicyAnwenden(OrderPolicyFile.Load(_policyWatcher.Path));
            return _policy;
        }

        private void PolicyAnwenden(OrderPolicyLoad geladen)
        {
            if (geladen == null) return;
            _policy = geladen;
            //: fail-closed: a broken file switches off; it does not let "almost anything" through.
            _wache.UpdatePolicy(geladen.Ok ? geladen.Policy : OrderGuardPolicy.FailClosed());
            string zeile = "Orderwache: policy " + geladen.Status + " (" + geladen.Path + ")";
            if (geladen.Ok)
                zeile += " enabled=" + (geladen.Policy.Enabled ? "ja" : "nein") +
                         " dry_run=" + (geladen.Policy.DryRun ? "ja" : "nein") +
                         " konten=" + geladen.Policy.AllowedAccounts.Count;
            else if (geladen.Errors.Count > 0)
                zeile += " — " + string.Join("; ", geladen.Errors);
            _log(zeile);
        }
        private readonly object _sync = new object();

        private bool _statusGebunden;

        //: How many 1m candles NT8 delivers as HISTORY on subscription.
        //:
        //: Why this exists (measured 22.10.): with ``1`` exactly ONE candle arrives
        //: (``Historie geladen (1 Bars)``), and every gap in the store remains forever
        //: — the chart then shows a torn series (measured: 500
        //: minutes with 334 missing, 40 gaps, largest 71 min). With a
        //: window NT8 backfills on connect what IT ITSELF has.
        //: Deliberately no 500 window as default: with 500 bars NT8 replayed the
        //: tick backlog (event time ran 0.79x against the clock, offset 452 s).
        public int HistoryBars = 1;

        //: Outputs into the connector. Set by the add-on.
        public Action<string, string, decimal, decimal, DateTime> OnTick;      // instrument, side, price, quantity, time
        public Action<string, string, DateTime, decimal, decimal, decimal, decimal, decimal, bool> OnBar;
        //: account, id, status, filled, avg, venueOrderId, instrument,
        //: orderType, limitPrice, stopPrice, side, qty
        //: ``kennung`` is the order name — only if missing, the OrderId (see OnOrderUpdate).
        //: Order type/price/side/quantity did NOT arrive until 2026-10-26: in the monitor
        //: they showed "—", and the chart could not draw an open limit/stop order
        //: because the price was missing. NT8 knows all five on the order object.
        public Action<string, string, string, decimal, decimal, string, string, string, decimal?, decimal?, string, decimal?, string> OnOrderState;
        public Action<string, string, string, decimal, decimal, DateTime> OnFill;
        //: account, fillId, instrument, side, quantity, price, time, commission — the
        //: execution as a journal row (also for manual orders that did NOT go
        //: through QRIL). Without this output there would be no automatic journal.
        public Action<string, string, string, string, decimal, decimal, DateTime, decimal?> OnAccountTrade;
        //: account, instrument, quantity (signed), avg, point value, tick —
        //: point value/tick come from the MasterInstrument: without them QRIL cannot
        //: compute risk/reward and PnL in currency (only in points).
        public Action<string, string, decimal, decimal, decimal?, decimal?, string, string> OnPosition;
        //: FULL SNAPSHOT (P0-WP2 stage 2.3): account, snapshotId, takenAt (NT8 time),
        //: complete, positions[], flatInstruments[], connectionStatus, error.
        //: ``complete = false`` means: the capture failed — the
        //: receiver must derive NOTHING from it (no "flat", no "0").
        public Action<string, string, DateTime, bool, JsonArray, JsonArray, string, string, DateTime, DateTime> OnPositionsSnapshot;
        //: Full order snapshot (package 4): complete, orders[], connectionStatus,
        //: error, takenFrom, takenTo. The fourth witness alongside OrderUpdate,
        //: ExecutionUpdate and the server's ledger.
        public Action<string, string, DateTime, bool, JsonArray, string, string, DateTime, DateTime> OnOrdersSnapshot;
        public Action<string, string, decimal, string, string> OnAccount;
        //: History import (jobId, chunkNo, instrumentId, records).
        public Action<string, int, string, JsonArray> OnHistChunk;
        public Action<string, string, string, int> OnHistDone;   // jobId, state, error, chunks
        /// <summary>Heartbeat per day: the server watchdog measures work, not ticks.</summary>
        public Action<string, string> OnHistProgress;

        public Nt8HostAdapter(Action<string> log)
        {
            _log = log ?? (_ => { });
            //: Read once at startup: an existing policy applies immediately, a missing
            //: or broken one keeps everything off (fail-closed).
            PolicyAnwenden(_policyWatcher.Poll());
        }

        public string Platform => "ninjatrader";

        public string HostVersion
        {
            get
            {
                try
                {
                    var v = typeof(Account).Assembly.GetName().Version;
                    return v == null ? "unbekannt" : v.ToString();
                }
                catch { return "unbekannt"; }
            }
        }

        /// <summary>Account discovery: what NT8 actually carries (not what we hope).</summary>
        public IEnumerable<string> Accounts
        {
            get
            {
                var namen = new List<string>();
                try { foreach (Account a in Account.All) namen.Add(a.Name); }
                catch (Exception ex) { _log("Konten nicht lesbar: " + ex.Message); }
                return namen;
            }
        }

        /// <summary>
        /// Root symbols (roots) that this platform CAN deliver.
        ///
        /// **Why via <c>MasterInstrument.All</c> and not via
        /// <c>Instrument.All</c>:** the latter contains every contract ever created
        /// (measured 24.10.2026: 32,365 entries) — unusable as a chart
        /// picker. The master is the tradable symbol; <see cref="Resolve"/>
        /// resolves the matching contract on subscription so that
        /// the roll (GC 12-26 → GC 02-27) does not go stale in a static list.
        /// Only instruments that have a data provider configured
        /// (measured: 385 of 1,874 futures) — the rest is dead weight.
        /// </summary>
        public IEnumerable<string> AvailableInstruments
        {
            get
            {
                var aus = new List<string>();
                var gesehen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
                try
                {
                    foreach (MasterInstrument m in MasterInstrument.All)
                    {
                        try
                        {
                            if (m == null || m.InstrumentType != InstrumentType.Future) continue;
                            if (m.ProviderNames == null || m.ProviderNames.Length == 0) continue;
                            string root = m.Name;
                            if (string.IsNullOrEmpty(root) || !gesehen.Add(root)) continue;
                            aus.Add(root);
                        }
                        catch (Exception) { /* one unreadable master must not tip the list */ }
                    }
                }
                catch (Exception ex) { _log("Instrumentenliste nicht lesbar: " + ex.Message); }
                aus.Sort(StringComparer.OrdinalIgnoreCase);
                return aus;
            }
        }

        // ── Lifecycle ─────────────────────────────────────────────

        /// <summary>
        /// Executions of an account — from NT8's account history.
        /// </summary>
        /// <remarks>
        /// <b>Why via reflection:</b> <c>Account.Executions</c> is not in the
        /// reflection dump from 22.10.2026. On 24.10. it was re-measured on the
        /// target system (Collection&lt;Execution&gt; with ExecutionId,
        /// Instrument, Order, MarketPosition, Quantity, Price, Time, Commission)
        /// — reflection stays anyway, because on a different NT8 build it does
        /// not break but writes the reason to the log.
        /// </remarks>
        public IEnumerable<AccountTrade> ReadAccountTrades(string accountId, DateTime? from, DateTime? to)
        {
            var aus = new List<AccountTrade>();
            Account konto = null;
            try
            {
                foreach (Account a in Account.All)
                    if (a.Name == accountId) { konto = a; break; }
            }
            catch (Exception ex) { _log("Kontohistorie: Konten nicht lesbar: " + ex.Message); }
            if (konto == null)
            {
                _log("Kontohistorie: Konto " + accountId + " nicht gefunden");
                return aus;
            }

            object liste = null;
            try
            {
                // How far NT8 retains executions (conservative default).
                // Without this the collection often only reaches back to the last restart.
                var lb = konto.GetType().GetProperty("LookbackDaysExecutions");
                if (lb != null && lb.CanWrite)
                {
                    lb.SetValue(konto, 30, null);
                    _log("Kontohistorie: LookbackDaysExecutions auf 30 gesetzt");
                }
                var prop = konto.GetType().GetProperty("Executions");
                if (prop == null)
                {
                    _log("Kontohistorie: NT8 führt kein Account.Executions — "
                         + "Historie kann dieser Add-on nicht lesen (Live-Fills kommen weiter)");
                    return aus;
                }
                liste = prop.GetValue(konto, null);
            }
            catch (Exception ex)
            {
                _log("Kontohistorie: Account.Executions nicht lesbar: " + ex.Message);
                return aus;
            }
            var aufzaehlung = liste as System.Collections.IEnumerable;
            if (aufzaehlung == null) return aus;

            foreach (object e in aufzaehlung)
            {
                try
                {
                    DateTime zeit = ZeitProp(e, "Time");
                    if (from.HasValue && zeit < from.Value) continue;
                    if (to.HasValue && zeit > to.Value) continue;
                    string kennung = TextProp(e, "ExecutionId") ?? TextProp(e, "Id") ?? TextProp(e, "Name");
                    if (string.IsNullOrEmpty(kennung)) continue;
                    object inst = Prop(e, "Instrument");
                    string seite = SeiteProp(e);
                    if (string.IsNullOrEmpty(seite)) continue;
                    aus.Add(new AccountTrade
                    {
                        TradeId = kennung,
                        AccountId = accountId,
                        InstrumentId = inst == null ? "" : InstrumentId(inst as Instrument),
                        Side = seite,
                        Quantity = ZahlProp(e, "Quantity"),
                        Price = ZahlProp(e, "Price"),
                        Time = zeit,
                        Commission = ZahlPropOrNull(e, "Commission")
                    });
                }
                catch (Exception ex) { _log("Kontohistorie: Ausführung nicht lesbar: " + ex.Message); }
            }
            aus.Sort((x, y) => x.Time.CompareTo(y.Time));
            _log("Kontohistorie " + accountId + ": " + aus.Count + " Ausführungen gelesen");
            if (aus.Count == 0)
                _log("Kontohistorie " + accountId + ": NT8 hält für dieses Konto nichts vor "
                     + "(Sammlung deckt nur die laufende Sitzung/den Lookback ab); "
                     + "der Erstbestand kommt aus der NT8-Datenbank (scripts/nt8_db_backfill.py)");
            return aus;
        }

        private static object Prop(object o, string name)
        {
            if (o == null) return null;
            try
            {
                var p = o.GetType().GetProperty(name);
                return p == null ? null : p.GetValue(o, null);
            }
            catch { return null; }
        }

        private static string TextProp(object o, string name)
        {
            object v = Prop(o, name);
            return v == null ? null : Convert.ToString(v, CultureInfo.InvariantCulture);
        }

        private static decimal ZahlProp(object o, string name)
        {
            object v = Prop(o, name);
            if (v == null) return 0m;
            try { return Convert.ToDecimal(v, CultureInfo.InvariantCulture); }
            catch { return 0m; }
        }

        private static decimal? ZahlPropOrNull(object o, string name)
        {
            object v = Prop(o, name);
            if (v == null) return null;
            try { return Convert.ToDecimal(v, CultureInfo.InvariantCulture); }
            catch { return null; }
        }

        private static DateTime ZeitProp(object o, string name)
        {
            object v = Prop(o, name);
            if (v is DateTime d) return d;
            return DateTime.MinValue;
        }

        /// <summary>Buy/sell from <c>MarketPosition</c> or <c>OrderAction</c>.</summary>
        private static string SeiteProp(object ausfuehrung)
        {
            // Order of precedence by reliability: the ORDER action says what
            // was done (Buy/Sell/SellShort/BuyToCover). ``MarketPosition``
            // alone is NOT enough: on an exit it says "Flat", and
            // "Flat" does not reveal whether it was bought or sold. That is exactly
            // where the first version failed (24.10.: history read, but 0
            // fills, because every execution without a side was discarded).
            object aktion = Prop(ausfuehrung, "OrderAction");
            if (aktion == null)
            {
                object order = Prop(ausfuehrung, "Order");
                if (order != null) aktion = Prop(order, "OrderAction");
            }
            if (aktion != null)
            {
                string a = aktion.ToString();
                if (a == "Buy" || a == "BuyToCover") return "BUY";
                if (a == "Sell" || a == "SellShort") return "SELL";
            }
            object pos = Prop(ausfuehrung, "MarketPosition");
            if (pos != null)
            {
                string p = pos.ToString();
                if (p == "Long") return "BUY";
                if (p == "Short") return "SELL";
            }
            // Without a side a fill is worthless in the journal — do not guess.
            return "";
        }

        /// <summary>Order type as a QRIL identifier (empty = unknown).</summary>
        private static string OrdertypProp(object order)
        {
            object t = Prop(order, "OrderType");
            if (t == null) return "";
            string s = t.ToString();
            if (s.IndexOf("StopLimit", StringComparison.OrdinalIgnoreCase) >= 0) return "STOP_LIMIT";
            if (s.IndexOf("Stop", StringComparison.OrdinalIgnoreCase) >= 0) return "STOP";
            if (s.IndexOf("Limit", StringComparison.OrdinalIgnoreCase) >= 0) return "LIMIT";
            if (s.IndexOf("Market", StringComparison.OrdinalIgnoreCase) >= 0) return "MARKET";
            return "";
        }

        /// <summary>Point value, tick size and expiry from the instrument (null = unknown).
        ///
        /// ``Instrument.Expiry`` is the expiry of the CONTRACT (not the symbol);
        /// for stocks/indices/CFDs that field is ``DateTime.MinValue`` — then it stays
        /// unknown instead of claiming a date. ``GetNextExpiry`` returns
        /// the next expiry after the current one; that way QRIL knows the roll
        /// broker-confirmed and not only from MEI rule calculation.
        /// </summary>
        private static void Kontraktgroessen(Instrument inst, out decimal? punktwert, out decimal? tick,
                                             out string expiry, out string nextExpiry)
        {
            punktwert = null;
            tick = null;
            expiry = null;
            nextExpiry = null;
            if (inst == null) return;
            try
            {
                MasterInstrument m = inst.MasterInstrument;
                if (m == null) return;
                try { punktwert = Convert.ToDecimal(m.PointValue, CultureInfo.InvariantCulture); } catch { }
                try { tick = Convert.ToDecimal(inst.MasterInstrument.TickSize, CultureInfo.InvariantCulture); } catch { }
                try
                {
                    if (inst.Expiry != DateTime.MinValue)
                    {
                        expiry = inst.Expiry.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture);
                        DateTime naechster = m.GetNextExpiry(inst.Expiry.AddDays(1));
                        if (naechster != DateTime.MinValue && naechster > inst.Expiry)
                            nextExpiry = naechster.ToString("yyyy-MM-dd", CultureInfo.InvariantCulture);
                    }
                }
                catch { }
            }
            catch { }
        }

        /// <summary>Report the ENTIRE position set of an account.
        ///
        /// ``PositionUpdate`` only fires on CHANGE. After a reconnect
        /// QRIL therefore knew no open position any more (measured 2026-10-26:
        /// the only position row was 2.6 days old), and the chart drew
        /// a position that no longer existed. Hence on binding the account and on
        /// every new broker connection the whole set is sent out.
        /// </summary>
        /// <summary>Heartbeat for the position snapshot (30 s) — see <see cref="PositionenMelden"/>.
        /// </summary>
        private System.Threading.Timer _positionsTakt;

        //: Session id of this adapter's life. Every reconnect creates a
        //: new adapter — so "which snapshot belongs to which
        //: connection" can be answered without guesswork.
        private readonly string _sitzung = Guid.NewGuid().ToString("N").Substring(0, 8);
        //: Monotonic per adapter. Two snapshots must never carry the same id,
        //: even if they were read in the same millisecond.
        private long _snapshotZaehler;
        //: Last REPORTED open instruments per account — basis for
        //: ``flat_instruments`` ("was open, is now gone" ⇒ explicitly flat).
        private readonly Dictionary<string, HashSet<string>> _zuletztOffen =
            new Dictionary<string, HashSet<string>>(StringComparer.OrdinalIgnoreCase);
        //: Time of the last SENT snapshot per account (stale protection).
        private readonly Dictionary<string, DateTime> _zuletztBestand =
            new Dictionary<string, DateTime>(StringComparer.OrdinalIgnoreCase);
        private readonly object _bestandSync = new object();

        /// <summary>Report the snapshot of all bound accounts (heartbeat, 30 s).</summary>
        private void PositionenTakt()
        {
            try
            {
                Account[] kopie;
                lock (_sync) { kopie = new Account[_konten.Count]; _konten.CopyTo(kopie); }
                foreach (Account a in kopie) PositionenMelden(a);
            }
            catch (Exception ex) { _log("Positionsbestand (Takt) nicht lesbar: " + ex.Message); }
        }

        /// <summary>
        /// Report an account's position set as a FULL SNAPSHOT (stage 2.3).
        ///
        /// Three statements that the single report lacks and without which "position 0"
        /// cannot be proven:
        /// <list type="bullet">
        /// <item><c>complete</c> — only <c>true</c> if the loop over
        /// <c>Account.Positions</c> ran WITHOUT ERROR and every row had an
        /// instrument. Every exception sets <c>false</c> + error text; it
        /// is no longer merely logged.</item>
        /// <item><c>flat_instruments</c> — instruments that were open in the
        /// previous snapshot and are now missing, plus rows with quantity 0. "Missing"
        /// means "flat" only when the snapshot is complete.</item>
        /// <item><c>snapshot_id</c>/<c>taken_at</c> — account + session + counter +
        /// NT8 time. Without them a late snapshot is not recognizable as such
        /// and could overwrite a newer one.</item>
        /// </list>
        /// </summary>
        private void PositionenMelden(Account a)
        {
            if (a == null) return;
            var senke = OnPositionsSnapshot;
            if (senke == null) return;                 // old core without snapshot frame

            // Capture window (task A): start and end of READING, not
            // just a point in time. Only this makes a fill "during capture"
            // distinguishable from "after" — it must not count twice.
            DateTime takenFrom = DateTime.UtcNow;
            DateTime takenAt = takenFrom;
            var zeilen = new JsonArray();
            var flach = new JsonArray();
            var fehler = new List<string>();
            var jetztOffen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            bool vollstaendig = true;
            string status = string.Empty;
            try { status = a.ConnectionStatus.ToString(); }
            catch { status = "Unbekannt"; }

            try
            {
                foreach (Position p in a.Positions)
                {
                    if (p == null || p.Instrument == null)
                    {
                        // A position without an instrument CANNOT be skipped:
                        // it could be the only open one. The snapshot is
                        // therefore incomplete — and that is stated.
                        vollstaendig = false;
                        fehler.Add("Position ohne Instrument");
                        continue;
                    }
                    string inst = InstrumentId(p.Instrument);
                    decimal qty = p.MarketPosition == MarketPosition.Long ? (decimal)p.Quantity
                                : p.MarketPosition == MarketPosition.Short ? -(decimal)p.Quantity : 0m;
                    decimal? pv, tk;
                    string verfall, naechsterVerfall;
                    Kontraktgroessen(p.Instrument, out pv, out tk,
                                     out verfall, out naechsterVerfall);
                    var z = new JsonObject
                    {
                        ["instrument_id"] = inst,
                        ["qty"] = Protocol.Dec(qty),
                        ["avg_price"] = Protocol.Dec((decimal)p.AveragePrice)
                    };
                    if (pv.HasValue) z["point_value"] = Protocol.Dec(pv.Value);
                    if (tk.HasValue) z["tick_size"] = Protocol.Dec(tk.Value);
                    if (!string.IsNullOrEmpty(verfall)) z["expiry"] = verfall;
                    if (!string.IsNullOrEmpty(naechsterVerfall)) z["next_expiry"] = naechsterVerfall;
                    zeilen.Add(z);
                    if (qty != 0m) jetztOffen.Add(inst);
                    // JsonValue.Create instead of implicit conversion: a JsonValue created
                    // via a collection initializer is
                    // "customized" and fails on serialization with
                    // fresh JsonSerializerOptions (measured 28.10. in SelfTest).
                    // ``Add(string)`` would have done exactly that.
                    else flach.Add(JsonValue.Create(inst));   // explicitly flat row
                }
            }
            catch (Exception ex)
            {
                // Previously: log only. Now part of the statement — the snapshot is
                // incomplete and must not delete any position.
                vollstaendig = false;
                fehler.Add(ex.GetType().Name + ": " + ex.Message);
                _log("Positionsbestand unvollständig (" + a.Name + "): " + ex.Message);
            }

            DateTime takenTo = DateTime.UtcNow;
            string konto = a.Name ?? string.Empty;
            lock (_bestandSync)
            {
                HashSet<string> vorher;
                if (!_zuletztOffen.TryGetValue(konto, out vorher)) vorher = null;
                if (vollstaendig && vorher != null)
                {
                    // "was open, is now gone" ⇒ flat. ONLY with a complete
                    // snapshot: otherwise a torn capture would be flicker.
                    foreach (string i in vorher)
                        if (!jetztOffen.Contains(i)) flach.Add(JsonValue.Create(i));
                }
                DateTime letzter;
                if (_zuletztBestand.TryGetValue(konto, out letzter) && takenAt < letzter)
                {
                    // Late snapshot (timer overtake): do NOT send. An
                    // older state must not overwrite a newer one.
                    _log("Positionsbestand verworfen (älter als der gesendete) " + konto);
                    return;
                }
                long nr = ++_snapshotZaehler;
                string snapshotId = konto + "-" + _sitzung + "-" + nr.ToString(CultureInfo.InvariantCulture)
                    + "-" + takenAt.ToString("yyyyMMdd'T'HHmmssfff'Z'", CultureInfo.InvariantCulture);
                string fehlerText = fehler.Count == 0 ? null : string.Join(" | ", fehler);
                senke(konto, snapshotId, takenAt, vollstaendig, zeilen, flach, status,
                      fehlerText, takenFrom, takenTo);
                // Log duration too: a capture that takes longer than
                // KONSISTENZ_MAX_S (2 s) counts as inconsistent
                // server-side and justifies no state.
                double dauerMs = (takenTo - takenFrom).TotalMilliseconds;
                if (dauerMs > 2000.0)
                    _log("Positionsbestand dauerte " + dauerMs.ToString("0", CultureInfo.InvariantCulture)
                         + " ms — als inkonsistent markiert");
                _zuletztBestand[konto] = takenAt;
                if (vollstaendig) _zuletztOffen[konto] = jetztOffen;
            }
        }

        // ── Order snapshot (package 4 of the NT8 contract) ───────────────────
        // ``OrderUpdate`` only fires on CHANGE. If a message is lost
        // (transport, discard, restart), the order stays UNKNOWN
        // in QRIL forever — on the target system 03.12.2026: 76 orders. The snapshot from
        // ``Account.Orders`` is the fourth witness: it says what LIES at the market.
        //: Heartbeat for the order snapshot (300 s). More frequent would be load without new
        //: information; less frequent would leave a reconnect blind too long.
        private System.Threading.Timer _ordersTakt;
        private DateTime _letzterOrderbestand = DateTime.MinValue;

        /// <summary>Full snapshot of orders of all bound accounts (heartbeat).</summary>
        private void OrderbestandTakt()
        {
            try
            {
                Account[] kopie;
                lock (_sync) { kopie = new Account[_konten.Count]; _konten.CopyTo(kopie); }
                foreach (Account a in kopie) OrderbestandMelden(a);
            }
            catch (Exception ex) { _log("Orderbestand (Takt) nicht lesbar: " + ex.Message); }
        }

        /// <summary>
        /// Report an account's order snapshot as a FULL SNAPSHOT.
        ///
        /// Three statements as with the position snapshot: ``complete`` only if the
        /// loop over <c>Account.Orders</c> ran without error and EVERY
        /// order had an identifier; otherwise the error text. ``snapshot_id`` with
        /// account + session + counter + time, so a late snapshot
        /// does not overwrite a newer one. And per order: identifier, venue identifier,
        /// instrument, side, type, quantity, filled, price/stop and state — exactly
        /// the fields the server needs to reconcile the ledger.
        /// </summary>
        private void OrderbestandMelden(Account a)
        {
            if (a == null) return;
            var senke = OnOrdersSnapshot;
            if (senke == null) return;               // old core without this frame

            DateTime takenFrom = DateTime.UtcNow;
            DateTime takenAt = takenFrom;
            var zeilen = new JsonArray();
            var fehler = new List<string>();
            bool vollstaendig = true;
            string status;
            try { status = a.ConnectionStatus.ToString(); } catch { status = "Unbekannt"; }

            try
            {
                foreach (Order o in a.Orders)
                {
                    if (o == null)
                    {
                        vollstaendig = false;
                        fehler.Add("Order ohne Objekt");
                        continue;
                    }
                    // Orders placed manually in the Control Center carry Name = ""
                    // (empty string, not null) — the OrderId is then the
                    // only identifier. That is exactly where on 23.10. the
                    // assignment of manual orders failed.
                    string cid = o.Name;
                    if (string.IsNullOrEmpty(cid)) cid = o.OrderId;
                    if (string.IsNullOrEmpty(cid))
                    {
                        vollstaendig = false;
                        fehler.Add("Order ohne Kennung");
                        continue;
                    }
                    var z = new JsonObject
                    {
                        ["client_order_id"] = cid,
                        ["venue_order_id"] = o.OrderId ?? string.Empty,
                        ["instrument_id"] = o.Instrument == null ? string.Empty : o.Instrument.FullName,
                        ["side"] = SeiteProp(o),
                        ["order_type"] = OrdertypProp(o),
                        ["state"] = MapState(o.OrderState) ?? string.Empty,
                        ["state_raw"] = MapStateRaw(o.OrderState)
                    };
                    decimal? menge = ZahlPropOrNull(o, "Quantity");
                    if (menge.HasValue) z["qty"] = Protocol.Dec(menge.Value);
                    z["filled_qty"] = Protocol.Dec((decimal)o.Filled);
                    decimal? preis = ZahlPropOrNull(o, "LimitPrice");
                    if (preis.HasValue && preis.Value > 0m) z["price"] = Protocol.Dec(preis.Value);
                    decimal? stop = ZahlPropOrNull(o, "StopPrice");
                    if (stop.HasValue && stop.Value > 0m) z["stop"] = Protocol.Dec(stop.Value);
                    DateTime zeit = ZeitProp(o, "Time");
                    if (zeit != DateTime.MinValue) z["created_at"] = Protocol.Time(zeit);
                    zeilen.Add(z);
                }
            }
            catch (Exception ex)
            {
                vollstaendig = false;
                fehler.Add(ex.GetType().Name + ": " + ex.Message);
                _log("Orderbestand unvollstaendig (" + a.Name + "): " + ex.Message);
            }

            DateTime takenTo = DateTime.UtcNow;
            string konto = a.Name ?? string.Empty;
            lock (_bestandSync)
            {
                if (takenAt < _letzterOrderbestand) return;      // overtake
                long nr = ++_snapshotZaehler;
                string snapshotId = konto + "-" + _sitzung + "-o" + nr.ToString(CultureInfo.InvariantCulture)
                    + "-" + takenAt.ToString("yyyyMMdd'T'HHmmssfff'Z'", CultureInfo.InvariantCulture);
                string fehlerText = fehler.Count == 0 ? null : string.Join(" | ", fehler);
                senke(konto, snapshotId, takenAt, vollstaendig, zeilen, status,
                      fehlerText, takenFrom, takenTo);
                _letzterOrderbestand = takenAt;
            }
        }

        /// <summary>Bind accounts. Called on State.Active of the add-on.</summary>
        public void Attach()
        {
            lock (_sync)
            {
                foreach (Account a in Account.All)
                {
                    if (_konten.Contains(a)) continue;
                    a.OrderUpdate += OnOrderUpdate;
                    a.ExecutionUpdate += OnExecutionUpdate;
                    a.PositionUpdate += OnPositionUpdate;
                    a.AccountItemUpdate += OnAccountItemUpdate;
                    _konten.Add(a);
                    _log("Konto gebunden: " + a.Name + " (" + a.Provider + ", " + a.ConnectionStatus + ")");
                    // Report snapshot immediately — otherwise the UI hangs on a
                    // state that only an event would have updated.
                    PositionenMelden(a);
                    OrderbestandMelden(a);
                }
                // AccountStatusUpdate hangs on the TYPE, not on the account (CS0176).
                if (!_statusGebunden)
                {
                    Account.AccountStatusUpdate += OnAccountStatusUpdate;
                    _statusGebunden = true;
                }
                if (_konten.Count == 0)
                    _log("KEIN Konto verbunden — NT8 hat keine Broker-Verbindung");
                // Deliver the snapshot every 30 s: `PositionUpdate` only fires
                // on CHANGE, so an hours-long position otherwise counted as
                // "unconfirmed" in QRIL (measured 2026-10-26: +2 MNQ, 25 min without
                // event). The heartbeat costs nothing — it only reads `a.Positions`.
                if (_positionsTakt == null)
                {
                    _positionsTakt = new System.Threading.Timer(_ => PositionenTakt(), null,
                                                                30000, 30000);
                }
                // Order snapshot less often (300 s): it only changes when someone
                // trades, and every report is a full frame.
                if (_ordersTakt == null)
                {
                    _ordersTakt = new System.Threading.Timer(_ => OrderbestandTakt(), null,
                                                             300000, 300000);
                }
            }
        }

        public void Detach()
        {
            lock (_sync)
            {
                foreach (Account a in _konten)
                {
                    a.OrderUpdate -= OnOrderUpdate;
                    a.ExecutionUpdate -= OnExecutionUpdate;
                    a.PositionUpdate -= OnPositionUpdate;
                    a.AccountItemUpdate -= OnAccountItemUpdate;
                }
                if (_statusGebunden)
                {
                    Account.AccountStatusUpdate -= OnAccountStatusUpdate;
                    _statusGebunden = false;
                }
                _konten.Clear();
                if (_positionsTakt != null)
                {
                    try { _positionsTakt.Dispose(); } catch { }
                    _positionsTakt = null;
                }
                if (_ordersTakt != null)
                {
                    try { _ordersTakt.Dispose(); } catch { }
                    _ordersTakt = null;
                }
                foreach (var r in _requests.Values)
                {
                    try { r.Update -= OnBarsUpdate; r.Dispose(); } catch { }
                }
                _requests.Clear();
                foreach (var i in _instrumente.Values)
                {
                    try { i.MarketDataUpdate -= OnMarketDataUpdate; } catch { }
                }
                _instrumente.Clear();
                _abonniert.Clear();
            }
        }

        public void Dispose() => Detach();

        // ── Market data ───────────────────────────────────────────

        public void Subscribe(string instrumentId)
        {
            string name = StripVenue(instrumentId);
            Instrument inst;
            lock (_sync)
            {
                if (_abonniert.Contains(name)) return;
                inst = Resolve(name);
                if (inst == null) { _log("Instrument nicht gefunden: " + name); return; }
                _instrumente[name] = inst;
                _abonniert.Add(name);
                inst.MarketDataUpdate += OnMarketDataUpdate;
            }

            // The BarsRequest opens the subscription at the data provider. Without it
            // MarketDataUpdate stays silent — "subscribed" is not "receives data".
            try
            {
                // Window size from ``HistoryBars`` (configuration ``history_bars``).
                // Default 1 = anchor only, so the subscription opens and NT8
                // does not replay the tick backlog. A larger window backfills gaps in the
                // store on connect — but only what NT8 itself has.
                var request = new BarsRequest(inst, Math.Max(1, HistoryBars))
                {
                    BarsPeriod = new BarsPeriod
                    {
                        BarsPeriodType = BarsPeriodType.Minute,
                        Value = 1,
                    }
                };
                request.Update += OnBarsUpdate;
                request.Request((req, error, text) =>
                {
                    if (error != ErrorCode.NoError)
                    {
                        _log($"BarsRequest {name}: {error} {text}");
                        return;
                    }
                    int anzahl = req?.Bars?.Count ?? 0;
                    _log($"BarsRequest {name}: Historie geladen ({anzahl} Bars)");
                    // The delivered history are CLOSED bars — they belong
                    // in the store. Without this send, candles only appear when
                    // the live handler fires; on the target system it does (still) not.
                    if (anzahl > 0) SendeHistorie(name, req);
                });
                lock (_sync) _requests[name] = request;
                _log("Abonniert: " + name + " (" + inst.FullName + ")");

                // ── SECOND subscription: the REAL tick stream ──────────────────
                // A minute BarsRequest feeds MarketDataUpdate from the series
                // CACHE: in operation the stream sat constantly behind the clock
                // (measured 22.10. evening: median 98 s — across ALL four
                // instruments equally, so a common source, not the
                // broker). For the real stream a subscription with
                // tick period is needed. It serves ONLY the subscription: no
                // history is sent from it and no update handler is attached (a
                // tick bars update would land at the server as a candle with an unknown
                // timeframe and be rejected there).
                try
                {
                    var tickAbo = new BarsRequest(inst, 1)
                    {
                        BarsPeriod = new BarsPeriod
                        {
                            BarsPeriodType = BarsPeriodType.Tick,
                            Value = 1,
                        }
                    };
                    tickAbo.Request((req, error, text) =>
                    {
                        if (error != ErrorCode.NoError)
                            _log($"Tick-Abo {name}: {error} {text}");
                        else
                            _log($"Tick-Abo {name}: offen (Echtzeit-Subscription, ohne Historie)");
                    });
                    lock (_sync) _tickAbos[name] = tickAbo;
                }
                catch (Exception ex)
                {
                    _log("Tick-Abo fehlgeschlagen für " + name + ": " + ex.Message);
                }

            }
            catch (Exception ex)
            {
                _log("Abonnement fehlgeschlagen für " + name + ": " + ex.Message);
            }
        }

        public void Unsubscribe(string instrumentId)
        {
            string name = StripVenue(instrumentId);
            lock (_sync)
            {
                _abonniert.Remove(name);
                if (_requests.TryGetValue(name, out var req))
                {
                    try { req.Update -= OnBarsUpdate; req.Dispose(); } catch { }
                    _requests.Remove(name);
                }
                // Also clean up the tick subscription — otherwise NT8 keeps the subscription
                // open even though QRIL has unsubscribed the instrument.
                if (_tickAbos.TryGetValue(name, out var tabo))
                {
                    try { tabo.Dispose(); } catch { }
                    _tickAbos.Remove(name);
                }
                if (_instrumente.TryGetValue(name, out var inst))
                {
                    try { inst.MarketDataUpdate -= OnMarketDataUpdate; } catch { }
                    _instrumente.Remove(name);
                }
            }
        }

        private void OnMarketDataUpdate(object sender, MarketDataEventArgs e)
        {
            try
            {
                if (e.Price <= 0) return;
                string id = InstrumentId(e.Instrument);
                switch (e.MarketDataType)
                {
                    // Fully qualified: NinjaTrader.Client has the same type name,
                    // without qualification the reference is ambiguous (CS0433).
                    case NinjaTrader.Data.MarketDataType.Last:
                        OnTick?.Invoke(id, "last", (decimal)e.Price, (decimal)e.Volume, e.Time);
                        break;
                    case NinjaTrader.Data.MarketDataType.Bid:
                        OnTick?.Invoke(id, "bid", (decimal)e.Price, 0m, e.Time);
                        break;
                    case NinjaTrader.Data.MarketDataType.Ask:
                        OnTick?.Invoke(id, "ask", (decimal)e.Price, 0m, e.Time);
                        break;
                }
            }
            catch (Exception ex) { _log("Tick-Fehler: " + ex.Message); }
        }

        //: Counter so the log shows whether the NT8 bar handler fires at all.
        private int _barAufrufe;
        private int _barGesendet;

        /// <summary>
        /// Sends the delivered history as closed candles. The last
        /// entry is left out if it is the running candle — the server
        /// only writes final candles into the store.
        /// </summary>
        // ── History import ────────────────────────────────────────────────
        //
        // Why day by day and on a dedicated thread: a BarsRequest with
        // tick period over 30 days loads millions of bars into memory
        // and runs on the platform's callback thread. The import therefore
        // works day by day, waits per day for the response and sends in
        // blocks — the live stream stays untouched.

        //: 400 instead of 2000: a 2,000 block is ~220 KB JSON and thus lies
        //: directly at the server's 256 KB frame limit. On 23.10. the
        //: blocks therefore did not arrive (job stayed at 0 rows while the
        //: client reported 12 million ticks "sent"). 400 rows are ~45 KB.
        private const int HistBlock = 1200;

        /// <summary>
        /// Upper limit of a block in payload bytes (target, not the
        /// server's limit). 256 KB is the size that keeps latency and memory
        /// small in operation; see <see cref="SendeBloecke"/> for the incident that
        /// forced this limit.
        /// </summary>
        private const int HistBlockBytes = 256 * 1024;

        /// <summary>Find instrument for a QRIL identifier (``Globex:MNQ 12-26``).</summary>
        private Instrument FindeInstrument(string instrumentId)
        {
            string name = instrumentId ?? "";
            int dp = name.IndexOf(':');
            if (dp >= 0) name = name.Substring(dp + 1);
            lock (_sync)
            {
                Instrument gefunden;
                if (_instrumente.TryGetValue(name, out gefunden)) return gefunden;
                foreach (var paar in _instrumente)
                    if (string.Equals(paar.Key, name, StringComparison.OrdinalIgnoreCase))
                        return paar.Value;
            }
            // Fallback for history: an import may also fetch an instrument
            // that is (not yet) subscribed — otherwise "load the history of
            // NQ" is only possible for symbols already in the chart. NT8 resolves
            // the name itself (including continuous series like ``MNQ ##-##``).
            try
            {
                Instrument direkt = Instrument.GetInstrument(name);
                if (direkt != null)
                {
                    lock (_sync) _instrumente[name] = direkt;
                    _log("Instrument aus dem Katalog aufgelöst: " + name
                         + " → " + direkt.FullName);
                    return direkt;
                }
            }
            catch (Exception ex) { _log("Instrument " + name + " nicht auflösbar: " + ex.Message); }
            return null;
        }

        /// <summary>Instruments that the platform CAN deliver (catalog, §7).</summary>
        /// <remarks>
        /// Root symbols of futures with a data provider — the contract rolls, the
        /// catalog should not go stale monthly with every roll. Source is
        /// <c>MasterInstrument.All</c> (proven via reflection on the host:
        /// <c>Collection&lt;MasterInstrument&gt; All</c>, properties
        /// <c>Name</c>, <c>InstrumentType</c>, <c>ProviderNames</c>,
        /// <c>IsServerSupported</c>).
        /// </remarks>
        public List<string> InstrumentKatalog()
        {
            var liste = new List<string>();
            try
            {
                foreach (NinjaTrader.Cbi.MasterInstrument mi in NinjaTrader.Cbi.MasterInstrument.All)
                {
                    try
                    {
                        if (mi.InstrumentType != NinjaTrader.Cbi.InstrumentType.Future) continue;
                        if (!mi.IsServerSupported) continue;
                        if (mi.ProviderNames == null || mi.ProviderNames.Length == 0) continue;
                        string name = mi.Name;
                        if (!string.IsNullOrEmpty(name)) liste.Add(name);
                    }
                    catch (Exception ex) { _log("Katalog: Eintrag uebersprungen (" + ex.Message + ")"); }
                }
            }
            catch (Exception ex) { _log("Katalog nicht lesbar: " + ex.Message); }
            _log("Katalog: " + liste.Count + " Futures");
            return liste;
        }

        /// <summary>Timeframe text (1m, 5m, 1h, 1D, 1W, 1M) → NT8 period.</summary>
        /// <remarks>
        /// No guessing: an unknown text yields <c>null</c> and the job is
        /// rejected with a name. Case is significant —
        /// <c>1M</c> is a month, <c>1m</c> a minute.
        /// </remarks>
        private static BarsPeriod BauePeriode(string timeframe)
        {
            string tf = (timeframe ?? "").Trim();
            if (tf.Length < 2) return null;
            int wert;
            if (!int.TryParse(tf.Substring(0, tf.Length - 1), out wert) || wert <= 0) return null;
            char einheit = tf[tf.Length - 1];
            switch (einheit)
            {
                case 'm': return new BarsPeriod { BarsPeriodType = BarsPeriodType.Minute, Value = wert };
                case 'h': return new BarsPeriod { BarsPeriodType = BarsPeriodType.Minute, Value = wert * 60 };
                case 'D': return new BarsPeriod { BarsPeriodType = BarsPeriodType.Day, Value = wert };
                case 'W': return new BarsPeriod { BarsPeriodType = BarsPeriodType.Week, Value = wert };
                case 'M': return new BarsPeriod { BarsPeriodType = BarsPeriodType.Month, Value = wert };
            }
            return null;
        }

        /// <summary>Fetch bar history (candles) for a range and send it in blocks.</summary>
        /// <remarks>
        /// This is the cheap path to full history: one day is 1,440
        /// 1m candles instead of ~10 million ticks. GetTime/GetOpen.. provide the bar values
        /// (proven via reflection). For daily/weekly/monthly candles the DATE
        /// 00:00 UTC is sent (trading day), for intraday the real UTC time — the
        /// server aligns candles epoch-aligned.
        /// </remarks>
        public void StarteBarImport(string jobId, string instrumentId, DateTime? von, DateTime? bis,
                                    string timeframe)
        {
            var period = BauePeriode(timeframe);
            if (period == null)
            {
                OnHistDone?.Invoke(jobId, "FEHLER", "unbekannter Zeitrahmen: " + timeframe, 0);
                return;
            }
            var inst = FindeInstrument(instrumentId);
            if (inst == null)
            {
                OnHistDone?.Invoke(jobId, "FEHLER", "Instrument nicht abonniert: " + instrumentId, 0);
                return;
            }
            DateTime ende = bis ?? DateTime.Now;
            DateTime start = von ?? ende.AddDays(-365);
            _log("Bar-Import " + jobId + ": " + instrumentId + " " + timeframe + " "
                 + start.ToString("yyyy-MM-dd") + " bis " + ende.ToString("yyyy-MM-dd"));
            var faden = new System.Threading.Thread(() =>
            {
                int chunkNo = 0;
                long gesamt = 0;
                try
                {
                    var fertig = new System.Threading.ManualResetEventSlim(false);
                    Bars bars = null;
                    string fehler = null;
                    var req = new BarsRequest(inst, start, ende) { BarsPeriod = period };
                    OnHistProgress?.Invoke(jobId, "Bars " + timeframe + " angefordert");
                    req.Request((r, error, text) =>
                    {
                        try
                        {
                            if (error != ErrorCode.NoError) { fehler = error + " " + text; return; }
                            bars = r.Bars;
                        }
                        catch (Exception ex) { fehler = ex.GetType().Name + ": " + ex.Message; }
                        finally { fertig.Set(); }
                    });
                    // 180 s: a daily series takes a measured 60-90 s, a year of
                    // 1m candles considerably less — but NT8 delivers asynchronously.
                    if (!fertig.Wait(TimeSpan.FromSeconds(180)) || bars == null)
                    {
                        OnHistDone?.Invoke(jobId, "FEHLER",
                            "keine Bars erhalten (" + (fehler ?? "Timeout") + ")", 0);
                        return;
                    }
                    bool tagesbasiert = period.BarsPeriodType == BarsPeriodType.Day
                                        || period.BarsPeriodType == BarsPeriodType.Week
                                        || period.BarsPeriodType == BarsPeriodType.Month;
                    var block = new JsonArray();
                    int anzahl = bars.Count;
                    for (int i = 0; i < anzahl; i++)
                    {
                        DateTime zeit = bars.GetTime(i);
                        DateTime ts = tagesbasiert
                            ? DateTime.SpecifyKind(zeit.Date, DateTimeKind.Utc)
                            : zeit.ToUniversalTime();
                        var zeile = new JsonObject
                        {
                            ["ts"] = ts.ToString("yyyy-MM-ddTHH:mm:ssZ"),
                            ["open"] = bars.GetOpen(i).ToString(CultureInfo.InvariantCulture),
                            ["high"] = bars.GetHigh(i).ToString(CultureInfo.InvariantCulture),
                            ["low"] = bars.GetLow(i).ToString(CultureInfo.InvariantCulture),
                            ["close"] = bars.GetClose(i).ToString(CultureInfo.InvariantCulture),
                            ["volume"] = bars.GetVolume(i).ToString(CultureInfo.InvariantCulture),
                        };
                        block.Add(zeile);
                        if (block.Count >= HistBlock || i == anzahl - 1)
                        {
                            chunkNo++;
                            OnHistChunk?.Invoke(jobId, chunkNo, instrumentId, block);
                            gesamt += block.Count;
                            block = new JsonArray();
                        }
                    }
                    _log("Bar-Import " + jobId + ": " + gesamt + " Kerzen in " + chunkNo + " Bloecken");
                    OnHistDone?.Invoke(jobId, "FERTIG", "", chunkNo);
                }
                catch (Exception ex)
                {
                    OnHistDone?.Invoke(jobId, "FEHLER", ex.GetType().Name + ": " + ex.Message, chunkNo);
                }
            });
            faden.IsBackground = true;
            faden.Name = "qril-barimport";
            faden.Start();
        }

        public void StarteImport(string jobId, string instrumentId, DateTime? von, DateTime? bis)
        {
            var inst = FindeInstrument(instrumentId);
            if (inst == null)
            {
                _log("Import " + jobId + ": Instrument nicht abonniert (" + instrumentId + ")");
                OnHistDone?.Invoke(jobId, "FEHLER", "Instrument nicht abonniert: " + instrumentId, 0);
                return;
            }
            DateTime ende = bis ?? DateTime.Now;
            DateTime start = von ?? ende.AddDays(-30);
            // Diagnostics: without this line the log did not show whether the
            // import starts at all (on 23.10. hist.request arrived, then the
            // adapter went silent).
            _log("Import " + jobId + ": Start " + instrumentId + " "
                 + start.ToString("yyyy-MM-dd HH:mm") + " bis " + ende.ToString("yyyy-MM-dd HH:mm")
                 + " (" + (ende.Date - start.Date).Days + 1 + " Tage), Instrument=" + inst.FullName);
            var faden = new System.Threading.Thread(
                () => ImportLauf(jobId, inst, instrumentId, start, ende));
            faden.IsBackground = true;
            faden.Name = "qril-import";
            faden.Start();
        }

        private void ImportLauf(string jobId, Instrument inst, string instrumentId,
                                DateTime von, DateTime bis)
        {
            int chunkNo = 0;
            long gesamt = 0;
            int tage = 0, tageLeer = 0;
            try
            {
                // FIRST attempt is the batch fetch: ``BarsRequest(inst, barsBack)``
                // is the constructor that provably triggers a callback in operation
                // (it carries the 1m subscription). The date constructor stayed
                // silent on 23.10. for historical days — then the
                // day loop below runs as the second path.
                var sammelFertig = new System.Threading.ManualResetEventSlim(false);
                List<JsonObject> sammel = null;
                string sammelFehler = null;
                try
                {
                    var gross = new BarsRequest(inst, 50000)
                    {
                        BarsPeriod = new BarsPeriod
                        {
                            BarsPeriodType = BarsPeriodType.Tick,
                            Value = 1,
                        }
                    };
                    gross.Request((req, error, text) =>
                    {
                        try
                        {
                            if (error != ErrorCode.NoError) { sammelFehler = error + " " + text; return; }
                            sammel = SammleTicks(instrumentId, req);
                        }
                        catch (Exception ex) { sammelFehler = ex.GetType().Name + ": " + ex.Message; }
                        finally { sammelFertig.Set(); }
                    });
                }
                catch (Exception ex) { sammelFehler = ex.GetType().Name + ": " + ex.Message; }

                if (sammelFertig.Wait(TimeSpan.FromMinutes(2)) && sammel != null && sammel.Count > 0)
                {
                    string vonTxt = sammel[0]["ts"]?.GetValue<string>() ?? "?";
                    string bisTxt = sammel[sammel.Count - 1]["ts"]?.GetValue<string>() ?? "?";
                    _log("Import " + jobId + ": Sammelzug " + sammel.Count + " Ticks ("
                         + vonTxt + " bis " + bisTxt + ")");
                    SendeBloecke(jobId, instrumentId, sammel, ref chunkNo, ref gesamt);
                }
                else
                {
                    _log("Import " + jobId + ": Sammelzug ohne Daten ("
                         + (sammelFehler ?? "kein Callback/leer") + ") — Tagesschleife folgt");
                }

                for (DateTime tag = von.Date; tag <= bis.Date; tag = tag.AddDays(1))
                {
                    var fertig = new System.Threading.ManualResetEventSlim(false);
                    List<JsonObject> puffer = null;
                    string fehler = null;
                    try
                    {
                        _log("Import " + jobId + ": Tag " + tag.ToString("yyyy-MM-dd") + " angefragt");
                        // Heartbeat BEFORE the request: one MNQ day takes a measured
                        // 60-90 s in NT8; without this line the server sees only
                        // silence and considered the job dead (23.10.: three
                        // jobs aborted as ERROR at the same time).
                        OnHistProgress?.Invoke(jobId, "Tag " + tag.ToString("yyyy-MM-dd"));
                        var request = new BarsRequest(inst, tag, tag.AddDays(1))
                        {
                            BarsPeriod = new BarsPeriod
                            {
                                BarsPeriodType = BarsPeriodType.Tick,
                                Value = 1,
                            }
                        };
                        request.Request((req, error, text) =>
                        {
                            try
                            {
                                if (error != ErrorCode.NoError) { fehler = error + " " + text; return; }
                                puffer = SammleTicks(instrumentId, req);
                            }
                            catch (Exception ex) { fehler = ex.GetType().Name + ": " + ex.Message; }
                            finally { fertig.Set(); }
                        });
                    }
                    catch (Exception ex) { fehler = ex.GetType().Name + ": " + ex.Message; }

                    // 120 s: one MNQ day has ~4 million ticks, NT8 takes a measured
                    // 60-90 s for that. 25 s silently discarded the day.
                    if (!fertig.Wait(TimeSpan.FromSeconds(120)))
                    {
                        _log("Import " + jobId + ": " + tag.ToString("yyyy-MM-dd")
                             + " ohne Antwort (120 s Timeout) — weiter");
                        tageLeer++;
                        continue;
                    }
                    if (fehler != null)
                    {
                        _log("Import " + jobId + ": " + tag.ToString("yyyy-MM-dd") + " " + fehler);
                        tageLeer++;
                        continue;
                    }
                    if (puffer == null || puffer.Count == 0)
                    {
                        _log("Import " + jobId + ": " + tag.ToString("yyyy-MM-dd")
                             + " ohne Bars");
                        tageLeer++;
                        continue;
                    }

                    tage++;
                    SendeBloecke(jobId, instrumentId, puffer, ref chunkNo, ref gesamt);
                    _log("Import " + jobId + ": " + tag.ToString("yyyy-MM-dd") + " "
                         + puffer.Count + " Ticks (" + gesamt + " gesamt)");
                }
                OnHistDone?.Invoke(jobId, "FERTIG",
                    gesamt + " Ticks aus " + tage + " Tagen, " + tageLeer + " Tage ohne Daten",
                    chunkNo);
                _log("Import " + jobId + " fertig: " + gesamt + " Ticks, "
                     + tage + " Tage mit Daten, " + tageLeer + " ohne");
            }
            catch (Exception ex)
            {
                _log("Import " + jobId + " abgebrochen: " + ex.GetType().Name + ": " + ex.Message);
                OnHistDone?.Invoke(jobId, "FEHLER", ex.GetType().Name + ": " + ex.Message, chunkNo);
            }
        }

        /// <summary>
        /// Splits a daily series into blocks and passes them on.
        ///
        /// **By BYTES, not by rows.** Live on 24.10.2026: the client
        /// sent a 19 MB frame, the server closed with 1009 ("Message
        /// Too Big", limit 16 MiB), the client reconnected every second
        /// and sent the same frame again — a loop in which 1.4 million
        /// frames were discarded and three imports died silently. The
        /// row count alone does not bound the size: a record can vary
        /// greatly depending on instrument and fields.
        /// </summary>
        private void SendeBloecke(string jobId, string instrumentId, List<JsonObject> zeilen,
                                  ref int chunkNo, ref long gesamt)
        {
            var block = new JsonArray();
            int bytes = 0;
            foreach (JsonObject zeile in zeilen)
            {
                int groesse;
                try { groesse = zeile.ToJsonString().Length; } catch { groesse = 256; }
                if (block.Count > 0 && (bytes + groesse > HistBlockBytes || block.Count >= HistBlock))
                {
                    chunkNo++;
                    OnHistChunk?.Invoke(jobId, chunkNo, instrumentId, block);
                    gesamt += block.Count;
                    block = new JsonArray();
                    bytes = 0;
                }
                block.Add(zeile);
                bytes += groesse;
            }
            if (block.Count > 0)
            {
                chunkNo++;
                OnHistChunk?.Invoke(jobId, chunkNo, instrumentId, block);
                gesamt += block.Count;
            }
        }

        /// <summary>1-tick bars → JSON rows. One bar per trade (price, quantity, time).</summary>
        private static List<JsonObject> SammleTicks(string instrumentId, BarsRequest request)
        {
            var aus = new List<JsonObject>();
            var bars = request?.Bars;
            if (bars == null || bars.Count == 0) return aus;
            var serie = bars.BarsSeries;
            if (serie == null) return aus;
            int n = bars.Count;
            for (int i = 0; i < n; i++)
            {
                try
                {
                    decimal preis = (decimal)serie.GetClose(i);
                    decimal menge = (decimal)serie.GetVolume(i);
                    if (preis <= 0m) continue;
                    DateTime zeit = serie.GetTime(i);
                    aus.Add(new JsonObject
                    {
                        ["ts"] = zeit.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ss.ffffffZ"),
                        ["price"] = Protocol.Dec(preis),
                        ["size"] = Protocol.Dec(menge <= 0m ? 1m : menge),
                        ["side"] = "last",
                    });
                }
                catch (Exception) { /* one unreadable bar must not tip the day */ }
            }
            return aus;
        }

        private void SendeHistorie(string name, BarsRequest request)
        {
            try
            {
                var bars = request.Bars;
                if (bars == null || bars.Count == 0) return;
                var serie = bars.BarsSeries;
                if (serie == null) { _log("Historie " + name + ": keine BarsSeries"); return; }

                string id = InstrumentId(bars.Instrument);
                string tf = TimeframeOf(bars.BarsPeriod);
                if (string.IsNullOrEmpty(id) || string.IsNullOrEmpty(tf))
                {
                    // Without identifier or timeframe the series is not addressable —
                    // name it instead of letting an exception run to the series abort.
                    _log("Historie " + name + ": ohne Instrument/Timeframe nicht sendbar (id='"
                         + id + "', tf='" + tf + "')");
                    return;
                }
                int n = bars.Count;
                int gesendet = 0;
                int uebersprungen = 0;
                // Window size = requested depth (``history_bars``), not 500.
                // Measured 27.10.: the BarsRequest fetched 2000 bars, yet only 499
                // were sent — the candles from 26.10. were therefore unreachable,
                // although NT8 had delivered them. The burst fits in the buffer
                // (20,000 frames vs 4 x 2,000 candles); the lower bound 500 keeps
                // the chart initial build unchanged for small ``history_bars``.
                int fenster = Math.Max(500, HistoryBars);
                int von = Math.Max(0, n - fenster);
                for (int i = von; i < n - 1; i++)
                {
                    // A single unreadable bar must not discard the whole history:
                    // measured on 22.10. ES aborted with NullReferenceException
                    // while the other three instruments each delivered 499 candles.
                    try
                    {
                        decimal o = (decimal)serie.GetOpen(i);
                        decimal h = (decimal)serie.GetHigh(i);
                        decimal l = (decimal)serie.GetLow(i);
                        decimal c = (decimal)serie.GetClose(i);
                        decimal v = (decimal)serie.GetVolume(i);
                        DateTime zeit = serie.GetTime(i) - Dauer(request.BarsPeriod);
                        if (o == 0m && h == 0m && l == 0m && c == 0m) { uebersprungen++; continue; }
                        OnBar?.Invoke(id, tf, zeit, o, h, l, c, v, true);
                        gesendet++;
                    }
                    catch (Exception ex)
                    {
                        uebersprungen++;
                        if (uebersprungen <= 3)
                            _log("Historie " + name + ": Bar " + i + " uebersprungen ("
                                 + ex.GetType().Name + ": " + ex.Message + ")");
                    }
                }
                _barGesendet += gesendet;
                _log($"Historie {name}: {gesendet} abgeschlossene Kerzen eingereiht (tf={tf})"
                     + (uebersprungen > 0 ? $", {uebersprungen} uebersprungen" : ""));
            }
            catch (Exception ex)
            {
                _log("Historie " + name + " nicht lesbar: " + ex.GetType().Name + ": " + ex.Message);
            }
        }

        private void OnBarsUpdate(object sender, BarsUpdateEventArgs e)
        {
            _barAufrufe++;
            if (_barAufrufe == 1 || _barAufrufe % 100 == 0)
                _log("Bar-Update #" + _barAufrufe + " (gesendet bisher " + _barGesendet + ")");
            try
            {
                if (!(sender is BarsRequest request)) return;
                BarsSeries series = e.BarsSeries;
                if (series == null) return;

                string id = InstrumentId(request.Instrument);
                string tf = TimeframeOf(request.BarsPeriod);
                // ── ONE source per identity ────────────────────────────────
                // The connector builds the live minute candle from the tick stream
                // (same trades, same bucket rule). Publishing NT8's series update
                // here as well would mean: two writers under
                // the same (instrument, tf, ts_open) — the store takes the
                // first version, and in the chart two alternate (measured
                // 23.10.2026: 738 vs 757 contracts in the same minute).
                // The HISTORY on connect (``SendeHistorie``) stays:
                // it fills minutes the aggregator no longer knows.
                _ = series;
            }
            catch (Exception ex) { _log("Bar-Fehler: " + ex.Message); }
        }

        // ── Execution ─────────────────────────────────────────────

        /// <summary>
        /// Is the account a simulation account? Via the <c>Provider</c>, not via
        /// the name: account names are freely choosable, the provider is not. If the
        /// question cannot be answered, the account counts as **live** — the guard
        /// then blocks, and that is the right direction (fail-closed).
        /// </summary>
        private static bool IstSimKonto(Account konto)
        {
            try
            {
                if (konto == null) return false;
                //: ``Account.Provider`` is NOT a string in NT8 but its own
                //: type (measured on the target system: CS0019 with ``?? string.Empty``).
                //: ``Convert.ToString`` covers enum and reference type without inventing a
                //: null check that the compiler reports as "always false".
                string provider = Convert.ToString(konto.Provider) ?? string.Empty;
                if (provider.IndexOf("Sim", StringComparison.OrdinalIgnoreCase) >= 0) return true;
                string name = konto.Name ?? string.Empty;
                return name.StartsWith("Sim", StringComparison.OrdinalIgnoreCase);
            }
            catch
            {
                return false;
            }
        }

        /// <summary>
        /// Hand an order to NT8. Success means: handed to the platform —
        /// NOT accepted by the broker (see ARCHITECTURE.md).
        /// </summary>
        public bool SubmitOrder(JsonObject intent, out string platformOrderId, out string error)
        {
            platformOrderId = string.Empty;
            error = string.Empty;
            try
            {
                //: Changed policy takes effect without an NT8 restart (that tore the data path).
                //: One `stat` per order, not per tick.
                PolicyAnwenden(_policyWatcher.Poll());

                string kontoName = Str(intent, "account_id");
                string instName = StripVenue(Str(intent, "instrument_id"));
                Account konto = null;
                foreach (Account a in Account.All) if (a.Name == kontoName) { konto = a; break; }
                if (konto == null) { error = "Konto nicht verbunden: " + kontoName; return false; }

                Instrument inst = Resolve(instName);
                if (inst == null) { error = "Instrument unbekannt: " + instName; return false; }

                OrderAction action = Str(intent, "side") == "BUY" ? OrderAction.Buy : OrderAction.Sell;
                OrderType typ = ParseOrderType(Str(intent, "order_type"));
                TimeInForce tif = ParseTif(Str(intent, "time_in_force"));
                int menge = (int)decimal.Parse(Str(intent, "qty"), CultureInfo.InvariantCulture);

                string clientOrderId = Str(intent, "client_order_id");
                //: Protective order prices as SEPARATE fields (``stop`` is the trigger
                //: of a stop order and stays free for STOP entries).
                string slRoh = Str(intent, "sl_price");
                string tpRoh = Str(intent, "tp_price");
                bool hatSchutz = !string.IsNullOrEmpty(slRoh) || !string.IsNullOrEmpty(tpRoh);
                double slPreis = 0d, tpPreis = 0d;

                // NT8 computes in double; the conversion happens right here and
                // nowhere else (prices otherwise stay Decimal).
                double limit = ParsePrice(intent, "price");
                double stop = ParsePrice(intent, "stop");

                if (string.IsNullOrEmpty(clientOrderId))
                {
                    error = "client_order_id fehlt — ohne Kennung keine Zuordnung";
                    return false;
                }
                if (!string.IsNullOrEmpty(slRoh) || !string.IsNullOrEmpty(tpRoh))
                {
                    if (!double.TryParse(slRoh, NumberStyles.Float, CultureInfo.InvariantCulture, out slPreis) ||
                        !double.TryParse(tpRoh, NumberStyles.Float, CultureInfo.InvariantCulture, out tpPreis))
                    {
                        error = "Bracket unlesbar (sl_price=" + slRoh + ", tp_price=" + tpRoh + ")";
                        return false;
                    }
                    if (slPreis == tpPreis)
                    {
                        error = "Bracket ohne Ausloesung: sl_price und tp_price sind gleich";
                        return false;
                    }
                }
                // ── Bracket: entry + SL + TP in ONE submit, with OCO identifier ──
                // Why not only after the fill (as it was up to here): between
                // fill and placing the protective orders there is a window in which
                // the position is open and unprotected — if the add-on dies
                // in it, it stays so. The group is therefore sent together;
                // NT8 activates the OCO children with the entry's fill and
                // cancels the other when one triggers.
                // (Pattern borrowed from hunter547/ninjatrader-bridge, which creates exactly
                // three orders with the same ocoId.)
                // ── Order guard (audit S1–S6) ────────────────────────────────
                // Before creation, not after sending: the guard decides
                // about the intent, not about a result. Rejection is local
                // and final — nothing is handed to NT8 that already
                // fails here.
                OrderDecision erlaubnis = _wache.Check(new OrderIntentView
                {
                    AccountId = kontoName,
                    InstrumentId = instName,
                    Side = Str(intent, "side"),
                    OrderType = Str(intent, "order_type"),
                    ClientOrderId = clientOrderId,
                    Quantity = menge,
                    Price = (decimal)limit,
                    StopPrice = (decimal)stop,
                    SlPrice = (decimal)slPreis,
                    TpPrice = (decimal)tpPreis,
                    IsSimAccount = IstSimKonto(konto)
                });
                if (!erlaubnis.Allowed)
                {
                    error = "Orderwache: " + erlaubnis.Reason;
                    _log("Order NICHT uebergeben (" + erlaubnis.Code + "): " + erlaubnis.Reason);
                    return false;
                }

                //: Second idempotency layer, because the guard's identifier registry
                //: lives in MEMORY: after a restart of the add-on it is empty.
                //: NT8 still knows the order under its name, though — so
                //: check there before a second one with the same identifier is created.
                if (konto.Orders != null)
                {
                    foreach (Order vorhanden in konto.Orders)
                    {
                        if (vorhanden == null) continue;
                        if (vorhanden.Name != clientOrderId) continue;
                        if (vorhanden.OrderState == OrderState.Cancelled ||
                            vorhanden.OrderState == OrderState.Rejected) continue;
                        error = "Orderwache: client_order_id existiert bereits in NT8: " +
                                clientOrderId + " (" + vorhanden.OrderState + ")";
                        _log("Order NICHT uebergeben (Doppelkennung in NT8): " + clientOrderId);
                        return false;
                    }
                }

                string oco = hatSchutz ? "oco_" + clientOrderId : string.Empty;
                Order order = konto.CreateOrder(inst, action, typ, tif, menge, limit, stop,
                                                string.Empty, clientOrderId, null);
                if (!hatSchutz)
                {
                    konto.Submit(new[] { order });
                    lock (_sync)
                    {
                        _orders[clientOrderId] = order;
                        _orderKonto[clientOrderId] = konto;
                    }
                }
                else
                {
                    OrderAction gegen = action == OrderAction.Buy ? OrderAction.Sell : OrderAction.Buy;
                    Order sl = konto.CreateOrder(inst, gegen, OrderType.StopMarket, TimeInForce.Gtc,
                                                 menge, 0d, slPreis, oco, clientOrderId + ":sl", null);
                    Order tp = konto.CreateOrder(inst, gegen, OrderType.Limit, TimeInForce.Gtc,
                                                 menge, tpPreis, 0d, oco, clientOrderId + ":tp", null);
                    konto.Submit(new[] { order, sl, tp });
                    lock (_sync)
                    {
                        _orders[clientOrderId] = order;
                        _orderKonto[clientOrderId] = konto;
                        _orders[clientOrderId + ":sl"] = sl;
                        _orderKonto[clientOrderId + ":sl"] = konto;
                        _orders[clientOrderId + ":tp"] = tp;
                        _orderKonto[clientOrderId + ":tp"] = konto;
                    }
                    _log("Bracket " + oco + " mitgesendet: SL " + slPreis + " / TP " + tpPreis +
                         " (" + menge + " " + gegen + ")");
                }
                platformOrderId = order.OrderId ?? string.Empty;
                _log("Order an NT8 uebergeben: " + order.OrderId + " " + action + " " + menge +
                     " " + inst.FullName + (hatSchutz
                         ? " MIT Bracket (SL " + slPreis + " / TP " + tpPreis + ")"
                         : "") + " (Broker-Bestaetigung steht aus)");
                return true;
            }
            catch (Exception ex)
            {
                error = ex.GetType().Name + ": " + ex.Message;
                _log("Order NICHT uebergeben: " + error);
                return false;
            }
        }

        /// <summary>
        /// Cancel via <c>client_order_id</c>. On creation the order carries its
        /// name (see <see cref="SubmitOrder"/>), so the name is the key —
        /// a separate mapping table would be a second truth.
        /// </summary>
        public bool CancelOrder(string clientOrderId, out string error)
        {
            error = string.Empty;
            try
            {
                // Reference from Submit first (same cause as with
                // ``ChangeOrder``): the order is known even if it is not yet in
                // ``Account.Orders``.
                Order direkt = null;
                Account direktKonto = null;
                lock (_sync)
                {
                    _orders.TryGetValue(clientOrderId, out direkt);
                    _orderKonto.TryGetValue(clientOrderId, out direktKonto);
                }
                if (direkt != null && direktKonto != null)
                {
                    if (direkt.OrderState == OrderState.Filled ||
                        direkt.OrderState == OrderState.Cancelled ||
                        direkt.OrderState == OrderState.Rejected)
                    {
                        error = "Order ist bereits " + direkt.OrderState;
                        return false;
                    }
                    direktKonto.Cancel(new[] { direkt });
                    _log("Storno an NT8 uebergeben: " + direkt.OrderId +
                         " (" + clientOrderId + ", direkt)");
                    return true;
                }

                foreach (Account konto in Account.All)
                {
                    if (konto?.Orders == null) continue;
                    foreach (Order o in konto.Orders)
                    {
                        //: A manual order's identifier is sometimes the name, sometimes
                        //: only the OrderId (see OnOrderUpdate) — both must match,
                        //: otherwise "cancel" is a function that exists only on
                        //: paper.
                        if (o == null) continue;
                        if (o.Name != clientOrderId && o.OrderId != clientOrderId) continue;
                        // NT8's OrderState knows NO "Expired" (verified: 16 values,
                        // end states are Filled/Cancelled/Rejected).
                        if (o.OrderState == OrderState.Filled || o.OrderState == OrderState.Cancelled ||
                            o.OrderState == OrderState.Rejected)
                        {
                            error = "Order ist bereits " + o.OrderState;
                            return false;
                        }
                        konto.Cancel(new[] { o });
                        _log("Storno an NT8 uebergeben: " + o.OrderId + " (" + clientOrderId + ")");
                        return true;
                    }
                }
                error = "Order nicht gefunden: " + clientOrderId;
                return false;
            }
            catch (Exception ex)
            {
                error = ex.GetType().Name + ": " + ex.Message;
                _log("Storno NICHT uebergeben: " + error);
                return false;
            }
        }

        /// <summary>
        /// Changes price/stop/quantity of an open order (NinjaTrader <c>Account.Change</c>).
        ///
        /// Same search as for cancel: name OR OrderId. The platform name is
        /// the identifier QRIL receives from the state frame — a separate mapping
        /// would be a second truth.
        /// </summary>
        public bool ChangeOrder(string clientOrderId, string? price, string? stop, string? qty,
                                out string error)
        {
            error = string.Empty;
            try
            {
                // 1) Preferably the reference from Submit (see ``_orders``):
                //    it exists even when the order does not yet appear in ``Account.Orders``
                //    — that is exactly where ``modify`` failed on
                //    23.10. ("Order nicht gefunden", although the order was live).
                Order direkt = null;
                Account direktKonto = null;
                lock (_sync)
                {
                    _orders.TryGetValue(clientOrderId, out direkt);
                    _orderKonto.TryGetValue(clientOrderId, out direktKonto);
                }
                if (direkt != null && direktKonto != null &&
                    _aendere(direktKonto, direkt, clientOrderId, price, stop, qty, out error))
                    return true;
                if (direkt != null && !string.IsNullOrEmpty(error))
                    return false;                  // finished/unreadable — do not search further

                foreach (Account konto in Account.All)
                {
                    if (konto?.Orders == null) continue;
                    foreach (Order o in konto.Orders)
                    {
                        if (o == null) continue;
                        if (o.Name != clientOrderId && o.OrderId != clientOrderId) continue;
                        return _aendere(konto, o, clientOrderId, price, stop, qty, out error);
                    }
                }
                error = "Order nicht gefunden: " + clientOrderId;
                return false;
            }
            catch (Exception ex)
            {
                error = ex.GetType().Name + ": " + ex.Message;
                _log("Aenderung NICHT uebergeben: " + error);
                return false;
            }
        }

        /// <summary>
        /// Change an order — the single place where price/stop/quantity are set.
        /// Separate because two paths lead here (reference from the
        /// Submit, search via ``Account.Orders``) and both must check identically.
        /// </summary>
        private bool _aendere(Account konto, Order o, string clientOrderId,
                              string? price, string? stop, string? qty, out string error)
        {
            error = string.Empty;
            if (o.OrderState == OrderState.Filled || o.OrderState == OrderState.Cancelled ||
                o.OrderState == OrderState.Rejected)
            {
                error = "Order ist bereits " + o.OrderState;
                return false;
            }
            int menge = o.Quantity;
            if (!string.IsNullOrEmpty(qty) && !int.TryParse(qty, out menge))
            {
                error = "Menge unlesbar: " + qty;
                return false;
            }
            double preis = o.LimitPrice, stopPreis = o.StopPrice;
            if (!string.IsNullOrEmpty(price) &&
                !double.TryParse(price, System.Globalization.NumberStyles.Float,
                                 System.Globalization.CultureInfo.InvariantCulture, out preis))
            {
                error = "Preis unlesbar: " + price;
                return false;
            }
            if (!string.IsNullOrEmpty(stop) &&
                !double.TryParse(stop, System.Globalization.NumberStyles.Float,
                                 System.Globalization.CultureInfo.InvariantCulture, out stopPreis))
            {
                error = "Stop unlesbar: " + stop;
                return false;
            }
            // Order: first the values, then ONE Change — each assignment
            // alone would make the platform revalidate immediately.
            o.Quantity = menge;
            if (!string.IsNullOrEmpty(price)) o.LimitPrice = preis;
            if (!string.IsNullOrEmpty(stop)) o.StopPrice = stopPreis;
            konto.Change(new[] { o });
            _log("Aenderung an NT8 uebergeben: " + o.OrderId + " (" + clientOrderId + ")");
            return true;
        }

        // ── Account events ────────────────────────────────────────

        private void OnOrderUpdate(object sender, OrderEventArgs e)
        {
            try
            {
                var a = sender as Account;
                Order o = e.Order;
                //: ``e.Order?.Name ?? e.OrderId`` did NOT work: for orders placed manually in
                //: the Control Center an order object arrives with
                //: Name = "" (empty string, not null), and ``??`` only applies
                //: to null. The result was an exec.order_state with an EMPTY identifier
                //: — QRIL could neither show nor cancel the order
                //: (measured 23.10.2026). Therefore explicitly check for empty and
                //: fall back to the OrderId as identifier.
                if (o == null && a?.Orders != null && !string.IsNullOrEmpty(e.OrderId))
                {
                    foreach (Order k in a.Orders)
                    {
                        if (k != null && k.OrderId == e.OrderId) { o = k; break; }
                    }
                }
                string kennung = o == null ? null : o.Name;
                string orderId = (o == null ? null : o.OrderId) ?? e.OrderId;
                if (string.IsNullOrEmpty(kennung)) kennung = orderId;
                if (string.IsNullOrEmpty(kennung))
                {
                    _log("OrderUpdate ohne Kennung verworfen (Status " + MapState(e.OrderState) + ")");
                    return;
                }
                OnOrderState?.Invoke(a?.Name ?? "", kennung, MapState(e.OrderState),
                                     (decimal)e.Filled, (decimal)e.AverageFillPrice,
                                     orderId ?? "",
                                     o?.Instrument == null ? "" : o.Instrument.FullName,
                                     OrdertypProp(o), ZahlPropOrNull(o, "LimitPrice"),
                                     ZahlPropOrNull(o, "StopPrice"), SeiteProp(o),
                                     ZahlPropOrNull(o, "Quantity"),
                                     MapStateRaw(e.OrderState));
            }
            catch (Exception ex) { _log("OrderUpdate-Fehler: " + ex.Message); }
        }

        private void OnExecutionUpdate(object sender, ExecutionEventArgs e)
        {
            try
            {
                var a = sender as Account;
                OnFill?.Invoke(a?.Name ?? "", e.OrderId ?? "", e.ExecutionId ?? "",
                               (decimal)e.Quantity, (decimal)e.Price, e.Time);
                // The same execution additionally as a journal row. Account and
                // instrument are mandatory here: `exec.fill` carries only the
                // order identifier, so the journal cannot show on
                // which account and contract the trade happened.
                //: In NT8 the instrument hangs on the ``Execution`` object, NOT on the
                //: EventArgs. Until 2026-10-26 it was read from the EventArgs — every
                //: journal row therefore arrived WITHOUT a contract (measured on all
                //: stored fills), and a fill without a contract appears in
                //: no chart. The same applies to commission.
                object ausfuehrung = Prop(e, "Execution") ?? (object)e;
                string inst = "";
                try
                {
                    object i = Prop(ausfuehrung, "Instrument");
                    if (i is Instrument instr) inst = InstrumentId(instr);
                }
                catch { }
                string seite = SeiteProp(ausfuehrung);
                decimal? provision = ZahlPropOrNull(ausfuehrung, "Commission");
                if (!string.IsNullOrEmpty(seite) && !string.IsNullOrEmpty(e.ExecutionId))
                {
                    OnAccountTrade?.Invoke(a?.Name ?? "", e.ExecutionId, inst, seite,
                                           (decimal)e.Quantity, (decimal)e.Price,
                                           e.Time, provision);
                }
            }
            catch (Exception ex) { _log("ExecutionUpdate-Fehler: " + ex.Message); }
        }

        private void OnPositionUpdate(object sender, PositionEventArgs e)
        {
            try
            {
                var a = sender as Account;
                decimal qty = e.MarketPosition == MarketPosition.Long ? e.Quantity
                            : e.MarketPosition == MarketPosition.Short ? -e.Quantity : 0m;
                Instrument inst = e.Position?.Instrument;
                decimal? pv, tk;
                string verfall, naechsterVerfall;
                Kontraktgroessen(inst, out pv, out tk, out verfall, out naechsterVerfall);
                OnPosition?.Invoke(a?.Name ?? "", InstrumentId(inst), qty,
                                   (decimal)e.AveragePrice, pv, tk, verfall, naechsterVerfall);
            }
            catch (Exception ex) { _log("PositionUpdate-Fehler: " + ex.Message); }
        }

        private void OnAccountItemUpdate(object sender, AccountItemEventArgs e)
        {
            try
            {
                var a = sender as Account;
                OnAccount?.Invoke(a == null ? "" : a.Name, e.AccountItem.ToString(), (decimal)e.Value,
                                  a == null ? "" : a.Provider.ToString(),
                                  a == null ? "" : a.ConnectionStatus.ToString());
            }
            catch (Exception ex) { _log("AccountItem-Fehler: " + ex.Message); }
        }

        private void OnAccountStatusUpdate(object sender, AccountStatusEventArgs e)
        {
            try
            {
                var a = sender as Account;
                _log("Kontostatus " + a?.Name + ": " + a?.ConnectionStatus + " / " + a?.AccountStatus);
                // New broker connection = new truth: report the snapshot again,
                // otherwise the state from BEFORE the interruption remains.
                if (a != null && a.ConnectionStatus == ConnectionStatus.Connected)
                {
                    // New broker connection = new truth. The diff basis is
                    // DISCARDED: what "was open before" is no longer evidence across
                    // an interruption. The first snapshot after the reconnect therefore
                    // carries NO derived FLAT — it can only report what it sees
                    // (complete decides).
                    lock (_bestandSync)
                    {
                        if (a.Name != null) _zuletztOffen.Remove(a.Name);
                    }
                    PositionenMelden(a);
                }
            }
            catch { }
        }

        // ── Helpers ───────────────────────────────────────────────

        private Instrument Resolve(string name)
        {
            try
            {
                return Instrument.GetInstrument(name, false) ?? Instrument.GetInstrument(name, true);
            }
            catch (Exception ex)
            {
                _log("GetInstrument(" + name + ") fehlgeschlagen: " + ex.Message);
                return null;
            }
        }

        /// <summary><c>EXCHANGE:FullName</c> — origin stays visible on the id.</summary>
        private static string InstrumentId(Instrument inst)
        {
            if (inst == null) return "NT8:?";
            string exchange = "NT8";
            try { if (inst.Exchange != null) exchange = inst.Exchange.ToString(); } catch { }
            return exchange + ":" + inst.FullName;
        }

        private static string StripVenue(string id)
        {
            if (string.IsNullOrEmpty(id)) return id;
            int i = id.IndexOf(':');
            return i > 0 ? id.Substring(i + 1) : id;
        }

        private static string Str(JsonObject o, string key)
        {
            try
            {
                var n = o[key];
                return n == null ? string.Empty : n.GetValue<string>();
            }
            catch { return string.Empty; }
        }

        private static double ParsePrice(JsonObject o, string key)
        {
            string s = Str(o, key);
            if (string.IsNullOrEmpty(s)) return 0d;
            return double.Parse(s, CultureInfo.InvariantCulture);
        }

        /// <summary>
        /// Duration of a time bar. NT8's timestamp is the CLOSE of the candle; the
        /// wire and the store carry the open. Weeks/months are calendar,
        /// not duration — nothing is subtracted there.
        /// </summary>
        private static TimeSpan Dauer(BarsPeriod p)
        {
            if (p == null) return TimeSpan.FromMinutes(1);
            switch (p.BarsPeriodType)
            {
                case BarsPeriodType.Second: return TimeSpan.FromSeconds(Math.Max(1, p.Value));
                case BarsPeriodType.Minute: return TimeSpan.FromMinutes(Math.Max(1, p.Value));
                case BarsPeriodType.Day: return TimeSpan.FromDays(Math.Max(1, p.Value));
                default: return TimeSpan.Zero;
            }
        }

        private static string TimeframeOf(BarsPeriod p)
        {
            if (p == null) return "1m";
            switch (p.BarsPeriodType)
            {
                case BarsPeriodType.Second: return p.Value + "s";
                case BarsPeriodType.Minute: return p.Value + "m";
                case BarsPeriodType.Day: return p.Value + "d";
                case BarsPeriodType.Week: return "1W";
                case BarsPeriodType.Month: return "1M";
                default: return "1m";
            }
        }

        private static OrderType ParseOrderType(string s)
        {
            switch ((s ?? "MARKET").ToUpperInvariant())
            {
                case "LIMIT": return OrderType.Limit;
                case "STOP": return OrderType.StopMarket;
                case "STOP_LIMIT": return OrderType.StopLimit;
                default: return OrderType.Market;
            }
        }

        private static TimeInForce ParseTif(string s)
        {
            switch ((s ?? "DAY").ToUpperInvariant())
            {
                case "GTC": return TimeInForce.Gtc;
                case "IOC": return TimeInForce.Ioc;
                case "OPG": return TimeInForce.Opg;
                case "GTD": return TimeInForce.Gtd;
                default: return TimeInForce.Day;
            }
        }

        /// <summary>NT8 OrderState → wire vocabulary (terminal_ng/execution/mapping.py).</summary>
        /// <remarks>
        /// COMPLETE over all 17 values of <see cref="OrderState"/> (as of NT8).
        /// Until 2026-10-28 three were missing: <c>CancelRejected</c>, <c>ChangeRejected</c>
        /// and <c>Unknown</c> fell into a <c>default</c> that returned <c>"UNKNOWN"</c>.
        /// The server ranked <c>UNKNOWN</c> highest and
        /// then discarded EVERY further message — 71 orders in PROD hung,
        /// 10 of them actually filled. A <c>default</c> for a state is
        /// therefore forbidden here: the three named values are explicit and
        /// return <c>null</c> (no lifecycle step), and the RAW VALUE always
        /// goes along (<see cref="MapStateRaw"/>) so the server need not guess.
        /// </remarks>
        public static string MapState(OrderState s)
        {
            switch (s)
            {
                case OrderState.Initialized: return "SUBMITTING";
                case OrderState.Submitted: return "SUBMITTED";
                case OrderState.Accepted:
                case OrderState.AcceptedByRisk: return "ACCEPTED";
                case OrderState.Working:
                case OrderState.TriggerPending: return "WORKING";
                case OrderState.PartFilled: return "PARTIAL";
                case OrderState.Filled: return "FILLED";
                case OrderState.CancelPending:
                case OrderState.CancelSubmitted:
                case OrderState.ChangePending:
                case OrderState.ChangeSubmitted: return "PENDING_CONFIRMATION";
                case OrderState.Cancelled: return "CANCELED";
                case OrderState.Rejected: return "REJECTED";
                // ``CancelRejected``/``ChangeRejected`` exist only in newer
                // NT8 builds — 8.1.8.4 (trading machine, build 29.10.2026)
                // does not know them: CS0117. Their meaning was "no
                // state change, the order lives on"; on this build
                // such a state falls under ``default`` -> null, i.e.
                // the same behavior. Deliberately NO replacement constant: an
                // invented enum member would be a claim nobody
                // can verify.
                case OrderState.Unknown: return null;
                default: return null;
            }
        }

        /// <summary>Raw value of the platform state — goes out with every state frame.</summary>
        /// <remarks>
        /// <c>OrderState.ToString()</c> is the only unambiguous answer. If a new value is
        /// added in a future NT8 version, it appears in the gateway's
        /// event log (<c>connector_order_events.state_raw</c>)
        /// and is thus a named finding instead of a poisoned order.
        /// </remarks>
        public static string MapStateRaw(OrderState s)
        {
            return s.ToString();
        }
    }
}
