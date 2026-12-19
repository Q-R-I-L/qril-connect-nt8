using System;
using System.Collections.Generic;
using System.Globalization;

namespace QrilConnector.Core
{
    /// <summary>
    /// Why an order was rejected. <see cref="Allow"/> is the only value
    /// that lets an order through — any extension of the enum is therefore
    /// fail-closed without anyone having to think about it.
    /// </summary>
    public enum GuardCode
    {
        Allow,
        OrdersDisabled,
        KillSwitch,
        MissingClientOrderId,
        DuplicateClientOrderId,
        AccountNotAllowed,
        LiveAccountBlocked,
        QuantityInvalid,
        QuantityLimit,
        NotionalLimit,
        RateLimit,
        BracketSideInvalid,
        BracketNeedsLimitPrice,

        /// <summary>
        /// Everything checked, nothing sent: the dry run let the order through,
        /// but the host must not submit it. Its own code so the log shows
        /// what <em>would</em> have happened — an "Allow" without a send would be a lie.
        /// </summary>
        DryRun,

        /// <summary>
        /// The guard agreed, the host (NT8) did not accept the order.
        /// Not a guard verdict but a send error — yet the same result for the
        /// caller: nothing is out there.
        /// </summary>
        HostRefused
    }

    /// <summary>
    /// Limits of the order guard. The default is deliberately "everything off":
    /// a freshly installed product must not send orders just because it is running.
    /// </summary>
    public sealed class OrderGuardPolicy
    {
        /// <summary>Without this switch every order is refused (default: false).</summary>
        public bool Enabled { get; set; }

        /// <summary>
        /// Dry run ON by default: the guard judges, the host does not send. A freshly
        /// configured product should first show what it would send before it
        /// actually sends — and a forgotten switch must not cost an order.
        /// </summary>
        public bool DryRun { get; set; } = true;

        /// <summary>Simulation accounts only. A live account needs its own approval.</summary>
        public bool SimOnly { get; set; } = true;

        /// <summary>Accounts that may be sent to at all. Empty = none.</summary>
        public HashSet<string> AllowedAccounts { get; } =
            new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        public decimal MaxQuantity { get; set; } = 5m;

        /// <summary>Quantity × price. At price 0 (market) this limit does not apply — the quantity limit does.</summary>
        public decimal MaxNotional { get; set; } = 5000m;

        public int MaxOrdersPerMinute { get; set; } = 20;

        public int LedgerCapacity { get; set; } = 4096;

        public TimeSpan LedgerRetention { get; set; } = TimeSpan.FromHours(24);

        public int AuditCapacity { get; set; } = 256;

        /// <summary>A state in which nothing gets through. For tests and for startup.</summary>
        public static OrderGuardPolicy FailClosed() => new OrderGuardPolicy();
    }

    /// <summary>What the guard must know about an intended order — none of it comes from NT8.</summary>
    public sealed class OrderIntentView
    {
        public string AccountId { get; set; } = string.Empty;
        public string InstrumentId { get; set; } = string.Empty;
        public string Side { get; set; } = string.Empty;
        public string OrderType { get; set; } = string.Empty;
        public string ClientOrderId { get; set; } = string.Empty;
        public decimal Quantity { get; set; }
        public decimal Price { get; set; }
        public decimal StopPrice { get; set; }
        public decimal SlPrice { get; set; }
        public decimal TpPrice { get; set; }
        public bool IsSimAccount { get; set; }
    }

    public sealed class OrderDecision
    {
        public GuardCode Code { get; }
        public string Reason { get; }
        public bool Allowed => Code == GuardCode.Allow;

        /// <summary>
        /// The order passed all rules — only the send step is missing
        /// (dry run). Separate from <see cref="Allowed"/>, because "let through"
        /// and "may be sent" are two different questions here.
        /// </summary>
        public bool WouldSend => Code == GuardCode.Allow || Code == GuardCode.DryRun;

        public OrderDecision(GuardCode code, string reason)
        {
            Code = code;
            Reason = reason;
        }

        public static OrderDecision Reject(GuardCode code, string reason) => new OrderDecision(code, reason);
        public static readonly OrderDecision Ok = new OrderDecision(GuardCode.Allow, "allow");

        public override string ToString() => Code.ToString() + ": " + Reason;
    }

    public sealed class OrderAuditEntry
    {
        public DateTime At { get; }
        public string ClientOrderId { get; }
        public string AccountId { get; }
        public GuardCode Code { get; }
        public string Reason { get; }

        public OrderAuditEntry(DateTime at, string clientOrderId, string accountId, GuardCode code, string reason)
        {
            At = at;
            ClientOrderId = clientOrderId;
            AccountId = accountId;
            Code = code;
            Reason = reason;
        }
    }

    /// <summary>
    /// The four security gaps that stood as P0 in the audit, in one place:
    /// limit (S1), account allowlist (S2), kill switch (S3), idempotency (S4) — plus
    /// audit trail (S6) and the bracket side check (S5).
    /// </summary>
    /// <remarks>
    /// By design, not by discipline:
    /// <list type="number">
    /// <item>The default is <see cref="OrderGuardPolicy.FailClosed"/> — without
    /// explicit configuration no order gets through.</item>
    /// <item>The identifier is registered in the same step in which "allowed"
    /// is decided. A second submit with the same identifier cannot slip in
    /// between, not even from two threads.</item>
    /// <item>Every rejection is logged. A silent reject cannot be distinguished in
    /// operation from "order never arrived".</item>
    /// </list>
    /// </remarks>
    public sealed class OrderGuard
    {
        private readonly object _sync = new object();
        private readonly OrderGuardPolicy _policy;
        private readonly Func<DateTime> _clock;
        private readonly List<DateTime> _recentAllows = new List<DateTime>();
        private readonly Dictionary<string, DateTime> _ledger =
            new Dictionary<string, DateTime>(StringComparer.Ordinal);
        private readonly List<OrderAuditEntry> _audit = new List<OrderAuditEntry>();
        private bool _halted;
        private string _haltReason = string.Empty;

        public OrderGuard(OrderGuardPolicy policy, Func<DateTime>? clock = null)
        {
            _policy = policy ?? throw new ArgumentNullException(nameof(policy));
            _clock = clock ?? (() => DateTime.UtcNow);
        }

        public OrderGuardPolicy Policy => _policy;
        public bool Halted { get { lock (_sync) return _halted; } }
        public string HaltReason { get { lock (_sync) return _haltReason; } }

        /// <summary>Emergency stop: from now on nothing gets through until <see cref="Resume"/>.</summary>
        public void Halt(string reason)
        {
            lock (_sync)
            {
                _halted = true;
                _haltReason = string.IsNullOrWhiteSpace(reason) ? "halted" : reason;
                _audit.Add(new OrderAuditEntry(_clock(), string.Empty, string.Empty,
                                               GuardCode.KillSwitch, _haltReason));
                TrimAudit();
            }
        }

        public void Resume()
        {
            lock (_sync)
            {
                _halted = false;
                _haltReason = string.Empty;
            }
        }

        /// <summary>
        /// Adopts a newly read policy <em>into the same guard</em>.
        /// </summary>
        /// <remarks>
        /// Why not simply build a new <see cref="OrderGuard"/>: the identifier
        /// registry and the emergency stop are tied to the instance. A new guard
        /// would forget both — after a policy reload a duplicate order would be
        /// possible again and an emergency stop would be silently lifted. The emergency
        /// stop therefore stays in place here by principle; only
        /// <see cref="Resume"/> lifts it.
        /// </remarks>
        public void UpdatePolicy(OrderGuardPolicy next)
        {
            if (next == null) throw new ArgumentNullException(nameof(next));
            lock (_sync)
            {
                _policy.Enabled = next.Enabled;
                _policy.DryRun = next.DryRun;
                _policy.SimOnly = next.SimOnly;
                _policy.MaxQuantity = next.MaxQuantity;
                _policy.MaxNotional = next.MaxNotional;
                _policy.MaxOrdersPerMinute = next.MaxOrdersPerMinute;
                _policy.LedgerCapacity = next.LedgerCapacity;
                _policy.LedgerRetention = next.LedgerRetention;
                _policy.AuditCapacity = next.AuditCapacity;

                _policy.AllowedAccounts.Clear();
                foreach (string konto in next.AllowedAccounts)
                    if (!string.IsNullOrWhiteSpace(konto)) _policy.AllowedAccounts.Add(konto);
            }
        }

        /// <summary>Snapshot of the log (newest last).</summary>
        public IReadOnlyList<OrderAuditEntry> Audit
        {
            get { lock (_sync) return new List<OrderAuditEntry>(_audit); }
        }

        /// <summary>Is an identifier already recorded? For diagnostics only, not for decisions.</summary>
        public bool Seen(string clientOrderId)
        {
            lock (_sync) return !string.IsNullOrEmpty(clientOrderId) && _ledger.ContainsKey(clientOrderId);
        }

        public OrderDecision Check(OrderIntentView intent)
        {
            if (intent == null) return OrderDecision.Reject(GuardCode.QuantityInvalid, "intent fehlt");

            lock (_sync)
            {
                DateTime jetzt = _clock();
                Prune(jetzt);

                OrderDecision entscheidung = Pruefe(intent, jetzt);
                Record(intent, entscheidung, jetzt);
                return entscheidung;
            }
        }

        /// <summary>
        /// Judge without recording anything: no identifier, no rate limit, no
        /// log line. For plans the operator should see first.
        /// </summary>
        /// <remarks>
        /// The difference to <see cref="Check"/> is exactly the bookkeeping. Anyone
        /// who executes a preview must send it through <see cref="Check"/> again
        /// afterwards — a plan is not an approval.
        /// </remarks>
        public OrderDecision Preview(OrderIntentView intent)
        {
            if (intent == null) return OrderDecision.Reject(GuardCode.QuantityInvalid, "intent fehlt");
            lock (_sync)
            {
                DateTime jetzt = _clock();
                Prune(jetzt);
                return Pruefe(intent, jetzt, verbuchen: false);
            }
        }

        /// <summary>
        /// Write a line into the log without making a decision.
        /// </summary>
        /// <remarks>
        /// This is needed for send errors: the guard decided "Allow" and
        /// logged it, then NT8 did not accept the order. Without this line
        /// the log would say "Allow" and nobody could later tell whether the order
        /// was out there.
        /// </remarks>
        public void Note(OrderIntentView intent, GuardCode code, string reason)
        {
            lock (_sync)
            {
                _audit.Add(new OrderAuditEntry(_clock(),
                                               intent?.ClientOrderId ?? string.Empty,
                                               intent?.AccountId ?? string.Empty,
                                               code, reason ?? string.Empty));
                TrimAudit();
            }
        }

        private OrderDecision Pruefe(OrderIntentView i, DateTime jetzt, bool verbuchen = true)
        {
            if (_halted)
                return OrderDecision.Reject(GuardCode.KillSwitch, "Not-Aus aktiv: " + _haltReason);

            if (!_policy.Enabled)
                return OrderDecision.Reject(GuardCode.OrdersDisabled,
                    "Orderversand ist nicht freigegeben (Policy.Enabled = false)");

            if (string.IsNullOrWhiteSpace(i.ClientOrderId))
                return OrderDecision.Reject(GuardCode.MissingClientOrderId,
                    "client_order_id fehlt — ohne Kennung keine Zuordnung und keine Idempotenz");

            if (_ledger.ContainsKey(i.ClientOrderId))
                return OrderDecision.Reject(GuardCode.DuplicateClientOrderId,
                    "client_order_id bereits verwendet: " + i.ClientOrderId);

            if (string.IsNullOrWhiteSpace(i.AccountId) || !_policy.AllowedAccounts.Contains(i.AccountId))
                return OrderDecision.Reject(GuardCode.AccountNotAllowed,
                    "Konto nicht freigegeben: " + (i.AccountId ?? "(leer)") +
                    " — freigegeben: " + _policy.AllowedAccounts.Count);

            if (_policy.SimOnly && !i.IsSimAccount)
                return OrderDecision.Reject(GuardCode.LiveAccountBlocked,
                    "nur Simulationskonten zugelassen, Konto ist live: " + i.AccountId);

            if (i.Quantity <= 0m)
                return OrderDecision.Reject(GuardCode.QuantityInvalid,
                    "Menge muss positiv sein: " + i.Quantity.ToString(CultureInfo.InvariantCulture));

            if (i.Quantity > _policy.MaxQuantity)
                return OrderDecision.Reject(GuardCode.QuantityLimit,
                    "Menge " + i.Quantity.ToString(CultureInfo.InvariantCulture) +
                    " über Grenze " + _policy.MaxQuantity.ToString(CultureInfo.InvariantCulture));

            if (i.Price > 0m)
            {
                decimal notional = i.Quantity * i.Price;
                if (notional > _policy.MaxNotional)
                    return OrderDecision.Reject(GuardCode.NotionalLimit,
                        "Nominal " + notional.ToString(CultureInfo.InvariantCulture) +
                        " über Grenze " + _policy.MaxNotional.ToString(CultureInfo.InvariantCulture));
            }

            OrderDecision bracket = PruefeBracket(i);
            if (!bracket.Allowed) return bracket;

            if (_policy.MaxOrdersPerMinute > 0 && _recentAllows.Count >= _policy.MaxOrdersPerMinute)
                return OrderDecision.Reject(GuardCode.RateLimit,
                    _recentAllows.Count + " Orders in der letzten Minute, Grenze " +
                    _policy.MaxOrdersPerMinute);

            // Dry run: everything checked, nothing recorded. Neither the identifier nor
            // the rate limit is consumed — nothing was sent, so the dry run must not
            // block the real send afterwards.
            if (_policy.DryRun)
            {
                return OrderDecision.Reject(GuardCode.DryRun,
                    "Dry-Run: Order würde gesendet (" + i.Side + " " +
                    i.Quantity.ToString(CultureInfo.InvariantCulture) + " " +
                    (string.IsNullOrEmpty(i.InstrumentId) ? "(Instrument offen)" : i.InstrumentId) +
                    ", Konto " + i.AccountId + ") — nicht abgeschickt");
            }

            // A preview records nothing: otherwise a planned flatten would consume the
            // identifiers, and executing the same plan would be a duplicate.
            if (!verbuchen) return OrderDecision.Ok;

            // Registration in the same step as the approval: a second run
            // with the same identifier sees it from now on.
            _ledger[i.ClientOrderId] = jetzt;
            _recentAllows.Add(jetzt);
            return OrderDecision.Ok;
        }

        /// <summary>
        /// Protective orders must lie on the correct side of the entry. A market
        /// order has no entry price — then the side cannot be checked, and
        /// nothing is guessed here.
        /// </summary>
        private static OrderDecision PruefeBracket(OrderIntentView i)
        {
            bool hatSchutz = i.SlPrice > 0m || i.TpPrice > 0m;
            if (!hatSchutz) return OrderDecision.Ok;

            if (i.Price <= 0m)
                return OrderDecision.Reject(GuardCode.BracketNeedsLimitPrice,
                    "Schutzorder ohne Einstiegspreis (Market) — Seite nicht prüfbar");

            bool kauf = IstKauf(i.Side);
            if (i.SlPrice > 0m)
            {
                if (kauf && i.SlPrice >= i.Price)
                    return OrderDecision.Reject(GuardCode.BracketSideInvalid,
                        "Stop-Loss " + i.SlPrice.ToString(CultureInfo.InvariantCulture) +
                        " liegt bei einem Kauf nicht unter dem Einstieg " + i.Price.ToString(CultureInfo.InvariantCulture));
                if (!kauf && i.SlPrice <= i.Price)
                    return OrderDecision.Reject(GuardCode.BracketSideInvalid,
                        "Stop-Loss " + i.SlPrice.ToString(CultureInfo.InvariantCulture) +
                        " liegt bei einem Verkauf nicht über dem Einstieg " + i.Price.ToString(CultureInfo.InvariantCulture));
            }
            if (i.TpPrice > 0m)
            {
                if (kauf && i.TpPrice <= i.Price)
                    return OrderDecision.Reject(GuardCode.BracketSideInvalid,
                        "Ziel " + i.TpPrice.ToString(CultureInfo.InvariantCulture) +
                        " liegt bei einem Kauf nicht über dem Einstieg " + i.Price.ToString(CultureInfo.InvariantCulture));
                if (!kauf && i.TpPrice >= i.Price)
                    return OrderDecision.Reject(GuardCode.BracketSideInvalid,
                        "Ziel " + i.TpPrice.ToString(CultureInfo.InvariantCulture) +
                        " liegt bei einem Verkauf nicht unter dem Einstieg " + i.Price.ToString(CultureInfo.InvariantCulture));
            }
            return OrderDecision.Ok;
        }

        private static bool IstKauf(string side)
            => string.Equals(side, "BUY", StringComparison.OrdinalIgnoreCase)
            || string.Equals(side, "BUYTOCOVER", StringComparison.OrdinalIgnoreCase);

        private void Record(OrderIntentView i, OrderDecision d, DateTime jetzt)
        {
            _audit.Add(new OrderAuditEntry(jetzt, i.ClientOrderId ?? string.Empty,
                                           i.AccountId ?? string.Empty, d.Code, d.Reason));
            TrimAudit();
        }

        private void TrimAudit()
        {
            int ueber = _audit.Count - Math.Max(16, _policy.AuditCapacity);
            if (ueber > 0) _audit.RemoveRange(0, ueber);
        }

        private void Prune(DateTime jetzt)
        {
            DateTime minute = jetzt.AddMinutes(-1);
            int weg = 0;
            while (weg < _recentAllows.Count && _recentAllows[weg] < minute) weg++;
            if (weg > 0) _recentAllows.RemoveRange(0, weg);

            DateTime grenze = jetzt - _policy.LedgerRetention;
            List<string> alt = new List<string>();
            foreach (KeyValuePair<string, DateTime> e in _ledger)
                if (e.Value < grenze) alt.Add(e.Key);
            foreach (string k in alt) _ledger.Remove(k);

            // Capacity: the oldest are evicted. An idempotency table that grows
            // without bound is a memory leak; one that forgets too early
            // allows duplicate orders — hence retention AND a cap, and the cap
            // is generous.
            if (_ledger.Count > Math.Max(16, _policy.LedgerCapacity))
            {
                List<KeyValuePair<string, DateTime>> alle = new List<KeyValuePair<string, DateTime>>(_ledger);
                alle.Sort((a, b) => a.Value.CompareTo(b.Value));
                int zuviel = _ledger.Count - _policy.LedgerCapacity;
                for (int n = 0; n < zuviel && n < alle.Count; n++) _ledger.Remove(alle[n].Key);
            }
        }
    }
}
