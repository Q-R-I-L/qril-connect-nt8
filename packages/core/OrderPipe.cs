// QrilConnector.Core — der dritte Befehl auf demselben Rohr: order.submit.
//
// Warum auf demselben Rohr und nicht auf einem zweiten: der Agent verbindet einmal, liest den
// Gruss und weiss damit, welche Faehigkeiten die laufende Fassung hat. Ein zweiter Rohrname waere
// eine zweite Sache, die man falsch konfigurieren kann — und ein Agent, der eine Order an ein Rohr
// schickt, das es nicht gibt, meldet "unbekannt", nicht "abgelehnt".
//
// Was hier NICHT passiert: es wird keine Order gebaut und keine Grenze geprueft. Die Wache
// (OrderGuard) und das Gateway liegen hinter dem Sink, im Host-Adapter, und laufen fail-closed. Diese
// Datei uebersetzt nur zwischen Draht und Absicht — und sie lehnt alles ab, was keine vollstaendige
// Absicht ist, bevor der Host sie sieht.

using System;
using System.Globalization;
using System.Text.Json.Nodes;

namespace QrilConnector.Core
{
    /// <summary>Die drei Rahmentypen des Order-Befehls und ihre Felder.</summary>
    public static class OrderWire
    {
        public const string TypeRequest = "order.submit";
        public const string TypeAck = "order.ack";
        public const string TypeRejected = "order.rejected";

        /// <summary>Die Bestaetigung der PLATTFORM — nicht die des Brokers.</summary>
        public static JsonObject Ack(string id, string platformOrderId, string clientOrderId)
        {
            return new JsonObject
            {
                ["type"] = TypeAck,
                ["id"] = id ?? "",
                ["platform_order_id"] = platformOrderId ?? "",
                ["client_order_id"] = clientOrderId ?? "",
                // Ein Ack heisst "uebergeben". Ob der Broker sie annimmt, steht im Orderzustand,
                // nicht in dieser Zeile.
                ["detail"] = "handed to the platform; the broker's answer follows as an order state"
            };
        }

        public static JsonObject Rejected(string id, string code, string detail)
        {
            return new JsonObject
            {
                ["type"] = TypeRejected,
                ["id"] = id ?? "",
                ["code"] = string.IsNullOrEmpty(code) ? "REFUSED" : code,
                ["detail"] = detail ?? ""
            };
        }
    }

    /// <summary>Eine Orderabsicht, so wie sie auf dem Draht steht. Alles Pflicht, nichts geraten.</summary>
    public sealed class OrderIntent
    {
        public string AccountId = "";
        public string InstrumentId = "";
        public string Contract = "";
        public string Side = "";
        public int Quantity;
        public string OrderType = "";
        public decimal? LimitPrice;
        public decimal? StopPrice;
        public string ClientOrderId = "";
        public string TimeInForce = "DAY";

        /// <summary>
        /// Aus einem Rahmen lesen — oder mit <see cref="HistoryRefused"/> ablehnen.
        ///
        /// Jede Regel hier hat denselben Grund: eine Absicht, die unvollstaendig ist, darf nicht
        /// beim Host ankommen, weil sie dort als "Order mit Menge 0" oder "Market statt Limit"
        /// weiterlaufen wuerde. Der Host prueft seine Grenzen danach noch einmal — er entscheidet
        /// ueber die Absicht, nicht ueber das Ergebnis.
        /// </summary>
        public static OrderIntent FromFrame(JsonObject frame)
        {
            if (frame == null) throw new HistoryRefused("BAD_REQUEST", "order frame is not a JSON object");

            var intent = new OrderIntent
            {
                AccountId = Text(frame, "account"),
                InstrumentId = Text(frame, "instrument"),
                Contract = Text(frame, "contract"),
                Side = Text(frame, "side").ToUpperInvariant(),
                OrderType = Text(frame, "order_type").ToUpperInvariant(),
                ClientOrderId = Text(frame, "client_order_id"),
                TimeInForce = Text(frame, "time_in_force").ToUpperInvariant()
            };
            if (intent.TimeInForce.Length == 0) intent.TimeInForce = "DAY";
            if (intent.OrderType.Length == 0) intent.OrderType = "MARKET";

            if (intent.AccountId.Length == 0)
                throw new HistoryRefused("BAD_REQUEST", "an order needs an account");
            if (intent.InstrumentId.Length == 0)
                throw new HistoryRefused("BAD_REQUEST", "an order needs an instrument");
            if (intent.Side != "BUY" && intent.Side != "SELL")
                throw new HistoryRefused("BAD_REQUEST", "side must be BUY or SELL, got '" + intent.Side + "'");
            if (intent.ClientOrderId.Length == 0)
                throw new HistoryRefused("BAD_REQUEST", "an order needs a client_order_id; without one it cannot be found again");

            switch (intent.OrderType)
            {
                case "MARKET":
                case "LIMIT":
                case "STOP":
                case "STOP_LIMIT":
                    break;
                default:
                    throw new HistoryRefused("BAD_REQUEST", "order_type must be MARKET, LIMIT, STOP or STOP_LIMIT");
            }

            // Zuerst ganzzahlig, dann als Dezimalzahl: ein Sender, der `1.0` schreibt, meint eine
            // Kontraktzahl — ein echtes 1.5 wird abgelehnt, nicht gerundet.
            int quantity;
            string rohMenge = Text(frame, "quantity");
            if (!int.TryParse(rohMenge, NumberStyles.Integer, CultureInfo.InvariantCulture, out quantity))
            {
                decimal dezimal;
                if (!decimal.TryParse(rohMenge, NumberStyles.Float, CultureInfo.InvariantCulture, out dezimal)
                    || dezimal != decimal.Truncate(dezimal))
                    throw new HistoryRefused("BAD_REQUEST", "quantity must be a positive integer; a fractional futures quantity is not supported");
                quantity = (int)dezimal;
            }
            if (quantity <= 0)
                throw new HistoryRefused("BAD_REQUEST", "quantity must be a positive integer; a fractional futures quantity is not supported");
            intent.Quantity = quantity;

            if (intent.OrderType == "LIMIT" || intent.OrderType == "STOP_LIMIT")
            {
                decimal limit;
                if (!decimal.TryParse(Text(frame, "limit_price"), NumberStyles.Float, CultureInfo.InvariantCulture, out limit)
                    || limit <= 0m)
                    throw new HistoryRefused("BAD_REQUEST", "a " + intent.OrderType + " order needs a positive limit_price");
                intent.LimitPrice = limit;
            }

            if (intent.OrderType == "STOP" || intent.OrderType == "STOP_LIMIT")
            {
                decimal stop;
                if (!decimal.TryParse(Text(frame, "stop_price"), NumberStyles.Float, CultureInfo.InvariantCulture, out stop)
                    || stop <= 0m)
                    throw new HistoryRefused("BAD_REQUEST", "a " + intent.OrderType + " order needs a positive stop_price");
                intent.StopPrice = stop;
            }

            return intent;
        }

        /// <summary>
        /// Die Form, die der Host-Adapter liest (`IHostAdapter.SubmitOrder`). Die Uebersetzung steht
        /// hier und nicht im Adapter, weil der Adapter die QRIL-Fassung des Drahtes nicht kennen muss.
        /// </summary>
        public JsonObject ToHostFrame()
        {
            var frame = new JsonObject
            {
                ["account_id"] = AccountId,
                ["instrument_id"] = InstrumentId,
                ["side"] = Side,
                ["qty"] = Quantity.ToString(CultureInfo.InvariantCulture),
                ["order_type"] = OrderType,
                ["client_order_id"] = ClientOrderId,
                ["time_in_force"] = TimeInForce
            };
            if (Contract.Length > 0) frame["contract"] = Contract;
            if (LimitPrice.HasValue)
                frame["price"] = LimitPrice.Value.ToString(CultureInfo.InvariantCulture);
            if (StopPrice.HasValue)
                frame["stop"] = StopPrice.Value.ToString(CultureInfo.InvariantCulture);
            return frame;
        }

        private static string Text(JsonObject frame, string key)
        {
            try
            {
                JsonNode node = frame[key];
                return node == null ? "" : (node.GetValue<string>() ?? "").Trim();
            }
            catch
            {
                // Ein Zahlenknoten, der als Text gelesen wird, ist kein Fehler: `quantity: 1` soll
                // genauso gehen wie `quantity: "1"`. Was gar nicht lesbar ist, wird leer und damit
                // von der Pruefung oben abgelehnt.
                try
                {
                    JsonNode node = frame[key];
                    return node == null ? "" : node.ToJsonString().Trim('"');
                }
                catch { return ""; }
            }
        }
    }

    /// <summary>Wohin eine Absicht geht. Der Host liefert die Antwort der Plattform.</summary>
    public interface IOrderSink
    {
        OrderOutcome Submit(OrderIntent intent);
    }

    /// <summary>Das Ergebnis eines Submit: uebergeben oder nicht, mit einem benannten Grund.</summary>
    public sealed class OrderOutcome
    {
        public bool Accepted;
        public string PlatformOrderId = "";
        public string Code = "";
        public string Detail = "";

        public static OrderOutcome Ok(string platformOrderId)
        {
            return new OrderOutcome { Accepted = true, PlatformOrderId = platformOrderId ?? "" };
        }

        public static OrderOutcome Refused(string code, string detail)
        {
            return new OrderOutcome { Accepted = false, Code = code, Detail = detail ?? "" };
        }
    }

    /// <summary>
    /// Der Sink ueber <see cref="IHostAdapter"/>: die Wache im Adapter entscheidet, nicht diese
    /// Klasse. Sie meldet nur, was der Adapter gesagt hat.
    /// </summary>
    public sealed class HostOrderSink : IOrderSink
    {
        private readonly IHostAdapter _host;

        public HostOrderSink(IHostAdapter host)
        {
            _host = host ?? throw new ArgumentNullException(nameof(host));
        }

        public OrderOutcome Submit(OrderIntent intent)
        {
            if (intent == null) return OrderOutcome.Refused("BAD_REQUEST", "no intent");
            try
            {
                string platformOrderId;
                string error;
                bool ok = _host.SubmitOrder(intent.ToHostFrame(), out platformOrderId, out error);
                if (ok) return OrderOutcome.Ok(platformOrderId);
                // Die Wache des Adapters nennt den Grund im Klartext ("Orderwache: ..."). Der Code
                // bleibt hier allgemein: der Grund ist die Aussage, nicht das Wort.
                return OrderOutcome.Refused("ORDER_REFUSED", error);
            }
            catch (Exception ex)
            {
                // Eine Ausnahme beim Uebergeben ist "nicht uebergeben" — aber sie muss benannt
                // ankommen, sonst liest der Agent sie als Netzwerkfehler und wiederholt sie.
                return OrderOutcome.Refused("ORDER_FAILED", ex.GetType().Name + ": " + ex.Message);
            }
        }
    }
}
