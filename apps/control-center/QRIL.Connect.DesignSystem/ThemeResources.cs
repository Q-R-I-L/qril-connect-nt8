using System;
using System.Windows;

namespace QRIL.Connect.DesignSystem;

/// <summary>
/// The two axes of the design system: palette and language. Views name tokens and string keys;
/// everything else is swapped here, once.
/// </summary>
/// <remarks>
/// Deliberately tiny. A theme mechanism that grows logic becomes a second layout engine, and the
/// failure mode is a screen that looks right in one language and clipped in the other. The
/// styles themselves come from generated dictionaries, so this class can only choose, not change.
/// </remarks>
public static class ThemeResources
{
    /// <summary>Palette names the generated dictionaries provide.</summary>
    public static readonly string[] Themes = { "Dark", "Light" };

    /// <summary>Languages with a complete string dictionary. English is the default.</summary>
    public static readonly string[] Languages = { "en", "de" };

    public const string DefaultTheme = "Dark";
    public const string DefaultLanguage = "en";

    /// <summary>The palette and language most recently applied — what Chrome must show.</summary>
    public static string CurrentTheme { get; private set; } = DefaultTheme;
    public static string CurrentLanguage { get; private set; } = DefaultLanguage;

    /// <summary>
    /// Replace the theme and the string dictionary on the given resource host. Both are looked up
    /// by pack URI, so a missing dictionary fails loudly here instead of rendering empty labels.
    /// </summary>
    public static void Apply(ResourceDictionary host, string? theme = null, string? language = null)
    {
        ArgumentNullException.ThrowIfNull(host);

        string palette = Normalise(theme, Themes, DefaultTheme);
        string culture = Normalise(language, Languages, DefaultLanguage);
        CurrentTheme = palette;
        CurrentLanguage = culture;

        host.MergedDictionaries.Clear();
        host.MergedDictionaries.Add(Dictionary($"Themes/{palette}.xaml"));
        host.MergedDictionaries.Add(Dictionary($"Themes/Strings.{culture}.xaml"));
    }

    /// <summary>Apply to the running application, if there is one.</summary>
    public static void ApplyToApplication(string? theme = null, string? language = null)
    {
        if (Application.Current is { } app)
        {
            Apply(app.Resources, theme, language);
        }
    }

    private static string Normalise(string? asked, string[] known, string fallback)
    {
        if (string.IsNullOrWhiteSpace(asked))
        {
            return fallback;
        }

        foreach (string candidate in known)
        {
            if (string.Equals(candidate, asked, StringComparison.OrdinalIgnoreCase))
            {
                return candidate;
            }
        }

        // Refusing beats guessing: a typo in a switch must not silently render the default theme
        // and leave the operator wondering why the setting does nothing.
        throw new ArgumentException(
            $"unknown value '{asked}'; known: {string.Join(", ", known)}", nameof(asked));
    }

    private static ResourceDictionary Dictionary(string relative) =>
        new()
        {
            Source = new Uri(
                $"/QRIL.Connect.DesignSystem;component/{relative}",
                UriKind.RelativeOrAbsolute),
        };
}
