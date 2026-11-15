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

    readonly IStudioHost host;
    readonly IBurnBackend backend;
    readonly Label summary, calLines, info, phase, problem, result;
    readonly TextBox isoBox, shaBox;
    readonly DialogCheckBox overwrite, confirm;
    readonly ProgressLine bar;
    readonly DialogStack resultPanel;
    readonly Button makeButton, checkButton, folderButton, verifyButton, close;
    readonly PrimaryButton burnButton;
    readonly System.Windows.Forms.Timer poll;
    string? calibrationId, calibrationError;
    string? madeIso, madeSha;                          // the image made in this window (and its fingerprint)
    JsonObject burn = new() { ["state"] = "idle" };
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

        isoBox = new TextBox { Text = DefaultIso(host.Document) };
        body.Controls.Add(DialogLayout.InputRow(isoBox, DialogLayout.Button("选择…", Browse), "ISO 存放位置"));
        overwrite = new DialogCheckBox { Text = "覆盖已有的同名文件", Margin = new Padding(0, 2, 0, 4) };
        body.Controls.Add(overwrite);
        body.Controls.Add(DialogLayout.Muted("写入速度：4×（Windows 自带的 IMAPI2，和标定时用的一样）。单层 DVD 镜像约 4.7 GB，留出 5 GB 空间。", bottom: 8));

        info = DialogLayout.Plain("插入一张全新的空白单层 DVD-R。点“刻录光盘”：先生成 ISO，再检查光驱和盘，最后只刻一次并回读比对。", bottom: 8);
        body.Controls.Add(info);
        confirm = new DialogCheckBox { Text = "我确认现在刻这张盘（只刻一次，失败不会自动重试）", Margin = new Padding(0, 2, 0, 8) };
        body.Controls.Add(confirm);
        bar = new ProgressLine { Margin = new Padding(0, 8, 0, 6) };
        body.Controls.Add(bar);
        phase = DialogLayout.Muted("");
        body.Controls.Add(phase);
        resultPanel = new DialogStack { Visible = false, Margin = new Padding(0, 2, 0, 4) };
        result = DialogLayout.Plain("", bottom: 2);
        result.ForeColor = DialogLayout.Good;
        resultPanel.Controls.Add(result);
        resultPanel.Controls.Add(DialogLayout.Muted("ISO 指纹（SHA-256）", bottom: 2));
        shaBox = new TextBox
        {
            ReadOnly = true, BorderStyle = BorderStyle.FixedSingle, BackColor = Theme.Window, ForeColor = Theme.SectionText,
            Font = new Font("Consolas", 10f * Theme.TestScale), Margin = new Padding(0, 0, 0, 6),
        };
        resultPanel.Controls.Add(shaBox);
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
        close = DialogLayout.Button("关闭", Close);
        burnButton = DialogLayout.Primary("刻录光盘");
        burnButton.Click += (_, _) => DialogLayout.RunAsync(burnButton, BurnDisc);
        Frame(body, DialogLayout.ButtonBar([folderButton, verifyButton], [makeButton, checkButton, close, burnButton]));
        CancelButton = close;

        poll = new System.Windows.Forms.Timer { Interval = Math.Max(20, Math.Min(BurnServices.PollMs, 300)) };
        poll.Tick += async (_, _) => await Poll();
        confirm.CheckedChanged += (_, _) => Buttons();
        isoBox.TextChanged += (_, _) => Buttons();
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
        };
        Shown += async (_, _) => await Begin();
        Buttons();
        CompleteLayout();
    }

    string BurnState => Reply.S(burn["state"]) ?? "idle";
    bool Busy => exporting || asking || BurnBusy.Contains(BurnState);

    internal TextBox IsoBox => isoBox;
    internal CheckBox Confirm => confirm;
    internal CheckBox Overwrite => overwrite;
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

    static string Full(string path)
    {
        try { return Path.GetFullPath(path.Trim().Length == 0 ? "." : path.Trim()); }
        catch (Exception e) when (e is ArgumentException or NotSupportedException or PathTooLongException) { return path; }
    }

    async Task Begin()
    {
        var doc = host.Document;
        summary.Text = $"{doc.Title} · {doc.Count} 个对象";
        try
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
                calLines.Text = string.Join("\n", Reply.Strings(cal?["lines"]));
                calLines.ForeColor = Reply.B(cal?["stale"]) ? DialogLayout.Bad : Theme.Muted;
            }
            var s = await backend.Status();
            if (IsDisposed) return;
            burn = s;
            RenderBurn();
            if (BurnBusy.Contains(BurnState)) poll.Start();
            if (await EngineCalls.Call(host, "export_status") is JsonObject st && Reply.S(st["state"]) == "running" && !IsDisposed)
            {
                StudioDialogs.StopWatch();                               // an export started earlier goes on here
                exporting = true;
                RenderExport(st);
                poll.Start();
            }
        }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException)
        {
            if (!IsDisposed) Problem("问不到引擎：" + e.Message);
        }
        if (doc.Count == 0) Problem("工程里还没有对象，生成不了 ISO。");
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

    void Buttons()
    {
        bool calOk = calibrationId is not null && calibrationError is null && host.Document.Count > 0;
        bool busy = Busy;
        makeButton.Enabled = calOk && !busy;
        checkButton.Enabled = !busy && File.Exists(Full(isoBox.Text));
        burnButton.Enabled = calOk && !busy && confirm.Checked;
        close.Enabled = BurnState != "burning";
        isoBox.ReadOnly = busy;
        overwrite.Enabled = !busy;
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
            var st = await EngineCalls.Call(host, "export_start", new JsonObject
            {
                ["out"] = out_, ["calibration_id"] = calibrationId, ["overwrite"] = overwrite.Checked, ["check"] = "quick",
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
        var lines = new List<string>();
        if (Reply.S(st["phase"]) is { Length: > 0 } ph) lines.Add(ph);
        lines.AddRange(Reply.Strings(st["log"]).TakeLast(2));
        if (state == "running") { phase.Text = string.Join("\n", lines); return; }
        exporting = false;
        phase.Text = "";
        if (state == "done")
        {
            bar.Value = 1000;
            madeIso = Reply.S(st["iso"]) ?? Reply.S(st["out"]);
            madeSha = Reply.S(st["sha256"]) ?? "";
            bool good = st["verdict"] is not JsonObject v || Reply.B(v["ok"]);
            result.Text = $"ISO 已生成：{madeIso}" + (good ? "（抽块核对通过）" : "");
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
        await Act(() => backend.Check(iso));
    }

    /// <summary>刻录光盘: the ISO made first when this window has not made it for the project as it is now; then the
    /// check; then, if it passed and the box is ticked, one more question and the one attempt.</summary>
    async Task BurnDisc()
    {
        if (!burnButton.Enabled) return;
        Problem("");
        if (madeIso is null || host.Document.Dirty || !File.Exists(madeIso))
        {
            await Make(burnNext: true);                        // goes on in Poll when the image is made
            return;
        }
        await CheckThenBurn();
    }

    async Task CheckThenBurn()
    {
        string iso = Full(madeIso ?? isoBox.Text);
        await Act(() => backend.Check(iso));
        // the check runs in the engine (it reads the drive and the disc): its verdict comes with the poll
        var until = DateTime.UtcNow.AddMinutes(5);
        while (!IsDisposed && BurnState == "checking" && DateTime.UtcNow < until)
        {
            if (!poll.Enabled) poll.Start();
            await Task.Delay(Math.Max(20, Math.Min(BurnServices.PollMs, 300)));
        }
        if (IsDisposed || BurnState != "checked") return;
        if (!Reply.B(burn["ok"]) || !confirm.Checked) return;           // the check says why
        if (DialogServices.Ask(this, "现在开始刻录？刻录大约 17 分钟，中途不要取出光盘。", "刻录光盘", MessageBoxButtons.YesNo, MessageBoxIcon.Question) != DialogResult.Yes)
            return;
        if (!confirm.Checked || BurnState != "checked") return;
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
            RenderBurn();
            if (BurnBusy.Contains(BurnState)) poll.Start();
        }
        catch (EngineError e)
        {
            if (!IsDisposed) DialogServices.Ask(this, e.Message, "刻录光盘", MessageBoxButtons.OK, MessageBoxIcon.Warning);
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
        if (st == "checking") lines.Add(Reply.S(s["phase"]) is { Length: > 0 } p ? p : "正在检查…");
        if (s["preflight"] is JsonObject pre && after.Contains(st))
        {
            var dev = pre["device"] as JsonObject;
            var med = pre["medium"] as JsonObject;
            string volumes = string.Join(", ", Reply.Strings(dev?["Volumes"]));
            lines.Add($"光驱：{Dict(dev, "Vendor")} {Dict(dev, "Product")}（{volumes}）".Replace("  ", " "));
            string sha = Reply.S(pre["sha256"]) ?? "";
            lines.Add($"盘：{(Reply.B(med?["PhysicallyBlank"]) ? "空白" : "不是空白盘")}，可写 {Dict(med, "FreeSectors")} 扇区；"
                      + $"镜像 {Dict(pre, "sectors")} 扇区，SHA-256 {(sha.Length > 16 ? sha[..16] : sha)}…");
        }
        if (s["image"] is JsonObject img && Reply.B(img["stale"]) && after.Contains(st)) lines.Add("注意：这个镜像不是用最新的标定生成的。");
        if (st == "checked")
            lines.Add(Reply.B(s["ok"]) ? (confirm.Checked ? "检查通过。" : "检查通过。勾选“我确认现在刻这张盘”后点“刻录光盘”。")
                                   : "检查没有通过：" + string.Join("；", Reply.Strings(s["problems"]).DefaultIfEmpty("原因不明")));
        if (st == "burning") lines.Add("正在刻录，不要取出光盘。");
        if (st is "done" or "verifying" || Reply.B(s["burned"]))
        {
            if (Reply.B(s["burned"])) lines.Add($"刻录成功（{Py.Fixed(Reply.D(s["burn_seconds"]) ?? 0, 0)} 秒）。");
            if (s["readback"] is JsonObject rb)
                lines.Add($"回读抽检：读了 {Dict(rb, "blocks_read")} 块，一致 {Dict(rb, "identical")}，不一致 {Dict(rb, "different")}，读错 {Dict(rb, "read_errors")}。"
                          + (Reply.B(s["readback_ok"]) ? "通过。" : ""));
            else if (Reply.S(s["readback_note"]) is { Length: > 0 } rn) lines.Add(rn);
            if (Reply.S(s["log_dir"]) is { Length: > 0 } log) lines.Add($"记录在 {log}");
        }
        if (st == "failed") lines.Add("刻录没有成功：" + (Reply.S(s["error"]) ?? ""));
        if (Reply.S(s["unavailable"]) is { Length: > 0 } why) lines.Add(why);
        if (lines.Count > 0)
        {
            info.Text = string.Join("\n", lines);
            info.ForeColor = st == "failed" || (st == "checked" && !Reply.B(s["ok"])) ? DialogLayout.Bad : Theme.SectionText;
        }
        if (!exporting)
        {
            double? progress = Reply.D(s["progress"]);
            bar.Value = (int)Math.Round(1000 * Math.Clamp(st == "burning" && progress is double v ? v : st == "done" ? 1.0 : bar.Value / 1000.0, 0, 1));
            string written = st == "burning" && Reply.L(s["written"]) is long w && w > 0 ? $"  {w}/{Dict(s, "total")} 扇区" : "";
            phase.Text = BurnBusy.Contains(st) ? (Reply.S(s["phase"]) ?? "") + written : "";
        }
        verifyButton.Visible = st == "done" && Reply.S(s["log_dir"]) is { Length: > 0 };
        Buttons();
        if (IsHandleCreated) FitContent();
    }
}
