using System;
using System.Globalization;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using QRIL.Connect.Desktop.Services;

namespace QRIL.Connect.Desktop.Views;

/// <summary>
/// Order Management: a ticket that can always be judged, and can only be sent when the policy says
/// the order path is armed.
/// </summary>
/// <remarks>
/// The window decides nothing here. It sends the ticket, it shows the code the guard returned and
/// the guard's own sentences. The "Send" button is not disabled-but-present when the path is off —
/// it is absent, because a greyed button invites the question "how do I turn this on" and this page
/// is not the place that answers it (the policy file is).
/// </remarks>
public partial class OrdersView : UserControl, IPage
{
    private readonly Func<AgentClient> _client;
    private string _side = "BUY";
    private string _orderType = "MARKET";
    private bool _armed;
    private bool _busy;

    public OrdersView(Func<AgentClient> client)
    {
        InitializeComponent();
        _client = client;
    }

    public async Task RefreshAsync(CancellationToken cancellation = default)
    {
        AgentClient agent = _client();
        PolicyView policy = await agent.GetPolicyAsync(cancellation).ConfigureAwait(true);

        // `verdict` is the agent's sentence, and it starts with the state: "orders DISABLED",
        // "DRY-RUN", "ARMED" or "REFUSED". Only ARMED puts a send button on this page.
        _armed = policy.Verdict.StartsWith("ARMED", StringComparison.Ordinal);
        (string pill, string brush) = policy.Verdict.StartsWith("ARMED", StringComparison.Ordinal)
            ? ("Pill.Bad", "Brush.bad.onTint")
            : policy.Verdict.StartsWith("DRY-RUN", StringComparison.Ordinal)
                ? ("Pill.Info", "Brush.fg.primary")
                : policy.Verdict.StartsWith("REFUSED", StringComparison.Ordinal)
                    ? ("Pill.Bad", "Brush.bad.onTint")
                    : ("Pill.Unknown", "Brush.fg.secondary");
        VerdictPill.Style = (Style)FindResource(pill);
        VerdictText.Text = policy.Verdict;
        VerdictText.Foreground = (Brush)FindResource(brush);

        PolicyPath.Text = policy.Exists
            ? policy.Path
            : $"{policy.Path}  ({Get("Orders.NoPolicy")})";
        PolicyFacts.Text = string.Join(
            "   ·   ",
            new[]
            {
                $"enabled: {policy.Enabled}",
                $"dry_run: {policy.DryRun}",
                $"sim_only: {policy.SimOnly}",
                $"accounts: {(policy.Accounts.Count == 0 ? "—" : string.Join(", ", policy.Accounts))}",
            });

        PolicyProblems.Text = string.Join(Environment.NewLine, policy.Problems);
        PolicyProblems.Visibility = policy.Problems.Count == 0 ? Visibility.Collapsed : Visibility.Visible;

        SendButton.Visibility = _armed ? Visibility.Visible : Visibility.Collapsed;
        if (policy.Accounts.Count > 0 && string.IsNullOrWhiteSpace(AccountBox.Text))
        {
            AccountBox.Text = policy.Accounts[0];
        }
    }

    private void OnBuyClicked(object sender, RoutedEventArgs e) => SetSide("BUY");

    private void OnSellClicked(object sender, RoutedEventArgs e) => SetSide("SELL");

    private void SetSide(string side)
    {
        _side = side;
        BuyButton.Style = (Style)FindResource(side == "BUY" ? "Button.Primary" : "Button.Secondary");
        SellButton.Style = (Style)FindResource(side == "SELL" ? "Button.Primary" : "Button.Secondary");
    }

    private void OnMarketClicked(object sender, RoutedEventArgs e) => SetType("MARKET");

    private void OnLimitClicked(object sender, RoutedEventArgs e) => SetType("LIMIT");

    private void SetType(string orderType)
    {
        _orderType = orderType;
        bool limit = orderType == "LIMIT";
        MarketButton.Style = (Style)FindResource(limit ? "Button.Secondary" : "Button.Primary");
        LimitButton.Style = (Style)FindResource(limit ? "Button.Primary" : "Button.Secondary");
        // A price field that is editable for a market order invites a value that would be ignored.
        PriceBox.IsEnabled = limit;
        if (!limit)
        {
            PriceBox.Text = string.Empty;
        }
    }

    private async void OnPreviewClicked(object sender, RoutedEventArgs e) => await AskAsync(submit: false).ConfigureAwait(true);

    private async void OnSendClicked(object sender, RoutedEventArgs e) => await AskAsync(submit: true).ConfigureAwait(true);

    private async Task AskAsync(bool submit)
    {
        if (_busy || !TryReadTicket(out OrderTicket? ticket) || ticket is null)
        {
            return;
        }

        _busy = true;
        PreviewButton.IsEnabled = false;
        SendButton.IsEnabled = false;
        try
        {
            OrderDecision decision = await _client().PostOrderAsync(ticket, submit).ConfigureAwait(true);
            ShowDecision(decision, submit);
        }
        catch (AgentException error)
        {
            TicketNote.Text = error.Message;
            TicketNote.Visibility = Visibility.Visible;
        }
        finally
        {
            _busy = false;
            PreviewButton.IsEnabled = true;
            SendButton.IsEnabled = true;
        }
    }

    /// <summary>
    /// Read the ticket, or say what is missing. The numbers are parsed with the invariant culture:
    /// a quantity of "1,5" on a German system is a half lot, and a quantity of "1.5" is one and a
    /// half — the wire takes one of them, and the ticket has to agree with it.
    /// </summary>
    private bool TryReadTicket(out OrderTicket? ticket)
    {
        ticket = null;
        string account = AccountBox.Text.Trim();
        string instrument = InstrumentBox.Text.Trim();
        if (account.Length == 0 || instrument.Length == 0)
        {
            TicketNote.Text = Get("Export.NeedSource");
            TicketNote.Visibility = Visibility.Visible;
            return false;
        }

        if (!decimal.TryParse(QuantityBox.Text.Trim(), NumberStyles.Number, CultureInfo.InvariantCulture, out decimal quantity)
            || quantity <= 0)
        {
            TicketNote.Text = Get("Orders.Quantity");
            TicketNote.Visibility = Visibility.Visible;
            return false;
        }

        decimal? price = null;
        if (_orderType == "LIMIT")
        {
            if (!decimal.TryParse(PriceBox.Text.Trim(), NumberStyles.Number, CultureInfo.InvariantCulture, out decimal parsed)
                || parsed <= 0)
            {
                TicketNote.Text = Get("Orders.Price");
                TicketNote.Visibility = Visibility.Visible;
                return false;
            }

            price = parsed;
        }

        ticket = new OrderTicket(
            Account: account,
            Instrument: instrument,
            Side: _side,
            Quantity: quantity,
            OrderType: _orderType,
            LimitPrice: price,
            // The id is minted here, once per click, so a double click cannot become two orders:
            // the guard refuses the second use of the same id.
            ClientOrderId: "qrc-win-" + Guid.NewGuid().ToString("n")[..12]);
        TicketNote.Visibility = Visibility.Collapsed;
        return true;
    }

    private void ShowDecision(OrderDecision decision, bool submit)
    {
        (string pill, string brush) = decision.Code switch
        {
            "ALLOWED" => ("Pill.Ok", "Brush.ok.onTint"),
            "DRY_RUN" => ("Pill.Info", "Brush.fg.primary"),
            "NO_ORDER_SERVICE" => ("Pill.Bad", "Brush.bad.onTint"),
            _ => decision.Allowed ? ("Pill.Info", "Brush.fg.primary") : ("Pill.Bad", "Brush.bad.onTint"),
        };
        DecisionPill.Style = (Style)FindResource(pill);
        DecisionCode.Text = decision.Code;
        DecisionCode.Foreground = (Brush)FindResource(brush);

        DecisionReasons.Text = decision.Reasons.Count == 0
            ? (decision.Code == "DRY_RUN" ? Get("State.Success") : string.Empty)
            : string.Join(Environment.NewLine, decision.Reasons);

        bool unknown = submit && decision.Code == "NO_ORDER_SERVICE";
        DecisionResult.Text = unknown
            ? $"{Get("Orders.UnknownSend")}  {decision.ResultDetail}"
            : decision.ResultDetail ?? string.Empty;
        DecisionResult.Visibility = string.IsNullOrWhiteSpace(DecisionResult.Text)
            ? Visibility.Collapsed
            : Visibility.Visible;
        DecisionResult.Foreground = (Brush)FindResource(unknown ? "Brush.bad.fg" : "Brush.fg.muted");
    }

    private static string Get(string key) => (string)Application.Current.FindResource(key);
}
