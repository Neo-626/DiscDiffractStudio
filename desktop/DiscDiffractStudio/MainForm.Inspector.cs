using System.Text.Json.Nodes;
using DiscDiffractStudio.Engine;
using DiscDiffractStudio.Model;
using DiscDiffractStudio.Ui;

namespace DiscDiffractStudio;

/// <summary>The property panel: every control is made once; showing another object only
/// sets values, Visible and Enabled (RefreshInspector).</summary>
public sealed partial class MainForm
{
    static readonly (int Turn, string Name)[] TurnNames = [(0, "原样"), (90, "顺时针转 90°"), (180, "转 180°"), (270, "逆时针转 90°")];
    static readonly (string Key, string Name)[] Auto =
        [("auto", "自动：上部不动"), ("auto:middle", "自动：中部不动"), ("auto:bottom", "自动：下部不动"), ("auto:whole", "自动：整幅对得最齐")];

    // the object page
    readonly Label layerName = new() { AutoSize = true, ForeColor = Theme.LayerName, Font = Theme.Bold, Margin = new Padding(0, 2, 0, 10) };
    readonly TextBox nameBox = new() { Margin = new Padding(0, 0, 0, 5) };
    readonly HintList hintList = new();
    readonly NumberBox xBox = new(-62, 62, 2, 0.1m), yBox = new(-62, 62, 2, 0.1m);
    readonly NumberBox wBox = new(2, 130, 1, 0.5m), hBox = new(2, 130, 1, 0.5m);
    readonly NumberBox arrowBox = new(0, 359.9m, 1, 1m) { WrapAngle = true };
    readonly CheckBox lockBox = new() { Text = "锁定比例", Checked = true, AutoSize = true, Margin = new Padding(0, 2, 0, 6) };
    readonly Button[] arrowButtons = new Button[4];
    Button turnButton = null!, cropButton = null!, uncropButton = null!;
    readonly Label facingNote = Note(""), cropNote = Note("");
    RadioButton[] effectRadios = [];
    readonly Label effectNote = Note(""), effectReason = Note("");
    readonly NumberBox countBox = new(2, 8, 0, 1), firstBox = new(0, 999999, 0, 1), lastBox = new(0, 999999, 0, 1);
    Control framesRow = null!;
    readonly Label framesNote = Note("");
    readonly ComboBox turnCombo = new QuietComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Margin = new Padding(0, 0, 0, 5) };
    readonly ComboBox rangeCombo = new QuietComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Margin = new Padding(0, 0, 0, 5) };
    readonly ComboBox convCombo = new QuietComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Margin = new Padding(0, 0, 6, 5) };
    readonly NumberBox convBox = new(-5, 5, 2, 0.05m) { Value = 0.3m };
    readonly Label convUnit = new() { Text = "mm", AutoSize = true, ForeColor = Theme.Muted, Margin = new Padding(2, 6, 0, 0) };
    readonly CheckBox maskBox = new() { Text = "遮边（平移后两侧各帧不一样的那一条不点亮）", AutoSize = true, Margin = new Padding(0, 4, 0, 4) };
    readonly Label convNote = Note("");
    readonly NumberBox depthBox3d = new(1, 30, 0, 1) { Value = 8 };
    readonly Label depthNote3d = Note("按自动估出的远近生成左眼、右眼两张图：画面中间那块在盘面上，近的浮出来，远的沉下去。数越大越立体，太大时前面东西的边上会拉丝。改了要重新计算两张图（几秒），会先问你。");
    Control depthRow3d = null!;
    readonly NumberBox eyeBox = new(20, 150, 0, 1) { Value = 50 };
    readonly Label eyeNote = Note("");
    Control turnRow = null!, rangeRow = null!, convRow = null!;
    readonly AdjustmentSlider brightSlider = new("brightness", "亮度 / %", 30, 100, 1, 0);
    AdjustPanel objectAdjust = null!, projectAdjust = null!;
    InspectorSection objectSection = null!, hintSection = null!, placeSection = null!, cropSection = null!, effectSection = null!,
                     brightSection = null!, adjustSection = null!, projectSection = null!, calSection = null!, projectAdjustSection = null!, helpSection = null!;
    readonly Label projectNote = Note(""), calNote = Note("");
    Panel inspectorScroll = null!;
    bool? objectPageShown;
    List<(string Key, string Name)> convOptions = [];
    List<(string Key, string Name)> rangeOptions = [];

    Control BuildInspector()
    {
        inspectorScroll = new Panel { BackColor = Theme.Inspector, Padding = new Padding(10), AutoScroll = true, Dock = DockStyle.Fill };
        var stack = new VerticalStack();
        stack.Controls.Add(layerName);

        // 对象
        objectSection = new InspectorSection("对象");
        objectSection.Body.Controls.Add(Caption("名字"));
        objectSection.Body.Controls.Add(nameBox);
        nameBox.KeyDown += (_, e) => { if (e.KeyCode == Keys.Enter) { e.SuppressKeyPress = true; ApplyName(); } };
        nameBox.Leave += (_, _) => ApplyName();
        stack.Controls.Add(objectSection);

        // 提示 (right under the object, so that it is seen without scrolling)
        hintSection = new InspectorSection("提示");
        hintSection.Body.Controls.Add(hintList);
        hintList.ActionClicked += row => _ = RunHintAction(row);
        stack.Controls.Add(hintSection);

        // 位置、大小、观看方向
        placeSection = new InspectorSection("位置、大小、观看方向");
        placeSection.Body.Controls.Add(Pair(Captioned("中心 X / mm", xBox), Captioned("中心 Y / mm", yBox)));
        placeSection.Body.Controls.Add(Pair(Captioned("宽 / mm", wBox), Captioned("高 / mm", hBox)));
        placeSection.Body.Controls.Add(lockBox);
        placeSection.Body.Controls.Add(Captioned("观看方向 / °（270 = 正放）", arrowBox));
        var arrowRow = new WrappingFlowPanel { BackColor = Theme.Card, Margin = new Padding(0, 4, 0, 2) };
        string[] arrowNames = ["正放", "指向盘心", "背向盘心", "沿圆周"];
        for (int i = 0; i < 4; i++)
        {
            var b = LayoutUi.Button(arrowNames[i], () => { }, null, tips);
            b.MinimumSize = new Size(62, 30);
            b.Click += (s, _) => { if (s is Button bb && bb.Tag is double a) PutArrow(a); };
            arrowButtons[i] = b;
            arrowRow.Controls.Add(b);
        }
        placeSection.Body.Controls.Add(arrowRow);
        var slotRow = new WrappingFlowPanel { BackColor = Theme.Card, Margin = new Padding(0, 2, 0, 2) };
        turnButton = LayoutUi.Button("画面转 90°", () => { if (Selected is int k) _ = TurnPicture(k, 90); },
                                     "箭头不动，画面在箭头下顺时针转 90°（宽高互换，裁剪跟着转）。点到画面里人的脚朝着箭头为止。", tips);
        slotRow.Controls.Add(turnButton);
        foreach (int slot in new[] { 12, 3, 6, 9 })
        {
            int s = slot;
            var b = LayoutUi.Button($"{s} 点", () => { if (Selected is int k) ToSlot(k, s); }, $"放到 {s} 点钟（大小和观看方向不变）", tips);
            b.MinimumSize = new Size(48, 30);
            slotRow.Controls.Add(b);
        }
        placeSection.Body.Controls.Add(slotRow);
        var sizeRow = new WrappingFlowPanel { BackColor = Theme.Card, Margin = new Padding(0, 2, 0, 2) };
        sizeRow.Controls.Add(LayoutUi.Button("原图比例", () => _ = ResetAspect(), "按画面里留下的那部分的形状，面积不变", tips));
        sizeRow.Controls.Add(LayoutUi.Button("铺满全盘", WholeDisc, "放在盘心，和能刻的范围一样大", tips));
        placeSection.Body.Controls.Add(sizeRow);
        placeSection.Body.Controls.Add(facingNote);
        xBox.Committed += ApplyPlace;
        yBox.Committed += ApplyPlace;
        wBox.Committed += () => ApplySize(true);
        hBox.Committed += () => ApplySize(false);
        arrowBox.Committed += ApplyArrow;
        tips.SetToolTip(arrowBox, Lang.T("箭头从图指向看图的人，从 3 点钟方向逆时针量；270 是正放（图的下边朝人）。输入 -90 或 450 也行，会换成 0 到 360 之间。"));
        stack.Controls.Add(placeSection);

        // 裁剪
        cropSection = new InspectorSection("裁剪");
        var cropRow = new WrappingFlowPanel { BackColor = Theme.Card };
        cropButton = LayoutUi.Button("裁剪…", () => { if (Selected is int k) StartCrop(k); }, "拖黄色的边和角，Enter 或双击完成，Esc 取消；双击盘面上的图也能进入", tips);
        uncropButton = LayoutUi.Button("恢复整张图", () => _ = ClearCrop(), "去掉裁剪，比例尺不变", tips);
        cropRow.Controls.Add(cropButton);
        cropRow.Controls.Add(uncropButton);
        cropSection.Body.Controls.Add(cropRow);
        cropSection.Body.Controls.Add(cropNote);
        stack.Controls.Add(cropSection);

        // 效果: always the same list; only the material's number of frames greys some
        effectSection = new InspectorSection("效果");
        var radios = new WrappingFlowPanel { BackColor = Theme.Card, Margin = new Padding(0, 0, 0, 2) };
        // 彩色 is marked experimental
        effectRadios = Geo.Effects.Select(p => new RadioButton { Text = p == "color" ? "彩色动画（实验性）" : p == "colorflip" ? "彩色两帧切换（实验性）" : Geo.EffectName(p), Tag = p, AutoSize = true, Margin = new Padding(0, 2, 12, 2) }).ToArray();
        foreach (var r in effectRadios)
        {
            r.CheckedChanged += (_, _) => { if (r.Checked && !loading) _ = ApplyEffect((string)r.Tag!); };
            radios.Controls.Add(r);
        }
        effectSection.Body.Controls.Add(radios);
        effectSection.Body.Controls.Add(effectNote);
        effectSection.Body.Controls.Add(effectReason);
        var frames = new FlowLayoutPanel { AutoSize = true, WrapContents = true, BackColor = Theme.Card, Margin = new Padding(0, 6, 0, 0) };
        foreach (var (box, w) in new[] { (countBox, 48), (firstBox, 70), (lastBox, 70) }) { box.Width = w; box.Margin = new Padding(2, 0, 4, 2); }
        frames.Controls.Add(new Label { Text = "取", AutoSize = true, Margin = new Padding(0, 5, 0, 0) });
        frames.Controls.Add(countBox);
        frames.Controls.Add(new Label { Text = "帧，从", AutoSize = true, Margin = new Padding(0, 5, 0, 0) });
        frames.Controls.Add(firstBox);
        frames.Controls.Add(new Label { Text = "到", AutoSize = true, Margin = new Padding(0, 5, 0, 0) });
        frames.Controls.Add(lastBox);
        var reframe = LayoutUi.Button("重新取帧", ApplyFrames, "按这里的帧数和起止重新从素材里取帧（可以撤销）", tips);
        frames.Controls.Add(reframe);
        pickFramesButton = LayoutUi.Button("自己选帧…", () => _ = ChooseFrames(), "播放素材，在时间轴下面的一排小图里一帧一帧地选（可以撤销）", tips);
        frames.Controls.Add(pickFramesButton);
        framesRow = frames;
        effectSection.Body.Controls.Add(Captioned("取帧", frames));
        effectSection.Body.Controls.Add(framesNote);
        foreach (var (_, name) in TurnNames) turnCombo.Items.Add(name);
        turnCombo.SelectionChangeCommitted += (_, _) => ApplyTurnCombo();
        turnRow = Captioned("画面方向（录屏横着存的选“顺时针转 90°”）", turnCombo);
        effectSection.Body.Controls.Add(turnRow);
        rangeCombo.SelectionChangeCommitted += (_, _) => ApplyRange();
        rangeRow = Captioned("载波范围", rangeCombo);
        effectSection.Body.Controls.Add(rangeRow);
        var conv = new FlowLayoutPanel { AutoSize = true, WrapContents = false, BackColor = Theme.Card, Margin = Padding.Empty };
        convCombo.Width = 170;
        convBox.Width = 70;
        conv.Controls.Add(convCombo);
        conv.Controls.Add(convBox);
        conv.Controls.Add(convUnit);
        convCombo.SelectionChangeCommitted += (_, _) => { ConvState(); ApplyConv(); };
        convBox.Committed += () => { if (ConvMode() == "mm") ApplyConv(); };
        tips.SetToolTip(convBox, Lang.T("只有选“每帧固定平移”时才用这个数。"));
        convRow = Captioned("会聚（把各帧对齐，让画面不糊）", conv);
        effectSection.Body.Controls.Add(convRow);
        effectSection.Body.Controls.Add(convNote);
        effectSection.Body.Controls.Add(maskBox);
        maskBox.CheckedChanged += (_, _) => { if (!loading && Selected is int k) _ = Edit(k, new JsonObject { ["mask_edges"] = maskBox.Checked }); };
        depthBox3d.Width = 70;
        depthRow3d = Captioned("立体感 / mm（一张照片估深度：画面前后一共多深）", depthBox3d);
        effectSection.Body.Controls.Add(depthRow3d);
        effectSection.Body.Controls.Add(depthNote3d);
        depthBox3d.Committed += ApplyDepth3d;
        eyeBox.Width = 70;
        effectSection.Body.Controls.Add(Captioned("观看距离 / cm（黑白动画、立体按这个距离设计）", eyeBox));
        effectSection.Body.Controls.Add(eyeNote);
        eyeBox.Committed += ApplyEye;
        stack.Controls.Add(effectSection);

        // 亮度
        brightSection = new InspectorSection("亮度");
        brightSection.Body.Controls.Add(brightSlider);
        brightSection.Body.Controls.Add(Note("拖动时盘面上立即变，松手后写进工程。"));
        brightSlider.Live += (s, v) => TryBrightness(v);
        brightSlider.Commit += (s, v) => _ = CommitBrightness(v);
        stack.Controls.Add(brightSection);

        // 调色（这幅图）
        adjustSection = new InspectorSection("调色（这幅图）");
        objectAdjust = new AdjustPanel(forObject: true, () => { if (Selected is int k) _ = AutoAdjust(k); });
        objectAdjust.Live += a => TryAdjust(a, project: false);
        objectAdjust.Commit += a => _ = CommitAdjust(a, project: false);
        adjustSection.Body.Controls.Add(objectAdjust);
        stack.Controls.Add(adjustSection);

        // the project page (nothing selected)
        projectSection = new InspectorSection("工程");
        projectSection.Body.Controls.Add(projectNote);
        projectSection.Body.Controls.Add(LayoutUi.Button("放一张内置测试图", () => _ = AddChart(), "在空着的钟点位置放一张测试图（检查刻录用）", tips));
        stack.Controls.Add(projectSection);
        calSection = new InspectorSection("标定");
        calSection.Body.Controls.Add(calNote);
        calSection.Body.Controls.Add(LayoutUi.Button("更换标定…", () => StudioDialogs.Calibration(this), "看或换这张盘用的标定", tips));
        stack.Controls.Add(calSection);
        projectAdjustSection = new InspectorSection("全部图调色（先于每幅图自己的调色）");
        projectAdjust = new AdjustPanel(forObject: false, null);
        projectAdjust.Live += a => TryAdjust(a, project: true);
        projectAdjust.Commit += a => _ = CommitAdjust(a, project: true);
        projectAdjustSection.Body.Controls.Add(projectAdjust);
        stack.Controls.Add(projectAdjustSection);
        helpSection = new InspectorSection("怎么用");
        helpSection.Body.Controls.Add(new Label
        {
            AutoSize = true, ForeColor = Theme.Text, Margin = new Padding(0, 2, 0, 2),
            Text = "· 点“导入素材…”或把文件从资源管理器拖进窗口，素材就到了左边的素材架；双击素材或把它拖到盘上，就打开“放到盘上”。\n" +
                   "· 点盘面上的图选中它：拖动移位，拖四角缩放（按住 Shift 不锁比例），拖蓝色箭头定观看方向（按住 Alt 不吸附）。\n" +
                   "· 箭头旁边的圆按钮是“画面转 90°”：箭头不动，画面转，点到人的脚朝着箭头为止。图框上边的“上”是程序认为的上方。\n" +
                   "· 双击图进入裁剪：拖黄色的边和角，Enter 或双击完成，Esc 取消。\n" +
                   "· 滚轮缩放盘面，按住中键或在空白处拖动平移；右键有更多操作。Ctrl+Z 撤销，Delete 删除。",
        });
        stack.Controls.Add(helpSection);
        inspectorScroll.Controls.Add(stack);
        return inspectorScroll;
    }

    // ---- values into the panel ------------------------------------------------------------------------------------
    void RefreshInspector()
    {
        loading = true;
        inspectorScroll.SuspendLayout();
        try
        {
            int? k = canvas.Selected is int s && s < doc.Count ? s : null;
            bool obj = k is not null;
            if (obj != objectPageShown)
            {
                objectPageShown = obj;
                inspectorScroll.AutoScrollPosition = new Point(0, 0);      // another page: from its top (the hints first)
            }
            objectSection.Visible = hintSection.Visible = placeSection.Visible = effectSection.Visible = brightSection.Visible = obj;
            projectSection.Visible = calSection.Visible = projectAdjustSection.Visible = helpSection.Visible = !obj;
            if (k is not int i)
            {
                cropSection.Visible = adjustSection.Visible = false;
                layerName.Text = "工程";
                RefreshProject();
                return;
            }
            var info = doc.Info(i);
            var o = doc.Objects[i] as JsonObject ?? new JsonObject();
            layerName.Text = info.Name;
            if (!nameBox.Focused) nameBox.Text = info.Name;
            var f = canvas.FrameOf(i);
            placeSection.Body.Enabled = f is not null;
            if (f is not null) ShowPlace(f);
            cropSection.Visible = !info.Chart && info.FirstPath is not null;
            uncropButton.Enabled = info.Crop is not null;
            cropNote.Text = info.Crop is null ? "整张图（没有裁剪）。双击盘面上的图也能进入裁剪。"
                : $"保留原图的 左 {Pct(info.Crop[0])} 到 {Pct(info.Crop[2])}、上 {Pct(info.Crop[1])} 到 {Pct(info.Crop[3])}";
            turnButton.Enabled = info.HasSource;
            tips.SetToolTip(turnButton, info.HasSource ? "箭头不动，画面在箭头下顺时针转 90°（宽高互换，裁剪跟着转）。点到画面里人的脚朝着箭头为止。"
                                                       : "这个对象不是从素材放上来的（工程文件里写的），画面不能在这里转。");
            RefreshEffect(i, info, o, f);
            brightSection.Visible = !info.Chart;
            brightSlider.SetValue(Math.Round(info.Brightness * 100));
            adjustSection.Visible = !info.Chart && info.Sampling == "cells";
            objectAdjust.Show(o["adjust"]);
        }
        catch (Exception e) { Fault(e); }
        finally
        {
            loading = false;
            inspectorScroll.ResumeLayout(true);
        }
    }

    static string Pct(double v) => $"{Py.Fixed(v * 100, 0)}%";

    /// <summary>X, Y, size and arrow of a frame into the fields (also while it is dragged), the arrow buttons, the note.</summary>
    void ShowPlace(Frame f)
    {
        bool was = loading;
        loading = true;
        try
        {
            xBox.Show(f.CX);
            yBox.Show(f.CY);
            wBox.Show(f.W);
            hBox.Show(f.H);
            arrowBox.Show(Py.Round(f.Arrow, 1) >= 359.95 ? 0 : f.Arrow);
            ArrowButtons(f);
            facingNote.Text = Geo.FacingNote(f);
        }
        finally { loading = was; }
    }

    /// <summary>正放, 指向盘心, 背向盘心 and the 沿圆周 nearest the arrow now: the four buttons are
    /// made once; only their angle, text and visibility change.</summary>
    void ArrowButtons(Frame f)
    {
        var best = Geo.BestArrows(f.CX, f.CY);
        var along = best.Where(b => b.Name == "沿圆周").ToList();
        var shown = best.Where(b => b.Name != "沿圆周").ToList();
        if (along.Count > 0) shown.Add(along.MinBy(b => Math.Abs(Geo.Wrap180(b.Angle - f.Arrow))));
        var seen = new List<double>();
        int slot = 0;
        foreach (var (a, name) in shown)
        {
            if (seen.Any(b => Math.Abs(Geo.Wrap180(a - b)) < 0.05)) continue;
            seen.Add(a);
            var b = arrowButtons[slot++];
            b.Text = name;
            b.Tag = a;
            b.Visible = true;
            tips.SetToolTip(b, Lang.T($"观看方向设为 {Py.Fixed(a, 1)}°"));
        }
        for (; slot < arrowButtons.Length; slot++) arrowButtons[slot].Visible = false;
    }

    void RefreshEffect(int k, ObjectInfo info, JsonObject o, Frame? f)
    {
        string? preset = info.Preset;
        bool editable = info.HasSource && preset is not null && Geo.Effects.Contains(preset);
        int total = SourceFrames(k, info);
        foreach (var r in effectRadios)
        {
            string p = (string)r.Tag!;
            r.Checked = p == preset;
            r.Enabled = editable && (p is "single" or "stereo" || total >= 2);           // 立体 also from one photograph
        }
        var reasons = new List<string>();
        if (info.Chart) reasons.Add("这是内置的测试图，没有别的效果。");
        else if (preset is null) reasons.Add("这个对象是工程文件里按视图写的（自定义视图），效果不能在这里换。");
        else if (!info.HasSource) reasons.Add("这个对象不是从素材放上来的（工程文件里写的），效果不能在这里换；可以删掉后从素材重新放。");
        else if (total < 2) reasons.Add("黑白动画、彩色动画、黑白两帧切换要 2 帧以上的素材（视频、动图或图片序列）；这件素材只有 1 张图。立体可以用它做（自动估深度）。");
        effectReason.Text = string.Join("\n", reasons);
        effectReason.Visible = reasons.Count > 0;
        effectNote.Text = f is not null && preset is not null && !info.Chart ? Geo.ViewNote(preset, f.CX, f.CY, f.Arrow) : "";
        // the material brought its own colour (grey with a coloured part; importer.own_colour_tint)
        if (!info.Chart && o["tint"] is JsonObject own && Js.Truthy(Js.Get(own, "auto")))
        {
            int view = (int)(Ui.Reply.L(own["view"]) ?? 2);
            effectNote.Text += (effectNote.Text.Length > 0 ? "\n" : "") + $"第 {view} 张图里带颜色的那一小块按原图的颜色上色（素材自带的颜色）。";
        }
        effectNote.Visible = effectNote.Text.Length > 0;

        // 取帧: only 动画 chooses how many; 彩色 takes 6 (9 with the wide range, 2 colour pictures), greyed with why; every
        // effect made from a material of several frames can have its frames chosen one by one (自己选帧)
        var src = o["source"] as JsonObject;
        bool framed = info.HasSource && total >= 2 && preset is "animation" or "color" or "stereo" or "flip" or "colorflip" or "single";
        framesRow.Parent!.Visible = framed;
        framesNote.Visible = framed;
        if (framed)
        {
            // 动画 chooses 2 to 8, 彩色 2 to its carriers (6, 9 with the wide range). The box shows
            // what the object has (9 frames show as 9, not capped at 8)
            int have = o["frames"] is JsonArray fa ? fa.Count : preset switch { "single" => 1, "stereo" or "flip" or "colorflip" => 2, _ => (int)(Ui.Reply.L(src?["count"]) ?? 2) };
            int most = preset == "color" ? ColourMost(o, have) : 8;
            countBox.Minimum = Math.Min(2, have);
            countBox.Maximum = Math.Max(most, have);
            countBox.Show(have);
            countBox.Enabled = preset is "animation" or "color";
            firstBox.Show(src?["first"] is JsonNode fn && Js.Py(fn) is not null ? (double)Js.Int(fn) : 0);
            object? last = src?["last"] is JsonNode ln ? Js.Py(ln) : null;
            lastBox.Show(last is not null ? (double)Js.Int(last) : Math.Max(0, total - 1));
            string fixedText = preset switch
            {
                "color" => $"彩色动画（实验性）可以取 2 到 {most} 帧（标准载波最多 6 帧，载波范围选“加宽”时最多 9 帧）。每帧只用一种颜色，"
                           + "每只眼睛看到相邻三个载波拼成的图，画面动得多就有彩色重影；取 2 帧时左右眼各是完整的一帧。",
                "animation" => "黑白动画可以取 2 到 8 帧。",
                "stereo" => "立体取 2 帧：前一帧给左眼，后一帧给右眼。",
                "flip" => "黑白两帧切换取 2 帧。",
                "colorflip" => "彩色两帧切换（实验性）取 2 帧；颜色只在两个角度附近是对的。",
                _ => "单张图取 1 帧。",
            };
            var picked = PicksOf(src);
            framesNote.Text = (picked is { Count: > 0 } ? $"按你选的 {picked.Count} 帧：第 {string.Join("、", picked)} 帧。改帧数或起止后点“重新取帧”，就回到均匀地取。\n" : "")
                              + fixedText + (total >= 2 ? $"\n素材共 {total} 帧（编号 0 到 {total - 1}）；起大于止就倒着取。" : "");
        }

        // 画面方向
        turnRow.Visible = info.HasSource;
        if (info.HasSource)
        {
            int turn = src?["turn"] is JsonNode tn && Js.Py(tn) is not null ? (int)Py.FloorMod((long)Js.Int(tn), 360) : 0;
            turnCombo.SelectedIndex = Math.Max(0, Array.FindIndex(TurnNames, t => t.Turn == turn));
        }

        // 载波范围
        string? range = PeriodRange(o);
        rangeRow.Visible = range is not null;
        if (range is not null)
        {
            rangeOptions = preset == "color"
                ? [("standard", "标准：最多 6 帧"), ("wide", "加宽：最多 9 帧（实验性）")]
                : [("standard", "标准"), ("wide", "加宽（实验性：两头几帧可能偏暗、有重影）")];
            if (range == "custom") rangeOptions.Add(("custom", "工程文件里自定的"));
            rangeCombo.Items.Clear();
            foreach (var (_, name) in rangeOptions) rangeCombo.Items.Add(name);
            rangeCombo.SelectedIndex = Math.Max(0, rangeOptions.FindIndex(t => t.Key == range));
            rangeCombo.Enabled = info.HasSource;
        }

        // 会聚 and 遮边: the mm counts only for 每帧固定平移 (greyed otherwise)
        bool conv = (o["frames"] is JsonArray fl && fl.Count > 1) || preset == "stereo";
        convRow.Visible = maskBox.Visible = conv;
        convNote.Visible = false;
        if (conv)
        {
            var (mode, options) = ConvMode(o, info.HasSource);
            convOptions = options;
            convCombo.Items.Clear();
            foreach (var (_, name) in options) convCombo.Items.Add(name);
            convCombo.SelectedIndex = Math.Max(0, options.FindIndex(t => t.Key == mode));
            bool auto = o["converge"] is JsonObject ca && Js.Truthy(ca["auto"]);
            convBox.Show(o["converge"] is JsonObject c && c["mm_per_frame"] is JsonNode mm && !auto ? Js.Float(mm) : 0.3);
            maskBox.Checked = o["mask_edges"] is JsonNode me ? Js.Truthy(me) : preset == "color";
            ConvState();
            convNote.Text = ConvNoteOf(o["converge"]);
            convNote.Visible = convNote.Text.Length > 0;
        }

        // 立体感: 立体 made from one photograph (its source has "depth3d"); no convergence then (the depth sets the surface)
        var d3 = src?["depth3d"] as JsonObject;
        bool fromDepth = d3 is not null && preset == "stereo";
        depthRow3d.Visible = depthNote3d.Visible = fromDepth;
        if (fromDepth)
        {
            depthBox3d.Show(d3!["depth_mm"] is JsonNode dm && Js.Py(dm) is not null ? Js.Float(dm) : 8.0);
            convRow.Visible = maskBox.Visible = convNote.Visible = false;
        }

        // 观看距离: animation, and stereo too (two views fit any distance from about 26 cm);
        // colour is designed for 50 cm
        double eye = o["eye_distance_mm"] is JsonNode en && Js.Py(en) is not null ? Js.Float(en) / 10.0 : 50.0;
        eyeBox.Show(eye);
        eyeBox.Enabled = preset is "animation" or "stereo" && info.HasSource;
        eyeNote.Text = preset switch
        {
            "animation" => "近一点看就设小一点：按这个距离排帧；放不下时提示里会说。默认 50 cm。",
            "stereo" when fromDepth => "按这个距离设计（约 26 到 150 cm，默认 50 cm；不是 50 cm 的立体还没上过实盘）。一张照片做的立体，改距离要重新计算左右眼两张图（几秒），会先问你。",
            "stereo" => "按这个距离设计（约 26 到 150 cm，默认 50 cm；不是 50 cm 的立体还没上过实盘）。",
            "color" => "彩色动画按 50 cm 设计（载波是固定的），这里不能改。",
            _ => "黑白两帧切换、单张图不受观看距离影响。",
        };
    }

    /// <summary>The most frames colour object o takes: its carriers (6 standard, 9 wide; one written in the project
    /// file: at least what it has).</summary>
    static int ColourMost(JsonObject o, int have) => PeriodRange(o) switch
    {
        "standard" => 6,
        "wide" => 9,
        _ => Math.Max(6, have),
    };

    static string? PeriodRange(JsonObject o)
    {
        string? preset = Js.Py(o["preset"]) as string;
        if (preset is not ("animation" or "color")) return null;
        if (o["periods"] is not JsonObject p) return o.ContainsKey("periods") && o["periods"] is not null ? "custom" : "standard";
        double? Num(string key) => p[key] is JsonNode n ? Js.Float(n) : null;
        bool wide = preset == "animation"
            ? p.Count == 3 && Num("from") == 20.4 && Num("to") == 7.5 && Js.Py(p["spacing"]) as string == "geometric"
            : p.Count == 2 && Num("from") == 20.4 && Num("to") == 8.0;
        return wide ? "wide" : "custom";
    }

    static (string Mode, List<(string Key, string Name)> Options) ConvMode(JsonObject o, bool hasSource)
    {
        var conv = o["converge"];
        string mode;
        if (!Js.Truthy(conv)) mode = "none";
        else if (conv is JsonObject c && Js.Truthy(c["auto"]))
        {
            string? region = c["auto"] is JsonObject a ? Js.Py(a["region"]) as string : null;
            mode = region is not null && region != "top" ? "auto:" + region : "auto";
        }
        else if (conv is JsonObject c2 && Js.Truthy(c2["shift_mm"])) mode = "list";
        else mode = "mm";
        var options = new List<(string, string)> { ("none", "不做") };
        if (hasSource) options.AddRange(Auto);
        options.Add(("mm", "每帧固定平移"));
        if (mode == "list") options.Add(("list", "逐帧写明（工程文件里的）"));
        return (mode, options);
    }

    string ConvMode() => convCombo.SelectedIndex >= 0 && convCombo.SelectedIndex < convOptions.Count ? convOptions[convCombo.SelectedIndex].Key : "none";

    /// <summary>What an automatic convergence measured, in a line under the 会聚 box (engine.converge_note).</summary>
    static string ConvNoteOf(JsonNode? converge)
    {
        if (converge is not JsonObject c || c["auto"] is not JsonObject a) return "";
        if (a["too_far"] is JsonNode tf && Js.Truthy(tf))
            return "量出来：这一块在第一帧和最后一帧之间移动太大，量不出来，现在没有平移。可以缩小取帧范围，或选“每帧固定平移”自己填。";
        double travel = a["travel_mm"] is JsonNode t && Js.Py(t) is not null ? Js.Float(t) : 0.0;
        if (Math.Abs(travel) < 1e-9) return "量出来：各帧在这一块已经对齐，不用平移。";
        return $"量出来：这一块从第一帧到最后一帧移动了 {Py.Fixed(Math.Abs(travel), 2)} mm，已平均分到各帧反向平移。";
    }

    /// <summary>The 会聚 mm field and its unit only count for 每帧固定平移: greyed otherwise.</summary>
    void ConvState() => convBox.Enabled = convUnit.Enabled = ConvMode() == "mm";

    // ---- what the material has (the number of frames decides which effects are possible) --------------------------
    readonly Dictionary<string, int> probed = [];
    readonly HashSet<string> probing = [];

    /// <summary>How many frames the material of object k has: asked of the engine once (probe); until it answers, what
    /// the object itself shows (its frames, or a guess from the kind of file).</summary>
    int SourceFrames(int k, ObjectInfo info)
    {
        var source = doc.SourceOf(k);
        if (source is null) return info.Pictures;
        int guess = Math.Max(info.Pictures, Guess(source));
        string key = StudioSettings.SourceKey(source);
        if (probed.TryGetValue(key, out int n)) return n;
        if (probing.Add(key)) _ = Probe(key, source);
        return guess;
    }

    static int Guess(JsonNode? source)
    {
        if (source is JsonArray a) return a.Count;
        if (source is JsonValue v && v.TryGetValue(out string? s) && s is not null)
        {
            string ext = Path.GetExtension(s).ToLowerInvariant();
            if (ext is ".mp4" or ".mov" or ".avi" or ".mkv" or ".webm" or ".m4v" or ".wmv" or ".gif" or ".npy" || Directory.Exists(s)) return 2;
            return 1;
        }
        return 1;
    }

    async Task Probe(string key, JsonNode source)
    {
        try
        {
            var r = await engine.CallAsync("probe", new JsonObject { ["source"] = source.DeepClone() });
            if (r is JsonObject o && o["frames"] is JsonNode f)
            {
                probed[key] = (int)Js.Int(f);
                if (!loading) RefreshInspector();
            }
        }
        catch (EngineError) { probed[key] = Guess(source); }
        catch (Exception e) { Fault(e); }
        finally { probing.Remove(key); }
    }

    // ---- the project page ------------------------------------------------------------------------------------------
    string? calFor;

    void RefreshProject()
    {
        string where = doc.OnDisk ? doc.Path! : $"还没有存过（第一次保存时选位置，默认 {doc.Path}）";
        projectNote.Text = $"{where}\n{doc.Count} 个对象" + (doc.OnDisk ? doc.Dirty ? "，有没保存的改动" : "，已保存" : "");
        projectAdjust.Show(doc.Data["adjust"]);
        string cal = (doc.Data["calibration"]?.ToJsonString() ?? "null") + "|" + doc.Base;
        if (cal != calFor)
        {
            calFor = cal;
            calNote.Text = "正在读标定……";
            _ = AskCalibration(doc, cal);
        }
    }

    async Task AskCalibration(HoloDocument d, string cal)
    {
        try
        {
            var r = await engine.CallAsync("calibration", EngineClient.RingArgs(d));
            if (d != doc || calFor != cal) return;
            if (r is JsonObject o)
            {
                if (o["error"] is JsonValue ev && ev.TryGetValue(out string? err) && !string.IsNullOrEmpty(err)) calNote.Text = err;
                else if (o["lines"] is JsonArray lines) calNote.Text = string.Join("\n", lines.Select(l => Js.Py(l) as string ?? ""));
                else calNote.Text = "（标定没有说明）";
            }
        }
        catch (EngineError e)
        {
            if (d == doc) calNote.Text = Unknown(e) ? "标定：引擎还不会读（“更换标定…”里看）。" : "标定读不出来：" + e.Message;
            calFor = null;
        }
        catch (Exception e) { Fault(e); }
    }

    /// <summary>放一张内置测试图 at the first free clock position (12, 6, 3, 9).</summary>
    async Task AddChart()
    {
        int slot = new[] { 12, 6, 3, 9 }.FirstOrDefault(s => !SlotTaken(s), 12);
        var d = doc;
        int at = -1;
        bool ok = await Mutate(() =>
        {
            d.ChangeProject(data => ((JsonArray)data["objects"]!).Add(new JsonObject { ["name"] = d.FreeName(), ["slot"] = slot, ["preset"] = "chart" }));
            at = d.Count - 1;
            return Status($"在 {slot} 点钟放了一张内置测试图。");
        });
        if (ok && at >= 0) Select(at);
    }

    bool SlotTaken(int slot)
    {
        var (x, y) = Geo.SlotPos[slot];
        for (int k = 0; k < doc.Count; k++)
            if (doc.Frame(k) is { } f && Math.Abs(f.CX - x) < 13 && Math.Abs(f.CY - y) < 13) return true;
        return false;
    }

    // ---- the fields' changes ---------------------------------------------------------------------------------------
    void ApplyName()
    {
        if (loading || canvas.Selected is not int k || k >= doc.Count) return;
        string name = nameBox.Text.Trim();
        if (name.Length > 0 && name != doc.Name(k)) _ = Edit(k, new JsonObject { ["name"] = name });
    }

    Frame? SelectedFrame() => canvas.Selected is int k ? canvas.FrameOf(k) : null;

    void PutArrow(double arrow)
    {
        if (canvas.Selected is not int k || SelectedFrame() is not { } f) return;
        PutFrame(k, f.With(turn: Geo.Wrap360(arrow - Geo.Upright)), keepEffect: false);
    }

    void ApplyPlace()
    {
        if (loading || canvas.Selected is not int k || SelectedFrame() is not { } f) return;
        double x = xBox.Number, y = yBox.Number;
        if (Math.Abs(x - f.CX) > 1e-6 || Math.Abs(y - f.CY) > 1e-6)
            PutFrame(k, f.With(cx: Math.Clamp(x, -62, 62), cy: Math.Clamp(y, -62, 62)));
    }

    void ApplySize(bool width)
    {
        if (loading || canvas.Selected is not int k || SelectedFrame() is not { } f) return;
        double w = Math.Clamp(wBox.Number, 2, 130), h = Math.Clamp(hBox.Number, 2, 130);
        if (lockBox.Checked)
        {
            if (width) h = w * f.H / f.W; else w = h * f.W / f.H;
            double s = Math.Min(1.0, 130.0 / Math.Max(w, h));
            (w, h) = (w * s, h * s);
        }
        if (Math.Abs(w - f.W) > 0.04 || Math.Abs(h - f.H) > 0.04)
            PutFrame(k, f.With(w: Py.Round(w, 1), h: Py.Round(h, 1)), keepEffect: false);
    }

    void ApplyArrow()
    {
        if (loading || canvas.Selected is not int k || SelectedFrame() is not { } f) return;
        double a = arrowBox.Number;                                   // already brought into 0..360 as typed (WrapAngle)
        if (Math.Abs(Geo.Wrap180(a - f.Arrow)) > 0.04) PutArrow(Geo.Wrap360(a));
    }

    /// <summary>Another effect: the arrow follows when the effect needs another way of looking,
    /// in the same step. The frames for it are chosen first, in the frame picker, with the ones the object has now chosen
    /// (as many as the effect takes); 取消 there leaves the effect as it was (switching never spreads the
    /// chosen frames evenly again without a word). A photograph (one frame) has nothing to choose.</summary>
    async Task ApplyEffect(string preset)
    {
        if (canvas.Selected is not int k || k >= doc.Count) return;
        var info = doc.Info(k);
        if (info.Preset == preset || !info.HasSource) return;
        var changes = new JsonObject { ["preset"] = preset };
        int total = SourceFrames(k, info);
        if (total >= 2 && doc.Objects[k] is JsonObject o && doc.SourceOf(k) is JsonNode source)
        {
            var src = o["source"] as JsonObject;
            int have = o["frames"] is JsonArray fa ? fa.Count : 2;
            int[] allowed = StudioDialogs.FramesFor(preset, total, 6);                  // a new colour object: the standard range
            var now = PicksOf(src) ?? CurrentPicks(src, total, info.Preset ?? "animation", have);
            var (turn, flip) = TurnFlipOf(src);
            var picks = await StudioDialogs.PickFrames(this, source, doc.Name(k), preset, allowed, turn, flip, StudioDialogs.Preselect(now, allowed));
            if (picks is null || canvas.Selected != k || k >= doc.Count)
            {
                RefreshInspector();                                                     // the effect buttons back as they were
                if (picks is null) Status("没有换效果（选帧时点了取消）。");
                return;
            }
            changes["pick"] = new JsonArray(picks.Select(i => (JsonNode?)i).ToArray());
        }
        var f = canvas.FrameOf(k);
        string note = $"效果改成了{Geo.EffectName(preset)}。Ctrl+Z 撤销。";
        if (f is not null)
        {
            double a = Py.Round(Geo.ArrowFor(preset, f.CX, f.CY, f.Arrow), 1);
            if (Math.Abs(Geo.Wrap180(a - f.Arrow)) > 0.05)
            {
                var g = f.With(turn: Geo.Wrap360(a - Geo.Upright));
                changes["place"] = g.Place();
                note = Geo.ArrowStatus(preset, g.CX, g.CY, g.Arrow) + (Lang.English ? " Ctrl+Z to undo." : "Ctrl+Z 撤销。");
            }
        }
        await Edit(k, changes, note: note, busy: "正在按新的效果重新取帧、生成对象……");
    }

    void ApplyFrames()
    {
        if (canvas.Selected is not int k || k >= doc.Count) return;
        var changes = new JsonObject { ["first"] = (int)firstBox.Number, ["last"] = (int)lastBox.Number };
        string? preset = doc.Info(k).Preset;
        if (preset is "animation" or "color")                                         // the others keep their number
            changes["count"] = Math.Clamp((int)countBox.Number, 2, (int)countBox.Maximum);
        _ = Edit(k, changes, busy: "正在重新取帧……", note: "重新取了帧。Ctrl+Z 撤销。");
    }

    static List<int>? PicksOf(JsonObject? src) =>
        src?["pick"] is JsonArray a && a.Count > 0 ? a.Select(n => (int)(Ui.Reply.L(n) ?? 0)).ToList() : null;

    Button pickFramesButton = null!;

    /// <summary>自己选帧… in the panel: the material played, the frames chosen one by one; taken again (one undo step).</summary>
    async Task ChooseFrames()
    {
        if (canvas.Selected is not int k || k >= doc.Count || doc.Objects[k] is not JsonObject o || doc.SourceOf(k) is not JsonNode source) return;
        var info = doc.Info(k);
        string preset = info.Preset ?? "animation";
        int total = SourceFrames(k, info);
        var src = o["source"] as JsonObject;
        int colourNow = o["frames"] is JsonArray fa ? fa.Count : 6;
        int[] allowed = StudioDialogs.FramesFor(preset, total, ColourMost(o, colourNow));
        var now = PicksOf(src) ?? CurrentPicks(src, total, preset, colourNow);
        var (turn, flip) = TurnFlipOf(src);
        var picks = await StudioDialogs.PickFrames(this, source, doc.Name(k), preset, allowed, turn, flip, now);
        if (picks is null || canvas.Selected != k || k >= doc.Count) return;
        if (PicksOf(o["source"] as JsonObject) is { } before && before.SequenceEqual(picks)) { Status("选的帧没有变。"); return; }
        await Edit(k, new JsonObject { ["pick"] = new JsonArray(picks.Select(i => (JsonNode?)i).ToArray()) },
                   busy: "正在按你选的帧重新取帧……", note: $"按你选的 {picks.Count} 帧重新取了帧。Ctrl+Z 撤销。");
    }

    /// <summary>How the material is turned and flipped for this object (its source).</summary>
    static (int Turn, bool Flip) TurnFlipOf(JsonObject? src) =>
        (src?["turn"] is JsonNode tn && Js.Py(tn) is not null ? (int)Py.FloorMod((long)Js.Int(tn), 360) : 0,
         src?["flip_vertical"] is JsonNode fv && Js.Truthy(fv));

    /// <summary>The frames an object takes now when they were not chosen one by one: its count, from first to last.</summary>
    static List<int> CurrentPicks(JsonObject? src, int total, string preset, int colourNow)
    {
        int count = preset switch { "single" => 1, "stereo" or "flip" or "colorflip" => 2, "color" => colourNow, _ => (int)(Ui.Reply.L(src?["count"]) ?? 8) };
        int first = (int)(Ui.Reply.L(src?["first"]) ?? 0), last = (int)(Ui.Reply.L(src?["last"]) ?? Math.Max(0, total - 1));
        first = Math.Clamp(first, 0, Math.Max(0, total - 1));
        last = Math.Clamp(last, 0, Math.Max(0, total - 1));
        return PlaceDialog.PickFrames(total, Math.Min(count, Math.Abs(last - first) + 1), first, last).Picks ?? [];
    }

    void ApplyTurnCombo()
    {
        if (loading || canvas.Selected is not int k || k >= doc.Count || doc.Objects[k] is not JsonObject o) return;
        int now = o["source"] is JsonObject src && src["turn"] is JsonNode t && Js.Py(t) is not null ? (int)Py.FloorMod((long)Js.Int(t), 360) : 0;
        int want = TurnNames[Math.Max(0, turnCombo.SelectedIndex)].Turn;
        int by = (int)Py.FloorMod(want - now, 360);
        if (by != 0) _ = TurnPicture(k, by);
    }

    /// <summary>Another carrier range. A colour object keeps its frames when they fit (any number up to 6, or 9 wide);
    /// with more than the new range takes, the frame picker opens first with them chosen (取消: the range stays).</summary>
    async void ApplyRange()
    {
        if (loading || canvas.Selected is not int k || rangeCombo.SelectedIndex < 0 || rangeCombo.SelectedIndex >= rangeOptions.Count) return;
        string wanted = rangeOptions[rangeCombo.SelectedIndex].Key;
        if (wanted is not ("standard" or "wide")) return;
        var changes = new JsonObject { ["period_range"] = wanted };
        var info = doc.Info(k);
        int total = SourceFrames(k, info);
        if (info.Preset == "color" && doc.Objects[k] is JsonObject o && o["frames"] is JsonArray fa && fa.Count > (wanted == "wide" ? 9 : 6)
            && total >= 2 && doc.SourceOf(k) is JsonNode source)
        {
            var src = o["source"] as JsonObject;
            int[] allowed = StudioDialogs.FramesFor("color", total, wanted == "wide" ? 9 : 6);
            var now = PicksOf(src) ?? CurrentPicks(src, total, "color", fa.Count);
            var (turn, flip) = TurnFlipOf(src);
            var picks = await StudioDialogs.PickFrames(this, source, doc.Name(k), "color", allowed, turn, flip, StudioDialogs.Preselect(now, allowed));
            if (picks is null || canvas.Selected != k || k >= doc.Count)
            {
                RefreshInspector();
                if (picks is null) Status("载波范围没有改（选帧时点了取消）。");
                return;
            }
            changes["pick"] = new JsonArray(picks.Select(i => (JsonNode?)i).ToArray());
        }
        await Edit(k, changes, busy: "正在按新的载波范围重新生成……", note: "载波范围改好了。Ctrl+Z 撤销。");
    }

    /// <summary>What object k has written for `key` now (null when nothing). A value the user typed that is already
    /// there is not sent again: a field can report the same typed value twice (Enter, then leaving it), and each would
    /// be an undo step.</summary>
    JsonNode? Written(int k, string key) => k < doc.Count && doc.Objects[k] is JsonObject o ? o[key] : null;

    void ApplyConv()
    {
        if (loading || canvas.Selected is not int k) return;
        string mode = ConvMode();
        var now = Js.Py(Written(k, "converge"));
        if (mode == "none")
        {
            if (now is not null) _ = Edit(k, new JsonObject { ["converge"] = null });
        }
        else if (mode.StartsWith("auto", StringComparison.Ordinal))
        {
            if (now is not string s || s != mode) _ = Edit(k, new JsonObject { ["converge"] = mode }, busy: "正在自动会聚……");
        }
        else if (mode == "mm")
        {
            double? was = Ui.Reply.D(Written(k, "converge"));
            if (was is not double w || Math.Abs(w - convBox.Number) > 1e-9) _ = Edit(k, new JsonObject { ["converge"] = convBox.Number });
        }
    }

    void ApplyDepth3d()
    {
        if (loading || canvas.Selected is not int k || k >= doc.Count || doc.Objects[k] is not JsonObject o) return;
        double mm = Math.Round(depthBox3d.Number);
        double was = (o["source"] as JsonObject)?["depth3d"] is JsonObject d && Ui.Reply.D(d["depth_mm"]) is double w ? w : 8.0;
        if (Math.Abs(mm - was) < 0.5) return;
        if (!AskRecompute(k, $"立体感改成 {mm:0} mm")) return;
        _ = Edit(k, new JsonObject { ["depth3d"] = new JsonObject { ["depth_mm"] = mm } },
                 busy: "正在按新的立体感重新计算左右眼两张图……", note: $"立体感改成了 {mm:0} mm。Ctrl+Z 撤销。");
    }

    /// <summary>A stereo pair made from one photograph is computed again (the depth model, a few seconds) when its depth
    /// or viewing distance changes: asked first. No: the panel shows what it was.</summary>
    bool AskRecompute(int k, string what)
    {
        var answer = DialogServices.Ask(this, $"{what}，要重新计算左右眼两张图（用照片估出的远近重新生成，几秒钟）。\n\n现在计算吗？",
                                        "要重新计算", MessageBoxButtons.OKCancel, MessageBoxIcon.Information);
        if (answer == DialogResult.OK) return true;
        RefreshInspector();
        Status("没有改（重新计算点了取消）。");
        return false;
    }

    bool FromPhoto(int k) =>
        k < doc.Count && doc.Objects[k] is JsonObject o && Js.Py(o["preset"]) as string == "stereo" && (o["source"] as JsonObject)?["depth3d"] is JsonObject;

    internal NumberBox DepthBox3d => depthBox3d;
    internal NumberBox EyeBoxForTests => eyeBox;

    void ApplyEye()
    {
        if (loading || canvas.Selected is not int k) return;
        double cm = Math.Round(eyeBox.Number);
        double was = Ui.Reply.D(Written(k, "eye_distance_mm")) is double mm ? mm / 10.0 : 50.0;
        if (Math.Abs(cm - was) < 0.5) return;
        bool photo = FromPhoto(k);
        if (photo && !AskRecompute(k, $"观看距离改成 {cm:0} cm")) return;
        _ = Edit(k, new JsonObject { ["eye_distance_mm"] = Math.Abs(cm - 50) < 0.5 ? null : cm * 10.0 },
                 busy: photo ? "正在按新的观看距离重新计算左右眼两张图……" : null,
                 note: (Math.Abs(cm - 50) < 0.5 ? "观看距离回到 50 cm。" : $"观看距离改成了 {cm:0} cm：按这个距离设计。") + "Ctrl+Z 撤销。");
    }

    // ---- sliders: tried on the disc while held, written when let go ----------------------------------------------------
    void TryAdjust(JsonObject? adjust, bool project)
    {
        if (loading) return;
        if (project) pictures.SetTrial(new Pictures.Trial(null, adjust, true, null, false, null));
        else if (canvas.Selected is int k) pictures.SetTrial(new Pictures.Trial(k, null, false, adjust, true, null));
        else return;
        canvas.LiveIndex = project ? -1 : canvas.Selected;
        canvas.Invalidate();
        UpdatePreview();                                              // the diffraction preview follows the slider too
    }

    void TryBrightness(double percent)
    {
        if (loading || canvas.Selected is not int k) return;
        pictures.SetTrial(new Pictures.Trial(k, null, false, null, false, Math.Round(percent) / 100.0));
        canvas.LiveIndex = k;
        canvas.Invalidate();
        UpdatePreview();
    }

    /// <summary>The slider let go: the tried pictures stay on the disc until the exact ones are made.</summary>
    void EndTrials()
    {
        if (pictures.CurrentTrial is null && canvas.LiveIndex is null) return;
        pictures.EndTrial(keep: true);
        canvas.LiveIndex = null;
        canvas.Invalidate();
    }

    /// <summary>The adjustments written into the project (the object's layer, or the project's): one undo step, made
    /// here (as server.Editor does: adjust.normalise, then set or removed).</summary>
    async Task CommitAdjust(JsonObject? adjust, bool project)
    {
        if (loading) return;
        int? k = project ? null : canvas.Selected;
        if (!project && k is null) return;
        EndTrials();
        var d = doc;
        int structure = d.Structure;
        await Mutate(() =>
        {
            if (project)
                d.ChangeProject(data => { if (adjust is null) data.Remove("adjust"); else data["adjust"] = adjust.DeepClone(); });
            else if (k is int i && i < d.Count)
                d.ChangeObject(i, o => { if (adjust is null) o.Remove("adjust"); else o["adjust"] = adjust.DeepClone(); });
            return Status(project ? "全部图的调色写进了工程。Ctrl+Z 撤销。" : "调色写进了工程。Ctrl+Z 撤销。");
        }, structure);
    }

    async Task CommitBrightness(double percent)
    {
        if (loading || canvas.Selected is not int k) return;
        EndTrials();
        double b = Py.Round(Math.Round(percent) / 100.0, 2);
        int structure = doc.Structure;
        var d = doc;
        await Mutate(() =>
        {
            if (k >= d.Count) return false;
            d.ChangeObject(k, o => { if (b >= 0.995) o.Remove("brightness"); else o["brightness"] = b; });
            return Status($"亮度 {Py.Fixed(b * 100, 0)}%。Ctrl+Z 撤销。");
        }, structure);
    }

    // the panel's controls, for driving it from code
    internal NumberBox XBox => xBox;
    internal NumberBox WBox => wBox;
    internal NumberBox ArrowBox => arrowBox;
    internal NumberBox ConvBox => convBox;
    internal NumberBox CountBox => countBox;
    internal NumberBox EyeBox => eyeBox;
    internal ComboBox ConvCombo => convCombo;
    internal IEnumerable<Button> ArrowButtonList => arrowButtons.Where(b => b.Visible);
    internal IReadOnlyList<RadioButton> EffectRadios => effectRadios;
    internal string EffectNoteText => effectNote.Text;
    internal string EffectReasonText => effectReason.Visible ? effectReason.Text : "";
    internal string FramesNoteText => framesNote.Text;
    internal HintList Hints => hintList;
    internal Task ChooseFramesNow() => ChooseFrames();
    internal AdjustPanel ObjectAdjust => objectAdjust;
    internal AdjustPanel ProjectAdjust => projectAdjust;
    internal AdjustmentSlider BrightSlider => brightSlider;
    internal Panel InspectorScroll => inspectorScroll;
    internal Button TurnButton => turnButton;
    internal ComboBox TurnCombo => turnCombo;
}
