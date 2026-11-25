using System;
using System.Collections.Generic;
using System.Globalization;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Controls;
using QRIL.Connect.Desktop.Services;

namespace QRIL.Connect.Desktop.Views;

public partial class FactsView : UserControl, IPage
{
    private readonly Func<AgentClient> _client;
    private readonly string _language;

    public FactsView(Func<AgentClient> client, string headingKey, string language)
    {
        InitializeComponent();
        _client = client;
        _language = language;
        Heading.Text = (string)FindResource(headingKey);
        Footer.Text = (string)FindResource("Settings.ReadOnly");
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

        FactList.ItemsSource = facts;
    }
}
