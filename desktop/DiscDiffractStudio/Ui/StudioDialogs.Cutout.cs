using System.Diagnostics;
using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Globalization;
using System.IO.Compression;
using System.Runtime.InteropServices;
using System.Text.Json.Nodes;
using DiscDiffractStudio.Engine;
using DiscDiffractStudio.Model;

namespace DiscDiffractStudio.Ui;

public static partial class StudioDialogs
{
    /// <summary>涂抹选人物: the picture shown large, the engine's two models' own choice of the figure marked on it
    /// (cutout.py), corrected by painting with brushes that look only at the picture's colours and edges (see
    /// <see cref="Stroke"/>). `turn`, `flip`: how the picture is turned (the strokes are in pixels of the picture as
    /// shown). `current`: strokes painted before, to go on from ("yes" / "no" are kept as they are). Returns the strokes
    /// and the figure's share of the picture, or null when cancelled.</summary>
    public static async Task<FigureChoice?> PaintFigure(IStudioHost host, JsonNode source, string name, int turn, bool flip, JsonArray? current)
    {
        // the cut-out models are downloaded on first use (not shipped with the program)
        if (!await ModelGate.Ensure(host.Window, Model.ModelFiles.Cutout)) return null;
        using var dlg = new CutoutDialog(host, source, name, turn, flip, current);
        var answer = await DialogServices.Show(dlg, host.Window);
        return answer == DialogResult.OK && dlg.Result is { } strokes ? new FigureChoice(strokes, dlg.Share) : null;
    }
}

/// <summary>The strokes that choose a figure (the engine's JSON: [{"kind", "r", "pts": [[x, y], ...]}], kinds as in
/// <see cref="Stroke"/>) and the share of the picture they select.</summary>
public sealed record FigureChoice(JsonArray Strokes, double Share);

/// <summary>One stroke of the brush, in pixels of the picture. Its kind, as the engine takes it (cutout.Selection.cut):
/// "add" / "remove" (快速选择: from the stroke's middle line, the region of like colours joined to it, up to the
/// picture's strong edges, put in / taken out), "edge" (柔化边缘: under the brush every pixel goes to the side whose
/// colours it is nearer to), "guide" (指导边缘: its line is the boundary, one side figure, the other background),
/// "write" / "erase" (写入 / 删除: figure / background, 100 %); "yes" / "no" (legacy: the models told "this is the
/// figure" / "this is not") are kept and sent back as they are.</summary>
internal sealed class Stroke(string kind, float radius)
{
    public static readonly string[] Kinds = ["yes", "no", "add", "remove", "edge", "guide", "write", "erase"];

    /// <summary>One of <see cref="Kinds"/> (anything else is taken as "yes", as the engine does).</summary>
    public readonly string Kind = Array.IndexOf(Kinds, kind) >= 0 ? kind : "yes";
    public readonly float Radius = radius;
    public readonly List<PointF> Points = [];

    public JsonObject ToJson()
    {
        var pts = new JsonArray();
        foreach (var p in Points) pts.Add(new JsonArray(Math.Round(p.X, 1), Math.Round(p.Y, 1)));
        return new JsonObject { ["kind"] = Kind, ["r"] = Math.Round(Radius, 1), ["pts"] = pts };
    }

    public static Stroke? FromJson(JsonNode? node)
    {
        if (node is not JsonObject o || o["pts"] is not JsonArray pts) return null;
        var s = new Stroke(Reply.S(o["kind"]) ?? "yes", (float)(Reply.D(o["r"]) ?? 12.0));
        foreach (var p in pts)
            if (p is JsonArray xy && xy.Count == 2 && Reply.D(xy[0]) is double x && Reply.D(xy[1]) is double y) s.Points.Add(new PointF((float)x, (float)y));
        return s.Points.Count > 0 ? s : null;
    }
}

/// <summary>The 涂抹选人物 window.</summary>
internal sealed class CutoutDialog : DialogForm
{
    readonly IStudioHost host;
    readonly JsonNode source;
    readonly int turn;
    readonly bool flip;
    readonly JsonArray? initial;
    readonly PaintView view;
    readonly Label status;
    readonly Button undo, clear;
    List<Stroke>? cleared;                              // the strokes 全部重来 took away (until a new stroke is drawn)
    readonly NumericUpDown brushBox;
    readonly RadioButton quick, guide, edge, write, erase;  // 笔: 快速选择 / 指导边缘 / 柔化边缘 / 写入 / 删除 (keys Q G E W D)
    readonly ComboBox showBox;
    readonly PrimaryButton ok;
    /// <summary>What the picture shows, in the order of PaintView.Showing.</summary>
    static readonly string[] ShowNames = ["标出人物", "原图", "只看人物", "只看背景"];
    readonly Stopwatch opened = new();
    string? token;
    int version, maskVersion = -1;                         // the strokes as they are now; the strokes the mask shown was made for
    bool sending, failed;

    public JsonArray? Result { get; private set; }
    public double Share { get; private set; }

    public CutoutDialog(IStudioHost host, JsonNode source, string name, int turn, bool flip, JsonArray? current) : base("涂抹选人物", 980, 800)
    {
        this.host = host;
        this.source = source.DeepClone();
        this.turn = turn;
        this.flip = flip;
        initial = current;
        MaximizeBox = true;
        MinimumSize = new Size(640, 520);

        var table = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, Padding = new Padding(16, 12, 16, 6), BackColor = Theme.Card };
        var title = DialogLayout.Title($"“{name}”：选出人物");
        var rule = DialogLayout.Muted("黄线圈住的是人物，盖着蓝色的是背景。认得不对的地方用笔改："
                                      + "快速选择——按住左键涂加进人物，按住右键涂去掉；它沿颜色相近的地方长，碰到明显的边就停。"
                                      + "指导边缘——沿人物和背景的分界画一道，笔圈里线的一边归人物、另一边归背景，快速选择也过不了这条线。"
                                      + "柔化边缘——沿人物的边涂一道，边按图里真实的分界柔化。"
                                      + "写入、删除——涂到的地方一定是人物、一定不是人物。"
                                      + "Q、G、E、W、D 换笔，Ctrl+Z 撤销上一笔。"
                                      + "Ctrl+滚轮放大缩小，放大后按住中键拖动画面，双击中键或 Ctrl+0 回到整幅；放大后笔跟着变细。", bottom: 4);
        view = new PaintView { Dock = DockStyle.Fill, Margin = new Padding(0, 4, 0, 4) };
        undo = DialogLayout.Button("撤销上一笔", Undo);
        // 全部重来 is one step back too: Ctrl+Z (or 撤销上一笔) right after it brings every stroke back
        clear = DialogLayout.Button("全部重来", () =>
        {
            if (view.Strokes.Count == 0) return;
            cleared = [.. view.Strokes];
            view.Strokes.Clear();
            view.Invalidate();
            Changed();
        });
        brushBox = DialogLayout.Number(3, 200, 0, 2, 22, 64);
        brushBox.Margin = new Padding(2, 8, 4, 4);
        status = new Label { AutoSize = true, ForeColor = Theme.Muted, Margin = new Padding(14, 10, 0, 0) };
        var tools = new FlowLayoutPanel { AutoSize = true, WrapContents = true, Dock = DockStyle.Fill, Margin = Padding.Empty, BackColor = Theme.Card };
        // a word and what it names stay on one line when the bar wraps
        static FlowLayoutPanel Together(params Control[] parts)
        {
            var p = new FlowLayoutPanel { AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, WrapContents = false, Margin = Padding.Empty, BackColor = Theme.Card };
            p.Controls.AddRange(parts);
            return p;
        }
        // 笔: the brushes (one group of radio buttons)
        var penWord = DialogLayout.Between("笔");
        penWord.Margin = new Padding(12, 11, 4, 0);
        quick = new RadioButton { Text = "快速选择", AutoSize = true, Checked = true, Margin = new Padding(2, 9, 8, 0) };
        guide = new RadioButton { Text = "指导边缘", AutoSize = true, Margin = new Padding(0, 9, 8, 0) };
        edge = new RadioButton { Text = "柔化边缘", AutoSize = true, Margin = new Padding(0, 9, 8, 0) };
        write = new RadioButton { Text = Lang.English ? "Write" : "写入", AutoSize = true, Margin = new Padding(0, 9, 8, 0) };
        erase = new RadioButton { Text = Lang.English ? "Erase" : "删除", AutoSize = true, Margin = new Padding(0, 9, 2, 0) };
        var brushWord = DialogLayout.Between("画笔粗细");
        brushWord.Margin = new Padding(12, 11, 2, 0);
        var showWord = DialogLayout.Between("显示");
        showWord.Margin = new Padding(12, 11, 2, 0);
        showBox = DialogLayout.Choice(118, ShowNames);
        showBox.Margin = new Padding(2, 8, 4, 4);
        showBox.SelectedIndex = 0;
        showBox.SelectedIndexChanged += (_, _) => view.Mode = (PaintView.Showing)Math.Max(0, showBox.SelectedIndex);
        tools.Controls.AddRange([undo, clear, Together(penWord, quick, guide, edge, write, erase), Together(brushWord, brushBox), Together(showWord, showBox), status]);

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
        foreach (var c in new Control[] { title, rule, view, tools }) table.Controls.Add(c);

        var cancel = DialogLayout.Button("取消", Close);
        cancel.DialogResult = DialogResult.Cancel;
        ok = DialogLayout.Primary("用这个人物");
        ok.Click += (_, _) => Accept();
        Controls.Add(table);
        Controls.Add(DialogLayout.ButtonBar([], [cancel, ok]));
        CancelButton = cancel;

        view.Changed += Changed;
        foreach (var (radio, pen) in new[] { (quick, PaintView.Tool.QuickSelect), (guide, PaintView.Tool.Guide), (edge, PaintView.Tool.Edge),
                                             (write, PaintView.Tool.Write), (erase, PaintView.Tool.Erase) })
            radio.CheckedChanged += (_, _) => { if (radio.Checked) view.Pen = pen; };
        brushBox.ValueChanged += (_, _) => { view.BrushRadius = (float)brushBox.Value; view.Invalidate(); };
        view.BrushRadius = (float)brushBox.Value;
        FormClosed += (_, _) => { token = null; version++; view.DisposePictures(); };
        ShowState();
        CompleteLayout();
        Shown += (_, _) => _ = Open();
    }

    // ---- for driving the window from code -----------------------------------------------------------------------
    internal PaintView View => view;
    internal bool PictureLoaded => token is not null;
    /// <summary>The cut-out shown is the one for the strokes as they are now.</summary>
    internal bool Current => token is not null && maskVersion == version && !failed;
    internal int StrokeCount => view.Strokes.Count;
    internal string StatusText => status.Text;
    internal bool CanAccept => ok.Enabled;
    internal Button UndoButton => undo;
    internal Button ClearButton => clear;
    internal NumericUpDown BrushBox => brushBox;
    internal RadioButton QuickRadio => quick;
    internal RadioButton EdgeRadio => edge;
    internal RadioButton GuideRadio => guide;
    internal RadioButton WriteRadio => write;
    internal RadioButton EraseRadio => erase;
    internal ComboBox ShowBox => showBox;
    internal void AcceptNow() => Accept();
    /// <summary>The strokes (JSON) of the last request to the engine.</summary>
    internal string? LastSent { get; private set; }
    /// <summary>Milliseconds from asking the engine to the new cut-out being on the screen, one entry per answer.</summary>
    internal readonly List<double> AnswerMs = [];
    internal string? Device { get; private set; }
    internal double? LookSeconds { get; private set; }
    internal double FirstShownMs { get; private set; } = -1;

    // ---- the picture ---------------------------------------------------------------------------------------------
    async Task Open()
    {
        opened.Start();
        try
        {
            var answer = await host.Engine.CallAsync("cutout_open", new JsonObject
            {
                ["source"] = source.DeepClone(), ["turn"] = turn, ["flip_vertical"] = flip,
            }) as JsonObject;
            if (IsDisposed || answer is null) return;
            var picture = await Task.Run(() => PngData.Decode(answer["jpg"]));
            if (IsDisposed || picture is null) { picture?.Dispose(); return; }
            view.SetPicture(picture);
            // the brush starts at about a fortieth of the picture's longer side
            brushBox.Value = Math.Clamp((decimal)Math.Round(Math.Max(picture.Width, picture.Height) / 45.0), brushBox.Minimum, brushBox.Maximum);
            if (initial is not null)
                foreach (var s in initial.Select(Stroke.FromJson).OfType<Stroke>()) view.Strokes.Add(s);
            token = Reply.S(answer["token"]);
            view.Invalidate();
            Changed();
        }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException)
        {
            if (IsDisposed) return;
            failed = true;
            view.Message = "这幅图打不开：" + e.Message;
            ShowState();
        }
    }

    // ---- strokes -> the figure --------------------------------------------------------------------------------------
    void Changed()
    {
        version++;
        ShowState();
        Pump();
    }

    JsonArray StrokesJson()
    {
        var a = new JsonArray();
        foreach (var s in view.AllStrokes) a.Add(s.ToJson());
        return a;
    }

    /// <summary>One request at a time: the strokes as they are when the last answer has come (so that the picture
    /// follows the brush as fast as the engine answers, never further behind than one answer). While the engine's
    /// models still look at the picture it says "not ready" at once and is asked again a moment later.</summary>
    async void Pump()
    {
        if (sending || token is null) return;
        sending = true;
        try
        {
            while (!IsDisposed && token is string t)
            {
                int v = version;
                var watch = Stopwatch.StartNew();
                var strokes = StrokesJson();
                LastSent = strokes.ToJsonString();
                var answer = await host.Engine.AskAsync("cutout_cut", new JsonObject { ["token"] = t, ["strokes"] = strokes }, "cutout:" + t);
                if (IsDisposed || token is null) return;
                if (answer.Stale || answer.Result is not JsonObject r) continue;
                if (!Reply.B(r["ready"]))
                {
                    ShowState(waiting: true);
                    await Task.Delay(150);
                    continue;
                }
                int w = (int)(Reply.L(r["w"]) ?? 0), h = (int)(Reply.L(r["h"]) ?? 0);
                string? z = Reply.S(r["mask_z"]);
                byte[]? mask = z is null ? null : await Task.Run(() => Unzip(z, w * h));
                if (IsDisposed || token is null) return;
                if (mask is not null && view.SetMask(mask, w, h))
                {
                    maskVersion = v;
                    Share = Reply.D(r["share"]) ?? 0;
                    Device = Reply.S(r["device"]) ?? Device;
                    LookSeconds = Reply.D(r["look_s"]) ?? LookSeconds;
                    view.Update();
                    AnswerMs.Add(watch.Elapsed.TotalMilliseconds);
                    if (FirstShownMs < 0) FirstShownMs = opened.Elapsed.TotalMilliseconds;
                }
                failed = false;
                ShowState();
                if (v == version) break;
            }
        }
        catch (EngineSuperseded) { }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException)
        {
            if (IsDisposed) return;
            failed = true;
            status.ForeColor = DialogLayout.Bad;
            status.Text = e.Message;
            ok.Enabled = false;
        }
        finally { sending = false; }
    }

    static byte[]? Unzip(string b64, int count)
    {
        try
        {
            using var ms = new MemoryStream(Convert.FromBase64String(b64));
            using var zs = new ZLibStream(ms, CompressionMode.Decompress);
            var data = new byte[count];
            zs.ReadExactly(data);
            return data;
        }
        catch (Exception e) when (e is FormatException or InvalidDataException or EndOfStreamException) { return null; }
    }

    void ShowState(bool waiting = false)
    {
        bool any = view.Strokes.Count > 0 || view.Drawing;
        if (view.Strokes.Count > 0) cleared = null;                 // painted again: 全部重来 is no longer the last step
        clear.Enabled = view.Strokes.Count > 0;
        undo.Enabled = view.Strokes.Count > 0 || cleared is not null;
        ok.Enabled = Current && Share > 0.002 && !view.Drawing;
        if (failed) return;
        status.ForeColor = Theme.Muted;
        string percent = (Share * 100).ToString("0", CultureInfo.InvariantCulture);
        if (token is null) status.Text = "";
        // the two models look at a picture once: a fraction of a second with CUDA, some ten seconds without it or the
        // first time after the program started. Painting goes on meanwhile; the marking follows when they have looked.
        else if (waiting) status.Text = opened.ElapsedMilliseconds > 1200 ? "模型正在看这幅图，十几秒后标出人物；可以先涂。" : status.Text;
        else if (!Current) { }
        // before any stroke: what the models take for the figure on their own
        else if (!any) status.Text = Share > 0.002 ? $"这是模型自己认的人物，占画面的 {percent}%。对就点“用这个人物”，不对就涂。" : "模型没有认出人物：按住左键在人物身上涂一笔。";
        else status.Text = Share > 0.002 ? $"人物占画面的 {percent}%。" : "没有认出人物：按住左键在人物身上再涂一笔。";
    }

    void Undo()
    {
        if (view.Drawing) return;
        if (view.Strokes.Count > 0) view.Strokes.RemoveAt(view.Strokes.Count - 1);
        else if (cleared is not null) { view.Strokes.AddRange(cleared); cleared = null; }
        else return;
        view.Invalidate();
        Changed();
    }

    void Accept()
    {
        ShowState();
        if (!ok.Enabled) return;
        Result = new JsonArray(view.Strokes.Select(s => (JsonNode?)s.ToJson()).ToArray());
        DialogResult = DialogResult.OK;
        Close();
    }

    protected override bool ProcessCmdKey(ref Message msg, Keys keyData)
    {
        if (keyData == (Keys.Control | Keys.Z)) { Undo(); return true; }
        if (keyData is (Keys.Control | Keys.D0) or (Keys.Control | Keys.NumPad0)) { view.ZoomToFit(); return true; }
        // Q G E W D: 快速选择 / 指导边缘 / 柔化边缘 / 写入 / 删除 (not while a number is typed into 画笔粗细)
        var byKey = keyData switch { Keys.Q => quick, Keys.G => guide, Keys.E => edge, Keys.W => write, Keys.D => erase, _ => null };
        if (byKey is not null && !brushBox.ContainsFocus)
        {
            byKey.Checked = true;
            return true;
        }
        return base.ProcessCmdKey(ref msg, keyData);
    }
}

/// <summary>The picture being painted on, the figure marked on it (a blue veil over everything else and a bright
/// line round the figure: plain on a dark, a pale and a bright picture alike); the strokes over it; a ring that
/// shows the brush. 快速选择: the left button paints "add", the right button "remove".</summary>
internal sealed class PaintView : Control
{
    /// <summary>What the picture shows: the figure marked; the picture as it is; the figure alone; the rest alone.</summary>
    public enum Showing { Marked, Original, Figure, Background }

    /// <summary>The brush the buttons paint with.</summary>
    public enum Tool { QuickSelect, Edge, Guide, Write, Erase }

    Bitmap? picture, shown;
    int[]? pixels, composed;
    byte[]? mask, mark;
    Stroke? drawing;
    MouseButtons drawingButton;                            // the button the stroke being painted is held with
    Point? mouse;
    Showing mode;
    int lineWidth = 1;                                     // of the line round the figure, in pixels of the picture
    // Ctrl+wheel: the picture larger than the window (1 = the whole picture fits); the middle button held moves it
    float zoom = 1f;
    PointF origin;                                         // the picture's top left on the control while zoomed in
    Point? panFrom;                                        // the middle button went down here (origin then: panOrigin)
    PointF panOrigin;
    int wheelKeys;                                         // MK_CONTROL / MK_SHIFT of the wheel message being handled
    const int MkShift = 0x0004, MkControl = 0x0008;

    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public Showing Mode
    {
        get => mode;
        set { if (mode != value) { mode = value; Compose(); Invalidate(); } }
    }

    public readonly List<Stroke> Strokes = [];
    /// <summary>The brush's radius in pixels of the picture while the whole picture is shown; zoomed in, the ring
    /// keeps its size on the screen, so the brush is that much finer on the picture.</summary>
    public float BrushRadius = 22f;
    public Tool Pen = Tool.QuickSelect;
    public string Message = "";
    /// <summary>The strokes changed (a point more while the button is held, a stroke finished).</summary>
    public event Action? Changed;

    public PaintView()
    {
        SetStyle(ControlStyles.OptimizedDoubleBuffer | ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.ResizeRedraw
                 | ControlStyles.Selectable, true);
        BackColor = Color.FromArgb(0x24, 0x28, 0x30);
        Cursor = Cursors.Cross;
    }

    public bool Drawing => drawing is not null;
    public IEnumerable<Stroke> AllStrokes => drawing is null ? Strokes : Strokes.Append(drawing);
    public Size PictureSize => picture?.Size ?? Size.Empty;
    /// <summary>How much larger than the whole picture it is shown (1: all of it fits).</summary>
    public float Zoom => zoom;
    /// <summary>The radius a stroke painted now gets, in pixels of the picture.</summary>
    public float StrokeRadius => Math.Max(MinStrokeRadius, BrushRadius / zoom);
    /// <summary>The finest brush on the picture (the engine takes strokes from half a pixel up).</summary>
    internal const float MinStrokeRadius = 0.5f;

    float FitScale => picture is null || Width < 2 || Height < 2 ? 0f : Math.Min((float)Width / picture.Width, (float)Height / picture.Height);
    /// <summary>16 times, or more for a large picture: as far as six pixels of the screen to one of the picture.</summary>
    public float MaxZoom => FitScale > 0 ? Math.Max(16f, 6f / FitScale) : 16f;

    /// <summary>Where the picture is drawn: as large as fits, in the middle; zoomed in, larger, where it was moved.</summary>
    public RectangleF PictureRect
    {
        get
        {
            if (picture is null || Width < 2 || Height < 2) return RectangleF.Empty;
            float k = FitScale * zoom;
            float w = picture.Width * k, h = picture.Height * k;
            if (zoom <= 1f) return new RectangleF((Width - w) / 2f, (Height - h) / 2f, w, h);
            var o = Clamped(origin, w, h);
            return new RectangleF(o.X, o.Y, w, h);
        }
    }

    /// <summary>A top left for a picture w x h on the screen: it covers the window where it is larger, stays inside
    /// it where it is smaller (so that the point under the mouse stays put while it grows).</summary>
    PointF Clamped(PointF o, float w, float h) =>
        new(w <= Width ? Math.Clamp(o.X, 0f, Width - w) : Math.Clamp(o.X, Width - w, 0f),
            h <= Height ? Math.Clamp(o.Y, 0f, Height - h) : Math.Clamp(o.Y, Height - h, 0f));

    /// <summary>Shows the picture `to` times as large as when it all fits (1 to MaxZoom), the point under `at` staying
    /// where it is.</summary>
    public void ZoomAt(float to, Point at)
    {
        var box = PictureRect;
        if (picture is null || box.Width <= 0) return;
        to = Math.Clamp(to, 1f, MaxZoom);
        float px = (at.X - box.Left) / box.Width * picture.Width, py = (at.Y - box.Top) / box.Height * picture.Height;
        zoom = to;
        float k = FitScale * zoom;
        origin = Clamped(new PointF(at.X - px * k, at.Y - py * k), picture.Width * k, picture.Height * k);
        AfterView();
    }

    /// <summary>Back to the whole picture.</summary>
    public void ZoomToFit()
    {
        if (zoom == 1f) return;
        zoom = 1f;
        AfterView();
    }

    void PanBy(float dx, float dy)
    {
        if (zoom <= 1f) return;
        var box = PictureRect;
        origin = Clamped(new PointF(box.Left + dx, box.Top + dy), box.Width, box.Height);
        Invalidate();
    }

    void AfterView()
    {
        if (mode == Showing.Marked && mask is not null && WantedLineWidth() != lineWidth) Compose();
        Invalidate();
    }

    public PointF ToPicture(Point p)
    {
        var box = PictureRect;
        if (box.Width <= 0 || picture is null) return PointF.Empty;
        float k = picture.Width / box.Width;
        return new PointF(Math.Clamp((p.X - box.Left) * k, 0, picture.Width - 1), Math.Clamp((p.Y - box.Top) * k, 0, picture.Height - 1));
    }

    public Point ToControl(PointF p)
    {
        var box = PictureRect;
        float k = picture is null ? 1 : box.Width / picture.Width;
        return new Point((int)Math.Round(box.Left + p.X * k), (int)Math.Round(box.Top + p.Y * k));
    }

    /// <summary>The mask at a pixel of the picture (255: figure), 0 when there is none yet.</summary>
    public byte MaskAt(int x, int y) => mask is not null && picture is not null && x >= 0 && y >= 0 && x < picture.Width && y < picture.Height ? mask[y * picture.Width + x] : (byte)0;
    public bool HasMask => mask is not null;
    /// <summary>A copy of the mask shown now (rows top to bottom), for the tests.</summary>
    internal byte[]? MaskCopy() => mask is null ? null : (byte[])mask.Clone();

    public void SetPicture(Bitmap b)
    {
        DisposePictures();
        picture = b.PixelFormat == PixelFormat.Format32bppArgb ? b : Converted(b);
        int n = picture.Width * picture.Height;
        pixels = new int[n];
        composed = new int[n];
        var data = picture.LockBits(new Rectangle(Point.Empty, picture.Size), ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
        Marshal.Copy(data.Scan0, pixels, 0, n);
        picture.UnlockBits(data);
        shown = new Bitmap(picture.Width, picture.Height, PixelFormat.Format32bppRgb);
        mask = null;
        zoom = 1f;
        Compose();
        Invalidate();
    }

    static Bitmap Converted(Bitmap b)
    {
        var c = new Bitmap(b.Width, b.Height, PixelFormat.Format32bppArgb);
        using (var g = Graphics.FromImage(c)) g.DrawImage(b, new Rectangle(Point.Empty, b.Size));
        b.Dispose();
        return c;
    }

    /// <summary>A new cut-out from the engine (one byte a pixel). False when it is not this picture's size.</summary>
    public bool SetMask(byte[] m, int w, int h)
    {
        if (picture is null || w != picture.Width || h != picture.Height || m.Length != w * h) return false;
        mask = m;
        Compose();
        Invalidate();
        return true;
    }

    // the veil over what is not figure: the picture's grey mixed with this blue (the strokes are green, red and orange)
    const int VeilR = 58, VeilG = 96, VeilB = 235, VeilShare = 158;            // share of 256: 0.62
    const int LineColour = unchecked((int)0xFFFFE828), RimColour = unchecked((int)0xFF000000);
    internal const int Solid = 250;                                            // the mask from here up: surely figure

    /// <summary>The width the line round the figure needs so that it is about two pixels on the screen.</summary>
    int WantedLineWidth()
    {
        var box = PictureRect;
        if (picture is null || box.Width <= 0) return 1;
        return Math.Clamp((int)Math.Ceiling(1.1 * picture.Width / box.Width), 1, 6);
    }

    protected override void OnResize(EventArgs e)
    {
        base.OnResize(e);
        if (mode == Showing.Marked && mask is not null && WantedLineWidth() != lineWidth) Compose();
    }

    /// <summary>The picture as it is shown (see Showing). Marked: the figure in its own colours, a blue veil over
    /// everything else, a bright line with a dark rim where the two meet.</summary>
    void Compose()
    {
        if (pixels is null || composed is null || shown is null || picture is null) return;
        int n = pixels.Length, w = picture.Width, h = picture.Height;
        var m = mask;
        if (m is null || mode == Showing.Original) Array.Copy(pixels, composed, n);
        else if (mode == Showing.Marked)
        {
            for (int i = 0; i < n; i++)
            {
                int p = pixels[i], a = m[i];
                if (a >= Solid) { composed[i] = p; continue; }              // the cut-out is 254 where it is sure
                int r = (p >> 16) & 255, g = (p >> 8) & 255, b = p & 255;
                int grey = (r * 77 + g * 150 + b * 29) >> 8;
                int dr = (grey * (256 - VeilShare) + VeilR * VeilShare) >> 8, dg = (grey * (256 - VeilShare) + VeilG * VeilShare) >> 8,
                    db = (grey * (256 - VeilShare) + VeilB * VeilShare) >> 8;
                if (a != 0)
                {
                    dr = (r * a + dr * (255 - a) + 127) / 255;
                    dg = (g * a + dg * (255 - a) + 127) / 255;
                    db = (b * a + db * (255 - a) + 127) / 255;
                }
                composed[i] = unchecked((int)0xFF000000) | (dr << 16) | (dg << 8) | db;
            }
            // the line: every figure pixel with a neighbour that is not figure, stamped lineWidth wide, a rim round it
            lineWidth = WantedLineWidth();
            int t = lineWidth / 2, rim = t + 1;
            if (mark is null || mark.Length != n) mark = new byte[n];
            else Array.Clear(mark);
            var k = mark;
            for (int y = 0; y < h; y++)
            {
                int row = y * w;
                for (int x = 0; x < w; x++)
                {
                    int i = row + x;
                    if (m[i] < 128) continue;
                    if (!(x > 0 && m[i - 1] < 128 || x < w - 1 && m[i + 1] < 128 || y > 0 && m[i - w] < 128 || y < h - 1 && m[i + w] < 128)) continue;
                    int y0 = Math.Max(0, y - rim), y1 = Math.Min(h - 1, y + rim), x0 = Math.Max(0, x - rim), x1 = Math.Min(w - 1, x + rim);
                    for (int yy = y0; yy <= y1; yy++)
                    {
                        bool inner = Math.Abs(yy - y) <= t;
                        int at = yy * w;
                        for (int xx = x0; xx <= x1; xx++)
                        {
                            byte v = inner && Math.Abs(xx - x) <= t ? (byte)2 : (byte)1;
                            if (k[at + xx] < v) k[at + xx] = v;
                        }
                    }
                }
            }
            for (int i = 0; i < n; i++)
                if (k[i] != 0) composed[i] = k[i] == 2 ? LineColour : RimColour;
        }
        else
        {
            // one of the two layers alone, over a chequered ground where the other was
            bool figure = mode == Showing.Figure;
            for (int y = 0; y < h; y++)
            {
                int row = y * w;
                for (int x = 0; x < w; x++)
                {
                    int i = row + x, p = pixels[i], a = figure ? m[i] : 255 - m[i];
                    if (a >= Solid) { composed[i] = p; continue; }
                    int c = ((x >> 4) + (y >> 4) & 1) == 0 ? 112 : 144;
                    if (a <= 255 - Solid) { composed[i] = unchecked((int)0xFF000000) | (c << 16) | (c << 8) | c; continue; }
                    int r = (((p >> 16) & 255) * a + c * (255 - a) + 127) / 255, g = (((p >> 8) & 255) * a + c * (255 - a) + 127) / 255,
                        b = ((p & 255) * a + c * (255 - a) + 127) / 255;
                    composed[i] = unchecked((int)0xFF000000) | (r << 16) | (g << 8) | b;
                }
            }
        }
        var data = shown.LockBits(new Rectangle(Point.Empty, shown.Size), ImageLockMode.WriteOnly, PixelFormat.Format32bppRgb);
        Marshal.Copy(composed, 0, data.Scan0, n);
        shown.UnlockBits(data);
    }

    /// <summary>A pixel of the picture as it is shown now (0xRRGGBB), for the tests.</summary>
    internal int ShownAt(int x, int y) => composed is not null && picture is not null && x >= 0 && y >= 0 && x < picture.Width && y < picture.Height
        ? composed[y * picture.Width + x] & 0xFFFFFF : -1;
    internal int PixelAt(int x, int y) => pixels is not null && picture is not null && x >= 0 && y >= 0 && x < picture.Width && y < picture.Height
        ? pixels[y * picture.Width + x] & 0xFFFFFF : -1;

    public void DisposePictures()
    {
        picture?.Dispose();
        shown?.Dispose();
        picture = shown = null;
        pixels = composed = null;
        mask = mark = null;
    }

    // ---- the mouse ---------------------------------------------------------------------------------------------------
    protected override void OnMouseDown(MouseEventArgs e)
    {
        base.OnMouseDown(e);
        if (CanFocus && !Focused) Focus();                 // so that the wheel messages come here
        if (e.Button == MouseButtons.Middle && drawing is null)
        {
            if (zoom > 1f)
            {
                panFrom = e.Location;
                panOrigin = PictureRect.Location;
                Capture = true;
                Cursor = Cursors.SizeAll;
            }
            return;
        }
        if (picture is null || drawing is not null || panFrom is not null || e.Button is not (MouseButtons.Left or MouseButtons.Right)) return;
        if (!RectangleF.Inflate(PictureRect, 2, 2).Contains(e.Location)) return;
        string kind = Pen switch
        {
            Tool.Edge => "edge", Tool.Guide => "guide", Tool.Write => "write", Tool.Erase => "erase",
            _ => e.Button == MouseButtons.Left ? "add" : "remove",
        };
        drawing = new Stroke(kind, StrokeRadius);
        drawingButton = e.Button;
        drawing.Points.Add(ToPicture(e.Location));
        Capture = true;
        mouse = e.Location;
        Invalidate();
        Changed?.Invoke();
    }

    protected override void OnMouseDoubleClick(MouseEventArgs e)
    {
        base.OnMouseDoubleClick(e);
        if (e.Button == MouseButtons.Middle && drawing is null) ZoomToFit();
    }

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == 0x020A || m.Msg == 0x020E)            // WM_MOUSEWHEEL, WM_MOUSEHWHEEL: the keys held, from the message
            wheelKeys = (int)((long)m.WParam & 0xFFFF);
        base.WndProc(ref m);
    }

    /// <summary>Ctrl+wheel: larger or smaller about the mouse. Zoomed in, the wheel alone moves the picture up and
    /// down, with Shift left and right.</summary>
    protected override void OnMouseWheel(MouseEventArgs e)
    {
        base.OnMouseWheel(e);
        if (e is HandledMouseEventArgs h) h.Handled = true;
        if (picture is null || e.Delta == 0) return;
        float notches = e.Delta / 120f;
        if ((wheelKeys & MkControl) != 0) ZoomAt(zoom * MathF.Pow(1.25f, notches), e.Location);
        else if ((wheelKeys & MkShift) != 0) PanBy(notches * Width / 8f, 0);
        else PanBy(0, notches * Height / 8f);
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        base.OnMouseMove(e);
        mouse = e.Location;
        if (panFrom is Point from)
        {
            var box = PictureRect;
            origin = Clamped(new PointF(panOrigin.X + e.X - from.X, panOrigin.Y + e.Y - from.Y), box.Width, box.Height);
            Invalidate();
            return;
        }
        if (drawing is not null)
        {
            var p = ToPicture(e.Location);
            var last = drawing.Points[^1];
            float step = Math.Max(1.5f, drawing.Radius / 6f);
            if ((p.X - last.X) * (p.X - last.X) + (p.Y - last.Y) * (p.Y - last.Y) >= step * step)
            {
                drawing.Points.Add(p);
                Changed?.Invoke();
            }
        }
        Invalidate();
    }

    protected override void OnMouseUp(MouseEventArgs e)
    {
        base.OnMouseUp(e);
        if (panFrom is not null && e.Button == MouseButtons.Middle)
        {
            panFrom = null;
            Capture = false;
            Cursor = Cursors.Cross;
            return;
        }
        if (drawing is null || e.Button != drawingButton) return;
        var p = ToPicture(e.Location);
        if (p != drawing.Points[^1]) drawing.Points.Add(p);
        Strokes.Add(drawing);
        drawing = null;
        Capture = false;
        Invalidate();
        Changed?.Invoke();
    }

    protected override void OnMouseLeave(EventArgs e)
    {
        base.OnMouseLeave(e);
        mouse = null;
        Invalidate();
    }

    // ---- drawing -----------------------------------------------------------------------------------------------------
    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.Clear(BackColor);
        if (shown is null || picture is null)
        {
            if (Message.Length > 0)
                TextRenderer.DrawText(g, Lang.T(Message), Font, ClientRectangle, Color.FromArgb(0xD8, 0xDC, 0xE4),
                                      TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.WordBreak);
            return;
        }
        var box = PictureRect;
        float k = box.Width / picture.Width;
        // only the part on the screen is drawn (zoomed in, the picture is many times the window); pixels as squares
        // once they are larger than two of the screen's
        g.InterpolationMode = k > 2f ? InterpolationMode.NearestNeighbor : InterpolationMode.Bilinear;
        g.PixelOffsetMode = PixelOffsetMode.Half;
        var seen = RectangleF.Intersect(box, ClientRectangle);
        if (seen.Width > 0 && seen.Height > 0)
            g.DrawImage(shown, seen, new RectangleF((seen.Left - box.Left) / k, (seen.Top - box.Top) / k, seen.Width / k, seen.Height / k), GraphicsUnit.Pixel);
        g.SmoothingMode = SmoothingMode.AntiAlias;
        foreach (var s in AllStrokes) DrawStroke(g, s, box, k, band: mode == Showing.Marked);
        if (zoom > 1f)
        {
            string words = Lang.T($"放大 {zoom.ToString("0.0", CultureInfo.InvariantCulture)} 倍");
            var size = TextRenderer.MeasureText(g, words, Font);
            using var back = new SolidBrush(Color.FromArgb(170, 0, 0, 0));
            g.FillRectangle(back, 6, 6, size.Width + 8, size.Height + 4);
            TextRenderer.DrawText(g, words, Font, new Point(10, 8), Color.White);
        }
        if (mouse is Point at && box.Contains(at) && panFrom is null)
        {
            float r = Math.Max(2f, StrokeRadius * k);
            using var dark = new Pen(Color.FromArgb(200, 0, 0, 0), 3f);
            using var light = new Pen(Color.FromArgb(240, 255, 255, 255), 1.4f);
            g.DrawEllipse(dark, at.X - r, at.Y - r, 2 * r, 2 * r);
            g.DrawEllipse(light, at.X - r, at.Y - r, 2 * r, 2 * r);
        }
    }

    /// <summary>The colour a stroke is drawn in: green puts in (add, and the legacy yes), red takes out (remove, no),
    /// orange is 柔化边缘, magenta 指导边缘, cyan 写入, white 删除.</summary>
    internal static Color ColourOf(string kind) => kind switch
    {
        "no" or "remove" => Color.FromArgb(240, 70, 60),
        "edge" => Color.FromArgb(255, 159, 28),
        "guide" => Color.FromArgb(235, 60, 235),
        "write" => Color.FromArgb(0, 220, 255),
        "erase" => Color.FromArgb(250, 250, 250),
        _ => Color.FromArgb(60, 220, 110),
    };

    /// <summary>band: the brush's width as a faint band (left out where a layer is looked at alone).</summary>
    static void DrawStroke(Graphics g, Stroke s, RectangleF box, float k, bool band)
    {
        var colour = ColourOf(s.Kind);
        var pts = s.Points.Select(p => new PointF(box.Left + p.X * k, box.Top + p.Y * k)).ToArray();
        float width = Math.Max(2f, 2f * s.Radius * k);
        if (pts.Length == 1)
        {
            if (band)
            {
                using var fill = new SolidBrush(Color.FromArgb(70, colour));
                g.FillEllipse(fill, pts[0].X - width / 2, pts[0].Y - width / 2, width, width);
            }
            using var dot = new SolidBrush(Color.FromArgb(230, colour));
            g.FillEllipse(dot, pts[0].X - 2, pts[0].Y - 2, 4, 4);
            return;
        }
        if (band)
        {
            using var wide = new Pen(Color.FromArgb(70, colour), width) { StartCap = LineCap.Round, EndCap = LineCap.Round, LineJoin = LineJoin.Round };
            g.DrawLines(wide, pts);
        }
        using var line = new Pen(Color.FromArgb(230, colour), 1.6f) { StartCap = LineCap.Round, EndCap = LineCap.Round, LineJoin = LineJoin.Round };
        g.DrawLines(line, pts);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) DisposePictures();
        base.Dispose(disposing);
    }
}
