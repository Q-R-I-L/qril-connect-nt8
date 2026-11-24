using System;
using System.Windows;
using QRIL.Connect.DesignSystem;

namespace QRIL.Connect.Desktop;

public partial class App : Application
{
    protected override void OnStartup(StartupEventArgs e)
    {
        base.OnStartup(e);

        // Palette and language before the first window: theme first, then anything visual.
        ThemeResources.ApplyToApplication(
            theme: ArgumentValue(e.Args, "--theme"),
            language: ArgumentValue(e.Args, "--lang"));

        var window = new MainWindow();
        MainWindow = window;
        window.Show();
    }

    private static string? ArgumentValue(string[] args, string name)
    {
        for (int index = 0; index < args.Length; index++)
        {
            if (string.Equals(args[index], name, StringComparison.Ordinal) && index + 1 < args.Length)
            {
                return args[index + 1];
            }

            if (args[index].StartsWith(name + "=", StringComparison.Ordinal))
            {
                return args[index][(name.Length + 1)..];
            }
        }

        return null;
    }
}
