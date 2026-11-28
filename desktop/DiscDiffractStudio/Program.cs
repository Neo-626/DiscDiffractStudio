using System.Runtime.InteropServices;
using DiscDiffractStudio.Model;

namespace DiscDiffractStudio;

internal static class Program
{
    /// <summary>DiscDiffractStudio.exe [project.ddstudio.json]   the window
    /// DiscDiffractStudio.exe --write-help &lt;folder&gt;          the user guide (使用说明.html, UserGuide.html) written there</summary>
    [STAThread]
    private static int Main(string[] args)
    {
        return Start(args);
    }

    static int Start(string[] args)
    {
        // an interactive program: the collector avoids long blocking collections (a slider makes many pictures)
        System.Runtime.GCSettings.LatencyMode = System.Runtime.GCLatencyMode.SustainedLowLatency;
        ApplicationConfiguration.Initialize();
        Application.SetUnhandledExceptionMode(UnhandledExceptionMode.CatchException);
        Application.ThreadException += (_, e) => Report(e.Exception);
        AppDomain.CurrentDomain.UnhandledException += (_, e) => MainForm.LogWindow("unhandled: " + e.ExceptionObject);
        TaskScheduler.UnobservedTaskException += (_, e) => { MainForm.LogWindow("task: " + e.Exception); e.SetObserved(); };
        _ = Task.Run(() =>
        {
            try { PictureFinish.WarmUp(); }
            catch (Exception e) { MainForm.LogWindow("warm-up: " + e); }
        });
        // the language: --lang en|zh, else the one chosen at the first start
        int li = Array.IndexOf(args, "--lang");
        string? lang = li >= 0 && li + 1 < args.Length ? args[li + 1] : null;
        args = li >= 0 ? args.Where((_, k) => k != li && k != li + 1).ToArray() : args;
        bool checks = args.Any(a => a.StartsWith("--", StringComparison.Ordinal));
        if (lang is null && !checks)
        {
            var settings = Ui.StudioSettings.Load();
            lang = settings.Language ?? Ui.LanguageDialog.Ask(settings);
        }
        Ui.Lang.Use(lang ?? "zh");
        int at = Array.IndexOf(args, "--write-help");                    // 使用说明.html / UserGuide.html next to the program
        if (at >= 0 && at + 1 < args.Length)
        {
            Ui.StudioDialogs.WriteHelp(Path.GetFullPath(args[at + 1]));
            return 0;
        }
        string? path =args.FirstOrDefault(a => !a.StartsWith("--", StringComparison.Ordinal) && !string.IsNullOrWhiteSpace(a));
        Application.Run(new MainForm(path));
        return 0;
    }

    /// <summary>Anything the window did not catch: written into window.log and said in the status bar, never the
    /// stock .NET error box (which would offer to quit and lose the work).</summary>
    static void Report(Exception e)
    {
        MainForm.LogWindow("thread: " + e);
        foreach (var f in Application.OpenForms.OfType<MainForm>().ToList())
        {
            try { f.Fault(e); } catch (Exception) { }
        }
    }
}

