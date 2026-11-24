using System.Threading;
using System.Threading.Tasks;

namespace QRIL.Connect.Desktop;

/// <summary>The eleven areas the rail offers — one per line of the UI-00 inventory.</summary>
public enum NavArea
{
    Dashboard,
    Historical,
    Integrity,
    TradeSync,
    Quotes,
    Orders,
    Qril,
    Developer,
    Health,
    Settings,
    Limits,
}

/// <summary>A screen that can reload itself. The shell owns the states, the view owns the data.</summary>
public interface IPage
{
    Task RefreshAsync(CancellationToken cancellation = default);
}

/// <summary>A label/value pair as a screen shows it: no value without a stated source.</summary>
public sealed record FactRow(string Label, string Value, string? Note);

/// <summary>One row of the API map, read from <c>/v1/openapi.json</c> rather than hard-coded.</summary>
public sealed record PathRow(string Method, string Path, string Summary);
