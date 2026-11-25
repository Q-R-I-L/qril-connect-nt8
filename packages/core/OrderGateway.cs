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
    /// Das Ergebnis eines Policy-Ladevorgangs — mit <em>allem</em>, was der Betreiber
    /// wissen muss: welche Datei, welcher Zustand, welche Fehler, und die Policy, die
    /// tatsächlich gilt.
    /// </summary>
    public sealed class OrderPolicyLoad
    {
        /// <summary>„ok" = Datei gelesen und geprüft · „missing" = keine Datei (fail-closed) · „invalid" = Fehler (fail-closed).</summary>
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
    /// Die Policy-Datei des Agenten — die <em>einzige</em> Quelle für Orderversand.
    /// </summary>
    /// <remarks>
    /// <para>
    /// Sie liegt beim Agenten, nicht beim Add-on: das Add-on liest sie nur. Wer sie
    /// schreibt, ist damit eine bewusste Handlung an einer Stelle (Agent-Config /
    /// <c>qrconnect guard write</c>), und nicht ein Nebeneffekt eines NT8-Menüs.
    /// </para>
    /// <para>
    /// Fail-closed heisst hier wörtlich: unbekannter Schlüssel, falscher Typ,
    /// unlesbare Datei, fehlende Datei ⇒ <see cref="OrderGuardPolicy.FailClosed"/>.
    /// Es gibt keinen Pfad, auf dem ein Tippfehler zu „Orders sind an" führt.
    /// </para>
    /// </remarks>
    public static class OrderPolicyFile
    {
        /// <summary>Schema-Version der Datei. Eine andere Zahl ist ein Fehler, keine Einladung.</summary>
        public const int SchemaVersion = 1;

        /// <summary>Die Schlüssel, die die Datei tragen darf — dieselbe Liste wie im Python-Writer.</summary>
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
        /// Wo der Agent die Policy ablegt. Das Add-on liest denselben Pfad;
        /// <c>QRCONNECT_POLICY</c> überschreibt ihn auf beiden Seiten.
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

        /// <summary>Datei lesen und prüfen. Wirft nie — jeder Fehler landet in <see cref="OrderPolicyLoad.Errors"/>.</summary>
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

        /// <summary>Text prüfen (der Testweg ohne Datei).</summary>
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

            // „an, aber für niemanden" ist ein Konfigurationsfehler, kein Zustand:
            // die Wache würde jede Order ablehnen und der Betreiber sucht den Grund
            // in NT8 statt in seiner Datei.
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

    /// <summary>Eine offene Position, wie der Host sie meldet. Vorzeichen = Richtung.</summary>
    public sealed class PositionView
    {
        public string AccountId { get; set; } = string.Empty;
        public string InstrumentId { get; set; } = string.Empty;
        public decimal Quantity { get; set; }
        public bool IsSimAccount { get; set; } = true;
    }

    /// <summary>Eine arbeitende Order, die vor dem Flatten storniert gehört.</summary>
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
        /// <summary>Arbeitende Order stornieren. Erzeugt keine Exposure, geht nicht durch die Wache.</summary>
        Cancel,
        /// <summary>Position schliessen. Geht durch dieselbe Wache wie jede andere Order.</summary>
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

        /// <summary>Urteil der Wache — <c>null</c> bei einem Storno (kein Limit, aber auch kein Send).</summary>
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

        /// <summary>Wahr, wenn es nichts zu tun gibt oder jede Schliessung durch die Wache darf.</summary>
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
    /// Merkt sich, wann die Policy-Datei zuletzt gelesen wurde, und liest nur neu,
    /// wenn sie sich geändert hat.
    /// </summary>
    /// <remarks>
    /// Ohne das müsste man das Add-on neu starten, damit eine geänderte Policy greift
    /// — und ein NT8-Neustart reisst die laufende Datenstrecke. Ein <c>stat</c> je
    /// Order ist dafür billig genug; Orders sind selten.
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
        /// Null, wenn sich nichts geändert hat; sonst der neue Ladezustand.
        /// Eine <em>verschwundene</em> Datei ist eine Änderung (fail-closed).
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
    /// Der Bestellweg des Produkts: Policy laden, Wache halten, senden oder nicht,
    /// und ein Flatten, das die Wache nicht umgeht.
    /// </summary>
    /// <remarks>
    /// Der eigentliche NT8-Aufruf kommt als Delegat herein. Deshalb ist dieser Teil
    /// auf Linux vollständig prüfbar: der Selbsttest setzt einen Zähler an die Stelle
    /// von NT8 und sieht, ob gesendet wurde oder nicht.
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

        /// <summary>Zuletzt gelesene Policy-Datei samt Zustand.</summary>
        public OrderPolicyLoad PolicyLoad => _load;

        public OrderGuard Guard => _guard;

        public OrderGateway(OrderPolicyLoad load, Func<OrderIntentView, bool>? send = null, Func<DateTime>? clock = null)
        {
            _load = load ?? OrderPolicyLoad.Missing(OrderPolicyFile.DefaultPath());
            _guard = new OrderGuard(_load.Policy, clock);
            _send = send;
        }

        /// <summary>
        /// Policy neu lesen und in die <em>bestehende</em> Wache übernehmen
        /// (Kennungsregister und Not-Aus bleiben). Gibt den Ladezustand zurück;
        /// bei Fehlern gilt fail-closed, und das ist am Rückgabewert sichtbar.
        /// </summary>
        public OrderPolicyLoad ReloadPolicy(string? path = null)
        {
            _load = OrderPolicyFile.Load(string.IsNullOrWhiteSpace(path) ? _load.Path : path);
            if (_load.Ok) _guard.UpdatePolicy(_load.Policy);
            else _guard.UpdatePolicy(OrderGuardPolicy.FailClosed());
            return _load;
        }

        /// <summary>Order prüfen und — nur bei <see cref="OrderDecision.Allowed"/> — senden.</summary>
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
                // Kein Sender verdrahtet heisst nicht „gesendet". Das ist ein Fehler
                // in der Verdrahtung, kein Zustand, und wird wie eine Ablehnung behandelt.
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
        /// Flatten planen: erst alle arbeitenden Orders stornieren, dann je Position
        /// eine glattstellende Market-Order — jede durch die Wache, keine Ausnahme.
        /// </summary>
        /// <remarks>
        /// Es wird bewusst <em>nicht</em> in Teilmengen zerlegt, wenn eine Position
        /// über <see cref="OrderGuardPolicy.MaxQuantity"/> liegt: eine still zerlegte
        /// Schliessung wäre eine Orderentscheidung, die niemand getroffen hat. Die
        /// Grenze wird gemeldet, der Betreiber hebt sie an oder lässt es.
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

                // Kennung aus dem Inhalt, nicht aus der Uhr: ein zweiter Klick auf
                // „Flatten" bei unveränderter Position ergibt dieselbe Kennung und
                // wird als Doppel erkannt, statt die Position zweimal zu schliessen.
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

                // Vorschau, nicht Entscheidung: ein Plan darf keine Kennung verbrauchen,
                // sonst wäre seine eigene Ausführung ein Doppel.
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
        /// Plan ausführen: erlaubte Schliessungen senden, Stornos melden.
        /// </summary>
        /// <remarks>
        /// Stornos werden gezählt, aber hier nicht gesendet — der Host muss sie über
        /// seine eigene Cancel-API absetzen (die Wache sitzt im Submit). Wer das
        /// verwechselt, sieht <see cref="FlattenExecution.Cancelled"/> als Absicht,
        /// nicht als Beleg.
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
