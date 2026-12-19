using System.IO;
using System.Text.Json.Nodes;

namespace QrilConnector.Core
{
    /// <summary>
    /// The switches from the configuration file (<c>%LOCALAPPDATA%\QRIL Connect\connect.json</c>,
    /// older installations <c>C:\qril\connect.json</c>), as pure functions: text in,
    /// decision out. Pure functions because the decision must be testable — the add-on
    /// itself is net48 and cannot be compiled on the build host, this class can.
    /// </summary>
    /// <remarks>
    /// Two switches with **opposite** defaults, and that is intentional:
    /// <list type="bullet">
    /// <item><see cref="ConnectOnStartupAllowed"/> is **off** by default. It permanently changes a
    /// setting of the trading computer (NinjaTrader remembers it), and an add-on that
    /// arms connections without asking on first start is exactly finding S9 of the audit.
    /// Only an explicit <c>1</c> turns it on.</item>
    /// <item><see cref="HistoryPipeEnabled"/> is **on** by default. It opens a local pipe
    /// and changes nothing on the trading computer; only an explicit <c>0</c> turns it off.</item>
    /// </list>
    /// A broken file always decides for the safe side: connection no, pipe yes.
    /// </remarks>
    public static class AddonSwitches
    {
        /// <summary>Name of the switch in the configuration file.</summary>
        public const string ConnectOnStartupKey = "connect_on_startup";

        /// <summary>Name of the history pipe switch.</summary>
        public const string HistoryPipeKey = "history_pipe";

        /// <summary>
        /// Path of the switch file used by earlier builds. It is still read when it exists and the
        /// preferred per-user file does not, so an existing installation keeps its switches.
        /// </summary>
        public const string LegacyConfigPath = @"C:\qril\connect.json";

        /// <summary>
        /// The preferred switch file under the user's local application data:
        /// <c>%LOCALAPPDATA%\QRIL Connect\connect.json</c>. A normal user may write there; the
        /// legacy path needs administrator rights on a fresh machine (WP-02 audit gate).
        /// </summary>
        public static string PreferredConfigPath(string? localAppData)
        {
            if (string.IsNullOrWhiteSpace(localAppData))
            {
                return LegacyConfigPath;
            }

            return Path.Combine(localAppData.TrimEnd('\\', '/'), "QRIL Connect", "connect.json");
        }

        /// <summary>
        /// Which file to read: the preferred one if it exists, else the legacy one if that exists,
        /// else the preferred path (so the read finds no file and the safe defaults apply).
        /// </summary>
        public static string ResolveConfigPath(string? localAppData, bool preferredExists, bool legacyExists)
        {
            string preferred = PreferredConfigPath(localAppData);
            if (preferredExists)
            {
                return preferred;
            }

            return legacyExists ? LegacyConfigPath : preferred;
        }

        /// <summary>
        /// May the add-on set <c>ConnectOnStartup</c>? Only with an explicit 1 — if the key is
        /// missing, the text is broken or it is 0, it stays off.
        /// </summary>
        public static bool ConnectOnStartupAllowed(string? configJson)
        {
            return Flag(configJson, ConnectOnStartupKey, defaultOn: false);
        }

        /// <summary>
        /// Is the history pipe on? On by default; only an explicit 0 turns it off.
        /// </summary>
        public static bool HistoryPipeEnabled(string? configJson)
        {
            return Flag(configJson, HistoryPipeKey, defaultOn: true);
        }

        private static bool Flag(string? configJson, string key, bool defaultOn)
        {
            if (string.IsNullOrWhiteSpace(configJson))
            {
                return defaultOn;
            }

            JsonNode? node;
            try
            {
                node = JsonNode.Parse(configJson);
            }
            catch
            {
                // A broken file is no reason to leave the safe default.
                return defaultOn;
            }

            if (node is not JsonObject config)
            {
                return defaultOn;
            }

            JsonNode? value = config[key];
            if (value == null)
            {
                return defaultOn;
            }

            string text = value.ToString();
            if (!int.TryParse(text, out int number))
            {
                return defaultOn;
            }

            return defaultOn ? number != 0 : number == 1;
        }
    }
}
