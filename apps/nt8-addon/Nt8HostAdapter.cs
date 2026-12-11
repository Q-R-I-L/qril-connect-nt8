// QrilConnector.Nt8 — die Bindung an NinjaTrader 8.
//
// VERIFIKATIONSGRUNDLAGE (nicht angenommen, am 22.10.2026 am Zielsystem per
// Reflection gelesen; NT8 8.1.8.4, NinjaTrader.Core im Ordner bin):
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
//   * Enums: OrderState (16 Werte), OrderAction (Buy/BuyCover/Sell/SellShort),
//     OrderType (Limit/Market/MIT/StopLimit/StopMarket), TimeInForce (Day/Gtc/Ioc/Opg/Gtd),
//     MarketDataType (Ask/Bid/Last/...), BarsPeriodType (Tick/Second/Minute/Day/...)
//
// Alles, was NICHT von NT8 abhängt, liegt in QrilConnector.Core und ist dort
// gebaut und getestet. Diese Datei übersetzt nur.

using System;
using System.Collections.Generic;
using System.Globalization;
using System.Text.Json.Nodes;
using NinjaTrader.Cbi;
using NinjaTrader.Data;
using QrilConnector.Core;

namespace QrilConnector.Nt8
{
    /// <summary>Die Brücke NT8 → QRIL. Implementiert <see cref="IHostAdapter"/>.</summary>
    public sealed class Nt8HostAdapter : IHostAdapter, IDisposable
    {
        private readonly Action<string> _log;
        private readonly List<Account> _konten = new List<Account>();
        private readonly Dictionary<string, Instrument> _instrumente = new Dictionary<string, Instrument>();
        private readonly Dictionary<string, BarsRequest> _requests = new Dictionary<string, BarsRequest>();
        //: Reine Echtzeit-Abos (Tick-Periode). Getrennt von ``_requests``: diese
        //: Anfragen tragen KEINE Historie und haengen nicht am Update-Handler.
        private readonly Dictionary<string, BarsRequest> _tickAbos = new Dictionary<string, BarsRequest>();
        private readonly HashSet<string> _abonniert = new HashSet<string>(StringComparer.Ordinal);
        //: Kennung → Order-Objekt, wie NT8 sie uns nach ``Submit`` zurückgibt.
        //: Die Suche über ``Account.All`` allein war unzuverlässig (Befund E7:
        //: ``modify`` scheiterte mit „Order nicht gefunden", obwohl die Order
        //: lief): ``Account.Orders`` ist je Konto gefiltert und eine frisch
        //: übergebene Order steht dort nicht zwangsläufig sofort. Diese Karte
        //: ist KEIN zweiter Orderzustand — sie hält nur die Referenz, die NT8
        //: zum Ändern/Stornieren verlangt.
        private readonly Dictionary<string, Order> _orders =
            new Dictionary<string, Order>(StringComparer.Ordinal);
        //: Dieselbe Kennung → Konto, weil ``Account.Cancel/Change`` das Konto
        //: braucht und ``Order`` es nicht verlässlich mitführt.
        private readonly Dictionary<string, Account> _orderKonto =
            new Dictionary<string, Account>(StringComparer.Ordinal);

        //: Die Orderwache (Audit S1–S4, S6). Steht VOR jedem Submit, nicht daneben:
        //: ein Guard, den man auch überspringen kann, ist keine Grenze. Der
        //: Vorgabezustand ist „alles aus" — ein Add-on, das läuft, darf nicht
        //: allein deshalb Orders senden können.
        private readonly OrderGuard _wache = new OrderGuard(OrderGuardPolicy.FailClosed());

        /// <summary>Konfiguration der Orderwache (Allowlist, Limits, Freigabe).</summary>
        public OrderGuard Wache => _wache;

        //: Woher die Wache ihre Grenzen nimmt: aus der Policy-Datei des AGENTEN.
        //: Das Add-on liest sie nur — geschrieben wird sie von `qrconnect guard write`.
        //: Damit gibt es genau eine Stelle, an der Orderversand freigegeben wird, und
        //: sie ist eine Datei mit Pfad, Prüfsumme und Diff.
        private readonly OrderPolicyWatcher _policyWatcher = new OrderPolicyWatcher();
        private OrderPolicyLoad _policy = OrderPolicyLoad.Missing(OrderPolicyFile.DefaultPath());

        /// <summary>Zuletzt gelesene Policy (Zustand, Pfad, Fehler) — für Diagnose und UI.</summary>
        public OrderPolicyLoad Policy => _policy;

        /// <summary>Die Policy-Datei neu lesen und in die bestehende Wache übernehmen.</summary>
        public OrderPolicyLoad ReloadPolicy()
        {
            PolicyAnwenden(OrderPolicyFile.Load(_policyWatcher.Path));
            return _policy;
        }

        private void PolicyAnwenden(OrderPolicyLoad geladen)
        {
            if (geladen == null) return;
            _policy = geladen;
            //: fail-closed: eine kaputte Datei schaltet ab, sie lässt nicht „fast alles" durch.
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

        //: Wie viele 1m-Kerzen NT8 beim Abonnement als HISTORIE mitliefert.
        //:
        //: Warum es das gibt (gemessen 22.10.): mit ``1`` kommt genau EINE Kerze
        //: (``Historie geladen (1 Bars)``), und jede Luecke im Bestand bleibt fuer
        //: immer — der Chart zeigt dann eine zerrissene Serie (gemessen: 500
        //: Minuten mit 334 fehlenden, 40 Luecken, groesste 71 min). Mit einem
        //: Fenster fuellt NT8 beim Verbindungsaufbau nach, was ES SELBST hat.
        //: Bewusst kein 500er-Fenster als Standard: mit 500 Bars spielte NT8 den
        //: Tickvorrat nach (Event-Zeit lief 0,79x gegen die Uhr, Versatz 452 s).
        public int HistoryBars = 1;

        //: Ausgänge in den Connector. Werden vom Add-on gesetzt.
        public Action<string, string, decimal, decimal, DateTime> OnTick;      // instrument, seite, preis, menge, zeit
        public Action<string, string, DateTime, decimal, decimal, decimal, decimal, decimal, bool> OnBar;
        //: konto, kennung, status, filled, avg, venueOrderId, instrument,
        //: orderType, limitPrice, stopPrice, side, qty
        //: ``kennung`` ist der Ordername — NUR wenn der fehlt, die OrderId (siehe OnOrderUpdate).
        //: Ordertyp/Preis/Seite/Menge kamen bis 2026-10-26 NICHT mit: im Monitor
        //: standen „—", und der Chart konnte eine offene Limit-/Stop-Order nicht
        //: zeichnen, weil ihm der Preis fehlte. NT8 kennt alle fuenf am Order-Objekt.
        public Action<string, string, string, decimal, decimal, string, string, string, decimal?, decimal?, string, decimal?, string> OnOrderState;
        public Action<string, string, string, decimal, decimal, DateTime> OnFill;
        //: konto, fillId, instrument, seite, menge, preis, zeit, provision — die
        //: Ausführung als Journal-Zeile (auch für Handorders, die NICHT über QRIL
        //: liefen). Ohne diesen Ausgang gäbe es kein automatisches Journal.
        public Action<string, string, string, string, decimal, decimal, DateTime, decimal?> OnAccountTrade;
        //: konto, instrument, menge (vorzeichenbehaftet), avg, punktwert, tick —
        //: Punktwert/Tick kommen aus dem MasterInstrument: ohne sie kann QRIL
        //: Risiko/Reward und den PnL in Waehrung nicht rechnen (nur in Punkten).
        public Action<string, string, decimal, decimal, decimal?, decimal?, string, string> OnPosition;
        //: VOLLBESTAND (P0-WP2 Stufe 2.3): konto, snapshotId, takenAt (NT8-Zeit),
        //: vollstaendig, positions[], flatInstruments[], connectionStatus, fehler.
        //: ``complete = false`` heisst: die Erfassung ist gescheitert — der
        //: Empfänger darf daraus NICHTS ableiten (kein „flach", kein „0").
        public Action<string, string, DateTime, bool, JsonArray, JsonArray, string, string, DateTime, DateTime> OnPositionsSnapshot;
        //: Vollbestand der Orders (Paket 4): vollstaendig, orders[], connectionStatus,
        //: fehler, takenFrom, takenTo. Der vierte Zeuge neben OrderUpdate,
        //: ExecutionUpdate und dem Ledger des Servers.
        public Action<string, string, DateTime, bool, JsonArray, string, string, DateTime, DateTime> OnOrdersSnapshot;
        public Action<string, string, decimal, string, string> OnAccount;
        //: Historie-Import (jobId, chunkNo, instrumentId, records).
        public Action<string, int, string, JsonArray> OnHistChunk;
        public Action<string, string, string, int> OnHistDone;   // jobId, state, error, chunks
        /// <summary>Lebenszeichen je Tag: der Server-Waechter misst Arbeit, nicht Ticks.</summary>
        public Action<string, string> OnHistProgress;

        public Nt8HostAdapter(Action<string> log)
        {
            _log = log ?? (_ => { });
            //: Beim Start einmal lesen: eine vorhandene Policy gilt sofort, eine fehlende
            //: oder kaputte lässt alles aus (fail-closed).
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

        /// <summary>Konten-Discovery: was NT8 tatsächlich führt (nicht was wir hoffen).</summary>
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
        /// Stamm-Symbole (Roots), die diese Plattform liefern KANN.
        ///
        /// **Warum über <c>MasterInstrument.All</c> und nicht über
        /// <c>Instrument.All</c>:** letzteres enthält jeden je angelegten
        /// Kontrakt (gemessen 24.10.2026: 32 365 Einträge) — als Auswahl im
        /// Chart unbrauchbar. Der Master ist das handelbare Symbol; den
        /// passenden Kontrakt löst beim Abo <see cref="Resolve"/> auf, damit
        /// der Roll (GC 12-26 → GC 02-27) nicht in einer statischen Liste
        /// veraltet. Nur Instrumente, für die ein Datenanbieter eingetragen
        /// ist (gemessen: 385 von 1 874 Futures) — der Rest ist Karteileiche.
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
                        catch (Exception) { /* ein unlesbarer Master darf die Liste nicht kippen */ }
                    }
                }
                catch (Exception ex) { _log("Instrumentenliste nicht lesbar: " + ex.Message); }
                aus.Sort(StringComparer.OrdinalIgnoreCase);
                return aus;
            }
        }

        // ── Lebenszyklus ──────────────────────────────────────────

        /// <summary>
        /// Ausführungen eines Kontos — aus der Kontohistorie von NT8.
        /// </summary>
        /// <remarks>
        /// <b>Warum über Reflection:</b> <c>Account.Executions</c> steht im
        /// Reflection-Abzug vom 22.10.2026 nicht. Am 24.10. wurde es am
        /// Zielsystem nachgemessen (Collection&lt;Execution&gt; mit ExecutionId,
        /// Instrument, Order, MarketPosition, Quantity, Price, Time, Commission)
        /// — die Reflection bleibt trotzdem, weil sie bei einem anderen NT8-Build
        /// nicht bricht, sondern den Grund ins Protokoll schreibt.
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
                // Wie weit NT8 Ausführungen vorhält (Default konservativ).
                // Ohne das reicht die Sammlung oft nur bis zum letzten Neustart.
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

        /// <summary>Kauf/Verkauf aus <c>MarketPosition</c> oder <c>OrderAction</c>.</summary>
        private static string SeiteProp(object ausfuehrung)
        {
            // Reihenfolge nach Verlässlichkeit: die ORDER-Aktion sagt, was
            // getan wurde (Buy/Sell/SellShort/BuyToCover). ``MarketPosition``
            // allein reicht NICHT: bei einem Ausstieg steht dort „Flat", und
            // „Flat" verrät nicht, ob gekauft oder verkauft wurde. Genau daran
            // scheiterte die erste Fassung (24.10.: Historie gelesen, aber 0
            // Fills, weil jede Ausführung ohne Seite verworfen wurde).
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
            // Ohne Richtung ist ein Fill im Journal wertlos — nicht raten.
            return "";
        }

        /// <summary>Ordertyp des Order-Objekts als QRIL-Kennung (leer = unbekannt).</summary>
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

        /// <summary>Punktwert, Tick-Groesse und Verfall aus dem Instrument (null = unbekannt).
        ///
        /// ``Instrument.Expiry`` ist der Verfall des KONTRACTS (nicht des Symbols);
        /// bei Aktien/Indizes/CFDs ist das Feld ``DateTime.MinValue`` — dann bleibt
        /// es unbekannt, statt ein Datum zu behaupten. ``GetNextExpiry`` liefert
        /// den naechsten Verfall nach dem aktuellen; damit kennt QRIL den Roll
        /// broker-bestaetigt und nicht nur aus der MEI-Regelrechnung.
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

        /// <summary>Den GANZEN Positionsbestand eines Kontos melden.
        ///
        /// ``PositionUpdate`` feuert nur bei AENDERUNG. Nach einem Reconnect
        /// kannte QRIL deshalb keine offene Position mehr (gemessen 2026-10-26:
        /// die einzige Positionszeile war 2,6 Tage alt), und der Chart zeichnete
        /// eine Position, die es nicht mehr gab. Beim Binden des Kontos und bei
        /// jeder neuen Broker-Verbindung geht der Bestand deshalb komplett raus.
        /// </summary>
        /// <summary>Takt fuer den Positionsbestand (30 s) — siehe <see cref="PositionenMelden"/>.</summary>
        private System.Threading.Timer _positionsTakt;

        //: Sitzungskennung dieses Adapter-Lebens. Jeder Reconnect erzeugt einen
        //: neuen Adapter — damit ist „welcher Bestand gehoert zu welcher
        //: Verbindung" ohne Rätselraten beantwortbar.
        private readonly string _sitzung = Guid.NewGuid().ToString("N").Substring(0, 8);
        //: Monoton je Adapter. Zwei Bestände dürfen nie dieselbe Kennung tragen,
        //: auch wenn sie in derselben Millisekunde gelesen wurden.
        private long _snapshotZaehler;
        //: Zuletzt GEMELDETE offene Instrumente je Konto — Grundlage für
        //: ``flat_instruments`` („war offen, ist jetzt weg" ⇒ ausdrücklich flach).
        private readonly Dictionary<string, HashSet<string>> _zuletztOffen =
            new Dictionary<string, HashSet<string>>(StringComparer.OrdinalIgnoreCase);
        //: Zeitpunkt des zuletzt GESENDETEN Bestands je Konto (Veraltet-Schutz).
        private readonly Dictionary<string, DateTime> _zuletztBestand =
            new Dictionary<string, DateTime>(StringComparer.OrdinalIgnoreCase);
        private readonly object _bestandSync = new object();

        /// <summary>Den Bestand aller gebundenen Konten melden (Takt, 30 s).</summary>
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
        /// Den Positionsbestand eines Kontos als VOLLBESTAND melden (Stufe 2.3).
        ///
        /// Drei Aussagen, die der Einzelmeldung fehlen und ohne die „Position 0"
        /// nicht belegbar ist:
        /// <list type="bullet">
        /// <item><c>complete</c> — nur <c>true</c>, wenn die Schleife über
        /// <c>Account.Positions</c> FEHLERFREI durchlief und jede Zeile ein
        /// Instrument hatte. Jede Ausnahme setzt <c>false</c> + Fehlertext; sie
        /// wird nicht mehr nur geloggt.</item>
        /// <item><c>flat_instruments</c> — Instrumente, die im vorigen Bestand
        /// offen waren und jetzt fehlen, plus Zeilen mit Menge 0. „Fehlt" heisst
        /// nur dann „flach", wenn der Bestand vollständig ist.</item>
        /// <item><c>snapshot_id</c>/<c>taken_at</c> — Konto + Sitzung + Zähler +
        /// NT8-Zeit. Ohne sie ist ein verspäteter Bestand nicht als solcher
        /// erkennbar und könnte einen neueren überschreiben.</item>
        /// </list>
        /// </summary>
        private void PositionenMelden(Account a)
        {
            if (a == null) return;
            var senke = OnPositionsSnapshot;
            if (senke == null) return;                 // alter Kern ohne Bestandsframe

            // Erfassungsfenster (Auftrag A): Beginn und Ende des AUSLESENS, nicht
            // nur ein Zeitpunkt. Nur damit ist ein Fill „während der Erfassung"
            // von „danach" unterscheidbar — er darf nicht doppelt zählen.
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
                        // Eine Position ohne Instrument ist NICHT überspringbar:
                        // sie könnte die einzige offene sein. Der Bestand ist
                        // damit unvollständig — und das wird gesagt.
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
                    // JsonValue.Create statt impliziter Konvertierung: ein per
                    // Collection-Initialisierer erzeugtes JsonValue ist
                    // "customized" und scheitert beim Serialisieren mit
                    // frischen JsonSerializerOptions (am 28.10. im SelfTest
                    // gemessen). ``Add(string)`` hätte genau das getan.
                    else flach.Add(JsonValue.Create(inst));   // ausdrücklich flache Zeile
                }
            }
            catch (Exception ex)
            {
                // Früher: nur Log. Jetzt Teil der Aussage — der Bestand ist
                // unvollständig und darf keine Position löschen.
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
                    // „war offen, ist jetzt weg" ⇒ flach. NUR bei vollständigem
                    // Bestand: sonst wäre eine abgerissene Erfassung ein Flattern.
                    foreach (string i in vorher)
                        if (!jetztOffen.Contains(i)) flach.Add(JsonValue.Create(i));
                }
                DateTime letzter;
                if (_zuletztBestand.TryGetValue(konto, out letzter) && takenAt < letzter)
                {
                    // Verspäteter Bestand (Timer-Überholung): NICHT senden. Ein
                    // älterer Stand darf einen neueren nicht überschreiben.
                    _log("Positionsbestand verworfen (älter als der gesendete) " + konto);
                    return;
                }
                long nr = ++_snapshotZaehler;
                string snapshotId = konto + "-" + _sitzung + "-" + nr.ToString(CultureInfo.InvariantCulture)
                    + "-" + takenAt.ToString("yyyyMMdd'T'HHmmssfff'Z'", CultureInfo.InvariantCulture);
                string fehlerText = fehler.Count == 0 ? null : string.Join(" | ", fehler);
                senke(konto, snapshotId, takenAt, vollstaendig, zeilen, flach, status,
                      fehlerText, takenFrom, takenTo);
                // Dauer mitloggen: eine Erfassung, die länger als
                // KONSISTENZ_MAX_S (2 s) braucht, gilt serverseitig als
                // inkonsistent und begruendet keinen Zustand.
                double dauerMs = (takenTo - takenFrom).TotalMilliseconds;
                if (dauerMs > 2000.0)
                    _log("Positionsbestand dauerte " + dauerMs.ToString("0", CultureInfo.InvariantCulture)
                         + " ms — als inkonsistent markiert");
                _zuletztBestand[konto] = takenAt;
                if (vollstaendig) _zuletztOffen[konto] = jetztOffen;
            }
        }

        // ── Orderbestand (Paket 4 des NT8-Auftrags) ──────────────────────────
        // ``OrderUpdate`` feuert nur bei AENDERUNG. Geht eine Meldung verloren
        // (Transport, Verwurf, Neustart), bleibt die Order in QRIL fuer immer
        // UNKNOWN — am Zielsystem 03.12.2026: 76 Orders. Der Bestand aus
        // ``Account.Orders`` ist der vierte Zeuge: er sagt, was am Markt LIEGT.
        //: Takt fuer den Orderbestand (300 s). Haeufiger waere Last ohne neue
        //: Aussage; seltener liesse einen Reconnect zu lange blind.
        private System.Threading.Timer _ordersTakt;
        private DateTime _letzterOrderbestand = DateTime.MinValue;

        /// <summary>Vollbestand der Orders aller gebundenen Konten (Takt).</summary>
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
        /// Den Orderbestand eines Kontos als VOLLBESTAND melden.
        ///
        /// Drei Aussagen wie beim Positionsbestand: ``complete`` nur, wenn die
        /// Schleife ueber <c>Account.Orders</c> fehlerfrei durchlief und JEDE
        /// Order eine Kennung hatte; sonst der Fehlertext. ``snapshot_id`` mit
        /// Konto + Sitzung + Zaehler + Zeit, damit ein verspaeteter Bestand
        /// nicht einen neueren ueberschreibt. Und je Order Kennung, Venue-Kennung,
        /// Instrument, Seite, Typ, Menge, gefuellt, Preis/Stop und Zustand — genau
        /// die Felder, mit denen der Server den Ledger abgleichen kann.
        /// </summary>
        private void OrderbestandMelden(Account a)
        {
            if (a == null) return;
            var senke = OnOrdersSnapshot;
            if (senke == null) return;               // alter Kern ohne diesen Frame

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
                    // Manuell im Control-Center gesetzte Orders tragen Name = ""
                    // (leerer String, nicht null) — die OrderId ist dann die
                    // einzige Kennung. Genau daran scheiterte am 23.10. die
                    // Zuordnung von Handorders.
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
                if (takenAt < _letzterOrderbestand) return;      // Ueberholung
                long nr = ++_snapshotZaehler;
                string snapshotId = konto + "-" + _sitzung + "-o" + nr.ToString(CultureInfo.InvariantCulture)
                    + "-" + takenAt.ToString("yyyyMMdd'T'HHmmssfff'Z'", CultureInfo.InvariantCulture);
                string fehlerText = fehler.Count == 0 ? null : string.Join(" | ", fehler);
                senke(konto, snapshotId, takenAt, vollstaendig, zeilen, status,
                      fehlerText, takenFrom, takenTo);
                _letzterOrderbestand = takenAt;
            }
        }

        /// <summary>Konten binden. Wird bei State.Active des Add-ons gerufen.</summary>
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
                    // Bestand sofort melden — sonst haengt die Flaeche an einem
                    // Stand, den nur ein Ereignis aktualisiert haette.
                    PositionenMelden(a);
                    OrderbestandMelden(a);
                }
                // AccountStatusUpdate haengt am TYP, nicht am Konto (CS0176).
                if (!_statusGebunden)
                {
                    Account.AccountStatusUpdate += OnAccountStatusUpdate;
                    _statusGebunden = true;
                }
                if (_konten.Count == 0)
                    _log("KEIN Konto verbunden — NT8 hat keine Broker-Verbindung");
                // Alle 30 s den Bestand nachreichen: `PositionUpdate` feuert nur
                // bei AENDERUNG, eine stundenlange Position galt in QRIL sonst
                // als „unbestaetigt" (gemessen 2026-10-26: +2 MNQ, 25 min ohne
                // Ereignis). Der Takt kostet nichts — er liest nur `a.Positions`.
                if (_positionsTakt == null)
                {
                    _positionsTakt = new System.Threading.Timer(_ => PositionenTakt(), null,
                                                                30000, 30000);
                }
                // Orderbestand seltener (300 s): er aendert sich nur, wenn jemand
                // handelt, und jede Meldung ist ein vollstaendiger Frame.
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

        // ── Marktdaten ────────────────────────────────────────────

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

            // Der BarsRequest öffnet das Abonnement beim Datenanbieter. Ohne ihn
            // bleibt MarketDataUpdate still — "angemeldet" ist nicht "bekommt Daten".
            try
            {
                // Fenstergroesse aus ``HistoryBars`` (Konfiguration ``history_bars``).
                // Standard 1 = nur der Anker, damit das Abonnement aufgeht und NT8
                // nicht den Tickvorrat nachspielt. Ein groesseres Fenster fuellt beim
                // Verbindungsaufbau Luecken im Bestand — aber nur, was NT8 selbst hat.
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
                    // Die gelieferte Historie sind ABGESCHLOSSENE Bars - sie gehoeren
                    // in den Bestand. Ohne diesen Versand entstehen erst Kerzen, wenn
                    // der Live-Handler feuert; der tut es am Zielsystem (noch) nicht.
                    if (anzahl > 0) SendeHistorie(name, req);
                });
                lock (_sync) _requests[name] = request;
                _log("Abonniert: " + name + " (" + inst.FullName + ")");

                // ── ZWEITES Abo: der ECHTE Tick-Strom ──────────────────────────
                // Ein Minuten-BarsRequest speist MarketDataUpdate aus dem Serien-
                // CACHE: im Betrieb lag der Strom damit konstant hinter der Uhr
                // (gemessen 22.10. abends: Median 98 s — ueber ALLE vier
                // Instrumente gleich, also eine gemeinsame Quelle, nicht der
                // Broker). Fuer den echten Strom braucht es ein Abo mit
                // Tick-Periode. Es dient NUR dem Abonnement: daraus wird keine
                // Historie gesendet und kein Update-Handler gehaengt (ein
                // Tick-Bars-Update wuerde als Kerze mit unbekanntem Zeitrahmen
                // beim Server landen und dort abgewiesen).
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
                // Das Tick-Abo mit abraeumen — sonst haelt NT8 die Subscription
                // weiter offen, obwohl QRIL das Instrument abbestellt hat.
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
                    // Voll qualifiziert: NinjaTrader.Client fuehrt denselben Typnamen,
                    // ohne Angabe ist der Verweis mehrdeutig (CS0433).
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

        //: Zaehler, damit im Log sichtbar ist, ob der NT8-Bar-Handler ueberhaupt feuert.
        private int _barAufrufe;
        private int _barGesendet;

        /// <summary>
        /// Sendet die gelieferte Historie als abgeschlossene Kerzen. Der letzte
        /// Eintrag bleibt aussen vor, wenn er die laufende Kerze ist — der Server
        /// schreibt ausschliesslich finale Kerzen in den Bestand.
        /// </summary>
        // ── Historie-Import ───────────────────────────────────────────────
        //
        // Warum Tageweise und auf einem eigenen Thread: ein BarsRequest mit
        // Tick-Periode ueber 30 Tage laedt Millionen von Bars in den Speicher
        // und laeuft im Callback-Thread der Plattform. Der Import arbeitet
        // deshalb Tag fuer Tag, wartet je Tag auf die Antwort und schickt in
        // Bloecken — der Live-Strom bleibt unberuehrt.

        //: 400 statt 2000: ein 2.000er-Block ist ~220 KB JSON und liegt damit
        //: direkt an der 256-KB-Framegrenze des Servers. Am 23.10. kamen die
        //: Bloecke deshalb nicht an (Auftrag blieb auf 0 Zeilen, waehrend der
        //: Client 12 Mio Ticks "gesendet" meldete). 400 Zeilen sind ~45 KB.
        private const int HistBlock = 1200;

        /// <summary>
        /// Obergrenze eines Blocks in Nutzdaten-Bytes (Ziel, nicht Grenze des
        /// Servers). 256 KB sind die Größe, die im Betrieb Latenz und Speicher
        /// klein hält; siehe <see cref="SendeBloecke"/> für den Vorfall, der
        /// diese Grenze erzwungen hat.
        /// </summary>
        private const int HistBlockBytes = 256 * 1024;

        /// <summary>Instrument zu einer QRIL-Kennung (``Globex:MNQ 12-26``) finden.</summary>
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
            // Fallback für Historie: ein Import darf auch ein Instrument holen,
            // das (noch) nicht abonniert ist — sonst ist „lade die Historie von
            // NQ" nur für Symbole möglich, die schon im Chart stehen. NT8 löst
            // den Namen selbst auf (auch kontinuierliche Reihen wie ``MNQ ##-##``).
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

        /// <summary>Instrumente, die die Plattform liefern KANN (Katalog, §7).</summary>
        /// <remarks>
        /// Stamm-Symbole der Futures mit Datenanbieter — der Kontrakt rollt, der
        /// Katalog soll nicht mit jedem Roll monatlich veralten. Quelle ist
        /// <c>MasterInstrument.All</c> (per Reflection am Host belegt:
        /// <c>Collection&lt;MasterInstrument&gt; All</c>, Eigenschaften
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

        /// <summary>Zeitrahmen-Text (1m, 5m, 1h, 1D, 1W, 1M) → NT8-Period.</summary>
        /// <remarks>
        /// Kein Raten: ein unbekannter Text ergibt <c>null</c> und der Auftrag wird
        /// benannt abgelehnt. Gross-/Kleinschreibung ist bedeutungstragend —
        /// <c>1M</c> ist ein Monat, <c>1m</c> eine Minute.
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

        /// <summary>Bar-Historie (Kerzen) fuer einen Zeitraum holen und blockweise senden.</summary>
        /// <remarks>
        /// Das ist der billige Weg zur vollstaendigen Historie: ein Tag sind 1.440
        /// 1m-Kerzen statt ~10 Mio Ticks. GetTime/GetOpen.. liefern die Bar-Werte
        /// (per Reflection belegt). Fuer Tages-/Wochen-/Monatskerzen wird das DATUM
        /// 00:00 UTC gesendet (Handelstag), fuer Intraday die echte UTC-Zeit — der
        /// Server richtet Kerzen epoche-aligned aus.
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
                    // 180 s: eine Tagesreihe braucht gemessen 60-90 s, ein Jahr
                    // 1m-Kerzen deutlich weniger — aber NT8 liefert asynchron.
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
            // Diagnose: ohne diese Zeile war im Log nicht zu sehen, ob der
            // Import ueberhaupt startet (am 23.10. kam hist.request an, danach
            // schwieg der Adapter).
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
                // ERSTER Versuch ist der Sammelzug: ``BarsRequest(inst, barsBack)``
                // ist der Konstruktor, der im Betrieb nachweislich einen Callback
                // ausloest (er traegt das 1m-Abo). Der Datums-Konstruktor blieb am
                // 23.10. bei historischen Tagen still — dann laeuft die
                // Tagesschleife darunter als zweiter Weg.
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
                        // Lebenszeichen VOR der Anfrage: ein Tag MNQ braucht in NT8
                        // gemessen 60-90 s; ohne diese Zeile sieht der Server nur
                        // Stille und hielt den Auftrag fuer tot (23.10.: drei
                        // Auftraege gleichzeitig als FEHLER abgebrochen).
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

                    // 120 s: ein Tag MNQ hat ~4 Mio Ticks, NT8 braucht dafuer
                    // gemessen 60-90 s. 25 s hat den Tag still verworfen.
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
        /// Schneidet eine Tagesreihe in Blöcke und gibt sie weiter.
        ///
        /// **Nach BYTES, nicht nach Zeilen.** Am 24.10.2026 live: der Client
        /// sendete einen 19-MB-Frame, der Server schloss mit 1009 („Message
        /// Too Big", Grenze 16 MiB), der Client reconnectete im Sekundentakt
        /// und schickte denselben Frame erneut — eine Schleife, in der 1,4 Mio
        /// Frames verworfen wurden und drei Importe still starben. Die
        /// Zeilenzahl allein begrenzt die Größe nicht: ein Record kann je nach
        /// Instrument und Feldern stark schwanken.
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

        /// <summary>1-Tick-Bars → JSON-Zeilen. Ein Bar je Trade (Preis, Menge, Zeit).</summary>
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
                catch (Exception) { /* ein unlesbarer Bar darf den Tag nicht kippen */ }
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
                    // Ohne Kennung oder Zeitrahmen ist die Reihe nicht adressierbar —
                    // benennen statt eine Ausnahme bis zum Serienabbruch laufen lassen.
                    _log("Historie " + name + ": ohne Instrument/Timeframe nicht sendbar (id='"
                         + id + "', tf='" + tf + "')");
                    return;
                }
                int n = bars.Count;
                int gesendet = 0;
                int uebersprungen = 0;
                // Fenstergroesse = angeforderte Tiefe (``history_bars``), nicht 500.
                // Gemessen 27.10.: der BarsRequest holte 2000 Bars, gesendet wurden
                // dennoch nur 499 — die Kerzen vom 26.10. waren damit unerreichbar,
                // obwohl NT8 sie geliefert hatte. Der Stoss passt in den Puffer
                // (20.000 Frames gegen 4 x 2.000 Kerzen); die Untergrenze 500 haelt
                // den Chart-Erstaufbau bei kleinen ``history_bars`` unveraendert.
                int fenster = Math.Max(500, HistoryBars);
                int von = Math.Max(0, n - fenster);
                for (int i = von; i < n - 1; i++)
                {
                    // Ein einzelner unlesbarer Bar darf nicht die ganze Historie
                    // verwerfen: gemessen am 22.10. brach ES mit NullReferenceException
                    // ab, waehrend die anderen drei Instrumente je 499 Kerzen lieferten.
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
                // ── EINE Quelle je Identität ────────────────────────────────
                // Die Live-Minutenkerze baut der Connector aus dem Tickstrom
                // (dieselben Trades, dieselbe Bucket-Regel). NT8s Serien-Update
                // hier ebenfalls zu veröffentlichen hieße: zwei Schreiber unter
                // derselben (instrument, tf, ts_open) — der Bestand nimmt die
                // erste Fassung, und im Chart wechseln sich zwei ab (gemessen
                // 23.10.2026: 738 vs 757 Kontrakte in derselben Minute).
                // Die HISTORIE beim Verbindungsaufbau (``SendeHistorie``) bleibt:
                // sie füllt Minuten, die der Aggregator nicht mehr kennt.
                _ = series;
            }
            catch (Exception ex) { _log("Bar-Fehler: " + ex.Message); }
        }

        // ── Ausführung ────────────────────────────────────────────

        /// <summary>
        /// Ist das Konto ein Simulationskonto? Über den <c>Provider</c>, nicht über
        /// den Namen: Kontonamen sind frei wählbar, der Provider nicht. Ist die
        /// Frage nicht beantwortbar, gilt das Konto als **live** — die Wache
        /// blockt dann, und das ist die richtige Richtung (fail-closed).
        /// </summary>
        private static bool IstSimKonto(Account konto)
        {
            try
            {
                if (konto == null) return false;
                //: ``Account.Provider`` ist in NT8 KEIN string, sondern ein eigener
                //: Typ (am Zielsystem gemessen: CS0019 bei ``?? string.Empty``).
                //: ``Convert.ToString`` deckt Enum und Referenztyp ab, ohne eine
                //: Null-Prüfung zu erfinden, die der Compiler als „immer false"
                //: meldet.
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
        /// Order an NT8 übergeben. Erfolg heißt: an die Plattform übergeben —
        /// NICHT brokerseitig akzeptiert (siehe ARCHITECTURE.md).
        /// </summary>
        public bool SubmitOrder(JsonObject intent, out string platformOrderId, out string error)
        {
            platformOrderId = string.Empty;
            error = string.Empty;
            try
            {
                //: Geänderte Policy greift ohne NT8-Neustart (der riss die Datenstrecke ab).
                //: Ein `stat` je Order, nicht je Tick.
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
                //: Schutzorder-Preise als EIGENE Felder (``stop`` ist der Trigger
                //: einer Stop-Order und bleibt fuer STOP-Entries frei).
                string slRoh = Str(intent, "sl_price");
                string tpRoh = Str(intent, "tp_price");
                bool hatSchutz = !string.IsNullOrEmpty(slRoh) || !string.IsNullOrEmpty(tpRoh);
                double slPreis = 0d, tpPreis = 0d;

                // NT8 rechnet in double; die Umrechnung passiert genau hier und
                // nirgends sonst (Preise bleiben sonst Decimal).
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
                // ── Bracket: Einstieg + SL + TP in EINEM Submit, mit OCO-Kennung ──
                // Warum nicht erst nach dem Fill (so war es bis hier): zwischen
                // Fill und dem Anlegen der Schutzorders liegt ein Fenster, in dem
                // die Position offen und ungeschuetzt ist — stirbt das Add-on
                // darin, bleibt sie es. Die Gruppe geht deshalb zusammen raus;
                // NT8 aktiviert die OCO-Kinder mit dem Fill des Einstiegs und
                // storniert beim Ausloesen des einen den anderen.
                // (Muster abgeschaut von hunter547/ninjatrader-bridge, das genau
                // so drei Orders mit derselben ocoId anlegt.)
                // ── Orderwache (Audit S1–S6) ────────────────────────────────
                // Vor dem Anlegen, nicht nach dem Senden: die Wache entscheidet
                // über die Absicht, nicht über ein Ergebnis. Ablehnung ist lokal
                // und endgültig — es wird nichts an NT8 uebergeben, was hier
                // schon scheitert.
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

                //: Zweite Idempotenz-Schicht, weil das Kennungsregister der Wache
                //: im SPEICHER liegt: nach einem Neustart des Add-ons ist es leer.
                //: NT8 kennt die Order aber weiterhin unter ihrem Namen — also
                //: dort nachsehen, bevor eine zweite mit derselben Kennung entsteht.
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
        /// Storno über die <c>client_order_id</c>. Die Order trägt beim Anlegen ihren
        /// Namen (siehe <see cref="SubmitOrder"/>), deshalb ist der Name der Schlüssel —
        /// eine eigene Zuordnungstabelle wäre eine zweite Wahrheit.
        /// </summary>
        public bool CancelOrder(string clientOrderId, out string error)
        {
            error = string.Empty;
            try
            {
                // Referenz aus dem Submit zuerst (dieselbe Ursache wie bei
                // ``ChangeOrder``): die Order ist bekannt, auch wenn sie in
                // ``Account.Orders`` noch nicht steht.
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
                        //: Die Kennung einer Handorder ist manchmal der Name, manchmal
                        //: nur die OrderId (siehe OnOrderUpdate) — beides muss treffen,
                        //: sonst ist „stornieren" eine Funktion, die es nur auf dem
                        //: Papier gibt.
                        if (o == null) continue;
                        if (o.Name != clientOrderId && o.OrderId != clientOrderId) continue;
                        // NT8s OrderState kennt KEIN "Expired" (verifiziert: 16 Werte,
                        // Endzustaende sind Filled/Cancelled/Rejected).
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
        /// Ändert Preis/Stop/Menge einer offenen Order (NinjaTrader <c>Account.Change</c>).
        ///
        /// Dieselbe Suche wie beim Storno: Name ODER OrderId. Der Plattform-Name ist
        /// die Kennung, die QRIL vom Zustandsframe bekommt — eine eigene Zuordnung
        /// wäre eine zweite Wahrheit.
        /// </summary>
        public bool ChangeOrder(string clientOrderId, string? price, string? stop, string? qty,
                                out string error)
        {
            error = string.Empty;
            try
            {
                // 1) Bevorzugt die Referenz aus dem Submit (siehe ``_orders``):
                //    sie existiert auch dann, wenn die Order in ``Account.Orders``
                //    noch nicht auftaucht — genau daran scheiterte ``modify`` am
                //    23.10. („Order nicht gefunden", obwohl die Order lief).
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
                    return false;                  // beendet/unlesbar — nicht weitersuchen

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
        /// Eine Order ändern — die eine Stelle, an der Preis/Stop/Menge gesetzt
        /// werden. Getrennt, weil zwei Wege hierher führen (Referenz aus dem
        /// Submit, Suche über ``Account.Orders``) und beide identisch prüfen müssen.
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
            // Reihenfolge: erst die Werte, dann EIN Change — jede Zuweisung
            // allein wuerde die Plattform sofort neu validieren.
            o.Quantity = menge;
            if (!string.IsNullOrEmpty(price)) o.LimitPrice = preis;
            if (!string.IsNullOrEmpty(stop)) o.StopPrice = stopPreis;
            konto.Change(new[] { o });
            _log("Aenderung an NT8 uebergeben: " + o.OrderId + " (" + clientOrderId + ")");
            return true;
        }

        // ── Konto-Events ──────────────────────────────────────────

        private void OnOrderUpdate(object sender, OrderEventArgs e)
        {
            try
            {
                var a = sender as Account;
                Order o = e.Order;
                //: ``e.Order?.Name ?? e.OrderId`` griff NICHT: bei manuell im
                //: Control-Center gesetzten Orders kommt ein Order-Objekt mit
                //: Name = "" (leerer String, nicht null), und ``??`` greift nur
                //: bei null. Ergebnis war ein exec.order_state mit LEERER Kennung
                //: — QRIL konnte die Order weder anzeigen noch stornieren
                //: (gemessen 23.10.2026). Deshalb explizit auf leer pruefen und
                //: notfalls die OrderId als Kennung nehmen.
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
                // Dieselbe Ausführung zusätzlich als Journal-Zeile. Konto und
                // Instrument sind hier Pflicht: `exec.fill` trägt nur die
                // Order-Kennung, und damit ist im Journal nicht zu sehen, auf
                // welchem Konto und Kontrakt gehandelt wurde.
                //: Das Instrument haengt in NT8 am ``Execution``-Objekt, NICHT am
                //: EventArgs. Bis 2026-10-26 wurde es am EventArgs gelesen — jede
                //: Journal-Zeile kam deshalb OHNE Kontrakt an (gemessen an allen
                //: gespeicherten Fills), und ein Fill ohne Kontrakt erscheint in
                //: keinem Chart. Gleiches gilt fuer die Provision.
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
                // Neue Broker-Verbindung = neue Wahrheit: Bestand erneut melden,
                // sonst bleibt der Stand von VOR der Unterbrechung stehen.
                if (a != null && a.ConnectionStatus == ConnectionStatus.Connected)
                {
                    // Neue Broker-Verbindung = neue Wahrheit. Die Diff-Basis wird
                    // VERWORFEN: was „vorher offen" war, ist über eine
                    // Unterbrechung hinweg kein Beleg mehr. Der erste Bestand
                    // nach dem Reconnect trägt deshalb KEIN abgeleitetes FLAT —
                    // er kann nur melden, was er sieht (complete entscheidet).
                    lock (_bestandSync)
                    {
                        if (a.Name != null) _zuletztOffen.Remove(a.Name);
                    }
                    PositionenMelden(a);
                }
            }
            catch { }
        }

        // ── Hilfen ────────────────────────────────────────────────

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

        /// <summary><c>EXCHANGE:FullName</c> — die Herkunft bleibt an der Kennung sichtbar.</summary>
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
        /// Dauer einer Zeit-Bar. NT8s Zeitstempel ist der SCHLUSS der Kerze; der
        /// Draht und der Bestand fuehren den Anfang. Wochen/Monate sind Kalender,
        /// keine Dauer — dort wird nichts abgezogen.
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

        /// <summary>NT8-OrderState → Drahtvokabular aus terminal_ng/execution/mapping.py.</summary>
        /// <remarks>
        /// VOLLSTÄNDIG über alle 17 Werte von <see cref="OrderState"/> (Stand NT8).
        /// Bis 2026-10-28 fehlten drei: <c>CancelRejected</c>, <c>ChangeRejected</c>
        /// und <c>Unknown</c> fielen in ein <c>default</c>, das <c>"UNKNOWN"</c>
        /// lieferte. Der Server führte <c>UNKNOWN</c> mit dem höchsten Rang und
        /// verwarf danach JEDE weitere Meldung — 71 Orders in PROD hingen fest,
        /// 10 davon real gefüllt. Ein <c>default</c> auf einen Zustand ist
        /// deshalb hier verboten: die drei genannten Werte sind benannt und
        /// liefern <c>null</c> (kein Lebenszyklus-Schritt), und der ROHWERT geht
        /// immer mit (<see cref="MapStateRaw"/>), damit der Server nicht raten muss.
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
                // ``CancelRejected``/``ChangeRejected`` gibt es erst in neueren
                // NT8-Fassungen — 8.1.8.4 (Handelsrechner, Build 29.10.2026)
                // kennt sie nicht: CS0117. Ihre Bedeutung war „kein
                // Zustandswechsel, die Order lebt weiter"; auf dieser Fassung
                // faellt ein solcher Zustand unter ``default`` -> null, also
                // dasselbe Verhalten. Bewusst KEINE Ersatz-Konstante: ein
                // erfundenes enum-Mitglied waere eine Behauptung, die niemand
                // pruefen kann.
                case OrderState.Unknown: return null;
                default: return null;
            }
        }

        /// <summary>Rohwert des Plattformzustands — geht mit jedem Zustandsframe raus.</summary>
        /// <remarks>
        /// <c>OrderState.ToString()</c> ist die einzige eindeutige Auskunft. Kommt in
        /// einer künftigen NT8-Version ein neuer Wert dazu, steht er im
        /// Ereignisprotokoll des Gateways (<c>connector_order_events.state_raw</c>)
        /// und ist damit ein benannter Befund statt einer vergifteten Order.
        /// </remarks>
        public static string MapStateRaw(OrderState s)
        {
            return s.ToString();
        }
    }
}
