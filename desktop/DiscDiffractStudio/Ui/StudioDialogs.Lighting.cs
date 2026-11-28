// 选光照: how a 3D model object is lit when its views are drawn (the engine's model3d/lighting.py and command
// model_lighting). The lights either turn with each view's camera (跟随镜头, the default three) or stay fixed on the
// model (固定在模型上); each is a directional light with a brightness (no radius); the ambient light, how dark the
// shadowed side is drawn, and 投影 (cast shadows).
//
//   Task<LightingPick?> StudioDialogs.PickLighting(IStudioHost host, int index, string name, ModelLighting current,
//                                                  ModelDrawing? drawing, string meshPath, string[]? hidden, ModelArc arc)
//
// The left pane is the model with its lights (dragged round it with the mouse), drawn at once in the two levels the
// drawing uses (no cast shadows there); the right pane is the engine's middle view as it would be written, drawn again
// when a change is let go (cast shadows included). Returns null when cancelled or nothing changed; the caller makes the
// change (update_object {"model": {"lighting": ...}}), as it does for 选画法….
using System.Drawing.Imaging;
using System.Globalization;
using System.Numerics;
using System.Runtime.InteropServices;
using System.Text.Json.Nodes;
using DiscDiffractStudio.Canvas;
using DiscDiffractStudio.Engine;
using DiscDiffractStudio.Model;

namespace DiscDiffractStudio.Ui;

public static partial class StudioDialogs
{
    /// <summary>选光照 (see the top of this file).</summary>
    public static async Task<LightingPick?> PickLighting(IStudioHost host, int index, string name, ModelLighting current, ModelDrawing? drawing,
                                                        string meshPath, string[]? hidden, ModelArc arc)
    {
        using var dlg = new LightingDialog(host, index, name, current, drawing, meshPath, hidden, arc);
        var answer = await DialogServices.Show(dlg, host.Window);
        return answer == DialogResult.OK && dlg.Changed ? new LightingPick(dlg.Chosen) : null;
    }
}

/// <summary>What 选光照 hands back when the lighting changed.</summary>
public sealed record LightingPick(ModelLighting Lighting);

/// <summary>A 3D model object's lighting (its "model"."lighting", model3d/lighting.py); no key is the default: the three
/// lights that turn with the camera, ambient 0.30.</summary>
public sealed class ModelLighting
{
    public const int Most = 4;
    public string Mode = Camera;                         // Camera or Fixed
    public readonly List<Lamp> Lights = [];
    public double Ambient = 0.3;
    public double? ShadowSide;                           // null: per material, at most 0.8 of the lit side
    public bool CastShadows;
    public const string Camera = "camera", Fixed = "model";

    /// <summary>One directional light: az from straight ahead toward the right, el above, in the mode's frame.</summary>
    public sealed record Lamp(double Az, double El, double Power);

    /// <summary>The engine's render.RIG written as angles (lighting.default()).</summary>
    public static ModelLighting Default()
    {
        var l = new ModelLighting();
        l.Lights.AddRange([new Lamp(-32.74, 33.46, 3.0), new Lamp(49.09, 5.75, 1.2), new Lamp(180.0, 36.87, 1.5)]);
        return l;
    }

    public ModelLighting Copy()
    {
        var l = new ModelLighting { Mode = Mode, Ambient = Ambient, ShadowSide = ShadowSide, CastShadows = CastShadows };
        l.Lights.AddRange(Lights);
        return l;
    }

    public bool IsDefault
    {
        get
        {
            var d = Default();
            return Mode == Camera && !CastShadows && ShadowSide is null && Math.Abs(Ambient - d.Ambient) < 1e-9 && Lights.Count == d.Lights.Count
                   && Lights.Zip(d.Lights).All(p => Math.Abs(p.First.Az - p.Second.Az) < 0.01 && Math.Abs(p.First.El - p.Second.El) < 0.01
                                                    && Math.Abs(p.First.Power - p.Second.Power) < 1e-6);
        }
    }

    /// <summary>An object's lighting (its "model", else what it was made with); the default when it has none.</summary>
    public static ModelLighting Of(JsonObject? obj) =>
        FromJson((obj?["model"] as JsonObject)?["lighting"]) ?? FromJson(((obj?["source"] as JsonObject)?["model"] as JsonObject)?["lighting"]) ?? Default();

    public static ModelLighting? FromJson(JsonNode? node)
    {
        if (node is not JsonObject o) return null;
        var l = new ModelLighting { Mode = Reply.S(o["mode"]) == Fixed ? Fixed : Camera, Ambient = Reply.D(o["ambient"]) ?? 0.3,
                                    ShadowSide = Reply.D(o["shadow_side"]), CastShadows = Reply.B(o["cast_shadows"]) };
        if (o["lights"] is JsonArray a)
            foreach (var x in a.OfType<JsonObject>().Take(Most))
                l.Lights.Add(new Lamp(Reply.D(x["az"]) ?? 0, Reply.D(x["el"]) ?? 0, Reply.D(x["power"]) ?? 1));
        return l;
    }

    /// <summary>The lighting as the engine takes it; null for the default (written as nothing).</summary>
    public JsonObject? ToJson() => IsDefault ? null : Full();

    /// <summary>The lighting written out in full (the default too).</summary>
    public JsonObject Full()
    {
        var lights = new JsonArray();
        foreach (var x in Lights)
            lights.Add(new JsonObject { ["az"] = Math.Round(x.Az, 2), ["el"] = Math.Round(x.El, 2), ["power"] = Math.Round(x.Power, 3) });
        return new JsonObject
        {
            ["mode"] = Mode, ["lights"] = lights, ["ambient"] = Math.Round(Ambient, 3),
            ["shadow_side"] = ShadowSide is double s ? Math.Round(s, 3) : null, ["cast_shadows"] = CastShadows,
        };
    }

    /// <summary>The same lighting (as written)?</summary>
    public bool SameAs(ModelLighting other) => (ToJson()?.ToJsonString() ?? "default") == (other.ToJson()?.ToJsonString() ?? "default");

    /// <summary>The lighting in words, as the property panel says it (lighting.words).</summary>
    public string Words()
    {
        if (IsDefault) return "跟随镜头，默认三盏灯";
        int on = Lights.Count(x => x.Power > 0);
        var s = (Mode == Camera ? "跟随镜头" : "固定在模型上") + $"，{on} 盏灯";
        if (CastShadows) s += "，投影";
        if (ShadowSide is double v) s += "，背光面 " + v.ToString("0.00", CultureInfo.InvariantCulture);
        return s;
    }

    /// <summary>(x, y, z) of a direction: x = sin(az) cos(el), y = sin(el), z = cos(az) cos(el).</summary>
    public static Vector3 Unit(double az, double el)
    {
        double a = az * Math.PI / 180, e = el * Math.PI / 180;
        return new Vector3((float)(Math.Sin(a) * Math.Cos(e)), (float)Math.Sin(e), (float)(Math.Cos(a) * Math.Cos(e)));
    }

    /// <summary>(az, el) in degrees of a direction.</summary>
    public static (double Az, double El) Angles(Vector3 d)
    {
        if (d.LengthSquared() < 1e-12f) return (0, 0);
        d = Vector3.Normalize(d);
        return (Math.Atan2(d.X, d.Z) * 180 / Math.PI, Math.Asin(Math.Clamp(d.Y, -1f, 1f)) * 180 / Math.PI);
    }
}

/// <summary>The 选光照 window.</summary>
internal sealed class LightingDialog : DialogForm
{
    readonly IStudioHost host;
    readonly int index;
    readonly ModelLighting current;
    readonly ModelDrawing? drawing;
    readonly string meshPath;
    readonly HashSet<string> hidden;
    readonly ModelArc arc;
    readonly ModelLighting edit;
    readonly ModelViewport view;
    readonly LightingPreview preview;
    readonly RadioButton cameraRadio, fixedRadio;
    readonly CheckBox sideBox;
    readonly List<RadioButton> lampButtons = [];
    readonly FlowLayoutPanel lampRow;
    readonly Button addButton, removeButton, defaultButton;
    readonly NumberBox azBox, elBox, powerBox, ambientBox, sideValue;
    readonly CheckBox shadowsBox;
    readonly Label status, modeNote, lampWord;
    readonly PrimaryButton ok;
    // the middle camera's frame in the model's axes (lights that turn with the camera are given in it): from the arc
    // at first, the engine's own once it answers
    Vector3 right = Vector3.UnitX, up = Vector3.UnitY, back = Vector3.UnitZ;
    int selected;
    bool filling, asking, again;

    public ModelLighting Chosen { get; private set; }
    public bool Changed => !Chosen.SameAs(current);

    public LightingDialog(IStudioHost host, int index, string name, ModelLighting current, ModelDrawing? drawing, string meshPath,
                          string[]? hiddenParts, ModelArc arc) : base("选光照", 1180, 880)
    {
        this.host = host;
        this.index = index;
        this.current = current;
        this.drawing = drawing;
        this.meshPath = meshPath;
        this.arc = arc.Normalized();
        hidden = new HashSet<string>(hiddenParts ?? [], StringComparer.Ordinal);
        edit = current.Copy();
        Chosen = current;
        MaximizeBox = true;
        MinimumSize = new Size(860, 640);
        ArcFrame();

        var table = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 2, Padding = new Padding(16, 12, 16, 6), BackColor = Theme.Card };
        var title = DialogLayout.Title($"“{name}”：选光照");
        var rule = DialogLayout.Muted("拖彩色的圆点摆灯，灯绕着模型转；左键拖空白处转视角，滚轮缩放，右键拖动平移。左边按画法的明暗即时显示受光面和背光面，不带投影；"
                                      + "右边松手后更新，带投影。画面会自动曝光：亮度只看灯和灯、灯和环境光之间的比。", bottom: 4);
        cameraRadio = Radio("跟随镜头");
        fixedRadio = Radio("固定在模型上");
        modeNote = DialogLayout.Muted("", bottom: 0);
        modeNote.Margin = new Padding(8, 6, 0, 0);
        var modeRow = Flow(DialogLayout.RowLabel("光照方式", Lang.English ? 120 : 76), cameraRadio, fixedRadio, modeNote);

        view = new ModelViewport { Dock = DockStyle.Fill, Margin = new Padding(0, 4, 8, 4) };
        preview = new LightingPreview { Dock = DockStyle.Fill, Margin = new Padding(0, 4, 0, 4) };
        var previewCaption = DialogLayout.Muted("要刻到盘上的中间视角", bottom: 2);

        lampWord = DialogLayout.RowLabel("灯", Lang.English ? 120 : 76);
        lampRow = Flow(lampWord);
        addButton = DialogLayout.Button("加一盏", AddLamp);
        removeButton = DialogLayout.Button("删掉这盏", RemoveLamp);
        defaultButton = DialogLayout.Button("恢复默认", RestoreDefault);
        var buttonsRow = Flow(addButton, removeButton, defaultButton);

        azBox = new NumberBox(-180, 180, 1, 5) { Width = 82, Margin = new Padding(2, 6, 2, 4) };
        elBox = new NumberBox(-90, 90, 1, 5) { Width = 82, Margin = new Padding(2, 6, 2, 4) };
        powerBox = new NumberBox(0, 20, 2, 0.1m) { Width = 82, Margin = new Padding(2, 6, 2, 4) };
        var lampNumbers = Flow(DialogLayout.RowLabel("这盏灯", Lang.English ? 120 : 76), Between("水平角"), azBox, Degree(), Between("仰角"), elBox, Degree(),
                               Between("亮度"), powerBox);
        ambientBox = new NumberBox(0, 3, 2, 0.05m) { Width = 82, Margin = new Padding(2, 6, 2, 4) };
        sideBox = new CheckBox { Text = "背光面亮度自己定", AutoSize = true, Margin = new Padding(18, 9, 2, 0) };
        sideValue = new NumberBox(0, 1, 2, 0.05m) { Width = 82, Margin = new Padding(2, 6, 2, 4) };
        shadowsBox = new CheckBox { Text = "投影", AutoSize = true, Margin = new Padding(18, 9, 2, 0) };
        var overall = Flow(DialogLayout.RowLabel("整体", Lang.English ? 120 : 76), Between("环境光"), ambientBox, sideBox, sideValue, shadowsBox);
        var sideNote = DialogLayout.Muted("背光面亮度：背光处有受光处的几成亮，0 到 1；只对“贴图原色两档明暗”和“白灰黑三档”起作用（别的画法下灰着），不勾时按材质自己算，最多 0.8。投影：被挡住的地方照不到灯。", bottom: 2);
        status = new Label { AutoSize = true, ForeColor = Theme.Muted, Margin = new Padding(0, 4, 0, 2) };

        table.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 58));
        table.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 42));
        table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        table.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        for (int i = 0; i < 6; i++) table.RowStyles.Add(new RowStyle(SizeType.AutoSize));
        int row = 0;
        foreach (var wide in new Control[] { title, rule, modeRow })
        {
            table.Controls.Add(wide, 0, row++);
            table.SetColumnSpan(wide, 2);
        }
        table.Controls.Add(new Label { AutoSize = true, Margin = Padding.Empty }, 0, row);
        table.Controls.Add(previewCaption, 1, row++);
        table.Controls.Add(view, 0, row);
        table.Controls.Add(preview, 1, row++);
        foreach (var wide in new Control[] { lampRow, buttonsRow, lampNumbers, overall, sideNote, status })
        {
            table.Controls.Add(wide, 0, row++);
            table.SetColumnSpan(wide, 2);
        }
        void FitText()
        {
            int w = Math.Max(1, table.ClientSize.Width - table.Padding.Horizontal);
            foreach (var l in new[] { title, rule, sideNote, status }) l.MaximumSize = new Size(Math.Max(1, w - l.Margin.Horizontal), 0);
            modeNote.MaximumSize = new Size(Math.Max(1, w / 2), 0);
        }
        table.Resize += (_, _) => FitText();

        var cancel = DialogLayout.Button("取消", Close);
        cancel.DialogResult = DialogResult.Cancel;
        ok = DialogLayout.Primary("确定");
        ok.Click += (_, _) => Accept();
        Controls.Add(table);
        Controls.Add(DialogLayout.ButtonBar([], [cancel, ok]));
        CancelButton = cancel;
        ActiveControl = ok;

        view.Arc = this.arc;
        view.Scrub = 0.5;
        view.Lights = new ModelViewport.ViewLights();
        view.LightPicked += i => { selected = i; ShowLamps(); };
        view.LightDragged += Dragged;
        view.LightReleased += i => { ShowLamps(); _ = Ask(); };
        cameraRadio.CheckedChanged += (_, _) => { if (!filling && cameraRadio.Checked) SetMode(ModelLighting.Camera); };
        fixedRadio.CheckedChanged += (_, _) => { if (!filling && fixedRadio.Checked) SetMode(ModelLighting.Fixed); };
        azBox.Committed += () => SetLamp(az: azBox.Number);
        elBox.Committed += () => SetLamp(el: elBox.Number);
        powerBox.Committed += () => SetLamp(power: powerBox.Number);
        ambientBox.Committed += () => { edit.Ambient = ambientBox.Number; Changed_(); };
        sideBox.CheckedChanged += (_, _) =>
        {
            if (filling) return;
            edit.ShadowSide = sideBox.Checked ? sideValue.Number : null;
            Changed_();
        };
        sideValue.Committed += () =>
        {
            if (!sideBox.Checked) return;
            edit.ShadowSide = sideValue.Number;
            Changed_();
        };
        shadowsBox.CheckedChanged += (_, _) =>
        {
            if (filling) return;
            edit.CastShadows = shadowsBox.Checked;
            Changed_();
        };
        FormClosed += (_, _) => preview.SetPicture(null);
        selected = edit.Lights.Count > 0 ? 0 : -1;
        ShowAll();
        ShowStatus("读模型……", Theme.Muted);
        CompleteLayout();
        Shown += (_, _) => { _ = LoadMesh(); _ = Ask(); };
    }

    static RadioButton Radio(string text) => new() { Text = text, AutoSize = true, Margin = new Padding(0, 6, 18, 1) };

    static Label Between(string text)
    {
        var l = DialogLayout.Between(text);
        l.Margin = new Padding(10, 10, 2, 0);
        return l;
    }

    static Label Degree() => new() { Text = "°", AutoSize = true, ForeColor = Theme.SectionText, Margin = new Padding(0, 10, 2, 0) };

    static FlowLayoutPanel Flow(params Control[] cs)
    {
        var f = new FlowLayoutPanel { AutoSize = true, WrapContents = true, Dock = DockStyle.Fill, Margin = Padding.Empty, BackColor = Theme.Card };
        f.Controls.AddRange(cs);
        return f;
    }

    // ---- for driving the window from code -----------------------------------------------------------------------
    internal ModelViewport View => view;
    internal LightingPreview Preview => preview;
    internal RadioButton CameraRadio => cameraRadio;
    internal RadioButton FixedRadio => fixedRadio;
    internal IReadOnlyList<RadioButton> LampButtons => lampButtons;
    internal Button AddButton => addButton;
    internal Button RemoveButton => removeButton;
    internal Button DefaultButton => defaultButton;
    internal NumberBox AzBox => azBox;
    internal NumberBox ElBox => elBox;
    internal NumberBox PowerBox => powerBox;
    internal NumberBox AmbientBox => ambientBox;
    internal CheckBox SideBox => sideBox;
    internal NumberBox SideValue => sideValue;
    internal CheckBox ShadowsBox => shadowsBox;
    internal Button OkButton => ok;
    internal string StatusText => status.Text;
    internal ModelLighting Editing => edit;
    internal int Selected => selected;
    internal bool MeshLoaded { get; private set; }
    /// <summary>The engine's pictures had: how many, and the last one's seconds.</summary>
    internal int Pictures { get; private set; }
    internal double EngineSeconds { get; private set; }
    internal bool Asking => asking || again;
    internal bool Failed { get; private set; }

    // ---- the frame lights that turn with the camera are given in ------------------------------------------------------
    void ArcFrame()
    {
        var b = arc.Direction(arc.MidDeg);
        var u = arc.FigureUp;                                           // the engine's lighting.camera_frame (laid: the head)
        var r = Vector3.Cross(u, b);
        if (r.LengthSquared() < 1e-12f || b.LengthSquared() < 1e-12f) return;
        (right, up, back) = (Vector3.Normalize(r), Vector3.Normalize(Vector3.Cross(b, r)), Vector3.Normalize(b));
    }

    /// <summary>A light's direction in the model's axes (toward the light).</summary>
    Vector3 ModelDir(ModelLighting.Lamp x, string mode)
    {
        var d = ModelLighting.Unit(x.Az, x.El);
        return mode == ModelLighting.Fixed ? d : Vector3.Normalize(d.X * right + d.Y * up + d.Z * back);
    }

    /// <summary>A direction in the model's axes as az / el in the frame of `mode`.</summary>
    (double Az, double El) InMode(Vector3 d, string mode) =>
        ModelLighting.Angles(mode == ModelLighting.Fixed ? d : new Vector3(Vector3.Dot(d, right), Vector3.Dot(d, up), Vector3.Dot(d, back)));

    static double R1(double v) => Math.Round(v, 1);

    // ---- the model -----------------------------------------------------------------------------------------------------
    async Task LoadMesh()
    {
        try
        {
            var m = await Task.Run(() => DdMesh.Read(meshPath));
            if (IsDisposed) return;
            view.SetMesh(m, m.Parts.Select(p => !hidden.Contains(p.Name)).ToArray());
            // seen from where the arc's middle camera is, far enough back for the lights' handles round it
            view.LookAlong(arc.Direction(arc.MidDeg), arc.FigureUp);
            ShowView();
            MeshLoaded = true;
            ShowStatus(view.UsesOpenGl ? "" : $"显示：{view.RendererText}", Theme.Muted);     // said only when it is slow
        }
        catch (Exception e) when (e is DdMeshError or IOException or UnauthorizedAccessException)
        {
            if (IsDisposed) return;
            ShowStatus("模型读不出来：" + e.Message, DialogLayout.Bad);
        }
    }

    // ---- what the window shows ----------------------------------------------------------------------------------------
    void ShowAll()
    {
        filling = true;
        try
        {
            cameraRadio.Checked = edit.Mode == ModelLighting.Camera;
            fixedRadio.Checked = edit.Mode == ModelLighting.Fixed;
            modeNote.Text = edit.Mode == ModelLighting.Camera
                ? "灯跟着每个视角的相机转：左右看时光影在人物身上挪动，每个视角一样亮。"
                : "灯钉在模型上：左右看时光影留在人物身上不动，像真东西在一盏不动的灯下。";
            ambientBox.Show(edit.Ambient);
            sideBox.Checked = edit.ShadowSide is not null;
            sideValue.Show(edit.ShadowSide ?? 0.8);
            // the backlit side's share counts only for the two drawings with lit and shadow tones
            bool toned = drawing is { Tone: ModelDrawing.Texture2 or ModelDrawing.Flat3 };
            sideBox.Enabled = toned;
            sideValue.Enabled = toned && edit.ShadowSide is not null;
            shadowsBox.Checked = edit.CastShadows;
        }
        finally { filling = false; }
        ShowLamps();
        ShowView();
    }

    void ShowLamps()
    {
        filling = true;
        try
        {
            if (selected >= edit.Lights.Count) selected = edit.Lights.Count - 1;
            if (lampButtons.Count != edit.Lights.Count)
            {
                foreach (var b in lampButtons) { lampRow.Controls.Remove(b); b.Dispose(); }
                lampButtons.Clear();
                for (int i = 0; i < edit.Lights.Count; i++)
                {
                    int k = i;
                    var b = new RadioButton
                    {
                        Text = $"灯 {i + 1}", AutoSize = true, Margin = new Padding(0, 6, 14, 1), Image = Swatch(ModelViewport.LightColours[i]),
                        ImageAlign = ContentAlignment.MiddleLeft, TextImageRelation = TextImageRelation.ImageBeforeText,
                    };
                    b.CheckedChanged += (_, _) =>
                    {
                        if (filling || !b.Checked) return;
                        selected = k;
                        ShowLamps();
                    };
                    lampButtons.Add(b);
                    lampRow.Controls.Add(b);
                }
            }
            for (int i = 0; i < lampButtons.Count; i++) lampButtons[i].Checked = i == selected;
            bool any = selected >= 0;
            azBox.Enabled = elBox.Enabled = powerBox.Enabled = removeButton.Enabled = any;
            addButton.Enabled = edit.Lights.Count < ModelLighting.Most;
            if (any)
            {
                var x = edit.Lights[selected];
                azBox.Show(x.Az);
                elBox.Show(x.El);
                powerBox.Show(x.Power);
            }
        }
        finally { filling = false; }
        if (view.Lights is { } vl) vl.Selected = selected;
        view.RequestRedraw();
    }

    static Bitmap Swatch(Color c)
    {
        var b = new Bitmap(14, 14);
        using var g = Graphics.FromImage(b);
        g.Clear(Color.Transparent);
        using var br = new SolidBrush(c);
        g.FillEllipse(br, 1, 1, 12, 12);
        using var pen = new Pen(Color.FromArgb(40, 40, 40));
        g.DrawEllipse(pen, 1, 1, 12, 12);
        return b;
    }

    void ShowView()
    {
        var vl = view.Lights ?? new ModelViewport.ViewLights();
        vl.Lights.Clear();
        foreach (var x in edit.Lights) vl.Lights.Add((ModelDir(x, edit.Mode), (float)x.Power));
        vl.Selected = selected;
        vl.Ambient = (float)edit.Ambient;
        vl.Toon = drawing is { Tone: ModelDrawing.Texture2 or ModelDrawing.Flat3 };
        vl.Shadow = (float)(edit.ShadowSide ?? 0.8);
        view.Lights = vl;
    }

    void ShowStatus(string text, Color colour)
    {
        status.ForeColor = colour;
        status.Text = text;
    }

    // ---- changes ---------------------------------------------------------------------------------------------------
    /// <summary>A light dragged in the view (its direction in the model's axes): its angles follow at once.</summary>
    void Dragged(int i, Vector3 d)
    {
        if (i < 0 || i >= edit.Lights.Count) return;
        var (az, el) = InMode(d, edit.Mode);
        edit.Lights[i] = edit.Lights[i] with { Az = R1(az), El = R1(el) };
        selected = i;
        filling = true;
        try
        {
            azBox.Show(edit.Lights[i].Az);
            elBox.Show(edit.Lights[i].El);
        }
        finally { filling = false; }
    }

    void SetLamp(double? az = null, double? el = null, double? power = null)
    {
        if (filling || selected < 0 || selected >= edit.Lights.Count) return;
        var x = edit.Lights[selected];
        edit.Lights[selected] = x with { Az = az ?? x.Az, El = el ?? x.El, Power = power ?? x.Power };
        Changed_();
    }

    /// <summary>The other mode: every light keeps where it is for the middle view (its angles are given anew).</summary>
    void SetMode(string mode)
    {
        if (mode == edit.Mode) return;
        for (int i = 0; i < edit.Lights.Count; i++)
        {
            var (az, el) = InMode(ModelDir(edit.Lights[i], edit.Mode), mode);
            edit.Lights[i] = edit.Lights[i] with { Az = R1(az), El = R1(el) };
        }
        edit.Mode = mode;
        Changed_();
    }

    void AddLamp()
    {
        if (edit.Lights.Count >= ModelLighting.Most) return;
        edit.Lights.Add(new ModelLighting.Lamp(30, 30, 1.0));
        selected = edit.Lights.Count - 1;
        Changed_();
    }

    void RemoveLamp()
    {
        if (selected < 0 || selected >= edit.Lights.Count) return;
        edit.Lights.RemoveAt(selected);
        selected = Math.Min(selected, edit.Lights.Count - 1);
        Changed_();
    }

    void RestoreDefault()
    {
        var d = ModelLighting.Default();
        edit.Mode = d.Mode;
        edit.Lights.Clear();
        edit.Lights.AddRange(d.Lights);
        edit.Ambient = d.Ambient;
        edit.ShadowSide = null;
        edit.CastShadows = false;
        selected = 0;
        Changed_();
    }

    void Changed_()
    {
        ShowAll();
        _ = Ask();
    }

    // ---- the engine's picture -------------------------------------------------------------------------------------------
    /// <summary>The middle view under the lighting being edited, from the engine (a change while one is being drawn: drawn
    /// again once it is back, with the latest lighting).</summary>
    async Task Ask()
    {
        if (asking)
        {
            again = true;
            return;
        }
        asking = true;
        try
        {
            do
            {
                again = false;
                // (written out in full: "lighting": null would be the object's own)
                var answer = await EngineCalls.Call(host, "model_lighting", new JsonObject { ["index"] = index, ["lighting"] = edit.Full() }) as JsonObject;
                if (IsDisposed) return;
                string file = Reply.S(answer?["file"]) ?? throw new EngineError("引擎没有交回预览图。");
                var pic = await Task.Run(() => GreyPicture.Read(file));
                if (IsDisposed) return;
                preview.SetPicture(pic);
                Pictures++;
                EngineSeconds = Reply.D(answer!["seconds"]) ?? 0;
                if (answer["camera"] is JsonObject cam && V(cam["right"]) is { } r && V(cam["up"]) is { } u && V(cam["back"]) is { } b)
                {
                    bool moved = Vector3.Distance(r, right) + Vector3.Distance(u, up) + Vector3.Distance(b, back) > 1e-4f;
                    (right, up, back) = (r, u, b);
                    if (moved && edit.Mode == ModelLighting.Camera) ShowView();
                }
                Failed = false;
            } while (again && !IsDisposed);
        }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException or IOException or InvalidDataException or UnauthorizedAccessException)
        {
            if (IsDisposed) return;
            Failed = true;
            ShowStatus("预览画不出来：" + e.Message, DialogLayout.Bad);
        }
        finally { asking = false; }
    }

    static Vector3? V(JsonNode? n) =>
        n is JsonArray a && a.Count == 3 && Reply.D(a[0]) is double x && Reply.D(a[1]) is double y && Reply.D(a[2]) is double z
            ? new Vector3((float)x, (float)y, (float)z) : null;

    void Accept()
    {
        Chosen = edit.Copy();
        DialogResult = DialogResult.OK;
        Close();
    }
}

/// <summary>The engine's picture in 选光照, fitted to the pane (grey, light averaged when shrunk).</summary>
internal sealed class LightingPreview : Control
{
    Bitmap? shown;
    GreyPicture? picture;

    public LightingPreview()
    {
        SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
        BackColor = Color.FromArgb(0x10, 0x10, 0x10);
    }

    internal GreyPicture? Picture => picture;

    public void SetPicture(GreyPicture? p)
    {
        picture = p;
        shown?.Dispose();
        shown = p is null ? null : ToBitmap(p);
        Invalidate();
    }

    static Bitmap ToBitmap(GreyPicture p)
    {
        var b = new Bitmap(p.W, p.H, PixelFormat.Format24bppRgb);
        var data = b.LockBits(new Rectangle(0, 0, p.W, p.H), ImageLockMode.WriteOnly, PixelFormat.Format24bppRgb);
        try
        {
            var line = new byte[data.Stride];
            for (int y = 0; y < p.H; y++)
            {
                for (int x = 0; x < p.W; x++)
                {
                    byte g = p.Grey[y * p.W + x];
                    line[3 * x] = line[3 * x + 1] = line[3 * x + 2] = g;
                }
                Marshal.Copy(line, 0, data.Scan0 + y * data.Stride, data.Stride);
            }
        }
        finally { b.UnlockBits(data); }
        return b;
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.Clear(BackColor);
        if (shown is null)
        {
            TextRenderer.DrawText(g, Lang.T("正在画预览……"), Font, ClientRectangle, Color.FromArgb(160, 160, 160),
                                  TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.WordBreak);
            return;
        }
        float k = Math.Min(ClientSize.Width / (float)shown.Width, ClientSize.Height / (float)shown.Height);
        int w = Math.Max(1, (int)(shown.Width * k)), h = Math.Max(1, (int)(shown.Height * k));
        g.InterpolationMode = System.Drawing.Drawing2D.InterpolationMode.HighQualityBicubic;
        g.PixelOffsetMode = System.Drawing.Drawing2D.PixelOffsetMode.HighQuality;
        g.DrawImage(shown, (ClientSize.Width - w) / 2, (ClientSize.Height - h) / 2, w, h);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) shown?.Dispose();
        base.Dispose(disposing);
    }
}
