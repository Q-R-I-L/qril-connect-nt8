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
    /// <summary>Connection state as seen by the connector (mirror of the server side).</summary>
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
    /// An execution (fill) of an account as the platform records it.
    /// </summary>
    /// <remarks>
    /// Deliberately its own type and not a tuple: the fields are used in three
    /// places (history, live fill, protocol), and a swapped pair of quantity and
    /// price stands out here while reading, not in the journal.
    /// </remarks>
    public sealed class AccountTrade
    {
        /// <summary>Identifier of the execution in the platform — the de-duplicator.</summary>
        public string TradeId { get; set; } = "";
        public string AccountId { get; set; } = "";
        /// <summary>Instrument in QRIL notation (<c>Globex:MNQ 12-26</c>).</summary>
        public string InstrumentId { get; set; } = "";
        /// <summary><c>BUY</c> or <c>SELL</c>.</summary>
        public string Side { get; set; } = "";
        public decimal Quantity { get; set; }
        public decimal Price { get; set; }
        public DateTime Time { get; set; }
        public decimal? Commission { get; set; }
    }

    /// <summary>
    /// The seam to the trading platform. **All platform-specific code
    /// sits behind this interface** — everything else in this library is
    /// NinjaTrader-free and therefore compilable and testable on Linux.
    /// </summary>
    public interface IHostAdapter
    {
        /// <summary>Name of the platform for pairing (e.g. "ninjatrader").</summary>
        string Platform { get; }

        /// <summary>Version of the platform as it should appear in monitoring.</summary>
        string HostVersion { get; }

        /// <summary>Available accounts at connection setup (discovery, §2.3B).</summary>
        IEnumerable<string> Accounts { get; }

        /// <summary>
        /// Root symbols that the platform CAN deliver — the catalog for
        /// instrument selection. Without this list the server only knows the
        /// instruments for which candles already exist; every other one
        /// would not be selectable in the chart although the add-on can deliver it.
        /// </summary>
        IEnumerable<string> AvailableInstruments { get; }

        /// <summary>
        /// Executions of an account — the foundation of the automatic journal.
        /// </summary>
        /// <remarks>
        /// This reads the PLATFORM's account history (in NT8, the
        /// account's executions), not just what went through QRIL. That is exactly
        /// what makes the connector a journal: manual orders that the trader
        /// clicks directly in the terminal arrive as well. Executions older than
        /// <paramref name="from"/> stay out; <c>null</c> means "what the
        /// platform provides".
        /// </remarks>
        IEnumerable<AccountTrade> ReadAccountTrades(string accountId, DateTime? from, DateTime? to);

        /// <summary>Subscribes to an instrument on the broker data feed.</summary>
        void Subscribe(string instrumentId);

        /// <summary>Ends a subscription.</summary>
        void Unsubscribe(string instrumentId);

        /// <summary>
        /// Hands an order intent to the platform. The return value is the
        /// PLATFORM's confirmation (not the broker's) — "handed over" does
        /// not mean "accepted" (see ARCHITECTURE.md).
        /// </summary>
        bool SubmitOrder(JsonObject intent, out string platformOrderId, out string error);

        /// <summary>
        /// Cancels an order identified by <c>client_order_id</c>.
        /// A return of <c>false</c> means: cannot be cancelled (unknown, already ended,
        /// or the platform rejected it) — the reason is in <paramref name="error"/>.
        /// </summary>
        bool CancelOrder(string clientOrderId, out string error);

        /// <summary>
        /// Changes price/quantity of an open order. Optional: not every platform
        /// can do this — then <c>false</c> with a named reason, never a silent success.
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
        /// Send bid/ask frames to the server (default: yes).
        /// </summary>
        /// <remarks>
        /// **Finding 03.11.2026 (chart latency).** NT8 delivers roughly two thirds
        /// quotes per tick. They have no reader in QRIL
        /// (``read_raw_ticks`` reads exclusively ``side='last'``), but they fill
        /// the buffer: with 20 000 frames and ~260 sent frames/s
        /// the backlog stayed constant at **~77 s** — the chart showed the
        /// state from a minute ago. With ``"quotes": 0`` in
        /// ``connector.json`` the supply drops below the send capacity, the
        /// buffer stays empty and the tick goes out immediately.
        /// </remarks>
        public bool QuotesSenden { get; set; } = true;
    }

    /// <summary>
    /// The connection machine: holds the channel, buffers frames durably, and
    /// sends them in the order in which they were created.
    /// </summary>
    /// <remarks>
    /// <para><b>One send path.</b> Everything that goes out passes through the
    /// <see cref="FrameSpool"/>. Thus there are no two competing
    /// writers (live tick vs. order confirmation) and no frame that existed
    /// only in memory when a connection dropped.</para>
    /// <para><b>Reconnect.</b> The channel is established by the connector (never
    /// inbound), with exponential backoff and jitter. After setup,
    /// existing subscriptions are registered again — the server does not remember
    /// subscriptions beyond a session (see ARCHITECTURE.md).</para>
    /// <para><b>Execution can be locked locally.</b> Without <c>exec</c> permission in
    /// <c>hello_ack</c>, <see cref="SubmitOrder"/> is rejected BEFORE anything
    /// goes on the wire. A disabled order path must not depend
    /// on the server rejecting the frame.</para>
    /// </remarks>
    public sealed class ConnectorClient : IDisposable
    {
        private readonly ConnectorOptions _opt;
        private readonly IHostAdapter _host;
        private readonly FrameSpool _spool;
        /// <summary>Transfer evidence per event type and instrument (supplementary §1).</summary>
        private readonly Integritaet _integrity = new Integritaet();
        private readonly SequenceSource _seq = new SequenceSource();
        private readonly CancellationTokenSource _cts = new CancellationTokenSource();
        private readonly object _sync = new object();
        //: Unacknowledged import blocks per job: chunk_no → frame body (JSON).
        //: They remain until the server acknowledges them and go out again
        //: after a reconnect (the server skips known chunk_no).
        private readonly Dictionary<string, SortedDictionary<int, string>> _histPending =
            new Dictionary<string, SortedDictionary<int, string>>();
        //: Backlog limit per job. 512 blocks at ~45 KB ≈ 23 MB; more
        //: would not be a good idea on a customer desktop, less slows down the
        //: import unnecessarily (RTT × window = throughput).
        private const int HistFenster = 512;
        //: Serializes sequence assignment + buffer writes: only then is the order
        //: in the buffer the order of the numbers (otherwise false gap reports).
        private readonly object _einreih = new object();
        //: A WebSocket allows exactly ONE outstanding SendAsync. Heartbeat and
        //: send loop share the socket — without this lock the second
        //: call throws "There is already one outstanding 'SendAsync' call" and tears down the
        //: session (measured on the target system: reconnect every 40 s + keepalive timeout).
        private readonly SemaphoreSlim _sendLock = new SemaphoreSlim(1, 1);
        //: Frames per WebSocket message. 200 frames per batch at ~1 KB per frame
        //: stay far below the protocol's 256 KiB limit.
        private int _buendel = 200;
        //: In-flight submit commands: a second path to the order is one too many.
        private readonly HashSet<string> _inFlight = new HashSet<string>(StringComparer.Ordinal);
        private readonly HashSet<string> _subscriptions = new HashSet<string>(StringComparer.Ordinal);
        private Task? _loop;
        private bool _execEnabled;
        private long _sent;
        private long _received;
        //: Last complete server message (UTC ticks). Carries the guard against the
        //: half-open session: heartbeats are answered by the gateway with a
        //: heartbeat frame, so silence means a dead channel. Read/written as a
        //: ``long`` with ``Volatile`` because the receive task writes and the
        //: guard reads — without a barrier the guard may see a stale value.
        private long _letzteEmpfangenTicks = DateTime.UtcNow.Ticks;
        //: Last successfully completed send operation (UTC ticks). A sender that
        //: is currently sending frames is not a dead channel: on 10.12.2026 the guard
        //: tore down a session after 45 s without a server message while 10.502 frames were
        //: in the backlog and the sender was still putting out 1.107 frames/10 s — the server
        //: booked the new connection as ``superseded`` (213 of 255 disconnects in 24 h).
        //: A truly dead peer lets ``SendAsync`` run into the 15 s limit.
        private long _letzteGesendetTicks = DateTime.UtcNow.Ticks;
        //: Last received frame type — appears in the error line when the
        //: session tears down. Without it, "protocol error" says nothing about
        //: which message caused it (on 23.10. eight times in two hours).
        private string _letzterTyp = "-";
        //: Reporting cadence of the sender (buffer/drain) — see ``DrainLoopAsync``.
        private DateTime _letzteMeldung = DateTime.MinValue;
        private long _letzterStand;
        //: Heartbeat request, set by the heartbeat tick and CARRIED OUT by the sender.
        //: Previously the heartbeat sent it itself and queued behind a
        //: 200-frame batch on the same ``_sendLock``: the server waited for a
        //: sign of life that was waiting behind the data (measured 26.10.2026 —
        //: EndpointUnavailable/"heartbeat lost" with a full buffer).
        private volatile bool _heartbeatFaellig;
        //: Reason that the session guard set itself before it aborts the socket.
        //: Without it the session reports the CONSEQUENCE (the receive task
        //: dies on the torn-down socket with "Cannot access a disposed object")
        //: and never the cause — in the log on 02.11.2026 there were therefore 130 socket
        //: errors instead of "no server message for 45 s".
        private volatile string? _abbruchGrund;
        //: Delay measurement: the host knows the tick timestamps, the core does not.
        //: Without this value, "offset" was only a log line in the client.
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
        /// Dropped QUOTE frames (bid/ask) — separate from <see cref="Dropped"/>,
        /// because a lost quote does not change the price, but a lost
        /// <c>last</c> tick changes volume and candle. Under load, the ratio is
        /// the only statement about whether quote priority really works.
        /// </summary>
        public long DroppedQuotes { get { return _spool.DroppedQuotes; } }
        /// <summary>
        /// Dropped PRICE frames (``last`` ticks, candles, account messages). Must
        /// remain zero in operation: if it grows, the chart loses volume.
        /// </summary>
        public long DroppedKurs { get { return _spool.DroppedKurs; } }
        /// <summary>
        /// Dropped CANDLES. Counted separately because a candle is not "a single
        /// data point": losing it removes the whole minute's volume from the
        /// store — and that is exactly the quantity that was open in the NT8 order.
        /// </summary>
        public long DroppedBars { get { return _spool.DroppedBars; } }
        /// <summary>The volume contained in dropped candles (contracts).</summary>
        public decimal DroppedBarVolume { get { return _spool.DroppedBarVolume; } }
        public int Pending { get { return _spool.Pending; } }

        /// <summary>Transfer evidence per event type and instrument (§1).</summary>
        public JsonObject IntegritaetJson() { return _integrity.ToJson(); }
        /// <summary>How often the buffer has rotated its segment (diagnostic).</summary>
        public long Segmentwechsel { get { return _spool.Segmentwechsel; } }

        public event Action<ConnectorStatus, string>? StatusChanged;
        public event Action<ServerMessage>? ServerCommand;
        public event Action<string>? Fault;

        public void Start()
        {
            if (_loop != null) return;                     // idempotent, like the provider layer
            _loop = Task.Run(() => RunAsync(_cts.Token));
        }

        public async Task StopAsync()
        {
            _cts.Cancel();
            if (_loop != null)
            {
                try { await _loop.ConfigureAwait(false); } catch { /* teardown */ }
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

        // ── Outgoing events (called by the platform) ─────

        /// <summary>A tick. Price/size as decimal string, timestamp optional.</summary>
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
        /// An order book snapshot. Levels as (price, size) pairs in the same
        /// order as at the broker (best level first).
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
            // Only set what the device actually knows: a missing field leaves
            // the server at UNVERIFIED. The aggregator builds from the tick stream
            // (TRADE_LAST), the series bars come unchanged from NT8
            // (PROVIDER_NATIVE) — two different statements, never guessed.
            if (priceDefinition != null)
            {
                body["price_definition"] = priceDefinition;
            }
            // INCLUDE volume: if the buffer drops the candle under load, that is
            // the lost contract count — the number requested by the NT8 order of
            // 03.12.2026 ("qualify loss volume"). Without it the loss would be
            // only a counter without magnitude.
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
                ["origin"] = _host.Platform            // origin is mandatory (§9.4)
            };
            // Account metrics as SEPARATE values (additive, 2026-10-25): equity alone
            // is not enough for the LIVE surface — buying power, realized/unrealized, and
            // available appear in the panel. If a value is missing, it is ALSO missing here (no 0).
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
        /// Order intent to QRIL. Returns false if the order path is locally
        /// locked (no <c>exec</c> in hello_ack) — then NOTHING goes out.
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
            //: Protective order prices as SEPARATE fields — ``stop`` is the trigger
            //: of a stop order and must not be reused for anything else.
            if (slPrice.HasValue) body["sl_price"] = Protocol.Dec(slPrice.Value);
            if (tpPrice.HasValue) body["tp_price"] = Protocol.Dec(tpPrice.Value);
            Enqueue(Protocol.OrderIntent, body);
            grund = "";
            return true;
        }

        /// <summary>Order state as reported by the platform — with predecessor.</summary>
        /// <summary>
        /// Write buffer to disk. Called from the background tick — the
        /// tick handler must not trigger a disk sync (that blocked NT8's
        /// UI and let the market-data backlog grow to 185 s).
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
                //: Account and instrument belong to the state: without them a
                //: manual order in QRIL cannot be classified (measured 23.10.2026: row
                //: without account/instrument, only ID and status).
                ["account_id"] = accountId,
                ["instrument_id"] = instrumentId,
                //: An empty status is a valid state: CancelRejected,
                //: ChangeRejected, and OrderState.Unknown are NOT
                //: lifecycle steps. Previously this became "UNKNOWN", which the
                //: gateway ranked above FILLED and then discarded every further
                //: message (71 hanging orders, 10 with real fills).
                ["status"] = status ?? "",
                //: The raw value is the only unambiguous statement about the
                //: platform state. It ALWAYS goes along.
                ["state_raw"] = stateRaw ?? "",
                ["previous_status"] = previousStatus,
                // Own count per order: the state sequence is a different
                // stream than the frame's transport sequence.
                ["seq"] = _seq.Next("orderstate:" + clientOrderId),
                ["filled_qty"] = filledQty.HasValue ? Protocol.Dec(filledQty.Value) : null,
                ["avg_px"] = avgPrice.HasValue ? Protocol.Dec(avgPrice.Value) : null,
                ["venue_order_id"] = venueOrderId,
                // A rejection reason belongs to the state: otherwise in the
                // server you only see REJECTED and do not know why (see ARCHITECTURE.md).
                ["error"] = error
            };
            // Since 2026-10-26: order type, price/stop, side, and quantity. Without them
            // QRIL knows an open order only as ID + status — it can
            // neither be displayed fully nor drawn as a line in the chart
            // (measured on manual orders in the NT8 Control Center). Only set if
            // the adapter knows them: no guessed price, no guessed type.
            if (!string.IsNullOrEmpty(orderType)) body["order_type"] = orderType;
            if (!string.IsNullOrEmpty(side)) body["side"] = side;
            if (price.HasValue) body["price"] = Protocol.Dec(price.Value);
            if (stop.HasValue) body["stop"] = Protocol.Dec(stop.Value);
            if (qty.HasValue) body["qty"] = Protocol.Dec(qty.Value);
            Enqueue(Protocol.OrderState, body);
        }

        /// <summary>
        /// An open position. Quantity is signed (negative = short),
        /// because otherwise position reconciliation would not know the direction.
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
            // Contract sizes from the MasterInstrument: QRIL uses them to compute
            // risk/reward and PnL in currency (otherwise only in points).
            if (pointValue.HasValue) body["point_value"] = Protocol.Dec(pointValue.Value);
            if (tickSize.HasValue) body["tick_size"] = Protocol.Dec(tickSize.Value);
            // Contract expiry (add-on 0.6): NT8 knows it per instrument.
            // Only set if known — an empty field would claim "unknown",
            // and the server would store it as a date.
            if (!string.IsNullOrEmpty(expiry)) body["expiry"] = expiry;
            if (!string.IsNullOrEmpty(nextExpiry)) body["next_expiry"] = nextExpiry;
            Enqueue(Protocol.Position, body);
        }

        /// <summary>
        /// A COMPLETE position inventory at a point in time.
        ///
        /// The difference from <see cref="PublishPosition"/> is the statement:
        /// this records WHEN it was read, whether the capture was complete, and
        /// which instruments are explicitly flat. The receiver may derive
        /// "position 0" from it — but only with <c>complete = true</c>. If the
        /// capture failed, <c>complete = false</c> goes along with the error:
        /// an incomplete inventory is NOT sold as empty.
        /// </summary>
        /// <param name="takenFrom">Start of the read (NT8 time). Together with
        /// <paramref name="takenTo"/> the UNAMBIGUOUS event boundary: a fill
        /// between the two may or may not be included in the inventory, and the
        /// server therefore treats it as a boundary case instead of counting it twice.</param>
        /// <param name="takenTo">End of the read (NT8 time).</param>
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
                // NT8 time (not server time): only with it can a fill between
                // two inventories be unambiguously assigned to the right window.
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
        /// Full inventory of orders on the trading machine (``acct.orders_snapshot``).
        /// </summary>
        /// <remarks>
        /// Why a separate frame: ``exec.order_state`` reports only CHANGES.
        /// If a message is lost, the order remains in the ledger forever as
        /// ``UNKNOWN`` — on the target system 03.12.2026: 76 orders. The inventory is the
        /// fourth witness and the only statement from the PLATFORM about what
        /// is actually at the market.
        /// <para><b>``complete`` is mandatory, not decoration.</b> Only if the
        /// loop over <c>Account.Orders</c> ran through without error may the
        /// server even consider "missing in the list". An exception sets
        /// <c>complete=false</c> and the error text — it is not swallowed.</para>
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
                // Read time and report time kept separate: an order that arises DURING
                // the read must not be considered "missing".
                ["taken_from"] = takenFrom.HasValue ? Protocol.TimeOrNull(takenFrom.Value) : null,
                ["taken_to"] = takenTo.HasValue ? Protocol.TimeOrNull(takenTo.Value) : null,
                ["complete"] = complete,
                // Deep copy: the caller keeps its list, and the same
                // node cannot hang in two frames ("The node already has
                // a parent" — has already happened on the target system).
                ["orders"] = orders == null ? new JsonArray() : (JsonArray)orders.DeepClone(),
                ["connection_status"] = connectionStatus ?? string.Empty,
                ["error"] = string.IsNullOrEmpty(error) ? null : error,
                ["origin"] = _host.Platform
            };
            Enqueue(Protocol.OrdersSnapshot, body);
        }

        /// <summary>A fill. Origin and time are mandatory, nothing is estimated.</summary>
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
            // Account and instrument go along if the adapter knows them: without
            // them a fill in the journal cannot be assigned (which account, which
            // contract). Older servers ignore the fields.
            if (!string.IsNullOrEmpty(accountId)) body["account_id"] = accountId;
            if (!string.IsNullOrEmpty(instrumentId)) body["instrument_id"] = instrumentId;
            Enqueue(Protocol.Fill, body);
        }

        /// <summary>
        /// Reports an account execution (``acct.trade``) — the path by which
        /// the journal receives the trades.
        /// </summary>
        /// <param name="history">From a history request instead of the live stream.</param>
        /// <param name="t">The execution (account, contract, side, quantity, price, time).</param>
        public void PublishAccountTrade(AccountTrade t, bool history = false)
        {
            var body = new JsonObject
            {
                ["account_id"] = t.AccountId ?? "",
                ["instrument_id"] = t.InstrumentId ?? "",
                ["side"] = t.Side ?? "",
                ["qty"] = Protocol.Dec(t.Quantity),
                ["price"] = Protocol.Dec(t.Price),
                // ``origin`` is a mandatory protocol field: a fill without
                // origin could not be classified in the journal.
                ["origin"] = "ninjatrader",
                ["fill_id"] = t.TradeId ?? "",
                ["fill_time"] = Protocol.TimeOrNull(t.Time),
                ["commission"] = t.Commission.HasValue ? Protocol.Dec(t.Commission.Value) : null,
                ["history"] = history
            };
            Enqueue(Protocol.Trade, body);
        }

        /// <summary>Reports a detected gap to the server — never skip silently.</summary>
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

        // ── internal ──────────────────────────────────────────────
        private bool Enqueue(string type, JsonObject body,
                             FrameArt frameArt = FrameArt.Kurs, decimal volumen = 0m)
        {
            // Assign the sequence at ENQUEUE time, not at send time: the buffer is
            // FIFO and there is exactly one sender, so enqueue order equals
            // send order — and the number survives an abort without any
            // buffered frame needing to be renumbered afterwards.
            //
            // **Assignment and write under ONE lock (measured 22.10.2026):**
            // NT8 calls the handler from multiple threads. If the number was assigned outside
            // the buffer lock, thread B wrote 101 before 100 from
            // thread A — the server saw 44 890 "gaps" in 30 minutes although not a
            // single tick was missing (all reported numbers were in the store).
            // Buffer order == number order is the condition
            // for gap accounting to mean anything at all.
            bool ergebnis = false;
            lock (_einreih)
            {
                string stream = StreamOf(type, body);
                // Quotes (bid/ask) are expendable when the buffer is full:
                // sacrificing them first keeps price and volume complete.
                string side = body["side"]?.GetValue<string>() ?? "";
                bool quote = type == Protocol.Tick
                    && (side == "bid" || side == "ask");
                string art = Integritaet.Art(type, body["side"]?.GetValue<string>());
                string instr = body["instrument_id"]?.GetValue<string>() ?? "";
                // **``quotes`` policy (finding 03.11.2026).** Without a reader in the server
                // quotes consume two thirds of the buffer and thereby the latency
                // (~77 s backlog at 20 000 frames). They are therefore not even
                // enqueued — but counted as dropped,
                // so the evidence shows no silent omission.
                if (quote && !_opt.QuotesSenden)
                {
                    _integrity.ErfasstUndGepuffert(art, instr, false);
                    // Deliberately not sent (policy), not "rejected by the buffer":
                    // for the caller the case is done, no resend.
                    ergebnis = true;
                }
                else
                {
                long? seq = null;
                if (type.StartsWith("md.", StringComparison.Ordinal)
                    || type.StartsWith("exec.", StringComparison.Ordinal)
                    || type.StartsWith("acct.", StringComparison.Ordinal))
                {
                    seq = _seq.Next(stream);       // transport sequence per stream
                }
                var frame = new Frame(type, body, seq, _opt.DeviceId);
                // Only snapshots are expendable: a tick (last) and a
                // quote. Bars, fills, order states, and account messages
                // exist exactly once — they must NOT be evicted when the buffer is full
                // (rule 4a, measured 04.12.2026: 2,77 million
                // drops, of which 0 quotes).
                bool entbehrlich = quote
                    || (type == Protocol.Tick && side == "last");
                bool angenommen = _spool.Enqueue(frame.ToJson(), quote, frameArt,
                                                 volumen, entbehrlich);
                // EVERY event delivered by the adapter is recorded — including the
                // dropped one. Without this line, "dropped" would be invisible and
                // the loss would only become visible at the server as a gap (§1).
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
            try { StatusChanged?.Invoke(status, reason); } catch { /* UI must never interfere */ }
        }

        private async Task RunAsync(CancellationToken ct)
        {
            int versuch = 0;
            while (!ct.IsCancellationRequested)
            {
                using var ws = new ClientWebSocket();
                ws.Options.SetRequestHeader("Authorization", "Bearer " + _opt.Secret);
                ws.Options.SetRequestHeader("X-QRIL-Device", _opt.DeviceId);
                // NO client-side WS keepalive (ping). The .NET Framework client
                // only answers pings if it does not send any itself; with
                // KeepAliveInterval != 0 the pong failed to arrive and the server closed
                // after ping_interval+ping_timeout (2x20 s) with "keepalive ping timeout".
                // Liveness is carried by the application heartbeat (every 5 s), which the
                // gateway evaluates itself — a second mechanism is not needed.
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
                    // ToString() instead of Message: only the stack says which place
                    // tears down the channel (measured: "The node already has a parent"
                    // without a stack cost two blind attempts).
                    Fault?.Invoke(ex.ToString());
                    SetStatus(ConnectorStatus.Reconnecting, ex.GetType().Name + ": " + ex.Message);
                }

                if (ct.IsCancellationRequested) break;
                versuch++;
                var wartezeit = TimeSpan.FromSeconds(Math.Min(30, Math.Pow(2, Math.Min(versuch, 5))));
                // Jitter: without it, after a server restart all
                // connectors connect in the same second.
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
                // A UTF-8 character may be split across two receives (with
                // ~45 KB blocks this happens regularly). GetString() per
                // fragment turns it into two replacement characters — the JSON text
                // remains readable, but the umlauts are broken. One decoder across the
                // whole session holds back half a character sequence.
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
                        // Do NOT send it yourself (see ``_heartbeatFaellig``): only
                        // register it. The sender sends it between two batches,
                        // i.e. BEFORE the remaining data — a full buffer can no longer
                        // kill the connection that way.
                        _heartbeatFaellig = true;
                        lock (_sync) Monitor.PulseAll(_sync);
                    }
                }
            }, sessionCts.Token);

            var sender = Task.Run(() => DrainLoopAsync(ws, sessionCts.Token), sessionCts.Token);

            /* GUARD AGAINST THE HALF-OPEN SESSION (measured 23.10.2026).
             * If the channel is dead on one side without a FIN arriving, ReceiveAsync
             * blocks indefinitely; the heartbeat sees ws.State != Open and sends
             * NOTHING, so the server notices nothing either. Result: the connector stood
             * "CONNECTED" for 10 minutes without a single tick, without reconnect, without
             * an error line. NT8 pings are not an option (the .NET Framework client
             * does not answer reliably), so silence decides: 45 s without
             * a server message = session dead, abort and reconnect. */
            var wache = Task.Run(async () =>
            {
                while (!sessionCts.IsCancellationRequested)
                {
                    await Task.Delay(TimeSpan.FromSeconds(10), sessionCts.Token).ConfigureAwait(false);
                    long letzte = Math.Max(Volatile.Read(ref _letzteEmpfangenTicks),
                                           Volatile.Read(ref _letzteGesendetTicks));
                    if (TimeSpan.FromTicks(DateTime.UtcNow.Ticks - letzte).TotalSeconds > 45)
                    {
                        // Set the reason BEFORE the abort: clearing the socket
                        // lets the receive task end with a socket error,
                        // and that is not the cause.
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
                try { await t.ConfigureAwait(false); } catch { /* teardown */ }
            }

            // WHICH task ended first — previously this block swallowed every
            // exception, and the reconnect looked like a server problem.
            string name = fertig == receive ? "empfangen" : fertig == heartbeat ? "heartbeat"
                        : fertig == wache ? "wache" : "senden";
            if (fertig.IsFaulted)
            {
                var ex = fertig.Exception!.GetBaseException();
                // The guard cleared the socket so that the receive task
                // dies. Its exception is the consequence — the reason is reported.
                string? eigener = _abbruchGrund;
                if (!string.IsNullOrEmpty(eigener))
                    ex = new TimeoutException(eigener!);
                Fault?.Invoke("Aufgabe '" + name + "' abgebrochen: " + ex);
                throw ex;
            }
            // netstandard2.0 does not know IsCompletedSuccessfully.
            if (fertig.Status == TaskStatus.RanToCompletion)
                Logger.Warn("Aufgabe '" + name + "' regulaer beendet - Sitzung wird neu aufgebaut");
        }

        /// <summary>
        /// Executes an <c>exec.submit</c> command — FAIL CLOSED.
        /// </summary>
        /// <remarks>
        /// Without channel permission NOTHING is passed to the platform; the job
        /// receives a <c>REJECTED</c> with a reason. Duplicate commands with
        /// the same <c>client_order_id</c> are rejected while one is running —
        /// the server also idempotizes, but a second path to the order is one
        /// too many.
        ///
        /// <para><b>Open point before the first real order:</b> NT8 API calls from
        /// the receive thread are not proven here. Before releasing the channel, the
        /// thread behavior must be measured with the sim account (see commit).</para>
        /// </remarks>
        /// <summary>
        /// Processes a server command from the execution path. Public so that
        /// the self-test can check the locks without contacting a broker —
        /// the receive path calls exactly this method.
        /// </summary>
        /// <summary>
        /// Import request from the server: (jobId, instrument, from, to). The adapter
        /// decides what it can deliver — the reply is sent with
        /// <see cref="PublishHistChunk"/> and <see cref="PublishHistDone"/>.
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

        /// <summary>Catalog of instruments the platform CAN deliver (§7).</summary>
        /// <remarks>
        /// Not the subscriptions: those are in <c>connector.json</c>. The catalog is the
        /// answer to "which symbols are selectable in the chart at all" — without it
        /// QRIL only knows the instruments for which candles already exist.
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

        /// <summary>Request bar history (candles instead of ticks) — set by the add-on.</summary>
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
                // Account history (automatic journal): separate path, not a
                // market-data import. The reply is `acct.trade` frames.
                HandleTradeHistRequest(msg, job);
                return;
            }
            var barHandler = OnBarImportRequest;
            if (string.Equals(art, "bar", StringComparison.OrdinalIgnoreCase))
            {
                // Candles: cheap (1.500 rows per day instead of 10 million ticks). If the
                // path is missing, it is rejected BY NAME — a fallback to tick import
                // would take days for something that takes minutes.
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
        /// Send account history: reads the account's executions and queues
        /// them as ``acct.trade``.
        /// </summary>
        /// <remarks>
        /// The completion (``hist.done``) states the number of executions
        /// read — not the number sent: the buffer may have
        /// filled up, and then "read" is the more honest figure.
        /// A read error is reported as FEHLER, never as an empty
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
                    // Not all at once: 400 frames per breathing pause keep the
                    // live path free (the buffer has priority for ticks).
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

        /// <summary>A block of historical ticks (max. a few thousand).</summary>
        /// <remarks>
        /// <b>Unacknowledged does not mean sent.</b> The block remains here
        /// until the server acknowledges it with <c>hist.ack</c>; after a
        /// reconnect all open blocks go out again. On 23.10. the
        /// session tore down in the middle of the import, the client counted 5,86 Mio "sent",
        /// the server had 1,23 Mio — 3.481 blocks were silently lost and
        /// the import was booked as FEHLER.
        ///
        /// When the window is full, this call <b>waits</b>: the import runs on
        /// its own thread, where waiting is correct — the live path must not
        /// fail because of a filling import backlog.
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

        /// <summary>How many blocks of a job are still unacknowledged.</summary>
        public int HistOffen(string jobId)
        {
            lock (_sync)
            {
                SortedDictionary<int, string> offen;
                return _histPending.TryGetValue(jobId, out offen) ? offen.Count : 0;
            }
        }

        /// <summary>Self-test: feed an acknowledgement without a running session.</summary>
        public void HistQuittungFuerTest(string jobId, int chunkNo)
        {
            HistQuittung(new ServerMessage(Protocol.HistAck, new JsonObject
            {
                ["job_id"] = jobId,
                ["chunk_no"] = chunkNo
            }));
        }

        /// <summary>Self-test: "these blocks are missing" as from <c>hist.done</c>.</summary>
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

        /// <summary>Sign of life for an import (the watchdog measures work, not ticks).</summary>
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

        /// <summary>Re-enqueue open blocks — after reconnect or on server request.</summary>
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
        /// Acknowledgement for durable storage per stream (M7b). The server sends
        /// ``live.ack`` with the highest durably stored sequence per
        /// ``typ|instrument`` — the core did not read it before, so there was no
        /// counter for "confirmed" in the add-on (§1).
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
                catch { /* an acknowledgement must never disturb reception */ }
            }
        }

        private void HistQuittung(ServerMessage msg)
        {
            string job = msg.Body["job_id"]?.GetValue<string>() ?? "";
            int no = msg.Body["chunk_no"]?.GetValue<int>() ?? 0;
            // An import acknowledgement is also evidence of durable storage (§1).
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
            // On completion the server names the missing numbers — then
            // resend exactly those, not the whole job.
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

        /// <summary>Import completion — state is mandatory for the server to book it.</summary>
        /// <remarks>
        /// <c>chunks_total</c> is the cross-check: the server compares it with
        /// the booked blocks and returns missing numbers instead of
        /// booking a run with gaps as FERTIG.
        /// </remarks>
        public void PublishHistDone(string jobId, string state, string error = "", int chunksTotal = 0)
        {
            var body = new JsonObject
            {
                ["job_id"] = jobId,
                ["state"] = state,
                ["error"] = error ?? "",
                ["chunks_total"] = chunksTotal,
                // ``rows`` is the count for account history (no chunk path);
                // the server reads it for ``trd_`` jobs.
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
                // Fail closed: without permission NOTHING is passed to the platform.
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

                        // Fire-and-forget: if the receive loop waited here for the
                        // send lock (while the drain is sending), pings would remain
                        // unanswered and the server would close the session.
                        List<string> katalog;
                        lock (_sync) katalog = new List<string>(_katalog);
                        var helloBody = new JsonObject
                        {
                            ["connector_version"] = _opt.ConnectorVersion,
                            ["nt_version"] = _host.HostVersion,
                            ["platform"] = _host.Platform,
                            ["accounts"] = AccountsJson(),
                            //: What this client CAN do — not what it should do. The
                            //: server rejects order types whose capability is missing
                            //: here (e.g. brackets) instead of sending them silently.
                            //: Without this list the server only knows the state from
                            //: the day of pairing.
                            //: 'bars' = this client can deliver candle history
                            //: (bar import). Otherwise the server sends no bar job
                            //: and names the reason — instead of letting it run as a tick job
                            //: and taking days for minutes of work.
                            ["features"] = new JsonArray("bracket", "bars"),
                            ["exec_enabled"] = exec,
                            // §1: Transfer evidence belongs in the handshake.
                            // A server that does not know it ignores the field —
                            // but nobody can later claim it was never
                            // reported.
                            ["integrity"] = _integrity.ToJson()
                        };
                        // Send catalog only if there is one: an empty field
                        // would claim an empty list instead of "not reported".
                        if (katalog.Count > 0)
                        {
                            var ka = new JsonArray();
                            foreach (var k in katalog) ka.Add(k);
                            helloBody["instruments"] = ka;
                        }
                        string helloJson = new Frame(Protocol.Hello, helloBody,
                            deviceId: _opt.DeviceId).ToJson();
                        _ = Task.Run(() => SendTextAsync(ws, helloJson, ct));

                        // Re-establish subscriptions (mandatory after a reconnect).
                        var wieder = new List<string>();
                        lock (_sync) wieder.AddRange(_subscriptions);
                        foreach (string inst in wieder) _host.Subscribe(inst);

                        SetStatus(ConnectorStatus.Connected,
                                  exec ? "Kanal offen, Execution freigegeben"
                                       : "Kanal offen, Execution gesperrt");
                        // CATCH UP OPEN IMPORT BLOCKS. A torn
                        // session discarded the buffer remainder; without this
                        // step the part of the import that was in transit at the
                        // moment of the abort would be silently missing.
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
                    // EVERY command to the device must be listed here, not only in the
                    // inner switch of HandleExecCommand: otherwise the frame falls
                    // into "default" and is SILENTLY discarded. Exactly that happened
                    // twice — with hist.request (23.10., job stayed at
                    // GESENDET) and with exec.modify (change "delivered", never arrived
                    // in the client, no log, no state back).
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

        /// <summary>The instruments the adapter can deliver (root symbols).</summary>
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

        /// <summary>Timestamp of a buffered frame (top-level "ts", RFC3339).</summary>
        /// <remarks>
        /// Only for the age check at connection setup: a frame without a readable
        /// timestamp counts as fresh — better to send once unnecessarily than to discard
        /// an order confirmation.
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
            catch { /* unreadable: treat as fresh */ }
            return null;
        }

        /// <summary>
        /// May this frame be dropped as "too old" at connection setup?
        /// </summary>
        /// <remarks>
        /// Only market-data single events: a tick and a quote are
        /// snapshots, a 30 s old value has no place in the chart and the
        /// server has already discarded it (redelivery limit 180 s). Everything
        /// else — md.bar, exec.fill, exec.order_state, acct.*, hist.* — is an
        /// event that exists only once; a fill that expires in the buffer
        /// is permanently missing from the ledger.
        /// </remarks>
        private static bool VerwerfbarerTick(string frameText)
        {
            if (string.IsNullOrEmpty(frameText)) return false;
            return frameText.IndexOf("\"md.tick\"", StringComparison.Ordinal) >= 0
                || frameText.IndexOf("\"md.quote\"", StringComparison.Ordinal) >= 0;
        }

        private async Task DrainLoopAsync(ClientWebSocket ws, CancellationToken ct)
        {
            // A backlog that has formed does not shrink by itself:
            // in steady state, production and drain run at the same
            // speed. Measured 22.10. in the evening: 81 s behind the clock (narrow band =
            // no network), buffer permanently at the limit, 12 frames/s dropped,
            // of four instruments only ES got through. A 30 s old tick is
            // worthless in the chart — sending it only costs bandwidth and spread.
            try
            {
                // Only market-data ticks are expendable (the chart no longer shows
                // 30 s old ticks anyway). Bars, fills, and account messages
                // remain: they exist exactly once. Measured 04.11.: 769 935
                // drops, of which 0 quotes — thus exclusively frames that the
                // server cannot reorder.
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
                // Visibility instead of flying blind: every 10 s buffer, state, and
                // drain rate. Without this line, "backlog" is only a number in the
                // server and one guesses at the client (exactly what happened on 22.10.).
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
                    // MEASURED VALUES TO THE SERVER (order §5.5): the same numbers that
                    // appear here in the log go out as a status frame — otherwise
                    // acceptance is only possible by digging logs on the customer desktop.
                    await MeldeTelemetrie(ws, ct, rate).ConfigureAwait(false);
                }
                // HEARTBEAT BETWEEN BATCHES: the tick only registered it.
                // Thus no sign of life waits behind a full buffer anymore.
                if (_heartbeatFaellig)
                {
                    _heartbeatFaellig = false;
                    try
                    {
                        // The body MUST be created fresh per frame: a JsonObject can only
                        // have one parent ("The node already has a parent").
                        var hb = new Frame(Protocol.Heartbeat,
                                           new JsonObject
                                           {
                                               ["rate_s"] = _opt.HeartbeatSeconds,
                                               // The evidence belongs in EVERY sign of life:
                                               // if the channel drops afterwards, this
                                               // state is the last proven one (§1).
                                               ["integrity"] = _integrity.ToJson()
                                           },
                                           deviceId: _opt.DeviceId).ToJson();
                        await SendTextAsync(ws, hb, ct).ConfigureAwait(false);
                    }
                    catch (Exception ex)
                    {
                        // PREVIOUSLY: silent return. Then nothing appeared in the protocol, and
                        // "the connection is gone" had no author (29.10.2026).
                        Logger.Warn("Sender endet: Heartbeat nicht sendbar ("
                                    + ex.GetType().Name + ": " + ex.Message + ")");
                        return;
                    }
                }
                // Read without consuming: only when ALL frames of this block
                // have been sent is the read position advanced. If the channel breaks
                // in the middle of the block, the unsent frames remain in the buffer and
                // go out again at the next connection setup (at-least-once).
                // 200 instead of 500 per batch: between two batches the socket gets
                // room for control frames (pong). A 2000-frame batch displaced them
                // and the server closed with "keepalive ping timeout" (measured).
                const int schub = 200;
                List<string> fahne = _spool.Read(schub, out long endOffset);
                if (fahne.Count == 0)
                {
                    // 25 instead of 200 ms: the write paths do not wake the loop, it
                    // polls. With a 200 ms sleep after every empty read attempt the
                    // sender reached ~52 frames/s while the handler delivered 130-176
                    // (measured 22.10.) — the backlog grew to 227 s. At 25 ms
                    // it is up to 40 batches/s; the bunching pause costs nothing
                    // because an empty read attempt is just a file read with no content.
                    lock (_sync) Monitor.Wait(_sync, 25);
                    continue;
                }
                // SEND IN BATCHES: multiple frames in ONE WebSocket message,
                // separated by a newline. Reason (measured 22.10.): sent individually, the
                // channel managed 21 frames/s with 105 produced — 47 ms per message, the
                // classic Nagle/delayed-ACK pattern. The backlog thereby grew to
                // 140 s although NT8 delivered live. A single frame remains a frame
                // without a newline, the server reads both.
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
                    // Segment rotation instead of copy (30.10.2026): compaction was
                    // at 190–287 ms the longest stall in the test bench because it
                    // copied half the file. A File.Move costs not a single byte.
                    if (_spool.UmdrehenFaellig()) _spool.Umdrehen();
                    // Only breathe briefly during catch-up (full batch) — in live operation
                    // the buffer is rarely full, then it costs no latency.
                    if (fahne.Count == schub) await Task.Delay(5, ct).ConfigureAwait(false);
                }
                else
                {
                    Logger.Warn("Sender endet: Schub nicht vollstaendig gesendet, "
                                + _spool.Pending + " Frames bleiben im Puffer");
                    return;                        // session is gone anyway
                }
            }
        }

        /// <summary>
        /// Hard upper limit per frame. The server aborts at 16 MiB with 1009;
        /// we stay far below that so a single frame blocks neither the
        /// send path nor the other side.
        /// </summary>
        public const int MaxFrameBytes = 6 * 1024 * 1024;

        /// <summary>
        /// Hard limit for ONE send operation. If the socket is blocked so that
        /// a batch does not go out within this time, the session is dead —
        /// even if it is formally still open.
        /// </summary>
        /// <remarks>
        /// Measured 29.10.2026 on the target system and 30.10.2026 in the test bench: with a
        /// slow peer, <c>SendAsync</c> blocked indefinitely. During that
        /// time NOTHING went out — no tick, no telemetry, **no
        /// heartbeat**. Afterwards the protocol showed nothing for minutes, the
        /// connection was eventually DISCONNECTED, and nobody could say who
        /// ended it. With this limit the session ends after 15 s with
        /// a named reason, and the restart trims the buffer to fresh frames.
        /// </remarks>
        public static readonly TimeSpan SendeGrenze = TimeSpan.FromSeconds(15);

        /// <summary>Frames that exceeded the limit and were therefore NOT sent.</summary>
        public long TooBig { get { return _zuGrossFrames; } }
        private long _zuGrossFrames;
        private long _zuGrossBytes;

        private async Task SendTextAsync(ClientWebSocket ws, string json, CancellationToken ct)
        {
            byte[] bytes = Encoding.UTF8.GetBytes(json);

            // Live on 24.10.2026: a 19 MB frame, the server closed with 1009
            // ("Message Too Big"), the client reconnected once per second and
            // sent the same frame again — an infinite loop in which 1,4
            // million frames were dropped. An oversized frame is therefore
            // NOT sent: it is counted and named with its type so the
            // cause appears in the log instead of in a reconnect cascade.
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
                // The socket can block without being closed (the
                // peer reads slowly). Without a limit the sender then hangs
                // forever — and with it the heartbeat and telemetry.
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
        /// Reports buffer level, drain, drops, and lag as a status frame.
        /// </summary>
        /// <remarks>
        /// The order demands the values "without log digging" (§5.5). They therefore
        /// go over the same channel as everything else — a separate measurement path
        /// would be a second send path that nobody tests. Errors here are
        /// inconsequential: the measurement must not tear down the session.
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
                catch { /* measurement is incidental */ }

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
            catch { /* telemetry is incidental, never a reason for an abort */ }
        }

        /// <summary>Frame type from raw JSON — only for log lines, never for logic.</summary>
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
