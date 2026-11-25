using System.Text.Json.Nodes;

namespace QrilConnector.Core
{
    /// <summary>
    /// Die Schalter aus <c>C:\qril\connect.json</c>, als reine Funktionen: Text rein, Entscheidung
    /// raus. Reine Funktionen, weil die Entscheidung prüfbar sein muss — das Add-on selbst ist
    /// net48 und lässt sich auf dem Buildhost nicht kompilieren, diese Klasse schon.
    /// </summary>
    /// <remarks>
    /// Zwei Schalter mit **gegensätzlichen** Vorgaben, und das ist Absicht:
    /// <list type="bullet">
    /// <item><see cref="ConnectOnStartupAllowed"/> ist standardmäßig **aus**. Es verändert eine
    /// Einstellung des Handelsrechners dauerhaft (NinjaTrader merkt sie sich), und ein Add-on, das
    /// beim ersten Start ungefragt Verbindungen scharf macht, ist genau der Befund S9 des Audits.
    /// Nur ein ausdrückliches <c>1</c> schaltet ein.</item>
    /// <item><see cref="HistoryPipeEnabled"/> ist standardmäßig **an**. Es öffnet ein lokales Rohr
    /// und verändert nichts am Handelsrechner; nur ein ausdrückliches <c>0</c> schaltet ab.</item>
    /// </list>
    /// Eine kaputte Datei entscheidet jeweils für die sichere Seite: Verbindung nein, Rohr ja.
    /// </remarks>
    public static class AddonSwitches
    {
        /// <summary>Name des Schalters in der Konfigurationsdatei.</summary>
        public const string ConnectOnStartupKey = "connect_on_startup";

        /// <summary>Name des History-Rohr-Schalters.</summary>
        public const string HistoryPipeKey = "history_pipe";

        /// <summary>
        /// Darf das Add-on <c>ConnectOnStartup</c> setzen? Nur bei ausdrücklichem 1 — fehlt der
        /// Schlüssel, ist der Text kaputt oder steht 0, bleibt es aus.
        /// </summary>
        public static bool ConnectOnStartupAllowed(string? configJson)
        {
            return Flag(configJson, ConnectOnStartupKey, defaultOn: false);
        }

        /// <summary>
        /// Ist das History-Rohr an? Standard an; nur ein ausdrückliches 0 schaltet ab.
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
                // Eine kaputte Datei ist kein Grund, die sichere Vorgabe zu verlassen.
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
