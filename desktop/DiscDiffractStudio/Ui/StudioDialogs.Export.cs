using System.Text.Json.Nodes;
using DiscDiffractStudio.Engine;
using DiscDiffractStudio.Model;

namespace DiscDiffractStudio.Ui;

public static partial class StudioDialogs
{
    /// <summary>An export still running when its window was closed: the status bar says when it is done.</summary>
    static System.Windows.Forms.Timer? exportWatch;

    internal static void WatchExport(IStudioHost host)
    {
        if (exportWatch is not null) return;
        var t = new System.Windows.Forms.Timer { Interval = 1000 };
        bool asking = false;
        t.Tick += async (_, _) =>
        {
            if (asking) return;
            asking = true;
            try
            {
                var st = await EngineCalls.Call(host, "export_status") as JsonObject;
                string state = Reply.S(st?["state"]) ?? "idle";
                if (state == "running")
                {
                    host.SetStatus($"正在后台导出镜像：{Reply.S(st?["phase"])} {Py.Fixed(100 * (Reply.D(st?["progress"]) ?? 0), 0)}%（刻录窗口可以再打开看进度）");
                    return;
                }
                StopWatch();
                if (state == "done") host.SetStatus(ExportDoneLine(st!));
                else if (state == "error") host.SetStatus("导出出错：" + (Reply.S(st?["error"]) ?? "原因不明"));
            }
            catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException)
            {
                StopWatch();
                host.SetStatus("导出的进度问不到了：" + e.Message);
            }
            finally { asking = false; }
        };
        exportWatch = t;
        t.Start();
    }

    internal static void StopWatch()
    {
        exportWatch?.Stop();
        exportWatch?.Dispose();
        exportWatch = null;
    }
    /// <summary>The line the status bar shows when an export is done.</summary>
    internal static string ExportDoneLine(JsonObject st)
    {
        string sha = Reply.S(st["sha256"]) ?? "";
        var v = st["verdict"] as JsonObject;
        string check = v is null ? "" : Reply.B(v["ok"]) ? "，核对通过" : "，核对没有通过";
        return $"导出完成：{Path.GetFileName(Reply.S(st["iso"]) ?? Reply.S(st["out"]) ?? "")}，指纹 {(sha.Length > 16 ? sha[..16] + "…" : sha)}{check}。";
    }
}