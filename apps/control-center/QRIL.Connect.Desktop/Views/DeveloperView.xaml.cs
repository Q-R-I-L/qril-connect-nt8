using System;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Controls;
using QRIL.Connect.Desktop.Services;

namespace QRIL.Connect.Desktop.Views;

public partial class DeveloperView : UserControl, IPage
{
    private readonly Func<AgentClient> _client;

    public DeveloperView(Func<AgentClient> client)
    {
        InitializeComponent();
        _client = client;
    }

    public async Task RefreshAsync(CancellationToken cancellation = default)
    {
        PathGrid.ItemsSource = await _client().GetApiPathsAsync(cancellation).ConfigureAwait(true);
    }
}
