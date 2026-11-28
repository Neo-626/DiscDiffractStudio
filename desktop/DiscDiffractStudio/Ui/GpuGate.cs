using System.Text.Json.Nodes;
using DiscDiffractStudio.Engine;

namespace DiscDiffractStudio.Ui;

/// <summary>Before something only an NVIDIA card can do is switched on (a 3D model placed or redrawn, 无横纹写法,
/// 管住纠错字节): the engine's gpu_check (dvdgrating/gpu.py check: is there a card, what CUDA its driver runs, how new
/// it is, the CUDA 13 toolkit). Usable: nothing is said. Not usable: a message box says what is missing, and the caller
/// does not go on. A "usable" answer is kept for the run (the engine looks once in any case). What does not need the
/// card (cutting out a figure, the depth of a photo, writing the image) never asks: it runs on the processors when
/// there is no card.</summary>
public static class GpuGate
{
    static JsonObject? usable;

    /// <summary>The engine's last answer, and how many times the box was shown (for the tests).</summary>
    internal static JsonObject? Last { get; private set; }
    internal static int Refused { get; private set; }
    /// <summary>The self-test: the engine answers as a computer with this problem would ("oldcard", "notoolkit", ...).</summary>
    internal static string? Pretend { get; set; }

    public static async Task<bool> Ensure(IWin32Window? owner, EngineClient engine, string what)
    {
        if (usable is not null && Pretend is null) return true;
        JsonObject r;
        var ask = new JsonObject();
        if (Pretend is not null) ask["pretend"] = Pretend;
        try { r = await engine.CallAsync("gpu_check", ask) as JsonObject ?? new JsonObject(); }
        catch (EngineError e) { r = new JsonObject { ["ok"] = false, ["why"] = e.Message }; }
        Last = r;
        if (Reply.B(r["ok"]))
        {
            if (Pretend is null) usable = r;
            return true;
        }
        Refused++;
        DialogServices.Ask(owner, $"{what}要在 NVIDIA 显卡上算，这台电脑现在用不了。\n\n{Reply.S(r["why"])}", "用不了 NVIDIA 显卡",
                           MessageBoxButtons.OK, MessageBoxIcon.Warning);
        return false;
    }

    /// <summary>Asks again next time (the tests: another engine).</summary>
    internal static void Forget()
    {
        usable = null;
        Last = null;
        Refused = 0;
        Pretend = null;
    }
}
