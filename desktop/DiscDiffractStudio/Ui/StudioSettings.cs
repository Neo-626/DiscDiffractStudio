using System.Globalization;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace DiscDiffractStudio.Ui;

/// <summary>The settings kept between runs: %APPDATA%\DiscDiffractStudio\settings.json (recent projects, the window and the
/// widths of its columns, the picture direction last chosen for each material).</summary>
public sealed class StudioSettings
{
    /// <summary>Nothing is written (when the window is driven from code).</summary>
    public static bool ReadOnly;

    public List<string> Recent { get; set; } = [];
    public Dictionary<string, int> LastTurn { get; set; } = [];
    public int LeftWidth { get; set; } = 290;
    public int RightWidth { get; set; } = 360;
    public int PreviewHeight { get; set; } = 300;
    public int ShelfHeight { get; set; } = 300;
    /// <summary>The window's place and size in pixels (x, y, w, h) when it was last closed, not maximised.</summary>
    public int[]? Bounds { get; set; }
    public bool Maximized { get; set; }
    public string? LastFolder { get; set; }
    /// <summary>人物浮动 has been placed here before: its models are opened as soon as a single picture is about to be placed.</summary>
    public bool UsedFloat { get; set; }
    /// <summary>"en" or "zh", chosen at the first start (null: not chosen yet).</summary>
    public string? Language { get; set; }

    /// <summary>%APPDATA%\DiscDiffractStudio.</summary>
    public static string Folder => Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.ApplicationData), "DiscDiffractStudio");
    public static string FilePath => Path.Combine(Folder, "settings.json");

    public static StudioSettings Load()
    {
        try
        {
            if (File.Exists(FilePath))
                return JsonSerializer.Deserialize<StudioSettings>(File.ReadAllText(FilePath)) ?? new StudioSettings();
        }
        catch (Exception) { }                                        // a damaged file: start afresh
        return new StudioSettings();
    }

    public void Remember(string path)
    {
        Recent.RemoveAll(p => string.Equals(p, path, StringComparison.OrdinalIgnoreCase));
        Recent.Insert(0, path);
        if (Recent.Count > 8) Recent.RemoveRange(8, Recent.Count - 8);
        Save();
    }

    public void Forget(string path)
    {
        if (Recent.RemoveAll(p => string.Equals(p, path, StringComparison.OrdinalIgnoreCase)) > 0) Save();
    }

    public void Save()
    {
        if (ReadOnly) return;
        try
        {
            Directory.CreateDirectory(Folder);
            string tmp = FilePath + ".tmp";
            File.WriteAllText(tmp, JsonSerializer.Serialize(this, new JsonSerializerOptions { WriteIndented = true }), new UTF8Encoding(false));
            File.Move(tmp, FilePath, overwrite: true);
        }
        catch (Exception) { }
        if (LastTurn.Count > 400)
            foreach (var k in LastTurn.Keys.Take(LastTurn.Count - 400).ToList()) LastTurn.Remove(k);
    }

    /// <summary>The key a material is remembered by (LastTurn): its file(s) by full path, size and time, so that the same
    /// recording found again gets the same key and another file with the same name does not (as importer.PROBE_CACHE).
    /// `source`: a path string, or a JSON array of paths (a sequence).</summary>
    public static string SourceKey(JsonNode? source)
    {
        static string One(string p)
        {
            string full;
            try { full = Path.GetFullPath(p); } catch (Exception) { full = p; }
            long size = 0, time = 0;
            try
            {
                var fi = new FileInfo(full);
                if (fi.Exists) { size = fi.Length; time = fi.LastWriteTimeUtc.Ticks; }
                else if (Directory.Exists(full)) time = Directory.GetLastWriteTimeUtc(full).Ticks;
            }
            catch (Exception) { }
            return string.Join("|", full.ToLowerInvariant(), size.ToString(CultureInfo.InvariantCulture), time.ToString(CultureInfo.InvariantCulture));
        }
        return source switch
        {
            JsonArray a when a.Count > 0 => $"seq:{a.Count}:" + One((string)a[0]!) + ">" + One((string)a[^1]!),
            JsonValue v when v.TryGetValue(out string? s) && s is not null => One(s),
            _ => "",
        };
    }
}
