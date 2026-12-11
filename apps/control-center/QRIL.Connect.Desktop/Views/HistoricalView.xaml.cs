using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Threading;
using QRIL.Connect.Desktop.Services;

namespace QRIL.Connect.Desktop.Views;

/// <summary>
/// The export studio: one form that queues a real job, and the queue with the two actions the agent
/// offers (stop, resume).
/// </summary>
/// <remarks>
/// Three rules this page keeps, all of them from the order's §4 and §8:
/// <list type="bullet">
/// <item>No invented progress. The agent reports partitions and rows written *and* how many
/// partitions the run will write, so "2 / 3 (67 %)" is a count over a count. An ETA would need a
/// throughput this page does not have, so there is none.</item>
/// <item>The source list comes from the agent, not from a Windows file dialog. The data lives on
/// the machine that runs the agent, and a path picked in a dialog on this machine may not exist
/// there — the failure would surface as "source does not exist" after the click, which is a worse
/// answer than a list of what is actually there.</item>
/// <item>A rejection is shown as the agent's own sentence. This page never translates
/// "already holds a COMPLETE dataset" into "export failed".</item>
/// </list>
/// </remarks>
public partial class HistoricalView : UserControl, IPage
{
    private readonly Func<AgentClient> _client;
    private readonly DispatcherTimer _poll;
    private bool _loading;

    public HistoricalView(Func<AgentClient> client)
    {
        InitializeComponent();
        _client = client;
        _poll = new DispatcherTimer { Interval = TimeSpan.FromSeconds(2) };
        _poll.Tick += async (_, _) => await PollAsync().ConfigureAwait(true);
        Unloaded += (_, _) => _poll.Stop();
    }

    public async Task RefreshAsync(CancellationToken cancellation = default)
    {
        AgentClient agent = _client();
        DatasetGrid.ItemsSource = await agent.GetDatasetsAsync(cancellation).ConfigureAwait(true);
        IReadOnlyList<JobRow> jobs = await agent.GetJobsAsync(cancellation).ConfigureAwait(true);
        JobGrid.ItemsSource = jobs;

        Health health = await agent.GetHealthAsync(cancellation).ConfigureAwait(true);
        WorkerNote.Text = Get("Export.WorkerOff");
        WorkerNote.Visibility = health.Worker ? Visibility.Collapsed : Visibility.Visible;

        if (JobGrid.SelectedItem is null && jobs.Count > 0)
        {
            JobGrid.SelectedItem = jobs[0];
        }
        else if (JobGrid.SelectedItem is JobRow selected)
        {
            ShowJob(jobs.FirstOrDefault(row => row.JobId == selected.JobId) ?? selected);
        }
        else
        {
            ShowJob(null);
        }

        bool live = jobs.Any(job => job.State is "QUEUED" or "RUNNING");
        if (live && !_poll.IsEnabled)
        {
            _poll.Start();
        }
        else if (!live)
        {
            _poll.Stop();
        }
    }

    private async Task PollAsync()
    {
        try
        {
            await RefreshAsync().ConfigureAwait(true);
        }
        catch (AgentException)
        {
            // The shell renders the failure on the next explicit refresh; a poll that throws into
            // the dispatcher would take the window down for a blip.
            _poll.Stop();
        }
    }

    // ── form ────────────────────────────────────────────────────────────────

    private async void OnLoadSourcesClicked(object sender, RoutedEventArgs e)
    {
        SourceList.Children.Clear();
        SourcesNote.Visibility = Visibility.Collapsed;
        try
        {
            string? directory = string.IsNullOrWhiteSpace(SourceDirBox.Text) ? null : SourceDirBox.Text.Trim();
            IReadOnlyList<SourceFile> sources = await _client().GetSourcesAsync(directory).ConfigureAwait(true);
            if (sources.Count == 0)
            {
                SourcesNote.Text = Get("Export.NoSources");
                SourcesNote.Visibility = Visibility.Visible;
                return;
            }

            foreach (SourceFile source in sources)
            {
                var button = new Button
                {
                    Style = (Style)FindResource("Button.Secondary"),
                    Content = $"{source.Name}  ·  {source.SizeBytes / 1024.0:N0} kB",
                    Tag = source.Path,
                    Margin = new Thickness(0, 0, 6, 6),
                };
                // Named for a screen reader and for the tooltip: the file name, not the byte count.
                button.ToolTip = source.Path;
                System.Windows.Automation.AutomationProperties.SetName(button, source.Name);
                button.Click += (_, _) =>
                {
                    SourceBox.Text = source.Path;
                    if (string.IsNullOrWhiteSpace(DatasetBox.Text))
                    {
                        // A default the user may overwrite: the file's own name, without the suffix.
                        string stem = System.IO.Path.GetFileNameWithoutExtension(source.Name);
                        DatasetBox.Text = stem;
                    }
                };
                SourceList.Children.Add(button);
            }
        }
        catch (AgentException error)
        {
            SourcesNote.Text = error.Message;
            SourcesNote.Visibility = Visibility.Visible;
        }
    }

    private async void OnRefreshClicked(object sender, RoutedEventArgs e)
    {
        try
        {
            await RefreshAsync().ConfigureAwait(true);
        }
        catch (AgentException error)
        {
            Report(error.Message, isError: true);
        }
    }

    private void OnKindBarsClicked(object sender, RoutedEventArgs e) => SetKind("bars");

    private void OnKindTicksClicked(object sender, RoutedEventArgs e) => SetKind("ticks");

    /// <summary>
    /// A field, not a comparison of styles: two `FindResource` calls return the same instance
    /// today, and a theme switch that reloads the dictionary would make them unequal — the kind
    /// would silently flip back to bars.
    /// </summary>
    private string _kind = "bars";

    private void SetKind(string kind)
    {
        _kind = kind;
        bool bars = kind == "bars";
        KindBarsButton.Style = (Style)FindResource(bars ? "Button.Primary" : "Button.Secondary");
        KindTicksButton.Style = (Style)FindResource(bars ? "Button.Secondary" : "Button.Primary");
    }

    private string CurrentKind => _kind;

    private async void OnStartClicked(object sender, RoutedEventArgs e)
    {
        if (_loading)
        {
            return;
        }

        string source = SourceBox.Text.Trim();
        string dataset = DatasetBox.Text.Trim();
        if (source.Length == 0)
        {
            Report(Get("Export.NeedSource"), isError: true);
            return;
        }

        if (dataset.Length == 0)
        {
            Report(Get("Export.NeedDataset"), isError: true);
            return;
        }

        var formats = new List<string>();
        if (FormatParquet.IsChecked == true)
        {
            formats.Add("parquet");
        }

        if (FormatCsv.IsChecked == true)
        {
            formats.Add("csv");
        }

        if (formats.Count == 0)
        {
            // The agent would say the same thing; saying it here avoids a round trip for a click
            // that cannot work.
            formats.Add("parquet");
            FormatParquet.IsChecked = true;
        }

        var request = new ExportRequest(
            Source: source,
            Dataset: dataset,
            Kind: CurrentKind,
            Timeframe: string.IsNullOrWhiteSpace(TimeframeBox.Text) ? "1m" : TimeframeBox.Text.Trim(),
            TimeZone: string.IsNullOrWhiteSpace(ZoneBox.Text) ? null : ZoneBox.Text.Trim(),
            Formats: formats,
            Resume: ResumeCheck.IsChecked == true);

        _loading = true;
        StartButton.IsEnabled = false;
        try
        {
            JobRow job = await _client().CreateJobAsync(request).ConfigureAwait(true);
            Report($"{Get("Export.Queued")} {job.JobId}", isError: false);
            await RefreshAsync().ConfigureAwait(true);
            SelectJob(job.JobId);
        }
        catch (AgentException error)
        {
            // The agent's own rejection sentence, prefixed by the one line that says what happened.
            Report($"{Get("Export.Rejected")}\n{error.Message}", isError: true);
        }
        finally
        {
            _loading = false;
            StartButton.IsEnabled = true;
        }
    }

    // ── queue ───────────────────────────────────────────────────────────────

    private void OnJobSelected(object sender, SelectionChangedEventArgs e) => ShowJob(JobGrid.SelectedItem as JobRow);

    private void SelectJob(string jobId)
    {
        if (JobGrid.ItemsSource is IEnumerable<JobRow> rows)
        {
            JobRow? match = rows.FirstOrDefault(row => row.JobId == jobId);
            if (match is not null)
            {
                JobGrid.SelectedItem = match;
            }
        }
    }

    private void ShowJob(JobRow? job)
    {
        if (job is null)
        {
            SetPill("Pill.Unknown", Get("State.Empty"), "Brush.fg.secondary");
            JobDetail.Text = Get("Export.NoJob");
            JobError.Visibility = Visibility.Collapsed;
            StopJobButton.IsEnabled = false;
            ResumeJobButton.IsEnabled = false;
            return;
        }

        (string style, string fg) = job.State switch
        {
            "COMPLETE" => ("Pill.Ok", "Brush.ok.onTint"),
            "RUNNING" => ("Pill.Info", "Brush.fg.primary"),
            "QUEUED" => ("Pill.Info", "Brush.fg.primary"),
            "FAILED" => ("Pill.Bad", "Brush.bad.onTint"),
            "CANCELLED" => ("Pill.Warn", "Brush.warn.onTint"),
            "INTERRUPTED" => ("Pill.Warn", "Brush.warn.onTint"),
            "PARTIAL" => ("Pill.Warn", "Brush.warn.onTint"),
            _ => ("Pill.Unknown", "Brush.fg.secondary"),
        };
        SetPill(style, job.State, fg);

        JobDetail.Text = string.Join(
            "   ·   ",
            new[]
            {
                $"{Get("Column.Source")}: {job.Source ?? "—"}",
                $"{Get("Common.Dataset")}: {job.Out ?? "—"}",
                $"{Get("Export.Partitions")}: {PartitionsOf(job)}",
                $"{Get("Export.RowsWritten")}: {job.Rows?.ToString("N0", CultureInfo.CurrentCulture) ?? "—"}",
                $"{Get("Export.Throughput")}: {(job.RowsPerSecond is double rate
                    ? rate.ToString("N0", CultureInfo.CurrentCulture)
                    : "—")}",
            });

        JobError.Text = job.Error ?? string.Empty;
        JobError.Visibility = string.IsNullOrWhiteSpace(job.Error) ? Visibility.Collapsed : Visibility.Visible;

        // Only what the agent would accept: a running job can be asked to stop, an unfinished one
        // can be resumed. A button that would be refused is not offered.
        StopJobButton.IsEnabled = job.State is "QUEUED" or "RUNNING";
        ResumeJobButton.IsEnabled = job.State is "CANCELLED" or "INTERRUPTED" or "PARTIAL" or "FAILED";
    }

    /// <summary>
    /// "2 / 3 (67 %)" when the agent stated the total, otherwise the bare count.
    /// The percentage is only printed when the denominator is exact — the agent knows after it has
    /// read the source how many partitions the run will write. Without that number a progress
    /// figure would be a guess dressed as a measurement.
    /// </summary>
    private string PartitionsOf(JobRow job)
    {
        string written = job.Partitions?.ToString("N0", CultureInfo.CurrentCulture) ?? "—";
        if (job.Partitions is not int done || job.PartitionsTotal is not int total || total <= 0)
        {
            return written;
        }

        int percent = (int)Math.Round(100.0 * done / total);
        return $"{written} / {total.ToString("N0", CultureInfo.CurrentCulture)} ({percent} %)";
    }

    private void SetPill(string styleKey, string text, string foregroundKey)
    {
        JobPill.Style = (Style)FindResource(styleKey);
        JobState.Text = text;
        JobState.Foreground = (Brush)FindResource(foregroundKey);
    }

    private async void OnStopJobClicked(object sender, RoutedEventArgs e)
    {
        if (JobGrid.SelectedItem is not JobRow job)
        {
            return;
        }

        await ActAsync(() => _client().CancelJobAsync(job.JobId)).ConfigureAwait(true);
    }

    private async void OnResumeJobClicked(object sender, RoutedEventArgs e)
    {
        if (JobGrid.SelectedItem is not JobRow job)
        {
            return;
        }

        await ActAsync(() => _client().ResumeJobAsync(job.JobId)).ConfigureAwait(true);
    }

    private async Task ActAsync(Func<Task<JobRow>> action)
    {
        StopJobButton.IsEnabled = false;
        ResumeJobButton.IsEnabled = false;
        try
        {
            JobRow job = await action().ConfigureAwait(true);
            Report($"{job.JobId}: {job.State}", isError: false);
            await RefreshAsync().ConfigureAwait(true);
        }
        catch (AgentException error)
        {
            Report(error.Message, isError: true);
        }
    }

    private void Report(string text, bool isError)
    {
        FormStatus.Text = text;
        FormStatus.Foreground = (Brush)FindResource(isError ? "Brush.bad.fg" : "Brush.fg.muted");
        FormStatus.Visibility = Visibility.Visible;
    }

    private static string Get(string key) => (string)Application.Current.FindResource(key);
}
