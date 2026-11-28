using System.Globalization;
using System.Text.Json.Nodes;
using DiscDiffractStudio.Engine;
using DiscDiffractStudio.Model;

namespace DiscDiffractStudio.Ui;

public static partial class StudioDialogs
{
    /// <summary>What the start window decided: a calibration to begin a new project with, or a project to open.
    /// Which: which calibration made in DiscImageStudio the numbers are, in words (for the status bar).</summary>
    public sealed record StartChoice(JsonObject? Calibration, string? OpenPath, string? Which = null);

    /// <summary>The start window: nothing can be done before a
    /// calibration made in DiscImageStudio is chosen (its .discproj), its six numbers looked at and confirmed; or an
    /// existing project (which carries its calibration) is opened. Null: the program is to close.</summary>
    public static async Task<StartChoice?> Start(IStudioHost host)
    {
        using var dlg = new StartDialog(host, change: false);
        var answer = await DialogServices.Show(dlg, host.Window);
        return answer == DialogResult.OK ? new StartChoice(dlg.Calibration, dlg.OpenPath, dlg.Which) : null;
    }

    /// <summary>DIS 标定…: another DiscImageStudio calibration for this project (its numbers are written into it; one
    /// undo step).</summary>
    public static void Calibration(IStudioHost host) => _ = ChangeCalibration(host);

    static async Task ChangeCalibration(IStudioHost host)
    {
        using var dlg = new StartDialog(host, change: true);
        if (await DialogServices.Show(dlg, host.Window) != DialogResult.OK || dlg.Calibration is not JsonObject cal) return;
        try
        {
            var r = await EngineCalls.Call(host, "set_calibration", new JsonObject { ["choice"] = cal.DeepClone() }) as JsonObject;
            if (r?["project"] is not JsonObject project) throw new EngineError("引擎没有交回改好的工程。");
            // the file's name and which calibration its numbers are (a file can hold another calibration's numbers)
            host.ApplyProject(project, dlg.Which is { Length: > 0 } which ? $"标定改成了 {dlg.FileName}：{which}。Ctrl+Z 撤销。"
                                                                          : $"标定改成了 {dlg.FileName}。Ctrl+Z 撤销。", host.Selected);
        }
        catch (EngineError e)
        {
            DialogServices.Ask(host.Window, "没有改成：" + e.Message, "DIS 标定", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }
}

/// <summary>The start window, and DIS 标定… (change: true): a DiscImageStudio project chosen, its calibration read by the
/// engine (read_discproj), its six numbers shown; "I completed the calibration" must be ticked before it is applied.</summary>
internal sealed class StartDialog : DialogForm
{
    static int CaptionWidth => Lang.English ? 250 : 220;          // "Quadratic track-pitch coefficient"
    const string DisHome = "https://github.com/JiaFeiMiao-K-Cat/DiscImageStudio";
    static string? lastFolder;

    readonly IStudioHost host;
    readonly bool change;
    readonly Label note;
    readonly TextBox[] fields;
    readonly CheckBox confirm;
    readonly PrimaryButton ok;
    readonly Button pick;
    bool busy;

    public JsonObject? Calibration { get; private set; }
    public string? OpenPath { get; private set; }
    public string FileName { get; private set; } = "";
    internal bool Stale { get; private set; }
    public string? Which { get; private set; }             // which DIS calibration the numbers are, in words

    public StartDialog(IStudioHost host, bool change) : base(change ? "DIS 标定" : MainForm.EnglishName, 700, 660)
    {
        this.host = host;
        this.change = change;
        var body = new DialogStack();
        body.Controls.Add(DialogLayout.Title(change ? "换一份 DiscImageStudio 的标定" : "先在 DiscImageStudio 里标定 DVD 的几何"));
        body.Controls.Add(DialogLayout.Plain("1. 用你要刻的同一种盘，在 DIS 里做完边界标定和精细标定。\n"
                                             + "2. 把最终参数用到一个 DVD 绘图工程上，按 Ctrl+S 保存。\n"
                                             + "3. 在下面导入这个工程，例如 MyDVDCalibration.discproj。", bottom: 8));
        var need = DialogLayout.Plain("需要的文件：DIS 标定文件（.discproj）\nDIS 默认文件夹：文档 → DiscImageStudio Projects", bottom: 8);
        need.Font = DialogLayout.HeadFont;
        body.Controls.Add(need);

        var links = new FlowLayoutPanel { AutoSize = true, WrapContents = true, Margin = new Padding(0, 0, 0, 8), BackColor = Theme.Card };
        var home = new LinkLabel { Text = "打开 DIS 主页和标定教程", AutoSize = true, Margin = new Padding(0, 2, 24, 2) };
        home.LinkClicked += (_, _) => { try { DialogServices.OpenInShell(DisHome); } catch (Exception) { } };
        links.Controls.Add(home);
        if (!change)
        {
            var open = new LinkLabel { Text = "打开已有工程…", AutoSize = true, Margin = new Padding(0, 2, 0, 2) };
            open.LinkClicked += (_, _) => OpenExisting();
            links.Controls.Add(open);
        }
        body.Controls.Add(links);

        pick = DialogLayout.Button("选择 DIS 标定文件…", () => DialogLayout.RunAsync(this, Pick));
        pick.Margin = new Padding(0, 2, 0, 6);
        body.Controls.Add(pick);
        note = DialogLayout.Muted("", bottom: 8);               // later: 正在读标定 / 已读入 / what went wrong
        body.Controls.Add(note);

        string[] captions = ["内径 / mm", "外径 / mm", "扇区数", "轨距一次系数", "轨距二次系数", "轨距三次系数"];
        fields = captions.Select(_ => new TextBox { ReadOnly = true, Width = 300, TabStop = false }).ToArray();
        // the calibration's numbers are read and kept, not shown (nothing to act on; the file's name is shown)
        for (int i = 0; i < captions.Length; i++)
        {
            var field = DialogLayout.Field(captions[i], fields[i], CaptionWidth);
            field.Visible = false;
            body.Controls.Add(field);
        }

        confirm = new CheckBox
        {
            Text = "我已用同一型号的盘在 DIS 里做完几何标定，并保存了这个工程", AutoSize = true, Enabled = false,
            Margin = new Padding(0, 10, 0, 4),
        };
        confirm.CheckedChanged += (_, _) => UpdateOk();
        body.Controls.Add(confirm);

        var exit = DialogLayout.Button(change ? "取消" : "退出", Close);
        exit.DialogResult = DialogResult.Cancel;
        ok = DialogLayout.Primary(change ? "应用标定" : "应用标定并开始设计");
        ok.Click += (_, _) => Apply();
        Frame(body, DialogLayout.ButtonBar([], [exit, ok]));
        CancelButton = exit;
        UpdateOk();
        CompleteLayout();
    }

    internal Button PickButton => pick;
    internal CheckBox Confirm => confirm;
    internal Button OkButton => ok;
    internal string NoteText => note.Text;
    internal Color NoteForeColor => note.ForeColor;
    internal Label NoteLabel => note;
    internal IReadOnlyList<TextBox> Fields => fields;

    void UpdateOk() => ok.Enabled = !busy && Calibration is not null && confirm.Checked;

    async Task Pick()
    {
        using var dlg = new OpenFileDialog { Title = "选择 DIS 标定文件", Filter = "DIS 标定文件 (*.discproj)|*.discproj", CheckFileExists = true };
        string docs = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "DiscImageStudio Projects");
        string? start = new[] { lastFolder, docs }.FirstOrDefault(d => d is not null && Directory.Exists(d));
        if (start is not null) dlg.InitialDirectory = start;
        if (DialogServices.Pick(dlg, this) != DialogResult.OK) return;
        lastFolder = Path.GetDirectoryName(dlg.FileName);
        await Read(dlg.FileName);
    }

    /// <summary>The calibration of a .discproj, read by the engine and shown; the confirmation is asked afresh.</summary>
    internal async Task Read(string path)
    {
        busy = true;
        Calibration = null;
        Stale = false;
        Which = null;
        confirm.Checked = false;
        confirm.Enabled = false;
        foreach (var f in fields) f.Text = "";
        note.ForeColor = Theme.Muted;
        note.Text = "正在读标定……";
        UpdateOk();
        try
        {
            var r = await EngineCalls.Call(host, "read_discproj", new JsonObject { ["path"] = path }) as JsonObject;
            if (IsDisposed) return;
            if (r?["calibration"] is not JsonObject cal) throw new EngineError("引擎没有交回标定。");
            Calibration = (JsonObject)cal.DeepClone();
            FileName = Reply.S(r["file"]) ?? Path.GetFileName(path);
            double D(string k) => Reply.D(cal[k]) ?? 0;
            fields[0].Text = Py.Repr(D("inner_mm"));
            fields[1].Text = Py.Repr(D("outer_mm"));
            fields[2].Text = ((long)D("total_sectors")).ToString("N0", CultureInfo.InvariantCulture);
            fields[3].Text = Py.Repr(D("pitch_linear"));
            fields[4].Text = Py.Repr(D("pitch_quadratic"));
            fields[5].Text = Py.Repr(D("pitch_cubic"));
            // which DiscImageStudio calibration the numbers are, red when DIS has a newer different one
            bool stale = Reply.B(r["stale"]);
            var said = new List<string> { $"已读入 {FileName}，修改于 {Reply.S(r["modified"])}。" };
            said.AddRange(Reply.Strings(r["notes"]));
            Which = Reply.Strings(r["notes"]).FirstOrDefault();
            said.Add(stale ? "要用最新的那次标定：在 DIS 里把它用到这个工程上，按 Ctrl+S 保存，再重新选这个文件。"
                           : "无误就勾选下面一项。");
            note.ForeColor = stale ? DialogLayout.Bad : Theme.SectionText;
            note.Text = string.Join("\n", said);
            Stale = stale;
            confirm.Enabled = true;
        }
        catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException)
        {
            if (IsDisposed) return;
            note.ForeColor = DialogLayout.Bad;
            note.Text = "这个文件读不出标定：" + e.Message;
        }
        finally
        {
            busy = false;
            if (!IsDisposed)
            {
                UpdateOk();
                FitContent();
            }
        }
    }

    void Apply()
    {
        if (!ok.Enabled) return;
        DialogResult = DialogResult.OK;
        Close();
    }

    void OpenExisting()
    {
        using var dlg = new OpenFileDialog { Filter = HoloDocument.OpenFilter, Title = "打开工程", CheckFileExists = true };
        if (DialogServices.Pick(dlg, this) != DialogResult.OK) return;
        OpenPath = dlg.FileName;
        Calibration = null;
        DialogResult = DialogResult.OK;
        Close();
    }
}
