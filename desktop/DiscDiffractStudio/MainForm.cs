using System.Text.Json.Nodes;
using DiscDiffractStudio.Canvas;
using DiscDiffractStudio.Engine;
using DiscDiffractStudio.Model;
using DiscDiffractStudio.Ui;

namespace DiscDiffractStudio;

/// <summary>The main window: menu, a row of buttons, the material shelf and the object list | the disc | the property
/// sections and the diffraction preview, a status bar. Partial: MainForm.Files (open, save, close, drops),
/// MainForm.Edits (every change of the project), MainForm.Inspector (the property panel), MainForm.Background (checks, hints and preview from the engine).</summary>
public sealed partial class MainForm : Form, IStudioHost
{
    /// <summary>The program's name, the same in both languages.</summary>
    public static string AppName => EnglishName;
    public const string EnglishName = "Disc Diffraction Studio";
    public const string Version = "1.0.1";
    /// <summary>Where the source is published (GPL-3.0-or-later).</summary>
    public const string Homepage = "https://github.com/Neo-626/DiscDiffractStudio";

    readonly EngineClient engine;
    readonly Pictures pictures = new();
    readonly DiscCanvas canvas;
    readonly ListView list = new();
    readonly ImageList listMarks = new();
    readonly ShelfPanel shelf;
    readonly PreviewPanel preview = new() { Dock = DockStyle.Fill };
    readonly ToolTip tips = new();
    readonly ToolStripStatusLabel status = new() { Spring = true, TextAlign = ContentAlignment.MiddleLeft };
    readonly ToolStripStatusLabel engineLabel = new() { Text = "" };
    readonly ToolStripStatusLabel cursorLabel = new() { Text = "X 0.0  Y 0.0 mm" };
    readonly ToolStripMenuItem recentMenu = new("最近打开");
    readonly ToolStripMenuItem undoItem, redoItem, deleteItem, duplicateItem, upItem, downItem, turnItem, cropItem, uncropItem, aspectItem;
    readonly Button undoButton, redoButton;
    readonly EditorWorkspace workspace;
    readonly SplitContainer leftSplit, rightSplit;
    readonly SemaphoreSlim editGate = new(1, 1);
    readonly StudioSettings settings;
    HoloDocument doc;
    string? ringFor;
    bool loading;                                       // filling the panels: their events are not input
    bool syncingList;
    DateTime lastPanelUpdate;

    public MainForm(string? projectPath = null, EngineClient? engineClient = null, bool quiet = false)
    {
        Quiet = quiet;
        SuspendLayout();
        AutoScaleDimensions = new SizeF(96f / Theme.TestScale, 96f / Theme.TestScale);
        AutoScaleMode = AutoScaleMode.Dpi;
        Font = Theme.Main;
        BackColor = Theme.Window;
        ClientSize = new Size(1460, 940);
        MinimumSize = new Size(900, 560);
        StartPosition = FormStartPosition.CenterScreen;
        KeyPreview = false;
        settings = StudioSettings.Load();
        engine = engineClient ?? new EngineClient();
        engine.BusyChanged += () => { try { if (IsHandleCreated && !IsDisposed) BeginInvoke(ShowEngineBusy); } catch (Exception) { } };
        doc = HoloDocument.CreateNew(NewProjectPath());

        canvas = new DiscCanvas(pictures) { LevelOf = k => levels.TryGetValue(k, out var l) ? l : null, CanTurn = CanTurnPicture, TurnWhyNot = TurnWhyNot };
        canvas.SelectionChanged += _ => SelectionMoved();
        canvas.FrameCommitted += (k, f, mode) => _ = EditPlace(k, f, mode);
        canvas.Dragging += OnDragging;
        canvas.CursorMoved += (x, y) => cursorLabel.Text = $"X {Py.Fixed(x, 1)}  Y {Py.Fixed(y, 1)} mm";
        canvas.TurnRequested += k => _ = TurnPicture(k, 90);
        canvas.ContextRequested += ShowContextMenu;
        canvas.DoubleClicked += k => StartCrop(k);
        canvas.CropEnded += keep => _ = FinishCrop(keep);
        canvas.CropDragging += f => Status($"裁剪后 {Py.Fixed(f.W, 1)} × {Py.Fixed(f.H, 1)} mm。");
        canvas.DragCancelled += () => { Status("拖动取消了，图回到原处。"); RefreshInspector(); };
        canvas.Hint += h => { if (h is not null) Status(h); };
        canvas.Problem += Fault;
        canvas.Dropped += (data, at) => QueueDrop(data, at);
        pictures.Loaded += CropPictureArrived;                      // crop mode waits for the whole picture

        // ---- menu
        var menu = new MenuStrip { BackColor = Theme.Card, Padding = new Padding(6, 2, 0, 2), Font = Theme.Main };
        var file = new ToolStripMenuItem("文件");
        file.DropDownItems.Add(Item("新建", Keys.Control | Keys.N, () => _ = NewProject()));
        file.DropDownItems.Add(Item("打开…", Keys.Control | Keys.O, () => _ = OpenDialog()));
        file.DropDownItems.Add(Item("保存", Keys.Control | Keys.S, () => Save()));
        file.DropDownItems.Add(Item("另存为…", Keys.Control | Keys.Shift | Keys.S, () => SaveAs()));
        file.DropDownItems.Add(recentMenu);
        file.DropDownItems.Add(new ToolStripSeparator());
        file.DropDownItems.Add(Item("导入素材…", Keys.None, ImportMaterial));
        file.DropDownItems.Add(new ToolStripSeparator());
        file.DropDownItems.Add(Item("刻录光盘…", Keys.None, () => StudioDialogs.Burn(this)));
        file.DropDownItems.Add(Item("DIS 标定…", Keys.None, () => StudioDialogs.Calibration(this)));
        file.DropDownItems.Add(new ToolStripSeparator());
        file.DropDownItems.Add(Item("退出", Keys.None, Close));
        var edit = new ToolStripMenuItem("编辑");
        undoItem = Item("撤销", Keys.None, () => _ = Undo(), "Ctrl+Z");
        redoItem = Item("重做", Keys.None, () => _ = Redo(), "Ctrl+Y");
        duplicateItem = Item("复制一份", Keys.None, () => _ = Duplicate(), "Ctrl+D");
        deleteItem = Item("删除", Keys.None, () => _ = DeleteSelected(), "Delete");
        upItem = Item("上移", Keys.None, () => _ = MoveOrder(-1));
        downItem = Item("下移", Keys.None, () => _ = MoveOrder(1));
        turnItem = Item("画面转 90°", Keys.None, () => { if (Selected is int k) _ = TurnPicture(k, 90); });
        cropItem = Item("裁剪…", Keys.None, () => { if (Selected is int k) StartCrop(k); });
        uncropItem = Item("恢复整张图", Keys.None, () => _ = ClearCrop());
        aspectItem = Item("原图比例", Keys.None, () => _ = ResetAspect());
        edit.DropDownItems.AddRange([undoItem, redoItem, new ToolStripSeparator(), duplicateItem, deleteItem, upItem, downItem,
                                     new ToolStripSeparator(), turnItem, cropItem, uncropItem, aspectItem]);
        var view = new ToolStripMenuItem("视图");
        view.DropDownItems.Add(Item("整盘", Keys.None, canvas.FitDisc, "Ctrl+0"));
        view.DropDownItems.Add(Item("放大", Keys.None, () => canvas.ZoomCentre(1.25), "Ctrl++"));
        view.DropDownItems.Add(Item("缩小", Keys.None, () => canvas.ZoomCentre(1 / 1.25), "Ctrl+-"));
        var help = new ToolStripMenuItem("帮助");
        help.DropDownItems.Add(Item("使用说明", Keys.F1, () => StudioDialogs.Help(this)));
        help.DropDownItems.Add(Item(Lang.English ? "Language…" : "语言 / Language…", Keys.None, ChooseLanguage));
        help.DropDownItems.Add(Item("关于", Keys.None, About));
        menu.Items.AddRange([file, edit, view, help]);
        MainMenuStrip = menu;

        // ---- the row of buttons
        var toolbar = new WrappingFlowPanel { Dock = DockStyle.Top, BackColor = Theme.Card, Padding = new Padding(10, 6, 8, 6), MinimumSize = new Size(0, 48) };
        undoButton = LayoutUi.Button("撤销", () => _ = Undo(), "Ctrl+Z 撤销上一步", tips);
        redoButton = LayoutUi.Button("重做", () => _ = Redo(), "Ctrl+Y 重做", tips);
        toolbar.Controls.Add(LayoutUi.Button("打开", () => _ = OpenDialog(), "Ctrl+O 打开一个工程", tips));
        toolbar.Controls.Add(LayoutUi.Button("保存", () => Save(), "Ctrl+S 保存工程", tips));
        toolbar.Controls.Add(LayoutUi.Button("导入素材…", ImportMaterial, "把图片、图片序列、视频或动图放进左边的素材架", tips));
        toolbar.Controls.Add(undoButton);
        toolbar.Controls.Add(redoButton);
        toolbar.Controls.Add(LayoutUi.Button("整盘", canvas.FitDisc, "Ctrl+0 缩放到看得见整张盘", tips));
        toolbar.Controls.Add(LayoutUi.Button("DIS 标定…", () => StudioDialogs.Calibration(this), "换一份 DiscImageStudio 的 .discproj 标定", tips));
        var burn = new PrimaryButton { Text = "刻录光盘…", AutoSize = false, Size = new Size(104, 32), MinimumSize = new Size(104, 32), Margin = new Padding(8, 0, 4, 2) };
        burn.Click += (_, _) => LayoutUi.Run(this, () => StudioDialogs.Burn(this));
        tips.SetToolTip(burn, Lang.T("勾确认 → 点“刻录光盘”：生成 ISO（已有就沿用）→ 检查光驱 → 只刻一次 → 自动回读"));
        toolbar.Controls.Add(burn);

        // ---- left: the shelf above, the objects below
        shelf = new ShelfPanel(this) { Dock = DockStyle.Fill };
        shelf.GetLastFolder = () => settings.LastFolder;                       // the folder of the last import, across runs
        shelf.SetLastFolder = f => { settings.LastFolder = f; settings.Save(); };
        shelf.PlaceRequested += (m, at) => _ = PlaceMaterial(m, at);
        shelf.OpenRequested += p => Open(p);                          // a project file dropped onto the shelf
        var objects = new Panel { BackColor = Theme.Card, Padding = new Padding(12, 8, 12, 8), Dock = DockStyle.Fill };
        var objectsTitle = new Label { Text = "盘上的对象", Font = Theme.Bold, Dock = DockStyle.Top, AutoSize = false, Height = 28, Padding = new Padding(0, 0, 0, 6) };
        list.View = View.Details;
        list.FullRowSelect = true;
        list.HideSelection = false;
        list.MultiSelect = false;
        list.BorderStyle = BorderStyle.None;
        list.HeaderStyle = ColumnHeaderStyle.Nonclickable;
        list.Dock = DockStyle.Fill;
        list.SmallImageList = listMarks;
        listMarks.ImageSize = new Size(10, 16);
        listMarks.Images.Add("none", MarkImage(null));
        listMarks.Images.Add("error", MarkImage(Theme.DotRed));
        list.Columns.Add("名字", 70);
        list.Columns.Add("效果", 90);
        list.Columns.Add("位置", 80);
        list.SelectedIndexChanged += (_, _) =>
        {
            if (syncingList) return;
            int? k = list.SelectedIndices.Count > 0 ? list.SelectedIndices[0] : null;
            if (k == canvas.Selected) return;
            if (canvas.Cropping) _ = FinishCrop(true);
            canvas.Select(k);
            SelectionMoved();
        };
        var listButtons = new WrappingFlowPanel { Dock = DockStyle.Bottom, BackColor = Theme.Card, Padding = new Padding(0, 6, 0, 0) };
        listButtons.Controls.Add(LayoutUi.Button("上移", () => _ = MoveOrder(-1), "在列表里往前挪一位，画在下面", tips));
        listButtons.Controls.Add(LayoutUi.Button("下移", () => _ = MoveOrder(1), "在列表里往后挪一位，画在上面", tips));
        listButtons.Controls.Add(LayoutUi.Button("复制一份", () => _ = Duplicate(), "Ctrl+D 复制选中的对象，放在它右下 4 mm", tips));
        listButtons.Controls.Add(LayoutUi.Button("删除", () => _ = DeleteSelected(), "Delete 键删掉选中的对象，Ctrl+Z 可以撤销", tips));
        objects.Controls.Add(list);
        objects.Controls.Add(listButtons);
        objects.Controls.Add(objectsTitle);
        leftSplit = new SplitContainer { Orientation = Orientation.Horizontal, FixedPanel = FixedPanel.Panel1, BackColor = Theme.Window, TabStop = false, Dock = DockStyle.Fill };
        leftSplit.Panel1.Controls.Add(shelf);
        leftSplit.Panel2.Controls.Add(objects);
        // remembered only when the splitter is dragged: a SplitterMoved also comes when the window is resized,
        // which would otherwise keep the size of a small screen for good
        bool leftDrag = false;
        leftSplit.SplitterMoving += (_, _) => leftDrag = true;
        leftSplit.SplitterMoved += (_, _) =>
        {
            if (leftDrag && !loading && leftSplit.IsHandleCreated) { settings.ShelfHeight = (int)Math.Round(leftSplit.SplitterDistance * 96.0 / Theme.Dpi(this)); settings.Save(); }
            leftDrag = false;
        };

        // ---- right: the properties above, the preview below
        var inspectorPanel = BuildInspector();
        rightSplit = new SplitContainer { Orientation = Orientation.Horizontal, FixedPanel = FixedPanel.Panel2, BackColor = Theme.Window, TabStop = false, Dock = DockStyle.Fill };
        rightSplit.Panel1.Controls.Add(inspectorPanel);
        rightSplit.Panel2.Controls.Add(preview);
        bool rightDrag = false;
        rightSplit.SplitterMoving += (_, _) => rightDrag = true;
        rightSplit.SplitterMoved += (_, _) =>
        {
            if (rightDrag && !loading && rightSplit.IsHandleCreated) { settings.PreviewHeight = (int)Math.Round((rightSplit.Height - rightSplit.SplitterDistance) * 96.0 / Theme.Dpi(this)); settings.Save(); }
            rightDrag = false;
        };
        preview.PoseChanged += UpdatePreview;                       // drawn here at once: the engine is not asked

        // ---- the body and the status bar
        var leftHost = new Panel { Dock = DockStyle.Fill, BackColor = Theme.Window };
        leftHost.Controls.Add(leftSplit);
        var rightHost = new Panel { Dock = DockStyle.Fill, BackColor = Theme.Window };
        rightHost.Controls.Add(rightSplit);
        workspace = new EditorWorkspace(leftHost, canvas, rightHost, settings.LeftWidth, settings.RightWidth);
        workspace.WidthsChanged += () => { settings.LeftWidth = workspace.LeftWidth; settings.RightWidth = workspace.RightWidth; settings.Save(); };
        var body = new Panel { Dock = DockStyle.Fill, BackColor = Theme.Window, Padding = new Padding(10, 10, 10, 0) };
        body.Controls.Add(workspace);
        var footer = new StatusStrip { BackColor = Theme.Card, SizingGrip = true, Font = Theme.Main };
        footer.Items.AddRange([status, engineLabel, cursorLabel]);
        // docking: the Fill control first, the bars above it in reverse order
        Controls.Add(body);
        Controls.Add(toolbar);
        Controls.Add(menu);
        Controls.Add(footer);
        Lang.Attach(this);                                     // in English: every text of the window translated where shown
        ResumeLayout(true);

        bgTimer.Tick += (_, _) => BackgroundTick();
        FillRecent();
        // always a usable empty project first; a file named on the command line is opened once the window is up
        ShowDocument(doc);
        if (!string.IsNullOrWhiteSpace(projectPath)) Shown += (_, _) => LayoutUi.Run(this, () => Open(projectPath!, ask: false));
        // started without a project: the start window first, a calibration chosen (or a project opened) before anything else
        else if (!quiet) Shown += (_, _) => _ = StartFlow();
        Shown += (_, _) => _ = WarmEngine();
        // back from DiscImageStudio: a calibration made there meanwhile is said in the project's calibration lines
        // (only a file's time is looked at here; the engine is asked only when it changed)
        Activated += (_, _) => { if (IsHandleCreated && !IsDisposed) RefreshCalibration(); };
    }

    static Bitmap MarkImage(Color? colour)
    {
        var b = new Bitmap(10, 16);
        if (colour is Color c)
        {
            using var g = Graphics.FromImage(b);
            g.SmoothingMode = System.Drawing.Drawing2D.SmoothingMode.AntiAlias;
            using var brush = new SolidBrush(c);
            g.FillEllipse(brush, 1, 4, 8, 8);
        }
        return b;
    }

    /// <summary>The engine started while the window builds, so that its first real answer is quick.</summary>
    async Task WarmEngine()
    {
        try { await engine.CallAsync("ping"); }
        catch (EngineError e) { Status(e.Message); }
        catch (Exception e) { Fault(e); }
    }

    // ---- small builders ------------------------------------------------------------------------------------
    static Label Caption(string text) => new() { Text = text, AutoSize = true, ForeColor = Theme.Muted, Margin = new Padding(0, 6, 0, 3) };

    static Label Note(string text) => new() { Text = text, AutoSize = true, ForeColor = Theme.Muted, Margin = new Padding(0, 4, 0, 2) };

    static Control Captioned(string caption, Control input)
    {
        var s = new VerticalStack { Dock = DockStyle.None, Margin = new Padding(0, 0, 6, 0) };
        s.Controls.Add(Caption(caption));
        s.Controls.Add(input);
        return s;
    }

    static Control Pair(Control a, Control b)
    {
        var t = new TableLayoutPanel { ColumnCount = 2, RowCount = 1, AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, Margin = Padding.Empty };
        t.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 50));
        t.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 50));
        a.Dock = DockStyle.Fill;
        b.Dock = DockStyle.Fill;
        t.Controls.Add(a, 0, 0);
        t.Controls.Add(b, 1, 0);
        return t;
    }

    ToolStripMenuItem Item(string text, Keys keys, Action action, string? shown = null)
    {
        var item = new ToolStripMenuItem(text);
        if (keys != Keys.None) item.ShortcutKeys = keys;
        if (shown is not null) item.ShortcutKeyDisplayString = shown;
        item.Click += (_, _) => LayoutUi.Run(this, action);
        return item;
    }

    // ---- what the dialogs and the shelf get (IStudioHost) ---------------------------------------------------------
    public IWin32Window Window => this;
    public HoloDocument Document => doc;
    EngineClient IStudioHost.Engine => engine;
    public StudioSettings Settings => settings;
    public int? Selected => canvas.Selected;
    public DiscCanvas Canvas => canvas;
    internal ShelfPanel Shelf => shelf;
    internal EngineClient EngineClient => engine;
    internal Pictures Pictures => pictures;

    public void Select(int? index)
    {
        if (index is int k && (k < 0 || k >= doc.Count)) index = null;
        if (canvas.Cropping && index != canvas.CropIndex) _ = FinishCrop(true);
        canvas.Select(index);
        SelectionMoved();
    }

    public void SetStatus(string text) => Status(text);

    /// <summary>What is about to read the project file gets it saved: changes are saved at once; a project never saved
    /// asks whether to save it now (then where). A typed value still in a field counts. False: not saved.</summary>
    public bool SaveFirst(string why)
    {
        CommitTyping();
        if (doc.OnDisk && !doc.Dirty) return true;
        // a project with a file is saved without a question; a new one asks where
        if (doc.OnDisk) return Save();
        var answer = Ask($"{why}\n\n“{doc.Title}”还没有存过。现在保存吗？", AppName, MessageBoxButtons.OKCancel);
        return answer == DialogResult.OK && Save();
    }

    /// <summary>A project worked out by a dialog through the engine: one undo step, shown at once when no change of
    /// the window's own is going on (else right after it).</summary>
    public void ApplyProject(JsonObject project, string? notice = null, int? select = null)
    {
        void Apply()
        {
            var d = doc;
            string before = d.BeforeChange();
            canvas.CancelDrag();
            d.Apply(project, before);
            pictures.ForgetStandIns();
            if (select is int k && k >= 0 && k < d.Count) canvas.Select(k);
            AfterChange(note: notice is null);
            if (notice is not null) Status(notice);
        }
        if (editGate.Wait(0))
        {
            try { Apply(); }
            catch (Exception e) { Fault(e); }
            finally { editGate.Release(); }
        }
        else _ = Mutate(() => { Apply(); return true; });
    }

    /// <summary>Shown without taking the focus or a place in the task bar (off the screen); no
    /// message box and no file dialog is shown then: what would have been asked goes to QuietLog.</summary>
    public bool Quiet { get; }

    internal readonly List<string> QuietLog = [];

    /// <summary>When Quiet: the answers to the questions the window would ask (null: 否 / cancel).</summary>
    internal Func<string, DialogResult>? QuietAnswer;

    /// <summary>When Quiet: files are picked here instead of in a file dialog.</summary>
    internal Func<string, string?>? QuietFile;

    protected override bool ShowWithoutActivation => Quiet || base.ShowWithoutActivation;

    protected override CreateParams CreateParams
    {
        get
        {
            var cp = base.CreateParams;
            if (Quiet) cp.ExStyle |= 0x08000000 | 0x00000080;          // WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
            return cp;
        }
    }

    DialogResult Ask(string text, string caption, MessageBoxButtons buttons, MessageBoxIcon icon = MessageBoxIcon.Question)
    {
        if (Quiet)
        {
            QuietLog.Add($"问：{caption}：{text}");
            return QuietAnswer?.Invoke(text) ?? (buttons == MessageBoxButtons.YesNoCancel ? DialogResult.No : DialogResult.No);
        }
        return MessageBox.Show(this, Lang.T(text), Lang.T(caption), buttons, icon);
    }

    void Tell(string text, string caption, MessageBoxIcon icon = MessageBoxIcon.Warning)
    {
        if (Quiet) { QuietLog.Add($"说：{caption}：{text}"); Status(text); return; }
        MessageBox.Show(this, Lang.T(text), Lang.T(caption), MessageBoxButtons.OK, icon);
    }

    // ---- the window on the screen ------------------------------------------------------------------------------------
    protected override void OnLoad(EventArgs e)
    {
        if (!Quiet && settings.Bounds is { Length: 4 } b && b[2] >= 600 && b[3] >= 400
            && Screen.AllScreens.Any(s => s.WorkingArea.IntersectsWith(new Rectangle(b[0], b[1], b[2], b[3]))))
        {
            StartPosition = FormStartPosition.Manual;
            Bounds = new Rectangle(b[0], b[1], b[2], b[3]);
        }
        FitSplits();
        leftSplit.SizeChanged += (_, _) => FitSplits();
        rightSplit.SizeChanged += (_, _) => FitSplits();
        base.OnLoad(e);
        if (!Quiet)
        {
            LayoutUi.FitWorkingArea(this);
            if (settings.Maximized) WindowState = FormWindowState.Maximized;
        }
    }

    /// <summary>The shelf and the preview at the heights last dragged to, within what the window has: the shelf
    /// leaves the object list room for a few rows and its buttons; the preview takes at most 40 % of the right column,
    /// so that the properties are not squeezed on a small (or highly scaled) screen.</summary>
    void FitSplits()
    {
        if (loading) return;
        loading = true;
        try
        {
            if (leftSplit.Height > 0)
            {
                // the object list keeps at least 180 px (96 DPI): on a 1366×768 screen at 125 % that still leaves the
                // shelf room for one material (250 would leave it none)
                int shelf = Math.Clamp(LayoutUi.Px(this, settings.ShelfHeight), LayoutUi.Px(this, 80), Math.Max(LayoutUi.Px(this, 80), leftSplit.Height - LayoutUi.Px(this, 180)));
                if (leftSplit.SplitterDistance != shelf) leftSplit.SplitterDistance = shelf;
            }
            if (rightSplit.Height > 0)
            {
                // never shorter than its own controls need (a small, highly scaled screen: the properties scroll instead)
                int below = Math.Max(Math.Min(LayoutUi.Px(this, settings.PreviewHeight), rightSplit.Height * 2 / 5), preview.LeastHeight);
                int d = Math.Clamp(rightSplit.Height - below, LayoutUi.Px(this, 120), Math.Max(LayoutUi.Px(this, 120), rightSplit.Height - LayoutUi.Px(this, 160)));
                if (rightSplit.SplitterDistance != d) rightSplit.SplitterDistance = d;
            }
        }
        catch (Exception) { }
        finally { loading = false; }
    }

    protected override void OnShown(EventArgs e)
    {
        base.OnShown(e);
        if (!Quiet) LayoutUi.FitWorkingArea(this);
    }

    protected override void OnDpiChanged(DpiChangedEventArgs e)
    {
        base.OnDpiChanged(e);
        if (!Quiet && IsHandleCreated && !IsDisposed) BeginInvoke(() => LayoutUi.FitWorkingArea(this));
    }

    void RememberWindow()
    {
        if (Quiet) return;
        settings.Maximized = WindowState == FormWindowState.Maximized;
        var r = WindowState == FormWindowState.Normal ? Bounds : RestoreBounds;
        settings.Bounds = [r.X, r.Y, r.Width, r.Height];
        settings.Save();
    }

    // ---- status ------------------------------------------------------------------------------------------------------
    bool Status(string text)
    {
        status.Text = text.Replace("&", "&&");
        return true;
    }

    internal string StatusText => (status.Text ?? "").Replace("&&", "&");

    /// <summary>Only what is being waited for is said (a change handed to the engine, an import); the checks and
    /// hints it works out behind the scenes are not (no constant 正在计算).</summary>
    void ShowEngineBusy()
    {
        int n = engine.ForegroundOutstanding;
        engineLabel.Text = n > 0 ? "引擎在算…" : "";
    }

    /// <summary>Something went wrong inside the window: said in the status bar, the details in window.log.</summary>
    internal void Fault(Exception e)
    {
        Faults++;
        Status("出了点问题，这一步没做成，详情记在 window.log：" + e.Message);
        LogWindow(e.ToString());
    }

    /// <summary>How many times something went wrong inside the window.</summary>
    internal int Faults { get; private set; }

    internal static void LogWindow(string text)
    {
        try
        {
            Directory.CreateDirectory(StudioSettings.Folder);
            File.AppendAllText(Path.Combine(StudioSettings.Folder, "window.log"), $"{DateTime.Now:yyyy-MM-dd HH:mm:ss} {text}\r\n");
        }
        catch (Exception) { }
    }

    /// <summary>帮助 → Language…: the language for the next start (kept in the settings); the program can start again at once.</summary>
    void ChooseLanguage()
    {
        string before = Lang.Code;
        string now = LanguageDialog.Ask(settings, this);
        if (now == before) return;
        if (Ask(now == "en" ? "The language changes when the program starts again. Restart it now?"
                            : "语言在程序重新启动后生效。现在重新启动吗？", AppName, MessageBoxButtons.YesNo) == DialogResult.Yes)
            Application.Restart();
    }

    // (how the program is built and where its log is: not said here)
    void About() => Tell($"{AppName} {Version}\n\n开源：GNU GPL v3 或更新版本。{Homepage}", "关于", MessageBoxIcon.Information);

    // ---- keys (undo, redo, delete and the arrow keys only when no input box has the focus) ---------------------
    protected override bool ProcessCmdKey(ref Message msg, Keys keyData) => HandleKey(keyData) || base.ProcessCmdKey(ref msg, keyData);

    /// <summary>The window's own keys; false when the key is left to the control that has the focus.</summary>
    internal bool HandleKey(Keys keyData)
    {
        switch (keyData)
        {
            case Keys.Control | Keys.D0: canvas.FitDisc(); return true;
            case Keys.Control | Keys.Oemplus or Keys.Control | Keys.Add: canvas.ZoomCentre(1.25); return true;
            case Keys.Control | Keys.OemMinus or Keys.Control | Keys.Subtract: canvas.ZoomCentre(1 / 1.25); return true;
        }
        bool typing = ActiveControl is TextBoxBase or NumericUpDown or ComboBox || FocusedInside<NumericUpDown>() || FocusedInside<TextBoxBase>()
                      || FocusedInside<ComboBox>();
        if (typing) return false;
        switch (keyData)
        {
            case Keys.Control | Keys.Z: _ = Undo(); return true;
            case Keys.Control | Keys.Y: _ = Redo(); return true;
            case Keys.Control | Keys.D: _ = Duplicate(); return true;
            case Keys.Delete: _ = DeleteSelected(); return true;
            case Keys.Escape:
                if (canvas.CancelDrag()) return true;
                if (canvas.Cropping) { _ = FinishCrop(false); return true; }
                if (canvas.Selected is not null) { Select(null); return true; }
                return false;
            case Keys.Enter:
                if (canvas.Cropping) { _ = FinishCrop(true); return true; }
                return false;
        }
        if (list.Focused || FocusedInside<ListBox>() || FocusedInside<ListView>() || FocusedInside<TrackBar>()) return false;
        double step = (keyData & Keys.Shift) != 0 ? 1.0 : 0.1;
        switch (keyData & ~Keys.Shift)
        {
            case Keys.Left: Nudge(-step, 0); return true;
            case Keys.Right: Nudge(step, 0); return true;
            case Keys.Up: Nudge(0, step); return true;
            case Keys.Down: Nudge(0, -step); return true;
        }
        return false;
    }

    bool FocusedInside<T>() where T : Control
    {
        for (Control? c = ActiveControl; c is not null; c = (c as ContainerControl)?.ActiveControl)
            if (c is T || (c.Parent is T)) return true;
        return false;
    }

    // the window's steps, for driving it from code
    internal void RefillRecent() => FillRecent();
    internal Task InvokeMoveOrder(int delta) => MoveOrder(delta);
    internal void RefreshPanel() => RefreshInspector();
    internal void TryAdjustNow(JsonObject? adjust, bool project) => TryAdjust(adjust, project);
    internal void TryBrightnessNow(double percent) => TryBrightness(percent);
    internal void EndTrialsNow() => EndTrials();
    internal void ChooseConv(string key)
    {
        int i = convOptions.FindIndex(o => o.Key == key);
        if (i < 0) return;
        convCombo.SelectedIndex = i;
        ConvState();
        ApplyConv();
    }
    internal bool Idle => editGate.CurrentCount == 1 && !canvas.Busy && pictures.Pending == 0;
    internal bool EditsIdle => editGate.CurrentCount == 1 && !canvas.Busy;
    internal string TipOf(Control c) => tips.GetToolTip(c) ?? "";
    internal ListView ObjectList => list;
    internal ToolStripMenuItem DeleteMenuItem => deleteItem;
    internal PreviewPanel Preview => preview;
}
