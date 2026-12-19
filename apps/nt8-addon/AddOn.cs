// The NT8 entry point: AddOnBase derivation, configuration, lifecycle.
//
// Verified (reflection dump on the target system): AddOnBase inherits from
// NinjaTrader.NinjaScript.NinjaScript and offers overridable
//   void OnStateChange(), void OnWindowCreated(Window), OnWindowDestroyed(Window)
// NinjaScript provides State (enum), Name, Description.
//
// An add-on without OnStateChange wiring would install and do nothing —
// exactly the state later reported as "doesn't work".

using System;
using System.Collections.Generic;
using System.IO;
using System.Text.Json.Nodes;
using NinjaTrader.Cbi;
using NinjaTrader.NinjaScript;
using QrilConnector.Core;

namespace QrilConnector.Nt8
{
    /// <summary>The add-on class that NT8 loads on startup.</summary>
    public class QrilConnectorAddOn : AddOnBase
    {
        private QrilRuntime _runtime;
        private HistoryPipeHost _historyPipe;

        protected override void OnStateChange()
        {
            switch (State)
            {
                case State.SetDefaults:
                    Name = "QRIL Connector";
                    Description = "Sendet Marktdaten und Kontozustand an QRIL (ausgehender Kanal) "
                                  + "und liefert Historie über das lokale Rohr aus.";
                    break;

                case State.Active:
                    try
                    {
                        _runtime = new QrilRuntime(QrilLog.Write);
                        _runtime.Start();
                    }
                    catch (Exception ex)
                    {
                        QrilLog.Write("Start fehlgeschlagen: " + ex);
                    }
                    //: The history service is DELIBERATELY not tied to the
                    //: QRIL configuration: it is the core of the open product
                    //: ("export without a manual CSV step"). Without
                    //: `C:\qril\connector.json` the add-on has so far stayed passive —
                    //: then there would also be no way to fetch history.
                    StartHistoryPipe();
                    break;

                case State.Terminated:
                    StopHistoryPipe();
                    try { _runtime?.Dispose(); } catch { }
                    _runtime = null;
                    QrilLog.Write("Add-on beendet");
                    break;
            }
        }

        /// <summary>
        /// Starts the raw pipe (`\\.\pipe\qril-connect`, protocol 1: history and snapshot).
        /// Can be disabled via `%LOCALAPPDATA%\QRIL Connect\connect.json`
        /// (old installs: `C:\qril\connect.json`) → <c>{"history_pipe": 0}</c>;
        /// Source is `Nt8HistorySource` (BarsRequest).
        /// </summary>
        private void StartHistoryPipe()
        {
            try
            {
                if (HistoryPipeEnabled() == false)
                {
                    QrilLog.Write("history: abgeschaltet (connect.json: history_pipe=0)");
                    return;
                }
                Version version = typeof(QrilConnectorAddOn).Assembly.GetName().Version;
                string addonVersion = version != null ? version.ToString() : "0";
                string ntVersion = "";
                try { ntVersion = typeof(Account).Assembly.GetName().Version?.ToString() ?? ""; }
                catch { }
                //: One pipe, two capabilities: history (WP-04) and price snapshot (OB-06).
                var server = new AddonServer(
                    new Nt8HistorySource(QrilLog.Write), addonVersion, ntVersion, QrilLog.Write,
                    new Nt8QuoteSource(QrilLog.Write), OrderSink());
                _historyPipe = new HistoryPipeHost(server, HistoryWire.PipeName, QrilLog.Write);
                _historyPipe.Start();
            }
            catch (Exception ex)
            {
                // A pipe that fails to start must not bring down the live channel.
                QrilLog.Write("history: pipe not started: " + ex.GetType().Name + ": " + ex.Message);
                _historyPipe = null;
            }
        }

        /// <summary>
        /// The order sink hangs off the RUNNING adapter — only it knows the guard with the policy.
        ///
        /// Without an adapter (start failed, or the pipe service starts before it) no sink
        /// is offered: the greeting then says "no orders", and the agent replies
        /// `NO_ORDER_SERVICE`, instead of sending an order that nobody checks.
        /// </summary>
        private IOrderSink OrderSink()
        {
            Nt8HostAdapter host = _runtime == null ? null : _runtime.Host;
            if (host == null)
            {
                QrilLog.Write("orders: kein Adapter — der Rohrdienst bietet order.submit nicht an");
                return null;
            }
            return new HostOrderSink(host);
        }

        private void StopHistoryPipe()
        {
            try { _historyPipe?.Dispose(); } catch { }
            _historyPipe = null;
        }

        /// <summary>Default ON. Only an explicit 0 switches it off.</summary>
        private static bool HistoryPipeEnabled()
        {
            return AddonSwitches.HistoryPipeEnabled(AddonConfig.ReadText());
        }
    }

    /// <summary>
    /// Reads the optional switch file: <c>%LOCALAPPDATA%\QRIL Connect\connect.json</c>, or the
    /// legacy <c>C:\qril\connect.json</c> when only that one exists. Shared by the add-on and the
    /// runtime so both read the same bytes.
    /// </summary>
    internal static class AddonConfig
    {
        internal static string? ReadText()
        {
            string local = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
            string preferred = AddonSwitches.PreferredConfigPath(local);
            string path = AddonSwitches.ResolveConfigPath(
                local, File.Exists(preferred), File.Exists(AddonSwitches.LegacyConfigPath));
            try
            {
                return File.Exists(path) ? File.ReadAllText(path) : null;
            }
            catch
            {
                // Unreadable = no switches = safe defaults.
                return null;
            }
        }
    }

    /// <summary>
    /// Wires the adapter and connection engine together. All logic lives in
    /// QrilConnector.Core; this only wires and configures.
    /// </summary>
    internal sealed class QrilRuntime : IDisposable
    {
        /// <summary>Last reported account metrics per account (name → value) and the
        /// time of the last report — basis of the batched frames.</summary>
        private readonly Dictionary<string, Dictionary<string, decimal>> _kontoItems =
            new Dictionary<string, Dictionary<string, decimal>>(StringComparer.OrdinalIgnoreCase);
        private readonly Dictionary<string, DateTime> _kontoPublish =
            new Dictionary<string, DateTime>(StringComparer.OrdinalIgnoreCase);
        //: Last seen connection state per account. A change (e.g.
        //: ``Connected`` after a reconnect) is a NEW authoritative
        //: state and is reported immediately — not only when NT8 happens to fire
        //: the next AccountItem. Without this trigger the box stayed
        //: empty after pairing/reconnect.
        private readonly Dictionary<string, string> _kontoStatus =
            new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        private readonly object _kontoLock = new object();
        public const string ConfigPath = @"C:\qril\connector.json";

        private readonly Action<string> _log;
        private ConnectorClient _client;
        private Nt8HostAdapter _host;

        /// <summary>
        /// The adapter for the pipe service (order sink). Deliberately `internal`: the
        /// guard with the policy lives here, and a second adapter would bind the account
        /// events twice.
        /// </summary>
        internal Nt8HostAdapter Host
        {
            get { return _host; }
        }
        //: Ticks older than this limit count as backfill.
        //: Configurable (connector.json: max_tick_lag_seconds), because the value is a
        //: property of the PLATFORM, not of the connector: measured 22.10., NT8 with a
        //: minute subscription lagged 186 s and with a tick subscription 88 s behind the
        //: clock, while the chart ran live. A hard-wired value would have meant rebuilding
        //: for every measurement.
        private double VerzugsgrenzeSekunden = 900.0;
        private long _verworfen;
        //: Totals over the whole runtime (NOT reset per report).
        //: Without them "dropped" was only a window value and the question from the
        //: NT8 assignment ("quantify loss volume") could not be answered.
        private long _verworfenGesamt;
        private decimal _verworfenVolumen;
        //: Throttling and state of the candle-loss report. The timestamp is a
        //: DateTime (not long): on net48 ``DateTime - long`` is not defined,
        //: and the error only shows up in the Windows build.
        private DateTime _letzteKerzenMeldung = DateTime.MinValue;
        private long _letzteKerzenZahl;
        private decimal _letztesKerzenVolumen;
        private double _summeVerzug;
        private long _anzahlVerzug;
        //: Sliding window of tick delay (seconds), 2048 samples.
        //: The average in the log does not say whether it was an outlier; for
        //: acceptance (p95) the distribution is needed. A ring costs nothing and
        //: is only sorted when reporting (every 10 s), not per tick.
        private readonly double[] _versatzRing = new double[2048];
        private int _versatzIx;
        private int _versatzN;
        private readonly object _versatzLock = new object();
        //: Ring throttled to ONE sample per second: 2048 samples are therefore
        //: ~34 min of measurement window — a p95 over 5 s of tick backlog would only be a
        //: snapshot and would not substantiate acceptance ("p95 ≤ 2 s").
        private DateTime _versatzLetzteProbe = DateTime.MinValue;
        private DateTime _letzteVerzugsMeldung = DateTime.MinValue;
        private DateTime _juengsterVerworfen = DateTime.MinValue;
        private DateTime _letzteVerwurfMeldung = DateTime.MinValue;
        //: Ticks are ONLY queued on the NT8 UI thread. Serializing, buffering and
        //: building candles is done by a dedicated thread. Reason (measured 22.10.): as
        //: soon as throughput rose (170 ticks/s), the lag at the handler grew back to
        //: 42 s — NT8 delivers ticks on the UI thread, and any work done there slows
        //: delivery itself.
        private sealed class TickMsg
        {
            public string Inst;
            public string Seite;
            public decimal Preis;
            public decimal Menge;
            public DateTime Zeit;
        }

        private readonly System.Collections.Concurrent.ConcurrentQueue<TickMsg> _tickQueue =
            new System.Collections.Concurrent.ConcurrentQueue<TickMsg>();
        private System.Threading.Timer _tickPump;
        //: The actual tick processing — runs in the pump, never on the UI thread.
        private Action<string, string, decimal, decimal, DateTime> _verarbeiteTick;

        /// <summary>Record lag per tick (throttled to 1 sample/s).</summary>
        private void MerkeVersatz(double sekunden)
        {
            DateTime jetzt = DateTime.UtcNow;
            if ((jetzt - _versatzLetzteProbe).TotalMilliseconds < 1000) return;
            _versatzLetzteProbe = jetzt;
            lock (_versatzLock)
            {
                _versatzRing[_versatzIx] = sekunden;
                _versatzIx = (_versatzIx + 1) % _versatzRing.Length;
                if (_versatzN < _versatzRing.Length) _versatzN++;
            }
        }

        /// <summary>p95 and maximum of the measurement window — acceptance criterion
        /// §5.1/§5.2.</summary>
        private (double p95, double max) VersatzKennwerte()
        {
            double[] kopie;
            lock (_versatzLock)
            {
                if (_versatzN == 0) return (0, 0);
                kopie = new double[_versatzN];
                Array.Copy(_versatzRing, kopie, _versatzN);
            }
            Array.Sort(kopie);
            int ix = (int)Math.Floor(0.95 * (kopie.Length - 1));
            if (ix < 0) ix = 0;
            return (kopie[ix], kopie[kopie.Length - 1]);
        }

        /// <summary>
        /// May the add-on set `ConnectOnStartup`? **Default OFF** (audit finding S9): the
        /// switch permanently changes a setting of the trading machine, so only on an
        /// explicit `"connect_on_startup": 1` in `%LOCALAPPDATA%\QRIL Connect\connect.json`
        /// (old installs: `C:\qril\connect.json`).
        /// </summary>
        private static bool ConnectOnStartupAllowed()
        {
            return AddonSwitches.ConnectOnStartupAllowed(AddonConfig.ReadText());
        }

        /// <summary>
        /// Makes sure the trading connection is up — permanently and without a click.
        /// </summary>
        /// <remarks>
        /// Measured on 27.10.2026: after an NT8 restart the connection stayed disconnected
        /// for 13 minutes (`gesendet 0`, no ticks), although the add-on
        /// had subscribed. NT8 does not connect by itself. Autologon
        /// only starts Windows; NT8 needs the second step.
        ///
        /// Two levers: `ConnectOnStartup` in the connection options (permanent,
        /// NT8 remembers it) and `Connection.Connect` as an immediate measure if
        /// the connection is still down. Both only for real trading connections —
        /// playback is not touched.
        ///
        /// **Since security finding S9 the first lever is opt-in:** it permanently changes a
        /// setting of the trading machine, so only if the switch file
        /// (`%LOCALAPPDATA%\QRIL Connect\connect.json`, old installs `C:\qril\connect.json`)
        /// explicitly says `{"connect_on_startup": 1}` (`AddonSwitches`, verifiable in the
        /// self-test). The second lever (immediate connect) is still not used.
        /// </remarks>
        private void SichereVerbindung()
        {
            try
            {
                lock (Connection.Connections)
                {
                    foreach (Connection c in Connection.Connections)
                    {
                        if (c == null || c.Options == null) continue;
                        string provider = c.Options.Provider.ToString();
                        if (provider.IndexOf("Playback", StringComparison.OrdinalIgnoreCase) >= 0) continue;

                        if (!c.Options.ConnectOnStartup && ConnectOnStartupAllowed())
                        {
                            c.Options.ConnectOnStartup = true;
                            _log("Verbindung " + c.Options.Name + " (" + provider
                                 + "): Connect on startup aktiviert");
                        }
                        // NO call to Connection.Connect(...): the signature expects
                        // ``ConnectOptions`` (compiler error CS1503 on the target system), and
                        // a guessed options object can disconnect a running connection.
                        // The switch above is the reliable path — NT8
                        // remembers it and connects by itself on the next start.
                        if (c.Status != ConnectionStatus.Connected)
                        {
                            _log("Verbindung " + c.Options.Name + ": " + c.Status
                                 + " (ConnectOnStartup=" + c.Options.ConnectOnStartup + ")");
                        }
                    }
                }
            }
            catch (Exception ex)
            {
                // Never throw: the connection is more important than the report.
                Logger.Warn("Verbindung sichern: " + ex.GetType().Name + ": " + ex.Message);
            }
        }

        /// <summary>
        /// Dequeues the queued ticks and processes them. At most 500 per run,
        /// so a burst does not break the cadence; the rest follows in the next run.
        /// </summary>
        private void PumpeTicks()
        {
            if (_verarbeiteTick == null) return;
            for (int i = 0; i < 500; i++)
            {
                if (!_tickQueue.TryDequeue(out TickMsg tick)) return;
                try { _verarbeiteTick(tick.Inst, tick.Seite, tick.Preis, tick.Menge, tick.Zeit); }
                catch (Exception ex) { Logger.Warn("Tick-Verarbeitung: " + ex.Message); }
            }
        }
        private readonly System.Collections.Generic.Dictionary<string, DateTime> _letzterLaufenderBar =
            new System.Collections.Generic.Dictionary<string, DateTime>();
        //: The aggregator tick and the NT8 bar updates run on different
        //: threads; a dictionary without a lock is a data race there.
        private readonly object _laufendLock = new object();
        private BarAggregator _aggregator;
        private BarAggregator _sekundenAggregator;
        private System.Threading.Timer _flushTimer;
        //: Keeps the trading connection alive: NT8 does NOT connect by itself
        //: after a restart (measured 27.10.: 13 minutes, sent 0,
        //: until the operator clicked). Autologon alone only starts Windows.
        private System.Threading.Timer _verbindungsTimer;
        private JsonObject _config;
        //: Cadence of the running candle (ms). 0 = every tick. Default 100 ms:
        //: with 7–14 ticks/s per instrument that is practically every tick, without
        //: a burst producing 300 individual frames/s.
        private int LaufenderBarMs = 100;

        public QrilRuntime(Action<string> log)
        {
            _log = log;
        }

        public void Start()
        {
            _config = LoadConfig();
            if (_config == null)
            {
                _log("Keine Konfiguration unter " + ConfigPath + " — Add-on bleibt passiv");
                return;
            }

            string url = Str("url");
            string device = Str("device_id");
            string secret = Str("secret");
            if (string.IsNullOrWhiteSpace(url) || string.IsNullOrWhiteSpace(device) || string.IsNullOrWhiteSpace(secret))
            {
                _log("Konfiguration unvollständig (url/device_id/secret) — Add-on bleibt passiv");
                return;
            }

            _host = new Nt8HostAdapter(_log);
            // History window (1m candles) for the backfill on connection setup.
            // 0/missing = 1 = anchor only (behavior up to 22.10.).
            _host.HistoryBars = Math.Max(1, Int("history_bars", 1));
            _host.Attach();

            var opt = new ConnectorOptions
            {
                Url = url,
                DeviceId = device,
                Secret = secret,
                SpoolPath = Str("spool_path") is { Length: > 0 } p ? p : @"C:\qril\spool\frames.log",
                // 0.6.0 (2026-11-03): transmission proof per event type in
                // hello/ack (supplementary assignment §1). The server diagnostics call
                // missing reports "add-on older than 0.6.0" — a version
                // that can do this and calls itself 0.5.0 makes that statement false.
                // 0.7.1 (2026-12-11): package 4 (acct.orders_snapshot on bind and
                // every 300 s) and the buffer policy that no longer displaces
                // one-off frames. Without the version number the server could not tell
                // whether the order inventory can be sent at all — the device
                // kept reporting the old version after the build.
                ConnectorVersion = "0.7.1",
                HeartbeatSeconds = Int("heartbeat_s", 5),
                SpoolCapacity = Int("spool_capacity", 20000),
                // 0 = do not send quotes (bid/ask). On the server they have no
                // reader and are two thirds of the buffer; with a full buffer
                // the chart backlog was constantly at ~77 s (03.11.2026).
                QuotesSenden = Int("quotes", 1) != 0,
            };
            _client = new ConnectorClient(opt, _host);
            // Delay measurement to the core: it reports p95/max every 10 s as a
            // status frame (assignment §5.5) — without this path the value was only
            // in the customer desktop's log.
            _client.VersatzAbfrage = VersatzKennwerte;
            // Cadence of the running candle from the configuration (0 = every tick).
            LaufenderBarMs = Int("laufender_bar_ms", 100);
            if (LaufenderBarMs < 0) LaufenderBarMs = 0;
            // Catalog of deliverable instruments to the core: it goes along in the hello
            // and makes symbols selectable for which there are no candles yet.
            try { _client.SetCatalog(_host.InstrumentKatalog()); }
            catch (Exception ex) { Logger.Warn("Instrumentenkatalog nicht gesetzt: " + ex.Message); }
            _client.StatusChanged += (s, r) => _log("Status " + s + ": " + r);
            // Full stack: an exception message alone does not say WHO threw
            // "The node already has a parent".
            _client.Fault += m => _log("Fehler: " + m);
            Logger.Sink = m => _log("Core: " + m);

            // The connector builds live candles from the ticks. NT8 delivers via
            // BarsRequest only history up to the last bar it built itself; the
            // tick stream is live (measured: ticks 0.7 s old, bars 84 min old).
            if (_config != null && _config["max_tick_lag_seconds"] != null)
            {
                try
                {
                    VerzugsgrenzeSekunden = _config["max_tick_lag_seconds"]!.GetValue<double>();
                }
                catch (Exception ex)
                {
                    Logger.Warn("max_tick_lag_seconds nicht lesbar (" + ex.Message + ") - nehme 180 s");
                }
            }

            // 1-second candles: NT8's own BarsRequest delivers NO live updates for a
            // seconds series (measured 23.10.2026: subscription open,
            // 3,700 bar updates on the minute series, 0 frames with 1s). Therefore
            // the connector builds the second from THE SAME tick stream from which NT8
            // builds its chart — same rule (epoch-aligned, only ``last``),
            // same edge, but without the detour through a second subscription state.
            _sekundenAggregator = new BarAggregator(1);
            _sekundenAggregator.OnBarClosed = (inst, tf, tsOpen, o, h, l, c, v) =>
                _client.PublishBar(inst, tf, tsOpen, o, h, l, c, v, true,
                    priceDefinition: Protocol.PriceDefinition.TradeLast);
            _sekundenAggregator.OnBarRunning = (inst, tf, tsOpen, o, h, l, c, v) =>
            {
                string schluessel = inst + "|" + tf;
                DateTime jetzt = DateTime.UtcNow;
                lock (_laufendLock)
                {
                    DateTime zuletzt;
                    if (_letzterLaufenderBar.TryGetValue(schluessel, out zuletzt)
                        && (jetzt - zuletzt).TotalMilliseconds < LaufenderBarMs)
                        return;
                    _letzterLaufenderBar[schluessel] = jetzt;
                }
                _client.PublishBar(inst, tf, tsOpen, o, h, l, c, v, false,
                        priceDefinition: Protocol.PriceDefinition.TradeLast);
            };
            _aggregator = new BarAggregator(60);
            _aggregator.OnBarClosed = (inst, tf, tsOpen, o, h, l, c, v) =>
                _client.PublishBar(inst, tf, tsOpen, o, h, l, c, v, true,
                    priceDefinition: Protocol.PriceDefinition.TradeLast);
            /* Running bar at the cadence of the ticks, not once per second.
             * Assignment 22.10.2026 ("same quality as NT8 directly"): NT8 draws
             * the last bar with every trade event. Measured that is 7–14 ticks/s per
             * instrument — the 1-s throttle was the only visible
             * difference from the platform (up to 1 s lag in the last bar).
             * The cadence is configurable (`laufender_bar_ms`, default 100 ms):
             * at 10 ticks/s that is every tick, at a burst it bundles to
             * 10 updates per second — more no eye sees and more
             * only costs bandwidth. */
            _aggregator.OnBarRunning = (inst, tf, tsOpen, o, h, l, c, v) =>
            {
                string schluessel = inst + "|" + tf;
                DateTime jetzt = DateTime.UtcNow;
                lock (_laufendLock)
                {
                    DateTime zuletzt;
                    if (_letzterLaufenderBar.TryGetValue(schluessel, out zuletzt)
                        && (jetzt - zuletzt).TotalMilliseconds < LaufenderBarMs)
                        return;
                    _letzterLaufenderBar[schluessel] = jetzt;
                }
                _client.PublishBar(inst, tf, tsOpen, o, h, l, c, v, false,
                        priceDefinition: Protocol.PriceDefinition.TradeLast);
            };
            // The timer closes open candles at the minute boundary, even if no
            // tick arrives anymore — otherwise the last candle would stay "running" forever.
            _flushTimer = new System.Threading.Timer(
                _ =>
                {
                    // Both belong in the background tick, NOT in the tick handler:
                    // closing candles and writing the buffer to disk.
                    try { _aggregator.Flush(DateTime.UtcNow); } catch { }
                    try { _sekundenAggregator?.Flush(DateTime.UtcNow); } catch { }
                    try { _client.FlushSpoolToDisk(); } catch { }
                    // Keep loss accounting visible: a dropped candle is
                    // a lost minute of volume. The assignment of 03.12.2026
                    // requires the AMOUNT, not just "something was dropped".
                    try
                    {
                        long kerzen = _client.DroppedBars;
                        decimal volumen = _client.DroppedBarVolume;
                        if ((kerzen != _letzteKerzenZahl || volumen != _letztesKerzenVolumen)
                            && (DateTime.UtcNow - _letzteKerzenMeldung).TotalSeconds >= 60)
                        {
                            _letzteKerzenMeldung = DateTime.UtcNow;
                            _letzteKerzenZahl = kerzen;
                            _letztesKerzenVolumen = volumen;
                            _log("Kerzenverlust im Puffer: " + kerzen + " Kerzen, "
                                 + volumen + " Kontrakte Volumen (Puffer offen "
                                 + _client.Pending + ", Kursverluste gesamt "
                                 + _client.DroppedKurs + ")");
                        }
                    }
                    catch { }
                },
                null, TimeSpan.FromSeconds(2), TimeSpan.FromSeconds(2));

            // Adapter outputs to the wire. Prices are Decimal up to here;
            // the switch to double only happens in NT8 itself.
            // Tick pump: dedicated thread, 10 ms cadence. It dequeues the queued ticks
            // and does the work that previously blocked the UI thread.
            _tickPump = new System.Threading.Timer(_ => PumpeTicks(), null,
                TimeSpan.FromMilliseconds(10), TimeSpan.FromMilliseconds(10));

            // Secure the connection: first after 15 s (NT8 sets up its own on start),
            // then every 30 s. Only while something is disconnected is action taken.
            _verbindungsTimer = new System.Threading.Timer(_ => SichereVerbindung(), null,
                TimeSpan.FromSeconds(15), TimeSpan.FromSeconds(30));

            _host.OnTick = (inst, seite, preis, menge, zeit) =>
            {
                _tickQueue.Enqueue(new TickMsg { Inst = inst, Seite = seite, Preis = preis,
                                                 Menge = menge, Zeit = zeit });
            };

                    // This logic does NOT run on the UI thread, but in the pump.
        _verarbeiteTick = (inst, seite, preis, menge, zeit) =>
            {
                // AGE RULE: NT8 replays historical ticks via the BarsRequest subscription
                // while the chart runs live (measured 22.10.: timestamp stayed at 08:00:43
                // while the clock ran, and the lag grew from 296 s to 1083 s). Such ticks
                // are real, but not current — they must not enter the raw store as live
                // data. 60 s tolerance: more is backfill, not live operation.
                double alter = (DateTime.UtcNow - zeit.ToUniversalTime()).TotalSeconds;
                MerkeVersatz(alter);

                // Measurement mode: keep the lag visible even if it is below the
                // limit. Otherwise you only see THAT things are dropped, but not
                // how far the stream is actually behind.
                _summeVerzug += alter; _anzahlVerzug++;
                if ((DateTime.UtcNow - _letzteVerzugsMeldung).TotalSeconds >= 30)
                {
                    _letzteVerzugsMeldung = DateTime.UtcNow;
                    if (_anzahlVerzug > 0)
                    {
                        _log("Tick-Versatz: Mittel " + (int)(_summeVerzug / _anzahlVerzug)
                             + " s aus " + _anzahlVerzug + " Ticks, juengster "
                             + (int)alter + " s (Grenze " + (int)VerzugsgrenzeSekunden + " s)");
                        _summeVerzug = 0; _anzahlVerzug = 0;
                    }
                }

                if (alter > VerzugsgrenzeSekunden)
                {
                    _verworfen++;
                    _verworfenGesamt++;
                    // Loss amount, not just loss count: per tick the quantity is
                    // known, so the missing contract count can be summed exactly.
                    if (seite == "last") _verworfenVolumen += menge;
                    _juengsterVerworfen = zeit;
                    if ((DateTime.UtcNow - _letzteVerwurfMeldung).TotalSeconds >= 60)
                    {
                        _letzteVerwurfMeldung = DateTime.UtcNow;
                        _log("Tick-Nachlieferung verworfen: " + _verworfen
                             + " Ticks, juengster " + _juengsterVerworfen.ToString("HH:mm:ss")
                             + " (Verzug " + (int)alter + " s > Grenze " + (int)VerzugsgrenzeSekunden
                             + " s) - kein Live-Tick innerhalb der Grenze; gesamt "
                             + _verworfenGesamt + " Ticks / " + _verworfenVolumen
                             + " Kontrakte Volumen");
                        _verworfen = 0;
                    }
                    return;
                }
                _client.PublishTick(inst, preis, menge, zeit, seite);
                if (seite == "last")
                {
                    _aggregator.AddTick(inst, preis, menge, zeit);
                    _sekundenAggregator?.AddTick(inst, preis, menge, zeit);
                }
            };
            // History from BarsRequest remains the backfill; the running candles
            // come from the aggregator (see above).
            _host.OnBar = (inst, tf, zeitOpen, o, h, l, c, v, final) =>
            {
                if (final)
                {
                    _client.PublishBar(inst, tf, zeitOpen, o, h, l, c, v, true,
                        priceDefinition: Protocol.PriceDefinition.ProviderNative);
                    return;
                }
                // Running candles ONLY from the 1-second series: it comes from
                // NT8 itself and advances with every trade event. The
                // minute history comes from the series cache and in operation lagged
                // 60-190 s behind the clock — its running candle would drag the chart
                // backwards instead of leading it.
                if (tf != "1s") return;
                string schluessel = inst + "|" + tf;
                DateTime jetzt = DateTime.UtcNow;
                lock (_laufendLock)
                {
                    DateTime zuletzt;
                    if (_letzterLaufenderBar.TryGetValue(schluessel, out zuletzt)
                        && (jetzt - zuletzt).TotalMilliseconds < LaufenderBarMs)
                        return;
                    _letzterLaufenderBar[schluessel] = jetzt;
                }
                _client.PublishBar(inst, tf, zeitOpen, o, h, l, c, v, false,
                            priceDefinition: Protocol.PriceDefinition.ProviderNative);
            };
            //: identifier + venueOrderId are included: without an identifier an order
            //: is not addressable in QRIL (cancelling needs it).
            //: ``raw`` = NT8 OrderState as text. The state can be empty
            //: (CancelRejected/ChangeRejected/Unknown are NOT lifecycle
            //: steps); then the raw value is the only information. Until
            //: 2026-10-28 this became "UNKNOWN" — a rank above FILLED, which made the
            //: order permanently blind.
            _host.OnOrderState = (konto, name, status, filled, avg, venue, instrument,
                                  typ, limit, stop, seite, menge, roh) =>
                _client.PublishOrderState(name, status, null, filled, avg, venue,
                                          accountId: konto, instrumentId: instrument,
                                          orderType: typ, price: limit, stop: stop,
                                          side: seite, qty: menge, stateRaw: roh);
            _host.OnFill = (konto, orderId, execId, qty, preis, zeit) =>
                _client.PublishFill(orderId, execId, qty, preis, null, zeit, accountId: konto);
            // Automatic journal: every execution of the account (including manual orders
            // that did not come via QRIL) goes out as acct.trade with account and
            // contract. Without this path the journal would only have the orders
            // that QRIL itself triggered.
            _host.OnAccountTrade = (konto, fillId, instrument, seite, menge, preis, zeit, provision) =>
                _client.PublishAccountTrade(new AccountTrade
                {
                    TradeId = fillId,
                    AccountId = konto,
                    InstrumentId = instrument,
                    Side = seite,
                    Quantity = menge,
                    Price = preis,
                    Time = zeit,
                    Commission = provision
                });
            _host.OnPosition = (konto, inst, qty, avg, punktwert, tick, verfall, naechsterVerfall) =>
                _client.PublishPosition(konto, inst, qty, avg, punktwert, tick,
                                        verfall, naechsterVerfall);
            // Full inventory of positions (P0-WP2 stage 2.3): its own frame so
            // "flat" is provable. ``complete``/``error`` go to the server
            // unchanged — it decides whether anything may be derived from them.
            _host.OnPositionsSnapshot = (konto, snapshotId, takenAt, vollstaendig, positionen,
                                         flach, status, fehler, von, bis) =>
                _client.PublishPositionsSnapshot(konto, snapshotId, takenAt, vollstaendig,
                                                 positionen, flach, status, fehler, von, bis);
            // Order inventory (package 4): the list that actually sits on the device.
            // ``exec.order_state`` only reports changes — if one is missing, the
            // order would remain UNKNOWN in the ledger forever. If the core frame is
            // missing, the flag stays null and the adapter reports nothing
            // (no silent partial success).
            _host.OnOrdersSnapshot = (konto, snapshotId, takenAt, vollstaendig, orders,
                                      status, fehler, von, bis) =>
                _client.PublishOrdersSnapshot(konto, snapshotId, takenAt, vollstaendig, orders,
                                              status, fehler, von, bis);
            _host.OnAccount = (konto, item, wert, provider, status) =>
                KontoVerarbeiten(konto, item, wert, provider, status);
            // History import: request from the server → adapter, response as blocks back.
            _client.OnImportRequest = (job, instrument, von, bis) =>
                _host.StarteImport(job, instrument, von, bis);
            // Bar history (candles): its own path, because it gets by without the tick vault.
            _client.OnBarImportRequest = (job, instrument, von, bis, timeframe) =>
                _host.StarteBarImport(job, instrument, von, bis, timeframe);
            _host.OnHistChunk = (job, chunkNo, instrument, records) =>
                _client.PublishHistChunk(job, chunkNo, instrument, records);
            _host.OnHistProgress = (job, detail) => _client.PublishHistProgress(job, detail);
            _host.OnHistDone = (job, zustand, fehler, chunks) =>
                _client.PublishHistDone(job, zustand, fehler, chunks);

            _client.Start();
            _log("Connector gestartet: " + url + " als " + device);

            // Subscribe to instruments from the configuration. The server can adjust later
            // via md.subscribe; without a list the connector subscribes to nothing.
            if (_config["instruments"] is JsonArray arr)
            {
                foreach (var n in arr)
                {
                    string inst = n?.GetValue<string>();
                    if (!string.IsNullOrWhiteSpace(inst)) _host.Subscribe(inst);
                }
            }
        }

        /// <summary>
        /// Collect account metrics and report them BATCHED (max. 1 frame per second).
        ///
        /// Why not one frame per <c>AccountItemUpdate</c>: NT8 fires these
        /// events at sub-second cadence; sent individually that would be hundreds
        /// of frames per minute for the same account state. The LAST
        /// read state is sent — every number stays the broker's, nothing is estimated;
        /// a missing item is also missing from the frame.
        /// </summary>
        private void KontoVerarbeiten(string konto, string item, decimal wert, string provider, string status)
        {
            if (string.IsNullOrEmpty(konto) || string.IsNullOrEmpty(item)) return;
            Dictionary<string, decimal> items;
            bool senden;
            lock (_kontoLock)
            {
                if (!_kontoItems.TryGetValue(konto, out items))
                {
                    items = new Dictionary<string, decimal>(StringComparer.OrdinalIgnoreCase);
                    _kontoItems[konto] = items;
                }
                items[item] = wert;
                // State change = initial snapshot: on bind/reconnect the
                // existing box is reported ONCE immediately (the throttle below
                // only applies to subsequent items). ``status`` goes along unchanged;
                // the other side decides whether it confirms the state.
                string vorher;
                bool statusWechsel = !_kontoStatus.TryGetValue(konto, out vorher)
                                     || !string.Equals(vorher, status, StringComparison.OrdinalIgnoreCase);
                if (statusWechsel) _kontoStatus[konto] = status ?? string.Empty;
                DateTime letzte;
                _kontoPublish.TryGetValue(konto, out letzte);
                senden = statusWechsel || (DateTime.UtcNow - letzte).TotalMilliseconds >= 1000;
                if (senden)
                {
                    _kontoPublish[konto] = DateTime.UtcNow;
                    items = new Dictionary<string, decimal>(items, StringComparer.OrdinalIgnoreCase);
                }
            }
            if (!senden) return;
            decimal? Hole(string name)
            {
                decimal v;
                return items.TryGetValue(name, out v) ? v : (decimal?)null;
            }
            var kasten = new Dictionary<string, decimal?>
            {
                ["NetLiquidation"] = Hole("NetLiquidation"),
                ["BuyingPower"] = Hole("BuyingPower"),
                ["ExcessLiquidity"] = Hole("ExcessLiquidity"),
                ["CashValue"] = Hole("CashValue"),
                ["RealizedProfitLoss"] = Hole("RealizedProfitLoss"),
                ["UnrealizedProfitLoss"] = Hole("UnrealizedProfitLoss"),
                ["InitialMargin"] = Hole("InitialMargin"),
                ["MaintenanceMargin"] = Hole("MaintenanceMargin"),
                ["GrossRealizedProfitLoss"] = Hole("GrossRealizedProfitLoss")
            };
            _client.PublishAccount(konto, provider, status, Hole("NetLiquidation"), "USD", kasten);
        }

        public void Dispose()
        {
            try { _verbindungsTimer?.Dispose(); } catch { }
            try { _flushTimer?.Dispose(); } catch { }
            try { _tickPump?.Dispose(); } catch { }
            try { _client?.StopAsync().Wait(3000); } catch { }
            try { _client?.Dispose(); } catch { }
            try { _host?.Detach(); } catch { }
            _client = null;
            _host = null;
        }

        private JsonObject LoadConfig()
        {
            try
            {
                if (!File.Exists(ConfigPath)) return null;
                return JsonNode.Parse(File.ReadAllText(ConfigPath)) as JsonObject;
            }
            catch (Exception ex)
            {
                _log("Konfiguration nicht lesbar: " + ex.Message);
                return null;
            }
        }

        private string Str(string key)
        {
            try { return _config?[key]?.GetValue<string>() ?? string.Empty; }
            catch { return string.Empty; }
        }

        private int Int(string key, int fallback)
        {
            try { return _config?[key]?.GetValue<int>() ?? fallback; }
            catch { return fallback; }
        }
    }

    /// <summary>
    /// File log. Deliberately not the NT8 log: the add-on must leave
    /// something behind even when NT8 itself is currently writing nothing.
    /// </summary>
    internal static class QrilLog
    {
        public const string Path = @"C:\qril\connector.log";

        /// <summary>
        /// Rotation limit. A log file without a limit is not diagnostics but
        /// a risk: on the target system it stood at 785 MB on 10.12.2026, and at
        /// session end it was deleted — the prior history was missing exactly when
        /// you need it. At 8 MiB it rotates, one previous version remains.
        /// </summary>
        private const long MaxBytes = 8L * 1024 * 1024;
        /// <summary>Not every line costs a stat(): check every 200 lines.</summary>
        private const int PruefIntervall = 200;

        private static readonly object Sync = new object();
        private static int _seitPruefung;
        //: -1 = not yet read. Afterwards an estimate, which is replaced by the
        //: real file size on every occasional check.
        private static long _groesse = -1;

        public static void Write(string message)
        {
            string zeile = DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss.fff") + "  " + message;
            try
            {
                lock (Sync)
                {
                    Directory.CreateDirectory(System.IO.Path.GetDirectoryName(Path));
                    RotiereFallsNoetig();
                    File.AppendAllText(Path, zeile + Environment.NewLine);
                    if (_groesse >= 0) _groesse += zeile.Length + Environment.NewLine.Length;
                }
            }
            catch { /* Logging must never disturb operation */ }
            try { Console.WriteLine("[QRIL] " + message); } catch { }
        }

        /// <summary>Rotates the file when it has exceeded the limit.</summary>
        private static void RotiereFallsNoetig()
        {
            if (_groesse < 0)
            {
                long vorhanden = 0;
                try { var fi = new FileInfo(Path); vorhanden = fi.Exists ? fi.Length : 0; } catch { }
                _groesse = vorhanden;
            }
            if (++_seitPruefung < PruefIntervall) return;
            _seitPruefung = 0;
            long laenge;
            try
            {
                var info = new FileInfo(Path);
                if (!info.Exists) { _groesse = 0; return; }
                laenge = info.Length;
            }
            catch { return; }
            if (laenge < MaxBytes) { _groesse = laenge; return; }

            string alt = Path + ".1";
            try { if (File.Exists(alt)) File.Delete(alt); } catch { }
            try { File.Move(Path, alt); } catch { }
            _groesse = 0;
        }
    }
}
