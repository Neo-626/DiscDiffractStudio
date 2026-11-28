// 选画法: how a 3D model object is written on the disc — 二值全息 (the model's points at their own depths) or 光栅拼接
// (every view a picture of its own on the cells) — and how it is drawn, the same choice for both: the model's light
// as it is (光照原样) or outlines and flat tones (描边平涂), with the tone and the line width chosen by looking at the
// pictures the engine draws of the middle view for the object's size and crop (the engine's command model_drawings).
//
//   Task<DrawingPick?> StudioDialogs.PickDrawing(IStudioHost host, int index, string name, ModelDrawing? current, string write)
//
// index: the model object in the host's project; current: its drawing now (null: 光照原样); write: ModelWrite.Of it.
// Returns null when the window was cancelled or nothing was changed; else the choice. The caller makes the change
// (update_object {"model": {"drawing": ..., "write": ...}}), as it does for 调整弧线….
using System.Drawing.Imaging;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Text.Json.Nodes;
using DiscDiffractStudio.Engine;
using DiscDiffractStudio.Model;

namespace DiscDiffractStudio.Ui;

public static partial class StudioDialogs
{
    /// <summary>选画法 (see the top of this file).</summary>
    public static async Task<DrawingPick?> PickDrawing(IStudioHost host, int index, string name, ModelDrawing? current, string write)
    {
        using var dlg = new DrawingDialog(host, index, name, current, write);
        var answer = await DialogServices.Show(dlg, host.Window);
        return answer == DialogResult.OK && dlg.Changed ? new DrawingPick(dlg.Chosen, dlg.ChosenWrite) : null;
    }
}

/// <summary>What 选画法 hands back when the choice changed: the drawing (null: 光照原样) and the way of writing.</summary>
public sealed record DrawingPick(ModelDrawing? Drawing, string Write);

/// <summary>How a 3D model object is written (its "model"."write", model3d/views.py mosaic): 二值全息 or 光栅拼接.
/// Without the key a drawing means 光栅拼接 and none 二值全息.</summary>
public static class ModelWrite
{
    public const string Hologram = "hologram", Mosaic = "mosaic";

    public static string Of(JsonObject? obj)
    {
        var m = obj?["model"] as JsonObject;
        var s = (obj?["source"] as JsonObject)?["model"] as JsonObject;
        string? w = Reply.S(m?["write"]) ?? Reply.S(s?["write"]);
        if (w is Hologram or Mosaic) return w;
        return ModelDrawing.Of(obj) is null ? Hologram : Mosaic;
    }

    public static string Words(string write) => write == Mosaic ? "光栅拼接" : "二值全息";
}

/// <summary>A 3D model object's drawing (its "model"."drawing": outlines and flat tones, model3d/toon.py). No drawing
/// (null wherever one is expected) is the model's light as it is (光照原样).</summary>
public sealed record ModelDrawing(string Tone, string Line)
{
    public const string Grey3 = "grey3", Texture2 = "texture2", Medium = "medium", Bold = "bold";
    // white / grey / black tones; 0.40 mm lines
    public const string Flat3 = "flat3", Thick = "thick";

    /// <summary>What a newly placed model gets (the engine's toon.DEFAULT).</summary>
    public static readonly ModelDrawing Default = new(Texture2, Medium);

    public static ModelDrawing? FromJson(JsonNode? node) =>
        node is JsonObject o && Reply.S(o["tone"]) is Grey3 or Texture2 or Flat3 && Reply.S(o["line"]) is Medium or Bold or Thick
            ? new ModelDrawing(Reply.S(o["tone"])!, Reply.S(o["line"])!) : null;

    public JsonObject ToJson() => new() { ["tone"] = Tone, ["line"] = Line };

    /// <summary>The drawing of an object of the project (its "model", else what it was made with), or null.</summary>
    public static ModelDrawing? Of(JsonObject? obj) =>
        FromJson((obj?["model"] as JsonObject)?["drawing"]) ?? FromJson(((obj?["source"] as JsonObject)?["model"] as JsonObject)?["drawing"]);

    /// <summary>A way of writing and a drawing in words, as the property panel says them.</summary>
    public static string Words(string write, ModelDrawing? d) =>
        $"{ModelWrite.Words(write)}：" + (d is null ? "光照原样" : $"{ToneWords(d.Tone)}，{LineWords(d.Line)}");

    public static string ToneWords(string tone) => tone switch { Grey3 => "三档灰", Flat3 => "白灰黑三档", _ => "贴图原色两档明暗" };
    public static string LineWords(string line) => line switch { Bold => "粗线", Thick => "特粗线", _ => "中等线" };
}

/// <summary>The 选画法 window.</summary>
internal sealed class DrawingDialog : DialogForm
{
    static int CaptionWidth => Lang.English ? 96 : 52;

    readonly IStudioHost host;
    readonly int index;
    readonly ModelDrawing? current;
    readonly string currentWrite;
    readonly RadioButton holoRadio, mosaicRadio, realRadio, toonRadio, greyRadio, textureRadio, flatRadio, mediumRadio, boldRadio, thickRadio;
    readonly Label toneWord, lineWord, status, zoomCaption, writeNote;
    readonly DrawingPictures pictures = new();
    readonly DrawingOverview overview;
    readonly DrawingMagnifier magnifier;
    readonly PrimaryButton ok;
    bool filling, touched;                               // touched: 灰档 or 线粗 clicked (the engine's default no longer replaces them)

    /// <summary>What was chosen when the window closed with 确定 (null: 光照原样), and the way of writing.</summary>
    public ModelDrawing? Chosen { get; private set; }
    public string ChosenWrite { get; private set; }
    public bool Changed => Chosen != current || ChosenWrite != currentWrite;

    // what each way of writing gives (the lines of a hologram fade with depth)
    const string HoloNote = "二值全息：模型的每一点在它自己的深度上，转盘时整个人物是立体的。离盘面远的地方线会淡，线选粗一点更清楚。";
    const string MosaicNote = "光栅拼接：每个视角是一幅铺在盘面上的图，线最清楚，转盘时一幅幅换着看。";

    public DrawingDialog(IStudioHost host, int index, string name, ModelDrawing? current, string write) : base("选画法", 1120, 880)
    {
        this.host = host;
        this.index = index;
        this.current = current;
        currentWrite = write == ModelWrite.Mosaic ? ModelWrite.Mosaic : ModelWrite.Hologram;
        ChosenWrite = currentWrite;
        MaximizeBox = true;
        MinimumSize = new Size(760, 580);

        var table = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, Padding = new Padding(16, 12, 16, 6), BackColor = Theme.Card };
        var title = DialogLayout.Title($"“{name}”：选画法");
        holoRadio = Radio("二值全息");
        mosaicRadio = Radio("光栅拼接");
        realRadio = Radio("光照原样");
        toonRadio = Radio("描边平涂");
        greyRadio = Radio("三档灰");
        textureRadio = Radio("贴图原色两档明暗");
        flatRadio = Radio("白灰黑三档");
        mediumRadio = Radio("中等线");
        boldRadio = Radio("粗线");
        thickRadio = Radio("特粗线");
        var writeRow = Row("写法", out _, holoRadio, mosaicRadio);
        writeNote = DialogLayout.Muted(currentWrite == ModelWrite.Mosaic ? MosaicNote : HoloNote, bottom: 4);
        var kindRow = Row("画法", out _, realRadio, toonRadio);
        var toneRow = Row("灰档", out toneWord, greyRadio, textureRadio, flatRadio);
        var lineRow = Row("线粗", out lineWord, mediumRadio, boldRadio, thickRadio);
        status = new Label { AutoSize = true, ForeColor = Theme.Muted, Margin = new Padding(0, 4, 0, 2) };
        overview = new DrawingOverview(pictures) { Dock = DockStyle.Fill, Margin = new Padding(0, 4, 8, 4) };
        magnifier = new DrawingMagnifier(pictures) { Width = 364, Dock = DockStyle.Fill, Margin = new Padding(0, 4, 0, 4) };
        var wholeCaption = DialogLayout.Muted("整幅：黄框里是右边放大的那一块，在图上点一下或拖动就换地方", bottom: 2);
        zoomCaption = DialogLayout.Muted(ZoomText(0.025), bottom: 2);
        var note = DialogLayout.Muted("这是中间那个视角的画。线粗按盘上的尺寸算：图放得越大，线显得越细。", bottom: 4);

        table.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        table.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        for (int i = 0; i < 7; i++) table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        table.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        int row = 0;
        foreach (var wide in new Control[] { title, writeRow, writeNote, kindRow, toneRow, lineRow, status })
        {
            table.Controls.Add(wide, 0, row++);
            table.SetColumnSpan(wide, 2);
        }
        table.Controls.Add(overview, 0, row);
        table.Controls.Add(magnifier, 1, row++);
        table.Controls.Add(wholeCaption, 0, row);
        table.Controls.Add(zoomCaption, 1, row++);
        table.Controls.Add(note, 0, row);
        table.SetColumnSpan(note, 2);
        void FitText()
        {
            int w = Math.Max(1, table.ClientSize.Width - table.Padding.Horizontal);
            foreach (var l in new[] { title, writeNote, status, note }) l.MaximumSize = new Size(Math.Max(1, w - l.Margin.Horizontal), 0);
            int right = magnifier.Width;
            zoomCaption.MaximumSize = new Size(Math.Max(1, right), 0);
            wholeCaption.MaximumSize = new Size(Math.Max(1, w - right - magnifier.Margin.Horizontal - overview.Margin.Horizontal - wholeCaption.Margin.Horizontal), 0);
        }
        table.Resize += (_, _) => FitText();

        var cancel = DialogLayout.Button("取消", Close);
        cancel.DialogResult = DialogResult.Cancel;
        ok = DialogLayout.Primary("确定");
        ok.Click += (_, _) => Accept();
        Controls.Add(table);
        Controls.Add(DialogLayout.ButtonBar([], [cancel, ok]));
        CancelButton = cancel;
        AcceptButton = ok;
        // the window opens with 确定 in focus: a radio button that got the first focus would count that as a click
        ActiveControl = ok;

        // what the object has now; one with the model's light starts with the default drawing preselected (greyed)
        filling = true;
        var start = current ?? ModelDrawing.Default;
        (currentWrite == ModelWrite.Mosaic ? mosaicRadio : holoRadio).Checked = true;
        (current is null ? realRadio : toonRadio).Checked = true;
        ToneRadio(start.Tone).Checked = true;
        LineRadio(start.Line).Checked = true;
        filling = false;
        foreach (var r in new[] { holoRadio, mosaicRadio, realRadio, toonRadio, greyRadio, textureRadio, flatRadio, mediumRadio, boldRadio, thickRadio })
            r.CheckedChanged += (_, _) =>
            {
                if (filling || !r.Checked) return;
                if (r != realRadio && r != toonRadio && r != holoRadio && r != mosaicRadio) touched = true;
                ShowSelection();
            };
        // both pictures follow at once (the panes mark themselves to be painted; here they are painted now)
        pictures.Changed += () =>
        {
            if (!IsHandleCreated || IsDisposed) return;
            overview.Update();
            magnifier.Update();
        };
        FormClosed += (_, _) => { overview.DropFitted(); pictures.Clear(); };
        ShowSelection();
        ShowStatus("正在画预览……", Theme.Muted);
        CompleteLayout();
        Shown += (_, _) => _ = LoadPictures();
    }

    static RadioButton Radio(string text) => new() { Text = text, AutoSize = true, Margin = new Padding(0, 3, 18, 1) };

    /// <summary>A caption and its radio buttons in a row of their own (so that each row is one group).</summary>
    static FlowLayoutPanel Row(string caption, out Label word, params RadioButton[] buttons)
    {
        var flow = new FlowLayoutPanel { AutoSize = true, WrapContents = true, Dock = DockStyle.Fill, Margin = Padding.Empty, BackColor = Theme.Card };
        word = DialogLayout.RowLabel(caption, CaptionWidth);
        flow.Controls.Add(word);
        flow.Controls.AddRange(buttons);
        return flow;
    }

    static string ZoomText(double cellMm) => $"放大：一个小方块 = 盘上一个 {cellMm.ToString("0.####", CultureInfo.InvariantCulture)} mm 的格子";

    // ---- for driving the window from code -----------------------------------------------------------------------
    internal RadioButton HoloRadio => holoRadio;
    internal RadioButton MosaicRadio => mosaicRadio;
    internal string WriteNoteText => writeNote.Text;
    internal RadioButton RealRadio => realRadio;
    internal RadioButton ToonRadio => toonRadio;
    internal RadioButton GreyRadio => greyRadio;
    internal RadioButton TextureRadio => textureRadio;
    internal RadioButton FlatRadio => flatRadio;
    internal RadioButton MediumRadio => mediumRadio;
    internal RadioButton BoldRadio => boldRadio;
    internal RadioButton ThickRadio => thickRadio;
    internal DrawingOverview Overview => overview;
    internal DrawingMagnifier Magnifier => magnifier;
    internal DrawingPictures Pictures => pictures;
    internal Button OkButton => ok;
    internal string StatusText => status.Text;
    internal Color StatusColour => status.ForeColor;
    internal string ZoomCaptionText => zoomCaption.Text;
    /// <summary>The engine's pictures are in the window.</summary>
    internal bool Loaded { get; private set; }
    /// <summary>The pictures could not be had (the engine's words are in the status line).</summary>
    internal bool Failed { get; private set; }
    /// <summary>The thread the pictures were decoded on (never the window's).</summary>
    internal int DecodeThread { get; private set; }
    internal double EngineSeconds { get; private set; }
    internal ModelDrawing? Selected =>
        realRadio.Checked ? null : new ModelDrawing(greyRadio.Checked ? ModelDrawing.Grey3 : flatRadio.Checked ? ModelDrawing.Flat3 : ModelDrawing.Texture2,
                                                    boldRadio.Checked ? ModelDrawing.Bold : thickRadio.Checked ? ModelDrawing.Thick : ModelDrawing.Medium);

    RadioButton ToneRadio(string tone) => tone switch { ModelDrawing.Grey3 => greyRadio, ModelDrawing.Flat3 => flatRadio, _ => textureRadio };
    RadioButton LineRadio(string line) => line switch { ModelDrawing.Bold => boldRadio, ModelDrawing.Thick => thickRadio, _ => mediumRadio };

    // ---- the pictures ------------------------------------------------------------------------------------------------
    /// <summary>The engine draws the middle view realistic and in every drawing (a second or three the first time, at
    /// once after that); the files are read and made ready off the window's thread. The window is used meanwhile.</summary>
    async Task LoadPictures()
    {
        try
        {
            var answer = await EngineCalls.Call(host, "model_drawings", new JsonObject { ["index"] = index }) as JsonObject;
            if (IsDisposed) return;
            var files = (answer?["pictures"] as JsonArray)?.OfType<JsonObject>()
                        .Select(o => (Tone: Reply.S(o["tone"]), Line: Reply.S(o["line"]), File: Reply.S(o["file"])))
                        .Where(t => !string.IsNullOrEmpty(t.File)).ToList() ?? [];
            if (files.Count == 0) throw new EngineError("引擎没有交回预览图。");
            var (made, thread) = await Task.Run(() =>
                (files.Select(t => (t.Tone, t.Line, Picture: GreyPicture.Read(t.File!))).ToList(), Environment.CurrentManagedThreadId));
            if (IsDisposed) return;
            DecodeThread = thread;
            EngineSeconds = Reply.D(answer!["seconds"]) ?? 0;
            // a realistic object: 灰档 and 线粗 start at the engine's default (unless they were clicked meanwhile)
            if (current is null && !touched && ModelDrawing.FromJson(answer["default"]) is { } first)
            {
                filling = true;
                try
                {
                    ToneRadio(first.Tone).Checked = true;
                    LineRadio(first.Line).Checked = true;
                }
                finally { filling = false; }
            }
            double cell = Reply.D(answer["cell_mm"]) is double c && c > 0 ? c : 0.025;
            zoomCaption.Text = ZoomText(cell);
            pictures.Set(made);
            Loaded = true;
            var whole = pictures.All.First();
            static string G(double v) => v.ToString("0.#", CultureInfo.InvariantCulture);
            ShowStatus($"整幅 {G(whole.W * cell)} × {G(whole.H * cell)} mm，{whole.W} × {whole.H} 个格子。点上面的选项，两幅图一起换。", Theme.Muted);
            ShowSelection();
        }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException or IOException or InvalidDataException or UnauthorizedAccessException)
        {
            if (IsDisposed) return;
            Failed = true;
            ShowStatus("预览画不出来：" + e.Message, DialogLayout.Bad);
        }
    }

    void ShowStatus(string text, Color colour)
    {
        status.ForeColor = colour;
        status.Text = text;
    }

    /// <summary>The radio buttons as they are: 灰档 and 线粗 count only for 描边平涂; both pictures show the drawing (the
    /// same for both ways of writing), the note under 写法 says what the way chosen gives.</summary>
    void ShowSelection()
    {
        bool toon = toonRadio.Checked;
        foreach (Control c in new Control[] { toneWord, greyRadio, textureRadio, flatRadio, lineWord, mediumRadio, boldRadio, thickRadio }) c.Enabled = toon;
        writeNote.Text = mosaicRadio.Checked ? MosaicNote : HoloNote;
        pictures.Show(Selected);
    }

    void Accept()
    {
        Chosen = Selected;
        ChosenWrite = mosaicRadio.Checked ? ModelWrite.Mosaic : ModelWrite.Hologram;
        DialogResult = DialogResult.OK;
        Close();
    }
}

/// <summary>One of the engine's pictures: a grey level (sRGB) for every cell of the disc. Made smaller to fit a pane,
/// the light of the cells a pixel covers is averaged (in linear light, so that thin lines keep their weight): from a
/// copy shrunk once by a whole factor when that is small enough, else from the cells themselves.</summary>
internal sealed class GreyPicture
{
    /// <summary>The longer side of the shrunk copy, at most.</summary>
    public const int SmallLong = 1400;

    public readonly int W, H;
    public readonly byte[] Grey;                         // W × H, row by row from the top
    readonly float[] small;                              // linear light, SW × SH: every Factor × Factor cells averaged
    public readonly int SW, SH, Factor;

    public GreyPicture(byte[] grey, int w, int h)
    {
        if (w < 1 || h < 1 || grey.Length != w * h) throw new InvalidDataException("预览图的大小不对。");
        (Grey, W, H) = (grey, w, h);
        Factor = Math.Max(1, (int)Math.Ceiling(Math.Max(w, h) / (double)SmallLong));
        (SW, SH) = ((w + Factor - 1) / Factor, (h + Factor - 1) / Factor);
        small = Shrink(grey, w, h, Factor, SW, SH);
    }

    /// <summary>A PNG read whole into grey levels (InvalidDataException in words when it cannot be).</summary>
    public static GreyPicture Read(string file)
    {
        try
        {
            using var ms = new MemoryStream(File.ReadAllBytes(file));
            using var bmp = new Bitmap(ms);
            int w = bmp.Width, h = bmp.Height;
            if ((long)w * h > 400_000_000) throw new InvalidDataException("预览图太大。");
            var grey = new byte[w * h];
            var all = new Rectangle(0, 0, w, h);
            if (bmp.PixelFormat == PixelFormat.Format8bppIndexed)
            {
                // a grey PNG as GDI+ may hand it over: one byte a pixel and a palette of greys
                var palette = bmp.Palette.Entries;
                var level = new byte[256];
                for (int i = 0; i < 256; i++) level[i] = i < palette.Length ? palette[i].G : (byte)i;
                var data = bmp.LockBits(all, ImageLockMode.ReadOnly, PixelFormat.Format8bppIndexed);
                try
                {
                    var line = new byte[w];
                    for (int y = 0; y < h; y++)
                    {
                        Marshal.Copy(data.Scan0 + y * data.Stride, line, 0, w);
                        int at = y * w;
                        for (int x = 0; x < w; x++) grey[at + x] = level[line[x]];
                    }
                }
                finally { bmp.UnlockBits(data); }
            }
            else
            {
                var data = bmp.LockBits(all, ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
                try
                {
                    var line = new int[w];
                    for (int y = 0; y < h; y++)
                    {
                        Marshal.Copy(data.Scan0 + y * data.Stride, line, 0, w);
                        int at = y * w;
                        for (int x = 0; x < w; x++) grey[at + x] = (byte)(line[x] >> 8);          // green
                    }
                }
                finally { bmp.UnlockBits(data); }
            }
            return new GreyPicture(grey, w, h);
        }
        catch (Exception e) when (e is ArgumentException or OutOfMemoryException or ExternalException or FileNotFoundException or DirectoryNotFoundException)
        {
            throw new InvalidDataException($"预览图 {Path.GetFileName(file)} 读不出来。", e);
        }
    }

    static readonly byte[] FromLinear = MakeFromLinear();

    static byte[] MakeFromLinear()
    {
        var t = new byte[4097];
        for (int i = 0; i < t.Length; i++) t[i] = (byte)Math.Round(Srgb.FromLinear(i / 4096.0) * 255.0);
        return t;
    }

    /// <summary>Every f × f cells made one value: their light, averaged (fewer cells at the right and bottom edges).</summary>
    static float[] Shrink(byte[] grey, int w, int h, int f, int ow, int oh)
    {
        var linear = Srgb.ByteToLinearArray;
        var result = new float[ow * oh];
        var sum = new double[ow];
        for (int oy = 0; oy < oh; oy++)
        {
            Array.Clear(sum);
            int y1 = Math.Min(h, (oy + 1) * f);
            for (int y = oy * f; y < y1; y++)
            {
                int at = y * w;
                for (int ox = 0; ox < ow; ox++)
                {
                    int x1 = Math.Min(w, (ox + 1) * f);
                    double s = 0;
                    for (int x = ox * f; x < x1; x++) s += linear[grey[at + x]];
                    sum[ox] += s;
                }
            }
            int rows = y1 - oy * f;
            for (int ox = 0; ox < ow; ox++)
                result[oy * ow + ox] = (float)(sum[ox] / (rows * (Math.Min(w, (ox + 1) * f) - ox * f)));
        }
        return result;
    }

    /// <summary>For each of `m` pixels that `n` source pixels in a row are made into (m ≤ n): the first source pixel it
    /// covers and how much of that one and the following ones it takes (the shares add up to 1).</summary>
    static (int[] First, float[][] Share) Spans(int n, int m)
    {
        var first = new int[m];
        var share = new float[m][];
        double step = (double)n / m;
        for (int d = 0; d < m; d++)
        {
            double a = d * step, b = (d + 1) * step;
            int i0 = Math.Min(n - 1, (int)Math.Floor(a + 1e-9)), i1 = Math.Min(n, (int)Math.Ceiling(b - 1e-9));
            if (i1 <= i0) i1 = i0 + 1;
            var w = new float[i1 - i0];
            double total = 0;
            for (int i = i0; i < i1; i++) total += Math.Max(0.0, Math.Min(b, i + 1) - Math.Max(a, i));
            for (int i = i0; i < i1; i++) w[i - i0] = (float)(Math.Max(0.0, Math.Min(b, i + 1) - Math.Max(a, i)) / total);
            first[d] = i0;
            share[d] = w;
        }
        return (first, share);
    }

    /// <summary>The whole picture made dw × dh pixels (0xFFRRGGBB): smaller than the picture, each pixel the average
    /// light of what it covers; not smaller, the cells repeated as they are.</summary>
    public int[] Fit(int dw, int dh)
    {
        var px = new int[dw * dh];
        if (dw >= W || dh >= H)
        {
            for (int y = 0; y < dh; y++)
            {
                int at = Math.Min(H - 1, (int)((long)y * H / dh)) * W;
                for (int x = 0; x < dw; x++) px[y * dw + x] = Argb(Grey[at + Math.Min(W - 1, (int)((long)x * W / dw))]);
            }
            return px;
        }
        bool fromSmall = dw <= SW && dh <= SH;
        int sw = fromSmall ? SW : W, sh = fromSmall ? SH : H;
        var (xFirst, xShare) = Spans(sw, dw);
        var (yFirst, yShare) = Spans(sh, dh);
        var linear = Srgb.ByteToLinearArray;
        var across = new float[dw];                      // one source row made dw wide
        var sum = new float[dw];
        int have = -1;
        for (int y = 0; y < dh; y++)
        {
            Array.Clear(sum);
            var down = yShare[y];
            for (int k = 0; k < down.Length; k++)
            {
                int sy = yFirst[y] + k;
                if (sy != have)
                {
                    for (int x = 0; x < dw; x++)
                    {
                        var part = xShare[x];
                        int at = sy * sw + xFirst[x];
                        float s = 0;
                        if (fromSmall)
                            for (int i = 0; i < part.Length; i++) s += part[i] * small[at + i];
                        else
                            for (int i = 0; i < part.Length; i++) s += part[i] * (float)linear[Grey[at + i]];
                        across[x] = s;
                    }
                    have = sy;
                }
                float share = down[k];
                for (int x = 0; x < dw; x++) sum[x] += share * across[x];
            }
            for (int x = 0; x < dw; x++) px[y * dw + x] = Argb(FromLinear[(int)MathF.Round(Math.Clamp(sum[x], 0f, 1f) * 4096f)]);
        }
        return px;
    }

    internal static int Argb(byte v) => unchecked((int)0xFF000000) | (v << 16) | (v << 8) | v;
}

/// <summary>What the two panes of 选画法 show: the engine's pictures (realistic and each drawing), the one chosen now,
/// and the part of it the magnifier shows. Used on the window's thread only.</summary>
internal sealed class DrawingPictures
{
    readonly List<(string? Tone, string? Line, GreyPicture Picture)> all = [];
    ModelDrawing? wanted;
    PointF centre;                                       // cells: the middle of what the magnifier shows
    bool placed;

    /// <summary>The picture, the region or its place changed: the panes are to be painted again.</summary>
    public event Action? Changed;

    public GreyPicture? Shown { get; private set; }
    public IEnumerable<GreyPicture> All => all.Select(t => t.Picture);
    public int Count => all.Count;
    /// <summary>How many cells the magnifier shows across and down (set by it from its size).</summary>
    public Size Region { get; private set; } = new(91, 120);

    public void Set(IEnumerable<(string? Tone, string? Line, GreyPicture Picture)> pictures)
    {
        all.Clear();
        all.AddRange(pictures);
        Show(wanted);
    }

    public GreyPicture? Of(ModelDrawing? d) =>
        all.FirstOrDefault(t => d is null ? t.Tone is null : t.Tone == d.Tone && t.Line == d.Line).Picture;

    /// <summary>The picture of this drawing (null: the realistic one) in both panes. The first picture shown puts the
    /// magnifier in the middle, about three tenths down from the top (where a figure's face usually is).</summary>
    public void Show(ModelDrawing? d)
    {
        wanted = d;
        Shown = Of(d);
        if (!placed && Shown is { } p)
        {
            centre = new PointF(p.W / 2f, p.H * 0.30f);
            placed = true;
        }
        Changed?.Invoke();
    }

    public void SetRegion(Size cells)
    {
        cells = new Size(Math.Max(1, cells.Width), Math.Max(1, cells.Height));
        if (cells == Region) return;
        Region = cells;
        Changed?.Invoke();
    }

    /// <summary>The magnifier's middle put at this cell (kept inside the picture).</summary>
    public void SetCentre(float x, float y)
    {
        if (Shown is not { } p) return;
        var before = RegionRect;
        centre = new PointF(Math.Clamp(x, 0, p.W), Math.Clamp(y, 0, p.H));
        placed = true;
        if (RegionRect != before) Changed?.Invoke();
    }

    /// <summary>The cells the magnifier shows: Region of them round the centre, kept inside the picture; a picture
    /// smaller than that sits in the middle (the rectangle then starts before cell 0).</summary>
    public Rectangle RegionRect
    {
        get
        {
            if (Shown is not { } p) return Rectangle.Empty;
            return new Rectangle(Origin(centre.X, Region.Width, p.W), Origin(centre.Y, Region.Height, p.H), Region.Width, Region.Height);
        }
    }

    static int Origin(float middle, int count, int size) =>
        size <= count ? -((count - size) / 2) : Math.Clamp((int)Math.Round(middle - count / 2f), 0, size - count);

    /// <summary>The window closed: the pictures are let go.</summary>
    public void Clear()
    {
        all.Clear();
        Shown = null;
    }
}

/// <summary>The whole picture, made to fit, and on it the frame of what the magnifier shows (a bright yellow line
/// between two black ones: plain on a dark and on a bright picture alike). A click or a drag puts the frame there.</summary>
internal sealed class DrawingOverview : Control
{
    static readonly Color FrameColour = Color.FromArgb(0xFF, 0xE8, 0x28), RimColour = Color.Black;
    const double MostEnlarged = 4.0;                     // a small picture is never shown larger than the magnifier shows it

    readonly DrawingPictures pictures;
    readonly Dictionary<GreyPicture, Bitmap> fitted = [];
    readonly System.Windows.Forms.Timer warm = new() { Interval = 120 };
    Size fittedSize;
    bool dragging;

    public DrawingOverview(DrawingPictures pictures)
    {
        this.pictures = pictures;
        SetStyle(ControlStyles.OptimizedDoubleBuffer | ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
        BackColor = Theme.PreviewBack;
        Cursor = Cursors.Cross;
        TabStop = false;
        pictures.Changed += () =>
        {
            Invalidate();
            if (pictures.Count > fitted.Count) { warm.Stop(); warm.Start(); }
        };
        warm.Tick += (_, _) => { warm.Stop(); WarmUp(); };
    }

    int Px(int n) => DialogLayout.Px(this, n);

    /// <summary>Where the picture is drawn: as large as fits (a margin left for the frame at its edges), in the middle.</summary>
    internal Rectangle PictureBox
    {
        get
        {
            if (pictures.Shown is not { } p) return Rectangle.Empty;
            int pad = Px(6);
            int roomW = Math.Max(8, ClientSize.Width - 2 * pad), roomH = Math.Max(8, ClientSize.Height - 2 * pad);
            double k = Math.Min(Math.Min((double)roomW / p.W, (double)roomH / p.H), MostEnlarged);
            int w = Math.Max(1, (int)Math.Round(p.W * k)), h = Math.Max(1, (int)Math.Round(p.H * k));
            return new Rectangle((ClientSize.Width - w) / 2, (ClientSize.Height - h) / 2, w, h);
        }
    }

    /// <summary>What the magnifier shows, on this pane (at least a few pixels each way, so that it is always seen).</summary>
    internal Rectangle RegionOnScreen
    {
        get
        {
            if (pictures.Shown is not { } p) return Rectangle.Empty;
            var box = PictureBox;
            var r = pictures.RegionRect;
            r.Intersect(new Rectangle(0, 0, p.W, p.H));
            double kx = (double)box.Width / p.W, ky = (double)box.Height / p.H;
            int x0 = box.X + (int)Math.Round(r.Left * kx), y0 = box.Y + (int)Math.Round(r.Top * ky);
            int x1 = box.X + (int)Math.Round(r.Right * kx), y1 = box.Y + (int)Math.Round(r.Bottom * ky);
            int least = Px(6);
            if (x1 - x0 < least) { x0 -= (least - (x1 - x0)) / 2; x1 = x0 + least; }
            if (y1 - y0 < least) { y0 -= (least - (y1 - y0)) / 2; y1 = y0 + least; }
            return Rectangle.FromLTRB(x0, y0, x1, y1);
        }
    }

    /// <summary>The cell of the picture under a point of this pane.</summary>
    internal PointF CellAt(Point at)
    {
        if (pictures.Shown is not { } p) return PointF.Empty;
        var box = PictureBox;
        return new PointF((at.X - box.X + 0.5f) * p.W / box.Width, (at.Y - box.Y + 0.5f) * p.H / box.Height);
    }

    /// <summary>The point of this pane where a cell of the picture is drawn.</summary>
    internal Point PointOf(float cellX, float cellY)
    {
        if (pictures.Shown is not { } p) return Point.Empty;
        var box = PictureBox;
        return new Point(box.X + (int)Math.Floor(cellX * box.Width / p.W), box.Y + (int)Math.Floor(cellY * box.Height / p.H));
    }

    /// <summary>The picture at the size it is drawn at here (made once for each picture and size: averaging the cells
    /// takes a few milliseconds, drawing the result none).</summary>
    Bitmap Fitted(GreyPicture p, Size size)
    {
        if (size != fittedSize)
        {
            DropFitted();
            fittedSize = size;
        }
        if (fitted.TryGetValue(p, out var have)) return have;
        var px = p.Fit(size.Width, size.Height);
        var b = new Bitmap(size.Width, size.Height, PixelFormat.Format32bppRgb);
        var data = b.LockBits(new Rectangle(Point.Empty, size), ImageLockMode.WriteOnly, PixelFormat.Format32bppRgb);
        try
        {
            for (int y = 0; y < size.Height; y++) Marshal.Copy(px, y * size.Width, data.Scan0 + y * data.Stride, size.Width);
        }
        finally { b.UnlockBits(data); }
        fitted[p] = b;
        return b;
    }

    /// <summary>The other pictures made ready at this size too, so that another choice shows without any wait.</summary>
    void WarmUp()
    {
        if (IsDisposed || pictures.Shown is not { } shown || ClientSize.Width < 8) return;
        var size = PictureBox.Size;
        foreach (var p in pictures.All.ToList())
            if (p.W == shown.W && p.H == shown.H) Fitted(p, size);
    }

    internal int FittedCount => fitted.Count;

    internal void DropFitted()
    {
        foreach (var b in fitted.Values) b.Dispose();
        fitted.Clear();
        fittedSize = Size.Empty;
    }

    protected override void OnResize(EventArgs e)
    {
        base.OnResize(e);
        warm.Stop();
        warm.Start();
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.Clear(BackColor);
        if (pictures.Shown is not { } p || ClientSize.Width < 8 || ClientSize.Height < 8) return;
        var box = PictureBox;
        g.DrawImageUnscaled(Fitted(p, box.Size), box.Location);
        using (var edge = new Pen(Color.FromArgb(0x5A, 0x62, 0x70)))
            g.DrawRectangle(edge, box.X - 1, box.Y - 1, box.Width + 1, box.Height + 1);
        // the frame lies outside what it marks: black, yellow (twice as wide), black
        var r = RegionOnScreen;
        int t = Math.Max(1, Px(1));
        using var rim = new SolidBrush(RimColour);
        using var line = new SolidBrush(FrameColour);
        Ring(g, rim, Rectangle.Inflate(r, 4 * t, 4 * t), t);
        Ring(g, line, Rectangle.Inflate(r, 3 * t, 3 * t), 2 * t);
        Ring(g, rim, Rectangle.Inflate(r, t, t), t);
    }

    /// <summary>A rectangular ring: `outer` filled except what lies `width` inside its edges.</summary>
    static void Ring(Graphics g, Brush brush, Rectangle outer, int width)
    {
        g.FillRectangle(brush, outer.Left, outer.Top, outer.Width, width);
        g.FillRectangle(brush, outer.Left, outer.Bottom - width, outer.Width, width);
        g.FillRectangle(brush, outer.Left, outer.Top + width, width, outer.Height - 2 * width);
        g.FillRectangle(brush, outer.Right - width, outer.Top + width, width, outer.Height - 2 * width);
    }

    /// <summary>The frame's line width on this screen (the yellow line is twice this, each black one once).</summary>
    internal int FrameUnit => Math.Max(1, Px(1));

    void MoveTo(Point at)
    {
        var c = CellAt(at);
        pictures.SetCentre(c.X, c.Y);
    }

    protected override void OnMouseDown(MouseEventArgs e)
    {
        base.OnMouseDown(e);
        if (e.Button != MouseButtons.Left || pictures.Shown is null) return;
        dragging = true;
        MoveTo(e.Location);
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        base.OnMouseMove(e);
        if (dragging) MoveTo(e.Location);
    }

    protected override void OnMouseUp(MouseEventArgs e)
    {
        base.OnMouseUp(e);
        if (e.Button == MouseButtons.Left) dragging = false;
    }

    protected override void OnMouseCaptureChanged(EventArgs e)
    {
        base.OnMouseCaptureChanged(e);
        if (!Capture) dragging = false;
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            warm.Dispose();
            DropFitted();
        }
        base.Dispose(disposing);
    }
}

/// <summary>A part of the picture cell by cell: every cell of the disc a square of 4 × 4 screen pixels (at 100 %;
/// more on a scaled screen), nothing smoothed.</summary>
internal sealed class DrawingMagnifier : Control
{
    readonly DrawingPictures pictures;
    Bitmap? buffer;
    int[] pixels = [];

    public DrawingMagnifier(DrawingPictures pictures)
    {
        this.pictures = pictures;
        SetStyle(ControlStyles.OptimizedDoubleBuffer | ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
        BackColor = Theme.PreviewBack;
        TabStop = false;
        pictures.Changed += Invalidate;
    }

    /// <summary>Screen pixels to a cell of the disc, each way.</summary>
    internal int Zoom => Math.Max(1, DialogLayout.Px(this, 4));

    /// <summary>How many cells fit across and down.</summary>
    internal Size Cells => new(Math.Max(1, ClientSize.Width / Zoom), Math.Max(1, ClientSize.Height / Zoom));

    /// <summary>Where the first cell's square starts (what is left over of the pane is shared round the cells).</summary>
    internal Point GridOrigin
    {
        get
        {
            var c = Cells;
            return new Point(Math.Max(0, (ClientSize.Width - c.Width * Zoom) / 2), Math.Max(0, (ClientSize.Height - c.Height * Zoom) / 2));
        }
    }

    void TellRegion()
    {
        if (ClientSize.Width > 0 && ClientSize.Height > 0) pictures.SetRegion(Cells);
    }

    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        TellRegion();
    }

    protected override void OnResize(EventArgs e)
    {
        base.OnResize(e);
        TellRegion();
    }

    protected override void OnDpiChangedAfterParent(EventArgs e)
    {
        base.OnDpiChangedAfterParent(e);
        TellRegion();
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.Clear(BackColor);
        if (pictures.Shown is not { } p) return;
        int z = Zoom;
        var r = pictures.RegionRect;                     // as many cells as fit here (TellRegion), round the place chosen
        int bw = r.Width * z, bh = r.Height * z;
        if (bw < 1 || bh < 1) return;
        if (buffer is null || buffer.Width != bw || buffer.Height != bh)
        {
            buffer?.Dispose();
            buffer = new Bitmap(bw, bh, PixelFormat.Format32bppRgb);
            pixels = new int[bw];
        }
        int back = BackColor.ToArgb();
        var data = buffer.LockBits(new Rectangle(0, 0, bw, bh), ImageLockMode.WriteOnly, PixelFormat.Format32bppRgb);
        try
        {
            for (int j = 0; j < r.Height; j++)
            {
                int y = r.Top + j;
                bool inside = y >= 0 && y < p.H;
                for (int i = 0; i < r.Width; i++)
                {
                    int x = r.Left + i;
                    int colour = inside && x >= 0 && x < p.W ? GreyPicture.Argb(p.Grey[y * p.W + x]) : back;
                    int at = i * z;
                    for (int k = 0; k < z; k++) pixels[at + k] = colour;
                }
                for (int k = 0; k < z; k++) Marshal.Copy(pixels, 0, data.Scan0 + (j * z + k) * data.Stride, bw);
            }
        }
        finally { buffer.UnlockBits(data); }
        g.DrawImageUnscaled(buffer, GridOrigin);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) buffer?.Dispose();
        base.Dispose(disposing);
    }
}
