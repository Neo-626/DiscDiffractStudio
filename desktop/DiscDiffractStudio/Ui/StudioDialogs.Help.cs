using System.Text;
using DiscDiffractStudio.Engine;

namespace DiscDiffractStudio.Ui;

public static partial class StudioDialogs
{
    public const string HelpFileName = "使用说明.html";
    public const string HelpFileNameEn = "UserGuide.html";

    /// <summary>帮助 → 使用说明: the help page in the default browser, in the window's language. A 使用说明.html /
    /// UserGuide.html next to the program is used when there is one (the packaged program); otherwise the page is
    /// written into %APPDATA%\DiscDiffractStudio and opened.</summary>
    public static void Help(IStudioHost host)
    {
        try
        {
            string path = HelpPath();
            DialogServices.OpenInShell(path);
            host.SetStatus("使用说明在浏览器里打开了。");
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or System.ComponentModel.Win32Exception or InvalidOperationException)
        {
            DialogServices.Ask(host.Window, "使用说明打不开：" + e.Message, "帮助", MessageBoxButtons.OK, MessageBoxIcon.Warning);
        }
    }

    /// <summary>Where the help page is (written there when it is not, or when it is older than this one).</summary>
    public static string HelpPath()
    {
        string name = Lang.English ? HelpFileNameEn : HelpFileName;
        string beside = Path.Combine(AppContext.BaseDirectory, name);
        if (File.Exists(beside)) return beside;
        string folder = EngineClient.SettingsFolder;
        Directory.CreateDirectory(folder);
        string path = Path.Combine(folder, name);
        WriteHelp(path);
        return path;
    }

    /// <summary>Write the help page to `path` (left as it is when it already says the same): UserGuide.html is the
    /// English page, any other name the Chinese one; a folder gets both (packaging: --write-help &lt;folder&gt;).</summary>
    public static void WriteHelp(string path)
    {
        if (Directory.Exists(path))
        {
            WriteHelp(Path.Combine(path, HelpFileName));
            WriteHelp(Path.Combine(path, HelpFileNameEn));
            return;
        }
        bool english = string.Equals(Path.GetFileName(path), HelpFileNameEn, StringComparison.OrdinalIgnoreCase);
        byte[] bytes = new UTF8Encoding(false).GetBytes((english ? HelpHtmlEn : HelpHtml).Replace("\r\n", "\n"));
        if (File.Exists(path) && File.ReadAllBytes(path).AsSpan().SequenceEqual(bytes)) return;
        string tmp = path + ".tmp";
        File.WriteAllBytes(tmp, bytes);
        File.Move(tmp, path, overwrite: true);
    }
    /// <summary>The help pages, made from the repository's README.zh-CN.md and README.md
    /// (data/guide_zh.html, data/guide_en.html).</summary>
    public static string HelpHtml => Guide("guide_zh.html");
    public static string HelpHtmlEn => Guide("guide_en.html");

    static string Guide(string name)
    {
        using var s = typeof(StudioDialogs).Assembly.GetManifestResourceStream(name)
                      ?? throw new InvalidOperationException("the program has no " + name + " in it");
        using var r = new StreamReader(s, new UTF8Encoding(false));
        return r.ReadToEnd();
    }
}
