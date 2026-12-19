using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Controls;
using QRIL.Connect.Desktop.Services;

namespace QRIL.Connect.Desktop.Views;

public partial class FactsView : UserControl, IPage
{
    private readonly Func<AgentClient> _client;
    private readonly string _language;
    private readonly Func<AgentClient, CancellationToken, Task<IReadOnlyList<FactRow>>>? _source;

    /// <param name="source">
    /// Optional: the rows this page owes the operator beyond liveness — the doctor's lines on
    /// Health, the pairing record on QRIL. A page that states facts from the agent uses this;
    /// nothing is computed in the window.
    /// </param>
    public FactsView(
        Func<AgentClient> client,
        string headingKey,
        string language,
        Func<AgentClient, CancellationToken, Task<IReadOnlyList<FactRow>>>? source = null,
        string footerKey = "Settings.ReadOnly")
    {
        InitializeComponent();
        _client = client;
        _language = language;
        _source = source;
        Heading.Text = (string)FindResource(headingKey);
        Footer.Text = (string)FindResource(footerKey);
    }

    /// <summary>The text for a key; if it is missing, the key stays visible (no empty placeholder).</summary>
    private string Translate(string key)
    {
        return TryFindResource(key) as string ?? key;
    }

    public async Task RefreshAsync(CancellationToken cancellation = default)
    {
        AgentClient agent = _client();
        Health health = await agent.GetHealthAsync(cancellation).ConfigureAwait(true);

        var facts = new List<FactRow>
        {
            // Every row states where the value comes from: the API, a local file, or the clock.
            new("Connection.Agent", agent.BaseAddress.ToString(), "/v1/health"),
            new("App.Version", $"{health.Tool} {health.Version}", health.Status),
            new("Developer.Token", AgentClient.TokenFilePath(), "read from this file; never displayed"),
            new("Settings.Language", _language, "en is the default and ships alone"),
            new(
                "Common.LastUpdated",
                DateTimeOffset.Now.ToString("yyyy-MM-dd HH:mm:ss zzz", CultureInfo.InvariantCulture),
                TimeZoneInfo.Local.Id),
        };

        if (_source is not null)
        {
            facts.AddRange(await _source(agent, cancellation).ConfigureAwait(true));
        }

        // The rows carry resource keys, not sentences: `FactRow` is a data contract between
        // loader and view, and a loader should not need to know about translation. Translation
        // happens here, once, with the key as fallback — a missing translation then shows the
        // key instead of an empty row.
        FactList.ItemsSource = facts
            .Select(row => row with { Label = Translate(row.Label) })
            .ToList();
    }
}
