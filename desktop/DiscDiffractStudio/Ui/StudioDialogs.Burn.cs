using System.Text.Json.Nodes;
using DiscDiffractStudio.Engine;

namespace DiscDiffractStudio.Ui;

/// <summary>What the burn window does to a drive, step by step (dvdgrating/burn.py Burner through the engine:
/// burn_status, burn_check, burn_start, burn_verify). Each returns the burner's state as the engine reports it.
/// Another one can be put in BurnServices.Backend (a stand-in that never touches a drive).</summary>
public interface IBurnBackend
{
    Task<JsonObject> Status();
    /// <summary>otherCalibration: this blank disc goes with the calibration the image was made with, though
    /// DiscImageStudio holds a newer one (without it such an image does not pass the check).</summary>
    Task<JsonObject> Check(string iso, bool otherCalibration = false);
    Task<JsonObject> Start(string iso, bool confirmed, string who);
    Task<JsonObject> Verify(string iso, string logDir);
}

/// <summary>What the burn window is built with.</summary>
public static class BurnServices
{
    /// <summary>The back end for a window: the engine's, or a stand-in.</summary>
    public static Func<IStudioHost, IBurnBackend> Backend { get; set; } = host => new EngineBurnBackend(host);

    /// <summary>How often the window asks how it is going while the drive is busy.</summary>
    public static int PollMs { get; set; } = 1000;

    /// <summary>A disc is being written now: the main window must not close (it says so and waits).</summary>
    public static bool Writing { get; internal set; }
}

/// <summary>The real back end: the engine's burn_* commands (server.Editor.burn_status / burn_check / burn_start /
/// burn_verify, which run scripts/burn_iso.ps1 and scripts/verify_disc.py).</summary>
public sealed class EngineBurnBackend(IStudioHost host) : IBurnBackend
{
    async Task<JsonObject> Ask(string cmd, JsonObject? more = null) =>
        await EngineCalls.Call(host, cmd, more) as JsonObject ?? throw new EngineError("引擎没有说出光驱的状态。");

    public Task<JsonObject> Status() => Ask("burn_status");
    public Task<JsonObject> Check(string iso, bool otherCalibration = false) =>
        Ask("burn_check", new JsonObject { ["iso"] = iso, ["other_calibration"] = otherCalibration });
    public Task<JsonObject> Start(string iso, bool confirmed, string who) =>
        Ask("burn_start", new JsonObject { ["iso"] = iso, ["confirmed"] = confirmed, ["who"] = who });
    public Task<JsonObject> Verify(string iso, string logDir) => Ask("burn_verify", new JsonObject { ["iso"] = iso, ["log_dir"] = logDir });
}
