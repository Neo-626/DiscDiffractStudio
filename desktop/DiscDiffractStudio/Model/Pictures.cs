using System.Collections.Concurrent;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Text.Json.Nodes;

namespace DiscDiffractStudio.Model;

/// <summary>The small pictures the objects are drawn with on the disc (studio/model.py, Pictures): the first source
/// picture as the object crops it (frames.crop_box), made `LongSide` pixels long, then finished exactly as
/// Pictures.finish does it (the project's and the object's adjustments, grey for the grey presets, the brightness:
/// PictureFinish). While a slider is held, the picture comes from a 33^3 look-up table instead (AdjustLut, a few
/// ms); the exact one replaces it in the background when the slider is let go.
/// Reading and finishing happen on background threads; the cache of finished bitmaps is only touched on the thread
/// that owns it (the window's).</summary>
public sealed class Pictures : IDisposable
{
    public const int LongSide = 768;
    public const int SourcePx = 1600;                 // a source is read once and kept this large (Pictures.SOURCE_PX)
    const long ShownBudget = 192L << 20, BaseBudget = 160L << 20, SourceBudget = 256L << 20;

    // ---- the finished pictures (the window's thread) ----------------------------------------------------------
    sealed class Entry(string key, Bitmap? bitmap, string? problem)
    {
        public readonly string Key = key;
        public readonly Bitmap? Bitmap = bitmap;
        public readonly string? Problem = problem;     // why there is no picture ("找不到图片", ...)
        public long Bytes => Bitmap is null ? 64 : (long)Bitmap.Width * Bitmap.Height * 16 / 3;   // with its halves
        readonly List<Bitmap> halves = [];

        /// <summary>The smallest of the picture and its halves that is still at least 1.25 times `want` pixels on its
        /// long side (so that drawing it small stays quick and sharp).</summary>
        public Bitmap? Level(int want)
        {
            if (Bitmap is null || want <= 0) return Bitmap;
            Bitmap best = Bitmap;
            int i = 0;
            while (true)
            {
                int half = Math.Max(best.Width, best.Height) / 2;
                if (half < 32 || half < want * 1.25) return best;
                if (i == halves.Count) halves.Add(Half(best));
                best = halves[i++];
            }
        }

        public void Dispose()
        {
            Bitmap?.Dispose();
            foreach (var h in halves) h.Dispose();
            halves.Clear();
        }
    }

    static Bitmap Half(Bitmap b)
    {
        var h = new Bitmap(Math.Max(1, b.Width / 2), Math.Max(1, b.Height / 2), PixelFormat.Format32bppPArgb);
        using var g = Graphics.FromImage(h);
        g.InterpolationMode = InterpolationMode.HighQualityBilinear;
        g.PixelOffsetMode = PixelOffsetMode.HighQuality;
        g.CompositingMode = CompositingMode.SourceCopy;
        using var ia = new ImageAttributes();
        ia.SetWrapMode(WrapMode.TileFlipXY);
        g.DrawImage(b, new Rectangle(0, 0, h.Width, h.Height), 0, 0, b.Width, b.Height, GraphicsUnit.Pixel, ia);
        return h;
    }

    readonly Dictionary<string, LinkedListNode<Entry>> map = [];
    readonly LinkedList<Entry> lru = new();
    readonly HashSet<string> loading = [];
    readonly Dictionary<int, string> standIn = [];            // object index -> the key of its own last picture
    long used;
    public event Action? Loaded;

    /// <summary>Goes up whenever what is drawn may have changed (a picture arrived, a slider moved).</summary>
    public int Version { get; private set; }

    // ---- work done in the background comes back to the thread that owns the caches ----------------------------------
    readonly ConcurrentQueue<Action> arrived = new();

    /// <summary>The window's message loop when there is one (its continuations run there); else null, and what arrives
    /// waits in a queue for Pump().</summary>
    static SynchronizationContext? Home() => SynchronizationContext.Current is WindowsFormsSynchronizationContext w ? w : null;

    void Back(SynchronizationContext? ui, Action done)
    {
        if (ui is not null) ui.Post(_ => done(), null);
        else arrived.Enqueue(done);
    }

    /// <summary>Take in what was made in the background (called when there is no message loop).</summary>
    public void Pump()
    {
        while (arrived.TryDequeue(out var a)) a();
    }

    // ---- what the pictures are made from (any thread) -------------------------------------------------------------
    /// <summary>A source picture, read once (at most SourcePx on its longer side) with its own size.</summary>
    sealed class SourceEntry(Bitmap? bitmap, int w, int h, string? problem)
    {
        public readonly Bitmap? Bitmap = bitmap;
        public readonly int W = w, H = h;
        public readonly string? Problem = problem;
        // the kept bitmap's own size, read once here: GDI+ refuses even a look at its size while another thread draws it
        public readonly int BW = bitmap?.Width ?? 0, BH = bitmap?.Height ?? 0;
        public long Bytes => Bitmap is null ? 64 : (long)BW * BH * 4;
    }

    /// <summary>The picture as the object crops it, LongSide pixels long, not adjusted: BGRA bytes (opaque), never
    /// changed once made, so any thread can read them.</summary>
    public sealed record BaseImage(byte[] Bgra, int Width, int Height, int SourceW, int SourceH);

    readonly ConcurrentDictionary<string, Lazy<SourceEntry>> sources = new();
    readonly ConcurrentDictionary<string, BaseImage> bases = new();
    readonly LinkedList<string> sourceOrder = new(), baseOrder = new();
    readonly object cacheGate = new();
    long sourceBytes, baseBytes;
    static readonly SemaphoreSlim workers = new(Math.Max(2, Math.Min(4, Environment.ProcessorCount / 2)));

    static string Stamp(string path)
    {
        try
        {
            var fi = new FileInfo(path);
            return fi.Exists ? (fi.LastWriteTimeUtc.Ticks ^ fi.Length).ToString(CultureInfo.InvariantCulture) : "0";
        }
        catch (Exception) { return "0"; }
    }

    static string R(double v) => v.ToString("R", CultureInfo.InvariantCulture);

    public static string SourceKeyOf(string path, int? frame) =>
        string.Join("|", path, frame?.ToString(CultureInfo.InvariantCulture) ?? "", Stamp(path));

    public static string BaseKeyOf(ObjectInfo o)
    {
        if (o.FirstPath is null || o.Frame is null) return "";
        string crop = o.Crop is null ? "-" : string.Join(",", o.Crop.Select(R));
        return string.Join("|", SourceKeyOf(o.FirstPath, o.FirstFrame), crop, R(Py.Round(o.Frame.W / o.Frame.H, 5)), LongSide.ToString(CultureInfo.InvariantCulture));
    }

    static string LayersText(JsonNode? all, JsonNode? own) => PyJson.Dumps(all, null) + "&" + PyJson.Dumps(own, null);

    /// <summary>What a finished picture is made from: the base, both adjustment layers, grey or colour, brightness.</summary>
    public static string KeyOf(ObjectInfo o)
    {
        string b = BaseKeyOf(o);
        if (b.Length == 0) return "";
        return string.Join("|", b, LayersText(o.AdjustAll, o.OwnAdjust), o.Colour ? "c" : "g", R(o.Brightness));
    }

    static string PathOfKey(string key) => key.Length == 0 ? "" : key[..Math.Max(0, key.IndexOf('|'))];

    // ---- the picture of an object ----------------------------------------------------------------------------
    /// <summary>Why an object has no picture to show: null when it has one (or it is still being made).</summary>
    public string? ProblemOf(ObjectInfo o)
    {
        if (o.FirstPath is null || o.Frame is null) return "没有图";
        return map.TryGetValue(KeyOf(o), out var node) ? node.Value.Problem : "正在读图";
    }

    public bool Has(ObjectInfo o) => map.ContainsKey(KeyOf(o));

    /// <summary>The picture of an object if it is ready, at a size good for drawing it `want` pixels long. One that
    /// is not ready is made in the background (Loaded is raised on the asking thread when it is); meanwhile the
    /// object's own last picture stands in (never another object's), or null with `problem` "正在读图". While a
    /// slider is tried on this object, its picture through the look-up table.</summary>
    public Bitmap? Get(ObjectInfo o, out string? problem, int want = 0, bool start = true)
    {
        problem = null;
        if (turnedStandIn.TryGetValue(o.Index, out var turned))
        {
            // 画面转 90°: the picture as it was, turned, until the engine has taken the frames again and the exact one is made
            string now = KeyOf(o);
            if (!turned.Held && now.Length > 0 && map.ContainsKey(now)) DropTurned(o.Index);
            else
            {
                if (!turned.Held && start && now.Length > 0) Start(o, now);
                return turned.Bitmap;
            }
        }
        if (TrialFor(o) is { } tried) return tried;
        string key = KeyOf(o);
        if (key.Length == 0) { problem = "没有图"; return null; }
        if (map.TryGetValue(key, out var node))
        {
            lru.Remove(node);
            lru.AddFirst(node);
            problem = node.Value.Problem;
            if (node.Value.Bitmap is not null)
            {
                standIn[o.Index] = key;
                DropAfterTrial(o.Index);
            }
            return node.Value.Level(want);
        }
        problem = "正在读图";
        if (start) Start(o, key);
        if (afterTrial.TryGetValue(o.Index, out var kept) && kept.Path == PathOfKey(key))
        {
            problem = null;
            return kept.Bitmap;
        }
        if (standIn.TryGetValue(o.Index, out string? last) && PathOfKey(last) == PathOfKey(key) && map.TryGetValue(last, out var older)
            && older.Value.Bitmap is not null)
        {
            problem = null;
            return older.Value.Level(want);
        }
        return null;
    }

    void Start(ObjectInfo o, string key)
    {
        if (!loading.Add(key)) return;
        var ui = Home();
        var info = o;
        Task.Run(async () =>
        {
            await workers.WaitAsync().ConfigureAwait(false);
            try { return Make(info); }
            finally { workers.Release(); }
        }).ContinueWith(t =>
        {
            void Done()
            {
                loading.Remove(key);
                var (bmp, why) = t.IsCompletedSuccessfully ? t.Result : (null, "读不出这张图");
                Put(key, bmp, why);
                Version++;
                Loaded?.Invoke();
            }
            Back(ui, Done);
        }, TaskScheduler.Default);
    }

    /// <summary>Make the pictures of these objects now (several at once) and keep them.</summary>
    public void Prepare(IEnumerable<ObjectInfo> objects)
    {
        var todo = objects.Select(o => (o, key: KeyOf(o))).Where(t => t.key.Length > 0 && !map.ContainsKey(t.key))
                          .GroupBy(t => t.key).Select(g => g.First()).ToList();
        var made = new (Bitmap?, string?)[todo.Count];
        Parallel.For(0, todo.Count, new ParallelOptions { MaxDegreeOfParallelism = Math.Max(1, Math.Min(8, Environment.ProcessorCount)) },
                     i => made[i] = Make(todo[i].o));
        for (int i = 0; i < todo.Count; i++) Put(todo[i].key, made[i].Item1, made[i].Item2);
        Version++;
    }

    /// <summary>Start making the pictures of these objects (a project just opened); true when all are there now.</summary>
    public bool Request(IEnumerable<ObjectInfo> objects)
    {
        bool all = true;
        foreach (var o in objects)
        {
            string key = KeyOf(o);
            if (key.Length == 0 || map.ContainsKey(key)) continue;
            all = false;
            Start(o, key);
        }
        return all;
    }

    /// <summary>Pictures still being made.</summary>
    public int Pending => loading.Count;

    void Put(string key, Bitmap? bmp, string? problem)
    {
        if (map.TryGetValue(key, out var old))
        {
            lru.Remove(old);
            used -= old.Value.Bytes;
            map.Remove(key);
            old.Value.Dispose();
        }
        var node = lru.AddFirst(new Entry(key, bmp, problem));
        map[key] = node;
        used += node.Value.Bytes;
        while (used > ShownBudget && lru.Last is { } last && last != node)
        {
            lru.RemoveLast();
            map.Remove(last.Value.Key);
            used -= last.Value.Bytes;
            last.Value.Dispose();
        }
    }

    // ---- 画面转 90°: shown turned at once, before the engine has answered -------------------------------------------
    readonly Dictionary<int, (Bitmap Bitmap, bool Held)> turnedStandIn = [];

    /// <summary>The picture object `o` shows now, turned a quarter clockwise, takes its place at once (the user clicked
    /// 画面转 90°): it stays until EndTurned and, after that, until the exact picture of the new frames is made.
    /// False when there is no picture to turn yet.</summary>
    public bool HoldTurned(ObjectInfo o)
    {
        var shown = Get(o, out _, 0, start: false);
        if (shown is null) return false;
        Bitmap copy;
        try
        {
            copy = shown.Clone(new Rectangle(0, 0, shown.Width, shown.Height), PixelFormat.Format32bppPArgb);
            copy.RotateFlip(RotateFlipType.Rotate90FlipNone);
        }
        catch (Exception e) when (e is ArgumentException or OutOfMemoryException or ExternalException or InvalidOperationException) { return false; }
        DropTurned(o.Index);
        turnedStandIn[o.Index] = (copy, true);
        Version++;
        return true;
    }

    /// <summary>The engine has answered (or failed): the turned stand-in goes as soon as the exact picture is there.</summary>
    public void EndTurned(int index)
    {
        if (turnedStandIn.TryGetValue(index, out var t)) turnedStandIn[index] = (t.Bitmap, false);
        Version++;
    }

    void DropTurned(int index)
    {
        if (turnedStandIn.Remove(index, out var old)) old.Bitmap.Dispose();
    }

    /// <summary>After the objects changed places in the list (deleted, moved, undone): an index no longer names the
    /// same object, so no picture stands in for another.</summary>
    public void ForgetStandIns()
    {
        foreach (var (_, t) in turnedStandIn) t.Bitmap.Dispose();
        turnedStandIn.Clear();
        standIn.Clear();
        foreach (var (_, kept) in afterTrial) kept.Bitmap.Dispose();
        afterTrial.Clear();
    }

    public void Clear()
    {
        foreach (var e in lru) e.Dispose();
        lru.Clear();
        map.Clear();
        used = 0;
        ForgetStandIns();
        EndTrial(keep: false);
        foreach (var f in full.Values) f.Bitmap?.Dispose();
        full.Clear();
    }

    /// <summary>Also forget what was read from the files (a project opened again after they changed).</summary>
    public void ClearSources()
    {
        lock (cacheGate)
        {
            sources.Clear();
            bases.Clear();
            sourceOrder.Clear();
            baseOrder.Clear();
            sourceBytes = baseBytes = 0;
        }
    }

    public void Dispose()
    {
        Clear();
        ClearSources();
    }

    // ---- trying adjustments out (a slider held) --------------------------------------------------------------------
    /// <summary>Adjustments being tried: `Index` null for the project's own layer (every object), else that object's
    /// own layer and brightness. A field left null keeps what the project has.</summary>
    public sealed record Trial(int? Index, JsonNode? ProjectAdjust, bool OverrideProject, JsonNode? OwnAdjust, bool OverrideOwn, double? Brightness);

    /// <summary>A tried picture being made in the background for one object: the newest wanted one is made next, the
    /// ones in between are skipped.</summary>
    sealed class TrialJob
    {
        public string? Want;
        public (BaseImage Base, JsonNode? All, JsonNode? Own, bool Colour, double Brightness) Inputs;
        public bool Running;
    }

    Trial? trial;
    int trialEpoch;                                              // a new trial or its end: older jobs' pictures are dropped
    readonly Dictionary<int, (string Key, Bitmap Bitmap)> trialPictures = [];
    readonly Dictionary<int, TrialJob> trialJobs = [];

    /// <summary>Goes up whenever a tried picture arrives (what the disc shows changed).</summary>
    public int TrialVersion { get; private set; }
    readonly Dictionary<int, (string Path, Bitmap Bitmap)> afterTrial = [];
    readonly Dictionary<string, AdjustLut> luts = [];
    readonly LinkedList<string> lutOrder = new();
    readonly object lutGate = new();

    public Trial? CurrentTrial => trial;

    /// <summary>Tried pictures still being made.</summary>
    public bool TrialBusy => trialJobs.Values.Any(j => j.Running);

    public void SetTrial(Trial? t)
    {
        if (t is null) { EndTrial(keep: true); return; }
        if (trial is null) trialEpoch++;
        trial = t;
    }

    /// <summary>The slider was let go: the tried pictures stand in until the exact ones are made (keep), or go.</summary>
    public void EndTrial(bool keep)
    {
        trial = null;
        trialEpoch++;
        foreach (var (k, p) in trialPictures)
        {
            if (keep)
            {
                if (afterTrial.Remove(k, out var old)) old.Bitmap.Dispose();
                afterTrial[k] = (PathOfKey(p.Key), p.Bitmap);
            }
            else p.Bitmap.Dispose();
        }
        trialPictures.Clear();
        foreach (var j in trialJobs.Values) j.Want = null;
        Version++;
    }

    void DropAfterTrial(int index)
    {
        if (afterTrial.Remove(index, out var old)) old.Bitmap.Dispose();
    }

    /// <summary>The picture of an object under the adjustments being tried, through the look-up table. The table and
    /// the picture are made in the background (a few ms, never on the window's thread): meanwhile the last tried
    /// picture of this object is shown, or (null) its exact picture.</summary>
    Bitmap? TrialFor(ObjectInfo o)
    {
        var t = trial;
        if (t is null || (t.Index is int k && k != o.Index) || o.Chart) return null;
        string bk = BaseKeyOf(o);
        if (bk.Length == 0 || !bases.TryGetValue(bk, out var b)) return null;
        var all = t.OverrideProject ? t.ProjectAdjust : o.AdjustAll;
        var own = t.Index is not null && t.OverrideOwn ? t.OwnAdjust : o.OwnAdjust;
        double brightness = t.Index is not null && t.Brightness is double tb ? tb : o.Brightness;
        string key = string.Join("|", bk, LayersText(all, own), o.Colour ? "c" : "g", R(brightness));
        trialPictures.TryGetValue(o.Index, out var have);
        if (have.Key == key) return have.Bitmap;
        if (!trialJobs.TryGetValue(o.Index, out var job)) trialJobs[o.Index] = job = new TrialJob();
        if (job.Want != key)
        {
            job.Want = key;
            job.Inputs = (b, all?.DeepClone(), own?.DeepClone(), o.Colour, brightness);
            if (!job.Running) StartTrial(o.Index, job);
        }
        return have.Bitmap;
    }

    void StartTrial(int index, TrialJob job)
    {
        if (job.Want is not string key) return;
        job.Running = true;
        var (b, all, own, colour, brightness) = job.Inputs;
        int epoch = trialEpoch;
        var ui = Home();
        Task.Run(() =>
        {
            var lut = Lut(all, own, colour, brightness);
            // a buffer from the pool: a slider makes many of these, and fresh ones would keep the collector busy
            var bytes = System.Buffers.ArrayPool<byte>.Shared.Rent(b.Bgra.Length);
            unsafe
            {
                fixed (byte* src = b.Bgra, dst = bytes)
                    lut.Apply(src, 4 * b.Width, dst, 4 * b.Width, b.Width, b.Height, 4, bgr: true);
            }
            return bytes;
        }).ContinueWith(task =>
        {
            void Done()
            {
                job.Running = false;
                if (epoch == trialEpoch && trial is not null && task.IsCompletedSuccessfully)
                {
                    trialPictures.TryGetValue(index, out var old);
                    var bmp = old.Bitmap is { } reuse && reuse.Width == b.Width && reuse.Height == b.Height ? reuse : FromBytes(task.Result, b.Width, b.Height);
                    if (ReferenceEquals(bmp, old.Bitmap)) CopyInto(task.Result, bmp);
                    else old.Bitmap?.Dispose();
                    trialPictures[index] = (key, bmp);
                    TrialVersion++;
                    Loaded?.Invoke();
                }
                if (task.IsCompletedSuccessfully) System.Buffers.ArrayPool<byte>.Shared.Return(task.Result);
                if (trial is not null && job.Want is string want && want != key) StartTrial(index, job);    // a newer one is wanted
            }
            Back(ui, Done);
        }, TaskScheduler.Default);
    }

    static Bitmap FromBytes(byte[] bgra, int w, int h)
    {
        var bmp = new Bitmap(w, h, PixelFormat.Format32bppPArgb);
        CopyInto(bgra, bmp);
        return bmp;
    }

    static void CopyInto(byte[] bgra, Bitmap bmp)
    {
        var data = bmp.LockBits(new Rectangle(0, 0, bmp.Width, bmp.Height), ImageLockMode.WriteOnly, PixelFormat.Format32bppPArgb);
        try
        {
            for (int y = 0; y < bmp.Height; y++) Marshal.Copy(bgra, y * 4 * bmp.Width, data.Scan0 + y * data.Stride, 4 * bmp.Width);
        }
        finally { bmp.UnlockBits(data); }
    }

    AdjustLut Lut(JsonNode? all, JsonNode? own, bool colour, double brightness)
    {
        string key = string.Join("|", LayersText(all, own), colour ? "c" : "g", R(brightness));
        lock (lutGate)
            if (luts.TryGetValue(key, out var hit)) return hit;
        AdjustChain chain;
        try { chain = AdjustChain.Compile(Adjust.Chain(all, own)); }
        catch (AdjustError) { chain = AdjustChain.None; }
        var lut = AdjustLut.Build(chain, colour, brightness);
        lock (lutGate)
        {
            luts[key] = lut;
            lutOrder.AddFirst(key);
            while (lutOrder.Count > 24)
            {
                luts.Remove(lutOrder.Last!.Value);
                lutOrder.RemoveLast();
            }
        }
        return lut;
    }

    // ---- making one picture (any thread) ---------------------------------------------------------------------------
    static readonly string[] Unreadable = [".npy", ".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".wmv"];

    /// <summary>frames.crop_box: the pixel box of the crop given (fractions left, top, right, bottom), or of the whole
    /// image, cut down around its middle to the aspect ratio w / h.</summary>
    public static (int X0, int Y0, int X1, int Y1) CropBox(int w, int h, double[]? crop, double aspect)
    {
        double l = 0, t = 0, r = 1, b = 1;
        if (crop is { Length: 4 }) (l, t, r, b) = (crop[0], crop[1], crop[2], crop[3]);
        double x0 = l * w, y0 = t * h, x1 = r * w, y1 = b * h;
        double cw = x1 - x0, ch = y1 - y0;
        if (cw / ch > aspect)
        {
            double keep = ch * aspect;
            (x0, x1) = (x0 + (cw - keep) / 2, x0 + (cw - keep) / 2 + keep);
        }
        else if (cw / ch < aspect)
        {
            double keep = cw / aspect;
            (y0, y1) = (y0 + (ch - keep) / 2, y0 + (ch - keep) / 2 + keep);
        }
        return ((int)Py.RoundInt(x0), (int)Py.RoundInt(y0), (int)Py.RoundInt(x1), (int)Py.RoundInt(y1));
    }

    /// <summary>A source picture as it is drawn from (read once; transparent parts black, frames.open_rgb).</summary>
    SourceEntry Source(string path, int? frame)
    {
        string key = SourceKeyOf(path, frame);
        var lazy = sources.GetOrAdd(key, _ => new Lazy<SourceEntry>(() => ReadSource(path, frame), LazyThreadSafetyMode.ExecutionAndPublication));
        var entry = lazy.Value;
        lock (cacheGate)
        {
            var node = sourceOrder.Find(key);
            if (node is not null) sourceOrder.Remove(node);
            else sourceBytes += entry.Bytes;
            sourceOrder.AddFirst(key);
            while (sourceBytes > SourceBudget && sourceOrder.Count > 1)
            {
                string old = sourceOrder.Last!.Value;
                sourceOrder.RemoveLast();
                if (sources.TryRemove(old, out var gone) && gone.IsValueCreated)
                {
                    sourceBytes -= gone.Value.Bytes;
                    // not disposed: a reader may still hold it; the collector takes it
                }
            }
        }
        return entry;
    }

    static SourceEntry ReadSource(string path, int? frame)
    {
        if (Unreadable.Contains(Path.GetExtension(path).ToLowerInvariant())) return new(null, 0, 0, "盘面上画不出这种素材（导出照常）");
        if (!File.Exists(path)) return new(null, 0, 0, "找不到图片");
        try
        {
            if (frame is null or 0 && WicDecode.ScaledJpeg(path, SourcePx, out int ww, out int hh) is { } small)
            {
                // a big JPEG read smaller straight away (PIL's draft), then brought to SourcePx
                using (small) return new(Shrink(small, SourcePx), ww, hh, null);
            }
            using var ms = new MemoryStream(File.ReadAllBytes(path));
            using var img = Image.FromStream(ms, false, false);
            if (frame is int f && f != 0)
            {
                var dim = FrameDimension.Time;
                if (!img.FrameDimensionsList.Contains(dim.Guid) || f < 0 || f >= img.GetFrameCount(dim)) return new(null, 0, 0, "没有这一帧");
                img.SelectActiveFrame(dim, f);
            }
            return new(Shrink(img, SourcePx), img.Width, img.Height, null);
        }
        catch (Exception e) when (e is ArgumentException or OutOfMemoryException or ExternalException or IOException or UnauthorizedAccessException)
        {
            return new(null, 0, 0, "读不出这张图");
        }
    }

    /// <summary>The picture at most `longest` pixels long, on black (transparent parts black), 32 bpp.</summary>
    static Bitmap Shrink(Image img, int longest)
    {
        double s = Math.Min(1.0, (double)longest / Math.Max(img.Width, img.Height));
        int w = Math.Max(2, (int)Math.Round(img.Width * s)), h = Math.Max(2, (int)Math.Round(img.Height * s));
        var bmp = new Bitmap(w, h, PixelFormat.Format32bppPArgb);
        using var g = Graphics.FromImage(bmp);
        g.Clear(Color.Black);
        g.InterpolationMode = s < 1 ? InterpolationMode.HighQualityBicubic : InterpolationMode.NearestNeighbor;
        g.PixelOffsetMode = PixelOffsetMode.HighQuality;
        g.CompositingQuality = CompositingQuality.HighQuality;
        using var ia = new ImageAttributes();
        ia.SetWrapMode(WrapMode.TileFlipXY);
        g.DrawImage(img, new Rectangle(0, 0, w, h), 0, 0, img.Width, img.Height, GraphicsUnit.Pixel, ia);
        return bmp;
    }

    /// <summary>The base of an object: its source as cropped, LongSide pixels long (Pictures.base).</summary>
    BaseImage? Base(ObjectInfo o, out string? problem)
    {
        problem = null;
        string key = BaseKeyOf(o);
        if (bases.TryGetValue(key, out var hit)) return hit;
        var src = Source(o.FirstPath!, o.FirstFrame);
        if (src.Bitmap is null) { problem = src.Problem ?? "读不出这张图"; return null; }
        double aspect = o.Frame!.W / o.Frame.H;
        var (x0, y0, x1, y1) = CropBox(src.W, src.H, o.Crop, aspect);
        int w, h;
        if (aspect >= 1) { w = LongSide; h = Math.Max(4, (int)Py.RoundInt(LongSide / aspect)); }
        else { w = Math.Max(4, (int)Py.RoundInt(LongSide * aspect)); h = LongSide; }
        double k = (double)src.BW / src.W;
        var part = new RectangleF((float)(x0 * k), (float)(y0 * k), (float)Math.Max((x1 - x0) * k, 1), (float)Math.Max((y1 - y0) * k, 1));
        using var bmp = new Bitmap(w, h, PixelFormat.Format32bppPArgb);
        using (var g = Graphics.FromImage(bmp))
        {
            g.Clear(Color.Black);
            g.InterpolationMode = InterpolationMode.HighQualityBicubic;
            g.PixelOffsetMode = PixelOffsetMode.HighQuality;
            g.CompositingQuality = CompositingQuality.HighQuality;
            using var ia = new ImageAttributes();
            ia.SetWrapMode(WrapMode.TileFlipXY);
            lock (src)
                g.DrawImage(src.Bitmap, new Rectangle(0, 0, w, h), part.X, part.Y, part.Width, part.Height, GraphicsUnit.Pixel, ia);
        }
        var bytes = new byte[4 * w * h];
        var data = bmp.LockBits(new Rectangle(0, 0, w, h), ImageLockMode.ReadOnly, PixelFormat.Format32bppPArgb);
        try
        {
            for (int y = 0; y < h; y++) Marshal.Copy(data.Scan0 + y * data.Stride, bytes, y * 4 * w, 4 * w);
        }
        finally { bmp.UnlockBits(data); }
        for (int i = 3; i < bytes.Length; i += 4) bytes[i] = 255;
        var made = new BaseImage(bytes, w, h, src.W, src.H);
        if (bases.TryAdd(key, made))
            lock (cacheGate)
            {
                baseOrder.AddFirst(key);
                baseBytes += bytes.Length;
                while (baseBytes > BaseBudget && baseOrder.Count > 1)
                {
                    string old = baseOrder.Last!.Value;
                    baseOrder.RemoveLast();
                    if (bases.TryRemove(old, out var gone)) baseBytes -= gone.Bgra.Length;
                }
            }
        return bases.TryGetValue(key, out var kept) ? kept : made;
    }

    /// <summary>The finished picture of an object: its base through PictureFinish (exactly
    /// Pictures.finish), as a bitmap of its own.</summary>
    public (Bitmap?, string?) Make(ObjectInfo o)
    {
        if (o.FirstPath is null || o.Frame is null) return (null, "没有图");
        for (int attempt = 0; ; attempt++)
        {
            try
            {
                var b = Base(o, out string? problem);
                if (b is null) return (null, problem);
                AdjustChain chain;
                try { chain = AdjustChain.Compile(Adjust.Chain(o.AdjustAll, o.OwnAdjust)); }
                catch (AdjustError) { return (null, "调色写得不对"); }
                return (Finished(b, chain, o.Colour, o.Brightness), null);
            }
            catch (InvalidOperationException) when (attempt < 3)
            {
                Thread.Sleep(20);                                          // GDI+ "in use elsewhere": a moment later it is free
            }
            catch (Exception e) when (e is ArgumentException or OutOfMemoryException or ExternalException or IOException or UnauthorizedAccessException or InvalidOperationException)
            {
                MainForm.LogWindow($"picture of {o.FirstPath}: {e.GetType().Name}: {e.Message}");
                return (null, "读不出这张图");
            }
        }
    }

    public static unsafe Bitmap Finished(BaseImage b, AdjustChain chain, bool colour, double brightness)
    {
        var bmp = new Bitmap(b.Width, b.Height, PixelFormat.Format32bppPArgb);
        var data = bmp.LockBits(new Rectangle(0, 0, b.Width, b.Height), ImageLockMode.WriteOnly, PixelFormat.Format32bppPArgb);
        try
        {
            fixed (byte* src = b.Bgra)
                PictureFinish.Finish(src, 4 * b.Width, (byte*)data.Scan0, data.Stride, b.Width, b.Height, 4, true, chain, colour, brightness);
        }
        finally { bmp.UnlockBits(data); }
        return bmp;
    }

    /// <summary>The base of an object if it is read already.</summary>
    public BaseImage? BaseOf(ObjectInfo o) => bases.TryGetValue(BaseKeyOf(o), out var b) ? b : null;

    // ---- the whole first picture (crop mode, 原图比例) -----------------------------------------------------------------
    public sealed record FullPicture(Bitmap? Bitmap, int W, int H, string? Problem);

    readonly Dictionary<string, FullPicture> full = [];
    readonly HashSet<string> fullLoading = [];

    /// <summary>The whole first picture of an object (no crop), at most 1024 pixels long, and its own size; null while
    /// it is read in the background (Loaded is raised when it is there).</summary>
    public FullPicture? Full(string path, int? frame)
    {
        string key = SourceKeyOf(path, frame);
        if (full.TryGetValue(key, out var hit)) return hit;
        if (fullLoading.Add(key))
        {
            var ui = Home();
            Task.Run(() =>
            {
                var s = Source(path, frame);
                if (s.Bitmap is null) return new FullPicture(null, 0, 0, s.Problem);
                Bitmap small;
                lock (s) small = Shrink(s.Bitmap, 1024);
                return new FullPicture(small, s.W, s.H, null);
            }).ContinueWith(t =>
            {
                void Done()
                {
                    fullLoading.Remove(key);
                    full[key] = t.IsCompletedSuccessfully ? t.Result : new FullPicture(null, 0, 0, "读不出这张图");
                    Version++;
                    Loaded?.Invoke();
                }
                Back(ui, Done);
            }, TaskScheduler.Default);
        }
        return null;
    }

    /// <summary>The whole first picture read now (for a caller that waits for it).</summary>
    public FullPicture FullNow(string path, int? frame)
    {
        string key = SourceKeyOf(path, frame);
        if (full.TryGetValue(key, out var hit)) return hit;
        var s = Source(path, frame);
        FullPicture made;
        if (s.Bitmap is null) made = new FullPicture(null, 0, 0, s.Problem);
        else
            lock (s) made = new FullPicture(Shrink(s.Bitmap, 1024), s.W, s.H, null);
        full[key] = made;
        return made;
    }
}
