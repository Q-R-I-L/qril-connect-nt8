using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

namespace QRIL.Connect.Desktop.Views;

/// <summary>
/// A screen whose source does not exist yet, said out loud. It never renders a number and never
/// renders a control that would not work: the state, the missing piece and the reason are enough.
/// </summary>
public partial class NoticeView : UserControl, IPage
{
    public NoticeView(string headingKey, string titleKey, string reasonKey, string pillKey)
    {
        InitializeComponent();
        Heading.Text = (string)FindResource(headingKey);
        TitleText.Text = (string)FindResource(titleKey);
        ReasonText.Text = (string)FindResource(reasonKey);
        PillText.Text = (string)FindResource(pillKey);

        Pill.Style = (Style)FindResource("Pill.Unknown");
        var foreground = (Brush)FindResource("Brush.unknown.fg");
        PillText.Foreground = foreground;
        PillGlyph.Foreground = foreground;
    }

    /// <summary>Nothing to fetch: the screen is the statement.</summary>
    public Task RefreshAsync(CancellationToken cancellation = default) => Task.CompletedTask;
}
