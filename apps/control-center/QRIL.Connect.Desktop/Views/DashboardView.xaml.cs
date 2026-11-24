using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using QRIL.Connect.Desktop.Services;

namespace QRIL.Connect.Desktop.Views;

public partial class DashboardView : UserControl, IPage
{
    private readonly Func<AgentClient> _client;

    public DashboardView(Func<AgentClient> client)
    {
        InitializeComponent();
        _client = client;
    }

    public async Task RefreshAsync(CancellationToken cancellation = default)
    {
        AgentClient agent = _client();
        IReadOnlyList<DatasetRow> datasets = await agent.GetDatasetsAsync(cancellation).ConfigureAwait(true);
        IReadOnlyList<JobRow> jobs = await agent.GetJobsAsync(cancellation).ConfigureAwait(true);

        DatasetsValue.Text = datasets.Count.ToString("N0");
        PassValue.Text = Count(datasets, "PASS");
        FailValue.Text = Count(datasets, "FAIL");
        UnknownValue.Text = Count(datasets, "UNKNOWN");
        RunningValue.Text = jobs.Count(job => string.Equals(job.State, "RUNNING", StringComparison.Ordinal))
            .ToString("N0");

        DatasetGrid.ItemsSource = datasets;
        EmptyNote.Visibility = datasets.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
    }

    /// <summary>
    /// A dataset that was never validated is counted separately from UNKNOWN, and both stay '—'
    /// when there are no datasets at all: a zero would read as "checked, nothing found".
    /// </summary>
    private static string Count(IReadOnlyList<DatasetRow> datasets, string status)
    {
        int count = datasets.Count(row => string.Equals(row.QualityStatus, status, StringComparison.Ordinal));
        return datasets.Count == 0 ? "—" : count.ToString("N0");
    }
}
