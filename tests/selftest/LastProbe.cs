using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text.Json.Nodes;
using System.Threading;
using QrilConnector.Core;

namespace QrilConnector.SelfTest
{
    /// <summary>
    /// Lastprüfstand des Sendewegs gegen einen ABSICHTLICH langsamen Server.
    /// </summary>
    /// <remarks>
    /// <para><b>Warum es das gibt (gemessen 29.10.2026, Zielsystem):</b> unter Last
    /// stand der Puffer auf 20 000 (Kapazität), 12 521 Frames wurden verworfen
    /// (58 % Quotes), danach war das Protokoll STILL und die Verbindung
    /// DISCONNECTED. Ohne einen Prüfstand, der diese Last erzeugt, ist jede
    /// Aussage über den Puffer eine Vermutung.</para>
    /// <para><b>Was gemessen wird:</b> (1) der Pufferstand über die Zeit, (2) die
    /// Dauer der EINREIHUNG — das ist der NT8-Tick-Handler; blockiert sie, friert
    /// die Oberfläche, (3) ob der Heartbeat beim Server noch ankommt, während der
    /// Puffer voll ist, (4) ob die Sitzung von selbst endet und mit welcher
    /// Meldung.</para>
    /// <para>Der Server liest langsam; damit schließt sich das TCP-Fenster und
    /// ``SendAsync`` blockiert — genau der Zustand, in dem der Client am 29.10.
    /// still wurde.</para>
    /// </remarks>
    internal static class LastProbe
    {
        public static int Run(string[] args)
        {
            // --last <url> <sekunden> <frames/s> [instrumente]
            string url = args.Length > 1 ? args[1] : "ws://127.0.0.1:8599";
            double sekunden = args.Length > 2 ? double.Parse(args[2]) : 30;
            int rate = args.Length > 3 ? int.Parse(args[3]) : 2000;
            int instrumente = args.Length > 4 ? int.Parse(args[4]) : 2;
            int kapazitaet = args.Length > 5 ? int.Parse(args[5]) : 4000;

            string dir = Path.Combine(Path.GetTempPath(), "qril_last_" + Guid.NewGuid().ToString("N"));
            Directory.CreateDirectory(dir);
            var optionen = new ConnectorOptions
            {
                Url = url,
                DeviceId = "dev_last",
                Secret = "lastprobe",
                SpoolPath = Path.Combine(dir, "frames.log"),
                // Kleiner Deckel: die Kapazitätsgrenze soll im Lauf erreichbar sein,
                // ohne 20 000 Frames (≈ 20 MB) schreiben zu müssen.
                SpoolCapacity = kapazitaet,
                HeartbeatSeconds = 5
            };

            var zeilen = new List<string>();
            var protokoll = new List<string>();
            var zustaende = new List<string>();
            Logger.Sink = m => { lock (protokoll) protokoll.Add(m); };

            using var client = new ConnectorClient(optionen, new RuheHost());
            client.StatusChanged += (s, r) => { lock (zustaende) zustaende.Add(s + ": " + r); };
            client.Fault += e => { lock (zustaende) zustaende.Add("FAULT: " + Erste(e)); };

            // Messlatte der Einreihung
            var dauern = new long[2_000_000];
            int dauerIx = 0;
            var abbruch = new CancellationTokenSource();

            client.Start();

            var proben = new List<(double t, int offen, long verworfen, long quotes, long gesendet)>();
            var takt = Stopwatch.StartNew();
            var leser = new Thread(() =>
            {
                while (!abbruch.IsCancellationRequested)
                {
                    proben.Add((Math.Round(takt.Elapsed.TotalSeconds, 1), client.Pending,
                                client.Dropped, client.DroppedQuotes, client.Sent));
                    Thread.Sleep(500);
                }
            }) { IsBackground = true };
            leser.Start();

            var sender = new List<Thread>();
            for (int i = 0; i < instrumente; i++)
            {
                int nr = i;
                var th = new Thread(() =>
                {
                    string inst = "Globex:MNQ 12-26#" + nr;
                    // 2/3 Quotes, 1/3 Last — wie im echten NT8-Strom.
                    int jeSekunde = rate / instrumente;
                    long naechste = 0;
                    int zaehler = 0;
                    var sw = Stopwatch.StartNew();
                    decimal preis = 29800.25m;
                    while (!abbruch.IsCancellationRequested)
                    {
                        naechste++;
                        double soll = naechste * 1000.0 / jeSekunde;
                        double ist = sw.Elapsed.TotalMilliseconds;
                        if (soll > ist) Thread.Sleep((int)Math.Min(50, soll - ist));
                        bool last = (zaehler++ % 3) == 0;
                        string seite = last ? "last" : (zaehler % 2 == 0 ? "bid" : "ask");
                        long t0 = Stopwatch.GetTimestamp();
                        try
                        {
                            client.PublishTick(inst, preis, last ? 2m : 1m, DateTime.UtcNow, seite);
                        }
                        catch (Exception ex)
                        {
                            lock (zustaende) zustaende.Add("EINREIHEN: " + Erste(ex.ToString()));
                            return;
                        }
                        long dt = Stopwatch.GetTimestamp() - t0;
                        int ix = Interlocked.Increment(ref dauerIx) - 1;
                        if (ix < dauern.Length) dauern[ix] = dt;
                    }
                }) { IsBackground = true };
                sender.Add(th);
                th.Start();
            }

            Thread.Sleep(TimeSpan.FromSeconds(sekunden));
            abbruch.Cancel();
            foreach (var th in sender) th.Join(2000);
            leser.Join(2000);

            int n = Math.Min(Interlocked.CompareExchange(ref dauerIx, 0, 0), dauern.Length);
            var ms = new List<double>(n);
            for (int i = 0; i < n; i++) ms.Add(dauern[i] * 1000.0 / Stopwatch.Frequency);
            ms.Sort();
            double P(double q) => ms.Count == 0 ? 0 : ms[Math.Min(ms.Count - 1, (int)(q * ms.Count))];

            try { client.StopAsync().Wait(3000); } catch { }

            var ergebnis = new JsonObject
            {
                ["url"] = url,
                ["sekunden"] = sekunden,
                ["frames_pro_s"] = rate,
                ["instrumente"] = instrumente,
                ["kapazitaet"] = optionen.SpoolCapacity,
                ["segmentwechsel"] = client.Segmentwechsel,
                ["heartbeat_s"] = optionen.HeartbeatSeconds,
                ["einreihungen"] = n,
                ["einreih_ms_p50"] = Math.Round(P(0.50), 3),
                ["einreih_ms_p95"] = Math.Round(P(0.95), 3),
                ["einreih_ms_p99"] = Math.Round(P(0.99), 3),
                ["einreih_ms_max"] = Math.Round(ms.Count == 0 ? 0 : ms[ms.Count - 1], 3),
                ["offen_max"] = MaxOffen(proben),
                ["verworfen"] = client.Dropped,
                ["verworfen_quotes"] = client.DroppedQuotes,
                ["verworfen_kurs"] = client.DroppedKurs,
                ["gesendet"] = client.Sent,
                ["empfangen"] = client.Received,
                ["status"] = client.Status.ToString(),
                ["zustaende"] = Zustaende(zustaende),
                ["proben"] = Proben(proben),
                ["protokoll"] = Protokoll(protokoll),
                // Sind die Maximal-Ausreisser GC-Pausen des Prüfstands selbst?
                ["gc_gen2"] = GC.CollectionCount(2),
                ["gc_pause_ms"] = Math.Round(GC.GetTotalPauseDuration().TotalMilliseconds, 1)
            };

            Console.WriteLine(ergebnis.ToJsonString());
            // Kurzfassung für das Auge
            Console.Error.WriteLine("offen_max=" + MaxOffen(proben)
                + " wechsel=" + client.Segmentwechsel
                + " verworfen=" + client.Dropped + " (quotes " + client.DroppedQuotes
                + ", kurs " + client.DroppedKurs + ")"
                + " gesendet=" + client.Sent + " einreih p95=" + Math.Round(P(0.95), 2) + "ms"
                + " max=" + Math.Round(ms.Count == 0 ? 0 : ms[ms.Count - 1], 1) + "ms"
                + " status=" + client.Status);
            try { Directory.Delete(dir, true); } catch { }
            return 0;
        }

        private static int MaxOffen(List<(double t, int offen, long verworfen, long quotes, long gesendet)> p)
        {
            int m = 0;
            foreach (var x in p) if (x.offen > m) m = x.offen;
            return m;
        }

        private static JsonArray Zustaende(List<string> z)
        {
            var a = new JsonArray();
            lock (z) foreach (var s in z) a.Add(JsonValue.Create(s));
            return a;
        }

        private static JsonArray Proben(List<(double t, int offen, long verworfen, long quotes, long gesendet)> p)
        {
            var a = new JsonArray();
            foreach (var x in p)
                a.Add(new JsonObject
                {
                    ["t"] = x.t, ["offen"] = x.offen, ["verworfen"] = x.verworfen,
                    ["quotes"] = x.quotes, ["gesendet"] = x.gesendet
                });
            return a;
        }

        private static JsonArray Protokoll(List<string> p)
        {
            var a = new JsonArray();
            lock (p) foreach (var s in p) a.Add(JsonValue.Create(s));
            return a;
        }

        private static string Erste(string s)
        {
            int i = s.IndexOf('\n');
            return (i < 0 ? s : s.Substring(0, i)).Trim();
        }

        private sealed class RuheHost : IHostAdapter
        {
            public string Platform => "ninjatrader";
            public string HostVersion => "8.1.8.4";
            public IEnumerable<string> Accounts => new[] { "Last-1" };
            public IEnumerable<string> AvailableInstruments => new[] { "MNQ" };
            public IEnumerable<AccountTrade> ReadAccountTrades(string accountId, DateTime? from, DateTime? to)
                => Array.Empty<AccountTrade>();
            public void Subscribe(string instrumentId) { }
            public void Unsubscribe(string instrumentId) { }
            public bool SubmitOrder(JsonObject intent, out string platformOrderId, out string error)
            {
                platformOrderId = ""; error = "gesperrt"; return false;
            }
            public bool CancelOrder(string clientOrderId, out string error) { error = "gesperrt"; return false; }
            public bool ChangeOrder(string clientOrderId, string? price, string? stop, string? qty, out string error)
            { error = "gesperrt"; return false; }
        }
    }
}
