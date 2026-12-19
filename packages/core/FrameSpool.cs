using System;
using System.Collections.Generic;
using System.IO;
using System.Text;

namespace QrilConnector.Core
{
    /// <summary>
    /// Kind of a buffered frame — only for loss accounting. The buffer thus
    /// distinguishes WHAT it throws away under load; ``Quote`` remains the
    /// control decision (quote priority), ``Art`` is the measurement after it.
    /// </summary>
    public enum FrameArt : byte
    {
        /// <summary>Price/tick (``md.tick`` with ``last``) — one data point.</summary>
        Kurs = 0,
        /// <summary>Account/order/status message.</summary>
        Konto = 1,
        /// <summary>Candle (``md.bar``) — a whole minute of volume falls with it.</summary>
        Kerze = 2,
    }

    /// <summary>
    /// Minimal log output of the core library. The core does not know where
    /// to write (NT8 file log, console, test) — the host sets
    /// <see cref="Sink"/>. If it is missing, nothing happens: logging must never throw.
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
    /// Capacity-limited, persistent buffer for frames that must not be lost
    /// when the QRIL connection aborts (see ARCHITECTURE.md).
    /// </summary>
    /// <remarks>
    /// <para><b>Format.</b> Append-only file, per record: 4-byte length
    /// (little endian) + UTF-8 JSON. Plus a checkpoint
    /// (<c>*.ckpt</c>) that holds the read position — a restart of the connector
    /// resumes there, not at the beginning (otherwise ticks would be sent
    /// twice and the server would see sequence duplicates).</para>
    /// <para><b>Overflow strategy (deliberate choice).</b> When the buffer is
    /// full, the <i>oldest</i> record is discarded, not the newest: for the
    /// continuation of a time series the most recent window matters, and the
    /// loss is reported as a gap (<see cref="Dropped"/>), not hidden.
    /// A buffer that throws away new events instead "keeps" old data
    /// and loses exactly the ones the chart needs.</para>
    /// <para><b>Limits.</b> This buffer is not an archive. It bridges
    /// connection drops (minutes), not days. Everything beyond that belongs in the
    /// data vault on the server side.</para>
    /// <para><b>Discard index (measured 30.10.2026).</b> The old way of discarding
    /// the oldest record opened a separate file <i>per discarded frame</i>
    /// (<c>NextRecordEnd</c>). Under load (2 000 frames/s on the test bench, plus
    /// an antivirus scanner on Windows) that is 2 000 file opens per second — all
    /// under the lock the tick handler also needs. Measured: enqueue p99 16,5 ms,
    /// **max 588 ms**. In the add-on that means: the NT8 UI freezes while the
    /// market is running. Now an index in memory (end offset + current quote) holds
    /// the buffer state; discarding is a <c>Dequeue</c> without file access, and
    /// the buffer knows the kind of the discarded frame — the only number that
    /// proves quote priority.</para>
    /// </remarks>
    public sealed class FrameSpool : IDisposable
    {
        private readonly string _path;
        private readonly string _ckpt;
        private readonly int _maxRecords;
        private readonly object _sync = new object();
        private readonly object _verdreh = new object();
        //: Second segment: the rotated-out file that is still being read from.
        private readonly string _altPfad;
        //: File currently being read from (``_path`` or ``_altPfad``).
        private string _lesePfad;
        //: Number of index entries that still belong to the OLD segment. Only
        //: once all of them have been read may we switch back — otherwise
        //: their offsets would point into the wrong file.
        private int _altOffen;
        private FileStream? _write;
        private long _dropped;
        private long _droppedQuotes;
        private long _droppedKurs;
        //: Separate accounting of discarded CANDLES. A candle is not a
        //: data point: a whole minute of volume drops out of the inventory with it.
        //: Without these two numbers, the loss on 03.12.2026 was only "1–3 %" from
        //: a reverse calculation — not the amount the buffer itself threw away.
        private long _droppedKerzen;
        private decimal _verlorenesKerzenvolumen;
        //: Frames written beyond capacity because at the front sat a
        //: one-shot frame (bar/fill/account). Not a loss, only growth.
        private long _ueberKapazitaet;
        private DateTime _letzteUeberKapazitaet = DateTime.MinValue;
        private int _count;
        //: Frames since the last disk sync (see Add).
        private int _seitFlush;
        private long _readOffset;
        //: Last written checkpoint — writes are throttled.
        private long _letzterCkptTick;
        /// <summary>A record in the buffer: where it ends, whether it is expendable
        /// and — for loss accounting — which kind and which volume it carries.</summary>
        private struct Eintrag
        {
            public long Ende;
            public bool Quote;
            public FrameArt Art;
            public decimal Volumen;
            //: May this frame be evicted when the buffer is full? Ticks and
            //: quotes yes — a bar, a fill or an account message no:
            //: those exist exactly once (rule 4a, `qrl-order-state-reconciliation`).
            public bool Entbehrlich;
        }
        //: All records between read position and write end, in order.
        //: The <c>Count</c> of this queue is the truth about <see cref="_count"/>.
        private readonly Queue<Eintrag> _index = new Queue<Eintrag>();

        /// <param name="wechselMindestgroesse">
        /// File size from which rotation is allowed. Default 256 KiB: below that,
        /// rotating is more expensive than growing (test bench: 2 440 rotations in 15 s).
        /// </param>
        public FrameSpool(string path, int maxRecords = 20000, long wechselMindestgroesse = 256 * 1024)
        {
            if (maxRecords <= 0) throw new ArgumentOutOfRangeException(nameof(maxRecords));
            _maxRecords = maxRecords;
            _wechselMindestgroesse = wechselMindestgroesse;
            // Fully qualified: otherwise the ``Path`` property of this class
            // hides ``System.IO.Path`` (CS1061).
            string ordner = System.IO.Path.GetDirectoryName(System.IO.Path.GetFullPath(path))!;
            Directory.CreateDirectory(ordner);
            _path = path;
            _altPfad = path + ".alt";
            _lesePfad = path;
            _ckpt = path + ".ckpt";
            LoadCheckpoint();
            _write = OpenWriteFile(path);

            // If the original file cannot be obtained (e.g. because the previous
            // NT8 process still holds it during a restart), we fall back to a
            // per-process file instead of not starting the connector at all.
            // The fallback costs the continuation of the old buffer contents —
            // and that is logged precisely so it does not happen silently.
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
        /// Discarded QUOTE frames (bid/ask). Counted separately because they are
        /// something different from a lost price: quotes are two thirds of the
        /// stream and expendable for OHLCV, a lost ``last`` tick
        /// changes volume and candle.
        /// </summary>
        public long DroppedQuotes { get { lock (_sync) return _droppedQuotes; } }

        /// <summary>
        /// Discarded PRICE frames (ticks with ``last``, candles, account messages) —
        /// the number that **must stay zero** in production. If it grows, quote
        /// priority was not enough and the chart loses volume.
        /// </summary>
        public long DroppedKurs { get { lock (_sync) return _droppedKurs; } }

        public long Dropped { get { lock (_sync) return _dropped; } }

        /// <summary>Discarded CANDLES (``md.bar``) — one minute of volume per candle.</summary>
        public long DroppedBars { get { lock (_sync) return _droppedKerzen; } }

        /// <summary>The volume contained in discarded candles (contracts).</summary>
        public decimal DroppedBarVolume { get { lock (_sync) return _verlorenesKerzenvolumen; } }

        /// <summary>How often the segment has been rotated (diagnostics).</summary>
        public long Segmentwechsel { get { lock (_sync) return _wechsel; } }
        private long _wechsel;
        private long _letzteLeerMeldung;
        public int Pending { get { lock (_sync) return _count; } }

        /// <summary>
        /// Writes the buffers to disk. Called from the background clock,
        /// **not** from the tick handler — there it would be a sync on the NT8 UI
        /// thread (exactly that froze the Command Center buttons on 22.10.).
        /// </summary>
        public void FlushToDisk()
        {
            lock (_sync)
            {
                if (_write == null) return;
                try { _write.Flush(true); _seitFlush = 0; } catch { }
            }
        }

        /// <summary>Writes a frame. Returns false = discarded (buffer full).</summary>
        /// <summary>
        /// Enqueues a frame.
        ///
        /// <paramref name="quote"/> = the frame is a bid/ask update. When the
        /// buffer is full, the oldest frame is then NOT evicted; instead this new
        /// quote is discarded: on 23.10. the buffer filled at ~800 frames/s and
        /// eviction hit the oldest frames — including ``last`` ticks. This showed
        /// up as gaps in the tick stream while candles matched perfectly.
        /// Sacrificing quotes first keeps price and volume complete.
        /// <paramref name="entbehrlich"/> = the frame may be evicted when the
        /// buffer is full. The default is <c>false</c>: a bar, a fill or an
        /// account message exists exactly once and must NOT disappear just
        /// because disk space is scarce. Only snapshots (tick, quote) are
        /// explicitly marked expendable by the client.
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
                // HIGH-WATER MARK (30.10.2026): quotes are no longer accepted at
                // half capacity. Before, only the FULL buffer decided about them —
                // then 50 % quotes sat in the buffer and eviction hit the oldest
                // frames, including ``last`` ticks. Measured: 56 % of lost frames
                // were prices, although quotes are two thirds of the stream —
                // the priority practically had no effect.
                if (quote && _count >= _maxRecords / 2)
                {
                    _droppedQuotes++;
                    _dropped++;              // Dropped = sum of all losses
                    return false;
                }
                if (_count >= _maxRecords && quote)
                {
                    // Full and the new one is expendable: discard it and leave
                    // the existing contents untouched.
                    _droppedQuotes++;
                    _dropped++;
                    return false;
                }
                if (_count >= _maxRecords)
                {
                    // Eviction is only possible at the front: the reader works
                    // sequentially, a hole in the middle would stall it.
                    bool vorneEntbehrlich = _index.Count > 0 && _index.Peek().Entbehrlich;
                    if (vorneEntbehrlich && VerwerfeAeltestes())
                    {
                        // evicted (ticks/quotes) — the new frame gets enqueued
                    }
                    else if (entbehrlich)
                    {
                        // The new one is itself expendable and a one-shot frame
                        // sits at the front: reject it and leave the existing
                        // contents untouched. (The no-index case counts here too.)
                        _dropped++;
                        if (quote) _droppedQuotes++; else _droppedKurs++;
                        return false;
                    }
                    else
                    {
                        // One-shot frame with a full buffer: do NOT discard. A
                        // bar/fill/account balance cannot be reordered, whereas a
                        // full buffer is only disk space. Measured 04.12.2026:
                        // 2,77 Mio discards without a single quote — exactly the
                        // frames the server cannot catch up on.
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
                // ``Flush(false)``: pushes the bytes into the OS buffer WITHOUT a
                // disk sync. That is necessary because the READER opens its own
                // FileStream and only sees what has left the user buffer — without
                // this flush it read garbage ("Frame ist kein JSON: Invalid
                // control character", seen on the target system on 22.10.).
                // The expensive sync (``Flush(true)``) does NOT run here, but on
                // a 2-second cadence via FlushToDisk(): otherwise it would block
                // NT8's UI thread (Command Center buttons froze) and let the
                // market-data backlog grow to 185 s.
                _write.Flush(false);
                long ende = start + 4 + payload.Length;
                _index.Enqueue(new Eintrag { Ende = ende, Quote = quote, Art = art,
                                             Volumen = volumen, Entbehrlich = entbehrlich });
                _count++;
            }
            return true;
        }

        /// <summary>
        /// Reads up to <paramref name="max"/> records and advances the
        /// checkpoint past the last one read. The caller must confirm
        /// delivery by processing the result —"reading and not sending"
        /// loses the frames (deliberate: no duplicate sending on unclear
        /// delivery).
        /// </summary>
        /// <summary>
        /// Reads up to <paramref name="max"/> frames WITHOUT moving the read
        /// position. Only <see cref="Commit"/> finally removes them.
        /// </summary>
        /// <remarks>
        /// Why separate: a drain before sending loses the already read frames
        /// on every connection abort — they are gone from the buffer but never
        /// reached the server. Measurable on the target system as a gap jump
        /// (gaps counter per session).
        /// </remarks>
        public List<string> Read(int max, out long endOffset)
        {
            var ergebnis = new List<string>(max);
            endOffset = _readOffset;
            lock (_sync)
            {
                if (_readOffset >= Laenge(_lesePfad))
                {
                    // Diagnose for the pathological state "frames open but
                    // nothing readable": exactly that left the sender stalled
                    // after a segment rotation (30.10.2026).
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
        /// Skips frames older than <paramref name="grenze"/> and advances the
        /// read position past the last stale one.
        /// </summary>
        /// <remarks>
        /// Why this has to exist (measured on the evening of 22.10.): in steady
        /// state, production and drain run at the SAME speed — once a backlog
        /// has formed, it stays forever. Measured: 81 s behind the clock (narrow
        /// band, so not the network), buffer permanently at the limit, 12 frames/s
        /// discarded, only ES got through. A buffer that never empties by itself
        /// must be trimmed to the fresh part on connection setup: an 80 s old tick
        /// is worthless in the chart, and the server discards it anyway (catch-up
        /// limit 180 s).
        ///
        /// **Only discardable frames are dropped (04.11.2026).** Until then the
        /// trim threw away EVERY frame older than 30 s — the device log said
        /// "verworfen 769 935 (davon Quotes 0)", i.e. trades, bars and account
        /// messages that exist only once. A tick is reproducible (the chart no
        /// longer shows it), a fill is not. <paramref name="verwerfbar"/> therefore
        /// decides per frame; the first non-discardable frame ends the trim so
        /// that the read position stays before it and it goes along on the next
        /// push.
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
                        if (t.HasValue && t.Value >= grenze) break;   // fresh from here on
                        // A fill/bar/account balance cannot be repeated —
                        // it stays in the buffer and goes along on the next push.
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

        /// <summary>Accepts a read block as delivered.</summary>
        /// <param name="anzahl">
        /// Number of frames in the block. If given, the open count is updated
        /// (``_count - anzahl``) instead of counted anew.
        /// </param>
        /// <remarks>
        /// Why this is not a detail (measured on the evening of 22.10.):
        /// ``CountRecords`` counted every open record individually and opened a
        /// separate file for each via ``NextRecordEnd``. With a full buffer
        /// (20 000) a commit thus cost **~11 s** — the sender managed 200 frames
        /// per 11 s, the buffer stayed full, and more than half was discarded.
        /// On a Windows VPS with an antivirus scanner, opening a file is
        /// expensive; 20 000 of those are an aria lasting seconds.
        /// </remarks>
        public void Commit(long endOffset, int anzahl = -1)
        {
            lock (_sync)
            {
                if (endOffset <= _readOffset) return;
                _readOffset = endOffset;
                if (anzahl >= 0) Verbrauche(anzahl);
                else _count = IndexAufbauen();   // ohne Anzahl: aus der Datei neu zaehlen
                // The checkpoint is written throttled (see SaveCheckpoint):
                // it costs three file operations under THIS lock — the tick handler
                // waits on it. Measured on the test bench at 125 blocks/s: p99 16,5 ms,
                // max 281 ms. A loss window of 250 ms is the cheaper price;
                // the server is at-least-once anyway (it deduplicates via ``id``/``seq``).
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
                    // The read handle lives ONLY in this block. While it is open,
                    // Windows will not let the file be deleted; a compaction inside
                    // fails and leaves a closed write stream behind
                    // (measured on the target system: "Cannot access a closed file").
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
        /// <summary>Discards the oldest record — without file access, with kind.</summary>
        private bool VerwerfeAeltestes()
        {
            if (_index.Count == 0)
            {
                // No index (e.g. buffer currently empty): then there is nothing
                // to evict and the new frame is rejected instead of growing.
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
            // Discarding also advances the read position: if the last entry of
            // the old segment is thereby gone, the switch must happen NOW. Otherwise
            // the sender keeps reading from the old file at a position past its
            // end — it gets nothing more, the buffer fills up, and the channel
            // looks dead although the peer reads quickly (measured on the test
            // bench: 542 sent at 30 000 frames).
            SegmentWechseln();
            return true;
        }

        /// <summary>Removes the first <paramref name="anzahl"/> entries from the index.</summary>
        private void Verbrauche(int anzahl)
        {
            if (anzahl <= 0) return;
            for (int i = 0; i < anzahl && _index.Count > 0; i++)
            {
                _index.Dequeue();
                if (_altOffen > 0) _altOffen--;
            }
        }

        /// <summary>Is the frame a quote (bid/ask)? Cheap, without a JSON parser.</summary>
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
        /// Opens the buffer file with a bounded number of retries. An NT8 restart
        /// overlaps with the old process by seconds — during that time the file is
        /// locked. A null return means: permanently unopenable.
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
        /// Builds the index from the existing files and returns the count.
        /// </summary>
        /// <remarks>
        /// Two segments are possible: the OLD one (``_path + ".alt"``), which is
        /// still read from after a rotation, and the current file. The order in
        /// the index is the read order; the checkpoint offset applies to the
        /// segment that was read from last. One pass per file, ONE open file —
        /// the cost arises at startup, not per frame.
        /// </remarks>
        private int IndexAufbauen()
        {
            _index.Clear();
            _altOffen = 0;
            _lesePfad = File.Exists(_altPfad) ? _altPfad : _path;
            if (_lesePfad != _path && _readOffset >= Laenge(_altPfad))
            {
                // The old segment was already finished at shutdown — clean it up.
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

        /// <summary>Appends all records from <paramref name="ab"/> to the index.</summary>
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

        /// <summary>Is a rotation due? (cheap, under the lock)</summary>
        public bool UmdrehenFaellig()
        {
            lock (_sync) return UmdrehenFaelligIntern();
        }

        /// <remarks>
        /// Lower bound 256 KiB: without it an empty buffer rotates on every push
        /// (measured: 2 440 rotations in 15 s — that is as many file operations as
        /// frames). Only from this size on is rotating cheaper than growing.
        /// </remarks>
        private readonly long _wechselMindestgroesse;

        private bool UmdrehenFaelligIntern()
        {
            long laenge = Laenge(_path);
            return _altOffen == 0 && _lesePfad == _path && _readOffset > 0
                   && _readOffset >= laenge / 2 && laenge >= _wechselMindestgroesse;
        }

        /// <summary>
        /// Rotates the segment: the previous file becomes the read source, a new
        /// empty file takes the new frames. Renaming costs nothing — NOTHING
        /// is copied.
        /// </summary>
        /// <remarks>
        /// <para><b>Why nothing is copied anymore (measured 30.10.2026).</b> The old
        /// compaction copied the still-open half of the file in order to discard the
        /// already-read part. Even after moving it out of the buffer lock, it remained
        /// the longest single operation: ``Verdichtung 190 ms`` in the log, and
        /// enqueue in the tick handler was at max 190,3 ms in the same run — the
        /// copy competes for the same disk as the appending. A segment rotation
        /// is a ``File.Move`` (metadata) plus a new file: not a byte is moved,
        /// the stall is gone.</para>
        /// <para><b>Order.</b> The write stream is closed BEFORE the file is
        /// renamed (otherwise Windows does not let go of it), then reopened.
        /// The read position remains valid because renaming does not change
        /// the offsets.</para>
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
                    // All previous index entries now belong to the old segment.
                    _altOffen = _index.Count;
                    _wechsel++;
                    // If the buffer is empty (nothing unread), the old segment is
                    // already finished with the rotation: switch straight back to
                    // the new file. Without this step the sender stood forever at
                    // the end of the old file — measured 30.10.2026: 691 frames
                    // sent, then
                    // "Puffer: 14341 offen, aber Lesestand am Ende von frames.log.alt".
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
        /// Switches back to the current file once the old segment has been
        /// read completely. Called from the paths that advance the read position
        /// (Commit, SkipStale, Drain) and already runs there under the lock.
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
        /// Writes the read position. Throttled to 250 ms because the operation costs
        /// three file operations and runs under the SAME lock as enqueueing in the
        /// tick handler (measured 30.10.2026: p99 16,5 ms, max 281 ms).
        /// </summary>
        /// <param name="sofort">For paths that must not cost any loss
        /// (drain, dispose, jump of the read position).</param>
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
