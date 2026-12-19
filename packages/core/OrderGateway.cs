using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace QrilConnector.Core
{
    /// <summary>
    /// The result of a policy load — with <em>everything</em> the operator
    /// needs to know: which file, which state, which errors, and the policy that
    /// actually applies.
    /// </summary>
    public sealed class OrderPolicyLoad
    {
        /// <summary>"ok" = file read and validated · "missing" = no file (fail-closed) · "invalid" = errors (fail-closed).</summary>
        public string Status { get; }
        public string Path { get; }
        public OrderGuardPolicy Policy { get; }
        public IReadOnlyList<string> Errors { get; }

        public bool Ok => Status == "ok";

        public OrderPolicyLoad(string status, string path, OrderGuardPolicy policy, IReadOnlyList<string> errors)
        {
            Status = status;
            Path = path ?? string.Empty;
            Policy = policy;
            Errors = errors ?? Array.Empty<string>();
        }

        public static OrderPolicyLoad Missing(string path)
            => new OrderPolicyLoad("missing", path, OrderGuardPolicy.FailClosed(), Array.Empty<string>());

        public static OrderPolicyLoad Invalid(string path, IReadOnlyList<string> errors)
            => new OrderPolicyLoad("invalid", path, OrderGuardPolicy.FailClosed(), errors);
    }

    /// <summary>
    /// The agent's policy file — the <em>only</em> source for order submission.
    /// </summary>
    /// <remarks>
    /// <para>
    /// It lives with the agent, not with the add-on: the add-on only reads it. Whoever
    /// writes it thereby performs a deliberate action in one place (agent config /
    /// <c>qrconnect guard write</c>), and not a side effect of an NT8 menu.
    /// </para>
    /// <para>
    /// Fail-closed here means literally: unknown key, wrong type,
    /// unreadable file, missing file ⇒ <see cref="OrderGuardPolicy.FailClosed"/>.
    /// There is no path on which a typo leads to "orders are on".
    /// </para>
    /// </remarks>
    public static class OrderPolicyFile
    {
        /// <summary>Schema version of the file. A different number is an error, not an invitation.</summary>
        public const int SchemaVersion = 1;

        /// <summary>The keys the file may carry — the same list as in the Python writer.</summary>
        public static readonly string[] Keys =
        {
            "allowed_accounts",
            "dry_run",
            "enabled",
            "max_notional",
            "max_orders_per_minute",
            "max_quantity",
            "schema",
            "sim_only"
        };

        /// <summary>
        /// Where the agent stores the policy. The add-on reads the same path;
        /// <c>QRCONNECT_POLICY</c> overrides it on both sides.
        /// </summary>
        public static string DefaultPath()
        {
            string? env = Environment.GetEnvironmentVariable("QRCONNECT_POLICY");
            if (!string.IsNullOrWhiteSpace(env)) return env!;
            string? local = Environment.GetEnvironmentVariable("LOCALAPPDATA");
            if (!string.IsNullOrWhiteSpace(local))
                return Path.Combine(local!, "qril-connect", "policy.json");
            return Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.UserProfile),
                ".local", "state", "qril-connect", "policy.json");
        }

        /// <summary>Read and validate the file. Never throws — every error ends up in <see cref="OrderPolicyLoad.Errors"/>.</summary>
        public static OrderPolicyLoad Load(string? path)
        {
            string ziel = string.IsNullOrWhiteSpace(path) ? DefaultPath() : path!;
            try
            {
                if (!File.Exists(ziel)) return OrderPolicyLoad.Missing(ziel);
                return ParseText(File.ReadAllText(ziel, Encoding.UTF8), ziel);
            }
            catch (Exception ex)
            {
                return OrderPolicyLoad.Invalid(ziel, new[] { "Datei nicht lesbar: " + ex.Message });
            }
        }

        /// <summary>Validate text (the test path without a file).</summary>
        public static OrderPolicyLoad ParseText(string json, string path = "(text)")
        {
            List<string> fehler = new List<string>();
            OrderGuardPolicy policy = OrderGuardPolicy.FailClosed();

            JsonNode? root;
            try
            {
                root = JsonNode.Parse(json ?? string.Empty);
            }
            catch (Exception ex)
            {
                return OrderPolicyLoad.Invalid(path, new[] { "kein JSON: " + ex.Message });
            }

            if (!(root is JsonObject obj))
                return OrderPolicyLoad.Invalid(path, new[] { "Wurzel ist kein Objekt" });

            foreach (KeyValuePair<string, JsonNode?> e in obj)
            {
                if (Array.IndexOf(Keys, e.Key) < 0)
                    fehler.Add("unbekannter Schlüssel: '" + e.Key + "' — erlaubt: " + string.Join(", ", Keys));
            }

            int schema = Int(obj, "schema", OrderPolicyFile.SchemaVersion, "schema", fehler);
            if (schema != SchemaVersion)
                fehler.Add("schema " + schema.ToString(CultureInfo.InvariantCulture) +
                           " wird nicht gelesen; diese Fassung kennt nur " +
                           SchemaVersion.ToString(CultureInfo.InvariantCulture));

            policy.Enabled = Bool(obj, "enabled", false, "enabled", fehler);
            policy.DryRun = Bool(obj, "dry_run", true, "dry_run", fehler);
            policy.SimOnly = Bool(obj, "sim_only", true, "sim_only", fehler);
            policy.MaxQuantity = Dec(obj, "max_quantity", 5m, "max_quantity", fehler);
            policy.MaxNotional = Dec(obj, "max_notional", 5000m, "max_notional", fehler);
            policy.MaxOrdersPerMinute = Int(obj, "max_orders_per_minute", 20, "max_orders_per_minute", fehler);

            List<string> konten = Accounts(obj, "allowed_accounts", fehler);
            foreach (string konto in konten) policy.AllowedAccounts.Add(konto);

            if (policy.MaxQuantity <= 0m)
                fehler.Add("max_quantity muss positiv sein: " + policy.MaxQuantity.ToString(CultureInfo.InvariantCulture));
            if (policy.MaxNotional < 0m)
                fehler.Add("max_notional darf nicht negativ sein: " + policy.MaxNotional.ToString(CultureInfo.InvariantCulture));
            if (policy.MaxOrdersPerMinute < 0)
                fehler.Add("max_orders_per_minute darf nicht negativ sein: " + policy.MaxOrdersPerMinute.ToString(CultureInfo.InvariantCulture));

            // "on, but for nobody" is a configuration error, not a state:
            // the guard would reject every order and the operator would look for the reason
            // in NT8 instead of in their file.
            if (policy.Enabled && policy.AllowedAccounts.Count == 0)
                fehler.Add("enabled = true ohne allowed_accounts — die Wache würde jede Order ablehnen");

            if (fehler.Count > 0) return OrderPolicyLoad.Invalid(path, fehler);
            return new OrderPolicyLoad("ok", path, policy, Array.Empty<string>());
        }

        private static JsonNode? Node(JsonObject obj, string key)
            => obj.TryGetPropertyValue(key, out JsonNode? n) ? n : null;

        private static bool Bool(JsonObject obj, string key, bool dflt, string label, List<string> fehler)
        {
            JsonNode? n = Node(obj, key);
            if (n == null) return dflt;
            if (n is JsonValue v && v.TryGetValue(out bool b)) return b;
            fehler.Add(label + ": erwartet true oder false, bekommen " + Kind(n));
            return dflt;
        }

        private static int Int(JsonObject obj, string key, int dflt, string label, List<string> fehler)
        {
            JsonNode? n = Node(obj, key);
            if (n == null) return dflt;
            if (n is JsonValue v && v.TryGetValue(out decimal d) && d == decimal.Truncate(d)
                && d >= int.MinValue && d <= int.MaxValue)
                return (int)d;
            fehler.Add(label + ": erwartet ganze Zahl, bekommen " + Kind(n));
            return dflt;
        }

        private static decimal Dec(JsonObject obj, string key, decimal dflt, string label, List<string> fehler)
        {
            JsonNode? n = Node(obj, key);
            if (n == null) return dflt;
            if (n is JsonValue v && v.TryGetValue(out decimal d)) return d;
            fehler.Add(label + ": erwartet Zahl, bekommen " + Kind(n));
            return dflt;
        }

        private static List<string> Accounts(JsonObject obj, string key, List<string> fehler)
        {
            List<string> konten = new List<string>();
            JsonNode? n = Node(obj, key);
            if (n == null) return konten;
            if (!(n is JsonArray arr))
            {
                fehler.Add(key + ": erwartet Liste von Kontokennungen, bekommen " + Kind(n));
                return konten;
            }
            foreach (JsonNode? eintrag in arr)
            {
                string? s = eintrag is JsonValue v && v.TryGetValue(out string? str) ? str : null;
                if (string.IsNullOrWhiteSpace(s))
                {
                    fehler.Add(key + ": Eintrag ist keine nicht-leere Zeichenkette");
                    continue;
                }
                konten.Add(s!.Trim());
            }
            return konten;
        }

        private static string Kind(JsonNode n)
        {
            switch (n)
            {
                case JsonArray _: return "Liste";
                case JsonObject _: return "Objekt";
                case JsonValue v:
                    if (v.TryGetValue(out bool _)) return "Wahrheitswert";
                    if (v.TryGetValue(out string? _)) return "Zeichenkette";
                    if (v.TryGetValue(out decimal _)) return "Zahl";
                    return "Wert";
                default: return "null";
            }
        }
    }

    /// <summary>An open position as reported by the host. Sign = direction.</summary>
    public sealed class PositionView
    {
        public string AccountId { get; set; } = string.Empty;
        public string InstrumentId { get; set; } = string.Empty;
        public decimal Quantity { get; set; }
        public bool IsSimAccount { get; set; } = true;
    }

    /// <summary>A working order that should be cancelled before flattening.</summary>
    public sealed class WorkingOrderView
    {
        public string AccountId { get; set; } = string.Empty;
        public string InstrumentId { get; set; } = string.Empty;
        public string OrderId { get; set; } = string.Empty;
        public string ClientOrderId { get; set; } = string.Empty;
        public string Side { get; set; } = string.Empty;
        public decimal Quantity { get; set; }
    }

    public enum FlattenStepKind
    {
        /// <summary>Cancel a working order. Creates no exposure, does not go through the guard.</summary>
        Cancel,
        /// <summary>Close a position. Goes through the same guard as any other order.</summary>
        Close
    }

    public sealed class FlattenStep
    {
        public FlattenStepKind Kind { get; internal set; }
        public string AccountId { get; internal set; } = string.Empty;
        public string InstrumentId { get; internal set; } = string.Empty;
        public string OrderId { get; internal set; } = string.Empty;
        public string ClientOrderId { get; internal set; } = string.Empty;
        public string Side { get; internal set; } = string.Empty;
        public decimal Quantity { get; internal set; }
        public string Note { get; internal set; } = string.Empty;

        /// <summary>Guard verdict — <c>null</c> for a cancel (no limit, but no send either).</summary>
        public OrderDecision? Decision { get; internal set; }

        public bool Allowed => Decision != null && Decision.Allowed;

        public override string ToString()
            => Kind + " " + Side + " " + Quantity.ToString(CultureInfo.InvariantCulture) + " " +
               InstrumentId + " @" + AccountId +
               (Decision == null ? string.Empty : " → " + Decision);
    }

    public sealed class FlattenPlan
    {
        public IReadOnlyList<FlattenStep> Steps { get; }
        public string Refusal { get; }

        public FlattenPlan(IReadOnlyList<FlattenStep> steps, string refusal)
        {
            Steps = steps;
            Refusal = refusal ?? string.Empty;
        }

        public IEnumerable<FlattenStep> Closes => Steps.Where(s => s.Kind == FlattenStepKind.Close);
        public IEnumerable<FlattenStep> Cancels => Steps.Where(s => s.Kind == FlattenStepKind.Cancel);
        public IEnumerable<FlattenStep> Blocked => Closes.Where(s => !s.Allowed);

        /// <summary>True when there is nothing to do or every close is permitted by the guard.</summary>
        public bool Complete => Refusal.Length == 0 && !Blocked.Any();
    }

    public sealed class FlattenExecution
    {
        public int Cancelled { get; internal set; }
        public int Closed { get; internal set; }
        public int RefusedByHost { get; internal set; }
        public int Blocked { get; internal set; }
        public List<string> Errors { get; } = new List<string>();
    }

    /// <summary>
    /// Remembers when the policy file was last read and only re-reads it
    /// when it has changed.
    /// </summary>
    /// <remarks>
    /// Without this you would have to restart the add-on for a changed policy to take
    /// effect — and an NT8 restart tears down the running data path. One <c>stat</c> per
    /// order is cheap enough for that; orders are rare.
    /// </remarks>
    public sealed class OrderPolicyWatcher
    {
        private readonly Func<string> _path;
        private DateTime _stamp;
        private long _length;
        private bool _gesehen;

        public OrderPolicyWatcher(string? path = null)
        {
            _path = () => string.IsNullOrWhiteSpace(path) ? OrderPolicyFile.DefaultPath() : path!;
        }

        public string Path => _path();

        /// <summary>
        /// Null if nothing has changed; otherwise the new load state.
        /// A <em>vanished</em> file is a change (fail-closed).
        /// </summary>
        public OrderPolicyLoad? Poll()
        {
            string ziel = Path;
            DateTime stamp = DateTime.MinValue;
            long laenge = 0;
            try
            {
                FileInfo info = new FileInfo(ziel);
                if (info.Exists) { stamp = info.LastWriteTimeUtc; laenge = info.Length; }
            }
            catch
            {
                stamp = DateTime.MinValue;
            }

            if (_gesehen && stamp == _stamp && laenge == _length) return null;

            _gesehen = true;
            _stamp = stamp;
            _length = laenge;
            return OrderPolicyFile.Load(ziel);
        }
    }

    /// <summary>
    /// The product's order path: load the policy, hold the guard, send or not,
    /// and a flatten that does not bypass the guard.
    /// </summary>
    /// <remarks>
    /// The actual NT8 call comes in as a delegate. That is why this part is fully
    /// testable on Linux: the self-test puts a counter in place of
    /// NT8 and sees whether something was sent or not.
    /// </remarks>
    public sealed class OrderGateway
    {
        private readonly OrderGuard _guard;
        private readonly Func<OrderIntentView, bool>? _send;
        private OrderPolicyLoad _load;

        public long Sent { get; private set; }
        public long RefusedByHost { get; private set; }
        public long Rejected { get; private set; }
        public long DryRuns { get; private set; }

        /// <summary>Last read policy file including its state.</summary>
        public OrderPolicyLoad PolicyLoad => _load;

        public OrderGuard Guard => _guard;

        public OrderGateway(OrderPolicyLoad load, Func<OrderIntentView, bool>? send = null, Func<DateTime>? clock = null)
        {
            _load = load ?? OrderPolicyLoad.Missing(OrderPolicyFile.DefaultPath());
            _guard = new OrderGuard(_load.Policy, clock);
            _send = send;
        }

        /// <summary>
        /// Re-read the policy and adopt it into the <em>existing</em> guard
        /// (identifier registry and emergency stop remain). Returns the load state;
        /// on errors fail-closed applies, and that is visible in the return value.
        /// </summary>
        public OrderPolicyLoad ReloadPolicy(string? path = null)
        {
            _load = OrderPolicyFile.Load(string.IsNullOrWhiteSpace(path) ? _load.Path : path);
            if (_load.Ok) _guard.UpdatePolicy(_load.Policy);
            else _guard.UpdatePolicy(OrderGuardPolicy.FailClosed());
            return _load;
        }

        /// <summary>Check the order and — only on <see cref="OrderDecision.Allowed"/> — send it.</summary>
        public OrderDecision Submit(OrderIntentView intent)
        {
            OrderDecision entscheidung = _guard.Check(intent);
            if (!entscheidung.Allowed)
            {
                if (entscheidung.Code == GuardCode.DryRun) DryRuns++;
                else Rejected++;
                return entscheidung;
            }

            if (_send == null)
            {
                // No sender wired up does not mean "sent". That is an error
                // in the wiring, not a state, and is treated like a rejection.
                Rejected++;
                _guard.Note(intent, GuardCode.HostRefused, "kein Sender verdrahtet — nichts gesendet");
                return OrderDecision.Reject(GuardCode.HostRefused, "kein Sender verdrahtet — nichts gesendet");
            }

            bool angenommen;
            try
            {
                angenommen = _send(intent);
            }
            catch (Exception ex)
            {
                angenommen = false;
                _guard.Note(intent, GuardCode.HostRefused, "Sender warf: " + ex.Message);
            }

            if (!angenommen)
            {
                RefusedByHost++;
                _guard.Note(intent, GuardCode.HostRefused, "NT8 hat die Order nicht angenommen");
                return OrderDecision.Reject(GuardCode.HostRefused, "NT8 hat die Order nicht angenommen");
            }

            Sent++;
            return entscheidung;
        }

        /// <summary>
        /// Plan a flatten: first cancel all working orders, then one flattening
        /// market order per position — each through the guard, no exception.
        /// </summary>
        /// <remarks>
        /// It is deliberately <em>not</em> split into partial quantities when a position
        /// exceeds <see cref="OrderGuardPolicy.MaxQuantity"/>: a silently split
        /// close would be an order decision nobody made. The
        /// limit is reported, and the operator raises it or leaves it.
        /// </remarks>
        public FlattenPlan PlanFlatten(IEnumerable<PositionView>? positions,
                                      IEnumerable<WorkingOrderView>? workingOrders)
        {
            List<PositionView> offen = (positions ?? Enumerable.Empty<PositionView>())
                .Where(p => p != null && p.Quantity != 0m && !string.IsNullOrWhiteSpace(p.AccountId))
                .OrderBy(p => p.AccountId, StringComparer.OrdinalIgnoreCase)
                .ThenBy(p => p.InstrumentId, StringComparer.OrdinalIgnoreCase)
                .ToList();

            List<WorkingOrderView> arbeitend = (workingOrders ?? Enumerable.Empty<WorkingOrderView>())
                .Where(o => o != null && !string.IsNullOrWhiteSpace(o.AccountId))
                .OrderBy(o => o.AccountId, StringComparer.OrdinalIgnoreCase)
                .ThenBy(o => o.InstrumentId, StringComparer.OrdinalIgnoreCase)
                .ThenBy(o => o.OrderId, StringComparer.Ordinal)
                .ToList();

            List<FlattenStep> schritte = new List<FlattenStep>();

            foreach (WorkingOrderView o in arbeitend)
            {
                schritte.Add(new FlattenStep
                {
                    Kind = FlattenStepKind.Cancel,
                    AccountId = o.AccountId,
                    InstrumentId = o.InstrumentId,
                    OrderId = o.OrderId ?? string.Empty,
                    ClientOrderId = o.ClientOrderId ?? string.Empty,
                    Side = o.Side ?? string.Empty,
                    Quantity = o.Quantity,
                    Note = "Storno vor dem Schliessen — erzeugt keine Exposure, deshalb ohne Wachen-Urteil"
                });
            }

            int nummer = 0;
            foreach (PositionView p in offen)
            {
                nummer++;
                decimal menge = Math.Abs(p.Quantity);
                string seite = p.Quantity < 0m ? "BUY" : "SELL";

                // Identifier from the content, not from the clock: a second click on
                // "Flatten" with an unchanged position yields the same identifier and
                // is recognised as a duplicate instead of closing the position twice.
                string kennung = "flatten-" + Sauber(p.AccountId) + "-" + Sauber(p.InstrumentId) +
                                 "-" + menge.ToString("0.####", CultureInfo.InvariantCulture) +
                                 "-" + nummer.ToString(CultureInfo.InvariantCulture);

                OrderIntentView intent = new OrderIntentView
                {
                    AccountId = p.AccountId,
                    InstrumentId = p.InstrumentId,
                    Side = seite,
                    OrderType = "MARKET",
                    ClientOrderId = kennung,
                    Quantity = menge,
                    Price = 0m,
                    IsSimAccount = p.IsSimAccount
                };

                // Preview, not decision: a plan must not consume an identifier,
                // otherwise its own execution would be a duplicate.
                OrderDecision entscheidung = _guard.Preview(intent);
                schritte.Add(new FlattenStep
                {
                    Kind = FlattenStepKind.Close,
                    AccountId = p.AccountId,
                    InstrumentId = p.InstrumentId,
                    ClientOrderId = kennung,
                    Side = seite,
                    Quantity = menge,
                    Decision = entscheidung,
                    Note = entscheidung.Allowed
                        ? "glattstellende Market-Order, ohne Schutzorder (sie reduziert Exposure)"
                        : "durch die Wache abgelehnt — Grund siehe Urteil"
                });
            }

            return new FlattenPlan(schritte, string.Empty);
        }

        /// <summary>
        /// Execute the plan: send permitted closes, report cancels.
        /// </summary>
        /// <remarks>
        /// Cancels are counted but not sent here — the host must submit them via
        /// its own cancel API (the guard sits in Submit). Anyone who confuses this
        /// sees <see cref="FlattenExecution.Cancelled"/> as intent,
        /// not as proof.
        /// </remarks>
        public FlattenExecution ExecuteFlatten(FlattenPlan plan)
        {
            FlattenExecution ergebnis = new FlattenExecution();
            if (plan == null) { ergebnis.Errors.Add("kein Plan"); return ergebnis; }
            if (plan.Refusal.Length > 0) { ergebnis.Errors.Add(plan.Refusal); return ergebnis; }

            foreach (FlattenStep s in plan.Steps)
            {
                if (s.Kind == FlattenStepKind.Cancel) { ergebnis.Cancelled++; continue; }
                if (s.Decision == null || !s.Decision.Allowed)
                {
                    ergebnis.Blocked++;
                    ergebnis.Errors.Add(s.InstrumentId + "@" + s.AccountId + ": " + (s.Decision ?? OrderDecision.Reject(GuardCode.OrdersDisabled, "kein Urteil")));
                    continue;
                }

                OrderDecision d = Submit(new OrderIntentView
                {
                    AccountId = s.AccountId,
                    InstrumentId = s.InstrumentId,
                    Side = s.Side,
                    OrderType = "MARKET",
                    ClientOrderId = s.ClientOrderId,
                    Quantity = s.Quantity,
                    IsSimAccount = true
                });

                if (d.Allowed) ergebnis.Closed++;
                else if (d.Code == GuardCode.HostRefused) ergebnis.RefusedByHost++;
                else ergebnis.Blocked++;
                if (!d.Allowed) ergebnis.Errors.Add(s.InstrumentId + "@" + s.AccountId + ": " + d);
            }

            return ergebnis;
        }

        private static string Sauber(string? s)
        {
            if (string.IsNullOrWhiteSpace(s)) return "leer";
            StringBuilder sb = new StringBuilder(s!.Length);
            foreach (char c in s!)
                sb.Append(char.IsLetterOrDigit(c) || c == '.' || c == '_' ? c : '-');
            return sb.ToString();
        }
    }
}
