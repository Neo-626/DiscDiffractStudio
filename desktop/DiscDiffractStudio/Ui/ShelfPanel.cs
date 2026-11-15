using System.Runtime.InteropServices;
using System.Text.Json.Nodes;
using DiscDiffractStudio.Engine;
using DiscDiffractStudio.Model;

namespace DiscDiffractStudio.Ui;

/// <summary>The material shelf (left, above the object list): what can be put on the disc,
/// each with a small picture, its name, kind, frames and size. 导入素材… / 序列… / 放到盘上 / 移出, files dragged in
/// from Explorer (only queued there, handled afterwards on the window's thread); a double-click, 放到盘上, Enter or a
/// drag onto the disc raises PlaceRequested. Pictures are read here; videos and the rest through the engine.</summary>
public sealed class ShelfPanel : UserControl
{
    const string DragFormat = "DiscDiffractStudio.Material";
    static string? lastFolder;                                      // where files were last chosen from (this run)

    /// <summary>Where files were last chosen from: the main window keeps it in its settings (across runs); without
    /// them, for this run.</summary>
    internal Func<string?> GetLastFolder = () => lastFolder;
    internal Action<string?> SetLastFolder = f => lastFolder = f;

    readonly IStudioHost host;
    readonly ShelfList list;
    readonly Label empty, note;
    readonly List<Item> items = [];
    int reading, generation;
    Point downAt;
    int downIndex = -1;

    /// <summary>Double-click, 放到盘上, Enter, or dragged onto the disc (the point in mm, hub at 0, y up).</summary>
    public event Action<MaterialRef, PointF?>? PlaceRequested;

    /// <summary>Project files (*.ddstudio.json, *.holo.json) dropped on the shelf; the window opens them (added to the shared interface).</summary>
    public event Action<string>? OpenRequested;

    sealed class Item(MaterialRef m)
    {
        public readonly MaterialRef M = m;
        public Bitmap? Thumb;
        public bool NoThumb;
    }

    public ShelfPanel(IStudioHost host)
    {
        this.host = host;
        SuspendLayout();
        AutoScaleMode = AutoScaleMode.Inherit;
        BackColor = Theme.Card;
        Padding = new Padding(12, 10, 12, 8);
        var title = new Label { Text = "素材", Font = Theme.Bold, Dock = DockStyle.Top, AutoSize = false, Height = 24, ForeColor = Theme.SectionText };
        var hint = new Label { Text = "拖到盘面上放置，或双击放到空位。", Dock = DockStyle.Top, AutoSize = false, Height = Lang.English ? 40 : 22, ForeColor = Theme.Muted };
        list = new ShelfList(this) { Dock = DockStyle.Fill };
        empty = new Label
        {
            Text = "还没有素材。点“导入素材…”，或者从资源管理器把图片、视频、动图拖到这里。", ForeColor = Theme.Muted, BackColor = Theme.Card,
            AutoSize = false, Dock = DockStyle.Fill, TextAlign = ContentAlignment.TopLeft, Padding = new Padding(2, 8, 2, 0),
        };
        // the note wraps (its height follows its text: nothing is cut off)
        note = new Label { Dock = DockStyle.Bottom, AutoSize = false, Height = 22, ForeColor = Theme.Muted, Visible = false, Padding = new Padding(0, 2, 0, 2) };
        note.Resize += (_, _) => FitNote();
        var buttons = new DialogRow { Dock = DockStyle.Bottom, Padding = new Padding(0, 6, 0, 0), Margin = Padding.Empty };
        buttons.Controls.Add(ShelfButton("导入素材…", ImportFiles));
        buttons.Controls.Add(ShelfButton("序列…", ChooseFolder));
        buttons.Controls.Add(ShelfButton("放到盘上", PlaceSelected));
        buttons.Controls.Add(ShelfButton("移出", RemoveSelected));
        var middle = new Panel { Dock = DockStyle.Fill, BackColor = Theme.Card };
        middle.Controls.Add(list);
        middle.Controls.Add(empty);
        Controls.Add(middle);
        Controls.Add(hint);
        Controls.Add(title);
        Controls.Add(note);
        Controls.Add(buttons);
        ResumeLayout(true);

        list.DoubleClick += (_, _) => PlaceSelected();
        list.MouseDown += (_, e) =>
        {
            downIndex = e.Button == MouseButtons.Left ? list.IndexFromPoint(e.Location) : -1;
            downAt = e.Location;
        };
        list.MouseMove += (_, e) =>
        {
            if (e.Button != MouseButtons.Left || downIndex < 0 || downIndex >= items.Count) return;
            var d = SystemInformation.DragSize;
            if (Math.Abs(e.X - downAt.X) <= d.Width && Math.Abs(e.Y - downAt.Y) <= d.Height) return;
            var it = items[downIndex];
            downIndex = -1;
            DragOut(it);
        };
        list.MouseUp += (_, _) => downIndex = -1;

        // files from Explorer: only queued here, worked on once the drop is over (Explorer waits for this to return)
        AllowDrop = list.AllowDrop = empty.AllowDrop = true;
        foreach (Control c in new Control[] { this, list, empty })
        {
            c.DragEnter += (_, e) => e.Effect = e.Data?.GetDataPresent(DataFormats.FileDrop) == true ? DragDropEffects.Copy : DragDropEffects.None;
            c.DragDrop += (_, e) =>
            {
                if (e.Data?.GetData(DataFormats.FileDrop) is string[] files && files.Length > 0) BeginInvoke(() => Dropped(files));
            };
        }
        ShowEmpty();
    }

    static Button ShelfButton(string text, Action action)
    {
        var b = new Button
        {
            Text = text, AutoSize = true, Height = 30, MinimumSize = new Size(56, 30), Margin = new Padding(0, 0, 4, 4),
            FlatStyle = FlatStyle.System, UseVisualStyleBackColor = true,
        };
        b.Click += (_, _) => DialogLayout.Run(b, action);
        return b;
    }

    // ---- what is on the shelf ---------------------------------------------------------------------------------
    public IReadOnlyList<MaterialRef> Materials => items.Select(i => i.M).ToList();

    /// <summary>The materials chosen in the list (the first is what 放到盘上 places).</summary>
    public IReadOnlyList<MaterialRef> SelectedMaterials => list.SelectedIndices.Cast<int>().OrderBy(i => i).Select(i => items[i].M).ToList();

    /// <summary>Put files on the shelf (together: several pictures as one sequence, the frames of one object).</summary>
    public void AddFiles(IEnumerable<string> paths, bool together) => _ = AddFilesAsync(paths, together);

    /// <summary>AddFiles, finished: the materials (new or already there) for the paths, in their order.</summary>
    public async Task<IReadOnlyList<MaterialRef>> AddFilesAsync(IEnumerable<string> paths, bool together)
    {
        var clean = new List<string>();
        foreach (string raw in paths)
        {
            string p = raw.Trim().Trim('"');
            if (p.Length == 0) continue;
            try { p = Path.GetFullPath(p); } catch (Exception e) when (e is ArgumentException or NotSupportedException or PathTooLongException) { }
            clean.Add(p);
        }
        if (clean.Count == 0) return [];
        if (clean.Count > 1) SetLastFolder(Path.GetDirectoryName(clean[0]));
        List<JsonNode> sources = together && clean.Count > 1
            ? [new JsonArray(clean.Select(p => (JsonNode?)JsonValue.Create(p)).ToArray())]
            : clean.Select(p => (JsonNode)JsonValue.Create(p)!).ToList();
        return await AddSources(sources, select: true, quiet: false);
    }

    async Task<IReadOnlyList<MaterialRef>> AddSources(List<JsonNode> sources, bool select, bool quiet)
    {
        var got = new List<MaterialRef>();
        var problems = new List<string>();
        int shelf = generation;                          // a project opened meanwhile starts the shelf again: these stop
        reading += sources.Count;
        ShowReading();
        foreach (var s in sources)
        {
            try
            {
                if (shelf != generation) continue;
                if (items.FirstOrDefault(i => Same(i.M.Source, s)) is { } have) { got.Add(have.M); continue; }
                var m = await Probe(s);
                if (IsDisposed) return got;
                if (shelf != generation) continue;
                if (items.FirstOrDefault(i => Same(i.M.Source, m.Source)) is { } twin) { got.Add(twin.M); continue; }
                var it = new Item(m);
                items.Add(it);
                list.Items.Add(it);
                got.Add(m);
                LoadThumb(it);
            }
            catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException)
            {
                if (!quiet) problems.Add($"{MaterialText.NameOf(s)}：{e.Message}");
            }
            finally
            {
                reading--;
                if (!IsDisposed) ShowReading();
            }
        }
        if (IsDisposed) return got;
        ShowEmpty();
        if (select && got.Count > 0)
        {
            list.ClearSelected();
            foreach (var m in got)
            {
                int k = items.FindIndex(i => ReferenceEquals(i.M, m));
                if (k >= 0) list.SetSelected(k, true);
            }
            list.TopIndex = Math.Max(0, items.FindIndex(i => ReferenceEquals(i.M, got[^1])) - 2);
        }
        if (problems.Count > 0)
        {
            string text = $"有 {problems.Count} 件读不了：" + string.Join("；", problems.Take(3)) + (problems.Count > 3 ? "……" : "");
            Note(text, bad: true);
            host.SetStatus(text);
        }
        else if (!quiet)
        {
            Note($"素材架上有 {items.Count} 件素材。");
            host.SetStatus($"素材架上现在有 {items.Count} 件素材。拖到盘面上放置，或双击放到空位。");
        }
        return got;
    }

    static bool Same(JsonNode a, JsonNode b) => string.Equals(a.ToJsonString(), b.ToJsonString(), StringComparison.OrdinalIgnoreCase);

    /// <summary>importer.probe through the engine: what the source is (kind, frames, size) and its name.</summary>
    async Task<MaterialRef> Probe(JsonNode source)
    {
        var answer = await EngineCalls.Call(host, "probe", new JsonObject { ["source"] = source.DeepClone() });
        if (answer is not JsonObject r) throw new EngineError("引擎没有说出这件素材是什么。");
        string kind = Reply.S(r["kind"]) ?? "image";
        int frames = (int)Math.Clamp(Reply.L(r["frames"]) ?? 1, 1, int.MaxValue);
        var size = r["size"] as JsonArray;
        int w = (int)Math.Clamp(Reply.L(size?.Count > 0 ? size[0] : null) ?? 0, 0, int.MaxValue);
        int h = (int)Math.Clamp(Reply.L(size?.Count > 1 ? size[1] : null) ?? 0, 0, int.MaxValue);
        string name = Reply.S(r["name"]) is { Length: > 0 } n ? n : MaterialText.NameOf(source);
        return new MaterialRef(source.DeepClone(), name, kind, frames, w, h);
    }

    void LoadThumb(Item it)
    {
        int side = DialogLayout.Px(this, 160);
        string? still = MaterialText.FirstStill(it.M.Source);
        if (still is null) { _ = EngineThumb(it); return; }
        var ui = SynchronizationContext.Current;
        Task.Run(() => MaterialText.StillThumb(still, side)).ContinueWith(t =>
        {
            void Done()
            {
                var made = t.IsCompletedSuccessfully ? t.Result : null;
                if (IsDisposed) { made?.Dispose(); return; }
                if (made is not null) SetThumb(it, made);
                else _ = EngineThumb(it);
            }
            if (ui is null) Done(); else ui.Post(_ => Done(), null);
        }, TaskScheduler.Default);
    }

    async Task EngineThumb(Item it)
    {
        try
        {
            var r = await EngineCalls.Call(host, "thumbs", new JsonObject
            {
                ["source"] = it.M.Source.DeepClone(), ["frames"] = new JsonArray(0), ["height"] = DialogLayout.Px(this, 80), ["turn"] = 0,
            });
            if (IsDisposed) return;
            if (PngData.Decode(PngData.All(r).FirstOrDefault()) is Bitmap b) SetThumb(it, b);
            else { it.NoThumb = true; list.Invalidate(); }
        }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException)
        {
            if (IsDisposed) return;
            it.NoThumb = true;
            list.Invalidate();
        }
    }

    void SetThumb(Item it, Bitmap b)
    {
        if (!items.Contains(it)) { b.Dispose(); return; }
        it.Thumb?.Dispose();
        it.Thumb = b;
        list.Invalidate();
    }

    /// <summary>After a project is opened: the sources its objects were made from ("source"), then every other
    /// picture it names on its own, except frames written out of a GIF or a video into its assets folder
    /// (server.Editor.open). The shelf starts again from these.</summary>
    public void ShowProjectMaterials() => _ = ShowProjectMaterialsAsync();

    public async Task ShowProjectMaterialsAsync()
    {
        generation++;
        foreach (var it in items) it.Thumb?.Dispose();
        items.Clear();
        list.Items.Clear();
        ShowEmpty();
        Note("");
        var sources = ProjectSources(host.Document);
        if (sources.Count == 0) return;
        await AddSources(sources, select: false, quiet: true);
        if (!IsDisposed) Note(items.Count > 0 ? $"工程里用到的素材：{items.Count} 件。" : "");
    }

    /// <summary>What server.Editor.open puts on the shelf for a project.</summary>
    internal static List<JsonNode> ProjectSources(HoloDocument doc)
    {
        var sources = new List<JsonNode>();
        var covered = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        string b = doc.Base;
        string Abs(string p) => Paths.NormPath(Paths.IsAbs(p) ? p : Paths.Join(b, p));
        foreach (var node in doc.Objects)
        {
            if (node is not JsonObject obj || obj["source"] is not JsonObject src || !src.ContainsKey("path")) continue;
            var p = src["path"];
            if (p is JsonArray arr)
            {
                var files = arr.Select(Reply.S).OfType<string>().Select(Abs).ToList();
                if (files.Count == 0) continue;
                sources.Add(new JsonArray(files.Select(f => (JsonNode?)JsonValue.Create(f)).ToArray()));
                foreach (var f in files) covered.Add(f);
            }
            else if (Reply.S(p) is string one)
            {
                string full = Abs(one);
                sources.Add(JsonValue.Create(full)!);
                covered.Add(full);
                try
                {
                    if (Directory.Exists(full))
                        foreach (var f in Directory.EnumerateFiles(full)) covered.Add(Paths.NormPath(f));
                }
                catch (Exception e) when (e is IOException or UnauthorizedAccessException) { }
            }
        }
        string assets = Paths.NormPath(Paths.Join(b, "assets")) + "\\";
        string uploads = Paths.NormPath(Paths.Join(Paths.Join(b, "assets"), "uploads")) + "\\";
        var others = new List<string>();
        for (int k = 0; k < doc.Count; k++)
        {
            List<string> specs;
            try { specs = PicturesOf(doc.Resolved(k)); }
            catch (Exception) { continue; }                     // an object Python would refuse: nothing from it
            foreach (string p in specs)
            {
                string full = Paths.NormPath(p);
                if (covered.Contains(full) || others.Contains(full, StringComparer.OrdinalIgnoreCase)) continue;
                if (full.StartsWith(assets, StringComparison.OrdinalIgnoreCase) && !full.StartsWith(uploads, StringComparison.OrdinalIgnoreCase)) continue;
                others.Add(full);
            }
        }
        // the same source twice (two objects from one video) goes on once
        var unique = new List<JsonNode>();
        foreach (var s in sources.Concat(others.Select(o => (JsonNode)JsonValue.Create(o)!)))
            if (!unique.Any(u => Same(u, s))) unique.Add(s);
        return unique;
    }

    /// <summary>presets.material_specs: every picture an object names (views, its preset's frames, a depth map, a tint mask).</summary>
    static List<string> PicturesOf(JsonObject res)
    {
        var specs = new List<JsonNode?>();
        string? preset = Reply.S(res["preset"]);
        if (res["views"] is JsonArray views) specs.AddRange(views.Select(v => (v as JsonObject)?["image"]));
        else
            switch (preset)
            {
                case "stereo": specs.AddRange(res.ContainsKey("left") ? [res["left"], res["right"]] : [res["image"]]); break;
                case "flip" or "colorflip": specs.AddRange([res["a"], res["b"]]); break;
                case "single": specs.Add(res["image"]); break;
                case "animation" or "color" when res["frames"] is JsonArray frames: specs.AddRange(frames); break;
            }
        if (preset == "stereo" && res.ContainsKey("depth")) specs.Add(res["depth"]);
        if (res["tint"] is JsonObject tint && tint.Count > 0 && tint.ContainsKey("mask")) specs.Add(tint["mask"]);
        var out_ = new List<string>();
        foreach (var s in specs)
        {
            if (s is null) continue;
            string path = Paths.SplitSpec(s).Path;
            if (!out_.Contains(path)) out_.Add(path);
        }
        return out_;
    }

    // ---- the buttons ---------------------------------------------------------------------------------------
    /// <summary>导入素材…: the one way to choose files for the shelf (its button, the toolbar, the 文件 menu and the
    /// canvas's right-click menu all come here: two buttons doing the same would look like two different
    /// things).</summary>
    public void ImportFiles()
    {
        using var dlg = new OpenFileDialog
        {
            Title = "导入素材", Multiselect = true, CheckFileExists = true,
            Filter = "全部素材|*.png;*.jpg;*.jpeg;*.bmp;*.tif;*.tiff;*.webp;*.gif;*.mp4;*.mov;*.m4v;*.mkv;*.avi;*.webm;*.wmv;*.mpg;*.mpeg;*.flv;*.npy"
                     + "|图片|*.png;*.jpg;*.jpeg;*.bmp;*.tif;*.tiff;*.webp;*.gif|视频|*.mp4;*.mov;*.m4v;*.mkv;*.avi;*.webm;*.wmv;*.mpg;*.mpeg;*.flv|所有文件|*.*",
        };
        if (GetLastFolder() is { } last && Directory.Exists(last)) dlg.InitialDirectory = last;
        if (DialogServices.Pick(dlg, FindForm()) != DialogResult.OK || dlg.FileNames.Length == 0) return;
        var paths = dlg.FileNames;
        SetLastFolder(Path.GetDirectoryName(paths[0]));
        bool together = false;
        bool allStills = paths.All(p => MaterialText.ImageExt.Contains(Path.GetExtension(p).ToLowerInvariant()) && !p.EndsWith(".gif", StringComparison.OrdinalIgnoreCase));
        if (allStills && paths.Length > 1)
            together = DialogServices.Ask(FindForm(), $"这 {paths.Length} 张图片要作为一段序列（同一个对象的各帧）吗？\n\n选“否”就各自作为一张图片。",
                                          "导入素材", MessageBoxButtons.YesNo, MessageBoxIcon.Question) == DialogResult.Yes;
        _ = AddFilesAsync(paths, together);
    }

    void ChooseFolder()
    {
        using var dlg = new FolderBrowserDialog { Description = "选择一个放图片序列（动画的各帧）的文件夹", UseDescriptionForTitle = true, ShowNewFolderButton = false };
        if (GetLastFolder() is { } last && Directory.Exists(last)) dlg.InitialDirectory = last;
        if (DialogServices.Pick(dlg, FindForm()) != DialogResult.OK || string.IsNullOrEmpty(dlg.SelectedPath)) return;
        SetLastFolder(dlg.SelectedPath);
        _ = AddFilesAsync([dlg.SelectedPath], false);
    }

    internal void PlaceSelected()
    {
        var sel = SelectedMaterials;
        if (sel.Count == 0)
        {
            Note(items.Count == 0 ? "先导入素材。" : "先在素材架上点一下要放的素材。");
            return;
        }
        PlaceRequested?.Invoke(sel[0], null);
    }

    internal void RemoveSelected()
    {
        var sel = list.SelectedIndices.Cast<int>().OrderBy(i => i).ToList();
        if (sel.Count == 0) return;
        var names = sel.Select(i => items[i].M.Name).ToList();
        string text = "从素材架上移出：\n" + string.Join("\n", names.Take(8)) + (names.Count > 8 ? "\n……" : "") + "\n\n已经放到盘上的对象不受影响。";
        if (DialogServices.Ask(FindForm(), text, "移出素材", MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes) return;
        list.BeginUpdate();
        try
        {
            for (int j = sel.Count - 1; j >= 0; j--)
            {
                int i = sel[j];
                items[i].Thumb?.Dispose();
                items.RemoveAt(i);
                list.Items.RemoveAt(i);
            }
        }
        finally { list.EndUpdate(); }
        ShowEmpty();
        Note($"移出了 {sel.Count} 件素材。");
        host.SetStatus($"从素材架上移出了 {sel.Count} 件素材（盘上的对象不受影响）。");
    }

    internal void Dropped(string[] files)
    {
        var projects = files.Where(HoloDocument.IsProjectFile).ToList();
        var rest = files.Except(projects).ToList();
        if (projects.Count > 0)
        {
            if (OpenRequested is not null) OpenRequested(projects[0]);
            else host.SetStatus("工程文件要用“文件 → 打开”打开。");
        }
        if (rest.Count > 0) _ = AddFilesAsync(rest, false);
    }

    // ---- dragging a material onto the disc -------------------------------------------------------------------
    [DllImport("user32.dll")]
    static extern IntPtr WindowFromPoint(Point point);

    /// <summary>The disc under the mouse, and the point there in mm.</summary>
    static PointF? DiscPointUnderCursor()
    {
        var screen = Cursor.Position;
        for (Control? c = Control.FromChildHandle(WindowFromPoint(screen)); c is not null; c = c.Parent)
            if (c is Canvas.DiscCanvas disc)
            {
                var p = disc.PointToClient(screen);
                var (x, y) = disc.ToWorld(p.X, p.Y);
                return new PointF((float)x, (float)y);
            }
        return null;
    }

    void DragOut(Item it)
    {
        bool escaped = false;
        void Feedback(object? s, GiveFeedbackEventArgs e)
        {
            e.UseDefaultCursors = false;
            Cursor.Current = DiscPointUnderCursor() is null ? Cursors.No : Cursors.Cross;
        }
        void Query(object? s, QueryContinueDragEventArgs e)
        {
            if (e.EscapePressed) escaped = true;
        }
        list.GiveFeedback += Feedback;
        list.QueryContinueDrag += Query;
        host.SetStatus("松开鼠标，把素材放到盘面上的这个位置（Esc 不放）。");
        try { list.DoDragDrop(new DataObject(DragFormat, it.M.Name), DragDropEffects.Copy); }
        finally
        {
            list.GiveFeedback -= Feedback;
            list.QueryContinueDrag -= Query;
        }
        if (!escaped && DiscPointUnderCursor() is PointF at) PlaceRequested?.Invoke(it.M, at);
        else host.SetStatus(escaped ? "没有放。" : "要放到盘上：把素材拖到盘面上再松开，或者双击它。");
    }

    // ---- small things ----------------------------------------------------------------------------------------
    void ShowEmpty()
    {
        empty.Visible = items.Count == 0 && reading == 0;
        if (empty.Visible) empty.BringToFront(); else list.BringToFront();
    }

    void ShowReading()
    {
        if (reading > 0) Note($"正在读取素材……（还有 {reading} 件）");
        else if (note.Text.StartsWith("正在读取", StringComparison.Ordinal)) Note("");
        ShowEmpty();
    }

    void Note(string text, bool bad = false)
    {
        note.Text = text;
        note.ForeColor = bad ? DialogLayout.Bad : Theme.Muted;
        note.Visible = text.Length > 0;
        FitNote();
    }

    bool fittingNote;

    /// <summary>The note as tall as its text needs at its width (at most 6 lines; a longer one ends in "…").</summary>
    void FitNote()
    {
        if (fittingNote || note.Text.Length == 0 || note.Width <= 10) return;
        fittingNote = true;
        try
        {
            var flags = TextFormatFlags.WordBreak | TextFormatFlags.TextBoxControl;
            int width = Math.Max(1, note.ClientSize.Width - note.Padding.Horizontal);
            int line = TextRenderer.MeasureText("素", note.Font).Height;
            int need = TextRenderer.MeasureText(note.Text, note.Font, new Size(width, int.MaxValue), flags).Height;
            note.AutoEllipsis = need > 6 * line;
            int h = Math.Min(need, 6 * line) + note.Padding.Vertical + 2;
            if (note.Height != h) note.Height = h;
        }
        finally { fittingNote = false; }
    }

    internal string NoteText => note.Visible ? note.Text : "";
    internal int ThumbsDone => items.Count(i => i.Thumb is not null || i.NoThumb);
    internal int ThumbsMissing => items.Count(i => i.NoThumb);
    internal bool Reading => reading > 0;

    internal void SelectOnly(int index)
    {
        list.ClearSelected();
        if (index >= 0 && index < items.Count) list.SetSelected(index, true);
    }

    /// <summary>Keys pressed in the list: Delete and Enter work on the materials here (not on the object selected on
    /// the disc); the arrow keys move in the list (the window would move the picture on the disc with them). Null:
    /// the window's (undo and the rest).</summary>
    internal bool? ShelfKey(Keys keyData)
    {
        switch (keyData)
        {
            case Keys.Delete: RemoveSelected(); return true;
            case Keys.Enter: PlaceSelected(); return true;
        }
        return (keyData & ~Keys.Shift) is Keys.Up or Keys.Down or Keys.Left or Keys.Right or Keys.Home or Keys.End or Keys.PageUp or Keys.PageDown
            ? false                                          // the list's own (not the window's nudging)
            : null;
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) foreach (var it in items) it.Thumb?.Dispose();
        base.Dispose(disposing);
    }

    /// <summary>The list: each material drawn as its small picture, its name, and what it is (owner-drawn).</summary>
    sealed class ShelfList : ListBox
    {
        readonly ShelfPanel owner;
        static readonly Color Picked = Color.FromArgb(0xDD, 0xE9, 0xFA);
        static readonly Color Box = Color.FromArgb(0x22, 0x26, 0x2E);

        public ShelfList(ShelfPanel owner)
        {
            this.owner = owner;
            DrawMode = DrawMode.OwnerDrawFixed;
            SelectionMode = SelectionMode.MultiExtended;
            IntegralHeight = false;
            BorderStyle = BorderStyle.None;
            BackColor = Theme.Card;
            ItemHeight = Rows;
        }

        // room for a name on two lines and the line under it (a long file name wraps instead of being cut off)
        const int Rows = 64;

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            ItemHeight = Math.Min(255, DialogLayout.Px(this, Rows));
        }

        protected override void OnDpiChangedAfterParent(EventArgs e)
        {
            base.OnDpiChangedAfterParent(e);
            ItemHeight = Math.Min(255, DialogLayout.Px(this, Rows));
        }

        protected override bool ProcessCmdKey(ref Message msg, Keys keyData) =>
            owner.ShelfKey(keyData) ?? base.ProcessCmdKey(ref msg, keyData);

        protected override void OnDrawItem(DrawItemEventArgs e)
        {
            var g = e.Graphics;
            var r = e.Bounds;
            bool picked = (e.State & DrawItemState.Selected) != 0;
            using (var back = new SolidBrush(picked ? Picked : BackColor)) g.FillRectangle(back, r);
            if (e.Index < 0 || e.Index >= owner.items.Count) return;
            var it = owner.items[e.Index];
            int px(int n) => DialogLayout.Px(this, n);
            var box = new Rectangle(r.Left + px(4), r.Top + (r.Height - px(40)) / 2, px(64), px(40));
            using (var dark = new SolidBrush(Box)) g.FillRectangle(dark, box);
            if (it.Thumb is not null) PngData.DrawFitted(g, it.Thumb, box);
            else
                TextRenderer.DrawText(g, it.NoThumb ? "？" : "…", Font, box, Color.FromArgb(0x9A, 0xA3, 0xB1),
                                      TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine);
            int x = box.Right + px(8), w = Math.Max(10, r.Right - x - px(4));
            int line = TextRenderer.MeasureText(g, "素", Font).Height;
            int small = TextRenderer.MeasureText(g, "素", DialogLayout.SmallFont).Height;
            // the name on up to two lines (a long file name breaks anywhere), "…" only past that
            var wrap = TextFormatFlags.Left | TextFormatFlags.WordBreak | TextFormatFlags.TextBoxControl | TextFormatFlags.NoPrefix;
            int nameH = Math.Min(2 * line, TextRenderer.MeasureText(g, it.M.Name, Font, new Size(w, int.MaxValue), wrap).Height);
            int top = r.Top + Math.Max(px(2), (r.Height - nameH - px(1) - small) / 2);
            var nameBox = new Rectangle(x, top, w, nameH);
            TextRenderer.DrawText(g, Lang.T(it.M.Name), Font, nameBox, Theme.SectionText, wrap | TextFormatFlags.EndEllipsis);
            var infoBox = new Rectangle(x, nameBox.Bottom + px(1), w, small);
            TextRenderer.DrawText(g, Lang.T(MaterialText.Info(it.M)), DialogLayout.SmallFont, infoBox, Theme.Muted,
                                  TextFormatFlags.Left | TextFormatFlags.SingleLine | TextFormatFlags.NoPrefix | TextFormatFlags.EndEllipsis);
            if ((e.State & DrawItemState.Focus) != 0 && picked && Focused) ControlPaint.DrawFocusRectangle(g, r);
        }
    }
}
