using DiscDiffractStudio.Model;

namespace DiscDiffractStudio.Ui;

/// <summary>Before a feature that needs downloaded models (涂抹选人物: the cut-out models; 立体 from one photograph:
/// the depth model): installed, nothing is said; not installed, a window says which models, how large and where
/// they go, and installs them — downloaded from the release, or from a zip downloaded by hand. True when they are
/// there afterwards (the caller goes on); false when the window was closed without them.</summary>
public static class ModelGate
{
    /// <summary>The window last shown (for the tests).</summary>
    internal static ModelDialog? Shown { get; private set; }

    public static async Task<bool> Ensure(IWin32Window? owner, ModelFiles.ModelSet set)
    {
        if (ModelFiles.Ready(set)) return true;
        using var dlg = new ModelDialog(set);
        Shown = dlg;
        await DialogServices.Show(dlg, owner);
        return ModelFiles.Ready(set);
    }
}

/// <summary>需要下载模型: what is missing, 下载并安装 / 选择已下载的压缩包… / 取消, a bar while it works.</summary>
internal sealed class ModelDialog : DialogForm
{
    readonly ModelFiles.ModelSet set;
    readonly Label state;
    readonly ProgressLine bar;
    readonly Button pick, cancel;
    readonly PrimaryButton download;
    CancellationTokenSource? working;

    public ModelDialog(ModelFiles.ModelSet set) : base("需要下载模型", 640, 420)
    {
        this.set = set;
        var body = new DialogStack();
        body.Controls.Add(DialogLayout.Title($"{set.Purpose}要用{set.Title}"));
        double mb = set.Bytes / 1e6;
        body.Controls.Add(DialogLayout.Plain(
            $"这台电脑上还没有这些模型。它们不随程序发布，第一次用时下载一次，约 {mb:0} MB，装在：\n{ModelFiles.Folder}\n" +
            "装好后不用重启程序。有 NVIDIA 显卡并装了 CUDA 13 和 cuDNN 9 时模型在显卡上算，没有就用 CPU 算，慢一些。", bottom: 8));
        body.Controls.Add(DialogLayout.Muted(
            $"不能联网时：在别的电脑上从本程序的发布页下载 {set.Asset}，拷过来，点“选择已下载的压缩包…”。", bottom: 8));
        bar = new ProgressLine { Margin = new Padding(0, 6, 0, 6), Visible = false };
        body.Controls.Add(bar);
        state = DialogLayout.Plain("", bottom: 4);
        state.Visible = false;
        body.Controls.Add(state);

        download = DialogLayout.Primary("下载并安装");
        download.Click += (_, _) => DialogLayout.RunAsync(download, Download);
        pick = DialogLayout.AsyncButton("选择已下载的压缩包…", Pick);
        cancel = DialogLayout.Button("取消", Stop);
        Frame(body, DialogLayout.ButtonBar([pick], [cancel, download]));
        CancelButton = cancel;
        FormClosing += (_, e) =>
        {
            if (working is null) return;
            working.Cancel();                               // closed while it works: stopped, nothing half-installed stays
        };
        CompleteLayout();
    }

    internal Button DownloadButton => download;
    internal Button PickButton => pick;
    internal string StateText => state.Visible ? state.Text : "";
    internal bool Working => working is not null;

    void Say(string text, Color colour)
    {
        state.Text = text;
        state.ForeColor = colour;
        state.Visible = text.Length > 0;
        if (IsHandleCreated) FitContent();
    }

    void Stop()
    {
        if (working is not null) { working.Cancel(); return; }
        DialogResult = DialogResult.Cancel;
        Close();
    }

    async Task Download() => await Run("正在下载", stop => ModelFiles.Download(set, Progress("正在下载"), stop, Progress("正在检查并安装")));

    async Task Pick()
    {
        using var dlg = new OpenFileDialog { Title = "选择已下载的压缩包", Filter = "模型压缩包 (*.zip)|*.zip", CheckFileExists = true };
        if (DialogServices.Pick(dlg, this) != DialogResult.OK) return;
        string zip = dlg.FileName;
        if (ModelFiles.SetIn(zip) is { } other && other.Key != set.Key)
        {
            Say($"这个压缩包装的是{other.Title}，这里要的是 {set.Asset}。", DialogLayout.Bad);
            return;
        }
        await Run("正在检查并安装", stop => Task.Run(() => ModelFiles.Install(zip, set, Progress("正在检查并安装"), stop), stop));
    }

    IProgress<(long Done, long Total)> Progress(string what) => new Progress<(long Done, long Total)>(p =>
    {
        if (IsDisposed) return;
        bar.Value = p.Total > 0 ? (int)Math.Round(1000.0 * Math.Clamp((double)p.Done / p.Total, 0, 1)) : 0;
        state.Text = p.Total > 0 ? $"{what}：{p.Done / 1e6:0} / {p.Total / 1e6:0} MB" : $"{what}：{p.Done / 1e6:0} MB";
    });

    async Task Run(string what, Func<CancellationToken, Task> step)
    {
        if (working is not null) return;
        working = new CancellationTokenSource();
        download.Enabled = pick.Enabled = false;
        cancel.Text = "停止";
        bar.Value = 0;
        bar.Visible = true;
        Say($"{what}……", Theme.SectionText);
        try
        {
            await step(working.Token);
            if (IsDisposed) return;
            if (!ModelFiles.Ready(set)) throw new InvalidDataException("装完以后还是缺文件。");
            DialogResult = DialogResult.OK;
            Close();
        }
        catch (OperationCanceledException)
        {
            if (!IsDisposed) Say("停下了，什么都没装。", Theme.SectionText);
        }
        catch (Exception e) when (e is IOException or InvalidDataException or HttpRequestException or UnauthorizedAccessException)
        {
            if (!IsDisposed) Say("没有装好：" + e.Message, DialogLayout.Bad);
        }
        finally
        {
            working?.Dispose();
            working = null;
            if (!IsDisposed)
            {
                download.Enabled = pick.Enabled = true;
                cancel.Text = "取消";
                bar.Visible = false;
                FitContent();
            }
        }
    }
}
