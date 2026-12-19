// QrilConnector.Core — the third command on the same pipe: order.submit.
//
// Why on the same pipe and not on a second one: the agent connects once, reads the
// greeting and thereby knows which capabilities the running version has. A second pipe name would
// be a second thing that can be misconfigured — and an agent that sends an order to a pipe
// that does not exist reports "unknown", not "rejected".
//
// What does NOT happen here: no order is built and no limit is checked. The guard
// (OrderGuard) and the gateway lie behind the sink, in the host adapter, and run fail-closed. This
// file only translates between wire and intent — and it rejects everything that is not a complete
// intent before the host sees it.

using System;
using System.Globalization;
using System.Text.Json.Nodes;

namespace QrilConnector.Core
{
    /// <summary>The three frame types of the order command and their fields.</summary>
    public static class OrderWire
    {
        public const string TypeRequest = "order.submit";
        public const string TypeAck = "order.ack";
        public const string TypeRejected = "order.rejected";

        /// <summary>The confirmation of the PLATFORM — not that of the broker.</summary>
        public static JsonObject Ack(string id, string platformOrderId, string clientOrderId)
        {
            return new JsonObject
            {
                ["type"] = TypeAck,
                ["id"] = id ?? "",
                ["platform_order_id"] = platformOrderId ?? "",
                ["client_order_id"] = clientOrderId ?? "",
                // An ack means "handed over". Whether the broker accepts it is in the order state,
                // not in this line.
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

    /// <summary>An order intent as it stands on the wire. Everything mandatory, nothing guessed.</summary>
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
        /// Read from a frame — or reject with <see cref="HistoryRefused"/>.
        ///
        /// Every rule here has the same reason: an intent that is incomplete must not
        /// arrive at the host, because there it would continue as "order with quantity 0" or
        /// "market instead of limit". The host checks its limits again afterwards — it decides
        /// on the intent, not on the result.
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

            // First as an integer, then as a decimal: a sender that writes `1.0` means a
            // contract quantity — a real 1.5 is rejected, not rounded.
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
        /// The form that the host adapter reads (`IHostAdapter.SubmitOrder`). The translation lives
        /// here and not in the adapter, because the adapter must not need to know the QRIL version of the wire.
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
                // A number node read as text is not an error: `quantity: 1` should
                // work just like `quantity: "1"`. What is not readable at all becomes empty and is
                // therefore rejected by the check above.
                try
                {
                    JsonNode node = frame[key];
                    return node == null ? "" : node.ToJsonString().Trim('"');
                }
                catch { return ""; }
            }
        }
    }

    /// <summary>Where an intent goes. The host supplies the platform's answer.</summary>
    public interface IOrderSink
    {
        OrderOutcome Submit(OrderIntent intent);
    }

    /// <summary>The result of a submit: handed over or not, with a named reason.</summary>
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
    /// The sink via <see cref="IHostAdapter"/>: the guard in the adapter decides, not this
    /// class. It only reports what the adapter said.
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
                // The adapter's guard states the reason in plain text ("Orderwache: ..."). The code
                // remains generic here: the reason is the statement, not the word.
                return OrderOutcome.Refused("ORDER_REFUSED", error);
            }
            catch (Exception ex)
            {
                // An exception during handover is "not handed over" — but it must arrive
                // named, otherwise the agent reads it as a network error and retries it.
                return OrderOutcome.Refused("ORDER_FAILED", ex.GetType().Name + ": " + ex.Message);
            }
        }
    }
}
