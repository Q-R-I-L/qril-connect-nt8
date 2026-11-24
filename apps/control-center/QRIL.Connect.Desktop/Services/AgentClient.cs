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

public sealed record Health(string Tool, string Version, string Status);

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
    long? Rows,
    int? Partitions,
    string? Error);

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
            Text(root, "status") ?? "UNKNOWN");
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

            int? partitions = null;
            if (entry.TryGetProperty("progress", out JsonElement progress)
                && progress.ValueKind == JsonValueKind.Object)
            {
                partitions = (int?)Number(progress, "partitions");
            }

            rows.Add(new JobRow(
                JobId: Text(entry, "job_id") ?? "?",
                State: Text(entry, "state") ?? "?",
                Kind: Text(entry, "kind") ?? "?",
                Source: Text(entry, "source"),
                Rows: Number(entry, "rows"),
                Partitions: partitions,
                Error: Text(entry, "error")));
        }

        return rows;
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
