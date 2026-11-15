using System.Globalization;
using System.Text.Json.Nodes;
using DiscDiffractStudio.Engine;
using DiscDiffractStudio.Model;

namespace DiscDiffractStudio.Ui;

public static partial class StudioDialogs
{
    /// <summary>放到盘上: the window that puts a material on the disc (a fixed effect list, the automatic viewing
    /// direction and the picture direction remembered for the same source). The
    /// engine imports it (add_object); the new project comes back as one undo step. Returns the new object's index,
    /// or null when nothing was placed.</summary>
    public static async Task<int?> PlaceOnDisc(IStudioHost host, MaterialRef material, System.Drawing.PointF? atMm)
    {
        using var dlg = new PlaceDialog(host, material, atMm);
        await DialogServices.Show(dlg, host.Window);
        return dlg.Added;
    }
}

/// <summary>The 放到盘上 window.</summary>
internal sealed class PlaceDialog : DialogForm
{
    internal static readonly (string Key, string Name)[] Effects =
    [
        ("stereo", "立体（左右眼两张图）"), ("animation", "黑白动画（2 到 8 帧）"), ("color", "彩色动画（实验性，2 到 6 帧）"),
        ("flip", "黑白两帧切换"), ("colorflip", "彩色两帧切换（实验性）"), ("single", "单张图"),
    ];
    internal static readonly (int Turn, string Name)[] Turns = [(0, "原样"), (90, "顺时针转 90°"), (180, "转 180°"), (270, "逆时针转 90°")];
    internal static readonly (string Key, string Name)[] Converge =
    [
        ("none", "不做"), ("auto", "自动：上部不动"), ("auto:middle", "自动：中部不动"), ("auto:bottom", "自动：下部不动"),
        ("auto:whole", "自动：整幅对得最齐"), ("mm", "每帧固定平移"),
    ];
    static int CaptionWidth => Lang.English ? 140 : 78;           // the English captions are longer ("Picture orientation")
    const double FarthestDrop = 62.0;                    // mm from the hub: dropped further out is no drop point

    readonly IStudioHost host;
    readonly MaterialRef m;
    readonly List<(string Key, string Text, double X, double Y)> places = [];
    readonly ComboBox placeBox, turnBox, convBox;
    readonly Label sizeNote, effectNote, viewNote, countNote, turnNote, convNote, mmUnit, problem;
    readonly RadioButton[] radios;
    readonly NumericUpDown countBox, firstBox, lastBox, mmBox, depthBox, eyeBox;
    readonly FieldRow depthField, convField;
    readonly Label depthNote;
    readonly DialogCheckBox flipBox, maskBox;
    readonly FrameStrip strip;
    readonly Button pickButton;
    List<int>? chosenPicks;                              // 自己选帧: the frames the user chose one by one
    readonly ProgressLine busyBar;
    readonly Button cancel;
    readonly PrimaryButton ok;
    readonly System.Windows.Forms.Timer stripTimer = new() { Interval = 150 };
    readonly string sourceKey;
    readonly bool flipShown;
    readonly string? missing;
    bool loading, busy, arrowReady;
    int arrowSeq, stripSeq;
    double arrow = Place.ArrowUpright;
    string viewText = "";
    (double Inner, double Outer)? ring;

    public int? Added { get; private set; }

    public PlaceDialog(IStudioHost host, MaterialRef material, PointF? atMm) : base("放到盘上", Lang.English ? 740 : 660, 600)
    {
        this.host = host;
        m = material;
        sourceKey = StudioSettings.SourceKey(m.Source);
        missing = Missing(m);
        var body = new DialogStack();
        body.Controls.Add(DialogLayout.Title($"“{m.Name}”"));
        body.Controls.Add(DialogLayout.Muted($"{MaterialText.Kind(m.Kind)}，{m.Frames} 帧，{m.Width} × {m.Height} 像素", bottom: 8));

        // ---- 位置
        if (atMm is PointF p && Math.Sqrt((double)p.X * p.X + (double)p.Y * p.Y) <= FarthestDrop)
            places.Add(("at", $"放下的位置（{Py.Fixed(p.X, 0)}, {Py.Fixed(p.Y, 0)} mm）", p.X, p.Y));
        foreach (int s in new[] { 12, 3, 6, 9 })
        {
            var pos = Geo.SlotPos[s];
            places.Add((s.ToString(CultureInfo.InvariantCulture), $"{s} 点钟" + (SlotTaken(s) ? "（已有对象）" : ""), pos.X, pos.Y));
        }
        placeBox = DialogLayout.Choice(300, places.Select(t => t.Text));
        placeBox.SelectedIndex = places.FindIndex(t => t.Key == (places[0].Key == "at" ? "at" : FreeSlot().ToString(CultureInfo.InvariantCulture)));
        body.Controls.Add(Field("位置", Inputs(placeBox)));
        sizeNote = Note();
        body.Controls.Add(sizeNote);

        // ---- 效果: always the same five, greyed only by the number of frames
        var effectPanel = new FlowLayoutPanel { AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, WrapContents = true, Margin = Padding.Empty };
        radios = Effects.Select(e => new RadioButton
        {
            Text = e.Name, Tag = e.Key, AutoSize = true, MinimumSize = new Size(232, 0), Margin = new Padding(0, 3, 8, 1),
            Enabled = e.Key is "single" or "stereo" || m.Frames >= 2,              // 立体 also from one photograph (depth)
        }).ToArray();
        effectPanel.Controls.AddRange(radios);
        body.Controls.Add(Field("效果", effectPanel));
        effectNote = Note(m.Frames >= 2 ? "" : "黑白动画、彩色动画、黑白两帧切换要 2 帧以上的素材（视频、动图或图片序列）；立体可以用一张照片做（自动估深度）。");
        effectNote.Visible = m.Frames < 2;
        body.Controls.Add(effectNote);
        // how it will sit and how to look at it: the line that matters most here, set off from the rest
        viewNote = Note("正在按效果定观看方向……", Theme.Muted);
        viewNote.BackColor = Color.FromArgb(0xEE, 0xF4, 0xFC);
        viewNote.Padding = new Padding(8, 5, 8, 5);
        viewNote.Margin = new Padding(CaptionWidth, 2, 0, 8);
        body.Controls.Add(viewNote);

        // ---- 取帧
        int n = Math.Max(1, m.Frames);
        countBox = DialogLayout.Number(1, Math.Max(1, Math.Min(8, n)), 0, 1, Math.Min(8, n), 58);
        firstBox = DialogLayout.Number(0, n - 1, 0, 1, 0, 78);
        lastBox = DialogLayout.Number(0, n - 1, 0, 1, n - 1, 78);
        pickButton = DialogLayout.AsyncButton("自己选帧…", ChooseFrames);
        pickButton.Margin = new Padding(8, 0, 0, 0);
        var framesRow = Inputs(DialogLayout.Between("取"), countBox, DialogLayout.Between("帧，从第"), firstBox, DialogLayout.Between("到第"),
                               lastBox, DialogLayout.Between($"帧（共 {n} 帧）", muted: true), pickButton);
        var framesField = Field("取帧", framesRow);
        framesField.Visible = m.Frames > 1;
        body.Controls.Add(framesField);
        countNote = Note();
        countNote.Visible = m.Frames > 1;
        body.Controls.Add(countNote);
        strip = new FrameStrip { Margin = new Padding(CaptionWidth, 2, 0, 8) };
        body.Controls.Add(strip);

        // ---- 立体感: 立体 from one photograph, its depth estimated (depth3d.py)
        depthBox = DialogLayout.Number(1, 30, 0, 1, 8, 70);
        // the viewing distance is chosen here, before the depth model runs: changed later in the panel, the two views
        // are computed again, after a question
        eyeBox = DialogLayout.Number(26, 150, 0, 1, 50, 70);
        depthField = Field("立体感", Inputs(depthBox, DialogLayout.Between("mm（画面前后一共多深）", muted: true),
                                            DialogLayout.Between("观看距离"), eyeBox, DialogLayout.Between("cm", muted: true)));
        body.Controls.Add(depthField);
        depthNote = Note("一张照片：自动估出每一处的远近，按这个观看距离生成左眼、右眼两张图（大约 3 秒）。画面中间那块在盘面上，近的浮出来，远的沉下去；"
                         + "数越大越立体，太大时前面东西的边上会拉丝。观看距离默认 50 cm（不是 50 cm 的立体还没上过实盘）；放好以后再改，要重新计算。");
        body.Controls.Add(depthNote);

        // ---- 画面方向 (remembered for the same source)
        turnBox = DialogLayout.Choice(170, Turns.Select(t => t.Name));
        int lastTurn = host.Settings.LastTurn.TryGetValue(sourceKey, out int t0) ? t0 : 0;
        turnBox.SelectedIndex = Math.Max(0, Array.FindIndex(Turns, t => t.Turn == lastTurn));
        flipBox = new DialogCheckBox { Text = "画面上下颠倒存的，翻过来", Margin = new Padding(6, 5, 0, 0) };
        flipShown = m.Frames > 1 && m.Kind != "sequence";            // importer: flip_vertical is for stacks, GIFs and videos
        flipBox.Visible = flipShown;
        body.Controls.Add(Field("画面方向", Inputs(turnBox, flipBox)));
        turnNote = Note(host.Settings.LastTurn.ContainsKey(sourceKey)
            ? $"上次放这段素材时选的是“{Turns.First(t => t.Turn == lastTurn).Name}”，这次照样。"
            : "录屏是横着存的（人躺着、头朝左），就选“顺时针转 90°”。同一段素材下次会记住这次的选择。");
        body.Controls.Add(turnNote);

        // ---- 会聚 (the mm only for 每帧固定平移), 遮边
        convBox = DialogLayout.Choice(190, Converge.Select(c => c.Name));
        mmBox = DialogLayout.Number(-5, 5, 2, 0.05m, 0.3m, 70);
        mmUnit = DialogLayout.Between("mm");
        maskBox = new DialogCheckBox { Text = "遮边", Checked = true, Margin = new Padding(10, 5, 0, 0) };
        convField = Field("会聚", Inputs(convBox, mmBox, mmUnit, maskBox));
        body.Controls.Add(convField);
        convNote = Note();
        body.Controls.Add(convNote);

        // ---- what went wrong, or that it is working
        busyBar = new ProgressLine { Visible = false, Margin = new Padding(0, 6, 0, 4) };
        body.Controls.Add(busyBar);
        problem = Note(color: DialogLayout.Bad);
        problem.Margin = new Padding(0, 2, 0, 4);
        problem.Visible = false;
        body.Controls.Add(problem);

        cancel = DialogLayout.Button("取消", Close);
        cancel.DialogResult = DialogResult.Cancel;
        ok = DialogLayout.Primary("放到盘上");
        ok.Click += (_, _) => DialogLayout.RunAsync(ok, Submit);
        Frame(body, DialogLayout.ButtonBar([], [cancel, ok]));
        CancelButton = cancel;
        AcceptButton = ok;

        // ---- what follows what
        placeBox.SelectedIndexChanged += (_, _) => { if (!loading) { ShowSize(); AskArrow(); } };
        foreach (var r in radios) r.CheckedChanged += (_, _) => { if (r.Checked && !loading) EffectPicked(); };
        // a number typed or stepped: the frames are spread evenly again (the ones chosen one by one are let go)
        countBox.ValueChanged += (_, _) => { if (!loading) { chosenPicks = null; FramesChanged(); } };
        firstBox.ValueChanged += (_, _) => { if (!loading) { chosenPicks = null; FramesChanged(); } };
        lastBox.ValueChanged += (_, _) => { if (!loading) { chosenPicks = null; FramesChanged(); } };
        turnBox.SelectedIndexChanged += (_, _) => { if (!loading) { ShowSize(); AskArrow(); ScheduleStrip(); } };
        convBox.SelectedIndexChanged += (_, _) => { if (!loading) ShowConverge(); };
        stripTimer.Tick += (_, _) => { stripTimer.Stop(); _ = AskStrip(); };
        FormClosing += (_, e) =>
        {
            if (!busy) return;
            e.Cancel = true;
            problem.ForeColor = Theme.Muted;
            problem.Text = "正在生成对象，等它做完。";
            problem.Visible = true;
        };
        FormClosed += (_, _) => { stripTimer.Dispose(); arrowSeq++; stripSeq++; };

        loading = true;
        // a photograph starts as 单张图 (立体 from it estimates its depth, which is asked for, not done by default)
        (m.Frames < 2 ? radios.First(r => (string?)r.Tag == "single") : radios.First(r => r.Enabled)).Checked = true;
        loading = false;
        EffectChanged();
        ShowSize();
        AskRing();
        CompleteLayout();
    }

    // ---- small builders --------------------------------------------------------------------------------------
    /// <summary>A caption at the left and its inputs (a wrapping row, or the effect buttons) at the right.</summary>
    static FieldRow Field(string caption, Control content) => DialogLayout.Field(caption, content, CaptionWidth);

    static DialogRow Inputs(params Control[] controls) => DialogLayout.Inputs(controls);

    /// <summary>A line under a row, lined up with its inputs.</summary>
    static Label Note(string text = "", Color? color = null) =>
        new() { Text = text, AutoSize = true, ForeColor = color ?? Theme.Muted, Margin = new Padding(CaptionWidth, 0, 0, 6) };

    // ---- what is chosen --------------------------------------------------------------------------------------
    internal string Effect => (string)(radios.FirstOrDefault(r => r.Checked)?.Tag ?? "single");
    internal int Turn => Turns[Math.Max(0, turnBox.SelectedIndex)].Turn;
    internal string ConvergeKey => Converge[Math.Max(0, convBox.SelectedIndex)].Key;
    internal (double X, double Y) Where => (places[Math.Max(0, placeBox.SelectedIndex)].X, places[Math.Max(0, placeBox.SelectedIndex)].Y);
    internal double Arrow => arrow;
    internal string ViewingNote => viewNote.Text;
    internal bool CanPlace => ok.Enabled;
    internal IReadOnlyList<RadioButton> EffectButtons => radios;
    internal NumericUpDown CountBox => countBox;
    internal NumericUpDown FirstBox => firstBox;
    internal NumericUpDown LastBox => lastBox;
    internal NumericUpDown MmBox => mmBox;
    internal ComboBox ConvergeBox => convBox;
    internal ComboBox TurnBox => turnBox;
    internal ComboBox PlaceBox => placeBox;
    internal CheckBox MaskBox => maskBox;
    internal Label CountNote => countNote;
    internal Label ProblemLine => problem;
    internal FrameStrip Strip => strip;
    internal bool Busy => busy;
    internal bool ArrowReady => arrowReady;
    internal string SizeText => sizeNote.Text;
    internal string TurnText => turnNote.Text;
    internal string EffectText => effectNote.Visible ? effectNote.Text : "";
    internal string ConvergeText => convNote.Text;
    internal Button OkButton => ok;
    internal Button CancelButtonForTests => cancel;

    /// <summary>material_aspect: width over height of the frames as they are put on the disc (turned).</summary>
    double Aspect
    {
        get
        {
            double w = Math.Max(1, m.Width), h = Math.Max(1, m.Height);
            return Turn % 180 != 0 ? h / w : w / h;
        }
    }

    (double W, double H) Shape => Geo.ShapeOf(Aspect);

    /// <summary>Some object's centre within 13 mm of the clock position (both ways).</summary>
    bool SlotTaken(int slot)
    {
        var p = Geo.SlotPos[slot];
        var doc = host.Document;
        for (int k = 0; k < doc.Count; k++)
            if (doc.Frame(k) is { } f && Math.Abs(f.CX - p.X) < 13 && Math.Abs(f.CY - p.Y) < 13) return true;
        return false;
    }

    int FreeSlot()
    {
        foreach (int s in new[] { 12, 6, 3, 9 })
            if (!SlotTaken(s)) return s;
        return 12;
    }

    /// <summary>How many frames an effect takes at first: 动画 up to 8 and 彩色 up to 6
    /// (both chosen, from 2), 立体 and 两帧切换 2, 单张图 1.</summary>
    int CountFor(string preset)
    {
        int n = m.Frames;
        return preset switch
        {
            "animation" => Math.Min(8, n),
            "color" => Math.Min(ColourMost, n),
            "stereo" or "flip" or "colorflip" => Math.Min(2, n),
            _ => 1,
        };
    }

    /// <summary>The most frames a colour object takes here (its 6 carriers; the wide range is chosen later, in the panel).</summary>
    const int ColourMost = 6;

    /// <summary>The effects whose number of frames is chosen.</summary>
    static bool CountChosen(string preset) => preset is "animation" or "color";

    /// <summary>importer.pick_frames: `count` frame numbers spread evenly from first to last, both included (first
    /// may be larger: then backwards); null and why when they cannot be taken.</summary>
    internal static (List<int>? Picks, string? Why) PickFrames(int frames, int count, int first, int last)
    {
        if (!(0 <= first && first < frames && 0 <= last && last < frames)) return (null, $"帧号要在 0 到 {frames - 1} 之间。");
        if (count < 1) return (null, "至少要取 1 帧。");
        if (count == 1) return ([(int)Py.RoundInt((first + last) / 2.0)], null);
        int span = Math.Abs(last - first);
        if (span + 1 < count) return (null, $"从第 {first} 到第 {last} 帧只有 {span + 1} 帧，不够取 {count} 帧。");
        int step = last >= first ? 1 : -1;
        return (Enumerable.Range(0, count).Select(k => first + step * (int)Py.RoundInt((double)k * span / (count - 1))).ToList(), null);
    }

    List<int>? Picks(out string? why)
    {
        why = null;
        if (m.Frames <= 1) return [0];
        if (chosenPicks is not null) return chosenPicks;
        var (picks, w) = PickFrames(m.Frames, (int)countBox.Value, (int)firstBox.Value, (int)lastBox.Value);
        why = w;
        return picks;
    }

    // ---- reacting ----------------------------------------------------------------------------------------------
    /// <summary>An effect button was pressed. Frames the user chose one by one are not let go: the frame picker opens
    /// for the new effect with them chosen (as many as it takes), and 取消 there goes back to the effect before (so
    /// switching the effect never spreads the frames evenly again without a word).</summary>
    async void EffectPicked()
    {
        string p = Effect;
        if (p == shownEffect || asking) return;
        if (chosenPicks is { } had && m.Frames > 1)
        {
            int[] allowed = StudioDialogs.FramesFor(p, m.Frames, ColourMost);
            asking = true;
            List<int>? picks;
            try
            {
                picks = await StudioDialogs.PickFrames(host, m.Source, m.Name, p, allowed, Turn, flipShown && flipBox.Checked,
                                                       StudioDialogs.Preselect(had, allowed));
            }
            finally { asking = false; }
            if (IsDisposed) return;
            if (picks is null)
            {
                loading = true;
                try { radios.First(r => (string?)r.Tag == shownEffect).Checked = true; }
                finally { loading = false; }
                return;
            }
            EffectChanged(picks);
            return;
        }
        EffectChanged();
    }

    string shownEffect = "";
    bool asking;

    void EffectChanged(List<int>? keep = null)
    {
        string p = Effect;
        shownEffect = p;
        chosenPicks = null;                                   // another effect takes another number of frames
        bool fromDepth = p == "stereo" && m.Frames < 2;
        depthField.Visible = depthNote.Visible = fromDepth;
        convField.Visible = convNote.Visible = !fromDepth;      // the depth puts the picture's middle on the surface itself
        loading = true;
        try
        {
            if (m.Frames > 1)
            {
                // 动画 and 彩色 take a number of frames you choose (彩色 2 to 6); the others 1 or 2
                countBox.Minimum = 1;
                countBox.Maximum = p == "color" ? Math.Max(1, Math.Min(ColourMost, m.Frames)) : Math.Max(1, Math.Min(8, m.Frames));
                countBox.Minimum = CountChosen(p) ? Math.Min(2, m.Frames) : 1;
                countBox.Value = Math.Clamp(CountFor(p), countBox.Minimum, countBox.Maximum);
                countBox.Enabled = CountChosen(p);
                countNote.Text = p switch
                {
                    "animation" => m.Frames >= 8 ? "黑白动画可以取 2 到 8 帧，在起、止之间均匀地取。" : $"黑白动画可以取 2 到 {m.Frames} 帧（这段素材只有 {m.Frames} 帧），在起、止之间均匀地取。",
                    "color" => $"彩色动画（实验性）可以取 2 到 {Math.Min(ColourMost, m.Frames)} 帧，在起、止之间均匀地取。每帧只用一种颜色（红、绿、蓝轮流），"
                               + "每只眼睛看到相邻三个载波拼成的图，画面动得多就有彩色重影；取 2 帧时左右眼各是完整的一帧。",
                    "stereo" => "立体取 2 帧：起、止两帧，分给左眼和右眼。",
                    "flip" => "黑白两帧切换取 2 帧：起、止两帧，俯仰盘面时换。",
                    "colorflip" => "彩色两帧切换（实验性）取 2 帧：起、止两帧，俯仰盘面时换，两幅都是彩色。颜色只在两个角度附近是对的，中间会变色，两幅图也会叠一小段。",
                    _ => "单张图取起、止中间的那一帧；想要哪一帧，就把起、止都填它。",
                };
            }
        }
        finally { loading = false; }
        if (keep is not null) UsePicks(keep);
        ShowConverge();
        FramesChanged();
        AskArrow();
    }

    /// <summary>自己选帧…: the material played, every frame on a strip, the frames chosen one by one.</summary>
    async Task ChooseFrames()
    {
        if (m.Frames <= 1 || busy) return;
        string p = Effect;
        int[] allowed = StudioDialogs.FramesFor(p, m.Frames, ColourMost);
        var picks = await StudioDialogs.PickFrames(host, m.Source, m.Name, p, allowed, Turn, flipShown && flipBox.Checked, Picks(out _) ?? []);
        if (picks is null || IsDisposed) return;
        UsePicks(picks);
        FramesChanged();
    }

    /// <summary>The frames chosen one by one, shown in the 取帧 row (how many, from, to) and its note.</summary>
    void UsePicks(List<int> picks)
    {
        chosenPicks = picks;
        loading = true;
        try
        {
            if (CountChosen(Effect)) countBox.Value = Math.Clamp(picks.Count, countBox.Minimum, countBox.Maximum);
            firstBox.Value = Math.Clamp(picks[0], firstBox.Minimum, firstBox.Maximum);
            lastBox.Value = Math.Clamp(picks[^1], lastBox.Minimum, lastBox.Maximum);
        }
        finally { loading = false; }
        countNote.Text = $"按你选的 {picks.Count} 帧：第 {string.Join("、", picks)} 帧。改帧数或起止，就回到均匀地取。";
    }

    internal Button PickButton => pickButton;
    internal NumericUpDown DepthBox => depthBox;
    internal NumericUpDown EyeBox => eyeBox;
    internal IReadOnlyList<int>? ChosenPicks => chosenPicks;

    void FramesChanged()
    {
        Picks(out string? why);
        why ??= missing;
        problem.Text = why ?? "";
        problem.ForeColor = DialogLayout.Bad;
        problem.Visible = why is not null;
        UpdateOk();
        ScheduleStrip();
        if (why is not null) FitContent();
    }

    void ShowSize()
    {
        var (w, h) = Shape;
        sizeNote.Text = $"按原图的比例放：{G(w)} × {G(h)} mm（之后可以在盘面上随意缩放、裁剪）";
    }

    static string G(double v) => v.ToString("0.#", CultureInfo.InvariantCulture);

    /// <summary>会聚 is for the effects with frames to slide; its mm counts only for 每帧固定平移 (its
    /// field is greyed otherwise), 遮边 only when something slides.</summary>
    void ShowConverge()
    {
        bool on = Effect is not ("single" or "flip" or "colorflip");
        string mode = ConvergeKey;
        convBox.Enabled = on;
        mmBox.Enabled = mmUnit.Enabled = on && mode == "mm";
        maskBox.Enabled = on && mode != "none";
        convNote.Text = !on
            ? "单张图、黑白两帧切换不用会聚。"
            : mode == "mm"
                ? "每帧固定平移：每一帧比前一帧多挪这么多毫米（正数往右）。遮边：把挪出来的边遮掉。"
                : "会聚：把各帧挪一挪，让想看清的那部分叠在一起，那里最清楚。只有选“每帧固定平移”时才用后面的毫米数。";
    }

    /// <summary>The engine decides the viewing direction for the effect at this place (upright where that already
    /// works, else turned to or away from the hub, or along the circle) and says in one
    /// line how to look at it.</summary>
    async void AskArrow()
    {
        int seq = ++arrowSeq;
        arrowReady = false;
        UpdateOk();
        var (x, y) = Where;
        var (w, h) = Shape;
        try
        {
            var ask = new JsonObject
            {
                ["centre"] = new JsonArray(Py.Round(x, 1), Py.Round(y, 1)), ["preset"] = Effect, ["old_arrow"] = Place.ArrowUpright,
                ["size"] = new JsonArray(w, h),
            };
            if (ring is { } rr) ask["ring"] = new JsonArray(rr.Inner, rr.Outer);      // what this project's calibration can write
            var answer = await EngineCalls.Call(host, "arrow_for", ask);
            if (seq != arrowSeq || IsDisposed) return;
            var r = answer as JsonObject;
            arrow = Geo.Wrap360(Reply.D(r?["arrow"]) ?? Place.ArrowUpright);
            viewText = Reply.S(r?["note"]) ?? "";
            viewNote.Text = viewText;
            viewNote.ForeColor = Theme.SectionText;
        }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException)
        {
            if (seq != arrowSeq || IsDisposed) return;
            arrow = Place.ArrowUpright;
            viewText = "";
            viewNote.Text = "观看方向没算出来（" + e.Message + "），先按正放。";
            viewNote.ForeColor = DialogLayout.Bad;
        }
        arrowReady = true;
        UpdateOk();
        FitContent();
    }

    /// <summary>The ring this project's calibration can write (the engine's ring), for the viewing note's "约 N% 落在能刻
    /// 的范围外"; until it is known the engine takes the nominal one.</summary>
    async void AskRing()
    {
        try
        {
            var r = await EngineCalls.Call(host, "ring") as JsonObject;
            if (IsDisposed || r is null) return;
            if (Reply.D(r["inner_mm"]) is double a && Reply.D(r["outer_mm"]) is double b)
            {
                ring = (a, b);
                AskArrow();
            }
        }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException) { }
    }

    void ScheduleStrip()
    {
        var picks = Picks(out _);
        strip.SetFrames(picks?.Take(9).ToArray() ?? [], Aspect);
        stripTimer.Stop();
        stripTimer.Start();
    }

    /// <summary>The frames that will be taken, small (the engine's thumbs, turned as chosen).</summary>
    async Task AskStrip()
    {
        int seq = ++stripSeq;
        var picks = Picks(out _)?.Take(9).ToArray();
        if (picks is null || picks.Length == 0) return;
        if (missing is not null)
        {
            strip.Failed("素材文件不在了，没有小图。", missing);
            return;
        }
        try
        {
            var answer = await EngineCalls.Call(host, "thumbs", new JsonObject
            {
                ["source"] = m.Source.DeepClone(), ["frames"] = new JsonArray(picks.Select(i => (JsonNode?)i).ToArray()),
                ["height"] = DialogLayout.Px(this, 144), ["turn"] = Turn,
            });
            if (seq != stripSeq || IsDisposed) return;
            var pngs = PngData.All(answer);
            for (int i = 0; i < picks.Length && i < pngs.Count; i++)
                if (PngData.Decode(pngs[i]) is Bitmap b) strip.SetImage(i, b);
            strip.Ready();
        }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException)
        {
            if (seq != stripSeq || IsDisposed) return;
            strip.Failed("帧的小图没取到。", e.Message);
        }
        FitContent();
    }

    void UpdateOk()
    {
        bool picksOk = Picks(out _) is not null;
        bool effectOk = radios.Any(r => r.Checked && r.Enabled);
        ok.Enabled = !busy && picksOk && effectOk && arrowReady && missing is null;
    }

    /// <summary>Why the material cannot be used any more (its file or folder is gone), or null.</summary>
    static string? Missing(MaterialRef m)
    {
        var paths = m.Source is JsonArray a ? a.Select(Reply.S).ToList() : [Reply.S(m.Source)];
        foreach (string? p in paths)
            if (p is null || !(File.Exists(p) || Directory.Exists(p)))
                return $"找不到素材文件“{Path.GetFileName(p ?? "")}”：它可能被移动或删除了。在素材架上把它移出，再重新加入。";
        return null;
    }

    void SetBusy(bool on, string text = "")
    {
        busy = on;
        foreach (Control c in new Control[] { placeBox, turnBox, convBox, countBox, firstBox, lastBox, mmBox, flipBox, maskBox, pickButton, depthBox, eyeBox })
            c.Enabled = !on && c.Enabled;
        foreach (var r in radios) r.Enabled = !on && (r.Tag as string is "single" or "stereo" || m.Frames >= 2);
        if (!on)
        {
            placeBox.Enabled = turnBox.Enabled = flipBox.Enabled = firstBox.Enabled = lastBox.Enabled = mmBox.Enabled = maskBox.Enabled = convBox.Enabled = true;
            pickButton.Enabled = depthBox.Enabled = eyeBox.Enabled = true;
            ShowConverge();
            countBox.Enabled = CountChosen(Effect);
        }
        cancel.Enabled = !on;
        busyBar.Visible = on;
        busyBar.Running = on;
        problem.ForeColor = on ? Theme.Muted : DialogLayout.Bad;
        problem.Text = text;
        problem.Visible = text.Length > 0;
        UseWaitCursor = on;
        UpdateOk();
        if (text.Length > 0) FitContent();
    }

    /// <summary>The material placed: its own path ("source") and the viewing direction the engine chose are sent;
    /// the engine adds it to the shelf and imports it (add_object).</summary>
    async Task Submit()
    {
        UpdateOk();
        if (!ok.Enabled) return;
        string p = Effect;
        var (x, y) = Where;
        var (w, h) = Shape;
        int turn = Turn;
        var spec = new JsonObject
        {
            ["source"] = m.Source.DeepClone(), ["preset"] = p, ["turn"] = turn, ["flip_vertical"] = flipShown && flipBox.Checked,
            ["place"] = new JsonObject
            {
                ["center_mm"] = new JsonArray(Py.Round(x, 1), Py.Round(y, 1)), ["size_mm"] = new JsonArray(w, h), ["arrow_deg"] = Py.Round(arrow, 1),
            },
            ["no_auto_adjust"] = true,
        };
        if (m.Frames > 1)
        {
            spec["count"] = (int)countBox.Value;
            spec["first"] = (int)firstBox.Value;
            spec["last"] = (int)lastBox.Value;
            if (chosenPicks is not null) spec["pick"] = new JsonArray(chosenPicks.Select(i => (JsonNode?)i).ToArray());
        }
        if (p == "stereo" && m.Frames < 2)
        {
            spec["depth3d"] = new JsonObject { ["depth_mm"] = (double)depthBox.Value };
            if (eyeBox.Value != 50) spec["eye_distance_mm"] = (double)eyeBox.Value * 10.0;
        }
        string mode = ConvergeKey;
        if (p is not ("single" or "flip" or "colorflip") && mode != "none" && !(p == "stereo" && m.Frames < 2))
        {
            spec["converge"] = mode.StartsWith("auto", StringComparison.Ordinal) ? JsonValue.Create(mode) : JsonValue.Create((double)mmBox.Value);
            spec["mask_edges"] = maskBox.Checked;
        }
        SetBusy(true, "正在导入素材、生成对象……" + (m.Kind == "video" ? "视频要先取出这几帧，可能要几秒。" : ""));
        try
        {
            var answer = await EngineCalls.Call(host, "add_object", new JsonObject { ["spec"] = spec });
            if (answer is not JsonObject r || r["project"] is not JsonObject project) throw new EngineError("引擎没有交回新的工程。");
            r.Remove("project");
            var objects = project["objects"] as JsonArray;
            int index = (int)(Reply.L(r["index"]) ?? (objects?.Count - 1 ?? 0));
            string name = Reply.S((objects is not null && index >= 0 && index < objects.Count ? objects[index] as JsonObject : null)?["name"]) ?? HoloDocument.Letter(index);
            // what was placed and how to look at it, then what the engine did besides (e.g. brightened it)
            string said = Reply.S(r["notice"]) ?? "";
            // in English each sentence is translated on its own: the engine's viewing note is English already, and glued
            // to a Chinese notice the whole could not be matched
            string notice = Lang.English
                ? string.Join(" ", new[] { $"放上了 {name}。", viewText, said }.Where(s => s.Length > 0).Select(s => Lang.T(s).Trim()))
                : $"放上了 {name}。" + viewText + said;
            host.Settings.LastTurn[sourceKey] = turn;
            host.Settings.Save();
            busy = false;
            host.ApplyProject(project, notice, index);
            Added = index;
            DialogResult = DialogResult.OK;
            Close();
        }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException)
        {
            if (IsDisposed) return;
            SetBusy(false, "没有放上去：" + e.Message);
        }
    }
}

/// <summary>The frames that will be taken, small, in one or two rows (drawn here, so that it is quick).</summary>
internal sealed class FrameStrip : Control
{
    int[] frames = [];
    double aspect = 1;
    readonly Dictionary<int, Bitmap> images = [];
    string? message;
    bool ready, fitting;

    public FrameStrip()
    {
        SetStyle(ControlStyles.OptimizedDoubleBuffer | ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
        BackColor = Theme.Card;
        Height = 96;
    }

    internal int Count => frames.Length;
    internal int Pictures => images.Count;
    internal bool IsReady => ready;
    internal string? Message => message;
    internal IReadOnlyList<int> Frames => frames;

    public void SetFrames(int[] picks, double shape)
    {
        if (picks.SequenceEqual(frames) && Math.Abs(shape - aspect) < 1e-9 && message is null) return;
        Clear();
        frames = picks;
        aspect = Math.Max(0.05, shape);
        message = null;
        FitHeight();
        Invalidate();
    }

    public void SetImage(int i, Bitmap b)
    {
        if (images.Remove(i, out var old)) old.Dispose();
        images[i] = b;
        Invalidate();
    }

    public void Ready() { ready = true; Invalidate(); }

    /// <summary>No small pictures: a short line here, the engine's reason when the mouse rests on it.</summary>
    public void Failed(string text, string? detail = null)
    {
        message = text;
        tip ??= new ToolTip();
        tip.SetToolTip(this, Lang.T(detail ?? ""));
        Invalidate();
    }

    ToolTip? tip;
    internal string? Detail => tip?.GetToolTip(this);

    void Clear()
    {
        foreach (var b in images.Values) b.Dispose();
        images.Clear();
        ready = false;
    }

    int Px(int n) => DialogLayout.Px(this, n);

    /// <summary>The size of each small picture, the room each takes on a row (at least as wide as its caption), and
    /// how many go on a row (at most two rows).</summary>
    (int W, int H, int Slot, int PerRow, int Rows) Tiles()
    {
        int n = Math.Max(1, frames.Length), gap = Px(8), width = Math.Max(Px(80), Width);
        int label = frames.Length == 0 ? 0 : frames.Max(f => TextRenderer.MeasureText($"第 {f} 帧", DialogLayout.SmallFont).Width);
        int h = Px(60), w = (int)Math.Round(h * aspect);
        if (w > Px(150)) { w = Px(150); h = Math.Max(Px(16), (int)Math.Round(w / aspect)); }
        int slot = Math.Max(w, label);
        int perRow = Math.Max(1, (width + gap) / (slot + gap));
        if ((n + perRow - 1) / perRow > 2)
        {
            perRow = (n + 1) / 2;
            slot = Math.Max(Px(24), (width - gap * (perRow - 1)) / perRow);
            w = Math.Min(w, slot);
            h = Math.Min(h, Math.Max(Px(12), (int)Math.Round(w / aspect)));
            w = Math.Min(w, (int)Math.Round(h * aspect));
        }
        return (w, h, slot, perRow, (n + perRow - 1) / perRow);
    }

    int Caption => TextRenderer.MeasureText("第 0 帧", DialogLayout.SmallFont).Height + Px(2);

    void FitHeight()
    {
        if (fitting) return;
        fitting = true;
        try
        {
            var t = Tiles();
            int h = frames.Length == 0 ? Px(8) : t.Rows * (t.H + Caption + Px(6));
            if (Height != h) Height = h;
        }
        finally { fitting = false; }
    }

    protected override void OnSizeChanged(EventArgs e)
    {
        base.OnSizeChanged(e);
        FitHeight();
    }

    protected override void OnDpiChangedAfterParent(EventArgs e)
    {
        base.OnDpiChangedAfterParent(e);
        FitHeight();
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.Clear(BackColor);
        if (message is not null)
        {
            // TextBoxControl: a long path without spaces is broken too, not cut off at the right
            TextRenderer.DrawText(g, Lang.T(message), Font, ClientRectangle, DialogLayout.Bad,
                                  TextFormatFlags.WordBreak | TextFormatFlags.TextBoxControl | TextFormatFlags.Left | TextFormatFlags.Top | TextFormatFlags.EndEllipsis);
            return;
        }
        var t = Tiles();
        int gap = Px(8), cap = Caption;
        using var dark = new SolidBrush(Color.FromArgb(0x22, 0x26, 0x2E));
        for (int i = 0; i < frames.Length; i++)
        {
            int row = i / t.PerRow, col = i % t.PerRow;
            int left = col * (t.Slot + gap), top = row * (t.H + cap + Px(6));
            var box = new Rectangle(left + (t.Slot - t.W) / 2, top, t.W, t.H);
            g.FillRectangle(dark, box);
            if (images.TryGetValue(i, out var b)) PngData.DrawFitted(g, b, box);
            else TextRenderer.DrawText(g, "…", Font, box, Color.FromArgb(0x9A, 0xA3, 0xB1), TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
            var label = new Rectangle(left, box.Bottom + Px(1), t.Slot, cap);
            TextRenderer.DrawText(g, Lang.T($"第 {frames[i]} 帧"), DialogLayout.SmallFont, label, Theme.Muted, TextFormatFlags.HorizontalCenter | TextFormatFlags.Top);
        }
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            Clear();
            tip?.Dispose();
        }
        base.Dispose(disposing);
    }
}
