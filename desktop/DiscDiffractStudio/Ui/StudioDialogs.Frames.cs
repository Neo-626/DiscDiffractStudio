using System.Drawing.Drawing2D;
using System.Text.Json.Nodes;
using DiscDiffractStudio.Engine;
using DiscDiffractStudio.Model;

namespace DiscDiffractStudio.Ui;

public static partial class StudioDialogs
{
    /// <summary>自己选帧: the material played and every frame of it on a strip under a time line, the
    /// frames chosen one by one. `allowed`: how many frames the effect takes; `current`: the frames
    /// taken now, in their order. Returns the frames chosen, in the order to be used, or null when cancelled.</summary>
    public static async Task<List<int>?> PickFrames(IStudioHost host, JsonNode source, string name, string effect, int[] allowed,
                                                    int turn, bool flip, IReadOnlyList<int> current)
    {
        using var dlg = new FramePickerDialog(host, source, name, effect, allowed, turn, flip, current);
        var answer = await DialogServices.Show(dlg, host.Window);
        return answer == DialogResult.OK ? dlg.Result : null;
    }

    /// <summary>The most frames a 黑白动画 takes (presets.MAX_FRAMES).</summary>
    public const int AnimationMost = 255;

    /// <summary>From this many frames on the 黑白动画 is told that its lines show (presets.STRIPES_FROM).</summary>
    public const int StripesFrom = 65;

    /// <summary>The most frames 无横纹写法 takes (presets.C_WRITE_MAX_VIEWS).</summary>
    public const int CWriteMost = 64;

    /// <summary>How many frames an effect takes: 动画 2 to 255, 彩色 2 to its carriers (6, 9 with the wide range; any
    /// number in between, as for an animation), at most what the material has; 两帧 2, 单张 1.</summary>
    public static int[] FramesFor(string effect, int total, int colourMost = 6) => effect switch
    {
        "animation" => Enumerable.Range(2, Math.Max(1, Math.Min(AnimationMost, total) - 1)).ToArray(),
        "color" => Enumerable.Range(2, Math.Max(1, Math.Min(colourMost, total) - 1)).ToArray(),
        "single" => [1],
        _ => [2],
    };

    /// <summary>The frames to show chosen when the picker opens for another effect or range: all of `current` when
    /// their number is allowed, else as many as allowed, spread evenly over them (shown, to be changed in the picker).</summary>
    public static List<int> Preselect(IReadOnlyList<int> current, int[] allowed)
    {
        var now = current.ToList();
        if (allowed.Length == 0 || allowed.Contains(now.Count) || now.Count < allowed[0]) return now;
        int want = allowed[^1];
        if (want == 1) return [now[now.Count / 2]];
        return Enumerable.Range(0, want).Select(k => now[(int)Py.RoundInt((double)k * (now.Count - 1) / (want - 1))]).Distinct().ToList();
    }

    /// <summary>The words for what the frames are used for, in the order chosen.</summary>
    internal static string FramesUse(string effect) => effect switch
    {
        "stereo" => "立体：时间靠前的一帧给左眼，靠后的给右眼（勾了“倒着用”就反过来）。",
        "flip" => "黑白两帧切换：俯仰盘面时在这两帧之间换。",
        "colorflip" => "彩色两帧切换：俯仰盘面时在这两帧之间换，两帧都是彩色。",
        "animation" => "黑白动画：按时间顺序排，转盘时一帧一帧换过去。",
        "color" => "彩色动画：按时间顺序排，每帧只用一种颜色，红、绿、蓝轮流，相邻三帧拼成一幅彩色图；画面动得多就有彩色重影。只选 2 帧时，左右眼各是完整的一帧。",
        _ => "单张图：选 1 帧。",
    };
}

/// <summary>The 自己选帧 window.</summary>
internal sealed class FramePickerDialog : DialogForm
{
    readonly IStudioHost host;
    readonly JsonNode source;
    readonly int[] allowed;
    readonly int turn;
    readonly bool flip;
    readonly SortedSet<int> chosen = [];
    readonly Label rule, status, position;
    readonly FrameView view;
    readonly TimelineBar timeline;
    readonly ThumbStrip strip;
    readonly HScrollBar stripBar = new() { Dock = DockStyle.Bottom, Height = 17 };
    readonly Button play, prev, next, toggle, even, clear;
    readonly DialogCheckBox onlyChosen, reversed;
    readonly PrimaryButton ok;
    readonly System.Windows.Forms.Timer player = new();
    readonly System.Windows.Forms.Timer settle = new() { Interval = 220 };
    int[] numbers = [];
    Bitmap[] small = [];
    int total;
    double fps;
    int pos, playAt;
    int sharpSeq;
    bool loaded;

    public List<int>? Result { get; private set; }

    public FramePickerDialog(IStudioHost host, JsonNode source, string name, string effect, int[] allowed, int turn, bool flip,
                             IReadOnlyList<int> current) : base("自己选帧", 960, 780)
    {
        this.host = host;
        this.source = source.DeepClone();
        this.allowed = allowed.Length > 0 ? allowed : [2];
        this.turn = turn;
        this.flip = flip;
        foreach (int f in current) chosen.Add(f);
        MaximizeBox = true;
        MinimumSize = new Size(640, 560);

        var table = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, Padding = new Padding(16, 12, 16, 6), BackColor = Theme.Card };
        string want = this.allowed.Length == 1 ? $"{this.allowed[0]} 帧" : $"{this.allowed[0]} 到 {this.allowed[^1]} 帧";
        var title = DialogLayout.Title($"“{name}”：选 {want}");
        rule = DialogLayout.Muted(StudioDialogs.FramesUse(effect) + "点下面的小图选中或取消；空格选中或取消当前这一帧，左右方向键一帧一帧走。", bottom: 4);
        view = new FrameView { Dock = DockStyle.Fill, Margin = new Padding(0, 4, 0, 4) };
        play = DialogLayout.Button("▶ 播放", TogglePlay);
        prev = DialogLayout.Button("◀ 上一帧", () => Step(-1));
        next = DialogLayout.Button("下一帧 ▶", () => Step(1));
        toggle = DialogLayout.Button("选中这一帧", ToggleCurrent);
        onlyChosen = new DialogCheckBox { Text = "只播放选中的帧", Margin = new Padding(10, 9, 0, 0) };
        position = new Label { AutoSize = true, ForeColor = Theme.Muted, Margin = new Padding(12, 10, 0, 0) };
        var controls = new FlowLayoutPanel { AutoSize = true, WrapContents = true, Dock = DockStyle.Fill, Margin = Padding.Empty, BackColor = Theme.Card };
        controls.Controls.AddRange([play, prev, next, toggle, onlyChosen, position]);
        timeline = new TimelineBar { Dock = DockStyle.Fill, Margin = new Padding(0, 4, 0, 2) };
        strip = new ThumbStrip { Dock = DockStyle.Fill };
        var stripHost = new Panel { Dock = DockStyle.Fill, Margin = new Padding(0, 2, 0, 2), BackColor = Theme.Card };
        stripHost.Controls.Add(strip);
        stripHost.Controls.Add(stripBar);
        even = DialogLayout.Button("均匀取", EvenOut);
        clear = DialogLayout.Button("全不选", () => { chosen.Clear(); Changed(); });
        reversed = new DialogCheckBox { Text = "倒着用", Margin = new Padding(10, 9, 0, 0) };
        reversed.Checked = current.Count >= 2 && current[0] > current[^1];
        status = new Label { AutoSize = true, Margin = new Padding(12, 10, 0, 0) };
        var tools = new FlowLayoutPanel { AutoSize = true, WrapContents = true, Dock = DockStyle.Fill, Margin = Padding.Empty, BackColor = Theme.Card };
        tools.Controls.AddRange([even, clear, reversed, status]);

        // the one column is as wide as the window and the two lines of text wrap in it (otherwise a long line - the
        // colour effect's explanation - makes the column wider than the window and pushes the timeline, the small
        // pictures and the text past its right edge)
        table.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        void FitText()
        {
            int w = Math.Max(1, table.ClientSize.Width - table.Padding.Horizontal);
            foreach (var l in new Label[] { title, rule }) l.MaximumSize = new Size(Math.Max(1, w - l.Margin.Horizontal), 0);
        }
        table.Resize += (_, _) => FitText();
        table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        table.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        table.RowStyles.Add(new RowStyle(SizeType.Absolute, 46));
        table.RowStyles.Add(new RowStyle(SizeType.Absolute, 112));
        table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        foreach (var c in new Control[] { title, rule, view, controls, timeline, stripHost, tools }) table.Controls.Add(c);

        var cancel = DialogLayout.Button("取消", Close);
        cancel.DialogResult = DialogResult.Cancel;
        ok = DialogLayout.Primary("用这些帧");
        ok.Click += (_, _) => Accept();
        Controls.Add(table);
        Controls.Add(DialogLayout.ButtonBar([], [cancel, ok]));
        CancelButton = cancel;

        strip.Clicked += i => { GoTo(i); ToggleCurrent(); };
        strip.ScrollChanged += () => { if (stripBar.Value != strip.Offset) stripBar.Value = Math.Clamp(strip.Offset, stripBar.Minimum, Math.Max(stripBar.Minimum, stripBar.Maximum - stripBar.LargeChange + 1)); };
        stripBar.Scroll += (_, _) => strip.Offset = stripBar.Value;
        strip.Resize += (_, _) => FitStripBar();
        timeline.Scrubbed += GoToFrame;
        player.Tick += (_, _) => Advance();
        settle.Tick += (_, _) => { settle.Stop(); _ = Sharpen(); };
        onlyChosen.CheckedChanged += (_, _) => { if (player.Enabled) StartPlaying(); };
        reversed.CheckedChanged += (_, _) => Changed();
        FormClosed += (_, _) =>
        {
            player.Dispose();
            settle.Dispose();
            sharpSeq++;
            foreach (var b in small) b.Dispose();
        };
        view.Message = "正在读出每一帧……";
        Changed();
        CompleteLayout();
        Shown += (_, _) => _ = ReadFrames();
    }

    // ---- for driving the window from code -----------------------------------------------------------------------
    internal bool Loaded => loaded;
    internal int Position => numbers.Length == 0 ? -1 : numbers[pos];
    internal IReadOnlyCollection<int> Chosen => chosen;
    internal bool Playing => player.Enabled;
    internal bool CanAccept => ok.Enabled;
    internal ThumbStrip Strip => strip;
    internal TimelineBar Timeline => timeline;
    internal Button PlayButton => play;
    internal Button EvenButton => even;
    internal DialogCheckBox OnlyChosen => onlyChosen;
    internal string StatusText => status.Text;
    internal void AcceptNow() => Accept();

    // ---- reading the frames ------------------------------------------------------------------------------------------
    async Task ReadFrames()
    {
        try
        {
            int height = Math.Clamp(DialogLayout.Px(this, 300), 160, 480);
            var answer = await EngineCalls.Call(host, "frame_strip", new JsonObject
            {
                ["source"] = source.DeepClone(), ["height"] = height, ["turn"] = turn, ["flip_vertical"] = flip,
            }) as JsonObject;
            if (IsDisposed || answer is null) return;
            numbers = (answer["frames"] as JsonArray ?? []).Select(n => (int)(Reply.L(n) ?? 0)).ToArray();
            total = (int)(Reply.L(answer["total"]) ?? numbers.Length);
            fps = Reply.D(answer["fps"]) ?? 0;
            var jpgs = answer["jpgs"] as JsonArray ?? [];
            var pics = await Task.Run(() => jpgs.Select(PngData.Decode).Select(b => b ?? new Bitmap(2, 2)).ToArray());
            if (IsDisposed)
            {
                foreach (var b in pics) b.Dispose();
                return;
            }
            small = pics;
            loaded = numbers.Length > 0 && small.Length == numbers.Length;
            strip.SetFrames(numbers, small);
            timeline.SetFrames(total, numbers);
            view.Message = loaded ? "" : "这段素材读不出帧。";
            FitStripBar();
            pos = 0;
            if (chosen.Count > 0) GoToFrame(chosen.Min);
            else ShowAt(0);
            Changed();
        }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException)
        {
            if (!IsDisposed) view.Message = "帧没读出来：" + e.Message;
        }
    }

    /// <summary>The frame being looked at, larger and sharper, once it has stayed a moment (not while playing).</summary>
    async Task Sharpen()
    {
        if (!loaded || player.Enabled || flip || IsDisposed) return;
        int seq = ++sharpSeq, frame = numbers[pos];
        int height = Math.Clamp(view.Height, 120, 1080);
        if (height <= small[pos].Height * 1.15) return;
        try
        {
            var answer = await EngineCalls.Call(host, "thumbs", new JsonObject
            {
                ["source"] = source.DeepClone(), ["frames"] = new JsonArray(frame), ["height"] = height, ["turn"] = turn,
            });
            if (seq != sharpSeq || IsDisposed || numbers.Length == 0 || numbers[pos] != frame || player.Enabled) return;
            if (PngData.All(answer).FirstOrDefault() is JsonNode png && PngData.Decode(png) is Bitmap b) view.SetSharp(b);
        }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException) { }
    }

    // ---- moving about ----------------------------------------------------------------------------------------------------
    void ShowAt(int i)
    {
        if (numbers.Length == 0) return;
        pos = Math.Clamp(i, 0, numbers.Length - 1);
        int f = numbers[pos];
        view.SetFrame(small[pos], f, chosen.Contains(f) ? Order().IndexOf(f) + 1 : 0);
        strip.Current = pos;
        strip.Reveal(pos);
        timeline.Current = f;
        string time = fps > 0 ? $"，{TimeSpan.FromSeconds(f / fps):m\\:ss\\.ff}" : "";
        position.Text = $"第 {f} 帧，共 {total} 帧{time}";
        toggle.Text = chosen.Contains(f) ? "不选这一帧" : "选中这一帧";
        if (!player.Enabled)
        {
            settle.Stop();
            settle.Start();
        }
    }

    void GoTo(int i) => ShowAt(i);

    void GoToFrame(int frame)
    {
        if (numbers.Length == 0) return;
        int best = 0;
        for (int i = 1; i < numbers.Length; i++)
            if (Math.Abs(numbers[i] - frame) < Math.Abs(numbers[best] - frame)) best = i;
        ShowAt(best);
    }

    void Step(int by)
    {
        StopPlaying();
        ShowAt(pos + by);
    }

    void TogglePlay()
    {
        if (player.Enabled) StopPlaying();
        else StartPlaying();
    }

    void StartPlaying()
    {
        if (!loaded) return;
        bool flipBook = onlyChosen.Checked && chosen.Count > 0;
        // the material at its own speed (a strip of every k-th frame k times slower), the chosen frames as a flip book
        double perFrame = flipBook ? 1000.0 / 6 : fps > 0 ? 1000.0 / fps * Math.Max(1, numbers.Length > 1 ? numbers[1] - numbers[0] : 1) : 1000.0 / 24;
        player.Interval = Math.Max(15, (int)Math.Round(perFrame));
        playAt = 0;
        player.Start();
        play.Text = "⏸ 暂停";
    }

    void StopPlaying()
    {
        if (!player.Enabled) return;
        player.Stop();
        play.Text = "▶ 播放";
        settle.Stop();
        settle.Start();
    }

    void Advance()
    {
        if (!loaded) { StopPlaying(); return; }
        if (onlyChosen.Checked && chosen.Count > 0)
        {
            var order = Order();
            GoToFrame(order[playAt++ % order.Count]);
        }
        else ShowAt(pos + 1 >= numbers.Length ? 0 : pos + 1);
    }

    // ---- choosing ----------------------------------------------------------------------------------------------------------
    /// <summary>The chosen frames in the order they are to be used.</summary>
    List<int> Order() => reversed.Checked ? chosen.Reverse().ToList() : chosen.ToList();

    void ToggleCurrent()
    {
        if (numbers.Length == 0) return;
        int f = numbers[pos];
        if (!chosen.Remove(f)) chosen.Add(f);
        Changed();
    }

    /// <summary>均匀取: as many frames as the effect takes (动画: as many as are chosen now, else 8), spread evenly from the
    /// first chosen frame to the last (all of the material when fewer than two are chosen), as the engine's pick_frames.</summary>
    void EvenOut()
    {
        if (numbers.Length == 0) return;
        // nothing usable chosen: as many as the effect takes, at most 8 (动画 takes up to 255; 8 is its default count)
        int count = allowed.Contains(chosen.Count) ? chosen.Count : Math.Min(allowed[^1], Math.Max(allowed[0], 8));
        int first = chosen.Count >= 2 ? chosen.Min : 0, last = chosen.Count >= 2 ? chosen.Max : total - 1;
        if (last - first + 1 < count) { first = 0; last = total - 1; }
        chosen.Clear();
        if (count == 1) chosen.Add((int)Py.RoundInt((first + last) / 2.0));
        else
            for (int k = 0; k < count; k++) chosen.Add(first + (int)Py.RoundInt((double)k * (last - first) / (count - 1)));
        Changed();
    }

    void Changed()
    {
        var order = Order();
        strip.SetChosen(order);
        timeline.SetChosen(order);
        int n = chosen.Count;
        bool good = allowed.Contains(n);
        string want = allowed.Length == 1 ? $"{allowed[0]}" : $"{allowed[0]} 到 {allowed[^1]}";
        status.Text = good ? $"选了 {n} 帧：第 {string.Join("、", order)} 帧。"
            : n < allowed[0] ? $"选了 {n} 帧，要 {want} 帧，还差 {allowed[0] - n} 帧。"
            : $"选了 {n} 帧，最多 {allowed[^1]} 帧，多了 {n - allowed[^1]} 帧。";
        status.ForeColor = good ? Theme.Text : DialogLayout.Bad;
        ok.Enabled = good && loaded;
        if (numbers.Length > 0)
        {
            int f = numbers[pos];
            toggle.Text = chosen.Contains(f) ? "不选这一帧" : "选中这一帧";
            view.SetFrame(small[pos], f, chosen.Contains(f) ? order.IndexOf(f) + 1 : 0, keepSharp: true);
        }
    }

    void Accept()
    {
        if (!ok.Enabled) return;
        StopPlaying();
        Result = Order();
        DialogResult = DialogResult.OK;
        Close();
    }

    void FitStripBar()
    {
        int extra = Math.Max(0, strip.ContentWidth - strip.Width);
        stripBar.Minimum = 0;
        stripBar.LargeChange = Math.Max(1, strip.Width);
        stripBar.SmallChange = Math.Max(1, strip.Width / 10);
        stripBar.Maximum = Math.Max(0, extra + stripBar.LargeChange - 1);
        stripBar.Enabled = extra > 0;
        strip.Offset = Math.Min(strip.Offset, extra);
    }

    protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
    {
        switch (keyData)
        {
            case Keys.Left: Step(-1); return true;
            case Keys.Right: Step(1); return true;
            case Keys.Home: StopPlaying(); ShowAt(0); return true;
            case Keys.End: StopPlaying(); ShowAt(numbers.Length - 1); return true;
            case Keys.Space: ToggleCurrent(); return true;
            case Keys.Enter: if (ok.Enabled) Accept(); return true;
        }
        return base.ProcessCmdKey(ref msg, keyData);
    }
}

/// <summary>The frame being looked at, as large as fits, on dark grey; its number and, when it is chosen, its place
/// in the order.</summary>
internal sealed class FrameView : Control
{
    Bitmap? frame, sharp;
    int number, order;
    string message = "";

    public FrameView()
    {
        SetStyle(ControlStyles.OptimizedDoubleBuffer | ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
        BackColor = Color.FromArgb(0x22, 0x26, 0x2E);
    }

    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public string Message { get => message; set { message = value; Invalidate(); } }

    public void SetFrame(Bitmap b, int n, int place, bool keepSharp = false)
    {
        if (!keepSharp || n != number)
        {
            sharp?.Dispose();
            sharp = null;
        }
        frame = b;
        number = n;
        order = place;
        Invalidate();
    }

    public void SetSharp(Bitmap b)
    {
        sharp?.Dispose();
        sharp = b;
        Invalidate();
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.Clear(BackColor);
        if (message.Length > 0 || frame is null)
        {
            TextRenderer.DrawText(g, Lang.T(message), Font, ClientRectangle, Color.FromArgb(0xC8, 0xCE, 0xD8),
                                  TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.WordBreak);
            return;
        }
        PngData.DrawFitted(g, sharp ?? frame, new RectangleF(0, 0, Width, Height));
        if (order > 0)
        {
            using var f = new Font(Font.FontFamily, Font.Size * 1.1f, FontStyle.Bold);
            string text = $"已选：第 {order} 张";
            var size = TextRenderer.MeasureText(text, f);
            var box = new Rectangle(8, 8, size.Width + 12, size.Height + 6);
            using var back = new SolidBrush(Color.FromArgb(230, Theme.Primary));
            g.FillRectangle(back, box);
            TextRenderer.DrawText(g, Lang.T(text), f, box, Color.White, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
        }
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) sharp?.Dispose();
        base.Dispose(disposing);
    }
}

/// <summary>The time line: the whole material from its first frame to its last, the chosen frames marked with their
/// place in the order, the frame looked at as an orange line. Click or drag to go there.</summary>
internal sealed class TimelineBar : Control
{
    int total = 1, current;
    int[] numbers = [];
    List<int> chosen = [];
    bool dragging;
    public event Action<int>? Scrubbed;

    public TimelineBar()
    {
        SetStyle(ControlStyles.OptimizedDoubleBuffer | ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
        BackColor = Theme.Card;
        Cursor = Cursors.Hand;
    }

    public void SetFrames(int count, int[] frames)
    {
        total = Math.Max(1, count);
        numbers = frames;
        Invalidate();
    }

    public void SetChosen(List<int> order)
    {
        chosen = order;
        Invalidate();
    }

    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public int Current { get => current; set { current = value; Invalidate(); } }

    int Px(int n) => DialogLayout.Px(this, n);

    Rectangle Track => new(Px(10), Height - Px(16), Math.Max(10, Width - Px(20)), Px(8));

    internal float XOf(int frame) => Track.Left + (total <= 1 ? 0 : (float)frame / (total - 1) * Track.Width);

    int FrameAt(int x) => total <= 1 ? 0 : (int)Math.Round(Math.Clamp((x - Track.Left) / (double)Track.Width, 0, 1) * (total - 1));

    protected override void OnMouseDown(MouseEventArgs e)
    {
        base.OnMouseDown(e);
        if (e.Button != MouseButtons.Left) return;
        dragging = true;
        Capture = true;
        Scrubbed?.Invoke(FrameAt(e.X));
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        base.OnMouseMove(e);
        if (dragging) Scrubbed?.Invoke(FrameAt(e.X));
    }

    protected override void OnMouseUp(MouseEventArgs e)
    {
        base.OnMouseUp(e);
        dragging = false;
        Capture = false;
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.Clear(BackColor);
        g.SmoothingMode = SmoothingMode.AntiAlias;
        var t = Track;
        using (var track = new SolidBrush(Color.FromArgb(0xDD, 0xE3, 0xEB))) g.FillRectangle(track, t);
        if (chosen.Count >= 2)
        {
            float a = XOf(chosen.Min()), b = XOf(chosen.Max());
            using var span = new SolidBrush(Color.FromArgb(0x9C, 0xC1, 0xF0));
            g.FillRectangle(span, a, t.Top, Math.Max(1, b - a), t.Height);
        }
        using var small = new Font(Font.FontFamily, Font.Size * 0.85f);
        using (var mark = new SolidBrush(Theme.Primary))
            for (int i = 0; i < chosen.Count; i++)
            {
                float x = XOf(chosen[i]);
                g.FillRectangle(mark, x - Px(1), t.Top - Px(4), Px(3), t.Height + Px(8));
                TextRenderer.DrawText(g, (i + 1).ToString(), small, new Point((int)x - Px(5), t.Top - Px(20)), Theme.Primary);
            }
        float c = XOf(current);
        using (var head = new Pen(Color.FromArgb(0xE8, 0x71, 0x0A), Px(2)))
            g.DrawLine(head, c, t.Top - Px(6), c, t.Bottom + Px(4));
    }
}

/// <summary>Every frame of the material, small, side by side; the chosen ones framed in blue with their place in the
/// order, the one looked at outlined in orange. Click a frame to go there and choose it (or not). It scrolls
/// sideways by its own bar (it is drawn here, frame by frame, so that hundreds of frames stay quick).</summary>
internal sealed class ThumbStrip : Control
{
    int[] numbers = [];
    Bitmap[] pictures = [];
    Dictionary<int, int> placeOf = [];
    int offset, current = -1;
    public event Action<int>? Clicked;
    public event Action? ScrollChanged;

    public ThumbStrip()
    {
        SetStyle(ControlStyles.OptimizedDoubleBuffer | ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
        BackColor = Theme.Card;
        Cursor = Cursors.Hand;
    }

    int Px(int n) => DialogLayout.Px(this, n);

    int ThumbH => Math.Max(Px(30), Height - Px(26));

    int ThumbW => pictures.Length == 0 ? ThumbH : Math.Max(Px(16), (int)Math.Round(ThumbH * (double)pictures[0].Width / Math.Max(1, pictures[0].Height)));

    int Gap => Px(6);

    int Slot => ThumbW + Gap;

    internal int ContentWidth => numbers.Length * Slot + Gap;

    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public int Offset
    {
        get => offset;
        set
        {
            int v = Math.Clamp(value, 0, Math.Max(0, ContentWidth - Width));
            if (v == offset) return;
            offset = v;
            Invalidate();
            ScrollChanged?.Invoke();
        }
    }

    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public int Current { get => current; set { current = value; Invalidate(); } }

    public void SetFrames(int[] frames, Bitmap[] pics)
    {
        numbers = frames;
        pictures = pics;
        offset = 0;
        Invalidate();
    }

    public void SetChosen(List<int> order)
    {
        placeOf = order.Select((f, i) => (f, i)).ToDictionary(t => t.f, t => t.i + 1);
        Invalidate();
    }

    /// <summary>The frame at place i scrolled into view.</summary>
    public void Reveal(int i)
    {
        int left = Gap + i * Slot - offset;
        if (left < 0) Offset = Gap + i * Slot - Gap;
        else if (left + ThumbW > Width) Offset = Gap + i * Slot + ThumbW + Gap - Width;
    }

    /// <summary>Where the small picture of place i is drawn now (where a click from code goes).</summary>
    internal Rectangle ThumbBounds(int i) => new(Gap + i * Slot - offset, Px(4), ThumbW, ThumbH);

    protected override void OnMouseDown(MouseEventArgs e)
    {
        base.OnMouseDown(e);
        if (e.Button != MouseButtons.Left || numbers.Length == 0) return;
        int i = (e.X + offset - Gap) / Slot;
        if (i < 0 || i >= numbers.Length) return;
        if (!ThumbBounds(i).Contains(e.Location)) return;
        Clicked?.Invoke(i);
    }

    /// <summary>The wheel scrolls the strip sideways (it moves the view, it changes nothing).</summary>
    protected override void OnMouseWheel(MouseEventArgs e)
    {
        Offset -= Math.Sign(e.Delta) * Slot * 3;
        if (e is HandledMouseEventArgs h) h.Handled = true;
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.Clear(BackColor);
        if (numbers.Length == 0) return;
        int first = Math.Max(0, (offset - Gap) / Slot), last = Math.Min(numbers.Length - 1, (offset + Width) / Slot + 1);
        using var dark = new SolidBrush(Color.FromArgb(0x22, 0x26, 0x2E));
        using var blue = new Pen(Theme.Primary, Px(3));
        using var orange = new Pen(Color.FromArgb(0xE8, 0x71, 0x0A), Px(2));
        using var badge = new SolidBrush(Theme.Primary);
        using var bold = new Font(Font.FontFamily, Font.Size * 0.9f, FontStyle.Bold);
        using var smallFont = new Font(Font.FontFamily, Font.Size * 0.8f);
        g.InterpolationMode = InterpolationMode.Bilinear;
        for (int i = first; i <= last; i++)
        {
            var r = ThumbBounds(i);
            g.FillRectangle(dark, r);
            if (i < pictures.Length) g.DrawImage(pictures[i], r);
            bool chosen = placeOf.TryGetValue(numbers[i], out int place);
            if (chosen)
            {
                g.DrawRectangle(blue, r.X + Px(1), r.Y + Px(1), r.Width - Px(3), r.Height - Px(3));
                string text = place.ToString();
                var size = TextRenderer.MeasureText(text, bold);
                var box = new Rectangle(r.X + Px(3), r.Y + Px(3), size.Width + Px(4), size.Height);
                g.FillRectangle(badge, box);
                TextRenderer.DrawText(g, text, bold, box, Color.White, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
            }
            if (i == current) g.DrawRectangle(orange, r.X - Px(2), r.Y - Px(2), r.Width + Px(3), r.Height + Px(3));
            TextRenderer.DrawText(g, numbers[i].ToString(), smallFont, new Rectangle(r.X - Gap / 2, r.Bottom + Px(2), r.Width + Gap, Px(18)),
                                  chosen ? Theme.Primary : Theme.Muted, TextFormatFlags.HorizontalCenter | TextFormatFlags.Top);
        }
    }
}
