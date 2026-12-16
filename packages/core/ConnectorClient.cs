using System;
using System.Collections.Generic;
using System.Globalization;
using System.Net.WebSockets;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;

namespace QrilConnector.Core
{
    /// <summary>Verbindungszustand aus Sicht des Connectors (Spiegel der Serverseite).</summary>
    public enum ConnectorStatus
    {
        Disconnected,
        Connecting,
        Connected,
        Degraded,
        Reconnecting,
        AuthFailed
    }

    /// <summary>
    /// Eine Ausführung (Fill) eines Kontos, wie die Plattform sie führt.
    /// </summary>
    /// <remarks>
    /// Bewusst ein eigener Typ und nicht ein Tupel: die Felder werden an drei
    /// Stellen gebraucht (Historie, Live-Fill, Protokoll) und ein vertauschtes
    /// Paar aus Menge und Preis fällt hier beim Lesen auf, nicht im Journal.
    /// </remarks>
    public sealed class AccountTrade
    {
        /// <summary>Kennung der Ausführung in der Plattform — der Entdoppler.</summary>
        public string TradeId { get; set; } = "";
        public string AccountId { get; set; } = "";
        /// <summary>Instrument in QRIL-Schreibweise (<c>Globex:MNQ 12-26</c>).</summary>
        public string InstrumentId { get; set; } = "";
        /// <summary><c>BUY</c> oder <c>SELL</c>.</summary>
        public string Side { get; set; } = "";
        public decimal Quantity { get; set; }
        public decimal Price { get; set; }
        public DateTime Time { get; set; }
        public decimal? Commission { get; set; }
    }

    /// <summary>
    /// Die Naht zur Handelsplattform. **Der gesamte plattformspezifische Code
    /// liegt hinter diesem Interface** — alles andere in dieser Bibliothek ist
    /// NinjaTrader-frei und deshalb auf Linux kompilier- und testbar.
    /// </summary>
    public interface IHostAdapter
    {
        /// <summary>Name der Plattform für das Pairing (z. B. "ninjatrader").</summary>
        string Platform { get; }

        /// <summary>Version der Plattform, wie sie im Monitoring erscheinen soll.</summary>
        string HostVersion { get; }

        /// <summary>Verfügbare Konten beim Verbindungsaufbau (Discovery, §2.3B).</summary>
        IEnumerable<string> Accounts { get; }

        /// <summary>
        /// Stamm-Symbole, die die Plattform liefern KANN — der Katalog für die
        /// Instrumentenauswahl. Ohne diese Liste kennt der Server nur die
        /// Instrumente, für die schon Kerzen im Bestand liegen; jedes weitere
        /// wäre im Chart nicht wählbar, obwohl der Add-on es liefern kann.
        /// </summary>
        IEnumerable<string> AvailableInstruments { get; }

        /// <summary>
        /// Ausführungen eines Kontos — die Grundlage des automatischen Journals.
        /// </summary>
        /// <remarks>
        /// Gelesen wird die Kontohistorie der PLATTFORM (bei NT8 die
        /// Ausführungen des Kontos), nicht nur das, was über QRIL lief. Genau
        /// das macht den Connector zum Journal: auch Handorders, die der Händler
        /// direkt im Terminal klickt, kommen so an. Ältere Ausführungen als
        /// <paramref name="from"/> bleiben draußen; <c>null</c> heißt „was die
        /// Plattform hergibt".
        /// </remarks>
        IEnumerable<AccountTrade> ReadAccountTrades(string accountId, DateTime? from, DateTime? to);

        /// <summary>Abonniert ein Instrument beim Broker-Datenfeed.</summary>
        void Subscribe(string instrumentId);

        /// <summary>Beendet ein Abonnement.</summary>
        void Unsubscribe(string instrumentId);

        /// <summary>
        /// Reicht eine Orderabsicht an die Plattform. Rückgabe ist die
        /// Bestätigung der PLATTFORM (nicht des Brokers) — „übergeben" heißt
        /// nicht „akzeptiert" (siehe ARCHITECTURE.md).
        /// </summary>
        bool SubmitOrder(JsonObject intent, out string platformOrderId, out string error);

        /// <summary>
        /// Storniert eine Order, die über <c>client_order_id</c> identifiziert wird.
        /// Rückgabe <c>false</c> heißt: nicht stornierbar (unbekannt, schon beendet,
        /// oder die Plattform hat abgelehnt) — der Grund steht in <paramref name="error"/>.
        /// </summary>
        bool CancelOrder(string clientOrderId, out string error);

        /// <summary>
        /// Ändert Preis/Menge einer offenen Order. Optional: nicht jede Plattform
        /// kann das — dann <c>false</c> mit benanntem Grund, nie ein stiller Erfolg.
        /// </summary>
        bool ChangeOrder(string clientOrderId, string? price, string? stop, string? qty,
                         out string error);
    }

    public sealed class ConnectorOptions
    {
        public string Url { get; set; } = "";
        public string DeviceId { get; set; } = "";
        public string Secret { get; set; } = "";
        public string SpoolPath { get; set; } = "";
        public string ConnectorVersion { get; set; } = "0.1.0";
        public int HeartbeatSeconds { get; set; } = 5;
        public int SpoolCapacity { get; set; } = 20000;

        /// <summary>
        /// Bid/Ask-Frames an den Server senden (Default: ja).
        /// </summary>
        /// <remarks>
        /// **Befund 03.11.2026 (Chart-Latenz).** NT8 liefert rund zwei Drittel
        /// Quotes je Tick. Sie haben in QRIL keinen Leser
        /// (``read_raw_ticks`` liest ausschliesslich ``side='last'``), fuellen
        /// aber den Puffer: bei 20 000 Frames und ~260 gesendeten Frames/s
        /// stand der Rueckstand konstant bei **~77 s** — der Chart zeigte den
        /// Stand von vor einer Minute. Mit ``"quotes": 0`` in der
        /// ``connector.json`` sinkt das Angebot unter die Sendekapazitaet, der
        /// Puffer bleibt leer und der Tick geht sofort raus.
        /// </remarks>
        public bool QuotesSenden { get; set; } = true;
    }

    /// <summary>
    /// Der Verbindungsrechner: hält den Kanal, puffert Frames dauerhaft und
    /// sendet sie in der Reihenfolge, in der sie entstanden sind.
    /// </summary>
    /// <remarks>
    /// <para><b>Ein Sendeweg.</b> Alles, was hinausgeht, geht durch den
    /// <see cref="FrameSpool"/>. Damit gibt es keine zwei konkurrierenden
    /// Schreiber (Live-Tick vs. Orderbestätigung) und keinen Frame, der bei
    /// einem Abbruch nur im Speicher stand.</para>
    /// <para><b>Reconnect.</b> Der Kanal wird vom Connector aufgebaut (nie
    /// eingehend), mit exponentiellem Backoff und Jitter. Nach dem Aufbau
    /// werden vorhandene Abonnements erneut angemeldet — der Server merkt sich
    /// keine Abos über eine Sitzung hinaus (siehe ARCHITECTURE.md).</para>
    /// <para><b>Execution ist lokal sperrbar.</b> Ohne <c>exec</c>-Freigabe im
    /// <c>hello_ack</c> wird <see cref="SubmitOrder"/> abgewiesen, BEVOR etwas
    /// auf den Draht geht. Ein abgeschalteter Orderpfad darf nicht davon
    /// abhängen, dass der Server den Frame ablehnt.</para>
    /// </remarks>
    public sealed class ConnectorClient : IDisposable
    {
        private readonly ConnectorOptions _opt;
        private readonly IHostAdapter _host;
        private readonly FrameSpool _spool;
        /// <summary>Uebertragungsnachweis je Ereignisart und Instrument (Ergaenzungsauftrag §1).</summary>
        private readonly Integritaet _integrity = new Integritaet();
        private readonly SequenceSource _seq = new SequenceSource();
        private readonly CancellationTokenSource _cts = new CancellationTokenSource();
        private readonly object _sync = new object();
        //: Unquittierte Import-Bloecke je Auftrag: chunk_no → Frame-Body (JSON).
        //: Sie bleiben bis zur Serverquittung liegen und gehen nach einem
        //: Reconnect erneut raus (der Server ueberspringt bekannte chunk_no).
        private readonly Dictionary<string, SortedDictionary<int, string>> _histPending =
            new Dictionary<string, SortedDictionary<int, string>>();
        //: Rueckstau-Grenze je Auftrag. 512 Bloecke à ~45 KB ≈ 23 MB; mehr
        //: waere auf einem Kundendesktop keine gute Idee, weniger bremst den
        //: Import unnoetig (RTT × Fenster = Durchsatz).
        private const int HistFenster = 512;
        //: Serialisiert Sequenzvergabe + Puffer-Schreiben: nur so ist die Reihenfolge
        //: im Puffer die Reihenfolge der Nummern (sonst falsche Lueckenmeldungen).
        private readonly object _einreih = new object();
        //: Ein WebSocket erlaubt genau EINEN ausstehenden SendAsync. Heartbeat und
        //: Sendeschleife teilen sich den Socket — ohne diese Sperre wirft der zweite
        //: Aufruf "There is already one outstanding 'SendAsync' call" und reisst die
        //: Sitzung (am Zielsystem gemessen: Reconnect alle 40 s + keepalive timeout).
        private readonly SemaphoreSlim _sendLock = new SemaphoreSlim(1, 1);
        //: Frames je WebSocket-Nachricht. 200 Frames je Buendel bei ~1 KB je Frame
        //: bleiben weit unter der 256-KiB-Grenze des Protokolls.
        private int _buendel = 200;
        //: Laufende submit-Kommandos: ein zweiter Weg zur Order ist einer zu viel.
        private readonly HashSet<string> _inFlight = new HashSet<string>(StringComparer.Ordinal);
        private readonly HashSet<string> _subscriptions = new HashSet<string>(StringComparer.Ordinal);
        private Task? _loop;
        private bool _execEnabled;
        private long _sent;
        private long _received;
        //: Letzte vollständige Server-Nachricht (UTC-Ticks). Trägt die Wache gegen die
        //: halboffene Sitzung: Heartbeats werden vom Gateway mit einem
        //: heartbeat-Frame beantwortet, Stille heißt also toter Kanal. Als ``long`` mit
        //: ``Volatile`` gelesen/geschrieben, weil die Empfangsaufgabe schreibt und die
        //: Wache liest — ohne Barriere darf die Wache einen veralteten Stand sehen.
        private long _letzteEmpfangenTicks = DateTime.UtcNow.Ticks;
        //: Letzter erfolgreich abgesetzter Sendevorgang (UTC-Ticks). Ein Sender, der
        //: gerade Frames absetzt, ist kein toter Kanal: am 10.12.2026 riss die Wache
        //: eine Sitzung nach 45 s ohne Server-Nachricht ab, während 10.502 Frames im
        //: Rückstau lagen und der Sender noch 1.107 Frames/10 s absetzte — der Server
        //: buchte die neue Verbindung als ``superseded`` (213 von 255 Trennungen in 24 h).
        //: Ein wirklich toter Gegenpart lässt ``SendAsync`` in die 15-s-Grenze laufen.
        private long _letzteGesendetTicks = DateTime.UtcNow.Ticks;
        //: Zuletzt empfangener Frame-Typ — steht in der Fehlerzeile, wenn die
        //: Sitzung reisst. Ohne ihn sagt „Protokollfehler\" nichts darueber, an
        //: welcher Nachricht es lag (am 23.10. achtmal in zwei Stunden).
        private string _letzterTyp = "-";
        //: Meldetakt des Senders (Puffer/Abfluss) — siehe ``DrainLoopAsync``.
        private DateTime _letzteMeldung = DateTime.MinValue;
        private long _letzterStand;
        //: Heartbeat-Bedarf, gesetzt vom Heartbeat-Takt und AUSGEFUEHRT vom Sender.
        //: Vorher sendete der Heartbeat selbst und stand dabei hinter einem
        //: 200-Frame-Buendel in derselben ``_sendLock``: der Server wartete auf ein
        //: Lebenszeichen, das hinter den Daten wartete (gemessen 26.10.2026 —
        //: EndpointUnavailable/"heartbeat lost" bei vollem Puffer).
        private volatile bool _heartbeatFaellig;
        //: Grund, den die Sitzungswache selbst gesetzt hat, bevor sie den Socket
        //: abbricht. Ohne ihn meldet die Sitzung die FOLGE (die Empfangsaufgabe
        //: stirbt am abgeräumten Socket mit „Cannot access a disposed object")
        //: und nie die Ursache — im Log stand am 02.11.2026 deshalb 130-mal ein
        //: Socket-Fehler statt „keine Server-Nachricht seit 45 s".
        private volatile string? _abbruchGrund;
        //: Verzugsmessung: der Host kennt die Tick-Zeitstempel, der Kern nicht.
        //: Ohne diesen Wert war „Versatz\" nur eine Logzeile im Client.
        public Func<(double p95, double max)>? VersatzAbfrage;

        public ConnectorClient(ConnectorOptions options, IHostAdapter host)
        {
            _opt = options ?? throw new ArgumentNullException(nameof(options));
            _host = host ?? throw new ArgumentNullException(nameof(host));
            if (string.IsNullOrWhiteSpace(_opt.Url)) throw new ArgumentException("Url fehlt");
            _spool = new FrameSpool(_opt.SpoolPath, _opt.SpoolCapacity);
        }

        public ConnectorStatus Status { get; private set; } = ConnectorStatus.Disconnected;
        public bool ExecEnabled { get { lock (_sync) return _execEnabled; } }
        public long Sent { get { lock (_sync) return _sent; } }
        public long Received { get { lock (_sync) return _received; } }
        public long Dropped { get { return _spool.Dropped; } }
        /// <summary>
        /// Verworfene QUOTE-Frames (bid/ask) — getrennt von <see cref="Dropped"/>,
        /// weil ein verlorener Quote den Kurs nicht verändert, ein verlorener
        /// <c>last</c>-Tick aber Volumen und Kerze. Unter Last ist das Verhältnis
        /// die einzige Aussage darüber, ob der Quote-Vorrang wirklich greift.
        /// </summary>
        public long DroppedQuotes { get { return _spool.DroppedQuotes; } }
        /// <summary>
        /// Verworfene KURS-Frames (``last``-Ticks, Kerzen, Kontomeldungen). Muss im
        /// Betrieb null bleiben: wächst sie, verliert der Chart Volumen.
        /// </summary>
        public long DroppedKurs { get { return _spool.DroppedKurs; } }
        /// <summary>
        /// Verworfene KERZEN. Getrennt gezaehlt, weil eine Kerze nicht „ein
        /// Datenpunkt" ist: ihr Verlust nimmt die ganze Minute Volumen aus dem
        /// Bestand — und genau diese Größe war im NT8-Auftrag offen.
        /// </summary>
        public long DroppedBars { get { return _spool.DroppedBars; } }
        /// <summary>Das in verworfenen Kerzen enthaltene Volumen (Kontrakte).</summary>
        public decimal DroppedBarVolume { get { return _spool.DroppedBarVolume; } }
        public int Pending { get { return _spool.Pending; } }

        /// <summary>Uebertragungsnachweis je Ereignisart und Instrument (§1).</summary>
        public JsonObject IntegritaetJson() { return _integrity.ToJson(); }
        /// <summary>Wie oft der Puffer sein Segment abgedreht hat (Diagnose).</summary>
        public long Segmentwechsel { get { return _spool.Segmentwechsel; } }

        public event Action<ConnectorStatus, string>? StatusChanged;
        public event Action<ServerMessage>? ServerCommand;
        public event Action<string>? Fault;

        public void Start()
        {
            if (_loop != null) return;                     // idempotent, wie die Provider-Schicht
            _loop = Task.Run(() => RunAsync(_cts.Token));
        }

        public async Task StopAsync()
        {
            _cts.Cancel();
            if (_loop != null)
            {
                try { await _loop.ConfigureAwait(false); } catch { /* Abbau */ }
                _loop = null;
            }
            SetStatus(ConnectorStatus.Disconnected, "gestoppt");
        }

        public void Dispose()
        {
            try { _cts.Cancel(); } catch { }
            _spool.Dispose();
            _cts.Dispose();
        }

        // ── Ausgehende Ereignisse (von der Plattform gerufen) ─────

        /// <summary>Ein Tick. Preis/Menge als Dezimalstring, Zeitstempel optional.</summary>
        public void PublishTick(string instrumentId, decimal price, decimal size,
                                DateTime? eventTime, string? side = null,
                                DataQuality dq = DataQuality.Ok)
        {
            var body = new JsonObject
            {
                ["instrument_id"] = instrumentId,
                ["price"] = Protocol.Dec(price),
                ["size"] = Protocol.Dec(size),
                ["event_time"] = Protocol.TimeOrNull(eventTime),
                ["side"] = side,
                ["dq"] = dq.ToWire()
            };
            Enqueue(Protocol.Tick, body, FrameArt.Kurs, size);
        }

        /// <summary>
        /// Ein Orderbuchstand. Level als (Preis, Menge)-Paare in derselben
        /// Reihenfolge wie beim Broker (bestes Level zuerst).
        /// </summary>
        public void PublishBook(string instrumentId, IEnumerable<(decimal price, decimal size)> bids,
                                IEnumerable<(decimal price, decimal size)> asks,
                                DateTime? eventTime, DataQuality dq = DataQuality.Ok)
        {
            var body = new JsonObject
            {
                ["instrument_id"] = instrumentId,
                ["bids"] = Levels(bids),
                ["asks"] = Levels(asks),
                ["event_time"] = Protocol.TimeOrNull(eventTime),
                ["dq"] = dq.ToWire()
            };
            Enqueue(Protocol.Book, body);
        }

        public void PublishBar(string instrumentId, string timeframe, DateTime tsOpen,
                               decimal o, decimal h, decimal l, decimal c, decimal volume,
                               bool isFinal, DataQuality dq = DataQuality.Ok,
                               string priceDefinition = null)
        {
            var body = new JsonObject
            {
                ["instrument_id"] = instrumentId,
                ["timeframe"] = timeframe,
                ["ts_open"] = Protocol.Time(tsOpen),
                ["open"] = Protocol.Dec(o),
                ["high"] = Protocol.Dec(h),
                ["low"] = Protocol.Dec(l),
                ["close"] = Protocol.Dec(c),
                ["volume"] = Protocol.Dec(volume),
                ["is_final"] = isFinal,
                ["dq"] = dq.ToWire()
            };
            // Nur setzen, was das Gerät wirklich weiss: ein fehlendes Feld laesst
            // der Server auf UNVERIFIED. Der Aggregator baut aus dem Tickstrom
            // (TRADE_LAST), die Series-Balken kommen unveraendert von NT8
            // (PROVIDER_NATIVE) — zwei verschiedene Aussagen, nie geraten.
            if (priceDefinition != null)
            {
                body["price_definition"] = priceDefinition;
            }
            // Volumen MITGEBEN: verwirft der Puffer die Kerze unter Last, ist das
            // die verlorene Kontraktzahl — die Zahl, die der NT8-Auftrag vom
            // 03.12.2026 („Verlustmenge qualifizieren") verlangt. Ohne sie waere
            // der Verlust nur ein Zaehler ohne Größe.
            Enqueue(Protocol.Bar, body, FrameArt.Kerze, volume);
        }

        public void PublishAccount(string accountId, string broker, string status,
                                   decimal? balance = null, string currency = "USD",
                                   IDictionary<string, decimal?> items = null)
        {
            var body = new JsonObject
            {
                ["account_id"] = accountId,
                ["broker"] = broker,
                ["status"] = status,
                ["balance"] = balance.HasValue ? Protocol.Dec(balance.Value) : null,
                ["currency"] = currency,
                ["origin"] = _host.Platform            // Herkunft ist Pflicht (§9.4)
            };
            // Kontokennzahlen als EIGENE Werte (additiv, 2026-10-25): Equity allein
            // reicht der LIVE-Fläche nicht — Kaufkraft, realisiert/unrealisiert und
            // Verfügbar stehen im Panel. Fehlt ein Wert, fehlt er AUCH hier (kein 0).
            if (items != null && items.Count > 0)
            {
                var kasten = new JsonObject();
                foreach (var paar in items)
                {
                    if (paar.Value.HasValue) kasten[paar.Key] = Protocol.Dec(paar.Value.Value);
                }
                body["items"] = kasten;
            }
            Enqueue(Protocol.Account, body, FrameArt.Konto);
        }

        /// <summary>
        /// Orderabsicht an QRIL. Gibt false zurück, wenn der Orderpfad lokal
        /// gesperrt ist (kein <c>exec</c> im hello_ack) — dann geht NICHTS hinaus.
        /// </summary>
        public bool SubmitOrderIntent(string accountId, string instrumentId, string clientOrderId,
                                      string side, decimal quantity, string orderType,
                                      string timeInForce, out string grund,
                                      decimal? price = null, decimal? stop = null,
                                      decimal? target = null,
                                      decimal? slPrice = null, decimal? tpPrice = null)
        {
            if (!ExecEnabled)
            {
                grund = "Orderpfad lokal gesperrt (kein exec-Kanal freigegeben)";
                return false;
            }
            if (slPrice.HasValue != tpPrice.HasValue)
            {
                grund = "SL/TP nur gemeinsam (sl_price und tp_price)";
                return false;
            }
            var body = new JsonObject
            {
                ["client_order_id"] = clientOrderId,
                ["account_id"] = accountId,
                ["instrument_id"] = instrumentId,
                ["side"] = side,
                ["qty"] = Protocol.Dec(quantity),
                ["order_type"] = orderType,
                ["price"] = price.HasValue ? Protocol.Dec(price.Value) : null,
                ["stop"] = stop.HasValue ? Protocol.Dec(stop.Value) : null,
                ["target"] = target.HasValue ? Protocol.Dec(target.Value) : null,
                ["time_in_force"] = timeInForce
            };
            //: Schutzorder-Preise als EIGENE Felder — ``stop`` ist der Trigger
            //: einer Stop-Order und darf nicht doppelt belegt werden.
            if (slPrice.HasValue) body["sl_price"] = Protocol.Dec(slPrice.Value);
            if (tpPrice.HasValue) body["tp_price"] = Protocol.Dec(tpPrice.Value);
            Enqueue(Protocol.OrderIntent, body);
            grund = "";
            return true;
        }

        /// <summary>Orderzustand, wie ihn die Plattform meldet — mit Vorgänger.</summary>
        /// <summary>
        /// Puffer auf die Platte schreiben. Aus dem Hintergrund-Takt gerufen — der
        /// Tick-Handler darf keinen Festplatten-Sync ausloesen (das blockierte NT8s
        /// Oberflaeche und liess den Marktdaten-Rueckstand auf 185 s wachsen).
        /// </summary>
        public void FlushSpoolToDisk()
        {
            try { _spool?.FlushToDisk(); } catch (Exception ex) { Logger.Warn("Spool-Flush: " + ex.Message); }
        }

        public void PublishOrderState(string clientOrderId, string status, string? previousStatus,
                                      decimal? filledQty = null, decimal? avgPrice = null,
                                      string? venueOrderId = null, string? error = null,
                                      string? accountId = null, string? instrumentId = null,
                                      string? orderType = null, decimal? price = null,
                                      decimal? stop = null, string? side = null,
                                      decimal? qty = null, string? stateRaw = null)
        {
            var body = new JsonObject
            {
                ["client_order_id"] = clientOrderId,
                //: Konto und Instrument gehoeren an den Zustand: ohne sie ist eine
                //: Handorder in QRIL nicht einordenbar (gemessen 23.10.2026: Zeile
                //: ohne Konto/Instrument, nur Kennung und Status).
                ["account_id"] = accountId,
                ["instrument_id"] = instrumentId,
                //: Leerer Status ist ein gueltiger Zustand: CancelRejected,
                //: ChangeRejected und OrderState.Unknown sind KEIN
                //: Lebenszyklus-Schritt. Frueher wurde daraus "UNKNOWN", was der
                //: Gateway als Rang ueber FILLED fuehrte und danach jede weitere
                //: Meldung verwarf (71 haengende Orders, 10 mit echten Fills).
                ["status"] = status ?? "",
                //: Der Rohwert ist die einzige eindeutige Auskunft ueber den
                //: Plattformzustand. Er geht IMMER mit.
                ["state_raw"] = stateRaw ?? "",
                ["previous_status"] = previousStatus,
                // Eigene Zählung je Order: die Zustandsfolge ist ein anderer
                // Strom als die Transportsequenz des Frames.
                ["seq"] = _seq.Next("orderstate:" + clientOrderId),
                ["filled_qty"] = filledQty.HasValue ? Protocol.Dec(filledQty.Value) : null,
                ["avg_px"] = avgPrice.HasValue ? Protocol.Dec(avgPrice.Value) : null,
                ["venue_order_id"] = venueOrderId,
                // Grund einer Ablehnung gehoert an den Zustand: sonst sieht man im
                // Server nur REJECTED und weiss nicht, warum (siehe ARCHITECTURE.md).
                ["error"] = error
            };
            // Seit 2026-10-26: Ordertyp, Preis/Stop, Seite und Menge. Ohne sie
            // kennt QRIL eine offene Order nur als Kennung + Status — sie laesst
            // sich weder vollstaendig anzeigen noch im Chart als Linie zeichnen
            // (gemessen an Handorders im NT8-Control-Center). Nur gesetzt, wenn
            // der Adapter sie kennt: kein geratener Preis, kein geratener Typ.
            if (!string.IsNullOrEmpty(orderType)) body["order_type"] = orderType;
            if (!string.IsNullOrEmpty(side)) body["side"] = side;
            if (price.HasValue) body["price"] = Protocol.Dec(price.Value);
            if (stop.HasValue) body["stop"] = Protocol.Dec(stop.Value);
            if (qty.HasValue) body["qty"] = Protocol.Dec(qty.Value);
            Enqueue(Protocol.OrderState, body);
        }

        /// <summary>
        /// Eine offene Position. Menge ist vorzeichenbehaftet (negativ = short),
        /// weil ein Positionsabgleich sonst die Richtung nicht kennt.
        /// </summary>
        public void PublishPosition(string accountId, string instrumentId, decimal quantity,
                                    decimal? avgPrice = null, decimal? pointValue = null,
                                    decimal? tickSize = null, string expiry = null,
                                    string nextExpiry = null)
        {
            var body = new JsonObject
            {
                ["account_id"] = accountId,
                ["instrument_id"] = instrumentId,
                ["qty"] = Protocol.Dec(quantity),
                ["avg_price"] = avgPrice.HasValue ? Protocol.Dec(avgPrice.Value) : null,
                ["origin"] = _host.Platform
            };
            // Kontraktgroessen aus dem MasterInstrument: damit rechnet QRIL
            // Risiko/Reward und den PnL in Waehrung (sonst nur in Punkten).
            if (pointValue.HasValue) body["point_value"] = Protocol.Dec(pointValue.Value);
            if (tickSize.HasValue) body["tick_size"] = Protocol.Dec(tickSize.Value);
            // Verfall des Kontrakts (Add-on 0.6): NT8 kennt ihn je Instrument.
            // Nur setzen, wenn bekannt — ein leeres Feld waere "unbekannt" als
            // Behauptung, und der Server wuerde es als Termin speichern.
            if (!string.IsNullOrEmpty(expiry)) body["expiry"] = expiry;
            if (!string.IsNullOrEmpty(nextExpiry)) body["next_expiry"] = nextExpiry;
            Enqueue(Protocol.Position, body);
        }

        /// <summary>
        /// Ein VOLLSTAENDIGER Positionsbestand zu einem Zeitpunkt.
        ///
        /// Der Unterschied zu <see cref="PublishPosition"/> ist die Aussage:
        /// hier steht, WANN gelesen wurde, ob die Erfassung vollständig war und
        /// welche Instrumente ausdrücklich flach sind. Der Empfänger darf daraus
        /// „Position 0" ableiten — aber nur bei <c>complete = true</c>. Ist die
        /// Erfassung gescheitert, geht <c>complete = false</c> mit dem Fehler
        /// mit: ein unvollständiger Bestand wird NICHT als leer verkauft.
        /// </summary>
        /// <param name="takenFrom">Beginn des Auslesens (NT8-Zeit). Zusammen mit
        /// <paramref name="takenTo"/> die EINDEUTIGE Ereignisgrenze: ein Fill
        /// zwischen den beiden kann im Bestand enthalten sein oder nicht, und der
        /// Server behandelt ihn deshalb als Grenzfall statt ihn doppelt zu zählen.</param>
        /// <param name="takenTo">Ende des Auslesens (NT8-Zeit).</param>
        public void PublishPositionsSnapshot(string accountId, string snapshotId,
                                             DateTime takenAt, bool complete,
                                             JsonArray positions, JsonArray flatInstruments,
                                             string connectionStatus, string error,
                                             DateTime? takenFrom = null, DateTime? takenTo = null)
        {
            var body = new JsonObject
            {
                ["account_id"] = accountId,
                ["snapshot_id"] = snapshotId,
                // NT8-Zeit (nicht Serverzeit): nur damit ist ein Fill zwischen
                // zwei Beständen eindeutig dem richtigen Fenster zuzuordnen.
                ["taken_at"] = Protocol.TimeOrNull(takenAt),
                ["taken_from"] = takenFrom.HasValue ? Protocol.TimeOrNull(takenFrom.Value) : null,
                ["taken_to"] = takenTo.HasValue ? Protocol.TimeOrNull(takenTo.Value) : null,
                ["complete"] = complete,
                ["positions"] = positions ?? new JsonArray(),
                ["flat_instruments"] = flatInstruments ?? new JsonArray(),
                ["connection_status"] = connectionStatus ?? string.Empty,
                ["error"] = string.IsNullOrEmpty(error) ? null : error,
                ["origin"] = _host.Platform
            };
            Enqueue(Protocol.PositionsSnapshot, body);
        }

        /// <summary>
        /// Vollbestand der Orders am Handelsrechner (``acct.orders_snapshot``).
        /// </summary>
        /// <remarks>
        /// Warum ein eigener Frame: ``exec.order_state`` meldet nur ÄNDERUNGEN.
        /// Geht eine Meldung verloren, bleibt die Order im Ledger für immer
        /// ``UNKNOWN`` — am Zielsystem 03.12.2026: 76 Orders. Der Bestand ist der
        /// vierte Zeuge und die einzige Aussage der PLATTFORM darüber, was
        /// tatsächlich am Markt liegt.
        /// <para><b>``complete`` ist Pflicht, nicht Dekoration.</b> Nur wenn die
        /// Schleife über <c>Account.Orders</c> fehlerfrei durchlief, darf der
        /// Server „fehlt in der Liste" überhaupt erwägen. Eine Ausnahme setzt
        /// <c>complete=false</c> und den Fehlertext — sie wird nicht verschluckt.</para>
        /// </remarks>
        public void PublishOrdersSnapshot(string accountId, string snapshotId, DateTime takenAt,
                                          bool complete, JsonArray orders,
                                          string connectionStatus, string error,
                                          DateTime? takenFrom = null, DateTime? takenTo = null)
        {
            var body = new JsonObject
            {
                ["account_id"] = accountId ?? string.Empty,
                ["snapshot_id"] = snapshotId ?? string.Empty,
                ["taken_at"] = Protocol.TimeOrNull(takenAt),
                // Lese- und Meldezeitpunkt getrennt: eine Order, die WÄHREND des
                // Auslesens entsteht, darf nicht als „fehlt" gelten.
                ["taken_from"] = takenFrom.HasValue ? Protocol.TimeOrNull(takenFrom.Value) : null,
                ["taken_to"] = takenTo.HasValue ? Protocol.TimeOrNull(takenTo.Value) : null,
                ["complete"] = complete,
                // Tiefe Kopie: der Aufrufer behaelt seine Liste, und derselbe
                // Knoten kann nicht in zwei Rahmen haengen ("The node already has
                // a parent" — am Zielsystem schon einmal passiert).
                ["orders"] = orders == null ? new JsonArray() : (JsonArray)orders.DeepClone(),
                ["connection_status"] = connectionStatus ?? string.Empty,
                ["error"] = string.IsNullOrEmpty(error) ? null : error,
                ["origin"] = _host.Platform
            };
            Enqueue(Protocol.OrdersSnapshot, body);
        }

        /// <summary>Ein Fill. Herkunft und Zeitpunkt sind Pflicht, nichts wird geschätzt.</summary>
        public void PublishFill(string clientOrderId, string fillId, decimal quantity,
                                decimal price, decimal? commission = null, DateTime? time = null,
                                string accountId = null, string instrumentId = null)
        {
            var body = new JsonObject
            {
                ["client_order_id"] = clientOrderId,
                ["fill_id"] = fillId,
                ["qty"] = Protocol.Dec(quantity),
                ["price"] = Protocol.Dec(price),
                ["commission"] = commission.HasValue ? Protocol.Dec(commission.Value) : null,
                ["fill_time"] = Protocol.TimeOrNull(time)
            };
            // Konto und Instrument gehen mit, wenn der Adapter sie kennt: ohne
            // sie ist ein Fill im Journal nicht zuzuordnen (welches Konto, welcher
            // Kontrakt). Ältere Server ignorieren die Felder.
            if (!string.IsNullOrEmpty(accountId)) body["account_id"] = accountId;
            if (!string.IsNullOrEmpty(instrumentId)) body["instrument_id"] = instrumentId;
            Enqueue(Protocol.Fill, body);
        }

        /// <summary>
        /// Meldet eine Ausführung des Kontos (``acct.trade``) — der Weg, auf dem
        /// das Journal die Trades bekommt.
        /// </summary>
        /// <param name="history">Aus einer Historien-Anfrage statt aus dem Live-Strom.</param>
        /// <param name="t">Die Ausführung (Konto, Kontrakt, Seite, Menge, Preis, Zeit).</param>
        public void PublishAccountTrade(AccountTrade t, bool history = false)
        {
            var body = new JsonObject
            {
                ["account_id"] = t.AccountId ?? "",
                ["instrument_id"] = t.InstrumentId ?? "",
                ["side"] = t.Side ?? "",
                ["qty"] = Protocol.Dec(t.Quantity),
                ["price"] = Protocol.Dec(t.Price),
                // ``origin`` ist Pflichtfeld des Protokolls: ein Fill ohne
                // Herkunft wäre im Journal nicht einordenbar.
                ["origin"] = "ninjatrader",
                ["fill_id"] = t.TradeId ?? "",
                ["fill_time"] = Protocol.TimeOrNull(t.Time),
                ["commission"] = t.Commission.HasValue ? Protocol.Dec(t.Commission.Value) : null,
                ["history"] = history
            };
            Enqueue(Protocol.Trade, body);
        }

        /// <summary>Meldet dem Server eine erkannte Lücke — nie stillschweigend überspringen.</summary>
        public void PublishGap(string instrumentId, DateTime from, DateTime to, string reason)
        {
            var body = new JsonObject
            {
                ["instrument_id"] = instrumentId,
                ["from"] = Protocol.Time(from),
                ["to"] = Protocol.Time(to),
                ["reason"] = reason
            };
            Enqueue(Protocol.Gap, body);
        }

        public void ReportStatus(string state, string reason)
        {
            Enqueue(Protocol.Status, new JsonObject { ["state"] = state, ["reason"] = reason });
        }

        // ── intern ────────────────────────────────────────────────
        private bool Enqueue(string type, JsonObject body,
                             FrameArt frameArt = FrameArt.Kurs, decimal volumen = 0m)
        {
            // Sequenz beim EINREIHEN vergeben, nicht beim Senden: der Puffer ist
            // FIFO und es gibt genau einen Sender, also ist Einreih- gleich
            // Sendereihenfolge — und die Nummer überlebt einen Abbruch, ohne dass
            // ein gepufferter Frame nachträglich umnummeriert werden müsste.
            //
            // **Zuweisung und Schreiben unter EINEM Lock (gemessen 22.10.2026):**
            // NT8 ruft den Handler aus mehreren Threads. Wurde die Nummer ausserhalb
            // des Puffer-Locks vergeben, schrieb Thread B die 101 vor der 100 von
            // Thread A — der Server sah 44 890 „Lücken" in 30 Minuten, obwohl kein
            // einziger Tick fehlte (alle gemeldeten Nummern lagen in der Ablage).
            // Reihenfolge im Puffer == Reihenfolge der Nummern ist die Bedingung
            // dafür, dass die Lückenbuchhaltung überhaupt etwas aussagt.
            bool ergebnis = false;
            lock (_einreih)
            {
                string stream = StreamOf(type, body);
                // Quotes (bid/ask) sind entbehrlich, wenn der Puffer voll ist:
                // sie zuerst zu opfern haelt Kurs und Volumen vollstaendig.
                string side = body["side"]?.GetValue<string>() ?? "";
                bool quote = type == Protocol.Tick
                    && (side == "bid" || side == "ask");
                string art = Integritaet.Art(type, body["side"]?.GetValue<string>());
                string instr = body["instrument_id"]?.GetValue<string>() ?? "";
                // **Policy ``quotes`` (Befund 03.11.2026).** Ohne Leser im Server
                // kosten Quotes zwei Drittel des Puffers und damit die Latenz
                // (~77 s Rueckstand bei 20 000 Frames). Sie werden deshalb gar
                // nicht erst eingereiht — gezaehlt aber schon, als verworfen,
                // damit der Nachweis keinen stillen Auslass zeigt.
                if (quote && !_opt.QuotesSenden)
                {
                    _integrity.ErfasstUndGepuffert(art, instr, false);
                    // Bewusst nicht gesendet (Policy), nicht "vom Puffer abgewiesen":
                    // fuer den Aufrufer ist der Fall erledigt, kein Nachsenden.
                    ergebnis = true;
                }
                else
                {
                long? seq = null;
                if (type.StartsWith("md.", StringComparison.Ordinal)
                    || type.StartsWith("exec.", StringComparison.Ordinal)
                    || type.StartsWith("acct.", StringComparison.Ordinal))
                {
                    seq = _seq.Next(stream);       // Transportsequenz je Strom
                }
                var frame = new Frame(type, body, seq, _opt.DeviceId);
                // Entbehrlich sind nur Momentaufnahmen: ein Tick (last) und ein
                // Quote. Balken, Fills, Orderzustaende und Kontomeldungen
                // existieren genau einmal — sie duerfen bei vollem Puffer NICHT
                // verdraengt werden (Regel 4a, gemessen 04.12.2026: 2,77 Mio
                // Verwuerfe, davon 0 Quotes).
                bool entbehrlich = quote
                    || (type == Protocol.Tick && side == "last");
                bool angenommen = _spool.Enqueue(frame.ToJson(), quote, frameArt,
                                                 volumen, entbehrlich);
                // Erfasst wird JEDES Ereignis, das der Adapter liefert — auch das
                // verworfene. Ohne diese Zeile waere „verworfen" unsichtbar und
                // der Verlust erst am Server als Luecke sichtbar (§1).
                _integrity.ErfasstUndGepuffert(art, instr, angenommen);
                ergebnis = angenommen;
                }
            }
            lock (_sync) Monitor.PulseAll(_sync);
            return ergebnis;
        }

        private static string StreamOf(string type, JsonObject body)
        {
            if (type.StartsWith("md.", StringComparison.Ordinal))
                return (body["instrument_id"]?.GetValue<string>() ?? "?") + "|" +
                       (body["timeframe"]?.GetValue<string>() ?? "tick");
            return body["client_order_id"]?.GetValue<string>()
                   ?? body["account_id"]?.GetValue<string>() ?? "?";
        }

        private void SetStatus(ConnectorStatus status, string reason)
        {
            Status = status;
            try { StatusChanged?.Invoke(status, reason); } catch { /* Anzeige darf nie stören */ }
        }

        private async Task RunAsync(CancellationToken ct)
        {
            int versuch = 0;
            while (!ct.IsCancellationRequested)
            {
                using var ws = new ClientWebSocket();
                ws.Options.SetRequestHeader("Authorization", "Bearer " + _opt.Secret);
                ws.Options.SetRequestHeader("X-QRIL-Device", _opt.DeviceId);
                // KEIN clientseitiges WS-Keepalive (Ping). Der .NET-Framework-Client
                // beantwortet Pings nur, wenn er selbst keine sendet; mit
                // KeepAliveInterval != 0 blieb das Pong aus und der Server schloss
                // nach ping_interval+ping_timeout (2x20 s) mit "keepalive ping timeout".
                // Die Lebendigkeit traegt der Anwendungs-Heartbeat (alle 5 s), den der
                // Gateway selbst auswertet - ein zweiter Mechanismus ist nicht noetig.
                ws.Options.KeepAliveInterval = TimeSpan.Zero;

                try
                {
                    SetStatus(versuch == 0 ? ConnectorStatus.Connecting : ConnectorStatus.Reconnecting,
                              "verbinde " + _opt.Url);
                    await ws.ConnectAsync(new Uri(_opt.Url), ct).ConfigureAwait(false);
                    versuch = 0;
                    await SessionAsync(ws, ct).ConfigureAwait(false);
                }
                catch (OperationCanceledException) { break; }
                catch (WebSocketException ex)
                {
                    SetStatus(ConnectorStatus.Reconnecting, "Kanal weg: " + ex.Message);
                }
                catch (Exception ex)
                {
                    // ToString() statt Message: nur der Stack sagt, welche Stelle
                    // den Kanal reisst (gemessen: "The node already has a parent"
                    // ohne Stack kostete zwei Blindversuche).
                    Fault?.Invoke(ex.ToString());
                    SetStatus(ConnectorStatus.Reconnecting, ex.GetType().Name + ": " + ex.Message);
                }

                if (ct.IsCancellationRequested) break;
                versuch++;
                var wartezeit = TimeSpan.FromSeconds(Math.Min(30, Math.Pow(2, Math.Min(versuch, 5))));
                // Jitter: ohne ihn verbinden sich nach einem Serverneustart alle
                // Connectoren in derselben Sekunde.
                var jitter = TimeSpan.FromMilliseconds(new Random().Next(0, 700));
                try { await Task.Delay(wartezeit + jitter, ct).ConfigureAwait(false); }
                catch (OperationCanceledException) { break; }
            }
            SetStatus(ConnectorStatus.Disconnected, "beendet");
        }

        private async Task SessionAsync(ClientWebSocket ws, CancellationToken ct)
        {
            Logger.Warn("Sitzung offen (CloseStatus bei Ende wird protokolliert)");
            var helloAck = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
            using var sessionCts = CancellationTokenSource.CreateLinkedTokenSource(ct);

            Volatile.Write(ref _letzteEmpfangenTicks, DateTime.UtcNow.Ticks);
            Volatile.Write(ref _letzteGesendetTicks, DateTime.UtcNow.Ticks);
            _abbruchGrund = null;
            var receive = Task.Run(async () =>
            {
                var buffer = new byte[64 * 1024];
                var sb = new StringBuilder();
                // Ein UTF-8-Zeichen darf über zwei Empfänge verteilt sein (bei
                // ~45-KB-Bloecken passiert das regelmaessig). GetString() je
                // Fragment macht daraus zwei Ersatzzeichen — der JSON-Text
                // bleibt lesbar, die Umlaute sind kaputt. Ein Decoder über die
                // ganze Sitzung haelt den halben Zeichensatz zurueck.
                var decoder = Encoding.UTF8.GetDecoder();
                var chars = new char[Encoding.UTF8.GetMaxCharCount(buffer.Length)];
                while (!sessionCts.IsCancellationRequested)
                {
                    var result = await ws.ReceiveAsync(new ArraySegment<byte>(buffer), sessionCts.Token)
                                         .ConfigureAwait(false);
                    if (result.MessageType == WebSocketMessageType.Close)
                    {
                        Logger.Warn("Server hat geschlossen: Code=" + result.CloseStatus
                                    + " Grund=" + (result.CloseStatusDescription ?? "")
                                    + " letzter Frame=" + _letzterTyp);
                        throw new WebSocketException(
                            "Server hat geschlossen: " + result.CloseStatus + " "
                            + result.CloseStatusDescription);
                    }
                    int anzahl = decoder.GetChars(buffer, 0, result.Count, chars, 0);
                    sb.Append(chars, 0, anzahl);
                    if (!result.EndOfMessage) continue;
                    string json = sb.ToString();
                    sb.Clear();
                    Volatile.Write(ref _letzteEmpfangenTicks, DateTime.UtcNow.Ticks);
                    lock (_sync) _received++;
                    var msg = ServerMessage.Parse(json);
                    _letzterTyp = msg.Type;
                    await HandleServerMessageAsync(ws, msg, helloAck, sessionCts.Token).ConfigureAwait(false);
                }
            }, sessionCts.Token);

            var heartbeat = Task.Run(async () =>
            {
                while (!sessionCts.IsCancellationRequested)
                {
                    await Task.Delay(TimeSpan.FromSeconds(_opt.HeartbeatSeconds), sessionCts.Token)
                              .ConfigureAwait(false);
                    if (ws.State == WebSocketState.Open)
                    {
                        // NICHT selbst senden (siehe ``_heartbeatFaellig``): nur
                        // anmelden. Der Sender schickt ihn zwischen zwei Buendeln,
                        // also VOR den restlichen Daten — ein voller Puffer kann
                        // die Verbindung damit nicht mehr toeten.
                        _heartbeatFaellig = true;
                        lock (_sync) Monitor.PulseAll(_sync);
                    }
                }
            }, sessionCts.Token);

            var sender = Task.Run(() => DrainLoopAsync(ws, sessionCts.Token), sessionCts.Token);

            /* WACHE GEGEN DIE HALBOFFENE SITZUNG (gemessen 23.10.2026).
             * Ist der Kanal auf einer Seite tot, ohne dass ein FIN ankommt, blockiert
             * ReceiveAsync unbegrenzt; der Heartbeat sieht ws.State != Open und sendet
             * NICHTS, also merkt auch der Server nichts. Ergebnis: der Connector stand
             * 10 Minuten "CONNECTED" ohne einen einzigen Tick, ohne Reconnect, ohne
             * Fehlerzeile. NT8-Pings sind keine Option (der .NET-Framework-Client
             * antwortet nicht zuverlässig), deshalb entscheidet die Stille: 45 s ohne
             * Server-Nachricht = Sitzung tot, abbrechen und neu verbinden. */
            var wache = Task.Run(async () =>
            {
                while (!sessionCts.IsCancellationRequested)
                {
                    await Task.Delay(TimeSpan.FromSeconds(10), sessionCts.Token).ConfigureAwait(false);
                    long letzte = Math.Max(Volatile.Read(ref _letzteEmpfangenTicks),
                                           Volatile.Read(ref _letzteGesendetTicks));
                    if (TimeSpan.FromTicks(DateTime.UtcNow.Ticks - letzte).TotalSeconds > 45)
                    {
                        // Grund VOR dem Abbruch setzen: das Abräumen des Sockets
                        // lässt die Empfangsaufgabe mit einem Socket-Fehler enden,
                        // und der ist nicht die Ursache.
                        _abbruchGrund = "keine Server-Nachricht und kein Sendefortschritt seit 45 s - Sitzung gilt als tot";
                        try { ws.Abort(); } catch { }
                        throw new TimeoutException(_abbruchGrund);
                    }
                }
            }, sessionCts.Token);

            var fertig = await Task.WhenAny(receive, heartbeat, sender, wache).ConfigureAwait(false);
            sessionCts.Cancel();
            foreach (var t in new[] { receive, heartbeat, sender, wache })
            {
                try { await t.ConfigureAwait(false); } catch { /* Abbau */ }
            }

            // WELCHE Aufgabe zuerst endete - bisher verschluckt dieser Block jede
            // Ausnahme, und der Reconnect sah wie ein Serverproblem aus.
            string name = fertig == receive ? "empfangen" : fertig == heartbeat ? "heartbeat"
                        : fertig == wache ? "wache" : "senden";
            if (fertig.IsFaulted)
            {
                var ex = fertig.Exception!.GetBaseException();
                // Die Wache hat den Socket abgeräumt, damit die Empfangsaufgabe
                // stirbt. Deren Ausnahme ist die Folge — gemeldet wird der Grund.
                string? eigener = _abbruchGrund;
                if (!string.IsNullOrEmpty(eigener))
                    ex = new TimeoutException(eigener!);
                Fault?.Invoke("Aufgabe '" + name + "' abgebrochen: " + ex);
                throw ex;
            }
            // netstandard2.0 kennt IsCompletedSuccessfully nicht.
            if (fertig.Status == TaskStatus.RanToCompletion)
                Logger.Warn("Aufgabe '" + name + "' regulaer beendet - Sitzung wird neu aufgebaut");
        }

        /// <summary>
        /// Führt ein <c>exec.submit</c>-Kommando aus — FAIL CLOSED.
        /// </summary>
        /// <remarks>
        /// Ohne Freigabe des Kanals wird NICHTS an die Plattform gereicht; der Auftrag
        /// bekommt ein <c>REJECTED</c> mit Grund zurück. Doppelte Kommandos mit
        /// derselben <c>client_order_id</c> werden abgewiesen, solange einer läuft —
        /// der Server idempotiert zusätzlich, aber ein zweiter Weg zur Order ist einer
        /// zu viel.
        ///
        /// <para><b>Offener Punkt vor der ersten echten Order:</b> NT8-API-Aufrufe aus
        /// dem Empfangsthread sind hier nicht belegt. Vor Freigabe des Kanals muss das
        /// Thread-Verhalten mit dem Sim-Konto gemessen werden (siehe Commit).</para>
        /// </remarks>
        /// <summary>
        /// Verarbeitet ein Serverkommando aus dem Ausführungspfad. Öffentlich, damit
        /// der Selbsttest die Sperren prüfen kann, ohne einen Broker zu kontaktieren —
        /// der Empfangspfad ruft genau diese Methode.
        /// </summary>
        /// <summary>
        /// Import-Anfrage vom Server: (jobId, instrument, von, bis). Der Adapter
        /// entscheidet, was er liefern kann — geantwortet wird mit
        /// <see cref="PublishHistChunk"/> und <see cref="PublishHistDone"/>.
        /// </summary>
        public Action<string, string, DateTime?, DateTime?> OnImportRequest;

        public void HandleExecCommand(ServerMessage msg)
        {
            if (msg == null) return;
            switch (msg.Type)
            {
                case Protocol.ExecSubmit: HandleExecSubmit(msg); break;
                case Protocol.ExecCancel: HandleExecCancel(msg); break;
                case Protocol.ExecModify: HandleExecModify(msg); break;
                case Protocol.HistRequest: HandleHistRequest(msg); break;
            }
        }

        /// <summary>Katalog der Instrumente, die die Plattform liefern KANN (§7).</summary>
        /// <remarks>
        /// Nicht die Abos: die stehen in <c>connector.json</c>. Der Katalog ist die
        /// Antwort auf „welche Symbole sind im Chart ueberhaupt waehlbar" — ohne ihn
        /// kennt QRIL nur die Instrumente, fuer die schon Kerzen liegen.
        /// </remarks>
        public void SetCatalog(IEnumerable<string> instruments)
        {
            var liste = new List<string>();
            if (instruments != null)
            {
                foreach (var i in instruments)
                {
                    if (string.IsNullOrWhiteSpace(i)) continue;
                    var s = i.Trim();
                    if (liste.Count < 5000 && !liste.Contains(s)) liste.Add(s);
                }
            }
            lock (_sync) _katalog = liste;
        }

        private List<string> _katalog = new List<string>();

        /// <summary>Bar-Historie anfordern (Kerzen statt Ticks) — gesetzt vom Add-on.</summary>
        public Action<string, string, DateTime?, DateTime?, string> OnBarImportRequest;

        private void HandleHistRequest(ServerMessage msg)
        {
            string job = msg.Body["job_id"]?.GetValue<string>() ?? "";
            string instrument = msg.Body["instrument"]?.GetValue<string>() ?? "";
            if (string.IsNullOrEmpty(job) || string.IsNullOrEmpty(instrument))
            {
                Logger.Warn("hist.request ohne job_id/instrument verworfen");
                return;
            }
            DateTime? von = ParseZeit(msg.Body["from"]);
            DateTime? bis = ParseZeit(msg.Body["to"]);
            string art = msg.Body["kind"]?.GetValue<string>() ?? "tick";
            string timeframe = msg.Body["timeframe"]?.GetValue<string>() ?? "";
            if (string.Equals(art, "trades", StringComparison.OrdinalIgnoreCase))
            {
                // Kontohistorie (automatisches Journal): eigener Weg, kein
                // Marktdaten-Import. Antwort sind `acct.trade`-Frames.
                HandleTradeHistRequest(msg, job);
                return;
            }
            var barHandler = OnBarImportRequest;
            if (string.Equals(art, "bar", StringComparison.OrdinalIgnoreCase))
            {
                // Kerzen: billig (1.500 Zeilen je Tag statt 10 Mio Ticks). Fehlt der
                // Pfad, wird das BENANNT abgelehnt — ein Rueckfall auf den Tick-Import
                // wuerde Tage fuer etwas brauchen, was in Minuten geht.
                if (barHandler == null)
                {
                    PublishHistDone(job, "FEHLER", "Bar-Import im Adapter nicht verdrahtet");
                    return;
                }
                Logger.Warn("hist.request " + job + " BAR " + instrument + " " + timeframe);
                barHandler(job, instrument, von, bis, timeframe);
                return;
            }
            var handler = OnImportRequest;
            if (handler == null)
            {
                PublishHistDone(job, "FEHLER", "kein Import-Pfad im Adapter");
                return;
            }
            Logger.Warn("hist.request " + job + " " + instrument
                        + " (" + (von?.ToString("yyyy-MM-dd") ?? "offen") + " bis "
                        + (bis?.ToString("yyyy-MM-dd") ?? "offen") + ")");
            handler(job, instrument, von, bis);
        }

        /// <summary>
        /// Kontohistorie schicken: liest die Ausführungen des Kontos und stellt
        /// sie als ``acct.trade`` in die Warteschlange.
        /// </summary>
        /// <remarks>
        /// Der Abschluss (``hist.done``) nennt die Zahl der gelesenen
        /// Ausführungen — nicht die Zahl der gesendeten: der Puffer kann
        /// vollgelaufen sein, und dann ist „gelesen" die ehrlichere Angabe.
        /// Ein Fehler beim Lesen wird als FEHLER gemeldet, nie als leeres
        /// FERTIG.
        /// </remarks>
        private void HandleTradeHistRequest(ServerMessage msg, string job)
        {
            string konto = msg.Body["account_id"]?.GetValue<string>() ?? "";
            DateTime? von = ParseZeit(msg.Body["from"]);
            DateTime? bis = ParseZeit(msg.Body["to"]);
            if (string.IsNullOrEmpty(konto))
            {
                PublishHistDone(job, "FEHLER", "kein Konto in der Anfrage");
                return;
            }
            int anzahl = 0;
            try
            {
                var trades = _host.ReadAccountTrades(konto, von, bis) ?? new AccountTrade[0];
                foreach (AccountTrade t in trades)
                {
                    if (t == null || string.IsNullOrEmpty(t.TradeId)) continue;
                    if (bis.HasValue && t.Time > bis.Value) continue;
                    PublishAccountTrade(t, history: true);
                    anzahl++;
                    // Nicht in einem Rutsch: 400 Frames je Atempause halten den
                    // Live-Pfad frei (der Puffer hat Vorrang für Ticks).
                    if (anzahl % 400 == 0) System.Threading.Thread.Sleep(50);
                }
            }
            catch (Exception ex)
            {
                Logger.Warn("Kontohistorie " + konto + " nicht lesbar: " + ex.Message);
                PublishHistDone(job, "FEHLER", "Kontohistorie nicht lesbar: " + ex.Message);
                return;
            }
            Logger.Warn("Kontohistorie " + job + " " + konto + ": " + anzahl
                        + " Ausführungen gelesen");
            PublishHistDone(job, "FERTIG", "", anzahl);
        }

        private static DateTime? ParseZeit(JsonNode knoten)
        {
            string text = knoten?.GetValue<string>();
            if (string.IsNullOrWhiteSpace(text)) return null;
            DateTime zeit;
            if (DateTime.TryParse(text, null,
                    System.Globalization.DateTimeStyles.AdjustToUniversal, out zeit))
                return zeit;
            return null;
        }

        /// <summary>Ein Block historischer Ticks (max. ein paar Tausend).</summary>
        /// <remarks>
        /// <b>Unquittiert heisst nicht gesendet.</b> Der Block bleibt hier
        /// liegen, bis der Server ihn mit <c>hist.ack</c> quittiert; nach einem
        /// Reconnect gehen alle offenen Bloecke erneut raus. Am 23.10. riss die
        /// Sitzung mitten im Import, der Client zaehlte 5,86 Mio „gesendet\",
        /// der Server hatte 1,23 Mio — 3.481 Bloecke waren still verloren und
        /// der Import wurde als FEHLER gebucht.
        ///
        /// Bei vollem Fenster <b>wartet</b> dieser Aufruf: der Import laeuft auf
        /// einem eigenen Thread, dort ist Warten richtig — der Live-Pfad darf
        /// nicht durch einen volllaufenden Import-Rueckstau sterben.
        /// </remarks>
        public void PublishHistChunk(string jobId, int chunkNo, string instrument, JsonArray records)
        {
            var body = new JsonObject
            {
                ["job_id"] = jobId,
                ["chunk_no"] = chunkNo,
                ["instrument"] = instrument,
                ["records"] = records
            };
            string roh = body.ToJsonString();
            lock (_sync)
            {
                SortedDictionary<int, string> offen;
                if (!_histPending.TryGetValue(jobId, out offen))
                {
                    offen = new SortedDictionary<int, string>();
                    _histPending[jobId] = offen;
                }
                offen[chunkNo] = roh;

                var grenze = DateTime.UtcNow.AddSeconds(90);
                while (offen.Count > HistFenster && DateTime.UtcNow < grenze)
                    Monitor.Wait(_sync, 200);
            }
            EnqueueHistFrame(roh);
        }

        /// <summary>Wie viele Bloecke eines Auftrags noch unquittiert sind.</summary>
        public int HistOffen(string jobId)
        {
            lock (_sync)
            {
                SortedDictionary<int, string> offen;
                return _histPending.TryGetValue(jobId, out offen) ? offen.Count : 0;
            }
        }

        /// <summary>Selbsttest: Quittung ohne laufende Sitzung einspeisen.</summary>
        public void HistQuittungFuerTest(string jobId, int chunkNo)
        {
            HistQuittung(new ServerMessage(Protocol.HistAck, new JsonObject
            {
                ["job_id"] = jobId,
                ["chunk_no"] = chunkNo
            }));
        }

        /// <summary>Selbsttest: „diese Bloecke fehlen\" wie aus <c>hist.done</c>.</summary>
        public void HistFehlendeFuerTest(string jobId, IEnumerable<int> nummern)
        {
            var arr = new JsonArray();
            foreach (int n in nummern) arr.Add(n);
            HistQuittung(new ServerMessage(Protocol.HistAck, new JsonObject
            {
                ["job_id"] = jobId,
                ["fehlend"] = arr
            }));
        }

        /// <summary>Lebenszeichen eines Imports (der Waechter misst Arbeit, nicht Ticks).</summary>
        public void PublishHistProgress(string jobId, string detail)
        {
            Enqueue(Protocol.HistProgress, new JsonObject
            {
                ["job_id"] = jobId,
                ["detail"] = detail ?? ""
            });
        }

        private void EnqueueHistFrame(string bodyJson)
        {
            var body = JsonNode.Parse(bodyJson) as JsonObject ?? new JsonObject();
            Enqueue(Protocol.HistChunk, body);
        }

        /// <summary>Offene Bloecke erneut einreihen — nach Reconnect oder auf Serveranforderung.</summary>
        private void HistErneutSenden(string jobId, ICollection<int> nurDiese = null)
        {
            List<KeyValuePair<int, string>> kopie;
            lock (_sync)
            {
                SortedDictionary<int, string> offen;
                if (!_histPending.TryGetValue(jobId, out offen) || offen.Count == 0) return;
                kopie = new List<KeyValuePair<int, string>>();
                foreach (var paar in offen)
                    if (nurDiese == null || nurDiese.Contains(paar.Key))
                        kopie.Add(paar);
            }
            foreach (var paar in kopie) EnqueueHistFrame(paar.Value);
        }

        /// <summary>
        /// Quittung fuer die dauerhafte Ablage je Strom (M7b). Der Server sendet
        /// ``live.ack`` mit der hoechsten dauerhaft abgelegten Sequenz je
        /// ``typ|instrument`` — der Core las sie bisher nicht, also gab es im
        /// Add-on keinen Zaehler fuer „bestaetigt" (§1).
        /// </summary>
        private void LiveQuittung(ServerMessage msg)
        {
            if (!(msg.Body["acknowledged"] is JsonArray liste)) return;
            foreach (var eintrag in liste)
            {
                if (eintrag == null) continue;
                try
                {
                    string strom = eintrag["strom"]?.GetValue<string>() ?? "";
                    long seq = eintrag["seq"]?.GetValue<long>() ?? 0;
                    if (!string.IsNullOrEmpty(strom) && seq > 0)
                        _integrity.Bestaetigt(strom, seq);
                }
                catch { /* eine Quittung darf den Empfang nie stoeren */ }
            }
        }

        private void HistQuittung(ServerMessage msg)
        {
            string job = msg.Body["job_id"]?.GetValue<string>() ?? "";
            int no = msg.Body["chunk_no"]?.GetValue<int>() ?? 0;
            // Auch eine Import-Quittung ist ein Nachweis dauerhafter Ablage (§1).
            if (!string.IsNullOrEmpty(job) && no > 0)
                _integrity.Bestaetigt(Protocol.HistChunk + "|" + job, no);
            if (!string.IsNullOrEmpty(job) && no > 0)
            {
                lock (_sync)
                {
                    SortedDictionary<int, string> offen;
                    if (_histPending.TryGetValue(job, out offen))
                    {
                        offen.Remove(no);
                        if (offen.Count == 0) _histPending.Remove(job);
                    }
                    Monitor.PulseAll(_sync);
                }
            }
            // Der Server nennt beim Abschluss die fehlenden Nummern — dann
            // genau diese erneut schicken, nicht den ganzen Auftrag.
            if (msg.Body["fehlend"] is JsonArray fehlend)
            {
                var nummern = new List<int>();
                foreach (var n in fehlend)
                {
                    try { if (n != null) nummern.Add(n.GetValue<int>()); } catch { }
                }
                if (nummern.Count > 0)
                {
                    Logger.Warn("Import " + job + ": " + nummern.Count
                                + " Bloecke fehlen laut Server — werden erneut gesendet");
                    HistErneutSenden(job, nummern);
                }
            }
        }

        /// <summary>Abschluss eines Imports — Zustand ist Pflicht, damit der Server bucht.</summary>
        /// <remarks>
        /// <c>chunks_total</c> ist die Gegenprobe: der Server vergleicht sie mit
        /// den gebuchten Bloecken und nennt fehlende Nummern zurueck, statt
        /// einen lueckenhaften Lauf als FERTIG zu buchen.
        /// </remarks>
        public void PublishHistDone(string jobId, string state, string error = "", int chunksTotal = 0)
        {
            var body = new JsonObject
            {
                ["job_id"] = jobId,
                ["state"] = state,
                ["error"] = error ?? "",
                ["chunks_total"] = chunksTotal,
                // ``rows`` ist die Zahl für die Kontohistorie (kein Chunk-Weg);
                // der Server liest sie bei ``trd_``-Aufträgen.
                ["rows"] = chunksTotal
            };
            Enqueue(Protocol.HistDone, body);
        }

        private void HandleExecSubmit(ServerMessage msg)
        {
            string cid = msg.Body["client_order_id"]?.GetValue<string>() ?? "";
            if (string.IsNullOrEmpty(cid))
            {
                Logger.Warn("exec.submit ohne client_order_id verworfen");
                return;
            }

            bool erlaubt;
            lock (_sync) erlaubt = _execEnabled;
            if (!erlaubt)
            {
                PublishOrderState(cid, "REJECTED", null, error: "exec_disabled");
                Logger.Warn("exec.submit " + cid + " abgewiesen: Kanal nicht freigegeben");
                return;
            }

            bool laeuft;
            lock (_sync)
            {
                laeuft = _inFlight.Contains(cid);
                if (!laeuft) _inFlight.Add(cid);
            }
            if (laeuft)
            {
                PublishOrderState(cid, "REJECTED", null, error: "duplicate_submit");
                Logger.Warn("exec.submit " + cid + " doppelt empfangen - abgewiesen");
                return;
            }

            string plattformId, fehler;
            bool ok;
            try
            {
                ok = _host.SubmitOrder(msg.Body, out plattformId, out fehler);
            }
            catch (Exception ex)
            {
                ok = false; plattformId = string.Empty;
                fehler = ex.GetType().Name + ": " + ex.Message;
            }

            if (ok)
            {
                PublishOrderState(cid, "SUBMITTING", "REQUESTED", venueOrderId: plattformId);
                Logger.Warn("exec.submit " + cid + " an die Plattform uebergeben (" + plattformId + ")");
            }
            else
            {
                PublishOrderState(cid, "REJECTED", null, error: fehler);
                Logger.Warn("exec.submit " + cid + " NICHT uebergeben: " + fehler);
                lock (_sync) _inFlight.Remove(cid);
            }
        }

        private void HandleExecCancel(ServerMessage msg)
        {
            string cid = msg.Body["client_order_id"]?.GetValue<string>() ?? "";
            if (string.IsNullOrEmpty(cid)) return;
            bool erlaubt;
            lock (_sync) erlaubt = _execEnabled;
            if (!erlaubt)
            {
                Logger.Warn("exec.cancel " + cid + " abgewiesen: Kanal nicht freigegeben");
                return;
            }
            string fehler;
            bool ok;
            try { ok = _host.CancelOrder(cid, out fehler); }
            catch (Exception ex) { ok = false; fehler = ex.GetType().Name + ": " + ex.Message; }
            if (!ok)
                Logger.Warn("exec.cancel " + cid + " nicht ausgefuehrt: " + fehler);
        }

        private void HandleExecModify(ServerMessage msg)
        {
            string cid = msg.Body["client_order_id"]?.GetValue<string>() ?? "";
            if (string.IsNullOrEmpty(cid)) return;
            bool erlaubt;
            lock (_sync) erlaubt = _execEnabled;
            if (!erlaubt)
            {
                // Fail closed: ohne Freigabe wird NICHTS an die Plattform gegeben.
                PublishOrderState(cid, "REJECTED", null, error: "exec_disabled");
                Logger.Warn("exec.modify " + cid + " abgewiesen: Kanal nicht freigegeben");
                return;
            }
            string price = msg.Body["price"]?.GetValue<string>();
            string stop = msg.Body["stop"]?.GetValue<string>();
            string qty = msg.Body["qty"]?.GetValue<string>();
            string fehler;
            bool ok;
            try { ok = _host.ChangeOrder(cid, price, stop, qty, out fehler); }
            catch (Exception ex) { ok = false; fehler = ex.GetType().Name + ": " + ex.Message; }
            if (!ok)
            {
                PublishOrderState(cid, "REJECTED", null, error: "modify: " + fehler);
                Logger.Warn("exec.modify " + cid + " nicht ausgefuehrt: " + fehler);
            }
        }

        private async Task HandleServerMessageAsync(ClientWebSocket ws, ServerMessage msg,
                                                   TaskCompletionSource<bool> helloAck,
                                                   CancellationToken ct)
        {
            switch (msg.Type)
            {
                case Protocol.HelloAck:
                    {
                        bool exec = false;
                        if (msg.Body["channels"] is JsonObject ch)
                            exec = ch["exec"]?.GetValue<bool>() ?? false;
                        lock (_sync) _execEnabled = exec;

                        // Feuer-und-vergessen: wuerde der Empfangsloop hier auf die
                        // Sendesperre warten (waehrend der Nachlauf sendet), blieben
                        // Pings unbeantwortet und der Server schloesse die Sitzung.
                        List<string> katalog;
                        lock (_sync) katalog = new List<string>(_katalog);
                        var helloBody = new JsonObject
                        {
                            ["connector_version"] = _opt.ConnectorVersion,
                            ["nt_version"] = _host.HostVersion,
                            ["platform"] = _host.Platform,
                            ["accounts"] = AccountsJson(),
                            //: Was dieser Client KANN — nicht was er tun soll. Der
                            //: Server lehnt Orderarten ab, deren Faehigkeit hier
                            //: fehlt (z. B. Brackets), statt sie still zu senden.
                            //: Ohne diese Liste kennt der Server nur den Stand vom
                            //: Tag der Paarung.
                            //: 'bars' = dieser Client kann Kerzen-Historie liefern
                            //: (Bar-Import). Der Server sendet sonst keinen Bar-Auftrag
                            //: und nennt den Grund — statt ihn als Tick-Auftrag laufen
                            //: zu lassen und Tage fuer Minuten zu brauchen.
                            ["features"] = new JsonArray("bracket", "bars"),
                            ["exec_enabled"] = exec,
                            // §1: Der Uebertragungsnachweis gehoert in den Handshake.
                            // Ein Server, der ihn nicht kennt, ignoriert das Feld —
                            // aber niemand kann spaeter behaupten, er sei nie
                            // gemeldet worden.
                            ["integrity"] = _integrity.ToJson()
                        };
                        // Katalog nur senden, wenn es einen gibt: ein leeres Feld
                        // wuerde eine leere Liste behaupten statt „nicht gemeldet".
                        if (katalog.Count > 0)
                        {
                            var ka = new JsonArray();
                            foreach (var k in katalog) ka.Add(k);
                            helloBody["instruments"] = ka;
                        }
                        string helloJson = new Frame(Protocol.Hello, helloBody,
                            deviceId: _opt.DeviceId).ToJson();
                        _ = Task.Run(() => SendTextAsync(ws, helloJson, ct));

                        // Abonnements wieder aufbauen (nach einem Reconnect zwingend).
                        var wieder = new List<string>();
                        lock (_sync) wieder.AddRange(_subscriptions);
                        foreach (string inst in wieder) _host.Subscribe(inst);

                        SetStatus(ConnectorStatus.Connected,
                                  exec ? "Kanal offen, Execution freigegeben"
                                       : "Kanal offen, Execution gesperrt");
                        // OFFENE IMPORT-BLOECKE NACHZIEHEN. Eine gerissene
                        // Sitzung hat den Puffer-Rest verworfen; ohne diesen
                        // Schritt fehlt der Teil des Imports still, der im
                        // Moment des Abbruchs unterwegs war.
                        var jobs = new List<string>();
                        lock (_sync) jobs.AddRange(_histPending.Keys);
                        foreach (string job in jobs)
                        {
                            int offen = HistOffen(job);
                            if (offen > 0)
                            {
                                Logger.Warn("Import " + job + ": " + offen
                                            + " Bloecke nach Reconnect erneut senden");
                                HistErneutSenden(job);
                            }
                        }
                        helloAck.TrySetResult(true);
                        break;
                    }
                case Protocol.LiveAck:
                    LiveQuittung(msg);
                    break;
                case Protocol.HistAck:
                    HistQuittung(msg);
                    break;
                case Protocol.Subscribe:
                    foreach (string inst in msg.Strings("instrument_ids"))
                    {
                        lock (_sync) _subscriptions.Add(inst);
                        _host.Subscribe(inst);
                    }
                    break;
                case Protocol.Unsubscribe:
                    foreach (string inst in msg.Strings("instrument_ids"))
                    {
                        lock (_sync) _subscriptions.Remove(inst);
                        _host.Unsubscribe(inst);
                    }
                    break;
                case Protocol.Error:
                    {
                        string code = msg.Body["code"]?.GetValue<string>() ?? "?";
                        string text = msg.Body["message"]?.GetValue<string>() ?? "";
                        Fault?.Invoke($"{code}: {text}");
                        if (code == "exec_disabled") lock (_sync) _execEnabled = false;
                        break;
                    }
                case Protocol.ExecSubmit:
                case Protocol.ExecCancel:
                case Protocol.ExecModify:
                case Protocol.HistRequest:
                    // JEDER Befehl an das Geraet muss hier stehen, nicht nur im
                    // inneren switch von HandleExecCommand: sonst faellt der Frame
                    // in "default" und wird STILL verworfen. Genau das passierte
                    // zweimal — mit hist.request (23.10., Auftrag blieb auf
                    // GESENDET) und mit exec.modify (Aenderung "zugestellt", im
                    // Client nie angekommen, kein Log, kein Zustand zurueck).
                    HandleExecCommand(msg);
                    break;
                case Protocol.Heartbeat:
                    break;
                default:
                    ServerCommand?.Invoke(msg);
                    break;
            }
        }

        private JsonArray AccountsJson()
        {
            var arr = new JsonArray();
            foreach (string k in _host.Accounts) arr.Add(k);
            return arr;
        }

        /// <summary>Die Instrumente, die der Adapter liefern kann (Stamm-Symbole).</summary>
        private JsonArray InstrumentsJson()
        {
            var arr = new JsonArray();
            try
            {
                foreach (string s in _host.AvailableInstruments)
                    if (!string.IsNullOrWhiteSpace(s)) arr.Add(s);
            }
            catch (Exception ex) { Logger.Warn("Instrumentenliste nicht lesbar: " + ex.Message); }
            return arr;
        }

        /// <summary>Zeitstempel eines gepufferten Frames (Top-Level „ts", RFC3339).</summary>
        /// <remarks>
        /// Nur für die Altersprüfung beim Verbindungsaufbau: ein Frame ohne lesbaren
        /// Zeitstempel gilt als frisch — lieber einmal unnötig senden als eine
        /// Orderbestätigung wegwerfen.
        /// </remarks>
        private static DateTime? FrameZeit(string json)
        {
            try
            {
                using (var doc = JsonDocument.Parse(json))
                {
                    JsonElement ts;
                    if (doc.RootElement.TryGetProperty("ts", out ts) && ts.ValueKind == JsonValueKind.String
                        && DateTime.TryParse(ts.GetString(), CultureInfo.InvariantCulture,
                                             DateTimeStyles.AdjustToUniversal | DateTimeStyles.AssumeUniversal,
                                             out DateTime wert))
                        return wert;
                }
            }
            catch { /* unlesbar: als frisch behandeln */ }
            return null;
        }

        /// <summary>
        /// Darf dieser Frame beim Verbindungsaufbau als „zu alt" wegfallen?
        /// </summary>
        /// <remarks>
        /// Nur Marktdaten-Einzelereignisse: ein Tick und ein Quote sind
        /// Momentaufnahmen, ein 30 s alter Wert hat im Chart keinen Platz und der
        /// Server hat ihn (Nachlieferungsgrenze 180 s) ohnehin verworfen. Alles
        /// andere — md.bar, exec.fill, exec.order_state, acct.*, hist.* — ist ein
        /// Ereignis, das nur einmal existiert; ein Fill, der im Puffer verfaellt,
        /// fehlt dauerhaft im Ledger.
        /// </remarks>
        private static bool VerwerfbarerTick(string frameText)
        {
            if (string.IsNullOrEmpty(frameText)) return false;
            return frameText.IndexOf("\"md.tick\"", StringComparison.Ordinal) >= 0
                || frameText.IndexOf("\"md.quote\"", StringComparison.Ordinal) >= 0;
        }

        private async Task DrainLoopAsync(ClientWebSocket ws, CancellationToken ct)
        {
            // Ein einmal entstandener Rückstand wird von selbst nicht kleiner:
            // Produktion und Abfluss laufen im eingeschwungenen Betrieb gleich
            // schnell. Gemessen 22.10. abends: 81 s hinter der Uhr (enges Band =
            // kein Netz), Puffer dauerhaft am Anschlag, 12 Frames/s verworfen,
            // von vier Instrumenten kam nur ES durch. Ein 30 s alter Tick ist im
            // Chart wertlos — ihn zu senden kostet nur Bandbreite und Spreizung.
            try
            {
                // Nur Marktdaten-Ticks sind verzichtbar (der Chart zeigt 30 s alte
                // Ticks ohnehin nicht mehr). Balken, Fills und Kontomeldungen
                // bleiben: sie existieren genau einmal. Gemessen 04.11.: 769 935
                // Verwuerfe, davon 0 Quotes — also ausschliesslich Frames, die der
                // Server nicht nachbestellen kann.
                int alt = _spool.SkipStale(FrameZeit, DateTime.UtcNow - TimeSpan.FromSeconds(30),
                                           verwerfbar: VerwerfbarerTick);
                _integrity.VerworfenVeraltet(alt);
                if (alt > 0)
                    Logger.Warn("Puffer: " + alt + " veraltete Frames (>30 s) beim Verbindungsaufbau "
                                + "uebersprungen, " + _spool.Pending + " verbleiben");
            }
            catch (Exception ex)
            {
                Logger.Warn("Puffer-Kuerzung: " + ex.GetType().Name + ": " + ex.Message);
            }

            while (!ct.IsCancellationRequested)
            {
                // Sichtbarkeit statt Blindflug: alle 10 s Puffer, Zustand und
                // Abflussrate. Ohne diese Zeile ist „Rückstand" nur eine Zahl im
                // Server und man rät am Client (genau das ist am 22.10. passiert).
                if ((DateTime.UtcNow - _letzteMeldung).TotalSeconds >= 10)
                {
                    _letzteMeldung = DateTime.UtcNow;
                    long sent;
                    lock (_sync) sent = _sent;
                    long rate = sent - _letzterStand;
                    _letzterStand = sent;
                    Logger.Warn("Puffer: " + _spool.Pending + " offen | gesendet " + sent
                                + " (" + rate + "/10s) | verworfen " + _spool.Dropped
                                + " (davon Quotes " + _spool.DroppedQuotes
                                + ", Kurs " + _spool.DroppedKurs + ")");
                    // MESSWERTE AN DEN SERVER (Auftrag §5.5): dieselben Zahlen, die
                    // hier im Log stehen, gehen als Status-Frame raus — sonst ist
                    // die Abnahme nur mit Log-Graben auf dem Kundendesktop moeglich.
                    await MeldeTelemetrie(ws, ct, rate).ConfigureAwait(false);
                }
                // HEARTBEAT ZWISCHEN DEN BUENDELN: der Takt hat ihn nur angemeldet.
                // So wartet kein Lebenszeichen mehr hinter einem vollen Puffer.
                if (_heartbeatFaellig)
                {
                    _heartbeatFaellig = false;
                    try
                    {
                        // Der Body MUSS je Frame neu entstehen: ein JsonObject kann nur
                        // einen Parent haben ("The node already has a parent").
                        var hb = new Frame(Protocol.Heartbeat,
                                           new JsonObject
                                           {
                                               ["rate_s"] = _opt.HeartbeatSeconds,
                                               // Der Nachweis gehoert in JEDES Lebenszeichen:
                                               // faellt der Kanal danach weg, ist dieser
                                               // Stand der letzte belegte (§1).
                                               ["integrity"] = _integrity.ToJson()
                                           },
                                           deviceId: _opt.DeviceId).ToJson();
                        await SendTextAsync(ws, hb, ct).ConfigureAwait(false);
                    }
                    catch (Exception ex)
                    {
                        // FRÜHER: stilles return. Im Protokoll stand dann nichts, und
                        // „die Verbindung ist weg" hatte keinen Urheber (29.10.2026).
                        Logger.Warn("Sender endet: Heartbeat nicht sendbar ("
                                    + ex.GetType().Name + ": " + ex.Message + ")");
                        return;
                    }
                }
                // Lesen ohne Verbrauchen: erst wenn ALLE Frames dieses Blocks
                // gesendet sind, wird der Lesestand verschoben. Bricht der Kanal
                // mitten im Block ab, bleiben die unsent Frames im Puffer und
                // gehen beim naechsten Verbindungsaufbau erneut raus (at-least-once).
                // 200 statt 500 je Schub: zwischen zwei Schueben bekommt der Socket
                // Luft fuer Steuerframes (Pong). Ein 2000-Frame-Schub verdraengte sie
                // und der Server schloss mit "keepalive ping timeout" (gemessen).
                const int schub = 200;
                List<string> fahne = _spool.Read(schub, out long endOffset);
                if (fahne.Count == 0)
                {
                    // 25 statt 200 ms: die Schreibpfade wecken die Schleife nicht, sie
                    // pollt. Mit 200 ms Schlaf nach jedem leeren Leseversuch kam der
                    // Sender auf ~52 Frames/s, waehrend der Handler 130-176 lieferte
                    // (gemessen 22.10.) — der Rueckstand wuchs auf 227 s. Bei 25 ms
                    // sind es bis zu 40 Schuebe/s; die Bueschel-Ruhe kostet nichts,
                    // weil ein leerer Leseversuch nur einen Datei-Read ohne Inhalt ist.
                    lock (_sync) Monitor.Wait(_sync, 25);
                    continue;
                }
                // GEBAENDELT senden: mehrere Frames in EINER WebSocket-Nachricht,
                // durch \n getrennt. Grund (gemessen 22.10.): einzeln gesendet schaffte
                // der Kanal 21 Frames/s bei 105 produzierten — 47 ms je Nachricht, das
                // klassische Nagle/Delayed-ACK-Muster. Der Rueckstand wuchs dadurch auf
                // 140 s, obwohl NT8 live lieferte. Ein Frame allein bleibt ein Frame
                // ohne \n, der Server liest beides.
                bool alleGesendet = true;
                for (int i = 0; i < fahne.Count; i += _buendel)
                {
                    if (ws.State != WebSocketState.Open)
                    {
                        Logger.Warn("Sender endet: Socket nicht offen (" + ws.State + ") nach "
                                    + _sent + " gesendeten Frames");
                        alleGesendet = false;
                        break;
                    }
                    int bis = Math.Min(i + _buendel, fahne.Count);
                    var sb = new StringBuilder();
                    for (int k = i; k < bis; k++)
                    {
                        if (k > i) sb.Append('\n');
                        sb.Append(fahne[k]);
                    }
                    try
                    {
                        await SendTextAsync(ws, sb.ToString(), ct).ConfigureAwait(false);
                        lock (_sync) _sent += (bis - i);
                        for (int q = i; q < bis; q++) _integrity.GesendetAusJson(fahne[q]);
                    }
                    catch (Exception ex)
                    {
                        Logger.Warn("Sender endet beim Buendel (" + (bis - i) + " Frames, "
                                    + _spool.Pending + " offen): " + ex.GetType().Name
                                    + ": " + ex.Message);
                        alleGesendet = false;
                        break;
                    }
                }
                if (alleGesendet)
                {
                    _spool.Commit(endOffset, fahne.Count);
                    // Segmentwechsel statt Kopie (30.10.2026): die Verdichtung war
                    // mit 190–287 ms der längste Stall im Prüfstand, weil sie die
                    // halbe Datei kopierte. Ein File.Move kostet kein Byte.
                    if (_spool.UmdrehenFaellig()) _spool.Umdrehen();
                    // Nur beim Nachlauf (voller Schub) kurz atmen — im Livebetrieb
                    // ist der Puffer selten voll, dann kostet es keine Latenz.
                    if (fahne.Count == schub) await Task.Delay(5, ct).ConfigureAwait(false);
                }
                else
                {
                    Logger.Warn("Sender endet: Schub nicht vollstaendig gesendet, "
                                + _spool.Pending + " Frames bleiben im Puffer");
                    return;                        // Sitzung ist ohnehin hin
                }
            }
        }

        /// <summary>
        /// Harte Obergrenze je Frame. Der Server bricht bei 16 MiB mit 1009 ab;
        /// wir bleiben weit darunter, damit ein einzelner Frame weder den
        /// Sendepfad noch die Gegenseite blockiert.
        /// </summary>
        public const int MaxFrameBytes = 6 * 1024 * 1024;

        /// <summary>
        /// Harte Grenze für EINEN Sendevorgang. Ist der Socket so blockiert, dass
        /// ein Bündel nicht binnen dieser Zeit rausgeht, ist die Sitzung tot —
        /// auch wenn sie formal noch offen ist.
        /// </summary>
        /// <remarks>
        /// Gemessen 29.10.2026 am Zielsystem und 30.10.2026 im Prüfstand: bei
        /// langsamem Gegenpart blockierte <c>SendAsync</c> unbegrenzt. In dieser
        /// Zeit ging NICHTS mehr raus — kein Tick, keine Telemetrie, **kein
        /// Heartbeat**. Im Protokoll stand danach minutenlang nichts, die
        /// Verbindung war irgendwann DISCONNECTED, und niemand konnte sagen, wer
        /// sie beendet hat. Mit dieser Grenze endet die Sitzung nach 15 s mit
        /// benanntem Grund, und der Neuanlauf kürzt den Puffer auf frische Frames.
        /// </remarks>
        public static readonly TimeSpan SendeGrenze = TimeSpan.FromSeconds(15);

        /// <summary>Frames, die die Grenze rissen und deshalb NICHT gesendet wurden.</summary>
        public long TooBig { get { return _zuGrossFrames; } }
        private long _zuGrossFrames;
        private long _zuGrossBytes;

        private async Task SendTextAsync(ClientWebSocket ws, string json, CancellationToken ct)
        {
            byte[] bytes = Encoding.UTF8.GetBytes(json);

            // Am 24.10.2026 live: ein 19-MB-Frame, der Server schloss mit 1009
            // („Message Too Big"), der Client reconnectete im Sekundentakt und
            // sendete denselben Frame erneut — eine Endlosschleife, in der 1,4
            // Mio Frames verworfen wurden. Ein zu grosser Frame wird deshalb
            // NICHT gesendet: er wird gezaehlt und mit Typ benannt, damit die
            // Ursache im Log steht statt in einer Reconnect-Kaskade.
            if (bytes.Length > MaxFrameBytes)
            {
                _zuGrossFrames++;
                _zuGrossBytes += bytes.Length;
                Logger.Warn("Frame zu gross (" + bytes.Length + " B, Grenze " + MaxFrameBytes
                            + " B) — NICHT gesendet, Typ=" + GrobTyp(json));
                return;
            }

            await _sendLock.WaitAsync(ct).ConfigureAwait(false);
            try
            {
                // Der Socket kann blockieren, ohne dass er geschlossen ist (der
                // Gegenpart liest langsam). Ohne Grenze steht der Sender dann für
                // immer — und mit ihm Heartbeat und Telemetrie.
                using (var grenze = CancellationTokenSource.CreateLinkedTokenSource(ct))
                {
                    grenze.CancelAfter(SendeGrenze);
                    try
                    {
                        await ws.SendAsync(new ArraySegment<byte>(bytes), WebSocketMessageType.Text,
                                           true, grenze.Token).ConfigureAwait(false);
                        Volatile.Write(ref _letzteGesendetTicks, DateTime.UtcNow.Ticks);
                    }
                    catch (OperationCanceledException) when (!ct.IsCancellationRequested)
                    {
                        Logger.Warn("Sende-Weg blockiert seit " + SendeGrenze.TotalSeconds
                                    + " s (" + bytes.Length + " B) — Sitzung wird verworfen, "
                                    + "Puffer bleibt, Neuanlauf kuerzt auf frische Frames");
                        throw new WebSocketException(
                            "SendAsync blockiert > " + SendeGrenze.TotalSeconds + " s");
                    }
                }
            }
            finally
            {
                _sendLock.Release();
            }
        }

        /// <summary>
        /// Meldet Pufferstand, Abfluss, Verwurf und Verzug als Status-Frame.
        /// </summary>
        /// <remarks>
        /// Der Auftrag verlangt die Werte „ohne Log-Graben" (§5.5). Sie gehen
        /// deshalb ueber denselben Kanal wie der Rest — ein eigener Messweg
        /// waere ein zweiter Sendepfad, den niemand prueft. Fehler hier sind
        /// folgenlos: die Messung darf die Sitzung nicht reissen.
        /// </remarks>
        private async Task MeldeTelemetrie(ClientWebSocket ws, CancellationToken ct, long rate)
        {
            try
            {
                double p95 = 0, max = 0;
                try
                {
                    var v = VersatzAbfrage?.Invoke();
                    if (v.HasValue) { p95 = v.Value.p95; max = v.Value.max; }
                }
                catch { /* Messung ist Beiwerk */ }

                var body = new JsonObject
                {
                    ["state"] = Status.ToString().ToUpperInvariant(),
                    ["reason"] = "Frames laufen",
                    ["spool_offen"] = _spool.Pending,
                    ["gesendet_10s"] = rate,
                    ["gesendet_gesamt"] = Sent,
                    ["verworfen"] = _spool.Dropped,
                    ["verworfen_quotes"] = _spool.DroppedQuotes,
                    ["verworfen_kurs"] = _spool.DroppedKurs,
                    ["tick_versatz_p95_s"] = Math.Round(p95, 1),
                    ["tick_versatz_max_s"] = Math.Round(max, 1),
                };
                var f = new Frame(Protocol.Status, body, deviceId: _opt.DeviceId).ToJson();
                await SendTextAsync(ws, f, ct).ConfigureAwait(false);
            }
            catch (OperationCanceledException) { }
            catch { /* Telemetrie ist Beiwerk, nie ein Grund fuer einen Abbruch */ }
        }

        /// <summary>Frame-Typ aus dem rohen JSON — nur für Logzeilen, nie für Logik.</summary>
        private static string GrobTyp(string json)
        {
            try
            {
                int i = json.IndexOf("\"type\"", StringComparison.Ordinal);
                if (i < 0) return "?";
                int a = json.IndexOf('"', json.IndexOf(':', i) + 1);
                int b = a < 0 ? -1 : json.IndexOf('"', a + 1);
                return (a < 0 || b < 0) ? "?" : json.Substring(a + 1, b - a - 1);
            }
            catch { return "?"; }
        }

        private static JsonArray Levels(IEnumerable<(decimal price, decimal size)> levels)
        {
            var arr = new JsonArray();
            foreach (var (price, size) in levels)
                arr.Add(new JsonArray(Protocol.Dec(price), Protocol.Dec(size)));
            return arr;
        }
    }
}