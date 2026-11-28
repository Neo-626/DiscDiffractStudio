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
                    host.SetStatus($"正在后台生成 ISO：{Reply.S(st?["phase"])} {Py.Fixed(100 * (Reply.D(st?["progress"]) ?? 0), 0)}%");
                    return;
                }
                StopWatch();
                if (state == "done")
                {
                    // made from the project as it was when it started: said when it has been changed since
                    string line = ExportDoneLine(st!);
                    if (Reply.S(st!["iso"]) is string iso
                        && await EngineCalls.Call(host, "iso_status", new JsonObject { ["iso"] = iso }) is JsonObject made && !Reply.B(made["matches"]))
                        line += "它是按开始生成时的工程做的，之后的改动不在里面。";
                    host.SetStatus(line);
                }
                else if (state == "error") host.SetStatus("生成 ISO 出错：" + (Reply.S(st?["error"]) ?? "原因不明"));
            }
            catch (Exception e) when (e is EngineError or ObjectDisposedException or InvalidOperationException)
            {
                StopWatch();
                host.SetStatus("生成 ISO 的进度问不到了：" + e.Message);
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
    /// <summary>The calibration as the window shows it: where it is from, and the warning when there is a newer one; not
    /// its numbers (radii, sectors, pitch coefficients).</summary>
    internal static string CalibrationShown(IEnumerable<string> lines) =>
        string.Join("\n", lines.Where(l => !l.TrimStart().StartsWith("内径", StringComparison.Ordinal)
                                           && !l.TrimStart().StartsWith("轨距系数", StringComparison.Ordinal)));

    /// <summary>The line the status bar shows when an export is done (no fingerprint), with the objects
    /// written turn by turn after all for want of a graphics card.</summary>
    internal static string ExportDoneLine(JsonObject st) =>
        $"ISO 生成好了：{Path.GetFileName(Reply.S(st["iso"]) ?? Reply.S(st["out"]) ?? "")}。" + (SkippedLine(st) is { Length: > 0 } s ? s : "");

    /// <summary>无横纹写法 left out (no NVIDIA card on this computer): which objects.</summary>
    internal static string SkippedLine(JsonObject st)
    {
        var names = Reply.Strings(st["c_write_skipped"]).ToList();
        return names.Count == 0 ? "" : $"这台电脑用不了 NVIDIA 显卡：{string.Join("、", names)} 没用无横纹写法，按一圈写一帧写的，会有横纹。";
    }
}