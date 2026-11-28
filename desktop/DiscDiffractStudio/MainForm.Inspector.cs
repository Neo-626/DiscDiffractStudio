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
    readonly Label framesNote = Note(""), rangeNote = Note("");
    readonly ComboBox turnCombo = new QuietComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Margin = new Padding(0, 0, 0, 5) };
    readonly ComboBox rangeCombo = new QuietComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Margin = new Padding(0, 0, 0, 5) };
    readonly ComboBox convCombo = new QuietComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Margin = new Padding(0, 0, 6, 5) };
    readonly NumberBox convBox = new(-5, 5, 2, 0.05m) { Value = 0.3m };
    readonly Label convUnit = new() { Text = "mm", AutoSize = true, ForeColor = Theme.Muted, Margin = new Padding(2, 6, 0, 0) };
    readonly CheckBox maskBox = new() { Text = "遮边", AutoSize = true, Margin = new Padding(0, 4, 0, 4) };
    readonly Label convNote = Note("");
    // 沿轨道错开 (experimental): the object's "track_stagger"; off unless switched on here
    readonly CheckBox trackBox = new() { Text = "沿轨道错开", AutoSize = true, Margin = new Padding(0, 6, 0, 2) };
    readonly Label trackNote = Note("把横纹打散成很短的小段，看起来不那么明显。");
    // 无横纹写法: the object's "c_write". A newly placed object, or one given another effect, gets it when it can have it
    // and the computer has an NVIDIA card (server._c_write_auto)
    readonly CheckBox cwriteBox = new() { Text = "无横纹写法", AutoSize = true, Margin = new Padding(0, 6, 0, 2) };
    const string CWriteText = "去掉横纹、减轻相邻帧的重影，画面更细腻。用于最多 64 帧的立体、黑白动画和黑白两帧切换，左右转着看、上下俯仰着看都行。" +
                              "要 NVIDIA 显卡：有显卡时新放上的对象默认打开，生成 ISO 时每幅图多花半分钟到两分钟。预览里看不出差别。";
    readonly Label cwriteNote = Note(CWriteText);
    // 大图: how the disc is turned in its own plane to look at the parts of a large
    // picture the plain left-right turning cannot light; the object's "spin_ways" (absent: the recommended one). Shown
    // only for a picture with such a part (its preview kit says so: presets.spin_info)
    readonly RadioButton spinBothRadio = new() { Text = Lang.T("对称：往右、往左都转，每处转得少"), Tag = "both", AutoSize = true, Margin = new Padding(0, 2, 12, 2) };
    readonly RadioButton spinCwRadio = new() { Text = Lang.T("顺时针：只往右转"), Tag = "clockwise", AutoSize = true, Margin = new Padding(0, 2, 12, 2) };
    readonly Label bigNote = Note(""), bigWhy = Note("");
    InspectorSection bigSection = null!;
    readonly NumberBox depthBox3d = new(1, 30, 0, 1) { Value = 8 };
    readonly Label depthNote3d = Note("按自动估出的远近做出立体：画面中间在盘面上，近的浮出来，远的沉下去。数越大越立体，太大时前面东西的边上会拉丝。改了会重新计算，视角多时要一两分钟。");
    Control depthRow3d = null!;
    readonly NumberBox floatDepthBox = new(1, 20, 0, 1) { Value = 8 };
    readonly Button repaintButton = new() { Text = "重新涂抹选人物…", AutoSize = true, FlatStyle = FlatStyle.System, Margin = new Padding(0, 2, 0, 4) };
    readonly Label floatNote = Note("人物不动，背景在它后面滑动。前后差越大浮得越明显，背景也越糊：8 mm 偏软，4 mm 接近清楚。");
    Control floatRow = null!;
    Control modelRow = null!;                                     // 3D 模型: the arc, 调整弧线…
    readonly Label arcState = new() { AutoSize = true, Margin = new Padding(0, 5, 8, 0) };
    readonly Label modelNote = new() { AutoSize = true, ForeColor = Theme.Muted, Margin = new Padding(0, 0, 0, 6) };
    Button arcButton = null!;
    Control drawRow = null!;                                      // 3D 模型: realistic or outlines and flat tones, 选画法…
    readonly Label drawState = new() { AutoSize = true, Margin = new Padding(0, 5, 8, 0) };
    Button drawButton = null!;
    Control lightRow = null!;                                     // 3D 模型: 选光照…
    readonly Label lightState = new() { AutoSize = true, Margin = new Padding(0, 5, 8, 0) };
    Button lightButton = null!;
    const string RealModelNote = "二值全息：按模型本身计算，生成 ISO 要 NVIDIA 显卡。画面调整对它不起作用，亮度用下面的“亮度”调。";
    const string DrawnModelNote = "光栅拼接：每个视角各画一幅图铺在盘面上，生成 ISO 要 NVIDIA 显卡。画面调整对它不起作用，亮度用下面的“亮度”调。";
    // how many frames a 人物浮动 has, or how many views a 立体 made from one photograph has (2: the left / right pair):
    // 2 to 255; changed, the frames are made again
    readonly NumberBox viewsBox = new(2, Ui.StudioDialogs.AnimationMost, 0, 1) { Value = 8 };
    Control viewsRow = null!;
    // 人物浮动's figure and background, each grey (default) or in colour
    readonly CheckBox figureColourBox = new() { Text = "人物彩色", AutoSize = true, Margin = new Padding(0, 2, 16, 4) };
    readonly CheckBox backColourBox = new() { Text = "背景彩色", AutoSize = true, Margin = new Padding(0, 2, 0, 4) };
    readonly Label figureNote = Note("");
    Control figureRow = null!;
    readonly NumberBox eyeBox = new(20, 150, 0, 1) { Value = 50 };
    readonly Label eyeNote = Note("");
    Control turnRow = null!, rangeRow = null!, convRow = null!, eyeRow = null!, effectRadioRow = null!;
    Button aspectButton = null!;
    readonly AdjustmentSlider brightSlider = new("brightness", "亮度 / %", 30, 100, 1, 0);
    AdjustPanel objectAdjust = null!, projectAdjust = null!;
    InspectorSection objectSection = null!, hintSection = null!, placeSection = null!, cropSection = null!, effectSection = null!,
                     brightSection = null!, adjustSection = null!, projectSection = null!, calSection = null!, projectAdjustSection = null!, helpSection = null!;
    readonly Label projectNote = Note(""), calNote = Note("");
    // 观看（整张盘）: the project's "viewing" {"reverse_turn", "lamp_mm"} (presets.viewing_of)
    readonly CheckBox reverseBox = new() { Text = "转向反转", AutoSize = true, Margin = new Padding(0, 4, 0, 2) };
    readonly Label reverseNote = Note("左右转着看的图，转盘时换帧的方向反过来。新工程默认打开。带一小块原色的图不受影响。");
    readonly NumberBox lampBox = new(20, 200, 0, 1) { Value = 100 };
    readonly Label lampNote = Note("看盘时手电离盘心多远，所有图都按它设计，默认 100 cm。\n" +
                                   "近（30 cm）：亮得多，但更容易糊、带彩色拖影，手电最好架住不动。\n" +
                                   "远（100 cm）：清楚，但暗。60 cm 是折中。\n" +
                                   "看的时候手电离盘的远近和这里一样，立体才对得齐。");
    InspectorSection viewingSection = null!;
    // 写法（整张盘）: the project's "writing" {"steer_po", "dark_bg"} (presets.writing_of)
    readonly CheckBox steerBox = new() { Text = "管住纠错字节", AutoSize = true, Margin = new Padding(0, 4, 0, 2) };
    readonly Label steerNote = Note("减少图上斜的短线和背景的雾。盘面上蓝色线是图外用来校正的地方，红点是减不掉的地方：把图挪开一点或缩小一点，红点会变少。" +
                                    "要 NVIDIA 显卡，生成 ISO 多花约一分钟。");
    readonly Label rowsNote = Note("");
    readonly CheckBox darkBox = new() { Text = "暗背景", AutoSize = true, Margin = new Padding(0, 6, 0, 2) };
    readonly Label darkNote = Note("让图以外的背景更暗。");
    InspectorSection writingSection = null!;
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
        placeSection.Body.Controls.Add(Captioned("观看方向 / °", arrowBox));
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
                                     "箭头不动，画面在箭头下顺时针转 90°，宽高互换，裁剪跟着转。点到画面里人的脚朝着箭头为止。", tips);
        slotRow.Controls.Add(turnButton);
        foreach (int slot in new[] { 12, 3, 6, 9 })
        {
            int s = slot;
            var b = LayoutUi.Button($"{s} 点", () => { if (Selected is int k) ToSlot(k, s); }, $"放到 {s} 点钟，大小不变", tips);
            b.MinimumSize = new Size(48, 30);
            slotRow.Controls.Add(b);
        }
        placeSection.Body.Controls.Add(slotRow);
        var sizeRow = new WrappingFlowPanel { BackColor = Theme.Card, Margin = new Padding(0, 2, 0, 2) };
        aspectButton = LayoutUi.Button("原图比例", () => _ = ResetAspect(), "按画面里留下的那部分的形状，面积不变", tips);
        sizeRow.Controls.Add(aspectButton);
        sizeRow.Controls.Add(LayoutUi.Button("铺满全盘", WholeDisc, "放在盘心，和可刻录范围一样大", tips));
        placeSection.Body.Controls.Add(sizeRow);
        placeSection.Body.Controls.Add(facingNote);
        xBox.Committed += ApplyPlace;
        yBox.Committed += ApplyPlace;
        wBox.Committed += () => ApplySize(true);
        hBox.Committed += () => ApplySize(false);
        arrowBox.Committed += ApplyArrow;
        tips.SetToolTip(arrowBox, Lang.T("箭头从图指向看图的人，从 3 点钟方向逆时针量；270 是正放，图的下边朝人。"));
        stack.Controls.Add(placeSection);

        // 裁剪
        cropSection = new InspectorSection("裁剪");
        var cropRow = new WrappingFlowPanel { BackColor = Theme.Card };
        cropButton = LayoutUi.Button("裁剪…", () => { if (Selected is int k) StartCrop(k); }, "拖黄色的边和角，Enter 或双击完成，Esc 取消", tips);
        uncropButton = LayoutUi.Button("恢复整张图", () => _ = ClearCrop(), "去掉裁剪，比例尺不变", tips);
        cropRow.Controls.Add(cropButton);
        cropRow.Controls.Add(uncropButton);
        cropSection.Body.Controls.Add(cropRow);
        cropSection.Body.Controls.Add(cropNote);
        stack.Controls.Add(cropSection);

        // 效果: always the same list; only the material's number of frames greys some
        effectSection = new InspectorSection("效果");
        var radios = new WrappingFlowPanel { BackColor = Theme.Card, Margin = new Padding(0, 0, 0, 2) };
        effectRadios = Geo.Effects.Select(p => new RadioButton { Text = Geo.EffectName(p), Tag = p, AutoSize = true, Margin = new Padding(0, 2, 12, 2) }).ToArray();
        foreach (var r in effectRadios)
        {
            r.CheckedChanged += (_, _) => { if (r.Checked && !loading) _ = ApplyEffect((string)r.Tag!); };
            radios.Controls.Add(r);
        }
        effectRadioRow = radios;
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
        var reframe = LayoutUi.Button("重新取帧", ApplyFrames, "按这里的帧数和起止重新从素材里取帧", tips);
        frames.Controls.Add(reframe);
        pickFramesButton = LayoutUi.Button("自己选帧…", () => _ = ChooseFrames(), "播放素材，在时间轴下面的一排小图里一帧一帧地选", tips);
        frames.Controls.Add(pickFramesButton);
        framesRow = frames;
        effectSection.Body.Controls.Add(Captioned("取帧", frames));
        effectSection.Body.Controls.Add(framesNote);
        // 画面方向: the button 画面转 90° (here, in 位置, and on the disc next to the arrow) turns the picture; this row, the
        // same thing as a list, is not shown
        foreach (var (_, name) in TurnNames) turnCombo.Items.Add(name);
        turnCombo.SelectionChangeCommitted += (_, _) => ApplyTurnCombo();
        turnRow = Captioned("画面方向", turnCombo);
        turnRow.Visible = false;
        rangeCombo.SelectionChangeCommitted += (_, _) => ApplyRange();
        rangeRow = Captioned("载波范围", rangeCombo);
        effectSection.Body.Controls.Add(rangeRow);
        effectSection.Body.Controls.Add(rangeNote);
        var conv = new FlowLayoutPanel { AutoSize = true, WrapContents = false, BackColor = Theme.Card, Margin = Padding.Empty };
        convCombo.Width = 170;
        convBox.Width = 70;
        conv.Controls.Add(convCombo);
        conv.Controls.Add(convBox);
        conv.Controls.Add(convUnit);
        convCombo.SelectionChangeCommitted += (_, _) => { ConvState(); ApplyConv(); };
        convBox.Committed += () => { if (ConvMode() == "mm") ApplyConv(); };
        tips.SetToolTip(convBox, Lang.T("只有选“每帧固定平移”时才用这个数。"));
        tips.SetToolTip(convCombo, Lang.T("把各帧对齐，让画面不糊。"));
        tips.SetToolTip(turnCombo, Lang.T("录屏横着存的选“顺时针转 90°”。"));
        tips.SetToolTip(maskBox, Lang.T("平移后两侧各帧不一样的那一条不点亮。"));
        convRow = Captioned("会聚", conv);
        effectSection.Body.Controls.Add(convRow);
        effectSection.Body.Controls.Add(convNote);
        effectSection.Body.Controls.Add(maskBox);
        maskBox.CheckedChanged += (_, _) => { if (!loading && Selected is int k) _ = Edit(k, new JsonObject { ["mask_edges"] = maskBox.Checked }); };
        depthBox3d.Width = 70;
        depthRow3d = Captioned("立体感 / mm", depthBox3d);
        effectSection.Body.Controls.Add(depthRow3d);
        effectSection.Body.Controls.Add(depthNote3d);
        depthBox3d.Committed += ApplyDepth3d;
        floatDepthBox.Width = 70;
        floatRow = Captioned("前后差 / mm", floatDepthBox);
        effectSection.Body.Controls.Add(floatRow);
        effectSection.Body.Controls.Add(repaintButton);
        effectSection.Body.Controls.Add(floatNote);
        var colourFlow = new FlowLayoutPanel { AutoSize = true, WrapContents = true, BackColor = Theme.Card, Margin = Padding.Empty };
        colourFlow.Controls.Add(figureColourBox);
        colourFlow.Controls.Add(backColourBox);
        figureColourBox.CheckedChanged += (_, _) => ApplyFloatColours();
        backColourBox.CheckedChanged += (_, _) => ApplyFloatColours();
        figureRow = Captioned("颜色", colourFlow);
        effectSection.Body.Controls.Add(figureRow);
        effectSection.Body.Controls.Add(figureNote);
        floatDepthBox.Committed += ApplyFloatDepth;
        repaintButton.Click += (_, _) => _ = RepaintFigure();
        var arcFlow = new FlowLayoutPanel { AutoSize = true, WrapContents = true, BackColor = Theme.Card, Margin = Padding.Empty };
        arcButton = LayoutUi.Button("选弧线…", () => _ = AdjustArc(), "在 3D 里重新选弧线、隐藏部件或动画帧，视角会重新渲染", tips);
        arcFlow.Controls.Add(arcState);
        arcFlow.Controls.Add(arcButton);
        modelRow = Captioned("弧线", arcFlow);
        effectSection.Body.Controls.Add(modelRow);
        // (a row whose text wraps: in English the drawing's words are longer than the panel is wide)
        var drawFlow = new WrappingFlowPanel { BackColor = Theme.Card, Margin = Padding.Empty };
        drawButton = LayoutUi.Button("选画法…", () => _ = ChooseDrawing(), "看着预览挑：二值全息还是光栅拼接，光照原样还是描边平涂，哪种灰档、多粗的线", tips);
        drawFlow.Controls.Add(drawState);
        drawFlow.Controls.Add(drawButton);
        drawRow = Captioned("画法", drawFlow);
        effectSection.Body.Controls.Add(drawRow);
        var lightFlow = new WrappingFlowPanel { BackColor = Theme.Card, Margin = Padding.Empty };
        lightButton = LayoutUi.Button("选光照…", () => _ = ChooseLighting(), "摆灯：跟随镜头还是固定在模型上，几盏灯、从哪边照、多亮，背光面多暗，要不要投影", tips);
        lightFlow.Controls.Add(lightState);
        lightFlow.Controls.Add(lightButton);
        lightRow = Captioned("光照", lightFlow);
        effectSection.Body.Controls.Add(lightRow);
        modelNote.Text = RealModelNote;
        effectSection.Body.Controls.Add(modelNote);
        viewsBox.Width = 70;
        viewsRow = Captioned("帧数", viewsBox);
        effectSection.Body.Controls.Add(viewsRow);
        viewsBox.Committed += ApplyViews;
        eyeBox.Width = 70;
        eyeRow = Captioned("观看距离 / cm", eyeBox);
        effectSection.Body.Controls.Add(eyeRow);
        effectSection.Body.Controls.Add(eyeNote);
        eyeBox.Committed += ApplyEye;
        effectSection.Body.Controls.Add(cwriteBox);                   // 立体 and 黑白动画: before 沿轨道错开
        effectSection.Body.Controls.Add(cwriteNote);
        cwriteBox.CheckedChanged += (_, _) => ApplyCWrite();
        effectSection.Body.Controls.Add(trackBox);                    // for every effect: last in the section
        effectSection.Body.Controls.Add(trackNote);
        trackBox.CheckedChanged += (_, _) => ApplyTrackStagger();
        stack.Controls.Add(effectSection);

        // 大图: the two ways of turning the disc for the parts beyond the middle
        bigSection = new InspectorSection("大图");
        bigSection.Body.Controls.Add(bigNote);
        var spinRow = new WrappingFlowPanel { BackColor = Theme.Card, Margin = new Padding(0, 2, 0, 2) };
        foreach (var r in new[] { spinBothRadio, spinCwRadio })
        {
            r.CheckedChanged += (_, _) => { if (r.Checked && !loading) ApplySpinWays((string)r.Tag!); };
            spinRow.Controls.Add(r);
        }
        bigSection.Body.Controls.Add(spinRow);
        bigSection.Body.Controls.Add(bigWhy);
        bigSection.Visible = false;
        stack.Controls.Add(bigSection);

        // 亮度
        brightSection = new InspectorSection("亮度");
        brightSection.Body.Controls.Add(brightSlider);
        brightSlider.Live += (s, v) => TryBrightness(v);
        brightSlider.Commit += (s, v) => _ = CommitBrightness(v);
        stack.Controls.Add(brightSection);

        // 调色（这幅图）
        adjustSection = new InspectorSection("调色");
        objectAdjust = new AdjustPanel(forObject: true, () => { if (Selected is int k) _ = AutoAdjust(k); });
        objectAdjust.Live += a => TryAdjust(a, project: false);
        objectAdjust.Commit += a => _ = CommitAdjust(a, project: false);
        adjustSection.Body.Controls.Add(objectAdjust);
        stack.Controls.Add(adjustSection);

        // the project page (nothing selected)
        projectSection = new InspectorSection("工程");
        projectSection.Body.Controls.Add(projectNote);
        projectSection.Body.Controls.Add(LayoutUi.Button("放一张内置测试图", () => _ = AddChart(), "在空着的钟点位置放一张测试图，用来检查刻录", tips));
        stack.Controls.Add(projectSection);
        calSection = new InspectorSection("标定");
        calSection.Body.Controls.Add(calNote);
        calSection.Body.Controls.Add(LayoutUi.Button("DIS 标定…", () => StudioDialogs.Calibration(this), "看或换这张盘用的标定", tips));
        stack.Controls.Add(calSection);
        viewingSection = new InspectorSection("观看");
        viewingSection.Body.Controls.Add(reverseBox);
        viewingSection.Body.Controls.Add(reverseNote);
        lampBox.Width = 70;
        viewingSection.Body.Controls.Add(Captioned("设计灯距 / cm", lampBox));
        viewingSection.Body.Controls.Add(lampNote);
        reverseBox.CheckedChanged += (_, _) => _ = ApplyViewing();
        lampBox.Committed += () => _ = ApplyViewing();
        stack.Controls.Add(viewingSection);
        writingSection = new InspectorSection("写法");
        writingSection.Body.Controls.Add(steerBox);
        writingSection.Body.Controls.Add(steerNote);
        writingSection.Body.Controls.Add(rowsNote);
        writingSection.Body.Controls.Add(darkBox);
        writingSection.Body.Controls.Add(darkNote);
        rowsNote.Visible = false;
        steerBox.CheckedChanged += (_, _) => _ = ApplyWriting();
        darkBox.CheckedChanged += (_, _) => _ = ApplyWriting();
        stack.Controls.Add(writingSection);
        projectAdjustSection = new InspectorSection("全部图调色");
        projectAdjust = new AdjustPanel(forObject: false, null);
        projectAdjust.Live += a => TryAdjust(a, project: true);
        projectAdjust.Commit += a => _ = CommitAdjust(a, project: true);
        projectAdjustSection.Body.Controls.Add(projectAdjust);
        projectAdjustSection.Body.Controls.Add(Note("对 3D 模型和测试图不起作用。"));
        stack.Controls.Add(projectAdjustSection);
        helpSection = new InspectorSection("怎么用");
        helpSection.Body.Controls.Add(new Label
        {
            AutoSize = true, ForeColor = Theme.Text, Margin = new Padding(0, 2, 0, 2),
            Text = "· 点“导入素材…”或把文件从资源管理器拖进窗口，素材就到了左边的素材架；双击素材或把它拖到盘上，就打开“放到盘上”。\n" +
                   "· 点盘面上的图选中它：拖动移位；拖四角缩放，按住 Shift 不锁比例；拖蓝色箭头定观看方向，按住 Alt 不吸附。\n" +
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
            projectSection.Visible = calSection.Visible = viewingSection.Visible = writingSection.Visible = projectAdjustSection.Visible
                = helpSection.Visible = !obj;
            if (k is not int i)
            {
                cropSection.Visible = adjustSection.Visible = bigSection.Visible = false;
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
            cropNote.Text = info.Crop is null ? "没有裁剪。双击盘面上的图也能进入裁剪。"
                : $"保留原图的 左 {Pct(info.Crop[0])} 到 {Pct(info.Crop[2])}、上 {Pct(info.Crop[1])} 到 {Pct(info.Crop[3])}";
            turnButton.Enabled = CanTurnPicture(i);
            tips.SetToolTip(turnButton, CanTurnPicture(i) ? "箭头不动，画面在箭头下顺时针转 90°，宽高互换，裁剪跟着转。点到画面里人的脚朝着箭头为止。"
                                                          : TurnWhyNot(i));
            RefreshEffect(i, info, o, f);
            RefreshBig(i, o);
            brightSection.Visible = !info.Chart;
            brightSlider.SetValue(Math.Round(info.Brightness * 100));
            // a 3D model's hologram is made from the model: picture adjustments would change only the preview
            adjustSection.Visible = !info.Chart && info.Sampling == "cells" && (o["source"] as JsonObject)?["model"] is not JsonObject;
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
        var src0 = o["source"] as JsonObject;
        // 立体 made from one photograph with more than two views is built as a 黑白动画: it is still 立体 here
        bool depthViews = preset == "animation" && src0?["depth3d"] is JsonObject;
        // 人物浮动 and 3D 模型 are effects of their own (made in 放到盘上): no radio of the list is them, and another
        // effect would throw the cut-out figure or the model away
        bool floatKind = src0?["float"] is JsonObject && preset is "animation" or "color";
        bool modelKind = src0?["model"] is JsonObject && preset == "animation";
        effectRadioRow.Visible = !info.Chart && !floatKind && !modelKind;
        foreach (var r in effectRadios)
        {
            string p = (string)r.Tag!;
            r.Checked = p == (depthViews ? "stereo" : preset);
            r.Enabled = editable && !floatKind && !modelKind && (p is "single" or "stereo" || total >= 2);   // 立体 also from one photograph
        }
        var reasons = new List<string>();
        if (info.Chart) reasons.Add("这是内置的测试图，没有别的效果。");
        else if (floatKind) reasons.Add("人物浮动。要换成别的效果，把素材重新放到盘上。");
        else if (modelKind) reasons.Add("3D 模型。二值全息还是光栅拼接，在下面的“选画法…”里改。");
        else if (preset is null) reasons.Add("这个对象是工程文件里按视图写的，效果不能在这里换。");
        else if (!info.HasSource) reasons.Add("这个对象不是从素材放上来的，效果不能在这里换；可以删掉后从素材重新放。");
        else if (total < 2) reasons.Add("动画和两帧切换要 2 帧以上的素材，比如视频、动图或图片序列；这件素材只有 1 张图。立体可以用它做，会自动估深度。");
        effectReason.Text = string.Join("\n", reasons);
        effectReason.Visible = reasons.Count > 0;
        aspectButton.Enabled = !info.Chart;
        effectNote.Text = f is not null && preset is not null && !info.Chart ? Geo.ViewNote(preset, f.CX, f.CY, f.Arrow, LaidModel(o)) : "";
        // the material brought its own colour (grey with a coloured part; importer.own_colour_tint)
        if (!info.Chart && o["tint"] is JsonObject own && Js.Truthy(Js.Get(own, "auto")))
        {
            int view = (int)(Ui.Reply.L(own["view"]) ?? 2);
            effectNote.Text += (effectNote.Text.Length > 0 ? "\n" : "") + $"第 {view} 张图里带颜色的那一小块按原图的颜色上色。";
        }
        effectNote.Visible = effectNote.Text.Length > 0;
        // the effect's note says how to turn the disc and look: the facing note under the arrow would say it again
        // (it stays the status line while the arrow is dragged)
        facingNote.Visible = !effectNote.Visible;

        // 取帧: only 动画 chooses how many; 彩色 takes 6 (9 with the wide range, 2 colour pictures), greyed with why; every
        // effect made from a material of several frames can have its frames chosen one by one (自己选帧)
        var src = o["source"] as JsonObject;
        bool framed = info.HasSource && total >= 2 && preset is "animation" or "color" or "stereo" or "flip" or "colorflip" or "single";
        framesRow.Parent!.Visible = framed;
        framesNote.Visible = framed;
        if (framed)
        {
            // 动画 chooses 2 to AnimationMost, 彩色 2 to its carriers (6, 9 with the wide range). The box shows
            // what the object has (9 frames show as 9, not capped at 8)
            int have = o["frames"] is JsonArray fa ? fa.Count : preset switch { "single" => 1, "stereo" or "flip" or "colorflip" => 2, _ => (int)(Ui.Reply.L(src?["count"]) ?? 2) };
            int most = preset switch { "color" => ColourMost(o, have), "animation" => Ui.StudioDialogs.AnimationMost, _ => 8 };
            // no more than the material has, once the engine has said how many
            bool known = SourceKnown(k);
            countBox.Minimum = Math.Min(2, have);
            countBox.Maximum = Math.Max(known ? Math.Min(most, total) : most, have);
            firstBox.Maximum = lastBox.Maximum = known ? Math.Max(0, total - 1) : 999999;
            countBox.Show(have);
            countBox.Enabled = preset is "animation" or "color";
            firstBox.Show(src?["first"] is JsonNode fn && Js.Py(fn) is not null ? (double)Js.Int(fn) : 0);
            object? last = src?["last"] is JsonNode ln ? Js.Py(ln) : null;
            lastBox.Show(last is not null ? (double)Js.Int(last) : Math.Max(0, total - 1));
            string fixedText = preset switch
            {
                "color" => $"彩色动画可以取 2 到 {most} 帧。每帧只用一种颜色，"
                           + "画面动得多就有彩色重影；取 2 帧时左右眼各是完整的一帧。",
                "animation" => $"黑白动画可以取 2 到 {Ui.StudioDialogs.AnimationMost} 帧：帧数多了只让转动更顺，亮度、立体感和能转的范围都不变；"
                               + $"{Ui.StudioDialogs.StripesFrom} 帧以上横纹会明显。",
                "stereo" => "立体取 2 帧：前一帧给左眼，后一帧给右眼。",
                "flip" => "黑白两帧切换取 2 帧。",
                "colorflip" => "彩色两帧切换取 2 帧；颜色只在两个角度附近是对的。",
                _ => "单张图取 1 帧：从、到中间的那一帧。",
            };
            var picked = PicksOf(src);
            string which = picked is null ? "" : picked.Count <= 12 ? string.Join("、", picked)
                         : $"{string.Join("、", picked.Take(5))} … {string.Join("、", picked.TakeLast(3))}";
            framesNote.Text = (picked is { Count: > 0 } ? $"按你选的 {picked.Count} 帧：第 {which} 帧。改帧数或起止后点“重新取帧”，就回到均匀地取。\n" : "")
                              + fixedText + (total >= 2 ? $"\n素材共 {total} 帧，编号 0 到 {total - 1}；起大于止就倒着取。" : "");
        }

        // 画面方向 (the list is not shown: 画面转 90° does it)
        turnRow.Visible = false;
        if (info.HasSource)
        {
            int turn = src?["turn"] is JsonNode tn && Js.Py(tn) is not null ? (int)Py.FloorMod((long)Js.Int(tn), 360) : 0;
            turnCombo.SelectedIndex = Math.Max(0, Array.FindIndex(TurnNames, t => t.Turn == turn));
        }

        // 载波范围
        // (人物浮动 with its background in colour has its two frames on the standard colour carriers: nothing to choose)
        string? range = src?["float"] is JsonObject && preset == "color" ? null : PeriodRange(o);
        rangeRow.Visible = range is not null;
        // what the untried ranges cost, under the combo while one of them is chosen
        rangeNote.Text = range switch
        {
            "full" => "用满：两头的几个视角可能偏淡或偏暗、带重影。",
            "wide" => "加宽：两头几帧可能偏暗、有重影。",
            _ => "",
        };
        rangeNote.Visible = rangeNote.Text.Length > 0;
        if (range is not null)
        {
            rangeOptions = IsModelObject(o)
                ? [("default", "默认"), ("full", "用满")]                    // 20.4T→7.5T, 22T→6.4T
                : preset == "color"
                ? [("standard", "标准：最多 6 帧"), ("wide", "加宽：最多 9 帧")]
                : [("standard", "标准"), ("wide", "加宽")];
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
        bool fromDepth = d3 is not null && preset is "stereo" or "animation";
        depthRow3d.Visible = depthNote3d.Visible = fromDepth;
        if (fromDepth)
        {
            depthBox3d.Show(d3!["depth_mm"] is JsonNode dm && Js.Py(dm) is not null ? Js.Float(dm) : 8.0);
            convRow.Visible = maskBox.Visible = convNote.Visible = false;
        }

        // 人物浮动 (its source has "float"): the figure is the same in every frame, there is nothing to converge
        var floatOf = src?["float"] as JsonObject;
        bool floating = floatOf is not null && preset is "animation" or "color";
        floatRow.Visible = floatNote.Visible = repaintButton.Visible = floating;
        bool colourFigure = floating && Js.Py(floatOf!["figure"]) as string is "colour" or "color";
        bool colourBack = floating && Js.Py(floatOf!["background"]) as string is "colour" or "color";
        figureRow.Visible = floating;
        figureNote.Text = FloatColourNote(colourFigure, colourBack);
        figureNote.Visible = floating && figureNote.Text.Length > 0;
        if (floating)
        {
            floatDepthBox.Show(floatOf!["depth_mm"] is JsonNode fm && Js.Py(fm) is not null ? Js.Float(fm) : 8.0);
            figureColourBox.Checked = colourFigure;
            backColourBox.Checked = colourBack;
            convRow.Visible = maskBox.Visible = convNote.Visible = false;
        }
        // 3D 模型 (its source has "model"): 二值全息, or drawn as outlines and flat tones (its "drawing"); its
        // arc is chosen in 3D, nothing to converge or turn
        var modelOf = src?["model"] as JsonObject;
        bool model = modelOf is not null && preset == "animation";
        modelRow.Visible = drawRow.Visible = lightRow.Visible = modelNote.Visible = model;
        if (model)
        {
            ModelArc? arc = null;
            try { arc = ModelArc.FromJson(modelOf!["arc"]); } catch (FormatException) { }
            int hiddenN = modelOf!["hidden"] is JsonArray hn ? hn.Count : 0;
            arcState.Text = (arc is null ? "默认弧线" : Ui.PlaceDialog.ArcText(arc)) + (hiddenN > 0 ? $"，隐藏 {hiddenN} 个部件" : "")
                            + (Ui.Reply.L(modelOf["frame"]) is long mf ? $"，第 {mf} 帧" : "");
            arcButton.Enabled = info.HasSource;
            var drawing = ModelDrawing.Of(o);
            string write = ModelWrite.Of(o);
            drawState.Text = ModelDrawing.Words(write, drawing);
            drawButton.Enabled = info.HasSource;
            lightState.Text = Ui.ModelLighting.Of(o).Words();
            lightButton.Enabled = info.HasSource;
            modelNote.Text = write == ModelWrite.Mosaic ? DrawnModelNote : RealModelNote;
            turnRow.Visible = false;
            turnButton.Enabled = false;                                 // nor by quarter turns (server._import_model refuses them)
            // 载波范围 stays (set above): 20.4T→7.5T or 用满 (a 3D model has no 16T→8.5T)
            convRow.Visible = maskBox.Visible = convNote.Visible = false;
        }
        // 帧数: how many frames the 人物浮动 has, how many views the photograph's 立体 has
        viewsRow.Visible = (floating && !colourBack || fromDepth) && info.HasSource;     // a background in colour has two frames
        if (viewsRow.Visible)
        {
            viewsBox.Show(o["frames"] is JsonArray vf ? vf.Count : 2);
            // the photograph's 立体 counts views (as 放到盘上 and the status say), 人物浮动 frames
            if (viewsRow.Controls.Count > 0 && viewsRow.Controls[0] is Label vl) vl.Text = Lang.T(fromDepth ? "视角数" : "帧数");
        }

        // 观看距离: only where it is used: an animation of
        // more than two frames (two are the fixed byte pair), 立体 (two views fit any distance from about 26 cm), 人物浮动
        // (its background slides for it) and a 3D model; colour, the flips and a single picture are made for 50 cm
        double eye = o["eye_distance_mm"] is JsonNode en && Js.Py(en) is not null ? Js.Float(en) / 10.0 : 50.0;
        int frameCount = o["frames"] is JsonArray efa ? efa.Count : 0;
        bool eyeUsed = info.HasSource && (preset == "stereo" || model || floating && preset == "animation"
                       || preset == "animation" && (frameCount != 2 || o["periods"] is not null));
        eyeRow.Visible = eyeNote.Visible = eyeUsed;
        // a 3D model: down to 15 cm; a number below the floor in a project file is shown as it is
        eyeBox.Minimum = Math.Min(model ? 15 : preset == "stereo" ? 26 : 20, (int)Math.Floor(eye));
        eyeBox.Show(eye);
        eyeBox.Enabled = eyeUsed;
        eyeNote.Text = preset switch
        {
            "animation" when model => "按这个距离设计，15 到 150 cm，默认 50 cm。",
            "animation" => "近一点看就设小一点：按这个距离排帧；放不下时提示里会说。默认 50 cm。",
            "stereo" => "按这个距离设计，26 到 150 cm，默认 50 cm。",
            _ => "",
        };

        // 沿轨道错开: every object whose views alternate by track and that has no tint (server.track_stagger_fits)
        bool trackFits = !info.Chart && !Js.Truthy(o["tint"])
                         && (Js.Py(o["interleave"]) as string ?? "tracks") == "tracks";
        trackBox.Visible = trackNote.Visible = trackFits;
        trackBox.Checked = trackFits && Js.Truthy(o["track_stagger"]);

        // 无横纹写法: 立体, 黑白动画 (人物黑白 too) and 黑白两帧切换 without a tint, turned left and right or tilted
        // (presets.c_write_problem says the rest: more than 64 frames)
        bool cwFits = preset is "stereo" or "animation" or "flip" && !info.Chart && !Js.Truthy(o["tint"]) && !colourFigure && !colourBack && !model
                      && (Js.Py(o["interleave"]) as string ?? "tracks") == "tracks";
        if (model) trackBox.Visible = trackNote.Visible = false;       // always written stripe-free: no turns to stagger
        cwriteBox.Visible = cwriteNote.Visible = cwFits;
        cwriteBox.Checked = cwFits && Js.Truthy(o["c_write"]);
        // where it cannot be had now (more than 64 frames) the box is greyed and says so; ticked, it comes back by itself
        // when the object is changed back (presets.build_object writes it turn by turn)
        string? cwWhy = null;
        if (cwFits && frameCount > Ui.StudioDialogs.CWriteMost) cwWhy = $"超过 {Ui.StudioDialogs.CWriteMost} 帧用不了无横纹写法，按一圈写一帧来写。";
        cwriteBox.Enabled = cwFits && cwWhy is null;
        cwriteNote.Text = cwWhy ?? CWriteText;
        // with 无横纹写法 at work there are no turns to stagger: 沿轨道错开 is not shown
        if (cwriteBox.Checked && cwWhy is null) trackBox.Visible = trackNote.Visible = false;
        trackBox.Enabled = true;
    }

    /// <summary>无横纹写法 switched on or off: written through the engine (one undo step). Switched on where no NVIDIA
    /// card can be used: a message box says why, and the box is unticked again.</summary>
    async void ApplyCWrite()
    {
        if (loading || canvas.Selected is not int k || k >= doc.Count) return;
        bool on = cwriteBox.Checked;
        if (Js.Truthy(Written(k, "c_write")) == on) return;
        if (on && !await GpuGate.Ensure(this, engine, "无横纹写法"))
        {
            loading = true;
            cwriteBox.Checked = false;
            loading = false;
            return;
        }
        if (canvas.Selected != k || k >= doc.Count) return;
        _ = Edit(k, new JsonObject { ["c_write"] = on },
                 note: on ? "无横纹写法打开了。Ctrl+Z 撤销。" : "无横纹写法关掉了。Ctrl+Z 撤销。");
    }

    internal CheckBox CWriteBox => cwriteBox;

    /// <summary>The preview kit object k has now, or the one it had last (while a new one is being made: the 大图 group
    /// stays as it was instead of blinking).</summary>
    PreviewKit? KitOrLast(int k) =>
        canvas.Selected == k && SelectedKit is { } now ? now : kitOfIndex.TryGetValue(k, out var key) && kits.TryGetValue(key, out var last) ? last : null;

    /// <summary>大图: shown for a picture with parts looked at with the disc turned in its own plane, the way used ticked
    /// (the object's own, else the recommended one), the recommended one marked.</summary>
    void RefreshBig(int k, JsonObject o)
    {
        var kit = KitOrLast(k);
        bool show = kit?.SpinWays is not null;
        bigSection.Visible = show;
        if (!show) return;
        string rec = kit!.SpinRecommended ?? "both";
        spinBothRadio.Text = Lang.T("对称：往右、往左都转，每处转得少") + (rec == "both" ? Lang.T("（推荐）") : "");
        spinCwRadio.Text = Lang.T("顺时针：只往右转") + (rec == "clockwise" ? Lang.T("（推荐）") : "");
        string used = Js.Py(o["spin_ways"]) as string ?? rec;
        spinBothRadio.Checked = used == "both";
        spinCwRadio.Checked = used == "clockwise";
        bigNote.Text = kit.SpinFromDeg is double from
            ? $"图上离中线超过约 {from:0}° 的部分要转盘看：盘面正对自己，像拧方向盘那样转，转到那里再左右转。这里选怎么转。"
            : "图的两边要转盘看：盘面正对自己，像拧方向盘那样转，转到那里再左右转。这里选怎么转。";
        bigWhy.Text = $"这幅图绕盘心跨过约 {kit.SpinSpanDeg:0}°。不到 180° 推荐对称：转得少，往右往左都要转。" +
                      "超过 180° 推荐顺时针：只往右转，最边上要转到将近 90°。";
    }

    /// <summary>大图 again for the selected object, when its preview kit has come (the group needs the kit's numbers).</summary>
    void RefreshBigSelected()
    {
        if (canvas.Selected is not int k || k >= doc.Count) return;
        bool was = loading;
        loading = true;
        try { RefreshBig(k, doc.Objects[k] as JsonObject ?? new JsonObject()); }
        finally { loading = was; }
    }

    /// <summary>大图's way of turning chosen: written through the engine (one undo step).</summary>
    void ApplySpinWays(string ways)
    {
        if (loading || canvas.Selected is not int k || k >= doc.Count) return;
        string used = Js.Py(Written(k, "spin_ways")) as string ?? KitOrLast(k)?.SpinRecommended ?? "both";
        if (used == ways) return;
        _ = Edit(k, new JsonObject { ["spin_ways"] = ways },
                 note: ways == "both" ? "大图改成对称转法。Ctrl+Z 撤销。" : "大图改成顺时针转法。Ctrl+Z 撤销。");
    }

    internal InspectorSection BigSection => bigSection;
    internal RadioButton SpinBothRadio => spinBothRadio;
    internal RadioButton SpinCwRadio => spinCwRadio;

    /// <summary>沿轨道错开 switched on or off: written through the engine (one undo step).</summary>
    void ApplyTrackStagger()
    {
        if (loading || canvas.Selected is not int k || k >= doc.Count) return;
        bool on = trackBox.Checked;
        if (Js.Truthy(Written(k, "track_stagger")) == on) return;
        _ = Edit(k, new JsonObject { ["track_stagger"] = on },
                 note: on ? "沿轨道错开打开了。Ctrl+Z 撤销。" : "沿轨道错开关掉了。Ctrl+Z 撤销。");
    }

    internal CheckBox TrackBox => trackBox;

    /// <summary>The most frames colour object o takes: its carriers (6 standard, 9 wide; one written in the project
    /// file: at least what it has).</summary>
    static int ColourMost(JsonObject o, int have) => PeriodRange(o) switch
    {
        "standard" => 6,
        "wide" => 9,
        _ => Math.Max(6, have),
    };

    /// <summary>A 3D model object: its carrier range is "default" (20.4T→7.5T) or "full" (no 16T→8.5T).</summary>
    static bool IsModelObject(JsonObject o) => (o["source"] as JsonObject)?["model"] is JsonObject;

    /// <summary>0, or ±1 for a 3D model whose arc lays it along the track with its head on the picture's right / left
    /// (ModelArc.HeadSide; the engine's presets.model_laid): stood up by turning the disc, looked at by tilting.</summary>
    internal static int LaidModel(JsonObject o)
    {
        if (!IsModelObject(o)) return 0;
        var arc = (o["model"] as JsonObject)?["arc"] ?? ((o["source"] as JsonObject)?["model"] as JsonObject)?["arc"];
        try { return arc is not null ? ModelArc.FromJson(arc).HeadSide : 0; }
        catch (FormatException) { return 0; }
    }

    static string? PeriodRange(JsonObject o)
    {
        if (IsModelObject(o))
        {
            if (o.ContainsKey("periods") && o["periods"] is not null) return "custom";
            string band = (o["model"] as JsonObject)?["band"] is JsonNode b && Js.Py(b) is string s ? s : "default";
            return band is "default" or "full" ? band : "custom";
        }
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
        if (mode == "list") options.Add(("list", "工程文件里逐帧写的"));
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
    void ConvState()
    {
        convBox.Enabled = convUnit.Enabled = ConvMode() == "mm";
        maskBox.Enabled = ConvMode() != "none";                         // nothing is shifted: no edge to mask
    }

    // ---- what the material has (the number of frames decides which effects are possible) --------------------------
    readonly Dictionary<string, int> probed = [];
    readonly HashSet<string> probing = [];

    /// <summary>How many frames the material of object k has: asked of the engine once (probe); until it answers, what
    /// the object itself shows (its frames, or a guess from the kind of file).</summary>
    int SourceFrames(int k, ObjectInfo info)
    {
        var source = doc.SourceOf(k);
        if (source is null) return info.Pictures;
        // one picture, or a model: 人物浮动, 立体 from a photograph, 3D 模型 (their own frames are made from it; known
        // without asking the engine, which can take seconds to open a model)
        if (doc.Objects[k] is JsonObject ok && ok["source"] is JsonObject so
            && (so["model"] is JsonObject || so["float"] is JsonObject || so["depth3d"] is JsonObject)) return 1;
        int guess = Math.Max(info.Pictures, Guess(source));
        string key = StudioSettings.SourceKey(source);
        if (probed.TryGetValue(key, out int n)) return n;
        if (probing.Add(key)) _ = Probe(key, source);
        return guess;
    }

    /// <summary>Whether the engine has said how many frames object k's material has (else SourceFrames guesses).</summary>
    bool SourceKnown(int k) => doc.SourceOf(k) is JsonNode source && probed.ContainsKey(StudioSettings.SourceKey(source));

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
        string where = doc.OnDisk ? doc.Path! : $"还没有存过。第一次保存时选位置，默认 {doc.Path}";
        projectNote.Text = $"{where}\n{doc.Count} 个对象" + (doc.OnDisk ? doc.Dirty ? "，有没保存的改动" : "，已保存" : "");
        projectAdjust.Show(doc.Data["adjust"]);
        var viewing = doc.Data["viewing"] as JsonObject;
        reverseBox.Checked = Js.Truthy(viewing?["reverse_turn"]);
        lampBox.Show(Ui.Reply.D(viewing?["lamp_mm"]) is double lamp ? lamp / 10.0 : 100.0);
        var writing = doc.Data["writing"] as JsonObject;
        steerBox.Checked = Js.Truthy(writing?["steer_po"]);
        darkBox.Checked = Js.Truthy(writing?["dark_bg"]);
        rowsNote.Visible = steerBox.Checked && rowsNote.Text.Length > 0;
        RefreshCalibration();
    }

    /// <summary>The calibration lines, read again when the project's calibration changes, or DiscImageStudio's
    /// calibrations do (the time stamp of its presets file).</summary>
    void RefreshCalibration()
    {
        string cal = (doc.Data["calibration"]?.ToJsonString() ?? "null") + "|" + doc.Base + "|" + DisCalibrationsStamp();
        if (cal != calFor)
        {
            calFor = cal;
            calNote.Text = "正在读标定……";
            calNote.ForeColor = Theme.Muted;
            _ = AskCalibration(doc, cal);
        }
    }

    static string DisCalibrationsStamp()
    {
        try
        {
            string p = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "DiscImageStudio", "disc-presets.json");
            return File.Exists(p) ? File.GetLastWriteTimeUtc(p).Ticks.ToString(System.Globalization.CultureInfo.InvariantCulture) : "";
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or ArgumentException) { return ""; }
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
                else if (o["lines"] is JsonArray lines) calNote.Text = Ui.StudioDialogs.CalibrationShown(lines.Select(l => Js.Py(l) as string ?? ""));
                else calNote.Text = "标定没有说明。";
                // red when DiscImageStudio's newest calibration is another (its lines say which)
                calNote.ForeColor = Js.Truthy(o["stale"]) ? Ui.DialogLayout.Bad : Theme.Muted;
            }
        }
        catch (EngineError e)
        {
            if (d == doc) calNote.Text = Unknown(e) ? "标定：引擎还不会读，到“DIS 标定…”里看。" : "标定读不出来：" + e.Message;
            calFor = null;
        }
        catch (Exception e) { Fault(e); }
    }

    /// <summary>转向反转 or 设计灯距 changed: written into the project (one undo step) as server.Editor.set_project_viewing
    /// does: only what differs from the defaults (not reversed, 100 cm), no "viewing" at all when nothing does.</summary>
    async Task ApplyViewing()
    {
        if (loading) return;
        bool reverse = reverseBox.Checked;
        double cm = Math.Round(lampBox.Number);
        var was = doc.Data["viewing"] as JsonObject;
        bool wasReverse = Js.Truthy(was?["reverse_turn"]);
        double wasCm = Ui.Reply.D(was?["lamp_mm"]) is double mm ? mm / 10.0 : 100.0;
        if (reverse == wasReverse && Math.Abs(cm - wasCm) < 0.5) return;
        var v = new JsonObject();
        if (reverse) v["reverse_turn"] = true;
        if (Math.Abs(cm - 100) >= 0.5) v["lamp_mm"] = cm * 10.0;
        var d = doc;
        int structure = d.Structure;
        string note = reverse != wasReverse
            ? (reverse ? "转向反转打开了。" : "转向反转关掉了。")
            : $"设计灯距改成了 {cm:0} cm。";
        await Mutate(() =>
        {
            d.ChangeProject(data => { if (v.Count == 0) data.Remove("viewing"); else data["viewing"] = v; });
            return Status(note + "Ctrl+Z 撤销。");
        }, structure);
    }

    internal CheckBox ReverseBox => reverseBox;
    internal NumberBox LampBox => lampBox;

    /// <summary>管住纠错字节 or 暗背景 switched: written into the project (one undo step) as server.Editor.set_project_writing
    /// does: only what is on, no "writing" at all when nothing is.</summary>
    async Task ApplyWriting()
    {
        if (loading) return;
        bool steer = steerBox.Checked, dark = darkBox.Checked;
        var was = doc.Data["writing"] as JsonObject;
        bool wasSteer = Js.Truthy(was?["steer_po"]), wasDark = Js.Truthy(was?["dark_bg"]);
        if (steer == wasSteer && dark == wasDark) return;
        if (steer && !wasSteer && !await GpuGate.Ensure(this, engine, "管住纠错字节"))
        {
            loading = true;
            steerBox.Checked = false;
            loading = false;
            return;
        }
        var w = new JsonObject();
        if (steer) w["steer_po"] = true;
        if (dark) w["dark_bg"] = true;
        var d = doc;
        int structure = d.Structure;
        string note = steer != wasSteer
            ? (steer ? "管住纠错字节打开了。" : "管住纠错字节关掉了。")
            : (dark ? "暗背景打开了。" : "暗背景关掉了。");
        await Mutate(() =>
        {
            d.ChangeProject(data => { if (w.Count == 0) data.Remove("writing"); else data["writing"] = w; });
            return Status(note + "Ctrl+Z 撤销。");
        }, structure);
    }

    internal CheckBox SteerBox => steerBox;
    internal CheckBox DarkBox => darkBox;
    internal string RowsNoteText => rowsNote.Text;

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
        // a new effect gets 无横纹写法 when it can have it and this computer has an NVIDIA card (server._c_write_auto)
        var changes = new JsonObject { ["preset"] = preset, ["c_write"] = "auto" };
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
                if (picks is null) Status("没有换效果：选帧时点了取消。");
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
        if (wanted is not ("standard" or "wide" or "default" or "full")) return;
        var changes = new JsonObject { ["period_range"] = wanted };
        if (wanted is "default" or "full")              // a 3D model: its views are rendered again for the band's eyes
        {
            if (doc.Objects[k] is JsonObject mo && PeriodRange(mo) == wanted) return;
            if (!await GpuGate.Ensure(this, engine, "3D 模型")) { RefreshInspector(); return; }
            await Edit(k, changes, busy: "正在按新的载波范围重画 3D 模型的视角……", note: "载波范围改好了。Ctrl+Z 撤销。");
            return;
        }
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
                if (picks is null) Status("载波范围没有改：选帧时点了取消。");
                return;
            }
            changes["pick"] = new JsonArray(picks.Select(i => (JsonNode?)i).ToArray());
        }
        await Edit(k, changes, busy: "正在按新的载波范围重新生成……", note: "载波范围改好了。Ctrl+Z 撤销。");
    }

    /// <summary>What object k has written for `key` now (null when nothing). A typed value that is already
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
        if (!DepthModelReady(ApplyDepth3d)) return;
        // computed again at once, no question first (Ctrl+Z undoes it)
        _ = Edit(k, new JsonObject { ["depth3d"] = new JsonObject { ["depth_mm"] = mm } },
                 busy: "正在按新的立体感重新计算各个视角……", note: $"立体感改成了 {mm:0} mm。Ctrl+Z 撤销。");
    }

    /// <summary>帧数 of a 人物浮动, or the number of views of a 立体 made from one photograph (2: the left / right pair; more:
    /// a 黑白动画 of views): the frames are made again from what the object was made with.</summary>
    void ApplyViews()
    {
        if (loading || Selected is not int k || doc.Objects[k] is not JsonObject o || o["source"] is not JsonObject src) return;
        int n = (int)viewsBox.Value;
        int was = o["frames"] is JsonArray fa ? fa.Count : 2;
        if (n == was) return;
        string key = src["float"] is JsonObject ? "float" : src["depth3d"] is JsonObject ? "depth3d" : "";
        if (key == "") return;
        if (key == "depth3d" && !DepthModelReady(ApplyViews)) return;
        _ = Edit(k, new JsonObject { [key] = new JsonObject { ["frames"] = n } },
                 busy: key == "float" ? $"正在重新生成 {n} 帧……" : $"正在按深度重新生成 {n} 个视角……",
                 note: (key == "float" ? $"帧数改成了 {n}。" : $"视角改成了 {n} 个。") + "Ctrl+Z 撤销。");
    }

    void ApplyFloatDepth()
    {
        if (loading || canvas.Selected is not int k || k >= doc.Count || doc.Objects[k] is not JsonObject o) return;
        double mm = Math.Round(floatDepthBox.Number);
        double was = (o["source"] as JsonObject)?["float"] is JsonObject d && Ui.Reply.D(d["depth_mm"]) is double w ? w : 8.0;
        if (Math.Abs(mm - was) < 0.5) return;
        _ = Edit(k, new JsonObject { ["float"] = new JsonObject { ["depth_mm"] = mm } },
                 busy: "正在按新的前后差重新生成各帧……", note: $"前后差改成了 {mm:0} mm。Ctrl+Z 撤销。");
    }

    /// <summary>重新涂抹选人物…: the picture of a 人物浮动 object opened again with the strokes it was made with; the new
    /// strokes make its frames again (one undo step).</summary>
    async Task RepaintFigure()
    {
        if (loading || canvas.Selected is not int k || k >= doc.Count || doc.Objects[k] is not JsonObject o) return;
        if (o["source"] is not JsonObject src || src["float"] is not JsonObject fl || Ui.Reply.S(src["path"]) is not string file) return;
        int structure = doc.Structure;
        string folder = string.IsNullOrEmpty(doc.Path) ? "" : Path.GetDirectoryName(doc.Path) ?? "";
        string full = Path.GetFullPath(Path.Combine(folder, file));
        var choice = await StudioDialogs.PaintFigure(this, JsonValue.Create(full)!, Ui.Reply.S(o["name"]) ?? Path.GetFileName(full),
                                                     (int)(Ui.Reply.L(fl["turn"]) ?? 0), Ui.Reply.B(fl["flip_vertical"]), fl["strokes"] as JsonArray);
        if (choice is null || doc.Structure != structure || k >= doc.Count) return;
        await Edit(k, new JsonObject { ["float"] = new JsonObject { ["strokes"] = choice.Strokes.DeepClone() } },
                   busy: "正在按新涂的人物重新生成各帧……", note: "人物重新选好了。Ctrl+Z 撤销。");
    }

    /// <summary>颜色: the figure and the background of a 人物浮动 object each grey or in colour; the object is made again
    /// (one undo step).</summary>
    void ApplyFloatColours()
    {
        if (loading || canvas.Selected is not int k || k >= doc.Count || doc.Objects[k] is not JsonObject o) return;
        if ((o["source"] as JsonObject)?["float"] is not JsonObject fl) return;
        bool figure = figureColourBox.Checked, back = backColourBox.Checked;
        bool wasFigure = Ui.Reply.S(fl["figure"]) is "colour" or "color", wasBack = Ui.Reply.S(fl["background"]) is "colour" or "color";
        if (figure == wasFigure && back == wasBack) return;
        string words = HoloDocument.FloatWords(figure, back);
        _ = Edit(k, new JsonObject { ["float"] = new JsonObject { ["figure"] = figure ? "colour" : "bw", ["background"] = back ? "colour" : "bw" } },
                 busy: "正在重新生成人物浮动……", note: $"改成了“{words}”。Ctrl+Z 撤销。");
    }

    /// <summary>What the panel says under 颜色 (nothing for both grey).</summary>
    internal static string FloatColourNote(bool figure, bool back) => (figure, back) switch
    {
        (true, false) => "人物的颜色只在正对着看的角度对，左右一转会变色。",
        (false, true) => "真彩色只有左右眼两幅，背景只在两个位置之间换；拿稳在一个角度看最好。",
        (true, true) => "左右眼各一幅，背景只在两个位置之间换；拿稳在一个角度看最好。",
        _ => "",
    };

    internal CheckBox FigureColourBox => figureColourBox;
    internal CheckBox BackColourBox => backColourBox;
    internal string FigureNoteText => figureNote.Visible ? figureNote.Text : "";
    internal bool ViewsRowShown => viewsRow.Visible;
    internal ComboBox RangeCombo => rangeCombo;
    internal NumberBox FloatDepthBox => floatDepthBox;
    internal Button RepaintButton => repaintButton;

    /// <summary>调整弧线…: the 3D model of a model object opened again in 选弧线 with its arc, hidden parts and frame; a new
    /// choice renders its views again (one undo step).</summary>
    async Task AdjustArc()
    {
        if (loading || canvas.Selected is not int k || k >= doc.Count || doc.Objects[k] is not JsonObject o) return;
        if (o["source"] is not JsonObject src || src["model"] is not JsonObject md || Ui.Reply.S(src["path"]) is not string file) return;
        if (!await GpuGate.Ensure(this, engine, "3D 模型")) return;
        int structure = doc.Structure;
        string folder = string.IsNullOrEmpty(doc.Path) ? "" : Path.GetDirectoryName(doc.Path) ?? "";
        var full = JsonValue.Create(Path.GetFullPath(Path.Combine(folder, file)))!;
        int? frame = Ui.Reply.L(md["frame"]) is long fr ? (int)fr : null;
        string[]? hidden = md["hidden"] is JsonArray ha ? Ui.Reply.Strings(ha).ToArray() : null;
        JsonObject? info;
        try { info = await PlaceDialog.OpenModel(this, full, frame); }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException)
        {
            Status("打不开模型：" + e.Message);
            return;
        }
        if (info is null || doc.Structure != structure || k >= doc.Count) return;
        ModelArc? arc = null;
        try { arc = ModelArc.FromJson(md["arc"]); } catch (FormatException) { }
        var choice = await PlaceDialog.PickArc(this, this, full, Ui.Reply.S(o["name"]) ?? Path.GetFileName(file), info, arc, hidden, frame);
        if (choice is null || doc.Structure != structure || k >= doc.Count) return;
        var change = new JsonObject
        {
            ["arc"] = choice.Arc.ToJson(), ["hidden"] = new JsonArray(choice.Hidden.Select(s => (JsonNode?)s).ToArray()),
            ["frame"] = choice.Frame is int f ? JsonValue.Create(f) : null,
        };
        await Edit(k, new JsonObject { ["model"] = change }, busy: "正在按新的弧线渲染 32 个视角……",
                   note: "弧线改好了：" + PlaceDialog.ArcText(choice.Arc) + "。Ctrl+Z 撤销。");
    }

    internal Button ArcButton => arcButton;
    internal string ArcText => arcState.Text;

    /// <summary>选画法…: the pictures of a model object as it would be written (realistic and each drawing), for the size
    /// and crop it has now; another choice draws its 32 views again (one undo step).</summary>
    async Task ChooseDrawing()
    {
        if (loading || canvas.Selected is not int k || !IsModel(k)) return;
        if (!await GpuGate.Ensure(this, engine, "3D 模型的画法")) return;
        var d = doc;
        int structure = d.Structure;
        // a change still on its way to the engine (a resize just let go) first: the pictures are drawn for the object as it is
        await editGate.WaitAsync();
        editGate.Release();
        if (d != doc || d.Structure != structure || k >= d.Count || d.Objects[k] is not JsonObject o || !IsModel(k)) return;
        var current = ModelDrawing.Of(o);
        var pick = await StudioDialogs.PickDrawing(this, k, Ui.Reply.S(o["name"]) ?? d.Name(k), current, ModelWrite.Of(o));
        if (pick is null || d != doc || d.Structure != structure || k >= d.Count) return;
        // only the way of writing: the 32 views stay as they are (the same pictures for both)
        bool redraw = pick.Drawing != current;
        await Edit(k, new JsonObject { ["model"] = new JsonObject { ["drawing"] = pick.Drawing?.ToJson(), ["write"] = pick.Write } },
                   busy: redraw ? "正在按新的画法重画 32 个视角……" : "正在改写法……",
                   note: $"画法改成了“{ModelDrawing.Words(pick.Write, pick.Drawing)}”。Ctrl+Z 撤销。");
    }

    /// <summary>选光照…: the model opened with its lights round it (dragged, or typed) and the engine's middle view as it
    /// would be written; another lighting draws its 32 views again (one undo step).</summary>
    async Task ChooseLighting()
    {
        if (loading || canvas.Selected is not int k || !IsModel(k)) return;
        if (!await GpuGate.Ensure(this, engine, "3D 模型的光照")) return;
        var d = doc;
        int structure = d.Structure;
        await editGate.WaitAsync();                                   // a change on its way first (as 选画法)
        editGate.Release();
        if (d != doc || d.Structure != structure || k >= d.Count || d.Objects[k] is not JsonObject o || !IsModel(k)) return;
        if (o["source"] is not JsonObject src || src["model"] is not JsonObject md || Ui.Reply.S(src["path"]) is not string file) return;
        string folder = string.IsNullOrEmpty(d.Path) ? "" : Path.GetDirectoryName(d.Path) ?? "";
        var full = JsonValue.Create(Path.GetFullPath(Path.Combine(folder, file)))!;
        int? frame = Ui.Reply.L(md["frame"]) is long fr ? (int)fr : null;
        string[]? hidden = md["hidden"] is JsonArray ha ? Ui.Reply.Strings(ha).ToArray() : null;
        JsonObject? info;
        try { info = await Ui.PlaceDialog.OpenModel(this, full, frame); }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException)
        {
            Status("打不开模型：" + e.Message);
            return;
        }
        if (info is null || Ui.Reply.S(info["mesh"]) is not string mesh || d != doc || d.Structure != structure || k >= d.Count) return;
        ModelArc? arc = null;
        try { arc = ModelArc.FromJson(md["arc"]); } catch (FormatException) { }
        arc ??= ModelArc.FromJson(info["default_arc"]);
        var current = Ui.ModelLighting.Of(o);
        var pick = await StudioDialogs.PickLighting(this, k, Ui.Reply.S(o["name"]) ?? d.Name(k), current, ModelDrawing.Of(o), mesh, hidden, arc);
        if (pick is null || d != doc || d.Structure != structure || k >= d.Count) return;
        await Edit(k, new JsonObject { ["model"] = new JsonObject { ["lighting"] = pick.Lighting.ToJson() } },
                   busy: "正在按新的光照重画 32 个视角……", note: $"光照改成了“{pick.Lighting.Words()}”。Ctrl+Z 撤销。");
    }

    internal Button LightButton => lightButton;
    internal string LightText => lightState.Text;

    internal Button DrawButton => drawButton;
    internal string DrawText => drawState.Text;
    internal string ModelNoteText => modelNote.Visible ? modelNote.Text : "";

    /// <summary>The depth model (立体 from one photograph) is installed. Not: the download window opens, and once the
    /// model is there the change is made (`again`); closed without it, the panel goes back to what the object has.</summary>
    bool DepthModelReady(Action again)
    {
        if (ModelFiles.Ready(ModelFiles.Depth)) return true;
        _ = AskDepthModel(again);
        return false;
    }

    async Task AskDepthModel(Action again)
    {
        if (await Ui.ModelGate.Ensure(this, ModelFiles.Depth)) again();
        else RefreshInspector();
    }

    bool FromPhoto(int k) =>
        k < doc.Count && doc.Objects[k] is JsonObject o && Js.Py(o["preset"]) as string is "stereo" or "animation" && (o["source"] as JsonObject)?["depth3d"] is JsonObject;

    internal NumberBox DepthBox3d => depthBox3d;
    internal NumberBox EyeBoxForTests => eyeBox;

    async void ApplyEye()
    {
        if (loading || canvas.Selected is not int k) return;
        double cm = Math.Round(eyeBox.Number);
        double was = Ui.Reply.D(Written(k, "eye_distance_mm")) is double mm ? mm / 10.0 : 50.0;
        if (Math.Abs(cm - was) < 0.5) return;
        // a 3D model's views are rendered again on the card: asked as 选画法… and 选光照… do
        if (k < doc.Count && doc.Objects[k] is JsonObject eo && IsModelObject(eo) && !await GpuGate.Ensure(this, engine, "3D 模型"))
        {
            RefreshInspector();
            return;
        }
        if (canvas.Selected != k || k >= doc.Count) return;
        bool photo = FromPhoto(k);
        // a 立体 made from one photograph: its views are made again from the depth model's answer
        if (photo && !await Ui.ModelGate.Ensure(this, ModelFiles.Depth))
        {
            RefreshInspector();
            return;
        }
        if (canvas.Selected != k || k >= doc.Count) return;
        _ = Edit(k, new JsonObject { ["eye_distance_mm"] = Math.Abs(cm - 50) < 0.5 ? null : cm * 10.0 },
                 busy: photo ? "正在按新的观看距离重新计算各个视角……" : null,
                 note: (Math.Abs(cm - 50) < 0.5 ? "观看距离回到 50 cm。" : $"观看距离改成了 {cm:0} cm。") + "Ctrl+Z 撤销。");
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
