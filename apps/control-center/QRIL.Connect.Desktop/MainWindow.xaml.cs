using System;
using System.Collections.Generic;
using System.Globalization;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using QRIL.Connect.Desktop.Services;
using QRIL.Connect.Desktop.Views;
using QRIL.Connect.DesignSystem;

namespace QRIL.Connect.Desktop;

public partial class MainWindow : Window
{
    private static readonly (NavArea Area, string LabelKey, string GlyphKey)[] Rail =
    {
        (NavArea.Dashboard, "Nav.Dashboard", "Glyph.Dashboard"),
        (NavArea.Historical, "Nav.Historical", "Glyph.Database"),
        (NavArea.Integrity, "Nav.Integrity", "Glyph.Shield"),
        (NavArea.TradeSync, "Nav.TradeSync", "Glyph.Chart"),
        (NavArea.Quotes, "Nav.Quotes", "Glyph.Pulse"),
        (NavArea.Orders, "Nav.Orders", "Glyph.Alert"),
        (NavArea.Qril, "Nav.Qril", "Glyph.Link"),
        (NavArea.Developer, "Nav.Developer", "Glyph.Code"),
        (NavArea.Health, "Nav.Health", "Glyph.Info"),
        (NavArea.Settings, "Nav.Settings", "Glyph.Settings"),
        (NavArea.Limits, "Nav.Limits", "Glyph.Alert"),
    };

    private readonly Dictionary<NavArea, RadioButton> _buttons = new();
    private AgentClient? _client;
    private AgentException? _clientFailure;
    private NavArea _current = NavArea.Dashboard;
    private IPage? _page;
    private string _theme = ThemeResources.DefaultTheme;
    private string _language = ThemeResources.DefaultLanguage;
    private bool _busy;

    public MainWindow()
    {
        InitializeComponent();
        // App.OnStartup applied --theme/--lang before the window existed; the chrome must echo
        // what was actually applied, not the constants (measured 2026-12-16: footer read
        // 'en · Dark' while the window rendered German in Light).
        _theme = ThemeResources.CurrentTheme;
        _language = ThemeResources.CurrentLanguage;
        ClampToWorkArea();
        BuildRail();
        ApplyChrome();
        _ = NavigateAsync(NavArea.Dashboard);
    }

    /// <summary>
    /// The configured 1600x980 does not fit every host: the trading VPS runs a 1024x768 desktop
    /// and a window larger than the screen clips its own right edge — measured 24.11.2026, where
    /// the fifth KPI tile and the last table column were cut off. So the target size is a wish,
    /// the work area is the limit.
    /// </summary>
    private void ClampToWorkArea()
    {
        Rect area = SystemParameters.WorkArea;
        Width = Math.Min(Width, Math.Max(MinWidth, area.Width - 16));
        Height = Math.Min(Height, Math.Max(MinHeight, area.Height - 16));
        Left = area.Left + Math.Max(0, (area.Width - Width) / 2);
        Top = area.Top + Math.Max(0, (area.Height - Height) / 2);
    }

    // ── rail ────────────────────────────────────────────────────────────────

    private void BuildRail()
    {
        NavPanel.Children.Clear();
        _buttons.Clear();
        foreach ((NavArea area, string labelKey, string glyphKey) in Rail)
        {
            var glyph = new TextBlock
            {
                Text = (string)FindResource(glyphKey),
                FontFamily = (FontFamily)FindResource("Font.Icon"),
                FontSize = 14,
                Margin = new Thickness(0, 0, 10, 0),
                VerticalAlignment = VerticalAlignment.Center,
            };
            var label = new TextBlock
            {
                Text = (string)FindResource(labelKey),
                FontSize = (double)FindResource("Font.Size.Body"),
                VerticalAlignment = VerticalAlignment.Center,
            };
            var content = new StackPanel { Orientation = Orientation.Horizontal };
            content.Children.Add(glyph);
            content.Children.Add(label);

            var button = new RadioButton
            {
                GroupName = "rail",
                Style = (Style)FindResource("Nav.Item"),
                Content = content,
                Tag = area,
            };
            // Screen readers announce the label, not the glyph soup.
            System.Windows.Automation.AutomationProperties.SetName(button, (string)FindResource(labelKey));
            button.Checked += OnRailChecked;
            _buttons[area] = button;
            NavPanel.Children.Add(button);
        }
    }

    private void ApplyChrome()
    {
        LanguageButton.Content = _language == "en" ? "DE" : "EN";
        StatusRight.Text = $"{_language} · {_theme}";
        StatusLeft.Text = _client?.BaseAddress.ToString() ?? AgentClient.TokenFilePath();
    }

    private async void OnRailChecked(object sender, RoutedEventArgs e)
    {
        if (sender is RadioButton { Tag: NavArea area } && area != _current)
        {
            await NavigateAsync(area);
        }
    }

    private async void OnRefreshClicked(object sender, RoutedEventArgs e) => await ReloadAsync();

    private async void OnOverlayActionClicked(object sender, RoutedEventArgs e) => await ReloadAsync();

    private async void OnLanguageClicked(object sender, RoutedEventArgs e)
    {
        _language = _language == "en" ? "de" : "en";
        try
        {
            ThemeResources.Apply(Application.Current.Resources, _theme, _language);
        }
        catch (ArgumentException error)
        {
            ShowState(StateKind.Error, error.Message, null, retry: false);
            return;
        }

        // String resources are read at load time, so the rail and the page are rebuilt rather than
        // patched in place: a half-translated window is exactly the "language mixture" §2 forbids.
        int index = NavPanel.Children.IndexOf(_buttons[_current]);
        BuildRail();
        ApplyChrome();
        if (index >= 0)
        {
            _buttons[_current].IsChecked = true;
        }

        await NavigateAsync(_current);
    }

    // ── navigation ──────────────────────────────────────────────────────────

    private async Task NavigateAsync(NavArea area)
    {
        _current = area;
        if (_buttons.TryGetValue(area, out RadioButton? button) && button.IsChecked != true)
        {
            button.IsChecked = true;
        }

        _page = CreatePage(area);
        Host.Content = _page;
        await ReloadAsync();
    }

    private IPage CreatePage(NavArea area) => area switch
    {
        NavArea.Dashboard => new DashboardView(RequireClient),
        NavArea.Historical => new HistoricalView(RequireClient),
        NavArea.Integrity => new IntegrityView(RequireClient),
        NavArea.Developer => new DeveloperView(RequireClient),
        NavArea.Health => new FactsView(RequireClient, "Health.Title", _language, DiagnosticsRows),
        NavArea.Settings => new FactsView(RequireClient, "Settings.Title", _language),
        NavArea.Orders => new OrdersView(RequireClient),
        NavArea.Quotes => new QuotesView(RequireClient),
        NavArea.TradeSync => new FactsView(RequireClient, "Trade.Title", _language, TradeSyncRows, "Trade.Source"),
        NavArea.Qril => new FactsView(RequireClient, "Qril.Title", _language, QrilRows),
        NavArea.Limits => new NoticeView("Nav.Limits", "Limits.Title", "Limits.NoOrderRouting", "Limits.NoNcd"),
        _ => new NoticeView("Nav.Dashboard", "Dashboard.Title", "Error.UnknownState", "State.Unknown"),
    };

    /// <summary>
    /// Health: the doctor's own sentences plus the config problems the agent found. Read from
    /// <c>/v1/diagnostics</c> — the window adds no judgement of its own, so this page and
    /// `qrconnect doctor` cannot disagree.
    /// </summary>
    private static async Task<IReadOnlyList<FactRow>> DiagnosticsRows(
        AgentClient agent,
        CancellationToken cancellation)
    {
        DiagnosticsReport report = await agent.GetDiagnosticsAsync(cancellation).ConfigureAwait(true);
        var rows = new List<FactRow>
        {
            new("App.Version", report.Version, "/v1/diagnostics"),
            new("Export.SourceDir", report.Root ?? "—", "the root this agent serves"),
            new("Developer.Token", report.TokenFile ?? "—", "a path; the value is never sent"),
        };
        foreach (string line in report.Doctor)
        {
            rows.Add(new FactRow("Common.LastUpdated", line, "doctor"));
        }

        foreach (string problem in report.ConfigProblems)
        {
            rows.Add(new FactRow("Column.Error", problem, "config, from the agent"));
        }

        return rows;
    }

    /// <summary>
    /// Trade sync: which datasets carry executions, derived trades, positions or accounts, and what
    /// their manifests say. The page states what it cannot do — there is no live order or position
    /// read through the API, and no sync from NinjaTrader: the data arrives as files.
    /// </summary>
    private static async Task<IReadOnlyList<FactRow>> TradeSyncRows(
        AgentClient agent,
        CancellationToken cancellation)
    {
        IReadOnlyList<ExecutionDataset> datasets = await agent.GetExecutionDatasetsAsync(cancellation)
            .ConfigureAwait(true);
        var rows = new List<FactRow>();
        if (datasets.Count == 0)
        {
            rows.Add(new FactRow("Trade.Datasets", "—", "no dataset carries an executions/ trades/ positions/ accounts/ tree"));
            return rows;
        }

        foreach (ExecutionDataset dataset in datasets)
        {
            rows.Add(new FactRow(
                "Common.Dataset",
                dataset.Name,
                string.Join(", ", dataset.Trees)));
            rows.Add(new FactRow(
                "Trade.Files",
                dataset.Files.ToString("N0", CultureInfo.CurrentCulture),
                $"{dataset.Rows.ToString("N0", CultureInfo.CurrentCulture)} rows as their manifests state"));
            if (dataset.DatasetId is not null)
            {
                rows.Add(new FactRow("Column.Id", dataset.DatasetId, "from manifest.json"));
            }
        }

        return rows;
    }

    /// <summary>QRIL: the pairing record as it sits on disk. Offline by design — nothing is sent.</summary>
    private static async Task<IReadOnlyList<FactRow>> QrilRows(
        AgentClient agent,
        CancellationToken cancellation)
    {
        QrilPairing pairing = await agent.GetQrilAsync(cancellation).ConfigureAwait(true);
        return new List<FactRow>
        {
            new("Column.Status", pairing.Paired ? "paired" : "not paired", "/v1/integrations/qril"),
            new("Connection.Agent", pairing.Endpoint ?? "—", "the endpoint the record names"),
            new("Orders.Account", pairing.AccountId ?? "—", "membership is verified by the platform, not here"),
            new("Column.Verdict", pairing.Membership ?? "unverified", pairing.ExpiresAt ?? "no expiry recorded"),
            new("Column.Error", pairing.Problem ?? "—", pairing.Transport),
        };
    }

    private async Task ReloadAsync()
    {
        if (_busy || _page is null)
        {
            return;
        }

        _busy = true;
        RefreshButton.IsEnabled = false;
        try
        {
            if (_client is null && _clientFailure is null)
            {
                TryCreateClient();
            }

            if (_clientFailure is not null)
            {
                ShowFailure(_clientFailure);
                return;
            }

            ShowState(StateKind.Loading, null, null, retry: false);
            await _page.RefreshAsync(CancellationToken.None).ConfigureAwait(true);
            HideOverlay();
            SetAgentPill(StateKind.Success, "Connection.Connected", "Glyph.Ok");
        }
        catch (AgentException error)
        {
            ShowFailure(error);
        }
        finally
        {
            _busy = false;
            RefreshButton.IsEnabled = true;
            ApplyChrome();
        }
    }

    private AgentClient RequireClient()
    {
        if (_client is not null)
        {
            return _client;
        }

        TryCreateClient();
        return _client ?? throw _clientFailure ?? new AgentException(
            AgentFailure.Unreachable, "no agent client");
    }

    private void TryCreateClient()
    {
        try
        {
            _client = AgentClient.FromEnvironment();
            _clientFailure = null;
        }
        catch (AgentException error)
        {
            _clientFailure = error;
        }
        catch (ArgumentException error)
        {
            _clientFailure = new AgentException(AgentFailure.Unreachable, error.Message, error);
        }
    }

    // ── states ──────────────────────────────────────────────────────────────

    private enum StateKind
    {
        Loading,
        Success,
        Warning,
        Error,
        Offline,
        Stale,
        PermissionDenied,
        Unknown,
    }

    private void ShowFailure(AgentException error)
    {
        switch (error.Kind)
        {
            case AgentFailure.Refused:
                ShowState(StateKind.PermissionDenied, error.Message, "Error.TokenRefusedHint", retry: true);
                break;
            case AgentFailure.Unreachable:
                ShowState(StateKind.Offline, error.Message, "Error.AgentUnreachableHint", retry: true);
                break;
            case AgentFailure.BadAnswer:
                ShowState(StateKind.Unknown, error.Message, "Error.BadAnswer", retry: true);
                break;
            default:
                ShowState(StateKind.Error, error.Message, null, retry: true);
                break;
        }

        SetAgentPill(
            error.Kind == AgentFailure.Refused ? StateKind.PermissionDenied : StateKind.Offline,
            error.Kind == AgentFailure.Refused ? "State.PermissionDenied" : "Connection.NotConnected",
            error.Kind == AgentFailure.Refused ? "Glyph.Unknown" : "Glyph.Offline");
    }

    private void ShowState(StateKind kind, string? detail, string? hintKey, bool retry)
    {
        Overlay.Visibility = Visibility.Visible;
        (string pillStyle, string pillTextKey, string glyphKey) = kind switch
        {
            StateKind.Loading => ("Pill.Info", "State.Loading", "Glyph.Refresh"),
            StateKind.Success => ("Pill.Ok", "State.Success", "Glyph.Ok"),
            StateKind.Warning => ("Pill.Warn", "State.Warning", "Glyph.Warn"),
            StateKind.Error => ("Pill.Bad", "State.Error", "Glyph.Error"),
            StateKind.Offline => ("Pill.Offline", "State.Offline", "Glyph.Offline"),
            StateKind.Stale => ("Pill.Warn", "State.Stale", "Glyph.Stale"),
            StateKind.PermissionDenied => ("Pill.Bad", "State.PermissionDenied", "Glyph.Unknown"),
            _ => ("Pill.Unknown", "State.Unknown", "Glyph.Unknown"),
        };

        OverlayPill.Style = (Style)FindResource(pillStyle);
        OverlayPillGlyph.Text = (string)FindResource(glyphKey);
        OverlayPillText.Text = (string)FindResource(pillTextKey);
        SetPillForeground(OverlayPill, OverlayPillGlyph, OverlayPillText, kind);

        OverlayTitle.Text = (string)FindResource(pillTextKey);
        OverlayDetail.Text = detail ?? string.Empty;
        OverlayDetail.Visibility = string.IsNullOrEmpty(detail) ? Visibility.Collapsed : Visibility.Visible;
        OverlayHint.Text = hintKey is null ? string.Empty : (string)FindResource(hintKey);
        OverlayHint.Visibility = hintKey is null ? Visibility.Collapsed : Visibility.Visible;

        OverlayAction.Content = (string)FindResource("Connection.Check");
        OverlayAction.Visibility = retry ? Visibility.Visible : Visibility.Collapsed;
    }

    private void HideOverlay() => Overlay.Visibility = Visibility.Collapsed;

    private void SetAgentPill(StateKind kind, string textKey, string glyphKey)
    {
        (string style, string brush) = kind switch
        {
            StateKind.Success => ("Pill.Ok", "Brush.ok.onTint"),
            StateKind.Warning or StateKind.Stale => ("Pill.Warn", "Brush.warn.onTint"),
            StateKind.PermissionDenied or StateKind.Error => ("Pill.Bad", "Brush.bad.onTint"),
            StateKind.Offline => ("Pill.Offline", "Brush.unknown.fg"),
            _ => ("Pill.Unknown", "Brush.unknown.fg"),
        };

        AgentPill.Style = (Style)FindResource(style);
        AgentPillText.Text = (string)FindResource(textKey);
        AgentPillGlyph.Text = (string)FindResource(glyphKey);
        var foreground = (Brush)FindResource(brush);
        AgentPillText.Foreground = foreground;
        AgentPillGlyph.Foreground = foreground;
    }

    private void SetPillForeground(Border pill, TextBlock glyph, TextBlock text, StateKind kind)
    {
        string brush = kind switch
        {
            StateKind.Success => "Brush.ok.onTint",
            StateKind.Warning or StateKind.Stale => "Brush.warn.onTint",
            StateKind.Error or StateKind.PermissionDenied => "Brush.bad.onTint",
            _ => "Brush.unknown.fg",
        };
        var foreground = (Brush)FindResource(brush);
        text.Foreground = foreground;
        glyph.Foreground = foreground;
    }
}
