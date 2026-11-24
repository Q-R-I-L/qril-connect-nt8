using System;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Controls;
using QRIL.Connect.Desktop.Services;

namespace QRIL.Connect.Desktop.Views;

public partial class HistoricalView : UserControl, IPage
{
    private readonly Func<AgentClient> _client;

    public HistoricalView(Func<AgentClient> client)
    {
        InitializeComponent();
        _client = client;
    }

    public async Task RefreshAsync(CancellationToken cancellation = default)
    {
        AgentClient agent = _client();
        DatasetGrid.ItemsSource = await agent.GetDatasetsAsync(cancellation).ConfigureAwait(true);
        JobGrid.ItemsSource = await agent.GetJobsAsync(cancellation).ConfigureAwait(true);
    }
}
