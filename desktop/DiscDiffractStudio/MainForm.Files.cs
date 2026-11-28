using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json.Nodes;
using DiscDiffractStudio.Engine;
using DiscDiffractStudio.Model;
using DiscDiffractStudio.Ui;

namespace DiscDiffractStudio;

/// <summary>Projects in and out, leaving, and files dropped from Explorer.</summary>
public sealed partial class MainForm
{
    static readonly string[] ImageExt = [".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp"];

    /// <summary>Where a new project goes when first saved: the repository's
    /// projects folder when run from it, else Documents\Disc Diffraction Studio Projects; a folder of its own, named by the time.</summary>
    string NewProjectPath()
    {
        string root = Path.Combine(engine.Root, "projects");
        string workspace = Directory.Exists(root) ? root
            : Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "Disc Diffraction Studio Projects");
        string name = (Lang.English ? "Project-" : "新工程-") + $"{DateTime.Now:yyyyMMdd-HHmmss}";
        return Path.Combine(workspace, name, name + HoloDocument.Extension);
    }

    void ShowDocument(HoloDocument d)
    {
        doc = d;
        pictures.Clear();
        canvas.SetDocument(d);
        canvas.Select(null);                                          // nothing selected in another project
        canvas.FitDisc();
        levels = [];
        lastHints = null;
        hintsFor = null;
        previewFor = null;
        ForgetKits();
        composeSeq++;
        AskRing();
        AfterChange();
    }

    /// <summary>The recordable ring of the project's calibration, from the engine (the nominal one until it answers).
    /// The request carries only the calibration: it stays small.</summary>
    async void AskRing()
    {
        var d = doc;
        string cal = (d.Data["calibration"]?.ToJsonString() ?? "null") + "|" + d.Base;
        if (cal == ringFor) return;
        try
        {
            var r = await engine.CallAsync("ring", EngineClient.RingArgs(d));
            if (d != doc || r is not JsonObject o) return;
            canvas.SetRing(o["inner_mm"]!.GetValue<double>(), o["outer_mm"]!.GetValue<double>());
            ringFor = cal;
        }
        catch (EngineError e) { Status("可刻录范围没问到，先按标称的画：" + e.Message); }
        catch (Exception e) { Fault(e); }
    }

    /// <summary>Wait until every change handed to the engine is back (SemaphoreSlim serves waiters in order).</summary>
    internal async Task Drain()
    {
        for (int i = 0; i < 6000; i++)
        {
            await editGate.WaitAsync();
            editGate.Release();
            if (!canvas.Busy) return;
            await Task.Delay(10);
        }
    }

    /// <summary>Before 新建 / 打开 / 关闭: a value still being typed counts, the changes still with the engine are
    /// waited for, then the question about saving (是 saves, 否 drops the changes, 取消 stays).</summary>
    internal async Task<bool> ConfirmLeaveAsync()
    {
        CommitTyping();
        if (!EditsIdle)
        {
            Status("正在等引擎算完……");
            await Drain();
        }
        if (canvas.Cropping) await FinishCrop(true);
        if (!doc.Dirty) return true;
        var answer = Ask($"“{doc.Title}”改过还没保存。要先保存吗？", AppName, MessageBoxButtons.YesNoCancel);
        if (answer == DialogResult.Cancel) return false;
        if (answer == DialogResult.Yes) return Save();
        return true;
    }

    /// <summary>A number or a name still being typed into the panel is taken now (as leaving the field would).</summary>
    void CommitTyping()
    {
        if (nameBox.Focused) ApplyName();
        if (ActiveControl is NumberBox || FocusedInside<NumberBox>()) canvas.Focus();
    }

    async Task NewProject()
    {
        if (!await ConfirmLeaveAsync()) return;
        ringFor = null;
        ShowDocument(HoloDocument.CreateNew(NewProjectPath(), doc.Data["calibration"]));       // the calibration goes on
        shelf.ShowProjectMaterials();
        Status("新建了一个空工程。");
    }

    /// <summary>The start window (StudioDialogs.Start): a new project with the calibration chosen there, a project
    /// opened, or the program closed.</summary>
    async Task StartFlow()
    {
        var choice = await StudioDialogs.Start(this);
        if (choice is null) { Close(); return; }
        if (choice.OpenPath is string path) { LayoutUi.Run(this, () => Open(path, ask: false)); return; }
        if (choice.Calibration is JsonObject cal)
        {
            ringFor = null;
            ShowDocument(HoloDocument.CreateNew(NewProjectPath(), cal));
            shelf.ShowProjectMaterials();
            Status(choice.Which is { Length: > 0 } which ? $"标定已应用：{which}。" : "标定已应用。");   // which calibration it is
        }
    }

    async Task OpenDialog()
    {
        string? file;
        if (Quiet) file = QuietFile?.Invoke("打开工程");
        else
        {
            using var dlg = new OpenFileDialog { Filter = HoloDocument.OpenFilter, Title = "打开工程" };
            if (doc.OnDisk && doc.Path is not null) dlg.InitialDirectory = Path.GetDirectoryName(doc.Path);
            else if (Directory.Exists(Path.Combine(engine.Root, "projects"))) dlg.InitialDirectory = Path.Combine(engine.Root, "projects");
            file = dlg.ShowDialog(this) == DialogResult.OK ? dlg.FileName : null;
        }
        // asked after the file is chosen: an edit that came back while the dialog was open is asked about too
        if (file is not null) await OpenAsync(file, ask: true);
    }

    public void Open(string path, bool ask = true) => _ = OpenAsync(path, ask);

    internal async Task<bool> OpenAsync(string path, bool ask = true)
    {
        if (ask && !await ConfirmLeaveAsync()) return false;
        if (!ask && !EditsIdle) await Drain();
        HoloDocument d;
        try { d = HoloDocument.Load(path); }
        catch (ProjectFileError e)
        {
            if (!File.Exists(path))
            {
                settings.Forget(Path.GetFullPath(path));
                FillRecent();
            }
            Tell(e.Message, "打不开工程");
            return false;
        }
        catch (Exception e)
        {
            Fault(e);
            return false;
        }
        ringFor = null;
        ShowDocument(d);
        pictures.ClearSources();
        // the window answers at once; the pictures come as they are read ("正在读图" meanwhile)
        pictures.Request(d.Infos());
        settings.Remember(d.Path!);
        FillRecent();
        shelf.ShowProjectMaterials();
        Status($"打开了 {d.Path}，{d.Count} 个对象。");
        return true;
    }

    internal bool Save()
    {
        if (doc.Path is null || !doc.OnDisk) return SaveAs();
        CommitTyping();
        try
        {
            doc.Save();
            settings.Remember(doc.Path!);
            FillRecent();
            AfterChange(note: false);
            Status($"保存了 {doc.Path}。");
            return true;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or ArgumentException or NotSupportedException)
        {
            Tell("存不进去：" + PlainIoError(e, doc.Path!), "保存");
            return false;
        }
    }

    internal bool SaveAs()
    {
        string? file;
        if (Quiet) file = QuietFile?.Invoke("另存为");
        else
        {
            using var dlg = new SaveFileDialog { Filter = "工程文件 (*.ddstudio.json)|*.ddstudio.json", Title = "另存为", FileName = doc.Title + HoloDocument.Extension };
            if (doc.Path is not null)
            {
                string? dir = Path.GetDirectoryName(doc.Path);
                if (dir is not null && !Directory.Exists(dir)) dir = Path.GetDirectoryName(dir);
                if (dir is not null && Directory.Exists(dir)) dlg.InitialDirectory = dir;
            }
            file = dlg.ShowDialog(this) == DialogResult.OK ? dlg.FileName : null;
        }
        if (file is null) return false;
        if (!file.EndsWith(HoloDocument.Extension, StringComparison.OrdinalIgnoreCase))
        {
            string stem = Path.Combine(Path.GetDirectoryName(file) ?? "", Path.GetFileNameWithoutExtension(file));
            foreach (string part in new[] { ".holo", ".ddstudio" })                  // x.holo.json saved again: x.ddstudio.json
                if (stem.EndsWith(part, StringComparison.OrdinalIgnoreCase)) stem = stem[..^part.Length];
            file = stem + HoloDocument.Extension;
        }
        CommitTyping();
        string oldBase = doc.Base;
        try
        {
            doc.Save(file);
            settings.Remember(doc.Path!);
            FillRecent();
            if (!string.Equals(oldBase, doc.Base, StringComparison.OrdinalIgnoreCase))
            {
                pictures.Clear();
                ringFor = null;
                AskRing();
            }
            canvas.Reload();
            AfterChange(note: false);
            Status($"另存为 {doc.Path}。");
            return true;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or PlaceError or ArgumentException or NotSupportedException)
        {
            Tell("存不进去：" + PlainIoError(e, file), "另存为");
            return false;
        }
    }

    /// <summary>Why a file could not be written, in plain words (the .NET text is English).</summary>
    static string PlainIoError(Exception e, string path) => e switch
    {
        UnauthorizedAccessException => $"没有权限写 {path}：文件可能是只读的，或者这个文件夹不让写。",
        DirectoryNotFoundException => $"找不到 {Path.GetDirectoryName(path)} 这个文件夹，盘可能拔掉了。",
        PathTooLongException => $"{path} 这个路径太长了，换一个短一点的位置。",
        IOException io when (io.HResult & 0xFFFF) is 32 or 33 => $"{path} 正被别的程序占着，关掉它再存。",
        IOException io when (io.HResult & 0xFFFF) is 112 or 39 => "盘上没有地方了。",
        PlaceError => "工程里有对象的图片路径写得不对。",
        _ => e.Message,
    };

    void FillRecent()
    {
        recentMenu.DropDownItems.Clear();
        var there = settings.Recent.Where(File.Exists).ToList();
        foreach (string p in there)
        {
            string path = p;
            recentMenu.DropDownItems.Add(Item(path, Keys.None, () => Open(path)));
        }
        if (there.Count == 0) recentMenu.DropDownItems.Add(new ToolStripMenuItem("没有") { Enabled = false });
    }

    internal IEnumerable<string> RecentShown => recentMenu.DropDownItems.OfType<ToolStripMenuItem>().Where(i => i.Enabled).Select(i => i.Text ?? "");

    bool leaving;

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        if (leaving)
        {
            base.OnFormClosing(e);
            return;
        }
        e.Cancel = true;
        _ = CloseWhenReady();
    }

    async Task CloseWhenReady()
    {
        try
        {
            if (engine.Burning || BurnServices.Writing)
            {
                Tell("正在刻录，等刻完再关。", AppName);
                return;
            }
            if (engine.Exporting && Ask("正在生成 ISO。现在关会中断生成，要关吗？", AppName, MessageBoxButtons.YesNo) != DialogResult.Yes) return;
            if (!await ConfirmLeaveAsync()) return;
            RememberWindow();
            leaving = true;
            Close();
        }
        catch (Exception e) { Fault(e); }
    }

    /// <summary>Close without asking.</summary>
    internal void CloseNow()
    {
        leaving = true;
        Close();
    }

    protected override void OnFormClosed(FormClosedEventArgs e)
    {
        base.OnFormClosed(e);
        engine.Dispose();
        pictures.Dispose();
    }

    // ---- the material shelf -------------------------------------------------------------------------------------
    /// <summary>导入素材… (toolbar, 文件 menu, right-click menu): the shelf's own import (one way in); when
    /// Quiet, the file chooser is answered through QuietFile.</summary>
    void ImportMaterial()
    {
        if (!Quiet)
        {
            shelf.ImportFiles();
            return;
        }
        string? f = QuietFile?.Invoke("导入素材");
        string[] files = f is null ? [] : f.Split('|', StringSplitOptions.RemoveEmptyEntries);
        if (files.Length == 0) return;
        settings.LastFolder = Path.GetDirectoryName(files[0]);
        settings.Save();
        bool together = false;
        bool images = files.All(p => ImageExt.Contains(Path.GetExtension(p).ToLowerInvariant()));
        if (images && files.Length > 1)
            together = Ask($"这 {files.Length} 张图片要作为同一个对象的各帧吗？\n\n选“否”就各自作为一张图片。", "导入素材", MessageBoxButtons.YesNo) == DialogResult.Yes;
        shelf.AddFiles(files, together);
    }

    /// <summary>A material double-clicked on the shelf or dragged onto the disc: the 放到盘上 window.</summary>
    async Task PlaceMaterial(MaterialRef material, PointF? at)
    {
        try
        {
            if (at is { } p && Geo.Hypot(p.X, p.Y) > 62) at = null;
            DialogLog.Add($"放到盘上 {material.Name} {(at is { } q ? $"({Py.Fixed(q.X, 1)}, {Py.Fixed(q.Y, 1)})" : "空位")}");
            int? k = await StudioDialogs.PlaceOnDisc(this, material, at);
            // ApplyProject has selected it already and said what was placed and how to look at it; selecting it again
            // would write the object's place over that
            if (k is int i && i >= 0 && i < doc.Count && canvas.Selected != i) Select(i);
        }
        catch (Exception e) { Fault(e); }
    }

    /// <summary>What the window asked of the dialogs and the shelf.</summary>
    internal readonly List<string> DialogLog = [];

    // ---- files dropped from Explorer: WM_DROPFILES only queues them; they are handled after, on the window's thread --
    const int WM_DROPFILES = 0x0233, WM_COPYDATA = 0x004A, WM_COPYGLOBALDATA = 0x0049;

    [DllImport("shell32.dll")] static extern void DragAcceptFiles(IntPtr hWnd, bool accept);
    [DllImport("shell32.dll", CharSet = CharSet.Unicode)] static extern uint DragQueryFile(IntPtr hDrop, uint index, StringBuilder? file, uint size);
    [DllImport("shell32.dll")] static extern bool DragQueryPoint(IntPtr hDrop, out Point pt);
    [DllImport("shell32.dll")] static extern void DragFinish(IntPtr hDrop);
    [DllImport("user32.dll")] static extern bool ChangeWindowMessageFilterEx(IntPtr hWnd, uint msg, uint action, IntPtr info);

    readonly Queue<(List<string> Paths, Point Screen, object? Material)> drops = new();

    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        try
        {
            DragAcceptFiles(Handle, true);
            // a window run as administrator still takes files from an ordinary Explorer
            foreach (uint m in new uint[] { WM_DROPFILES, WM_COPYDATA, WM_COPYGLOBALDATA }) ChangeWindowMessageFilterEx(Handle, m, 1, IntPtr.Zero);
        }
        catch (Exception) { }
    }

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == WM_DROPFILES)
        {
            var paths = new List<string>();
            Point at = Point.Empty;
            try
            {
                uint n = DragQueryFile(m.WParam, 0xFFFFFFFF, null, 0);
                for (uint i = 0; i < n; i++)
                {
                    uint len = DragQueryFile(m.WParam, i, null, 0);
                    var sb = new StringBuilder((int)len + 1);
                    DragQueryFile(m.WParam, i, sb, len + 1);
                    paths.Add(sb.ToString());
                }
                DragQueryPoint(m.WParam, out at);
            }
            catch (Exception) { }
            finally { DragFinish(m.WParam); }
            drops.Enqueue((paths, PointToScreen(at), null));
            BeginInvoke(TakeDrops);
            m.Result = IntPtr.Zero;
            return;
        }
        base.WndProc(ref m);
    }

    /// <summary>Something dropped onto the disc (OLE: files from Explorer, or a material from the shelf).</summary>
    void QueueDrop(IDataObject data, Point screen)
    {
        if (data.GetData(typeof(MaterialRef)) is MaterialRef m) drops.Enqueue(([], screen, m));
        else if (data.GetData(DataFormats.FileDrop) is string[] files) drops.Enqueue((files.ToList(), screen, null));
        else return;
        BeginInvoke(TakeDrops);
    }

    /// <summary>The drops waiting, handled one by one: a project is opened; other files go onto the shelf, and one
    /// file dropped onto the disc goes onto the disc where it was dropped.</summary>
    void TakeDrops()
    {
        while (drops.Count > 0)
        {
            var (paths, screen, material) = drops.Dequeue();
            try { _ = Dropped(paths, screen, material); }
            catch (Exception e) { Fault(e); }
        }
    }

    async Task Dropped(List<string> paths, Point screen, object? material)
    {
        var onDisc = canvas.IsHandleCreated && canvas.ClientRectangle.Contains(canvas.PointToClient(screen));
        PointF? at = null;
        if (onDisc)
        {
            var c = canvas.PointToClient(screen);
            var (x, y) = canvas.ToWorld(c.X, c.Y);
            at = new PointF((float)x, (float)y);
        }
        if (material is MaterialRef m)
        {
            DropLog.Add($"素材 {m.Name} → {(at is null ? "窗口" : "盘面")}");
            await PlaceMaterial(m, at);
            return;
        }
        DropLog.Add($"{paths.Count} 个文件 → {(at is null ? "窗口" : "盘面")}：{string.Join("、", paths.Select(Path.GetFileName))}");
        var project = paths.FirstOrDefault(HoloDocument.IsProjectFile);
        if (project is not null)
        {
            await OpenAsync(project, ask: true);
            return;
        }
        if (paths.Count == 0) return;
        var got = await shelf.AddFilesAsync(paths, together: false);
        // one file dropped onto the disc: once it is on the shelf, it goes onto the disc there
        if (at is not null && paths.Count == 1 && got.Count == 1) await PlaceMaterial(got[0], at);
    }

    /// <summary>The drops handled.</summary>
    internal readonly List<string> DropLog = [];
}
