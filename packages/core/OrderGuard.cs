using System;
using System.Collections.Generic;
using System.Globalization;

namespace QrilConnector.Core
{
    /// <summary>
    /// Warum eine Order abgelehnt wurde. <see cref="Allow"/> ist der einzige Wert,
    /// der eine Order durchlässt — jede Erweiterung des Enums ist damit
    /// fail-closed, ohne dass jemand daran denken muss.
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
        BracketNeedsLimitPrice
    }

    /// <summary>
    /// Grenzen der Orderwache. Der Vorgabewert ist absichtlich „alles aus":
    /// ein frisch installiertes Produkt darf keine Order senden, nur weil es läuft.
    /// </summary>
    public sealed class OrderGuardPolicy
    {
        /// <summary>Ohne diesen Schalter wird jede Order abgewiesen (Vorgabe: false).</summary>
        public bool Enabled { get; set; }

        /// <summary>Nur Simulationskonten. Ein Live-Konto braucht eine eigene Freigabe.</summary>
        public bool SimOnly { get; set; } = true;

        /// <summary>Konten, an die überhaupt gesendet werden darf. Leer = keines.</summary>
        public HashSet<string> AllowedAccounts { get; } =
            new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        public decimal MaxQuantity { get; set; } = 5m;

        /// <summary>Menge × Preis. Bei Preis 0 (Market) greift die Grenze nicht — dafür die Menge.</summary>
        public decimal MaxNotional { get; set; } = 5000m;

        public int MaxOrdersPerMinute { get; set; } = 20;

        public int LedgerCapacity { get; set; } = 4096;

        public TimeSpan LedgerRetention { get; set; } = TimeSpan.FromHours(24);

        public int AuditCapacity { get; set; } = 256;

        /// <summary>Ein Zustand, in dem nichts durchgeht. Für Tests und für den Start.</summary>
        public static OrderGuardPolicy FailClosed() => new OrderGuardPolicy();
    }

    /// <summary>Was die Wache über eine beabsichtigte Order wissen muss — nichts davon kommt aus NT8.</summary>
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
    /// Die vier Sicherheitslücken, die im Audit als P0 standen, als eine Stelle:
    /// Limit (S1), Konto-Allowlist (S2), Kill-Switch (S3), Idempotenz (S4) — plus
    /// Audit-Trail (S6) und die Bracket-Seitenprüfung (S5).
    /// </summary>
    /// <remarks>
    /// Bauart, nicht Disziplin:
    /// <list type="number">
    /// <item>Der Standard ist <see cref="OrderGuardPolicy.FailClosed"/> — ohne
    /// ausdrückliche Konfiguration geht keine Order durch.</item>
    /// <item>Die Kennung wird im selben Schritt registriert, in dem „erlaubt"
    /// entschieden wird. Ein zweiter Submit mit derselben Kennung kann sich nicht
    /// dazwischenschieben, auch nicht aus zwei Threads.</item>
    /// <item>Jede Ablehnung wird protokolliert. Ein stiller Reject ist im Betrieb
    /// nicht von „Order nie angekommen" zu unterscheiden.</item>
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

        /// <summary>Not-Aus: ab jetzt geht nichts mehr durch, bis <see cref="Resume"/>.</summary>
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

        /// <summary>Snapshot des Protokolls (neueste zuletzt).</summary>
        public IReadOnlyList<OrderAuditEntry> Audit
        {
            get { lock (_sync) return new List<OrderAuditEntry>(_audit); }
        }

        /// <summary>Wird eine Kennung schon verbucht? Nur für Diagnose, nicht für Entscheidungen.</summary>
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

        private OrderDecision Pruefe(OrderIntentView i, DateTime jetzt)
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

            // Registrierung im selben Schritt wie die Freigabe: ein zweiter Lauf
            // mit derselben Kennung sieht sie ab jetzt.
            _ledger[i.ClientOrderId] = jetzt;
            _recentAllows.Add(jetzt);
            return OrderDecision.Ok;
        }

        /// <summary>
        /// Schutzorder müssen auf der richtigen Seite des Einstiegs liegen. Bei
        /// einer Market-Order gibt es keinen Einstiegspreis — dann ist die Seite
        /// nicht prüfbar, und geraten wird hier nicht.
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

            // Kapazität: die ältesten fliegen raus. Eine Idempotenz-Tabelle, die
            // unbegrenzt wächst, ist ein Speicherleck; eine, die zu früh vergisst,
            // lässt Doppel-Orders zu — deshalb Retention UND Deckel, und der Deckel
            // ist großzügig.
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
