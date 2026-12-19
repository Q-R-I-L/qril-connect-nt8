// Der NT8-Einstiegspunkt: AddOnBase-Ableitung, Konfiguration, Lebenszyklus.
//
// Verified (Reflection-Dump am Zielsystem): AddOnBase erbt von
// NinjaTrader.NinjaScript.NinjaScript und bietet überschreibbar
//   void OnStateChange(), void OnWindowCreated(Window), OnWindowDestroyed(Window)
// NinjaScript führt State (Enum), Name, Description.
//
// Ein Add-on ohne OnStateChange-Verdrahtung würde installiert und täte nichts —
// genau der Zustand, der später als "funktioniert nicht" gemeldet wird.

using System;
using System.Collections.Generic;
using System.IO;
using System.Text.Json.Nodes;
using NinjaTrader.Cbi;
using NinjaTrader.NinjaScript;
using QrilConnector.Core;

namespace QrilConnector.Nt8
{
    /// <summary>Die Add-on-Klasse, die NT8 beim Start lädt.</summary>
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
                    //: Der Historien-Dienst hängt ABSICHTLICH nicht an der
                    //: QRIL-Konfiguration: er ist der Kern des offenen Produkts
                    //: („Export ohne manuellen CSV-Schritt"). Ohne
                    //: `C:\qril\connector.json` blieb das Add-on bisher passiv —
                    //: dann gäbe es auch keinen Weg, Historie zu holen.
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
        /// Startet den Rohrhahn (`\\.\pipe\qril-connect`, Protokoll 1: Historie und Snapshot).
        /// Abschaltbar über `%LOCALAPPDATA%\QRIL Connect\connect.json` (alte Installationen: `C:\qril\connect.json`) → <c>{"history_pipe": 0}</c>;
        /// Quelle ist `Nt8HistorySource` (BarsRequest).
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
                //: Ein Rohr, zwei Fähigkeiten: Historie (WP-04) und Preis-Snapshot (OB-06).
                var server = new AddonServer(
                    new Nt8HistorySource(QrilLog.Write), addonVersion, ntVersion, QrilLog.Write,
                    new Nt8QuoteSource(QrilLog.Write), OrderSink());
                _historyPipe = new HistoryPipeHost(server, HistoryWire.PipeName, QrilLog.Write);
                _historyPipe.Start();
            }
            catch (Exception ex)
            {
                // Ein Rohr, das nicht startet, darf den Live-Kanal nicht mitreissen.
                QrilLog.Write("history: pipe not started: " + ex.GetType().Name + ": " + ex.Message);
                _historyPipe = null;
            }
        }

        /// <summary>
        /// Der Order-Sink haengt am LAUFENDEN Adapter — nur der kennt die Wache mit der Policy.
        ///
        /// Ohne Adapter (Start fehlgeschlagen, oder der Rohrdienst startet vor ihm) wird kein Sink
        /// angeboten: der Gruss sagt dann "keine Orders", und der Agent antwortet
        /// `NO_ORDER_SERVICE`, statt eine Order zu schicken, die niemand prueft.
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

        /// <summary>Standard AN. Nur ein ausdrückliches 0 schaltet ab.</summary>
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
    /// Verbindet Adapter und Verbindungsrechner. Die gesamte Logik liegt in
    /// QrilConnector.Core; hier wird nur verdrahtet und konfiguriert.
    /// </summary>
    internal sealed class QrilRuntime : IDisposable
    {
        /// <summary>Zuletzt gemeldete Kontokennzahlen je Konto (Name → Wert) und der
        /// Zeitpunkt der letzten Meldung — Grundlage der gebündelten Frames.</summary>
        private readonly Dictionary<string, Dictionary<string, decimal>> _kontoItems =
            new Dictionary<string, Dictionary<string, decimal>>(StringComparer.OrdinalIgnoreCase);
        private readonly Dictionary<string, DateTime> _kontoPublish =
            new Dictionary<string, DateTime>(StringComparer.OrdinalIgnoreCase);
        //: Zuletzt gesehener Verbindungszustand je Konto. Ein Wechsel (z. B.
        //: ``Connected`` nach einem Reconnect) ist ein NEUER autoritativer
        //: Stand und wird sofort gemeldet — nicht erst, wenn NT8 zufaellig das
        //: naechste AccountItem feuert. Ohne diesen Anlass blieb der Kasten
        //: nach Pairing/Reconnect leer.
        private readonly Dictionary<string, string> _kontoStatus =
            new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        private readonly object _kontoLock = new object();
        public const string ConfigPath = @"C:\qril\connector.json";

        private readonly Action<string> _log;
        private ConnectorClient _client;
        private Nt8HostAdapter _host;

        /// <summary>
        /// Der Adapter fuer den Rohrdienst (Order-Sink). Absichtlich `internal`: die Wache mit der
        /// Policy lebt hier, und ein zweiter Adapter wuerde die Konto-Events doppelt binden.
        /// </summary>
        internal Nt8HostAdapter Host
        {
            get { return _host; }
        }
        //: Ticks, die aelter als diese Grenze sind, gelten als Nachlieferung.
        //: Konfigurierbar (connector.json: max_tick_lag_seconds), weil der Wert eine
        //: Eigenschaft der PLATTFORM ist, nicht des Connectors: gemessen 22.10. lag
        //: NT8 mit Minuten-Abo 186 s und mit Tick-Abo 88 s hinter der Uhr, waehrend
        //: der Chart live lief. Ein fest verdrahteter Wert haette bedeutet, fuer jede
        //: Messung neu zu bauen.
        private double VerzugsgrenzeSekunden = 900.0;
        private long _verworfen;
        //: Summen ueber die ganze Laufzeit (werden NICHT je Meldung zurueckgesetzt).
        //: Ohne sie war „verworfen" nur ein Fensterwert und die Frage aus dem
        //: NT8-Auftrag („Verlustmenge qualifizieren") nicht zu beantworten.
        private long _verworfenGesamt;
        private decimal _verworfenVolumen;
        //: Drosselung und Stand der Kerzenverlust-Meldung. Der Zeitstempel ist ein
        //: DateTime (nicht long): auf net48 ist ``DateTime - long`` nicht definiert,
        //: und der Fehler faellt erst im Windows-Build auf.
        private DateTime _letzteKerzenMeldung = DateTime.MinValue;
        private long _letzteKerzenZahl;
        private decimal _letztesKerzenVolumen;
        private double _summeVerzug;
        private long _anzahlVerzug;
        //: Gleitendes Fenster der Tick-Verzoegerung (Sekunden), 2048 Proben.
        //: Der Mittelwert im Log sagt nicht, ob es ein Ausreisser war; fuer die
        //: Abnahme (p95) braucht es die Verteilung. Ein Ring kostet nichts und
        //: wird nur beim Melden sortiert (alle 10 s), nicht je Tick.
        private readonly double[] _versatzRing = new double[2048];
        private int _versatzIx;
        private int _versatzN;
        private readonly object _versatzLock = new object();
        //: Ring auf EINE Probe je Sekunde gedrosselt: 2048 Proben sind damit
        //: ~34 min Messfenster — ein p95 ueber 5 s Tickvorrat waere nur ein
        //: Momentbild und wuerde die Abnahme („p95 ≤ 2 s") nicht belegen.
        private DateTime _versatzLetzteProbe = DateTime.MinValue;
        private DateTime _letzteVerzugsMeldung = DateTime.MinValue;
        private DateTime _juengsterVerworfen = DateTime.MinValue;
        private DateTime _letzteVerwurfMeldung = DateTime.MinValue;
        //: Ticks werden im NT8-UI-Thread NUR eingereiht. Serialisieren, Puffern und
        //: Kerzen rechnet ein eigener Thread. Grund (gemessen 22.10.): sobald der
        //: Durchsatz stieg (170 Ticks/s), wuchs der Versatz am Handler wieder auf 42 s —
        //: NT8 liefert die Ticks im UI-Thread, und jede dort geleistete Arbeit bremst
        //: die Zustellung selbst.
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
        //: Die eigentliche Tick-Verarbeitung — laeuft in der Pumpe, nie im UI-Thread.
        private Action<string, string, decimal, decimal, DateTime> _verarbeiteTick;

        /// <summary>Verzug je Tick merken (auf 1 Probe/s gedrosselt).</summary>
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

        /// <summary>p95 und Maximum des Messfensters — Abnahmekriterium §5.1/§5.2.</summary>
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
        /// Darf das Add-on `ConnectOnStartup` setzen? **Standard AUS** (Audit-Befund S9): der
        /// Schalter verändert dauerhaft eine Einstellung des Handelsrechners, also nur auf
        /// ausdrückliches `"connect_on_startup": 1` in `%LOCALAPPDATA%\QRIL Connect\connect.json`
        /// (alte Installationen: `C:\qril\connect.json`).
        /// </summary>
        private static bool ConnectOnStartupAllowed()
        {
            return AddonSwitches.ConnectOnStartupAllowed(AddonConfig.ReadText());
        }

        /// <summary>
        /// Sorgt dafür, dass die Handelsverbindung steht — dauerhaft und ohne Klick.
        /// </summary>
        /// <remarks>
        /// Gemessen am 27.10.2026: nach einem NT8-Neustart blieb die Verbindung
        /// 13 Minuten getrennt (`gesendet 0`, keine Ticks), obwohl das Add-on
        /// abonniert hatte. NT8 verbindet sich nicht von selbst. Der Autologon
        /// startet nur Windows; NT8 braucht den zweiten Schritt.
        ///
        /// Zwei Hebel: `ConnectOnStartup` in den Verbindungsoptionen (dauerhaft,
        /// NT8 merkt es sich) und `Connection.Connect` als Sofortmaßnahme, falls
        /// die Verbindung trotzdem steht. Beides nur für echte Handelsverbindungen —
        /// Playback wird nicht angefasst.
        ///
        /// **Seit dem Security-Befund S9 ist der erste Hebel opt-in:** er verändert eine
        /// Einstellung des Handelsrechners dauerhaft, also nur wenn die Schalterdatei (`%LOCALAPPDATA%\QRIL Connect\connect.json`, alte Installationen `C:\qril\connect.json`)
        /// ausdrücklich `{"connect_on_startup": 1}` sagt (`AddonSwitches`, prüfbar im Selbsttest).
        /// Der zweite Hebel (Sofortverbindung) wird unverändert nicht benutzt.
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
                        // KEIN Connection.Connect(...)-Aufruf: die Signatur erwartet
                        // ``ConnectOptions`` (Compiler-Fehler CS1503 am Zielsystem), und
                        // ein geratenes Options-Objekt kann eine laufende Verbindung
                        // trennen. Der Schalter oben ist der belastbare Weg — NT8
                        // merkt ihn sich und verbindet beim naechsten Start selbst.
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
                // Nie werfen: die Verbindung ist wichtiger als die Meldung.
                Logger.Warn("Verbindung sichern: " + ex.GetType().Name + ": " + ex.Message);
            }
        }

        /// <summary>
        /// Holt die eingereihten Ticks ab und verarbeitet sie. Hoechstens 500 je Lauf,
        /// damit ein Schwung den Takt nicht sprengt; der Rest folgt im naechsten Lauf.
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
        //: Der Aggregator-Takt und die NT8-Bar-Updates laufen auf verschiedenen
        //: Threads; ein Dictionary ohne Sperre ist dort ein Datenrennen.
        private readonly object _laufendLock = new object();
        private BarAggregator _aggregator;
        private BarAggregator _sekundenAggregator;
        private System.Threading.Timer _flushTimer;
        //: Hält die Handelsverbindung am Leben: NT8 verbindet sich nach einem
        //: Neustart NICHT von selbst (gemessen 27.10.: 13 Minuten, gesendet 0,
        //: bis der Operator klickte). Der Autologon allein startet nur Windows.
        private System.Threading.Timer _verbindungsTimer;
        private JsonObject _config;
        //: Takt der laufenden Kerze (ms). 0 = jeder Tick. Standard 100 ms:
        //: bei 7–14 Ticks/s je Instrument ist das praktisch jeder Tick, ohne
        //: dass ein Schwall 300 Einzelframes/s erzeugt.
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
            // Historienfenster (1m-Kerzen) fuer den Rueckfill beim Verbindungsaufbau.
            // 0/fehlend = 1 = nur der Anker (Verhalten bis 22.10.).
            _host.HistoryBars = Math.Max(1, Int("history_bars", 1));
            _host.Attach();

            var opt = new ConnectorOptions
            {
                Url = url,
                DeviceId = device,
                Secret = secret,
                SpoolPath = Str("spool_path") is { Length: > 0 } p ? p : @"C:\qril\spool\frames.log",
                // 0.6.0 (2026-11-03): Uebertragungsnachweis je Ereignisart im
                // hello/ack (Ergaenzungsauftrag §1). Die Serverdiagnose nennt
                // fehlende Berichte "Add-on aelter als 0.6.0" — eine Fassung,
                // die das kann und sich 0.5.0 nennt, macht diese Aussage falsch.
                // 0.7.1 (2026-12-11): Paket 4 (acct.orders_snapshot beim Binden und
                // alle 300 s) und die Puffer-Policy, die Einmal-Frames nicht mehr
                // verdraengt. Ohne die Versionsnummer war am Server nicht erkennbar,
                // ob der Orderbestand ueberhaupt gesendet werden kann — das Geraet
                // meldete nach dem Bau weiter die alte Fassung.
                ConnectorVersion = "0.7.1",
                HeartbeatSeconds = Int("heartbeat_s", 5),
                SpoolCapacity = Int("spool_capacity", 20000),
                // 0 = Quotes (bid/ask) nicht senden. Sie haben im Server keinen
                // Leser und sind zwei Drittel des Puffers; bei vollem Puffer
                // stand der Chart-Rueckstand konstant bei ~77 s (03.11.2026).
                QuotesSenden = Int("quotes", 1) != 0,
            };
            _client = new ConnectorClient(opt, _host);
            // Verzugsmessung an den Kern: er meldet p95/max alle 10 s als
            // Status-Frame (Auftrag §5.5) — ohne diesen Weg stand der Wert nur
            // im Log des Kundendesktops.
            _client.VersatzAbfrage = VersatzKennwerte;
            // Takt der laufenden Kerze aus der Konfiguration (0 = jeder Tick).
            LaufenderBarMs = Int("laufender_bar_ms", 100);
            if (LaufenderBarMs < 0) LaufenderBarMs = 0;
            // Katalog der lieferbaren Instrumente an den Kern: er geht im hello mit
            // und macht Symbole waehlbar, fuer die es noch keine Kerzen gibt.
            try { _client.SetCatalog(_host.InstrumentKatalog()); }
            catch (Exception ex) { Logger.Warn("Instrumentenkatalog nicht gesetzt: " + ex.Message); }
            _client.StatusChanged += (s, r) => _log("Status " + s + ": " + r);
            // Vollstaendiger Stack: eine Exception-Meldung allein sagt bei
            // "The node already has a parent" nicht, WER sie wirft.
            _client.Fault += m => _log("Fehler: " + m);
            Logger.Sink = m => _log("Core: " + m);

            // Live-Kerzen baut der Connector aus den Ticks. NT8 liefert über den
            // BarsRequest nur Historie bis zum letzten selbst gebauten Bar; der
            // Tick-Strom ist live (gemessen: Ticks 0,7 s alt, Bars 84 min alt).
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

            // 1-Sekunden-Kerzen: NT8s eigener BarsRequest liefert für eine
            // Sekundenserie KEINE Live-Updates (gemessen 23.10.2026: Abo offen,
            // 3.700 Bar-Updates auf der Minutenserie, 0 Frames mit 1s). Deshalb
            // baut der Connector die Sekunde aus DEMSELBEN Tickstrom, aus dem NT8
            // seinen Chart baut — gleiche Regel (epoche-aligned, nur ``last``),
            // gleicher Rand, aber ohne den Umweg über einen zweiten Abo-Zustand.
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
            /* Laufender Bar im TAKT der Ticks, nicht einmal je Sekunde.
             * Auftrag 22.10.2026 („gleiche Qualität wie NT8 direkt"): NT8 zeichnet
             * den letzten Balken mit jedem Handelsereignis. Gemessen sind das je
             * Instrument 7–14 Ticks/s — die 1-s-Drossel war der einzige sichtbare
             * Unterschied zur Plattform (bis zu 1 s Rückstand im letzten Balken).
             * Der Takt ist konfigurierbar (`laufender_bar_ms`, Standard 100 ms):
             * bei 10 Ticks/s ist das jeder Tick, bei einem Schwall bündelt es auf
             * 10 Aktualisierungen je Sekunde — mehr sieht kein Auge und mehr
             * kostet nur Bandbreite. */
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
            // Der Timer schliesst offene Kerzen an der Minutengrenze, auch wenn kein
            // Tick mehr kommt — sonst bliebe die letzte Kerze ewig "laufend".
            _flushTimer = new System.Threading.Timer(
                _ =>
                {
                    // Beides gehoert in den Hintergrund-Takt, NICHT in den Tick-Handler:
                    // Kerzen schliessen und den Puffer auf die Platte schreiben.
                    try { _aggregator.Flush(DateTime.UtcNow); } catch { }
                    try { _sekundenAggregator?.Flush(DateTime.UtcNow); } catch { }
                    try { _client.FlushSpoolToDisk(); } catch { }
                    // Verlustbuchhaltung sichtbar halten: eine verworfene Kerze ist
                    // eine verlorene Minute Volumen. Der Auftrag vom 03.12.2026
                    // verlangt die MENGE, nicht nur „es wurde etwas verworfen".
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

            // Adapter-Ausgänge an den Draht. Preise sind Decimal bis hierher;
            // der Wechsel nach double passiert nur in NT8 selbst.
            // Tick-Pumpe: eigener Thread, 10-ms-Takt. Sie holt die eingereihten Ticks
            // ab und macht die Arbeit, die vorher den UI-Thread blockierte.
            _tickPump = new System.Threading.Timer(_ => PumpeTicks(), null,
                TimeSpan.FromMilliseconds(10), TimeSpan.FromMilliseconds(10));

            // Verbindung sichern: erst nach 15 s (NT8 baut beim Start selbst auf),
            // dann alle 30 s. Nur solange etwas getrennt ist, wird eingegriffen.
            _verbindungsTimer = new System.Threading.Timer(_ => SichereVerbindung(), null,
                TimeSpan.FromSeconds(15), TimeSpan.FromSeconds(30));

            _host.OnTick = (inst, seite, preis, menge, zeit) =>
            {
                _tickQueue.Enqueue(new TickMsg { Inst = inst, Seite = seite, Preis = preis,
                                                 Menge = menge, Zeit = zeit });
            };

                    // Diese Logik laeuft NICHT im UI-Thread, sondern in der Pumpe.
        _verarbeiteTick = (inst, seite, preis, menge, zeit) =>
            {
                // VERALTUNGS-RIEGEL: NT8 spielt über das BarsRequest-Abonnement
                // historische Ticks nach, waehrend der Chart live laeuft (gemessen
                // 22.10.: Zeitstempel stand bei 08:00:43, waehrend die Uhr lief, und
                // der Versatz wuchs von 296 s auf 1083 s). Solche Ticks sind echt,
                // aber nicht aktuell — sie duerfen nicht als Live-Daten in die
                // Rohablage. 60 s Toleranz: mehr ist Nachlieferung, nicht Livebetrieb.
                double alter = (DateTime.UtcNow - zeit.ToUniversalTime()).TotalSeconds;
                MerkeVersatz(alter);

                // Messbetrieb: den Versatz sichtbar halten, auch wenn er unter der
                // Grenze liegt. Sonst sieht man nur, DASS verworfen wird, aber nicht,
                // wie weit der Strom wirklich hinterherlaeuft.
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
                    // Verlustmenge, nicht nur Verlustzahl: je Tick ist die Menge
                    // bekannt, also ist die fehlende Kontraktzahl exakt summierbar.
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
            // Historie aus dem BarsRequest bleibt der Rückfill; die laufenden Kerzen
            // kommen aus dem Aggregator (siehe oben).
            _host.OnBar = (inst, tf, zeitOpen, o, h, l, c, v, final) =>
            {
                if (final)
                {
                    _client.PublishBar(inst, tf, zeitOpen, o, h, l, c, v, true,
                        priceDefinition: Protocol.PriceDefinition.ProviderNative);
                    return;
                }
                // Laufende Kerzen NUR aus der 1-Sekunden-Serie: die kommt von
                // NT8 selbst und laeuft mit jedem Handelsereignis. Die
                // Minutenhistorie stammt aus dem Serien-Cache und lag im Betrieb
                // 60-190 s hinter der Uhr — ihre laufende Kerze wuerde den Chart
                // zurueckziehen statt ihn zu fuehren.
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
            //: kennung + venueOrderId gehen mit: ohne Kennung ist eine Handorder
            //: in QRIL nicht adressierbar (stornieren braucht sie).
            //: ``roh`` = NT8-OrderState als Text. Der Zustand kann leer sein
            //: (CancelRejected/ChangeRejected/Unknown sind KEIN Lebenszyklus-
            //: Schritt); dann ist der Rohwert die einzige Auskunft. Bis
            //: 2026-10-28 wurde daraus "UNKNOWN" — ein Rang über FILLED, der die
            //: Order dauerhaft blind machte.
            _host.OnOrderState = (konto, name, status, filled, avg, venue, instrument,
                                  typ, limit, stop, seite, menge, roh) =>
                _client.PublishOrderState(name, status, null, filled, avg, venue,
                                          accountId: konto, instrumentId: instrument,
                                          orderType: typ, price: limit, stop: stop,
                                          side: seite, qty: menge, stateRaw: roh);
            _host.OnFill = (konto, orderId, execId, qty, preis, zeit) =>
                _client.PublishFill(orderId, execId, qty, preis, null, zeit, accountId: konto);
            // Automatisches Journal: jede Ausführung des Kontos (auch Handorders,
            // die nicht über QRIL kamen) geht als acct.trade mit Konto und
            // Kontrakt raus. Ohne diesen Weg hätte das Journal nur die Orders,
            // die QRIL selbst ausgelöst hat.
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
            // Vollbestand der Positionen (P0-WP2 Stufe 2.3): eigenes Frame, damit
            // „flach" belegbar ist. ``complete``/``error`` gehen unverändert an
            // den Server — er entscheidet, ob daraus abgeleitet werden darf.
            _host.OnPositionsSnapshot = (konto, snapshotId, takenAt, vollstaendig, positionen,
                                         flach, status, fehler, von, bis) =>
                _client.PublishPositionsSnapshot(konto, snapshotId, takenAt, vollstaendig,
                                                 positionen, flach, status, fehler, von, bis);
            // Orderbestand (Paket 4): die Liste, die am Geraet wirklich liegt.
            // ``exec.order_state`` meldet nur Aenderungen — fehlt eine, bliebe die
            // Order im Ledger fuer immer UNKNOWN. Fehlt der Kern-Frame, bleibt der
            // Haken null und der Adapter meldet nichts (kein stiller Teilerfolg).
            _host.OnOrdersSnapshot = (konto, snapshotId, takenAt, vollstaendig, orders,
                                      status, fehler, von, bis) =>
                _client.PublishOrdersSnapshot(konto, snapshotId, takenAt, vollstaendig, orders,
                                              status, fehler, von, bis);
            _host.OnAccount = (konto, item, wert, provider, status) =>
                KontoVerarbeiten(konto, item, wert, provider, status);
            // Historie-Import: Anfrage vom Server → Adapter, Antwort als Bloecke zurück.
            _client.OnImportRequest = (job, instrument, von, bis) =>
                _host.StarteImport(job, instrument, von, bis);
            // Bar-Historie (Kerzen): eigener Weg, weil er ohne Tick-Vault auskommt.
            _client.OnBarImportRequest = (job, instrument, von, bis, timeframe) =>
                _host.StarteBarImport(job, instrument, von, bis, timeframe);
            _host.OnHistChunk = (job, chunkNo, instrument, records) =>
                _client.PublishHistChunk(job, chunkNo, instrument, records);
            _host.OnHistProgress = (job, detail) => _client.PublishHistProgress(job, detail);
            _host.OnHistDone = (job, zustand, fehler, chunks) =>
                _client.PublishHistDone(job, zustand, fehler, chunks);

            _client.Start();
            _log("Connector gestartet: " + url + " als " + device);

            // Instrumente aus der Konfiguration abonnieren. Der Server kann später
            // über md.subscribe nachsteuern; ohne Liste abonniert der Connector nichts.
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
        /// Kontokennzahlen sammeln und GEBÜNDELT melden (max. 1 Frame je Sekunde).
        ///
        /// Warum nicht je <c>AccountItemUpdate</c> ein Frame: NT8 feuert diese
        /// Ereignisse im Sub-Sekunden-Takt; einzeln gesendet wären das hunderte
        /// Frames pro Minute für denselben Kontostand. Gesendet wird der ZULETZT
        /// gelesene Stand — jede Zahl bleibt die des Brokers, nichts wird geschätzt;
        /// ein fehlendes Item fehlt auch im Frame.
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
                // Zustandswechsel = Initial-Snapshot: beim Binden/Reconnect wird
                // der vorhandene Kasten EINMAL sofort gemeldet (die Drossel unten
                // gilt nur fuer Folgeitems). ``status`` geht unveraendert mit;
                // die Gegenstelle entscheidet, ob sie den Stand bestaetigt.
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
    /// Dateilog. Bewusst nicht das NT8-Log: das Add-on muss auch dann etwas
    /// hinterlassen, wenn NT8 selbst gerade nichts schreibt.
    /// </summary>
    internal static class QrilLog
    {
        public const string Path = @"C:\qril\connector.log";

        /// <summary>
        /// Rotationsgrenze. Eine Logdatei ohne Grenze ist keine Diagnose, sondern
        /// ein Risiko: am Zielsystem stand sie am 10.12.2026 bei 785 MB, und beim
        /// Sitzungsende wurde sie geloescht — die Vorgeschichte fehlte genau dann,
        /// wenn man sie braucht. Bei 8 MiB wird gedreht, eine Vorfassung bleibt.
        /// </summary>
        private const long MaxBytes = 8L * 1024 * 1024;
        /// <summary>Nicht jede Zeile kostet ein stat(): alle 200 Zeilen nachsehen.</summary>
        private const int PruefIntervall = 200;

        private static readonly object Sync = new object();
        private static int _seitPruefung;
        //: -1 = noch nicht gelesen. Danach eine Schaetzung, die bei jeder
        //: Gelegenheitspruefung durch die echte Dateigroesse ersetzt wird.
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
            catch { /* Log darf nie den Betrieb stören */ }
            try { Console.WriteLine("[QRIL] " + message); } catch { }
        }

        /// <summary>Dreht die Datei, wenn sie die Grenze ueberschritten hat.</summary>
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
