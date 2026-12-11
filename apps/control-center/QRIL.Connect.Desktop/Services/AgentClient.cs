using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;

namespace QRIL.Connect.Desktop.Services;

/// <summary>Why a call did not produce data. Each value maps to one rendered state.</summary>
public enum AgentFailure
{
    /// <summary>Nothing is listening: the agent is not running, or on another port.</summary>
    Unreachable,

    /// <summary>401 — the token is wrong or missing. Never retried.</summary>
    Refused,

    /// <summary>The agent answered, but not with something this window can read.</summary>
    BadAnswer,

    /// <summary>Any other HTTP status, reported with its code.</summary>
    Http,
}

public sealed class AgentException : Exception
{
    public AgentException(AgentFailure kind, string message, Exception? inner = null)
        : base(message, inner) => Kind = kind;

    public AgentFailure Kind { get; }
}

public sealed record Health(string Tool, string Version, string Status, bool Worker);

/// <summary>What the add-on says about itself on the pipe, including what it cannot do.</summary>
public sealed record ConnectionReport(
    string Status,
    string Reason,
    string Pipe,
    IReadOnlyList<string> Missing,
    string? AddonProduct,
    string? AddonVersion,
    IReadOnlyList<string> Features,
    string? AddonUnknownFeatures);

/// <summary>One price snapshot. `UNKNOWN` is a verdict, not an error — so it carries no price.</summary>
public sealed record QuoteSnapshot(
    string Verdict,
    string? Reason,
    double? Price,
    double? AgeSeconds,
    string? TakenLocal,
    string? Error);

/// <summary>The pairing record as the agent has it on disk. Nothing here needs a network.</summary>
/// <summary>A dataset whose trees are the trade-sync side, with the counts its manifest states.</summary>
public sealed record ExecutionDataset(
    string Name,
    IReadOnlyList<string> Trees,
    int Files,
    long Rows,
    string? DatasetId);

public sealed record QrilPairing(
    bool Paired,
    string Transport,
    string? Endpoint,
    string? AccountId,
    string? Membership,
    string? ExpiresAt,
    string? Problem);

/// <summary>The doctor's own lines, and the config problems it found.</summary>
public sealed record DiagnosticsReport(
    string Version,
    string? Root,
    string? TokenFile,
    IReadOnlyList<string> Doctor,
    IReadOnlyList<string> ConfigProblems);


public sealed record DatasetRow(
    string Name,
    string DatasetId,
    string? ExportStatus,
    string? QualityStatus,
    long? ExportedRows,
    int FileCount,
    string? CreatedAt,
    string? PeriodStart,
    string? PeriodEnd);

public sealed record JobRow(
    string JobId,
    string State,
    string Kind,
    string? Source,
    string? Out,
    long? Rows,
    int? Partitions,
    string? Error,
    long? CreatedUtcUs = null,
    int? PartitionsTotal = null,
    double? RowsPerSecond = null)
{
    /// <summary>
    /// When the agent created the job, in this machine's zone. `—` when the agent did not say:
    /// a made-up timestamp would sort the activity list into a fiction.
    /// </summary>
    public string CreatedLocal => CreatedUtcUs is long micros
        ? DateTimeOffset.FromUnixTimeMilliseconds(micros / 1000).ToLocalTime().ToString("HH:mm:ss")
        : "—";
}

/// <summary>A CSV the agent can offer as an export source: directory entry only, never opened.</summary>
public sealed record SourceFile(string Name, string Path, long SizeBytes, long ModifiedUtcUs);

/// <summary>
/// One export as this window submits it. <see cref="Dataset"/> is a name below the agent's root —
/// the window never decides where the agent's data lives, it only names the target.
/// </summary>
public sealed record ExportRequest(
    string Source,
    string Dataset,
    string Kind,
    string Timeframe,
    string? TimeZone,
    IReadOnlyList<string> Formats,
    bool Resume);

/// <summary>The order policy as the agent reads it, with the verdict it implies.</summary>
public sealed record PolicyView(
    string Path,
    bool Exists,
    bool Enabled,
    bool DryRun,
    bool SimOnly,
    IReadOnlyList<string> Accounts,
    IReadOnlyList<string> Problems,
    string Verdict);

/// <summary>One order as the ticket submits it. Nothing here is defaulted by the window.</summary>
public sealed record OrderTicket(
    string Account,
    string Instrument,
    string Side,
    decimal Quantity,
    string OrderType,
    decimal? LimitPrice,
    string? ClientOrderId);

/// <summary>
/// What the guard answered. <see cref="Code"/> is the machine word, <see cref="Reasons"/> are the
/// agent's own sentences, and <see cref="ResultDetail"/> is the pipe's answer when there was a send.
/// </summary>
public sealed record OrderDecision(
    bool Allowed,
    bool WouldSend,
    string Code,
    IReadOnlyList<string> Reasons,
    string? ResultDetail);

public sealed record QualitySummary(
    string? Status,
    int? CellsTotal,
    int? CellsPass,
    int? CellsFail,
    int? CellsUnknown,
    int? FindingsTotal,
    IReadOnlyList<(string Status, string Contract, string Day, string Reason)> Failures);

/// <summary>
/// The one way this window talks to the agent: the loopback HTTP API, with the bearer token.
/// </summary>
/// <remarks>
/// It deliberately does not read dataset files, shell out to <c>qrconnect</c>, or open the add-on
/// pipe. Each of those would be a second implementation of rules the agent already owns, and the
/// two would disagree at the worst moment — a quality verdict shown as PASS in a window while the
/// report says UNKNOWN.
/// </remarks>
public sealed class AgentClient : IDisposable
{
    private const string DefaultTokenRelative = ".local/state/qril-connect/api-token";

    private readonly HttpClient _http;

    public AgentClient(Uri baseAddress, string token)
    {
        if (!IsLoopback(baseAddress))
        {
            // Same rule as the TypeScript client and the Python server: a credential to a data
            // store must not travel over a network. Refusing here is cheaper than a proxy.
            throw new ArgumentException(
                $"refusing a non-loopback address ({baseAddress}). This window talks to the local agent only.",
                nameof(baseAddress));
        }

        BaseAddress = baseAddress;
        _http = new HttpClient { BaseAddress = baseAddress, Timeout = TimeSpan.FromSeconds(8) };
        _http.DefaultRequestHeaders.Authorization = new AuthenticationHeaderValue("Bearer", token);
        _http.DefaultRequestHeaders.Accept.Add(new MediaTypeWithQualityHeaderValue("application/json"));
    }

    public Uri BaseAddress { get; }

    /// <summary>Build a client from the environment, the way the agent prints it.</summary>
    public static AgentClient FromEnvironment()
    {
        string url = Environment.GetEnvironmentVariable("QRCONNECT_URL") ?? "http://127.0.0.1:8765";
        string token = Environment.GetEnvironmentVariable("QRCONNECT_TOKEN") ?? ReadTokenFile();
        return new AgentClient(new Uri(url), token);
    }

    public static string TokenFilePath()
    {
        string? explicitPath = Environment.GetEnvironmentVariable("QRCONNECT_TOKEN_FILE");
        if (!string.IsNullOrWhiteSpace(explicitPath))
        {
            return explicitPath;
        }

        string? stateHome = Environment.GetEnvironmentVariable("XDG_STATE_HOME");
        string root = string.IsNullOrWhiteSpace(stateHome)
            ? Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), ".local", "state")
            : stateHome;
        return Path.Combine(root, "qril-connect", "api-token");
    }

    private static string ReadTokenFile()
    {
        string path = TokenFilePath();
        try
        {
            return File.ReadAllText(path).Trim();
        }
        catch (IOException error)
        {
            // Not a crash: without a token the API refuses every path, and "refused" is a state
            // this window renders with the path in it. The message names the file, never a value.
            throw new AgentException(
                AgentFailure.Refused,
                $"no token at {path} — start the agent once, or set QRCONNECT_TOKEN_FILE",
                error);
        }
    }

    private static bool IsLoopback(Uri address)
    {
        if (address.Scheme == Uri.UriSchemeHttps)
        {
            return true;
        }

        if (address.Scheme != Uri.UriSchemeHttp)
        {
            return false;
        }

        return address.IsLoopback || address.Host is "localhost" or "127.0.0.1" or "::1" or "[::1]";
    }

    public async Task<Health> GetHealthAsync(CancellationToken cancellation = default)
    {
        using JsonDocument document = await GetJsonAsync("/v1/health", cancellation).ConfigureAwait(false);
        JsonElement root = document.RootElement;
        return new Health(
            Text(root, "tool") ?? "qril-connect",
            Text(root, "version") ?? "?",
            Text(root, "status") ?? "UNKNOWN",
            // Absent means "this agent is older than the field": false is the honest answer, because
            // a window that assumes a worker would promise a start that never comes.
            string.Equals(Text(root, "worker"), "true", StringComparison.Ordinal));
    }

    public async Task<IReadOnlyList<DatasetRow>> GetDatasetsAsync(CancellationToken cancellation = default)
    {
        using JsonDocument document = await GetJsonAsync("/v1/datasets", cancellation).ConfigureAwait(false);
        var rows = new List<DatasetRow>();
        if (!document.RootElement.TryGetProperty("datasets", out JsonElement datasets)
            || datasets.ValueKind != JsonValueKind.Array)
        {
            return rows;
        }

        foreach (JsonElement entry in datasets.EnumerateArray())
        {
            if (entry.ValueKind != JsonValueKind.Object)
            {
                continue;
            }

            rows.Add(new DatasetRow(
                Name: Text(entry, "name") ?? "?",
                DatasetId: Text(entry, "dataset_id") ?? "—",
                ExportStatus: Text(entry, "status"),
                QualityStatus: Text(entry, "quality_status"),
                ExportedRows: Number(entry, "exported_rows"),
                FileCount: (int)(Number(entry, "file_count") ?? 0),
                CreatedAt: Text(entry, "created_at"),
                PeriodStart: Text(entry, "period_start"),
                PeriodEnd: Text(entry, "period_end")));
        }

        return rows.OrderBy(row => row.Name, StringComparer.OrdinalIgnoreCase).ToList();
    }

    public async Task<IReadOnlyList<JobRow>> GetJobsAsync(CancellationToken cancellation = default)
    {
        using JsonDocument document = await GetJsonAsync("/v1/jobs", cancellation).ConfigureAwait(false);
        var rows = new List<JobRow>();
        if (!document.RootElement.TryGetProperty("jobs", out JsonElement jobs)
            || jobs.ValueKind != JsonValueKind.Array)
        {
            return rows;
        }

        foreach (JsonElement entry in jobs.EnumerateArray())
        {
            if (entry.ValueKind != JsonValueKind.Object)
            {
                continue;
            }

            // The list answers the flat view (`rows`, `partitions` at the top); the single record
            // answers the stored one (`progress`). Both shapes are read, in that order — the
            // window used to read only `progress`, which the list never sends, so every partition
            // count was silently null.
            int? partitions = (int?)Number(entry, "partitions");
            long? written = Number(entry, "rows");
            int? total = (int?)Number(entry, "partitions_total");
            JsonElement progress = default;
            if (entry.TryGetProperty("progress", out JsonElement stored)
                && stored.ValueKind == JsonValueKind.Object)
            {
                progress = stored;
                partitions ??= (int?)Number(progress, "partitions");
                written ??= Number(progress, "rows");
                total ??= (int?)Number(progress, "partitions_total");
            }

            rows.Add(new JobRow(
                JobId: Text(entry, "job_id") ?? "?",
                State: Text(entry, "state") ?? "?",
                Kind: Text(entry, "kind") ?? "?",
                Source: Text(entry, "source"),
                Out: Text(entry, "out"),
                Rows: written,
                Partitions: partitions,
                Error: Text(entry, "error"),
                CreatedUtcUs: Number(entry, "created_utc_us"),
                PartitionsTotal: total,
                RowsPerSecond: Rate(entry) ?? Rate(progress)));
        }

        return rows;
    }

    /// <summary>The CSVs the agent can offer. The picker is the agent's, because the data is.</summary>
    public async Task<IReadOnlyList<SourceFile>> GetSourcesAsync(
        string? directory = null,
        CancellationToken cancellation = default)
    {
        string path = "/v1/sources";
        if (!string.IsNullOrWhiteSpace(directory))
        {
            path += "?dir=" + Uri.EscapeDataString(directory);
        }

        using JsonDocument document = await GetJsonAsync(path, cancellation).ConfigureAwait(false);
        var rows = new List<SourceFile>();
        if (!document.RootElement.TryGetProperty("sources", out JsonElement sources)
            || sources.ValueKind != JsonValueKind.Array)
        {
            return rows;
        }

        foreach (JsonElement entry in sources.EnumerateArray())
        {
            if (entry.ValueKind != JsonValueKind.Object)
            {
                continue;
            }

            rows.Add(new SourceFile(
                Name: Text(entry, "name") ?? "?",
                Path: Text(entry, "path") ?? "?",
                SizeBytes: Number(entry, "size_bytes") ?? 0,
                ModifiedUtcUs: Number(entry, "modified_utc_us") ?? 0));
        }

        return rows;
    }

    /// <summary>
    /// Queue one export. The agent validates the request before it stores anything, so a refusal
    /// arrives as an <see cref="AgentException"/> whose message is the agent's own sentence — this
    /// window never re-words a rejection into a hint.
    /// </summary>
    public async Task<JobRow> CreateJobAsync(
        ExportRequest request,
        CancellationToken cancellation = default)
    {
        var body = new Dictionary<string, object?>(StringComparer.Ordinal)
        {
            ["csv"] = request.Source,
            ["dataset"] = request.Dataset,
            ["kind"] = request.Kind,
            ["timeframe"] = request.Timeframe,
            ["formats"] = request.Formats,
            ["resume"] = request.Resume,
        };
        if (!string.IsNullOrWhiteSpace(request.TimeZone))
        {
            body["tz"] = request.TimeZone;
        }

        using JsonDocument document = await PostJsonAsync("/v1/jobs", body, cancellation).ConfigureAwait(false);
        return ReadJob(document.RootElement);
    }

    public async Task<JobRow> CancelJobAsync(string jobId, CancellationToken cancellation = default)
    {
        using JsonDocument document = await PostJsonAsync(
            $"/v1/jobs/{Uri.EscapeDataString(jobId)}/cancel", null, cancellation).ConfigureAwait(false);
        return ReadJob(document.RootElement);
    }

    public async Task<JobRow> ResumeJobAsync(string jobId, CancellationToken cancellation = default)
    {
        using JsonDocument document = await PostJsonAsync(
            $"/v1/jobs/{Uri.EscapeDataString(jobId)}/resume", null, cancellation).ConfigureAwait(false);
        return ReadJob(document.RootElement);
    }

    /// <summary>The order policy, its problems, and the verdict the guard derives from it.</summary>
    public async Task<PolicyView> GetPolicyAsync(CancellationToken cancellation = default)
    {
        using JsonDocument document = await GetJsonAsync("/v1/policy", cancellation).ConfigureAwait(false);
        JsonElement root = document.RootElement;
        JsonElement policy = root.TryGetProperty("policy", out JsonElement found)
                             && found.ValueKind == JsonValueKind.Object
            ? found
            : default;

        var accounts = new List<string>();
        if (policy.ValueKind == JsonValueKind.Object
            && policy.TryGetProperty("allowed_accounts", out JsonElement list)
            && list.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement entry in list.EnumerateArray())
            {
                if (entry.ValueKind == JsonValueKind.String)
                {
                    accounts.Add(entry.GetString() ?? string.Empty);
                }
            }
        }

        var problems = new List<string>();
        if (root.TryGetProperty("problems", out JsonElement reported) && reported.ValueKind == JsonValueKind.Array)
        {
            foreach (JsonElement entry in reported.EnumerateArray())
            {
                if (entry.ValueKind == JsonValueKind.String)
                {
                    problems.Add(entry.GetString() ?? string.Empty);
                }
            }
        }

        return new PolicyView(
            Path: Text(root, "path") ?? "?",
            Exists: string.Equals(Text(root, "exists"), "true", StringComparison.Ordinal),
            Enabled: string.Equals(Text(policy, "enabled"), "true", StringComparison.Ordinal),
            DryRun: !string.Equals(Text(policy, "dry_run"), "false", StringComparison.Ordinal),
            SimOnly: !string.Equals(Text(policy, "sim_only"), "false", StringComparison.Ordinal),
            Accounts: accounts,
            Problems: problems,
            Verdict: Text(root, "verdict") ?? "UNKNOWN");
    }

    /// <summary>
    /// Ask the guard about one order. 409 and 502 are answers, not transport failures: the first
    /// says why the order was refused, the second says whether it arrived is unknown.
    /// </summary>
    public async Task<OrderDecision> PostOrderAsync(
        OrderTicket ticket,
        bool submit,
        CancellationToken cancellation = default)
    {
        var body = new Dictionary<string, object?>(StringComparer.Ordinal)
        {
            ["mode"] = submit ? "submit" : "preview",
            ["account"] = ticket.Account,
            ["instrument"] = ticket.Instrument,
            ["side"] = ticket.Side,
            ["quantity"] = ticket.Quantity,
            ["order_type"] = ticket.OrderType,
        };
        if (ticket.LimitPrice is decimal price)
        {
            body["limit_price"] = price;
        }
        if (!string.IsNullOrWhiteSpace(ticket.ClientOrderId))
        {
            body["client_order_id"] = ticket.ClientOrderId;
        }

        string json = JsonSerializer.Serialize(body);
        using var content = new StringContent(json, System.Text.Encoding.UTF8, "application/json");

        HttpResponseMessage response;
        try
        {
            response = await _http.PostAsync("/v1/orders", content, cancellation).ConfigureAwait(false);
        }
        catch (TaskCanceledException error) when (!cancellation.IsCancellationRequested)
        {
            throw new AgentException(AgentFailure.Unreachable, "the agent did not answer in 8 s", error);
        }
        catch (HttpRequestException error)
        {
            throw new AgentException(AgentFailure.Unreachable, $"nothing is listening on {BaseAddress}", error);
        }

        using (response)
        {
            string text = await response.Content.ReadAsStringAsync(cancellation).ConfigureAwait(false);
            if (response.StatusCode == HttpStatusCode.Unauthorized)
            {
                throw new AgentException(AgentFailure.Refused, "401 — the token was refused");
            }

            JsonDocument parsed;
            try
            {
                parsed = JsonDocument.Parse(string.IsNullOrWhiteSpace(text) ? "{}" : text);
            }
            catch (JsonException error)
            {
                throw new AgentException(AgentFailure.BadAnswer, "/v1/orders answered with invalid JSON", error);
            }

            using (parsed)
            {
                JsonElement root = parsed.RootElement;
                JsonElement decision = root.TryGetProperty("decision", out JsonElement inner)
                                       && inner.ValueKind == JsonValueKind.Object
                    ? inner
                    : default;

                var reasons = new List<string>();
                if (decision.ValueKind == JsonValueKind.Object
                    && decision.TryGetProperty("reasons", out JsonElement list)
                    && list.ValueKind == JsonValueKind.Array)
                {
                    foreach (JsonElement entry in list.EnumerateArray())
                    {
                        if (entry.ValueKind == JsonValueKind.String)
                        {
                            reasons.Add(entry.GetString() ?? string.Empty);
                        }
                    }
                }

                // A 400 carries `error` + `reasons` at the top level instead of a decision.
                if (reasons.Count == 0 && root.TryGetProperty("reasons", out JsonElement top) && top.ValueKind == JsonValueKind.Array)
                {
                    foreach (JsonElement entry in top.EnumerateArray())
                    {
                        if (entry.ValueKind == JsonValueKind.String)
                        {
                            reasons.Add(entry.GetString() ?? string.Empty);
                        }
                    }
                }

                string code = Text(decision, "code") ?? Text(root, "error") ?? $"HTTP {(int)response.StatusCode}";
                string? detail = null;
                if (root.TryGetProperty("result", out JsonElement result) && result.ValueKind == JsonValueKind.Object)
                {
                    detail = Text(result, "detail");
                }

                return new OrderDecision(
                    Allowed: string.Equals(Text(decision, "allowed"), "true", StringComparison.Ordinal),
                    WouldSend: string.Equals(Text(decision, "would_send"), "true", StringComparison.Ordinal),
                    Code: code,
                    Reasons: reasons,
                    ResultDetail: detail);
            }
        }
    }

    private static JobRow ReadJob(JsonElement root)
    {
        JsonElement job = root.ValueKind == JsonValueKind.Object
                          && root.TryGetProperty("job", out JsonElement inner)
                          && inner.ValueKind == JsonValueKind.Object
            ? inner
            : root;
        return new JobRow(
            JobId: Text(job, "job_id") ?? "?",
            State: Text(job, "state") ?? "?",
            Kind: Text(job, "kind") ?? "?",
            Source: Text(job, "source"),
            Out: Text(job, "out"),
            Rows: Number(job, "rows"),
            Partitions: (int?)Number(job, "partitions"),
            Error: Text(job, "error"),
            CreatedUtcUs: Number(job, "created_utc_us"));
    }

    /// <summary>The last validation report, or <c>null</c> when the dataset was never validated.</summary>
    public async Task<QualitySummary?> GetQualityAsync(string dataset, CancellationToken cancellation = default)
    {
        try
        {
            using JsonDocument document = await GetJsonAsync(
                "/v1/quality/" + Uri.EscapeDataString(dataset), cancellation).ConfigureAwait(false);
            JsonElement root = document.RootElement;
            JsonElement summary = root.TryGetProperty("summary", out JsonElement found)
                ? found
                : default;

            var failures = new List<(string, string, string, string)>();
            if (root.TryGetProperty("cells", out JsonElement cells) && cells.ValueKind == JsonValueKind.Array)
            {
                foreach (JsonElement cell in cells.EnumerateArray())
                {
                    if (cell.ValueKind == JsonValueKind.Object
                        && string.Equals(Text(cell, "status"), "FAIL", StringComparison.Ordinal))
                    {
                        failures.Add((
                            Text(cell, "status") ?? "FAIL",
                            Text(cell, "contract") ?? "?",
                            Text(cell, "day") ?? "?",
                            Text(cell, "reason") ?? ""));
                    }
                }
            }

            return new QualitySummary(
                Status: summary.ValueKind == JsonValueKind.Object ? Text(summary, "status") : null,
                CellsTotal: (int?)Number(summary, "cells_total"),
                CellsPass: (int?)Number(summary, "cells_pass"),
                CellsFail: (int?)Number(summary, "cells_fail"),
                CellsUnknown: (int?)Number(summary, "cells_unknown"),
                FindingsTotal: (int?)Number(summary, "findings_total"),
                Failures: failures);
        }
        catch (AgentException error) when (error.Kind == AgentFailure.Http
                                           && error.Message.Contains("404", StringComparison.Ordinal))
        {
            // "no quality report for this dataset" is an answer, not a failure: it is the
            // difference between "not validated" and "validated and broken".
            return null;
        }
    }

    /// <summary>
    /// The API map, read from the specification the agent serves. Read rather than hard-coded, so
    /// the Developer Center cannot advertise a path that the agent does not answer — the drift this
    /// project already had once (docs/ui/UI-00-AUDIT-IA.md §4.1).
    /// </summary>
    public async Task<IReadOnlyList<PathRow>> GetApiPathsAsync(CancellationToken cancellation = default)
    {
        using JsonDocument document = await GetJsonAsync("/v1/openapi.json", cancellation).ConfigureAwait(false);
        var rows = new List<PathRow>();
        if (!document.RootElement.TryGetProperty("paths", out JsonElement paths)
            || paths.ValueKind != JsonValueKind.Object)
        {
            return rows;
        }

        foreach (JsonProperty entry in paths.EnumerateObject())
        {
            if (entry.Value.ValueKind != JsonValueKind.Object
                || !entry.Value.TryGetProperty("get", out JsonElement operation)
                || operation.ValueKind != JsonValueKind.Object)
            {
                continue;
            }

            string summary = Text(operation, "summary")
                ?? Text(operation, "description")
                ?? Text(operation, "operationId")
                ?? string.Empty;
            rows.Add(new PathRow("GET", entry.Name, summary));
        }

        return rows;
    }

    /// <summary>
    /// What the add-on says about itself. `required` names the capabilities this window needs; the
    /// agent answers which of them are missing — the window never guesses from a version number.
    /// </summary>
    public async Task<ConnectionReport> GetConnectionsAsync(
        IReadOnlyList<string>? required = null,
        CancellationToken cancellation = default)
    {
        string path = "/v1/connections";
        if (required is { Count: > 0 })
        {
            path += "?required=" + Uri.EscapeDataString(string.Join(",", required));
        }

        using JsonDocument document = await GetJsonAsync(path, cancellation).ConfigureAwait(false);
        JsonElement root = document.RootElement;

        string? product = null;
        string? version = null;
        string? unknown = null;
        var features = new List<string>();
        if (root.TryGetProperty("addon", out JsonElement addon) && addon.ValueKind == JsonValueKind.Object)
        {
            product = Text(addon, "product");
            version = Text(addon, "version");
            features.AddRange(Texts(addon, "features"));
            IReadOnlyList<string> unconfirmed = Texts(addon, "unknown_features");
            unknown = unconfirmed.Count == 0 ? null : string.Join(", ", unconfirmed);
        }

        return new ConnectionReport(
            Status: Text(root, "status") ?? "UNKNOWN",
            Reason: Text(root, "reason") ?? string.Empty,
            Pipe: Text(root, "pipe") ?? string.Empty,
            Missing: Texts(root, "missing"),
            AddonProduct: product,
            AddonVersion: version,
            Features: features,
            AddonUnknownFeatures: unknown);
    }

    /// <summary>
    /// One price snapshot. A closed pipe answers 503 with `verdict: UNKNOWN` — that is an answer,
    /// not a failure of this method, so it comes back as a snapshot with the agent's sentence.
    /// </summary>
    public async Task<QuoteSnapshot> GetQuoteAsync(
        string instrument,
        string contract,
        double maxAgeSeconds,
        CancellationToken cancellation = default)
    {
        string path = "/v1/quotes"
            + "?instrument=" + Uri.EscapeDataString(instrument)
            + "&contract=" + Uri.EscapeDataString(contract)
            + "&max_age=" + maxAgeSeconds.ToString("0.###", CultureInfo.InvariantCulture);

        (int status, JsonDocument? document) = await TryGetJsonAsync(path, cancellation).ConfigureAwait(false);
        using (document)
        {
            JsonElement root = document is null ? default : document.RootElement;
            if (status == 200 && root.ValueKind == JsonValueKind.Object)
            {
                JsonElement quote = root.TryGetProperty("quote", out JsonElement payload)
                    && payload.ValueKind == JsonValueKind.Object
                        ? payload
                        : default;
                JsonElement verdict = root.TryGetProperty("verdict", out JsonElement judged)
                    && judged.ValueKind == JsonValueKind.Object
                        ? judged
                        : default;
                long? taken = quote.ValueKind == JsonValueKind.Object ? Number(quote, "taken_utc_us") : null;
                return new QuoteSnapshot(
                    Verdict: Text(verdict, "status") ?? "UNKNOWN",
                    Reason: Text(verdict, "reason"),
                    Price: quote.ValueKind == JsonValueKind.Object ? (double?)Number(quote, "last") : null,
                    AgeSeconds: verdict.ValueKind == JsonValueKind.Object
                        ? (double?)Number(verdict, "age_seconds")
                        : null,
                    TakenLocal: taken is long micros
                        ? DateTimeOffset.FromUnixTimeMilliseconds(micros / 1000).ToLocalTime()
                            .ToString("yyyy-MM-dd HH:mm:ss", CultureInfo.CurrentCulture)
                        : null,
                    Error: null);
            }

            string error = Text(root, "error") ?? $"{status} on {path}";
            if (status == 503)
            {
                // No price is not a price of zero: the snapshot exists and stays empty.
                return new QuoteSnapshot("UNKNOWN", null, null, null, null, error);
            }

            throw new AgentException(AgentFailure.Http, error);
        }
    }

    /// <summary>The pairing record, read from the agent's state. Nothing is sent anywhere.</summary>
    public async Task<QrilPairing> GetQrilAsync(CancellationToken cancellation = default)
    {
        using JsonDocument document = await GetJsonAsync("/v1/integrations/qril", cancellation)
            .ConfigureAwait(false);
        JsonElement root = document.RootElement;
        return new QrilPairing(
            Paired: root.TryGetProperty("paired", out JsonElement paired)
                && paired.ValueKind == JsonValueKind.True,
            Transport: Text(root, "transport") ?? "—",
            Endpoint: Text(root, "endpoint"),
            AccountId: Text(root, "account_id"),
            Membership: Text(root, "membership"),
            ExpiresAt: Text(root, "expires_at"),
            Problem: Text(root, "problem"));
    }

    /// <summary>The doctor's lines — the same sentences `qrconnect doctor` prints.</summary>
    public async Task<DiagnosticsReport> GetDiagnosticsAsync(CancellationToken cancellation = default)
    {
        using JsonDocument document = await GetJsonAsync("/v1/diagnostics", cancellation)
            .ConfigureAwait(false);
        JsonElement root = document.RootElement;
        var problems = new List<string>();
        if (root.TryGetProperty("config", out JsonElement config) && config.ValueKind == JsonValueKind.Object)
        {
            problems.AddRange(Texts(config, "problems"));
        }

        return new DiagnosticsReport(
            Version: Text(root, "version") ?? "—",
            Root: Text(root, "root"),
            TokenFile: Text(root, "api_token"),
            Doctor: Texts(root, "doctor"),
            ConfigProblems: problems);
    }

    /// <summary>
    /// The trade-sync datasets: executions, derived trades, positions, accounts. Counts come from
    /// each manifest, so a tree with no files says zero instead of "empty-looking".
    /// </summary>
    public async Task<IReadOnlyList<ExecutionDataset>> GetExecutionDatasetsAsync(
        CancellationToken cancellation = default)
    {
        using JsonDocument document = await GetJsonAsync("/v1/executions", cancellation)
            .ConfigureAwait(false);
        var rows = new List<ExecutionDataset>();
        if (!document.RootElement.TryGetProperty("datasets", out JsonElement datasets)
            || datasets.ValueKind != JsonValueKind.Array)
        {
            return rows;
        }

        foreach (JsonElement entry in datasets.EnumerateArray())
        {
            int files = 0;
            long written = 0;
            if (entry.TryGetProperty("by_tree", out JsonElement trees) && trees.ValueKind == JsonValueKind.Object)
            {
                foreach (JsonProperty tree in trees.EnumerateObject())
                {
                    if (tree.Value.ValueKind != JsonValueKind.Object)
                    {
                        continue;
                    }

                    files += (int)(Number(tree.Value, "files") ?? 0);
                    written += Number(tree.Value, "rows") ?? 0;
                }
            }

            rows.Add(new ExecutionDataset(
                Name: Text(entry, "name") ?? "?",
                Trees: Texts(entry, "trees"),
                Files: files,
                Rows: written,
                DatasetId: Text(entry, "dataset_id")));
        }

        return rows;
    }

    private async Task<JsonDocument> GetJsonAsync(string path, CancellationToken cancellation)
    {
        HttpResponseMessage response;
        try
        {
            response = await _http.GetAsync(path, cancellation).ConfigureAwait(false);
        }
        catch (TaskCanceledException error) when (!cancellation.IsCancellationRequested)
        {
            throw new AgentException(AgentFailure.Unreachable, "the agent did not answer in 8 s", error);
        }
        catch (HttpRequestException error)
        {
            throw new AgentException(
                AgentFailure.Unreachable,
                $"nothing is listening on {BaseAddress}",
                error);
        }

        using (response)
        {
            if (response.StatusCode == HttpStatusCode.Unauthorized)
            {
                throw new AgentException(AgentFailure.Refused, "401 — the token was refused");
            }

            if (!response.IsSuccessStatusCode)
            {
                throw new AgentException(
                    AgentFailure.Http,
                    $"{(int)response.StatusCode} {response.ReasonPhrase} on {path}");
            }

            string body = await response.Content.ReadAsStringAsync(cancellation).ConfigureAwait(false);
            try
            {
                return JsonDocument.Parse(body);
            }
            catch (JsonException error)
            {
                throw new AgentException(AgentFailure.BadAnswer, $"{path} answered with invalid JSON", error);
            }
        }
    }

    /// <summary>
    /// A GET whose non-2xx answers are data, not exceptions. Used where the agent states a verdict
    /// with a status code (503 = no price on the pipe) and the window must show that sentence.
    /// Transport and 401 failures still throw: those the window has to render as states.
    /// </summary>
    private async Task<(int Status, JsonDocument? Document)> TryGetJsonAsync(
        string path,
        CancellationToken cancellation)
    {
        HttpResponseMessage response;
        try
        {
            response = await _http.GetAsync(path, cancellation).ConfigureAwait(false);
        }
        catch (TaskCanceledException error) when (!cancellation.IsCancellationRequested)
        {
            throw new AgentException(AgentFailure.Unreachable, "the agent did not answer in 8 s", error);
        }
        catch (HttpRequestException error)
        {
            throw new AgentException(
                AgentFailure.Unreachable,
                $"nothing is listening on {BaseAddress}",
                error);
        }

        using (response)
        {
            if (response.StatusCode == HttpStatusCode.Unauthorized)
            {
                throw new AgentException(AgentFailure.Refused, "401 — the token was refused");
            }

            string body = await response.Content.ReadAsStringAsync(cancellation).ConfigureAwait(false);
            int status = (int)response.StatusCode;
            try
            {
                return (status, JsonDocument.Parse(string.IsNullOrWhiteSpace(body) ? "{}" : body));
            }
            catch (JsonException error)
            {
                throw new AgentException(AgentFailure.BadAnswer, $"{path} answered with invalid JSON", error);
            }
        }
    }

    /// <summary>The strings of a JSON array; an absent or non-array value is an empty list, not null.</summary>
    private static IReadOnlyList<string> Texts(JsonElement element, string name)
    {
        var values = new List<string>();
        if (element.ValueKind != JsonValueKind.Object
            || !element.TryGetProperty(name, out JsonElement value)
            || value.ValueKind != JsonValueKind.Array)
        {
            return values;
        }

        foreach (JsonElement item in value.EnumerateArray())
        {
            values.Add(item.ToString());
        }

        return values;
    }

    private async Task<JsonDocument> PostJsonAsync(
        string path,
        IDictionary<string, object?>? body,
        CancellationToken cancellation)
    {
        // Always a JSON object, even for an action: the agent answers "empty body" with a 400, and
        // an action that needs no arguments still needs a body to be a POST this server accepts.
        string json = body is null ? "{}" : JsonSerializer.Serialize(body);
        using var content = new StringContent(json, System.Text.Encoding.UTF8, "application/json");

        HttpResponseMessage response;
        try
        {
            response = await _http.PostAsync(path, content, cancellation).ConfigureAwait(false);
        }
        catch (TaskCanceledException error) when (!cancellation.IsCancellationRequested)
        {
            throw new AgentException(AgentFailure.Unreachable, "the agent did not answer in 8 s", error);
        }
        catch (HttpRequestException error)
        {
            throw new AgentException(
                AgentFailure.Unreachable,
                $"nothing is listening on {BaseAddress}",
                error);
        }

        using (response)
        {
            string text = await response.Content.ReadAsStringAsync(cancellation).ConfigureAwait(false);
            if (response.StatusCode == HttpStatusCode.Unauthorized)
            {
                throw new AgentException(
                    AgentFailure.Refused,
                    "401 — the token was refused. A write needs the token in the header, not the browse cookie.");
            }

            JsonDocument parsed;
            try
            {
                parsed = JsonDocument.Parse(string.IsNullOrWhiteSpace(text) ? "{}" : text);
            }
            catch (JsonException error)
            {
                throw new AgentException(AgentFailure.BadAnswer, $"{path} answered with invalid JSON", error);
            }

            if (!response.IsSuccessStatusCode)
            {
                // The agent's own sentence is the reason ("already holds a COMPLETE dataset",
                // "one dataset directory has one writer"). Re-wording it here would be a second
                // opinion about a decision the agent already made.
                string? error = Text(parsed.RootElement, "error");
                string? detail = Text(parsed.RootElement, "detail");
                string message = string.Join(
                    " — ",
                    new[] { $"{(int)response.StatusCode} {error}".Trim(), detail }
                        .Where(part => !string.IsNullOrWhiteSpace(part)));
                parsed.Dispose();
                throw new AgentException(AgentFailure.Http, message);
            }

            return parsed;
        }
    }

    private static string? Text(JsonElement element, string name)
    {
        if (element.ValueKind != JsonValueKind.Object
            || !element.TryGetProperty(name, out JsonElement value))
        {
            return null;
        }

        return value.ValueKind switch
        {
            JsonValueKind.String => value.GetString(),
            JsonValueKind.Number => value.GetRawText(),
            JsonValueKind.True => "true",
            JsonValueKind.False => "false",
            _ => null,
        };
    }

    /// <summary>A measured rate as the agent reported it; null when it stated none.</summary>
    private static double? Rate(JsonElement element)
    {
        if (element.ValueKind != JsonValueKind.Object)
        {
            return null;
        }

        return element.TryGetProperty("rows_per_second", out JsonElement value)
            && value.ValueKind == JsonValueKind.Number
                ? value.GetDouble()
                : null;
    }

    private static long? Number(JsonElement element, string name)
    {
        if (element.ValueKind != JsonValueKind.Object
            || !element.TryGetProperty(name, out JsonElement value))
        {
            return null;
        }

        if (value.ValueKind == JsonValueKind.Number && value.TryGetInt64(out long number))
        {
            return number;
        }

        if (value.ValueKind == JsonValueKind.String
            && long.TryParse(value.GetString(), NumberStyles.Integer, CultureInfo.InvariantCulture, out long parsed))
        {
            return parsed;
        }

        return null;
    }

    public void Dispose() => _http.Dispose();
}
