using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using QRIL.Connect.Desktop.Services;

namespace QRIL.Connect.Desktop.Views;

public partial class IntegrityView : UserControl, IPage
{
    private sealed record VerdictRow(string Dataset, string Verdict, string Cells, string Failing, string Findings);

    private readonly Func<AgentClient> _client;

    public IntegrityView(Func<AgentClient> client)
    {
        InitializeComponent();
        _client = client;
    }

    public async Task RefreshAsync(CancellationToken cancellation = default)
    {
        AgentClient agent = _client();
        IReadOnlyList<DatasetRow> datasets = await agent.GetDatasetsAsync(cancellation).ConfigureAwait(true);

        var rows = new List<VerdictRow>();
        int unvalidated = 0;
        foreach (DatasetRow dataset in datasets)
        {
            QualitySummary? quality = await agent.GetQualityAsync(dataset.Name, cancellation).ConfigureAwait(true);
            if (quality is null)
            {
                // "not validated" is a state, not a zero-row: it keeps its own column value.
                unvalidated++;
                rows.Add(new VerdictRow(dataset.Name, "—", "—", "—", "—"));
                continue;
            }

            rows.Add(new VerdictRow(
                dataset.Name,
                quality.Status ?? "UNKNOWN",
                Show(quality.CellsTotal),
                Show(quality.CellsFail),
                Show(quality.FindingsTotal)));
        }

        VerdictGrid.ItemsSource = rows;
        NoteText.Visibility = unvalidated > 0 ? Visibility.Visible : Visibility.Collapsed;
    }

    private static string Show(int? value) => value?.ToString("N0") ?? "—";
}
