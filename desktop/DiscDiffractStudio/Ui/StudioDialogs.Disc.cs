using System.Text.Json.Nodes;
using DiscDiffractStudio.Engine;
using DiscDiffractStudio.Model;

namespace DiscDiffractStudio.Ui;

public static partial class StudioDialogs
{
    /// <summary>刻录光盘…: one window for making the ISO and writing it:
    /// where the ISO goes, 生成 ISO (only the image), 检查光驱 (reads only), 刻录光盘 (the image made when it is not
    /// there yet, the drive and the disc checked, one more question, one attempt, the disc read back). Nothing is written
    /// to a disc unless 我确认现在刻这张盘 is ticked; a failed burn is never tried again by itself.</summary>
    public static void Burn(IStudioHost host, string? iso = null) => _ = DiscAsync(host);

    /// <summary>导出镜像… (the menu): the same window.</summary>
    public static void Export(IStudioHost host) => _ = DiscAsync(host);

    static async Task DiscAsync(IStudioHost host)
    {
        using var dlg = new DiscDialog(host, BurnServices.Backend(host));
        await DialogServices.Show(dlg, host.Window);
    }
}

/// <summary>The 刻录光盘 window: export (the engine's export_start / export_status) and burn (IBurnBackend) in one.</summary>
internal sealed class DiscDialog : DialogForm
{
    internal const string Who = "在 Disc Diffraction Studio 的刻录窗口里勾选确认后点击刻录光盘";
    static readonly string[] BurnBusy = ["checking", "burning", "verifying"];
    const string InfoDefault = "插入一张全新的空白单层 DVD-R。点“刻录光盘”：已有按现在的工程生成的 ISO 就直接用，没有就先生成；" +
                               "再检查光驱和盘，然后刻录（约 17 分钟，中途不要取出光盘）并回读比对。" +
                               "要照原样刻一个已有的 ISO，点“刻录已有的 ISO…”。";

    readonly IStudioHost host;
    readonly IBurnBackend backend;
    readonly Label summary, calLines, info, phase, problem, result, asIsNote;
    // 刻录已有的 ISO…: an ISO chosen to be written as it is, whatever project it was made from; 刻录光盘 then burns that
    // file. Typing another path or 生成 ISO leaves this mode.
    string? asIs;
    string? projectCalText;                            // the project's calibration lines (shown again when asIs ends)
    Color projectCalColour;
    readonly TextBox isoBox, shaBox;
    readonly DialogCheckBox overwrite, confirm, otherCal;
    bool staleCalibration, staleImage;                 // the project's calibration / the image checked is not DiscImageStudio's newest
    readonly ProgressLine bar;
    readonly DialogStack resultPanel;
    readonly Button makeButton, checkButton, folderButton, verifyButton, close, existingButton;
    readonly PrimaryButton burnButton;
    readonly System.Windows.Forms.Timer poll;
    string? calibrationId, calibrationError;
    string? madeIso, madeSha;                          // the image made in this window (and its fingerprint)
    JsonObject burn = new() { ["state"] = "idle" };
    bool fromBefore;                                   // the burner's state shown was started before this window opened
    bool exporting, asking, burnAfterExport;
    int burns;

    public DiscDialog(IStudioHost host, IBurnBackend backend) : base("刻录光盘", 720, 640)
    {
        this.host = host;
        this.backend = backend;
        var body = new DialogStack();
        body.Controls.Add(DialogLayout.Title("生成 ISO，刻到空白 DVD-R 上"));
        summary = DialogLayout.Plain("", bottom: 2);
        body.Controls.Add(summary);
        calLines = DialogLayout.Muted("正在读标定……", bottom: 10);
        body.Controls.Add(calLines);
        // an image made with another calibration than DiscImageStudio's newest: a pack of blank discs can hold two
        // kinds, each with its own calibration, so which one this disc goes with is confirmed by hand (shown only then)
        otherCal = new DialogCheckBox { Text = "这张盘配的就是这份标定，照它刻", Visible = false, Margin = new Padding(0, 0, 0, 10) };
        body.Controls.Add(otherCal);

        isoBox = new TextBox { Text = DefaultIso(host.Document) };
        body.Controls.Add(DialogLayout.InputRow(isoBox, DialogLayout.Button("选择…", Browse), "ISO 存放位置"));
        asIsNote = DialogLayout.Muted("", bottom: 4);
        asIsNote.Visible = false;
        body.Controls.Add(asIsNote);
        overwrite = new DialogCheckBox { Text = "覆盖已有的同名文件", Margin = new Padding(0, 2, 0, 4) };
        body.Controls.Add(overwrite);
        body.Controls.Add(DialogLayout.Muted("单层 DVD 的 ISO 约 4.7 GB，硬盘上要留出 5 GB 空间。", bottom: 8));

        info = DialogLayout.Plain(InfoDefault, bottom: 8);
        body.Controls.Add(info);
        confirm = new DialogCheckBox { Text = "我确认现在刻这张盘，只刻一次，失败不自动重试", Margin = new Padding(0, 2, 0, 8) };
        body.Controls.Add(confirm);
        bar = new ProgressLine { Margin = new Padding(0, 8, 0, 6) };
        body.Controls.Add(bar);
        phase = DialogLayout.Muted("");
        body.Controls.Add(phase);
        resultPanel = new DialogStack { Visible = false, Margin = new Padding(0, 2, 0, 4) };
        result = DialogLayout.Plain("", bottom: 2);
        result.ForeColor = DialogLayout.Good;
        resultPanel.Controls.Add(result);
        // the image's fingerprint is kept (the layout file, the burn's check) but not shown (nothing to act on)
        shaBox = new TextBox
        {
            ReadOnly = true, BorderStyle = BorderStyle.FixedSingle, BackColor = Theme.Window, ForeColor = Theme.SectionText,
            Font = new Font("Consolas", 10f * Theme.TestScale), Margin = new Padding(0, 0, 0, 6), Visible = false,
        };
        body.Controls.Add(resultPanel);
        problem = DialogLayout.Plain("");
        problem.ForeColor = DialogLayout.Bad;
        problem.Visible = false;
        body.Controls.Add(problem);

        folderButton = DialogLayout.Button("打开所在文件夹", () => { if (madeIso is not null) DialogServices.ShowInFolder(madeIso); });
        folderButton.Visible = false;
        verifyButton = DialogLayout.AsyncButton("再回读一次", Verify);
        verifyButton.Visible = false;
        makeButton = DialogLayout.AsyncButton("生成 ISO", () => Make(burnNext: false));
        checkButton = DialogLayout.AsyncButton("检查光驱", Check);
        existingButton = DialogLayout.AsyncButton("刻录已有的 ISO…", ChooseExisting);
        close = DialogLayout.Button("关闭", Close);
        burnButton = DialogLayout.Primary("刻录光盘");
        burnButton.Click += (_, _) => DialogLayout.RunAsync(burnButton, BurnDisc);
        Frame(body, DialogLayout.ButtonBar([existingButton, folderButton, verifyButton], [makeButton, checkButton, close, burnButton]));
        CancelButton = close;

        poll = new System.Windows.Forms.Timer { Interval = Math.Max(20, Math.Min(BurnServices.PollMs, 300)) };
        poll.Tick += async (_, _) => await Poll();
        confirm.CheckedChanged += (_, _) => Buttons();
        otherCal.CheckedChanged += (_, _) => Buttons();
        isoBox.TextChanged += (_, _) =>
        {
            if (asIs is not null && !string.Equals(Full(isoBox.Text), asIs, StringComparison.OrdinalIgnoreCase)) LeaveAsIs();
            // another file in the box: what was said of the one before (its check, its burn, "ISO 已生成") goes, and so
            // does "这张盘配的就是这份标定" said for it (not when 生成 ISO itself names the file it makes)
            if (Reply.S(burn["iso"]) is string was && !string.Equals(Full(was), Full(isoBox.Text), StringComparison.OrdinalIgnoreCase))
            {
                ClearBurnView();
                if (!asking && !exporting) ForgetOther();
            }
            if (madeIso is not null && !Busy && !string.Equals(Full(madeIso), Full(isoBox.Text), StringComparison.OrdinalIgnoreCase))
            {
                madeIso = null;
                resultPanel.Visible = false;
                folderButton.Visible = false;
            }
            Buttons();
        };
        FormClosing += (_, e) =>
        {
            if (BurnState == "burning")
            {
                e.Cancel = true;
                Problem("正在刻录，等刻完再关这个窗口。");
                return;
            }
            poll.Stop();
        };
        FormClosed += (_, _) =>
        {
            poll.Dispose();
            if (exporting) StudioDialogs.WatchExport(host);          // it goes on in the engine: the status bar says when it is done
            if (exporting && burnAfterExport)                        // the burn that was to follow is not done: said
                host.SetStatus("刻录窗口关了：ISO 照样在后台生成，生成完不会自动刻录。");
        };
        Shown += async (_, _) => await Begin();
        Buttons();
        CompleteLayout();
    }

    string BurnState => Reply.S(burn["state"]) ?? "idle";
    bool Busy => exporting || asking || BurnBusy.Contains(BurnState);

    internal TextBox IsoBox => isoBox;
    internal CheckBox Confirm => confirm;
    internal CheckBox OtherCalibration => otherCal;
    internal CheckBox Overwrite => overwrite;

    /// <summary>The image (or the project it will be made from) uses another calibration than the newest: burning it
    /// needs a tick that this disc goes with that calibration. An ISO written as it is: its own calibration only.</summary>
    bool NeedsOther => asIs is not null ? staleImage : staleCalibration || staleImage;
    internal Button ExistingButton => existingButton;
    internal string AsIsText => asIsNote.Visible ? asIsNote.Text : "";
    internal string? AsIsIso => asIs;
    bool OtherSaid => NeedsOther && otherCal.Checked;

    void ShowOther()
    {
        if (otherCal.Visible == NeedsOther) return;
        otherCal.Visible = NeedsOther;
        if (IsHandleCreated) FitContent();
    }
    internal Button MakeButton => makeButton;
    internal Button CheckButton => checkButton;
    internal Button BurnButton => burnButton;
    internal Button VerifyButton => verifyButton;
    internal string InfoText => info.Text;
    internal string CalibrationText => calLines.Text;
    internal Label CalibrationLabel => calLines;
    internal string ProblemText => problem.Visible ? problem.Text : "";
    internal string ResultText => resultPanel.Visible ? result.Text + "\n" + shaBox.Text : "";
    internal string BurnStateName => BurnState;
    internal int Burns => burns;
    internal bool Exporting => exporting;

    static string DefaultIso(HoloDocument doc) =>
        doc.Path is null ? "" : Path.Combine(Path.GetDirectoryName(doc.Path)!, HoloDocument.DisplayName(doc.Path) + ".iso");

    /// <summary>name-2.iso, name-3.iso …: the first whose ISO and layout file are both free.</summary>
    static string FreeIsoName(string iso)
    {
        string dir = Path.GetDirectoryName(iso) ?? "", stem = Path.GetFileNameWithoutExtension(iso);
        var m = System.Text.RegularExpressions.Regex.Match(stem, @"^(.*)-(\d+)$");
        string root = m.Success ? m.Groups[1].Value : stem;
        for (int n = m.Success ? int.Parse(m.Groups[2].Value) + 1 : 2; ; n++)
        {
            string c = Path.Combine(dir, $"{root}-{n}.iso");
            if (!File.Exists(c) && !File.Exists(Path.Combine(dir, $"{root}-{n}_layout.json"))) return c;
        }
    }

    static string Full(string path)
    {
        try { return Path.GetFullPath(path.Trim().Length == 0 ? "." : path.Trim()); }
        catch (Exception e) when (e is ArgumentException or NotSupportedException or PathTooLongException) { return path; }
    }

    string ProjectSummary => $"{host.Document.Title} · {host.Document.Count} 个对象";

    /// <summary>The project's calibration, read from the engine and shown (at the start, and again when it changed
    /// while the window was open).</summary>
    async Task ReadCalibration()
    {
        var cal = await EngineCalls.Call(host, "calibration") as JsonObject;
        if (IsDisposed) return;
        calibrationError = Reply.S(cal?["error"]);
        calibrationId = Reply.S(cal?["id"]);
        if (calibrationError is not null || calibrationId is null)
        {
            calLines.Text = "标定读不出来：" + (calibrationError ?? "引擎没有给出标定") + "。先用“DIS 标定…”选好标定。";
            calLines.ForeColor = DialogLayout.Bad;
        }
        else
        {
            calLines.Text = StudioDialogs.CalibrationShown(Reply.Strings(cal?["lines"]));
            calLines.ForeColor = Reply.B(cal?["stale"]) ? DialogLayout.Bad : Theme.Muted;
            staleCalibration = Reply.B(cal?["stale"]);
            ShowOther();
        }
        projectCalText = calLines.Text;
        projectCalColour = calLines.ForeColor;
        Buttons();                                         // 生成 ISO usable as soon as the calibration is known
        if (IsHandleCreated) FitContent();
    }

    /// <summary>The ISO of this project's name made last from the project as it is now: name.iso, name-2.iso …, the
    /// newest that matches (so that a name-2.iso is found again instead of a third one being made).</summary>
    async Task<(string Iso, JsonObject Status)?> MadeBefore()
    {
        string first = Full(isoBox.Text);
        if (first.Length == 0 || !Directory.Exists(Path.GetDirectoryName(first))) return null;
        string dir = Path.GetDirectoryName(first)!, stem = Path.GetFileNameWithoutExtension(first);
        var candidates = new[] { first }
            .Concat(Directory.EnumerateFiles(dir, stem + "-*.iso")
                             .Where(p => System.Text.RegularExpressions.Regex.IsMatch(Path.GetFileNameWithoutExtension(p), "^" + System.Text.RegularExpressions.Regex.Escape(stem) + @"-\d+$")))
            .Where(File.Exists)
            .OrderByDescending(File.GetLastWriteTimeUtc)
            .Take(8);
        foreach (string iso in candidates)
        {
            if (await IsoStatus(iso) is JsonObject st && Reply.B(st["matches"])) return (iso, st);
            if (IsDisposed) return null;
        }
        return null;
    }

    async Task Begin()
    {
        var doc = host.Document;
        summary.Text = ProjectSummary;
        try
        {
            await ReadCalibration();
            if (IsDisposed) return;
            var s = await backend.Status();
            if (IsDisposed) return;
            // a check or a burn still at work (the window was closed meanwhile) is shown as it goes; how the last one
            // ended is shown under the name of its ISO and the time, so that it is not taken for this one; 生成 ISO,
            // 刻录已有的 ISO… or another path clears it
            string last = Reply.S(s["state"]) ?? "idle";
            if (BurnBusy.Contains(last) || Reply.S(s["unavailable"]) is { Length: > 0 } || (last is "done" or "failed" && Reply.S(s["iso"]) is not null))
            {
                burn = s;
                fromBefore = last != "idle";
                RenderBurn();
            }
            if (BurnBusy.Contains(BurnState)) poll.Start();
            if (await EngineCalls.Call(host, "export_status") is JsonObject st && Reply.S(st["state"]) == "running" && !IsDisposed)
            {
                StudioDialogs.StopWatch();                               // an export started earlier goes on here
                exporting = true;
                RenderExport(st);
                poll.Start();
            }
            else if (!IsDisposed && await MadeBefore() is { } found && !IsDisposed)
            {
                var (iso, made) = found;
                if (!string.Equals(iso, Full(isoBox.Text), StringComparison.OrdinalIgnoreCase)) isoBox.Text = iso;
                madeIso = iso;                                           // made earlier, from the project as it is now
                madeSha = Reply.S(made["sha256"]) ?? "";
                result.Text = "已有按现在的工程和标定生成的 ISO，可以直接刻";
                result.ForeColor = DialogLayout.Good;
                shaBox.Text = madeSha;
                resultPanel.Visible = true;
                folderButton.Visible = true;
            }
        }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException)
        {
            if (!IsDisposed) Problem("问不到引擎：" + e.Message);
        }
        if (doc.Count == 0) Problem("工程里还没有对象，生成不了 ISO；已有的 ISO 可以用“刻录已有的 ISO…”刻。");
        if (!IsDisposed)
        {
            Buttons();
            FitContent();
        }
    }

    void Browse()
    {
        using var dlg = new SaveFileDialog { Title = "ISO 存放位置", Filter = "光盘镜像|*.iso", DefaultExt = "iso", OverwritePrompt = false, AddExtension = true };
        try
        {
            string current = isoBox.Text.Trim();
            if (current.Length > 0)
            {
                dlg.FileName = Path.GetFileName(current);
                if (Path.GetDirectoryName(current) is { Length: > 0 } dir && Directory.Exists(dir)) dlg.InitialDirectory = dir;
            }
        }
        catch (ArgumentException) { }
        if (DialogServices.Pick(dlg, this) == DialogResult.OK) isoBox.Text = dlg.FileName;
    }

    /// <summary>刻录已有的 ISO…: an ISO file chosen to be written as it is (made from this project or any other, in this
    /// version or an older one); the drive, the disc and the ISO's own calibration are checked at once (reads only).
    /// The burn itself still needs 我确认现在刻这张盘 and 刻录光盘.</summary>
    async Task ChooseExisting()
    {
        if (Busy) return;
        using var dlg = new OpenFileDialog { Title = "刻录已有的 ISO", Filter = "光盘镜像|*.iso", CheckFileExists = true };
        try
        {
            string current = Full(isoBox.Text);
            if (Path.GetDirectoryName(current) is { Length: > 0 } dir && Directory.Exists(dir)) dlg.InitialDirectory = dir;
        }
        catch (ArgumentException) { }
        if (DialogServices.Pick(dlg, this) != DialogResult.OK) return;
        string iso = Full(dlg.FileName);
        Problem("");
        ClearBurnView();
        ForgetOther();                                     // said of another image, maybe of another calibration
        asIs = iso;
        isoBox.Text = iso;
        summary.Text = $"照原样刻：{Path.GetFileName(iso)}";
        madeIso = iso;
        resultPanel.Visible = false;
        folderButton.Visible = true;
        var st = await IsoStatus(iso);
        if (IsDisposed || asIs != iso) return;
        asIsNote.Text = Reply.B(st?["matches"])
            ? "这个 ISO 是按现在打开的工程生成的，照它原样刻。"
            : "这个 ISO 不是按现在打开的工程生成的，照它原样刻，不重新生成。";
        asIsNote.Visible = true;
        FitContent();
        await Act(() => backend.Check(iso, OtherSaid));
    }

    /// <summary>What an earlier check or burn ended with, off the window (the engine keeps its own record): a new ISO
    /// is made, another ISO is chosen or typed. Nothing that is still at work is cleared.</summary>
    void ClearBurnView()
    {
        if (BurnBusy.Contains(BurnState)) return;
        burn = new JsonObject { ["state"] = "idle" };
        fromBefore = false;
        info.Text = InfoDefault;
        info.ForeColor = Theme.SectionText;
        if (!exporting)
        {
            bar.Value = 0;
            phase.Text = "";
        }
        verifyButton.Visible = false;
        if (asIs is null) ShowProjectCalibration();         // an image of other numbers checked before: its lines go
        if (IsHandleCreated) FitContent();
    }

    /// <summary>"这张盘配的就是这份标定" and what the check said of the image's calibration: for that image only.</summary>
    void ForgetOther()
    {
        staleImage = false;
        otherCal.Checked = false;
        ShowOther();
    }

    void ShowProjectCalibration()
    {
        if (projectCalText is null) return;
        calLines.Text = projectCalText;
        calLines.ForeColor = projectCalColour;
    }

    /// <summary>Back from 刻录已有的 ISO to the project's own: its calibration lines again.</summary>
    void LeaveAsIs()
    {
        asIs = null;
        ForgetOther();
        asIsNote.Visible = false;
        summary.Text = ProjectSummary;
        ShowProjectCalibration();
        if (IsHandleCreated) FitContent();
    }

    void Buttons()
    {
        bool calOk = calibrationId is not null && calibrationError is null && host.Document.Count > 0;
        bool busy = Busy;
        makeButton.Enabled = calOk && !busy;
        checkButton.Enabled = !busy && File.Exists(Full(isoBox.Text));
        existingButton.Enabled = !busy;
        verifyButton.Enabled = !busy;                      // (not while an ISO is being made)
        // an ISO written as it is needs no project: its own layout file says how it was made
        burnButton.Enabled = (calOk || asIs is not null) && !busy && confirm.Checked && (!NeedsOther || otherCal.Checked);
        close.Enabled = BurnState != "burning";
        isoBox.ReadOnly = busy;
        overwrite.Enabled = !busy;
        otherCal.Enabled = !busy;
        BurnServices.Writing = BurnState == "burning";
    }

    void Problem(string text)
    {
        problem.Text = text;
        problem.Visible = text.Length > 0;
        if (text.Length > 0 && IsHandleCreated) FitContent();
    }

    // ---- making the ISO ---------------------------------------------------------------------------------------------
    /// <summary>生成 ISO: the project saved, the image written (with a quick check of it). burnNext: 刻录光盘 goes on
    /// once it is made.</summary>
    async Task Make(bool burnNext)
    {
        if (Busy) return;
        Problem("");
        if (asIs is not null)
        {
            LeaveAsIs();                                   // 生成 ISO makes the project's own image
            isoBox.Text = DefaultIso(host.Document);
        }
        ClearBurnView();                                   // what the check or burn before said is not about this ISO
        staleImage = false;                                // the image to be made has the project's calibration
        ShowOther();                                       // (a tick for the project's own older calibration stays)
        asking = true;
        Buttons();
        try
        {
            string before = DefaultIso(host.Document);
            if (!host.SaveFirst("生成 ISO 用的是存好的工程文件，要先保存。")) return;
            var doc = host.Document;
            if (doc.Path is null || doc.Dirty) { Problem("工程还没有保存：生成 ISO 用的是存好的工程文件，先保存。"); return; }
            if (isoBox.Text.Trim().Length == 0 || string.Equals(isoBox.Text.Trim(), before, StringComparison.OrdinalIgnoreCase))
                isoBox.Text = DefaultIso(doc);
            string out_ = isoBox.Text.Trim();
            if (!out_.EndsWith(".iso", StringComparison.OrdinalIgnoreCase)) out_ += ".iso";
            // an ISO of that name is there (made from the project before its latest changes, or already on a disc): it
            // stays, the new one gets the next free name
            if (!overwrite.Checked && File.Exists(Full(out_)))
            {
                string was = Path.GetFileName(out_);
                out_ = FreeIsoName(Full(out_));
                isoBox.Text = out_;
                host.SetStatus($"已经有 {was}，留着不动；新的 ISO 存成 {Path.GetFileName(out_)}。");
            }
            var st = await EngineCalls.Call(host, "export_start", new JsonObject
            {
                // no check after the image is written
                ["out"] = out_, ["calibration_id"] = calibrationId, ["overwrite"] = overwrite.Checked, ["check"] = "none",
            });
            if (IsDisposed) return;
            exporting = true;
            burnAfterExport = burnNext;
            madeIso = null;
            resultPanel.Visible = false;
            folderButton.Visible = false;
            if (st is JsonObject o) RenderExport(o);
            poll.Start();
            host.SetStatus("正在生成 ISO……");
        }
        catch (EngineError e)
        {
            if (!IsDisposed) Problem("没有开始生成 ISO：" + e.Message);
            // the calibration changed while the window was open (a new one made in DiscImageStudio): shown again, so
            // that the next click goes with what is shown
            if (!IsDisposed && e.Message.Contains("标定变了", StringComparison.Ordinal))
            {
                try { await ReadCalibration(); } catch (Exception x) when (x is EngineError or ObjectDisposedException or InvalidOperationException) { }
            }
        }
        finally
        {
            asking = false;
            if (!IsDisposed) Buttons();
        }
    }

    void RenderExport(JsonObject st)
    {
        string state = Reply.S(st["state"]) ?? "idle";
        bar.Value = (int)Math.Round(1000 * Math.Clamp(Reply.D(st["progress"]) ?? 0, 0, 1));
        // the step at work, with the bar: nothing else (the engine's own lines go to its log)
        var lines = new List<string>();
        if (Reply.S(st["phase"]) is { Length: > 0 } ph) lines.Add(ph);
        // said from the first moment, while the engine is still preparing
        if (state == "running") { phase.Text = string.Join("\n", lines.Prepend("正在生成 ISO")); return; }
        exporting = false;
        phase.Text = "";
        if (state == "done")
        {
            bar.Value = 1000;
            madeIso = Reply.S(st["iso"]) ?? Reply.S(st["out"]);
            madeSha = Reply.S(st["sha256"]) ?? "";
            bool good = st["verdict"] is not JsonObject v || Reply.B(v["ok"]);
            result.Text = "ISO 已生成";                                      // its path: the ISO box above
            if (StudioDialogs.SkippedLine(st) is { Length: > 0 } skipped) Problem(skipped);
            result.ForeColor = good ? DialogLayout.Good : DialogLayout.Bad;
            shaBox.Text = madeSha;
            resultPanel.Visible = true;
            folderButton.Visible = madeIso is not null;
            host.SetStatus(StudioDialogs.ExportDoneLine(st));
            if (!good)
            {
                burnAfterExport = false;
                Problem("ISO 的核对没有通过，不刻：" + string.Join("；", Reply.Strings((st["verdict"] as JsonObject)?["problems"]).Take(3)));
            }
            if (madeIso is not null && Full(isoBox.Text) != Full(madeIso)) isoBox.Text = madeIso;
            FitContent();
        }
        else if (state == "error")
        {
            burnAfterExport = false;
            Problem("生成 ISO 出错：" + (Reply.S(st["error"]) ?? "原因不明"));
        }
    }

    // ---- the drive ----------------------------------------------------------------------------------------------------
    /// <summary>检查光驱: reads only (the drive, the disc in it, the image's fingerprint and calibration).</summary>
    async Task Check()
    {
        string iso = Full(isoBox.Text);
        if (!File.Exists(iso)) { Problem("还没有这个 ISO：先点“生成 ISO”。"); return; }
        Problem("");
        await Act(() => backend.Check(iso, OtherSaid));
    }

    /// <summary>刻录光盘: an image made from the project as it is now (its layout file holds the project it was made
    /// from: the engine's iso_status) is written as it is, made in this window or before; any other is made first. Then
    /// the check; then, if it passed and the box is ticked, the one attempt.</summary>
    async Task BurnDisc()
    {
        if (!burnButton.Enabled) return;
        Problem("");
        string iso = Full(isoBox.Text);                                 // what the box says is what goes on the disc
        if (asIs is not null && string.Equals(iso, asIs, StringComparison.OrdinalIgnoreCase))
        {
            if (!File.Exists(iso)) { Problem("这个 ISO 不见了：再用“刻录已有的 ISO…”选一次。"); return; }
            madeIso = iso;                                 // 刻录已有的 ISO: this file as it is, never made again
            await CheckThenBurn();
            return;
        }
        var st = await IsoStatus(iso);
        if (IsDisposed) return;
        if (st is null || !Reply.B(st["matches"]))
        {
            await Make(burnNext: true);                        // goes on in Poll when the image is made
            return;
        }
        madeIso = iso;
        await CheckThenBurn();
    }

    async Task<JsonObject?> IsoStatus(string iso)
    {
        try { return await EngineCalls.Call(host, "iso_status", new JsonObject { ["iso"] = iso }) as JsonObject; }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException) { return null; }
    }

    async Task CheckThenBurn()
    {
        string iso = Full(isoBox.Text);
        await Act(() => backend.Check(iso, OtherSaid));
        // the check runs in the engine (it reads the drive and the disc): its verdict comes with the poll
        var until = DateTime.UtcNow.AddMinutes(5);
        while (!IsDisposed && BurnState == "checking" && DateTime.UtcNow < until)
        {
            if (!poll.Enabled) poll.Start();
            await Task.Delay(Math.Max(20, Math.Min(BurnServices.PollMs, 300)));
        }
        if (!IsDisposed && BurnState == "checking") Problem("检查光驱 5 分钟还没结束：看看光驱里的盘，再点一次“刻录光盘”。");
        if (IsDisposed || BurnState != "checked") return;
        if (!Reply.B(burn["ok"]) || !confirm.Checked) return;           // the check says why
        // (an image of an older calibration: the ticked box and the red calibration lines already say so). The ticked
        // 我确认现在刻这张盘 is the go-ahead: no second question (one left waiting lets the check grow older than
        // 15 minutes, and the burn is then refused)
        burns++;
        await Act(() => backend.Start(iso, true, Who));
    }

    async Task Verify()
    {
        string? iso = Reply.S(burn["iso"]), log = Reply.S(burn["log_dir"]);
        if (iso is null || log is null) return;
        await Act(() => backend.Verify(iso, log));
    }

    async Task Act(Func<Task<JsonObject>> step)
    {
        if (asking) return;
        asking = true;
        Buttons();
        try
        {
            var s = await step();
            if (IsDisposed) return;
            burn = s;
            fromBefore = false;
            RenderBurn();
            if (BurnBusy.Contains(BurnState)) poll.Start();
        }
        catch (EngineError e)
        {
            if (!IsDisposed) Problem(e.Message);                         // in the window's red line, not a pop-up
        }
        finally
        {
            asking = false;
            if (!IsDisposed) Buttons();
        }
    }

    async Task Poll()
    {
        if (asking) return;
        asking = true;
        try
        {
            if (exporting)
            {
                var st = await EngineCalls.Call(host, "export_status") as JsonObject;
                if (IsDisposed || st is null) return;
                RenderExport(st);
            }
            else if (BurnBusy.Contains(BurnState))
            {
                var s = await backend.Status();
                if (IsDisposed) return;
                burn = s;
                RenderBurn();
            }
            if (!exporting && !BurnBusy.Contains(BurnState)) poll.Stop();
        }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException)
        {
            if (IsDisposed) return;
            exporting = false;
            poll.Stop();
            Problem("进度问不到了：" + e.Message);
        }
        finally
        {
            asking = false;
            if (!IsDisposed) Buttons();
        }
        // the image is made and 刻录光盘 asked for it: go on with the check and the burn
        if (!IsDisposed && burnAfterExport && !exporting && madeIso is not null)
        {
            burnAfterExport = false;
            await CheckThenBurn();
        }
    }

    static string Dict(JsonNode? n, string key) => Reply.S((n as JsonObject)?[key]) ?? (n as JsonObject)?[key]?.ToJsonString() ?? "";

    /// <summary>What the window says for a state of the burner.</summary>
    void RenderBurn()
    {
        var s = burn;
        string st = BurnState;
        var lines = new List<string>();
        string[] after = ["checked", "burning", "verifying", "done", "failed"];
        // started before this window opened: said with its ISO and its time, so that it is not read as this one's
        if (fromBefore && st != "idle" && Reply.S(s["iso"]) is string was)
        {
            string when = Reply.D(s["started"]) is double t ? DateTimeOffset.FromUnixTimeMilliseconds((long)(t * 1000)).LocalDateTime.ToString("HH:mm", System.Globalization.CultureInfo.InvariantCulture) : "";
            lines.Add(when.Length > 0 ? $"上一次（{when} 开始）用的是 {Path.GetFileName(was)}：" : $"上一次用的是 {Path.GetFileName(was)}：");
        }
        if (st == "checking") lines.Add(Reply.S(s["phase"]) is { Length: > 0 } p ? p : "正在检查…");
        if (s["preflight"] is JsonObject pre && after.Contains(st))
        {
            // the drive and whether the disc is blank: what matters for the burn (sectors and fingerprints are in the log)
            var dev = pre["device"] as JsonObject;
            var med = pre["medium"] as JsonObject;
            string volumes = string.Join(", ", Reply.Strings(dev?["Volumes"]));
            lines.Add($"光驱：{Dict(dev, "Vendor")} {Dict(dev, "Product")}（{volumes}），{(Reply.B(med?["PhysicallyBlank"]) ? "盘是空白的" : "盘不是空白的")}".Replace("  ", " "));
        }
        if (s["image"] is JsonObject img && after.Contains(st))
        {
            // an image of an older calibration: the red calibration lines and the check box say so (and, not ticked,
            // the check's own reason); the box is still required
            staleImage = Reply.B(img["stale"]);
            bool own = asIs is not null && string.Equals(Reply.S(s["iso"]) ?? "", asIs, StringComparison.OrdinalIgnoreCase);
            // an image of another calibration than the project's (an older ISO checked): its own calibration is shown,
            // not the project's
            bool other = !own && Reply.S(img["id"]) is string iid && calibrationId is not null && iid != calibrationId;
            if (own || other)
            {
                // 刻录已有的 ISO: the calibration the ISO itself was made with (its layout file), not the project's
                calLines.Text = (other ? "这个 ISO 用的标定和工程现在的不一样：\n" : "")
                                + StudioDialogs.CalibrationShown(Reply.Strings(img["lines"]));
                calLines.ForeColor = staleImage || other ? DialogLayout.Bad : Theme.Muted;
            }
            ShowOther();
        }
        if (st == "checked")
            lines.Add(Reply.B(s["ok"]) ? (confirm.Checked ? "检查通过。" : "检查通过。勾选“我确认现在刻这张盘”后点“刻录光盘”。")
                                   : "检查没有通过：" + string.Join("；", Reply.Strings(s["problems"]).DefaultIfEmpty("原因不明")));
        if (st == "burning") lines.Add("正在刻录，不要取出光盘。");
        if (st is "done" or "verifying" || Reply.B(s["burned"]))
        {
            // only what is known: no time when it is not known, the read-back named as a sample, nothing when no block
            // was read
            if (Reply.B(s["burned"]))
                lines.Add(Reply.D(s["burn_seconds"]) is double sec && sec > 0 ? $"刻录成功，用了 {Py.Fixed(sec / 60.0, 0)} 分钟。" : "刻录成功。");
            double readN = s["readback"] is JsonObject rb0 ? Reply.D(rb0["blocks_read"]) ?? 0 : 0;
            if (s["readback"] is JsonObject rb && readN > 0)
            {
                double same = Reply.D(rb["identical"]) ?? 0, diff = Reply.D(rb["different"]) ?? 0, errs = Reply.D(rb["read_errors"]) ?? 0;
                // every block read was right, and from one place on nothing could be read: the disc taken out (or the
                // drive gave up) in the middle of the read-back, not a fault of what was written
                bool cut = diff == 0 && errs > 0 && same > 0 && Reply.D(rb["first_error_lba"]) is double fe && Reply.D(rb["last_good_lba"]) is double lg && fe > lg;
                lines.Add(Reply.B(s["readback_ok"]) ? $"回读抽查了 {readN:0} 块，都和 ISO 一致。"
                          : cut ? $"回读抽查：前 {same:0} 块都和 ISO 一致，之后的 {errs:0} 块读不到（多半是盘被取出了）。"
                          : $"回读抽查了 {readN + errs:0} 块：有 {diff:0} 块和 ISO 不一致、{errs:0} 块读不出来。");
            }
            else if (Reply.S(s["readback_note"]) is { Length: > 0 } rn) lines.Add(rn);
        }
        if (st == "failed") lines.Add("刻录没有成功：" + (Reply.S(s["error"]) ?? ""));
        if (Reply.S(s["unavailable"]) is { Length: > 0 } why) lines.Add(why);
        // one tick, one attempt: after a burn both boxes are cleared, so that the next disc is a choice of its own
        if (st is "done" or "failed" && !fromBefore)
        {
            confirm.Checked = false;
            otherCal.Checked = false;
        }
        if (lines.Count > 0)
        {
            info.Text = string.Join("\n", lines);
            info.ForeColor = st == "failed" || (st == "checked" && !Reply.B(s["ok"])) ? DialogLayout.Bad : Theme.SectionText;
        }
        if (!exporting)
        {
            double? progress = Reply.D(s["progress"]);
            bar.Value = (int)Math.Round(1000 * Math.Clamp(st == "burning" && progress is double v ? v : st == "done" ? 1.0 : bar.Value / 1000.0, 0, 1));
            phase.Text = BurnBusy.Contains(st) ? Reply.S(s["phase"]) ?? "" : "";      // the step; the bar says how far
        }
        verifyButton.Visible = st == "done" && Reply.S(s["log_dir"]) is { Length: > 0 };
        Buttons();
        if (IsHandleCreated) FitContent();
    }
}
