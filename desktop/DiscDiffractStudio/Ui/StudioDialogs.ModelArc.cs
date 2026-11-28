// 选弧线: the camera arc of a 3D model chosen on the model itself.
//
//   Task<ModelArcChoice?> StudioDialogs.PickModelArc(IWin32Window? owner, string meshPath, ModelArc initial,
//                                                     IReadOnlyCollection<string>? hiddenParts = null,
//                                                     ModelArcOptions? options = null)
//
// meshPath: the DDMESH1 file the engine's model_open wrote (read here, off the window's thread, once the window is
// open). initial: the arc to start from — the one saved with the object, or model_open's default_arc; 复位 goes back
// to it. hiddenParts: the names of the parts hidden before; null: the file's hiddenByDefault. options: the model's
// name for the title; whether it has animations, its last frame, the frame this mesh is of, and LoadFrame — called
// with a frame number off the window's thread, it returns the path of a mesh of that frame (null, or an exception
// whose message is shown, when it cannot). Returns null when cancelled; otherwise the arc (normalised: axis a unit
// vector, 1° ≤ end − start ≤ 90°, the middle within ±180°), the names of the hidden parts (in the file's order), and
// the frame (null when the model has no animations). Shown through DialogServices (the tests' seam), as every dialog.
using System.Globalization;
using System.Numerics;
using DiscDiffractStudio.Canvas;
using DiscDiffractStudio.Model;

namespace DiscDiffractStudio.Ui;

public static partial class StudioDialogs
{
    /// <summary>选弧线 (see the top of this file).</summary>
    public static async Task<ModelArcChoice?> PickModelArc(IWin32Window? owner, string meshPath, ModelArc initial,
                                                           IReadOnlyCollection<string>? hiddenParts = null, ModelArcOptions? options = null)
    {
        using var dlg = new ModelArcDialog(meshPath, initial, hiddenParts, options ?? new ModelArcOptions());
        var answer = await DialogServices.Show(dlg, owner);
        return answer == DialogResult.OK ? dlg.Result : null;
    }
}

/// <summary>What 选弧线 hands back: the arc, the parts left out (names), the animation frame (null: no animation).</summary>
public sealed record ModelArcChoice(ModelArc Arc, string[] Hidden, int? Frame);

/// <summary>The caller's side of 选弧线.</summary>
public sealed class ModelArcOptions
{
    /// <summary>The model's name in the window's title.</summary>
    public string? Name { get; init; }
    /// <summary>The model has animations: the frame box is shown.</summary>
    public bool Animated { get; init; }
    /// <summary>The highest frame number the box takes.</summary>
    public int LastFrame { get; init; } = 100000;
    /// <summary>The frame the mesh given is of.</summary>
    public int Frame { get; init; }
    /// <summary>A mesh of another frame: its path, or null (an exception's message is shown) when it cannot be had.
    /// Called off the window's thread.</summary>
    public Func<int, string?>? LoadFrame { get; init; }
}

/// <summary>The 选弧线 window.</summary>
internal sealed class ModelArcDialog : DialogForm
{
    readonly string meshPath;
    readonly ModelArc initial;
    readonly ModelArcOptions options;
    readonly HashSet<string>? hiddenAtStart;
    readonly HashSet<string> hidden = new(StringComparer.Ordinal);
    readonly ModelViewport view;
    readonly QuietTrackBar scrubBar;
    readonly Label scrubText, info, warn, how, status, rule, title;
    readonly NumberBox startBox, endBox, frameBox;
    readonly QuietTrackBar zoomBar;                     // 镜头远近: the inset's magnification
    readonly Label zoomText;
    bool zoomSync;

    /// <summary>The 镜头远近 slider's value (0..100) as the inset's magnification, 1 to 12 times, evenly in log.</summary>
    static float ZoomOf(int value) => MathF.Pow(ModelViewport.InsetZoomMost, Math.Clamp(value, 0, 100) / 100f);

    internal QuietTrackBar ZoomBar => zoomBar;
    readonly NumberBox[] pivotBoxes;
    readonly Label frameWord;
    readonly Button upright, laidButton, reset, centreButton;
    string meshStatus = "";
    bool onceShown;
    readonly ListView partsList;
    readonly PrimaryButton ok;
    ModelArc arc;
    DdMesh? mesh;
    int frame;
    bool filling, loading;

    public ModelArcChoice? Result { get; private set; }

    public ModelArcDialog(string meshPath, ModelArc initial, IReadOnlyCollection<string>? hiddenParts, ModelArcOptions options) : base("选弧线", 1120, 860)
    {
        this.meshPath = meshPath;
        this.initial = initial.Normalized();
        this.options = options;
        arc = this.initial;
        frame = options.Frame;
        hiddenAtStart = hiddenParts is null ? null : new HashSet<string>(hiddenParts, StringComparer.Ordinal);
        MaximizeBox = true;
        MinimumSize = new Size(800, 600);

        var table = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, Padding = new Padding(16, 12, 16, 6), BackColor = Theme.Card };
        title = DialogLayout.Title(string.IsNullOrWhiteSpace(options.Name) ? "选弧线：相机绕哪条轴、从哪里转到哪里" : $"“{options.Name}”：选弧线");
        rule = DialogLayout.Muted("单击模型：轴心放到这条视线穿过模型的正中；也可以在下面的“轴心”框里打坐标。盘面切过轴心这一层，转盘时它不动。"
                                  + "拖青色的轴尖改转轴的方向；拖圆环上的绿色起点手柄和红色终点手柄定转角。轴心上红、绿、蓝的短线是模型的 X、Y、Z，虚线是负方向；角上的小图标出它们在当前视角里的方向。"
                                  + "左键拖空白处转视角，滚轮缩放，右键或中键拖动平移，都不改弧线。右下的小窗是相机在滑块位置看到的灰度画面：“镜头远近”滑条或在小窗上滚轮把它拉近，双击小窗复原。", bottom: 4);
        // how to look at the arc as it is now: the 看法 line under the turn (TurnHow / LaidHow / LaidFeetHow)
        view = new ModelViewport { Dock = DockStyle.Fill, Margin = new Padding(0, 4, 8, 4) };

        // the scrub slider: where the camera is along the arc
        scrubBar = new QuietTrackBar { Minimum = 0, Maximum = 1000, SmallChange = 10, LargeChange = 100, Value = 500, Dock = DockStyle.Fill, Height = 30, Margin = new Padding(0, 2, 0, 0) };
        scrubText = new Label { AutoSize = true, ForeColor = Theme.SectionText, Margin = new Padding(6, 7, 0, 0) };
        var scrubWord = DialogLayout.Between("相机在弧线上的位置");
        scrubWord.Margin = new Padding(0, 7, 6, 0);
        // 镜头远近: the inset's camera nearer, 1 to 12 times, about the pivot; the wheel over the inset does the same and
        // the slider follows it
        zoomBar = new QuietTrackBar { Minimum = 0, Maximum = 100, SmallChange = 2, LargeChange = 10, Value = 0, Width = 150, Height = 30, Margin = new Padding(0, 2, 0, 0) };
        zoomText = new Label { AutoSize = true, ForeColor = Theme.SectionText, Margin = new Padding(6, 7, 0, 0), Text = "1.0×" };
        var zoomWord = DialogLayout.Between("镜头远近");
        zoomWord.Margin = new Padding(18, 7, 6, 0);
        zoomBar.ValueChanged += (_, _) =>
        {
            float z = ZoomOf(zoomBar.Value);
            zoomText.Text = $"{z:0.0}×";
            if (!zoomSync) view.SetInsetZoom(z);
        };
        view.InsetZoomChanged += z =>
        {
            zoomSync = true;
            zoomBar.Value = Math.Clamp((int)Math.Round(100 * Math.Log(z) / Math.Log(ModelViewport.InsetZoomMost)), 0, 100);
            zoomText.Text = $"{z:0.0}×";
            zoomSync = false;
        };
        var scrubRow = new TableLayoutPanel { ColumnCount = 6, RowCount = 1, AutoSize = true, Dock = DockStyle.Fill, Margin = new Padding(0, 0, 8, 0) };
        scrubRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        scrubRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        scrubRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        scrubRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        scrubRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        scrubRow.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        scrubRow.Controls.Add(scrubWord, 0, 0);
        scrubRow.Controls.Add(scrubBar, 1, 0);
        scrubRow.Controls.Add(scrubText, 2, 0);
        scrubRow.Controls.Add(zoomWord, 3, 0);
        scrubRow.Controls.Add(zoomBar, 4, 0);
        scrubRow.Controls.Add(zoomText, 5, 0);

        // the numbers and buttons
        startBox = new NumberBox((decimal)-ModelArc.AngleLimit, (decimal)ModelArc.AngleLimit, 1, 1) { Width = 82, Margin = new Padding(2, 6, 2, 4) };
        endBox = new NumberBox((decimal)-ModelArc.AngleLimit, (decimal)ModelArc.AngleLimit, 1, 1) { Width = 82, Margin = new Padding(2, 6, 2, 4) };
        frameBox = new NumberBox(0, Math.Max(0, options.LastFrame), 0, 1) { Width = 82, Margin = new Padding(2, 6, 2, 4) };
        upright = DialogLayout.Button("轴竖直", () => SetArc(arc.WithAxis(Vector3.UnitY)));
        // the axis across the model (its −X): it lies along the track, its head on the lamp's side (the flashlight
        // above the head once the figure stands); tilted to look at
        laidButton = DialogLayout.Button("横躺", () => SetArc(arc.WithAxis(-Vector3.UnitX)));
        reset = DialogLayout.Button("复位", () => { SetArc(this.initial); SetScrub(0.5); });
        var startWord = DialogLayout.Between("起点");
        var endWord = DialogLayout.Between("终点");
        frameWord = DialogLayout.Between("动画帧");
        foreach (var l in new[] { startWord, endWord, frameWord }) l.Margin = new Padding(0, 10, 2, 0);
        endWord.Margin = new Padding(14, 10, 2, 0);
        frameWord.Margin = new Padding(18, 10, 2, 0);
        Label Degree() => new() { Text = "°", AutoSize = true, ForeColor = Theme.SectionText, Margin = new Padding(0, 10, 2, 0) };
        upright.Margin = new Padding(18, 3, 3, 3);
        var numbers = new FlowLayoutPanel { AutoSize = true, WrapContents = true, Dock = DockStyle.Fill, Margin = Padding.Empty, BackColor = Theme.Card };
        numbers.Controls.AddRange([startWord, startBox, Degree(), endWord, endBox, Degree(), upright, laidButton, reset, frameWord, frameBox]);
        frameWord.Visible = frameBox.Visible = options.Animated && options.LoadFrame is not null;
        frameBox.Show(frame);

        // the pivot typed in (model coordinates, centimetres); the words in the colours of the axes drawn at the pivot.
        // glTF: +Y up, the model faces +Z; seen from the front (looking toward −Z) +X is to the right — the model's own left
        var pivotWord = DialogLayout.Between("轴心 / cm");
        pivotWord.Margin = new Padding(0, 10, 4, 0);
        var pivotRow = new FlowLayoutPanel { AutoSize = true, WrapContents = true, Dock = DockStyle.Fill, Margin = Padding.Empty, BackColor = Theme.Card };
        pivotRow.Controls.Add(pivotWord);
        pivotBoxes = new NumberBox[3];
        string[] axisWords = ["X 左右", "Y 上下", "Z 前后"];
        Color[] axisInk = [Color.FromArgb(200, 30, 52), Color.FromArgb(48, 132, 0), Color.FromArgb(22, 98, 214)];
        for (int k = 0; k < 3; k++)
        {
            var word = DialogLayout.Between(axisWords[k]);
            word.ForeColor = axisInk[k];
            word.Font = DialogLayout.HeadFont;
            word.Margin = new Padding(k == 0 ? 2 : 12, 10, 2, 0);
            var box = new NumberBox(-100000, 100000, 1, 1) { Width = 82, Margin = new Padding(2, 6, 2, 4) };
            int axis = k;
            box.Committed += () =>
            {
                SetPivotPart(axis, box.Number);
                // the pivot typed in: the click's message (轴心就放在这层表面上) does not apply
                if (onceShown) ShowStatus(meshStatus, Theme.Muted);
            };
            pivotBoxes[k] = box;
            pivotRow.Controls.AddRange([word, box]);
        }
        centreButton = DialogLayout.Button("放回模型中心", () =>
        {
            if (mesh is not null) SetArc(arc.WithPivot(view.ModelCentre));
            if (onceShown) ShowStatus(meshStatus, Theme.Muted);
        });
        centreButton.Margin = new Padding(18, 3, 3, 3);
        centreButton.Enabled = false;
        var pivotHint = DialogLayout.Muted("正面看模型：+X 向右，是模型自己的左手边；+Y 向上；+Z 朝着看的人");
        pivotHint.Margin = new Padding(10, 10, 0, 0);
        pivotRow.Controls.AddRange([centreButton, pivotHint]);

        // the turn and its warnings
        info = new Label { AutoSize = true, ForeColor = Theme.SectionText, Font = DialogLayout.HeadFont, Margin = new Padding(0, 6, 10, 2) };
        warn = new Label { AutoSize = true, Margin = new Padding(0, 6, 10, 2) };
        how = new Label { AutoSize = true, ForeColor = Theme.SectionText, Margin = new Padding(0, 6, 0, 2) };
        var infoRow = new FlowLayoutPanel { AutoSize = true, WrapContents = true, Dock = DockStyle.Fill, Margin = Padding.Empty, BackColor = Theme.Card };
        infoRow.Controls.AddRange([info, warn, how]);
        status = new Label { AutoSize = true, ForeColor = Theme.Muted, Margin = new Padding(0, 4, 0, 2) };

        // the parts
        partsList = new ListView
        {
            View = System.Windows.Forms.View.Details, CheckBoxes = true, FullRowSelect = true, HeaderStyle = ColumnHeaderStyle.Nonclickable,
            BorderStyle = BorderStyle.FixedSingle, Dock = DockStyle.Fill, MultiSelect = false, HideSelection = true,
        };
        partsList.Columns.Add("部件", 150);
        partsList.Columns.Add("三角形", 72, HorizontalAlignment.Right);
        var partsHead = DialogLayout.Head("勾上的部件才画", top: 4);
        partsHead.Dock = DockStyle.Top;
        var partsPanel = new Panel { Width = 250, Dock = DockStyle.Fill, Margin = new Padding(0, 4, 0, 4), BackColor = Theme.Card };
        partsPanel.Controls.Add(partsList);
        partsPanel.Controls.Add(partsHead);

        table.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        table.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        table.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        for (int i = 0; i < 5; i++) table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        table.Controls.Add(title, 0, 0);
        table.SetColumnSpan(title, 2);
        table.Controls.Add(rule, 0, 1);
        table.SetColumnSpan(rule, 2);
        table.Controls.Add(view, 0, 2);
        table.Controls.Add(partsPanel, 1, 2);
        table.SetRowSpan(partsPanel, 6);
        table.Controls.Add(scrubRow, 0, 3);
        table.Controls.Add(numbers, 0, 4);
        table.Controls.Add(pivotRow, 0, 5);
        table.Controls.Add(infoRow, 0, 6);
        table.Controls.Add(status, 0, 7);
        void FitText()
        {
            int w = Math.Max(1, table.ClientSize.Width - table.Padding.Horizontal);
            foreach (var l in new[] { title, rule }) l.MaximumSize = new Size(Math.Max(1, w - l.Margin.Horizontal), 0);
            int left = Math.Max(1, w - partsPanel.Width - partsPanel.Margin.Horizontal);
            foreach (var l in new[] { status, warn, how, pivotHint }) l.MaximumSize = new Size(Math.Max(1, left - l.Margin.Horizontal), 0);
        }
        table.Resize += (_, _) => FitText();

        var cancel = DialogLayout.Button("取消", Close);
        cancel.DialogResult = DialogResult.Cancel;
        ok = DialogLayout.Primary("用这条弧线");
        ok.Click += (_, _) => Accept();
        ok.Enabled = false;
        Controls.Add(table);
        Controls.Add(DialogLayout.ButtonBar([], [cancel, ok]));
        CancelButton = cancel;

        view.Arc = arc;
        view.Scrub = 0.5;
        view.ArcEdited += a => { arc = a; ShowArc(); };
        view.PivotPicked += PivotPicked;
        scrubBar.Scroll += (_, _) => SetScrub(scrubBar.Value / 1000.0, fromBar: true);
        startBox.Committed += () => SetArc(arc.WithStart(startBox.Number));
        endBox.Committed += () => SetArc(arc.WithEnd(endBox.Number));
        frameBox.Committed += () => _ = ChangeFrame((int)frameBox.Value);
        partsList.ItemChecked += (_, e) => PartChecked(e.Item);
        ShowArc();
        CompleteLayout();
        HandleCreated += (_, _) =>
        {
            partsList.Columns[0].Width = DialogLayout.Px(this, 150);
            partsList.Columns[1].Width = DialogLayout.Px(this, 72);
        };
        Shown += (_, _) => _ = LoadMesh(meshPath, keepView: false);
    }

    // ---- for driving the window from code -----------------------------------------------------------------------
    internal ModelViewport View => view;
    internal QuietTrackBar ScrubBar => scrubBar;
    internal NumberBox StartBox => startBox;
    internal NumberBox EndBox => endBox;
    internal NumberBox FrameBox => frameBox;
    internal ListView PartsList => partsList;
    internal Button UprightButton => upright;
    internal Button LaidButton => laidButton;
    internal string HowText => how.Text;
    internal Button ResetButton => reset;
    internal Button CentreButton => centreButton;
    /// <summary>The pivot's X, Y, Z boxes (centimetres).</summary>
    internal IReadOnlyList<NumberBox> PivotBoxes => pivotBoxes;
    internal string InfoText => info.Text;
    internal string WarnText => warn.Text;
    internal string StatusText => status.Text;
    internal bool CanAccept => ok.Enabled;
    internal ModelArc CurrentArc => arc;
    internal bool MeshLoaded => mesh is not null && !loading;
    internal bool Loading => loading;
    internal DdMesh? LoadedMesh => mesh;
    internal int CurrentFrame => frame;
    internal bool FrameShown => frameBox.Visible;
    internal IReadOnlyCollection<string> HiddenNow => hidden;
    internal void AcceptNow() => Accept();

    // ---- the model ---------------------------------------------------------------------------------------------------
    async Task LoadMesh(string path, bool keepView)
    {
        loading = true;
        ShowStatus(keepView ? $"读第 {frame} 帧的模型……" : "读模型……", Theme.Muted);
        try
        {
            var m = await Task.Run(() => DdMesh.Read(path));
            if (IsDisposed) return;
            if (mesh is null)
            {
                // the first time: the parts hidden before, or those the file hides
                hidden.Clear();
                foreach (var p in m.Parts)
                    if (hiddenAtStart is not null ? hiddenAtStart.Contains(p.Name) : p.HiddenByDefault) hidden.Add(p.Name);
            }
            mesh = m;
            view.SetMesh(m, m.Parts.Select(p => !hidden.Contains(p.Name)).ToArray(), keepView);
            FillParts();
            FitPivotRanges();
            ShowArc();
            view.RenderNow();
            ok.Enabled = true;
            centreButton.Enabled = true;
            meshStatus = view.UsesOpenGl ? "" : $"显示：{view.RendererText}";       // said only when it is slow
            ShowStatus(meshStatus, Theme.Muted);
        }
        catch (DdMeshError e)
        {
            if (IsDisposed) return;
            ShowStatus("模型读不出来：" + e.Message, DialogLayout.Bad);
            ok.Enabled = mesh is not null;
        }
        finally { loading = false; }
    }

    void FillParts()
    {
        if (mesh is null) return;
        filling = true;
        try
        {
            partsList.BeginUpdate();
            partsList.Items.Clear();
            for (int i = 0; i < mesh.Parts.Length; i++)
            {
                var p = mesh.Parts[i];
                var item = new ListViewItem(p.Name.Length > 0 ? p.Name : $"#{i + 1}") { Tag = i, Checked = !hidden.Contains(p.Name) };
                item.SubItems.Add(p.Triangles.ToString("N0", CultureInfo.CurrentCulture));
                partsList.Items.Add(item);
            }
        }
        finally
        {
            partsList.EndUpdate();
            filling = false;
        }
    }

    /// <summary>A part's box ticked or not: every part of that name shown or left out (the result keeps names).</summary>
    void PartChecked(ListViewItem item)
    {
        if (filling || mesh is null || item.Tag is not int k || k >= mesh.Parts.Length) return;
        string name = mesh.Parts[k].Name;
        bool on = item.Checked;
        if (on) hidden.Remove(name); else hidden.Add(name);
        filling = true;
        try
        {
            foreach (ListViewItem other in partsList.Items)
                if (other.Tag is int j && j < mesh.Parts.Length && mesh.Parts[j].Name == name)
                {
                    if (other.Checked != on) other.Checked = on;
                    view.SetVisible(j, on);
                }
        }
        finally { filling = false; }
        view.RenderNow();
    }

    async Task ChangeFrame(int f)
    {
        if (options.LoadFrame is not { } load || f == frame || loading) return;
        frameBox.Enabled = false;
        ShowStatus($"读第 {f} 帧……", Theme.Muted);
        string? path = null, error = null;
        try { path = await Task.Run(() => load(f)); }
        catch (Exception e) { error = e.Message; }
        if (IsDisposed) return;
        frameBox.Enabled = true;
        if (path is null)
        {
            ShowStatus(error ?? $"第 {f} 帧读不出来", DialogLayout.Bad);
            frameBox.Show(frame);
            return;
        }
        frame = f;
        await LoadMesh(path, keepView: true);
    }

    // ---- the arc -----------------------------------------------------------------------------------------------------
    void SetArc(ModelArc a)
    {
        arc = a.Normalized();
        view.Arc = arc;
        view.RenderNow();
        ShowArc();
    }

    void SetScrub(double f, bool fromBar = false)
    {
        view.Scrub = f;
        if (!fromBar) scrubBar.Value = Math.Clamp((int)Math.Round(f * 1000), scrubBar.Minimum, scrubBar.Maximum);
        view.RenderNow();
        ShowScrub();
    }

    static float Part(Vector3 v, int k) => k == 0 ? v.X : k == 1 ? v.Y : v.Z;

    /// <summary>A pivot box typed in (Enter, or leaving the box): that coordinate of the pivot, in centimetres; the
    /// others and the rest of the arc stay as they are.</summary>
    void SetPivotPart(int k, double cm)
    {
        if (!double.IsFinite(cm)) return;
        var p = arc.Pivot;
        float m = (float)(cm / 100.0);
        p = k switch { 0 => p with { X = m }, 1 => p with { Y = m }, _ => p with { Z = m } };
        SetArc(arc.WithPivot(p));
    }

    /// <summary>What the pivot boxes take: the box round the whole model widened by its size each way (the largest of
    /// its three sides), and the pivot where it is now, to a tenth of a centimetre outward.</summary>
    void FitPivotRanges()
    {
        if (mesh is null) return;
        var (lo, hi) = mesh.Box(null);
        var size = hi - lo;
        float reach = Math.Max(0.01f, Math.Max(size.X, Math.Max(size.Y, size.Z)));
        for (int k = 0; k < 3; k++)
        {
            double now = Part(arc.Pivot, k) * 100.0;
            double a = Math.Min((Part(lo, k) - reach) * 100.0, now), b = Math.Max((Part(hi, k) + reach) * 100.0, now);
            var box = pivotBoxes[k];
            decimal min = (decimal)Math.Floor(a * 10) / 10, max = (decimal)Math.Ceiling(b * 10) / 10;
            if (min > box.Maximum) { box.Maximum = max; box.Minimum = min; }
            else { box.Minimum = min; box.Maximum = max; }
        }
    }

    /// <summary>A click on the model set the pivot: on an open mesh (the line of sight met it once) say so.</summary>
    void PivotPicked(int hits)
    {
        if (hits == 1)
        {
            ShowStatus("这条视线只碰到模型的一层表面，轴心就放在这层表面上；可以在“轴心”框里再改。", Theme.DotOrange);
            onceShown = true;
        }
        else if (onceShown) ShowStatus(meshStatus, Theme.Muted);
    }

    void ShowArc()
    {
        startBox.Show(arc.StartDeg);
        endBox.Show(arc.EndDeg);
        for (int k = 0; k < 3; k++) pivotBoxes[k].Show(Part(arc.Pivot, k) * 100.0);
        double span = arc.SpanDeg;
        // the angle only: the eyes' span (about 20° at 50 cm) changes with the carrier range and the viewing distance
        string n = span.ToString("0.#", CultureInfo.InvariantCulture);
        info.Text = $"转角 {n}°";
        if (span > 60) { warn.Text = "超过 60°：越来越糊"; warn.ForeColor = DialogLayout.Bad; }
        else if (span > 40) { warn.Text = "超过 40°：超出推荐范围"; warn.ForeColor = Theme.DotOrange; }
        else warn.Text = "";
        warn.Visible = warn.Text.Length > 0;
        how.Text = arc.HeadSide switch { 0 => TurnHow, > 0 => LaidHow, _ => LaidFeetHow };
        ShowScrub();
    }

    /// <summary>How the picture is looked at with this arc (the engine's model3d.arc.head_side decides).</summary>
    internal const string TurnHow = "看法：左右转盘", LaidHow = "看法：人物横躺，把盘转到人物头朝上，手电放在头顶上方，上下俯仰盘面",
                          LaidFeetHow = "看法：人物横躺、头朝手电的另一头，把盘转到人物头朝上，手电放在脚下方，上下俯仰盘面。点“横躺”换成手电在头顶";

    void ShowScrub() => scrubText.Text = $"t = {view.ScrubDeg.ToString("0.0", CultureInfo.InvariantCulture)}°";

    void ShowStatus(string text, Color colour)
    {
        status.ForeColor = colour;
        status.Text = text;
        onceShown = false;
    }

    void Accept()
    {
        if (!ok.Enabled || mesh is null) return;
        var names = mesh.Parts.Select(p => p.Name).Where(hidden.Contains).Distinct(StringComparer.Ordinal).ToArray();
        Result = new ModelArcChoice(arc, names, options.Animated && options.LoadFrame is not null ? frame : null);
        DialogResult = DialogResult.OK;
        Close();
    }
}
