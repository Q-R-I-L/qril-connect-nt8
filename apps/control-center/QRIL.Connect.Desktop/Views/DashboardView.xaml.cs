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
        Health health = await agent.GetHealthAsync(cancellation).ConfigureAwait(true);

        // Connection: the agent answered, so the agent is there. NT8 is a separate question and
        // this API cannot answer it — that stays a note, not an implied green pill.
        ConnectionValue.Text = Get("Connection.Connected");
        ConnectionNote.Text = $"{health.Tool} {health.Version}";

        // Exports: the queue's own count, split by the states the agent reports.
        int queued = jobs.Count(job => string.Equals(job.State, "QUEUED", StringComparison.Ordinal));
        int running = jobs.Count(job => string.Equals(job.State, "RUNNING", StringComparison.Ordinal));
        ExportsValue.Text = jobs.Count.ToString("N0", CultureInfo.CurrentCulture);
        ExportsNote.Text = jobs.Count == 0
            ? "—"
            : $"{Get("Dashboard.JobsQueued")} {queued:N0} · {Get("Dashboard.JobsRunning")} {running:N0}";

        // Datasets and health.
        DatasetsValue.Text = datasets.Count.ToString("N0", CultureInfo.CurrentCulture);
        int pass = datasets.Count(row => string.Equals(row.QualityStatus, "PASS", StringComparison.Ordinal));
        int fail = datasets.Count(row => string.Equals(row.QualityStatus, "FAIL", StringComparison.Ordinal));
        int unknown = datasets.Count(row => string.Equals(row.QualityStatus, "UNKNOWN", StringComparison.Ordinal));
        int never = datasets.Count - pass - fail - unknown;
        DatasetsNote.Text = datasets.Count == 0
            ? "—"
            : $"{Get("Common.Quality")}: {pass:N0} / {fail:N0} / {unknown:N0}";

        // The headline is the worst verdict that exists, never an average: one FAIL is not
        // "mostly healthy". A dataset that was never validated is not PASS either.
        (string value, string brush) = datasets.Count == 0
            ? ("—", "Brush.fg.muted")
            : fail > 0
                ? (Get("Dashboard.QualityFail"), "Brush.bad.fg")
                : unknown > 0 || never > 0
                    ? (Get("State.Unknown"), "Brush.unknown.fg")
                    : (Get("Dashboard.QualityPass"), "Brush.ok.fg");
        HealthValue.Text = value;
        HealthValue.Foreground = (Brush)FindResource(brush);
        HealthNote.Text = datasets.Count == 0
            ? "—"
            : never > 0
                ? $"{Get("Common.NotValidated")}: {never:N0}"
                : $"{pass:N0} / {fail:N0} / {unknown:N0}";

        DatasetGrid.ItemsSource = datasets;
        EmptyNote.Visibility = datasets.Count == 0 ? Visibility.Visible : Visibility.Collapsed;
        RenderActivity(jobs);

        SourceNote.Text = $"{_client().BaseAddress}";
    }

    /// <summary>
    /// The activity feed: one block per job, newest first, with what the agent recorded. A job is
    /// listed by its state, not by an icon that would have to guess how it ended.
    /// </summary>
    private void RenderActivity(IReadOnlyList<JobRow> jobs)
    {
        ActivityList.Children.Clear();
        ActivityEmpty.Visibility = jobs.Count == 0 ? Visibility.Visible : Visibility.Collapsed;

        foreach (JobRow job in jobs.OrderByDescending(row => row.CreatedUtcUs ?? 0).Take(8))
        {
            var panel = new StackPanel { Margin = new Thickness(0, 0, 0, 10) };

            var head = new StackPanel { Orientation = Orientation.Horizontal };
            head.Children.Add(new TextBlock
            {
                Text = job.State,
                FontSize = (double)FindResource("Font.Size.Small"),
                FontWeight = (FontWeight)FindResource("Font.Weight.SemiBold"),
                Foreground = (Brush)FindResource(StateBrush(job.State)),
                VerticalAlignment = VerticalAlignment.Center,
            });
            head.Children.Add(new TextBlock
            {
                Text = "  " + job.CreatedLocal,
                FontSize = (double)FindResource("Font.Size.Tiny"),
                Foreground = (Brush)FindResource("Brush.fg.muted"),
                VerticalAlignment = VerticalAlignment.Center,
            });
            panel.Children.Add(head);

            panel.Children.Add(new TextBlock
            {
                Text = $"{job.JobId} · {job.Kind} · {job.Out ?? "—"}",
                FontSize = (double)FindResource("Font.Size.Tiny"),
                FontFamily = (FontFamily)FindResource("Font.Mono"),
                Foreground = (Brush)FindResource("Brush.fg.secondary"),
                TextTrimming = TextTrimming.CharacterEllipsis,
            });

            if (!string.IsNullOrWhiteSpace(job.Error))
            {
                panel.Children.Add(new TextBlock
                {
                    Text = job.Error,
                    FontSize = (double)FindResource("Font.Size.Tiny"),
                    Foreground = (Brush)FindResource("Brush.bad.fg"),
                    TextWrapping = TextWrapping.Wrap,
                });
            }

            ActivityList.Children.Add(panel);
        }
    }

    private static string StateBrush(string state) => state switch
    {
        "COMPLETE" => "Brush.ok.fg",
        "FAILED" => "Brush.bad.fg",
        "CANCELLED" or "INTERRUPTED" or "PARTIAL" => "Brush.warn.fg",
        "RUNNING" or "QUEUED" => "Brush.accent.text",
        _ => "Brush.fg.secondary",
    };

    private static string Get(string key) => (string)Application.Current.FindResource(key);
}
