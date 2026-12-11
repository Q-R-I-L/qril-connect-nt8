using System;
using System.Collections.Generic;
using System.IO;
using System.Text;

namespace QrilConnector.Core
{
    /// <summary>
    /// Art eines gepufferten Frames — nur für die Verlustbuchhaltung. Der Puffer
    /// unterscheidet damit, WAS er unter Last wegwirft; ``Quote`` bleibt die
    /// Steuerentscheidung (Quote-Vorrang), ``Art`` ist die Messung danach.
    /// </summary>
    public enum FrameArt : byte
    {
        /// <summary>Kurs/Tick (``md.tick`` mit ``last``) — ein Datenpunkt.</summary>
        Kurs = 0,
        /// <summary>Konto-/Order-/Statusmeldung.</summary>
        Konto = 1,
        /// <summary>Kerze (``md.bar``) — mit ihr fällt eine ganze Minute Volumen.</summary>
        Kerze = 2,
    }

    /// <summary>
    /// Minimaler Logausgang der Kernbibliothek. Die Core weiss nicht, wohin
    /// geschrieben werden soll (NT8-Dateilog, Konsole, Test) — der Host setzt
    /// <see cref="Sink"/>. Fehlt er, passiert nichts: Loggen darf nie werfen.
    /// </summary>
    public static class Logger
    {
        public static Action<string> Sink;

        public static void Warn(string message)
        {
            try { Sink?.Invoke(message); } catch { }
        }
    }

    /// <summary>
    /// Kapazitätsbegrenzter, persistenter Puffer für Frames, die beim Abbruch
    /// der QRIL-Verbindung nicht verloren gehen dürfen (siehe ARCHITECTURE.md).
    /// </summary>
    /// <remarks>
    /// <para><b>Format.</b> Anhänge-Datei, je Datensatz: 4 Byte Länge
    /// (little endian) + UTF-8-JSON. Dazu ein Checkpoint
    /// (<c>*.ckpt</c>), der den Lesestand hält — ein Neustart des Connectors
    /// setzt dort fort, nicht am Anfang (sonst würden Ticks doppelt gesendet,
    /// und der Server sähe Sequenz-Duplikate).</para>
    /// <para><b>Überlaufstrategie (bewusst gewählt).</b> Ist der Puffer voll,
    /// wird der <i>älteste</i> Datensatz verworfen, nicht der neueste: für die
    /// Fortsetzung einer Zeitreihe ist das jüngste Fenster maßgeblich, und der
    /// Verlust wird als Lücke gemeldet (<see cref="Dropped"/>), nicht verschwiegen.
    /// Ein Puffer, der stattdessen neue Ereignisse wegwirft, „hält" alte Daten
    /// und verliert genau die, die der Chart braucht.</para>
    /// <para><b>Grenzen.</b> Dieser Puffer ist kein Archiv. Er überbrückt
    /// Verbindungsabbrüche (Minuten), nicht Tage. Alles darüber gehört in den
    /// Data Vault auf der Serverseite.</para>
    /// <para><b>Verwurf-Index (30.10.2026, gemessen).</b> Der alte Weg, den
    /// ältesten Datensatz zu verwerfen, öffnete <i>je verworfenem Frame</i> eine
    /// eigene Datei (<c>NextRecordEnd</c>). Unter Last (2 000 Frames/s am
    /// Prüfstand, auf Windows zusätzlich Virenscanner) sind das 2 000 Dateiöffnungen
    /// pro Sekunde — alle unter der Sperre, die auch der Tick-Handler braucht.
    /// Gemessen: Einreihung p99 16,5 ms, **max 588 ms**. Im Add-on heißt das:
    /// die NT8-Oberfläche friert ein, während der Markt läuft. Jetzt hält ein
    /// Index im Speicher (Ende-Offset + Ist-Quote) den Pufferstand; Verwerfen ist
    /// ein <c>Dequeue</c> ohne Dateizugriff, und der Puffer kennt die Art des
    /// verworfenen Frames — die einzige Zahl, die den Quote-Vorrang beweist.</para>
    /// </remarks>
    public sealed class FrameSpool : IDisposable
    {
        private readonly string _path;
        private readonly string _ckpt;
        private readonly int _maxRecords;
        private readonly object _sync = new object();
        private readonly object _verdreh = new object();
        //: Zweites Segment: die abgedrehte Datei, aus der noch gelesen wird.
        private readonly string _altPfad;
        //: Datei, aus der gerade gelesen wird (``_path`` oder ``_altPfad``).
        private string _lesePfad;
        //: Anzahl der Index-Einträge, die noch zum ALTEN Segment gehören. Erst
        //: wenn sie alle gelesen sind, darf zurückgewechselt werden — sonst
        //: zeigten ihre Offsets in die falsche Datei.
        private int _altOffen;
        private FileStream? _write;
        private long _dropped;
        private long _droppedQuotes;
        private long _droppedKurs;
        //: Getrennte Buchhaltung der verworfenen KERZEN. Eine Kerze ist kein
        //: Datenpunkt: mit ihr faellt eine ganze Minute Volumen aus dem Bestand.
        //: Ohne diese zwei Zahlen war der Verlust am 03.12.2026 nur „1–3 %" aus
        //: einer Gegenrechnung — nicht die Menge, die der Puffer selbst wegwarf.
        private long _droppedKerzen;
        private decimal _verlorenesKerzenvolumen;
        //: Frames, die ueber die Kapazitaet hinaus geschrieben wurden, weil vorne
        //: ein Einmal-Frame lag (Balken/Fill/Konto). Kein Verlust, nur Wachstum.
        private long _ueberKapazitaet;
        private DateTime _letzteUeberKapazitaet = DateTime.MinValue;
        private int _count;
        //: Frames seit dem letzten Festplatten-Sync (siehe Add).
        private int _seitFlush;
        private long _readOffset;
        //: Zuletzt geschriebener Checkpoint — Schreibvorgänge werden gedrosselt.
        private long _letzterCkptTick;
        /// <summary>Ein Datensatz im Puffer: wo er endet, ob er entbehrlich ist
        /// und — für die Verlustbuchhaltung — welche Art und welches Volumen er trägt.</summary>
        private struct Eintrag
        {
            public long Ende;
            public bool Quote;
            public FrameArt Art;
            public decimal Volumen;
            //: Darf dieser Frame bei vollem Puffer verdraengt werden? Ticks und
            //: Quotes ja — ein Balken, ein Fill oder eine Kontomeldung nein:
            //: die existieren genau einmal (Regel 4a, `qrl-order-state-reconciliation`).
            public bool Entbehrlich;
        }
        //: Alle Datensätze zwischen Lesestand und Schreibende, in Reihenfolge.
        //: <c>Count</c> dieser Warteschlange ist die Wahrheit über <see cref="_count"/>.
        private readonly Queue<Eintrag> _index = new Queue<Eintrag>();

        /// <param name="wechselMindestgroesse">
        /// Ab welcher Dateigröße abgedreht werden darf. Default 256 KiB: kleiner ist
        /// das Abdrehen teurer als das Wachsen (Prüfstand: 2 440 Wechsel in 15 s).
        /// </param>
        public FrameSpool(string path, int maxRecords = 20000, long wechselMindestgroesse = 256 * 1024)
        {
            if (maxRecords <= 0) throw new ArgumentOutOfRangeException(nameof(maxRecords));
            _maxRecords = maxRecords;
            _wechselMindestgroesse = wechselMindestgroesse;
            // Voll qualifiziert: die Eigenschaft ``Path`` dieser Klasse verdeckt
            // sonst ``System.IO.Path`` (CS1061).
            string ordner = System.IO.Path.GetDirectoryName(System.IO.Path.GetFullPath(path))!;
            Directory.CreateDirectory(ordner);
            _path = path;
            _altPfad = path + ".alt";
            _lesePfad = path;
            _ckpt = path + ".ckpt";
            LoadCheckpoint();
            _write = OpenWriteFile(path);

            // Ist die angestammte Datei nicht zu bekommen (z. B. weil der vorige
            // NT8-Prozess bei einem Neustart noch darauf sitzt), wird auf eine
            // prozesseigene Datei ausgewichen, statt den Connector gar nicht zu
            // starten. Der Ausweich kostet die Fortsetzung des alten Pufferinhalts —
            // und genau das wird geloggt, damit es nicht stillschweigend passiert.
            if (_write == null)
            {
                string ausweich = System.IO.Path.Combine(
                    ordner, "frames-" + System.Diagnostics.Process.GetCurrentProcess().Id + ".log");
                Logger.Warn("Spool " + path + " nicht oeffenbar — weiche aus auf " + ausweich);
                _path = ausweich;
                _altPfad = ausweich + ".alt";
                _lesePfad = ausweich;
                _ckpt = ausweich + ".ckpt";
                _write = OpenWriteFile(ausweich);
                _readOffset = 0;
                _dropped = 0;
            }
            if (_write == null)
                throw new IOException("Pufferspeicher nicht beschreibbar: " + path);
            _write.Seek(0, SeekOrigin.End);
            _count = IndexAufbauen();
        }

        public string Path => _path;
        /// <summary>
        /// Verworfene QUOTE-Frames (bid/ask). Getrennt gezaehlt, weil sie etwas
        /// anderes sind als ein verlorener Kurs: Quotes sind zwei Drittel des
        /// Stroms und fuer OHLCV entbehrlich, ein verlorener ``last``-Tick
        /// veraendert Volumen und Kerze.
        /// </summary>
        public long DroppedQuotes { get { lock (_sync) return _droppedQuotes; } }

        /// <summary>
        /// Verworfene KURS-Frames (Ticks mit ``last``, Kerzen, Kontomeldungen) —
        /// die Zahl, die im Betrieb **null bleiben muss**. Wächst sie, hat der
        /// Quote-Vorrang nicht gereicht und der Chart verliert Volumen.
        /// </summary>
        public long DroppedKurs { get { lock (_sync) return _droppedKurs; } }

        public long Dropped { get { lock (_sync) return _dropped; } }

        /// <summary>Verworfene KERZEN (``md.bar``) — je Kerze eine Minute Volumen.</summary>
        public long DroppedBars { get { lock (_sync) return _droppedKerzen; } }

        /// <summary>Das in verworfenen Kerzen steckende Volumen (Kontrakte).</summary>
        public decimal DroppedBarVolume { get { lock (_sync) return _verlorenesKerzenvolumen; } }

        /// <summary>Wie oft das Segment abgedreht wurde (Diagnose).</summary>
        public long Segmentwechsel { get { lock (_sync) return _wechsel; } }
        private long _wechsel;
        private long _letzteLeerMeldung;
        public int Pending { get { lock (_sync) return _count; } }

        /// <summary>
        /// Schreibt die Puffer auf die Platte. Wird aus dem Hintergrund-Takt gerufen,
        /// **nicht** aus dem Tick-Handler — dort waere es ein Sync im NT8-UI-Thread
        /// (genau das fror am 22.10. die Command-Center-Buttons ein).
        /// </summary>
        public void FlushToDisk()
        {
            lock (_sync)
            {
                if (_write == null) return;
                try { _write.Flush(true); _seitFlush = 0; } catch { }
            }
        }

        /// <summary>Schreibt einen Frame. Rückgabe false = verworfen (Puffer voll).</summary>
        /// <summary>
        /// Reiht einen Frame ein.
        ///
        /// <paramref name="quote"/> = der Frame ist ein Bid/Ask-Update. Ist der
        /// Puffer voll, wird dann NICHT der aelteste Frame verdraengt, sondern
        /// dieser neue Quote verworfen: am 23.10. lief der Puffer bei ~800
        /// Frames/s voll und die Verdraengung traf die aeltesten Frames —
        /// darunter ``last``-Ticks. Sichtbar wurde das als Luecken im
        /// Ticksstrom bei vollstaendig stimmenden Kerzen. Quotes zuerst zu
        /// opfern haelt Kurs und Volumen vollstaendig.
        /// <paramref name="entbehrlich"/> = der Frame darf bei vollem Puffer
        /// verdraengt werden. Vorgabe ist <c>false</c>: Ein Balken, ein Fill oder
        /// eine Kontomeldung existiert genau einmal und darf NICHT verschwinden,
        /// weil Plattenplatz knapp wird. Nur Momentaufnahmen (Tick, Quote) ruft
        /// der Client ausdruecklich als entbehrlich auf.
        /// </summary>
        public bool Enqueue(string json, bool quote = false,
                            FrameArt art = FrameArt.Kurs, decimal volumen = 0m,
                            bool entbehrlich = false)
        {
            byte[] payload = Encoding.UTF8.GetBytes(json);
            if (payload.Length > Protocol.MaxFrameBytes)
                throw new ArgumentException("Frame zu groß für den Puffer", nameof(json));

            lock (_sync)
            {
                if (_write == null) throw new ObjectDisposedException(nameof(FrameSpool));
                // HOCHWASSERMARKE (30.10.2026): Quotes werden ab der halben
                // Kapazität gar nicht mehr angenommen. Vorher entschied erst der
                // VOLLE Puffer über sie — dann lagen 50 % Quotes im Puffer und die
                // Verdraengung traf die ältesten Frames, also auch ``last``-Ticks.
                // Gemessen: 56 % der verlorenen Frames waren Kurse, obwohl Quotes
                // zwei Drittel des Stroms sind — der Vorrang wirkte praktisch nicht.
                if (quote && _count >= _maxRecords / 2)
                {
                    _droppedQuotes++;
                    _dropped++;              // Dropped = Summe aller Verluste
                    return false;
                }
                if (_count >= _maxRecords && quote)
                {
                    // Voll und der Neue ist entbehrlich: ihn verwerfen, den
                    // Bestand unangetastet lassen.
                    _droppedQuotes++;
                    _dropped++;
                    return false;
                }
                if (_count >= _maxRecords)
                {
                    // Verdraengen ist nur vorne moeglich: der Leser arbeitet
                    // sequenziell, ein Loch in der Mitte wuerde ihn stehen lassen.
                    bool vorneEntbehrlich = _index.Count > 0 && _index.Peek().Entbehrlich;
                    if (vorneEntbehrlich && VerwerfeAeltestes())
                    {
                        // verdraengt (Ticks/Quotes) — der neue Frame wird eingereiht
                    }
                    else if (entbehrlich)
                    {
                        // Der Neue ist selbst entbehrlich, vorne liegt ein
                        // Einmal-Frame: ihn abweisen, den Bestand unangetastet
                        // lassen. (Der Fall ohne Index zaehlt ebenfalls hier.)
                        _dropped++;
                        if (quote) _droppedQuotes++; else _droppedKurs++;
                        return false;
                    }
                    else
                    {
                        // Einmal-Frame bei vollem Puffer: NICHT verwerfen. Ein
                        // Balken/Fill/Kontostand ist nicht nachbestellbar, ein
                        // voller Puffer ist dagegen nur Plattenplatz. Gemessen
                        // 04.12.2026: 2,77 Mio Verwuerfe ohne einen einzigen
                        // Quote — genau die Frames, die der Server nicht
                        // nachholen kann.
                        _ueberKapazitaet++;
                        if ((DateTime.UtcNow - _letzteUeberKapazitaet).TotalSeconds >= 60)
                        {
                            _letzteUeberKapazitaet = DateTime.UtcNow;
                            Logger.Warn("Puffer ueber Kapazitaet: " + _count + " von "
                                        + _maxRecords + " — Einmal-Frame wird NICHT verworfen ("
                                        + _ueberKapazitaet + " seit Start)");
                        }
                    }
                }

                long start = _write.Length;
                byte[] len = BitConverter.GetBytes(payload.Length);
                _write.Write(len, 0, 4);
                _write.Write(payload, 0, payload.Length);
                // ``Flush(false)``: schiebt die Bytes in den OS-Puffer, OHNE
                // Festplatten-Sync. Das ist noetig, weil der LESER ein eigenes
                // FileStream oeffnet und nur sieht, was den Benutzer-Puffer verlassen
                // hat — ohne diesen Flush las er Muell ("Frame ist kein JSON: Invalid
                // control character", am Zielsystem 22.10. gesehen).
                // Der teure Sync (``Flush(true)``) laeuft NICHT hier, sondern im
                // 2-Sekunden-Takt ueber FlushToDisk(): er blockierte sonst NT8s
                // Oberflaechen-Thread (Command-Center-Buttons froren ein) und liess
                // den Marktdaten-Rueckstand auf 185 s wachsen.
                _write.Flush(false);
                long ende = start + 4 + payload.Length;
                _index.Enqueue(new Eintrag { Ende = ende, Quote = quote, Art = art,
                                             Volumen = volumen, Entbehrlich = entbehrlich });
                _count++;
            }
            return true;
        }

        /// <summary>
        /// Liest bis zu <paramref name="max"/> Datensätze und schiebt den
        /// Checkpoint hinter den letzten gelesenen. Der Aufrufer muss die
        /// Zustellung bestätigen, indem er das Ergebnis weiterverarbeitet —“
        /// ein „lesen und nicht senden" verliert die Frames (bewusst: kein
        /// doppeltes Senden bei unklarer Zustellung).
        /// </summary>
        /// <summary>
        /// Liest bis zu <paramref name="max"/> Frames, OHNE den Lesestand zu
        /// verschieben. Erst <see cref="Commit"/> macht sie endgueltig weg.
        /// </summary>
        /// <remarks>
        /// Warum getrennt: ein Drain vor dem Senden verliert bei jedem
        /// Verbindungsabbruch die bereits gelesenen Frames — sie sind aus dem
        /// Puffer weg, aber nie beim Server angekommen. Am Zielsystem als
        /// Lueckensprung messbar (gaps-Zaehler je Sitzung).
        /// </remarks>
        public List<string> Read(int max, out long endOffset)
        {
            var ergebnis = new List<string>(max);
            endOffset = _readOffset;
            lock (_sync)
            {
                if (_readOffset >= Laenge(_lesePfad))
                {
                    // Diagnose fuer den pathologischen Zustand „Frames offen, aber
                    // nichts lesbar": genau das ließ den Sender nach einem
                    // Segmentwechsel stillstehen (30.10.2026).
                    long jetzt = System.Diagnostics.Stopwatch.GetTimestamp();
                    if (_count > 0
                        && (jetzt - _letzteLeerMeldung) * 1000.0 / System.Diagnostics.Stopwatch.Frequency > 5000)
                    {
                        _letzteLeerMeldung = jetzt;
                        Logger.Warn("Puffer: " + _count + " offen, aber Lesestand "
                                    + _readOffset + " am Ende von " + _lesePfad
                                    + " (Laenge " + Laenge(_lesePfad) + ", Alt offen "
                                    + _altOffen + ", Index " + _index.Count + ")");
                    }
                    return ergebnis;
                }
                using (var read = new FileStream(_lesePfad, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
                {
                    read.Seek(_readOffset, SeekOrigin.Begin);
                    var lenBuf = new byte[4];
                    long pos = _readOffset;
                    while (ergebnis.Count < max)
                    {
                        if (read.Read(lenBuf, 0, 4) != 4) break;
                        int len = BitConverter.ToInt32(lenBuf, 0);
                        if (len <= 0 || len > Protocol.MaxFrameBytes) break;
                        var payload = new byte[len];
                        if (read.Read(payload, 0, len) != len) break;
                        ergebnis.Add(Encoding.UTF8.GetString(payload));
                        pos = read.Position;
                    }
                    endOffset = pos;
                }
            }
            return ergebnis;
        }

        /// <summary>
        /// Überspringt Frames, die älter als <paramref name="grenze"/> sind, und
        /// schiebt den Lesestand hinter den letzten veralteten.
        /// </summary>
        /// <remarks>
        /// Warum es das geben muss (gemessen 22.10. abends): im eingeschwungenen
        /// Betrieb laufen Produktion und Abfluss GLEICH schnell — ein einmal
        /// entstandener Rückstand bleibt dann für immer stehen. Gemessen: 81 s
        /// hinter der Uhr (enges Band, also kein Netz), Puffer dauerhaft am
        /// Anschlag, 12 Frames/s verworfen, nur ES kam durch. Ein Puffer, der von
        /// selbst nie leerer wird, muss beim Verbindungsaufbau auf den frischen
        /// Teil gekürzt werden: ein 80 s alter Tick ist im Chart wertlos, und der
        /// Server verwirft ihn ohnehin (Nachlieferungs-Grenze 180 s).
        ///
        /// **Nur Verwerfbares fällt (04.11.2026).** Bis hierher warf die Kürzung
        /// JEDEN Frame über 30 s weg — im Gerätelog stand „verworfen 769 935
        /// (davon Quotes 0)", also Trades, Balken und Kontomeldungen, die es nur
        /// einmal gibt. Ein Tick ist reproduzierbar (Chart zeigt ihn nicht mehr),
        /// ein Fill nicht. <paramref name="verwerfbar"/> entscheidet deshalb je
        /// Frame; der erste nicht verwerfbare Frame beendet die Kürzung, damit
        /// die Leseposition vor ihm stehen bleibt und er beim nächsten Schub
        /// mitgeht.
        /// </remarks>
        public int SkipStale(Func<string, DateTime?> zeitVon, DateTime grenze,
                            int max = 100_000, Func<string, bool> verwerfbar = null)
        {
            lock (_sync)
            {
                if (_readOffset >= Laenge(_lesePfad)) return 0;
                int uebersprungen = 0;
                long letzterVeralteter = _readOffset;
                using (var read = new FileStream(_lesePfad, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
                {
                    read.Seek(_readOffset, SeekOrigin.Begin);
                    var lenBuf = new byte[4];
                    while (uebersprungen < max)
                    {
                        if (read.Read(lenBuf, 0, 4) != 4) break;
                        int len = BitConverter.ToInt32(lenBuf, 0);
                        if (len <= 0 || len > Protocol.MaxFrameBytes) break;
                        var payload = new byte[len];
                        if (read.Read(payload, 0, len) != len) break;
                        string text = Encoding.UTF8.GetString(payload);
                        DateTime? t = zeitVon(text);
                        if (t.HasValue && t.Value >= grenze) break;   // ab hier frisch
                        // Ein Fill/Balken/Kontostand lässt sich nicht wiederholen —
                        // er bleibt im Puffer und geht beim nächsten Schub mit.
                        if (verwerfbar != null && !verwerfbar(text)) break;
                        letzterVeralteter = read.Position;
                        uebersprungen++;
                    }
                }
                if (uebersprungen > 0)
                {
                    _readOffset = letzterVeralteter;
                    Verbrauche(uebersprungen);
                    SaveCheckpoint(sofort: true);
                    _count = _index.Count;
                    SegmentWechseln();
                }
                return uebersprungen;
            }
        }

        /// <summary>Übernimmt einen gelesenen Block als zugestellt.</summary>
        /// <param name="anzahl">
        /// Anzahl der Frames im Block. Wird sie angegeben, wird der offene Stand
        /// fortgeschrieben (``_count - anzahl``) statt neu gezählt.
        /// </param>
        /// <remarks>
        /// Warum das kein Detail ist (gemessen 22.10. abends): ``CountRecords`` zählte
        /// jeden offenen Datensatz einzeln und öffnete dafür über ``NextRecordEnd``
        /// JEWEILS eine eigene Datei. Bei vollem Puffer (20 000) kostete ein Commit
        /// damit **~11 s** — der Sender schaffte 200 Frames je 11 s, der Puffer blieb
        /// voll, und über die Hälfte wurde verworfen. Auf einem Windows-VPS mit
        /// Virenscanner ist ein Datei-Öffnen teuer; 20 000 davon sind eine Sekundenarie.
        /// </remarks>
        public void Commit(long endOffset, int anzahl = -1)
        {
            lock (_sync)
            {
                if (endOffset <= _readOffset) return;
                _readOffset = endOffset;
                if (anzahl >= 0) Verbrauche(anzahl);
                else _count = IndexAufbauen();   // ohne Anzahl: aus der Datei neu zaehlen
                // Der Checkpoint wird gedrosselt geschrieben (siehe SaveCheckpoint):
                // er kostet drei Dateivorgänge unter DIESER Sperre — der Tick-Handler
                // wartet darauf. Gemessen im Prüfstand bei 125 Blöcken/s: p99 16,5 ms,
                // max 281 ms. Ein Verlustfenster von 250 ms ist der billigere Preis;
                // der Server ist ohnehin at-least-once (er entdoppelt über ``id``/``seq``).
                SaveCheckpoint();
                if (anzahl >= 0) _count = _index.Count;
                SegmentWechseln();
            }
        }

        public List<string> Drain(int max = 500)
        {
            var ergebnis = new List<string>(max);
            lock (_sync)
            {
                if (_readOffset < Laenge(_lesePfad))
                {
                    // Der Lese-Handle lebt NUR in diesem Block. Solange er offen ist,
                    // laesst Windows die Datei nicht loeschen; eine Kompaktierung darin
                    // scheitert und hinterlaesst einen geschlossenen Schreibstrom
                    // (am Zielsystem gemessen: "Cannot access a closed file").
                    using (var read = new FileStream(_lesePfad, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
                    {
                        read.Seek(_readOffset, SeekOrigin.Begin);
                        var lenBuf = new byte[4];
                        while (ergebnis.Count < max)
                        {
                            if (read.Read(lenBuf, 0, 4) != 4) break;
                            int len = BitConverter.ToInt32(lenBuf, 0);
                            if (len <= 0 || len > Protocol.MaxFrameBytes) { _readOffset = read.Position; break; }
                            var payload = new byte[len];
                            int got = read.Read(payload, 0, len);
                            if (got != len) break;
                            ergebnis.Add(Encoding.UTF8.GetString(payload));
                            _readOffset = read.Position;
                            if (_index.Count > 0) { _index.Dequeue(); if (_altOffen > 0) _altOffen--; }
                            _count = Math.Max(0, _count - 1);
                        }
                    }
                    SaveCheckpoint(sofort: true);
                }
                SegmentWechseln();
            }
            return ergebnis;
        }

        public void Dispose()
        {
            lock (_sync)
            {
                SaveCheckpoint(sofort: true);
                _write?.Flush(true);
                _write?.Dispose();
                _write = null;
            }
        }

        // ── intern ────────────────────────────────────────────────
        /// <summary>Verwirft den ältesten Datensatz — ohne Dateizugriff, mit Art.</summary>
        private bool VerwerfeAeltestes()
        {
            if (_index.Count == 0)
            {
                // Kein Index (z. B. Puffer gerade leer): dann gibt es nichts zu
                // verdrängen und der neue Frame wird abgewiesen statt zu wachsen.
                return false;
            }
            Eintrag alt = _index.Dequeue();
            if (_altOffen > 0) _altOffen--;
            _readOffset = alt.Ende;
            _count--;
            _dropped++;
            if (alt.Quote) _droppedQuotes++;
            else _droppedKurs++;
            if (alt.Art == FrameArt.Kerze)
            {
                _droppedKerzen++;
                _verlorenesKerzenvolumen += alt.Volumen;
            }
            SaveCheckpoint();
            // Auch das Verwerfen schiebt den Lesestand vor: ist damit der letzte
            // Eintrag des Altsegments weg, muss der Wechsel JETZT passieren. Sonst
            // liest der Sender weiter aus der alten Datei an einem Stand hinter
            // ihrem Ende — er bekommt nichts mehr, der Puffer läuft voll, und der
            // Kanal sieht tot aus, obwohl der Gegenpart schnell liest (im Prüfstand
            // gemessen: gesendet 542 bei 30 000 Frames).
            SegmentWechseln();
            return true;
        }

        /// <summary>Nimmt die ersten <paramref name="anzahl"/> Einträge aus dem Index.</summary>
        private void Verbrauche(int anzahl)
        {
            if (anzahl <= 0) return;
            for (int i = 0; i < anzahl && _index.Count > 0; i++)
            {
                _index.Dequeue();
                if (_altOffen > 0) _altOffen--;
            }
        }

        /// <summary>Ist der Frame eine Quote (Bid/Ask)? Billig, ohne JSON-Parser.</summary>
        private static bool IstQuote(string json)
        {
            return json.IndexOf("\"side\":\"bid\"", StringComparison.Ordinal) >= 0
                || json.IndexOf("\"side\":\"ask\"", StringComparison.Ordinal) >= 0;
        }

        private static long Laenge(string pfad)
        {
            try { return new FileInfo(pfad).Length; } catch (IOException) { return 0; }
        }

        /// <summary>
        /// Oeffnet die Pufferdatei mit begrenzten Wiederholungen. Ein Neustart von
        /// NT8 ueberlappt mit dem alten Prozess um Sekunden — in dieser Zeit ist die
        /// Datei gesperrt. Rueckgabe null heisst: endgueltig nicht oeffenbar.
        /// </summary>
        private static FileStream OpenWriteFile(string path, int versuche = 20)
        {
            for (int i = 1; i <= versuche; i++)
            {
                try
                {
                    var fs = new FileStream(path, FileMode.OpenOrCreate, FileAccess.ReadWrite,
                                            FileShare.ReadWrite);
                    if (i > 1) Logger.Warn("Spool " + path + " erst im Versuch " + i + " geoeffnet");
                    return fs;
                }
                catch (Exception ex)
                {
                    if (i == versuche)
                        Logger.Warn("Spool " + path + " nicht zu oeffnen: " + ex.Message);
                    System.Threading.Thread.Sleep(500);
                }
            }
            return null;
        }

        /// <summary>
        /// Baut den Index aus den vorhandenen Dateien auf und liefert die Anzahl.
        /// </summary>
        /// <remarks>
        /// Zwei Segmente sind möglich: das ALTE (``_path + ".alt"``), aus dem nach
        /// einem Abdrehen noch gelesen wird, und die laufende Datei. Die Reihenfolge
        /// im Index ist die Lese-Reihenfolge; der Checkpoint-Offset gilt für das
        /// Segment, aus dem zuletzt gelesen wurde. Ein Durchlauf je Datei, EINE
        /// geoeffnete Datei — der Aufwand entsteht beim Start, nicht je Frame.
        /// </remarks>
        private int IndexAufbauen()
        {
            _index.Clear();
            _altOffen = 0;
            _lesePfad = File.Exists(_altPfad) ? _altPfad : _path;
            if (_lesePfad != _path && _readOffset >= Laenge(_altPfad))
            {
                // Das Altsegment war beim Beenden schon fertig — wegraeumen.
                Loesche(_altPfad);
                _lesePfad = _path;
                _readOffset = 0;
            }
            if (_lesePfad == _path && _readOffset > Laenge(_path)) _readOffset = 0;

            int n = IndexAusDatei(_lesePfad, _readOffset);
            if (_lesePfad != _path)
            {
                _altOffen = n;
                n += IndexAusDatei(_path, 0);
            }
            return n;
        }

        /// <summary>Haengt alle Datensaetze ab <paramref name="ab"/> an den Index an.</summary>
        private int IndexAusDatei(string pfad, long ab)
        {
            int n = 0;
            if (!File.Exists(pfad)) return 0;
            try
            {
                using var read = new FileStream(pfad, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
                long offset = ab;
                var lenBuf = new byte[4];
                while (offset < read.Length)
                {
                    read.Seek(offset, SeekOrigin.Begin);
                    if (read.Read(lenBuf, 0, 4) != 4) break;
                    int len = BitConverter.ToInt32(lenBuf, 0);
                    if (len <= 0 || len > Protocol.MaxFrameBytes) break;
                    offset += 4 + len;
                    var payload = new byte[len];
                    read.Seek(offset - len, SeekOrigin.Begin);
                    bool quote = read.Read(payload, 0, len) == len
                                 && IstQuote(Encoding.UTF8.GetString(payload));
                    _index.Enqueue(new Eintrag { Ende = offset, Quote = quote });
                    n++;
                }
            }
            catch (IOException ex)
            {
                Logger.Warn("Puffer-Index aus " + pfad + " nicht lesbar: " + ex.Message);
            }
            return n;
        }

        /// <summary>Ist ein Abdrehen faellig? (billig, unter der Sperre)</summary>
        public bool UmdrehenFaellig()
        {
            lock (_sync) return UmdrehenFaelligIntern();
        }

        /// <remarks>
        /// Untergrenze 256 KiB: ohne sie dreht ein leerer Puffer bei jedem Schub
        /// (gemessen: 2 440 Wechsel in 15 s — das sind so viele Dateivorgänge wie
        /// Frames). Erst ab dieser Größe ist das Abdrehen billiger als das Wachsen.
        /// </remarks>
        private readonly long _wechselMindestgroesse;

        private bool UmdrehenFaelligIntern()
        {
            long laenge = Laenge(_path);
            return _altOffen == 0 && _lesePfad == _path && _readOffset > 0
                   && _readOffset >= laenge / 2 && laenge >= _wechselMindestgroesse;
        }

        /// <summary>
        /// Dreht das Segment ab: die bisherige Datei wird zur Lesequelle, eine neue
        /// leere Datei nimmt die neuen Frames auf. Umbenennen kostet nichts — es
        /// wird NICHTS kopiert.
        /// </summary>
        /// <remarks>
        /// <para><b>Warum nicht mehr kopiert wird (gemessen 30.10.2026).</b> Die alte
        /// Verdichtung kopierte die noch offene Haelfte der Datei, um den gelesenen
        /// Teil wegzuwerfen. Auch nach dem Herausziehen aus der Puffersperre blieb
        /// sie der laengste Einzelvorgang: ``Verdichtung 190 ms`` im Protokoll, und
        /// die Einreihung im Tick-Handler lag im selben Lauf bei max 190,3 ms — die
        /// Kopie konkurriert um dieselbe Platte wie das Anhaengen. Ein Segmentwechsel
        /// ist ein ``File.Move`` (Metadaten) plus eine neue Datei: kein Byte wird
        /// bewegt, der Stall faellt weg.</para>
        /// <para><b>Reihenfolge.</b> Der Schreibstrom wird geschlossen, BEVOR die
        /// Datei umbenannt wird (Windows laesst sie sonst nicht los), und danach neu
        /// geoeffnet. Der Lesestand bleibt gueltig, weil das Umbenennen die Offsets
        /// nicht veraendert.</para>
        /// </remarks>
        public bool Umdrehen()
        {
            lock (_verdreh)
            lock (_sync)
            {
                if (!UmdrehenFaelligIntern()) return false;
                long t0 = System.Diagnostics.Stopwatch.GetTimestamp();
                try
                {
                    _write?.Flush(false);
                    _write?.Dispose();
                    _write = null;
                    Loesche(_altPfad);
                    File.Move(_path, _altPfad);
                    _write = OpenWriteFile(_path);
                    if (_write == null) throw new IOException("neue Pufferdatei nicht anlegbar");
                    _lesePfad = _altPfad;
                    // Alle bisherigen Index-Eintraege gehoeren jetzt zum Altsegment.
                    _altOffen = _index.Count;
                    _wechsel++;
                    // Ist der Puffer leer (nichts ungelesen), ist das Altsegment mit
                    // dem Abdrehen schon fertig: sofort zurueck auf die neue Datei.
                    // Ohne diesen Schritt stand der Sender fuer immer am Ende der
                    // alten Datei — gemessen 30.10.2026: 691 Frames gesendet, dann
                    // „Puffer: 14341 offen, aber Lesestand am Ende von frames.log.alt".
                    SegmentWechseln();
                    SaveCheckpoint(sofort: true);
                }
                catch (Exception ex)
                {
                    Logger.Warn("Segmentwechsel fehlgeschlagen: " + ex.Message);
                    if (_write == null)
                    {
                        try
                        {
                            _write = new FileStream(_path, FileMode.OpenOrCreate,
                                                    FileAccess.Write, FileShare.Read);
                        }
                        catch (Exception ex2) { Logger.Warn("Puffer nicht zu oeffnen: " + ex2.Message); }
                    }
                    _write?.Seek(0, SeekOrigin.End);
                    return false;
                }
                double ms = (System.Diagnostics.Stopwatch.GetTimestamp() - t0) * 1000.0
                            / System.Diagnostics.Stopwatch.Frequency;
                if (ms > 50)
                    Logger.Warn("Segmentwechsel " + Math.Round(ms) + " ms, "
                                + _index.Count + " Frames offen");
                return true;
            }
        }

        /// <summary>
        /// Wechselt zurueck auf die laufende Datei, sobald das Altsegment vollstaendig
        /// gelesen ist. Wird aus den Wegen gerufen, die den Lesestand vorschieben
        /// (Commit, SkipStale, Drain) und laeuft dort bereits unter der Sperre.
        /// </summary>
        private void SegmentWechseln()
        {
            if (_lesePfad == _path || _altOffen > 0) return;
            Loesche(_altPfad);
            _lesePfad = _path;
            _readOffset = 0;
            SaveCheckpoint(sofort: true);
        }

        private static void Loesche(string path)
        {
            try { if (File.Exists(path)) File.Delete(path); } catch { }
        }

        /// <summary>
        /// Schreibt den Lesestand. Gedrosselt auf 250 ms, weil der Vorgang drei
        /// Dateioperationen kostet und unter DERSELBEN Sperre läuft wie das Einreihen
        /// im Tick-Handler (gemessen 30.10.2026: p99 16,5 ms, max 281 ms).
        /// </summary>
        /// <param name="sofort">Für Wege, die keinen Verlust kosten dürfen
        /// (Drain, Dispose, Sprung des Lesestands).</param>
        private void SaveCheckpoint(bool sofort = false)
        {
            long jetzt = System.Diagnostics.Stopwatch.GetTimestamp();
            if (!sofort)
            {
                double ms = (jetzt - _letzterCkptTick) * 1000.0 / System.Diagnostics.Stopwatch.Frequency;
                if (ms < 250) return;
            }
            _letzterCkptTick = jetzt;
            try
            {
                string tmp = _ckpt + ".tmp";
                File.WriteAllText(tmp, $"{{\"offset\":{_readOffset},\"dropped\":{_dropped},\"dropped_kurs\":{_droppedKurs}}}");
                if (File.Exists(_ckpt)) File.Delete(_ckpt);
                File.Move(tmp, _ckpt);
            }
            catch (IOException) { }
        }

        private void LoadCheckpoint()
        {
            try
            {
                if (!File.Exists(_ckpt)) return;
                var node = System.Text.Json.Nodes.JsonNode.Parse(File.ReadAllText(_ckpt));
                _readOffset = node?["offset"]?.GetValue<long>() ?? 0;
                _dropped = node?["dropped"]?.GetValue<long>() ?? 0;
                _droppedKurs = node?["dropped_kurs"]?.GetValue<long>() ?? 0;
            }
            catch (Exception)
            {
                _readOffset = 0;
            }
        }
    }
}
