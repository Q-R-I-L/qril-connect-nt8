using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using QRIL.Connect.Desktop.Services;

namespace QRIL.Connect.Desktop.Views;

/// <summary>
/// The quote monitor: one snapshot per request, judged by the agent.
/// </summary>
/// <remarks>
/// Two rules this page keeps:
/// <list type="bullet">
/// <item>No timer. An auto-refresh would turn a snapshot product into something that looks live,
/// and the delivery path is not live (§24.4). The operator asks, and the page says how old the
/// answer was when it was taken.</item>
/// <item>The verdict comes from the agent, not from this window's clock. The same snapshot must be
/// judged the same way on two machines; a local computation would make it depend on where the
/// window runs.</item>
/// </list>
/// </remarks>
public partial class QuotesView : UserControl, IPage
{
    private readonly Func<AgentClient> _client;

    public QuotesView(Func<AgentClient> client)
    {
        InitializeComponent();
        _client = client;
        ShowVerdict("UNKNOWN", "—");
        FactList.ItemsSource = new List<FactRow>();
        QuoteError.Visibility = Visibility.Visible;
        QuoteError.Text = (string)FindResource("Quotes.NoStream");
    }

    /// <summary>Nothing is read on arrival: a quote needs an instrument, and asking for one would
    /// mean inventing it. The page states that instead of showing an empty grid.</summary>
    public Task RefreshAsync(CancellationToken cancellation = default) => Task.CompletedTask;

    private async void OnReadClicked(object sender, RoutedEventArgs e)
    {
        string instrument = InstrumentBox.Text.Trim();
        string contract = ContractBox.Text.Trim();
        if (instrument.Length == 0 || contract.Length == 0)
        {
            QuoteError.Visibility = Visibility.Visible;
            QuoteError.Text = (string)FindResource("Error.UnknownState");
            return;
        }

        if (!double.TryParse(MaxAgeBox.Text.Trim(), NumberStyles.Float, CultureInfo.InvariantCulture, out double maxAge)
            || maxAge <= 0)
        {
            QuoteError.Visibility = Visibility.Visible;
            QuoteError.Text = (string)FindResource("Error.UnknownState");
            return;
        }

        ReadButton.IsEnabled = false;
        try
        {
            AgentClient agent = _client();
            QuoteSnapshot snapshot = await agent.GetQuoteAsync(instrument, contract, maxAge).ConfigureAwait(true);
            ShowVerdict(snapshot.Verdict, snapshot.Verdict);

            var facts = new List<FactRow>
            {
                new("Common.Instrument", instrument, "/v1/quotes"),
                new("Common.Contract", contract, "/v1/quotes"),
                new("Quotes.Price", snapshot.Price is double price
                    ? price.ToString("N4", CultureInfo.CurrentCulture)
                    : "—", snapshot.Price is null ? "the agent reported no price" : "as reported by the add-on"),
                new("Quotes.Age", snapshot.AgeSeconds is double age
                    ? age.ToString("N1", CultureInfo.CurrentCulture)
                    : "—", $"max age {maxAge.ToString("N0", CultureInfo.CurrentCulture)} s"),
                new("Quotes.Taken", snapshot.TakenLocal ?? "—", "wire stamp, shown in this machine's zone"),
            };

            if (snapshot.Reason is not null)
            {
                facts.Add(new FactRow("Column.Verdict", snapshot.Verdict, snapshot.Reason));
            }

            FactList.ItemsSource = facts
                .Select(row => row with { Label = Translate(row.Label) })
                .ToList();
            QuoteError.Visibility = snapshot.Error is null ? Visibility.Collapsed : Visibility.Visible;
            QuoteError.Text = snapshot.Error ?? string.Empty;
        }
        catch (AgentException error)
        {
            ShowVerdict("UNKNOWN", "UNKNOWN");
            FactList.ItemsSource = new List<FactRow>();
            QuoteError.Visibility = Visibility.Visible;
            QuoteError.Text = error.Message;
        }
        finally
        {
            ReadButton.IsEnabled = true;
        }
    }

    /// <summary>Der Satz zu einem Key; fehlt er, bleibt der Key sichtbar.</summary>
    private string Translate(string key)
    {
        return TryFindResource(key) as string ?? key;
    }

    private void ShowVerdict(string verdict, string text)
    {
        (string styleKey, string foreground) = verdict switch
        {
            "FRESH" => ("Pill.Ok", "Brush.ok.onTint"),
            "STALE" => ("Pill.Warn", "Brush.warn.onTint"),
            _ => ("Pill.Unknown", "Brush.fg.secondary"),
        };
        VerdictPill.Style = (Style)FindResource(styleKey);
        VerdictText.Text = text;
        VerdictText.Foreground = (Brush)FindResource(foreground);
    }
}
