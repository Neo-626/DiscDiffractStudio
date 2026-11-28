using System.IO.Compression;
using System.Security.Cryptography;

namespace DiscDiffractStudio.Model;

/// <summary>The model files that are not shipped with the program but downloaded when a feature first needs them:
/// the cut-out models (涂抹选人物, 人物浮动) and the depth model (立体 from one photograph). They are installed in the
/// folder <see cref="Folder"/> (the program's own models folder; %AppData% when that cannot be written),
/// which the engine is told at its start (DDSTUDIO_MODELS). Each file is checked by size and SHA-256 when installed;
/// afterwards only its size is looked at.</summary>
public static class ModelFiles
{
    public sealed record FileSpec(string Name, long Size, string Sha256);

    /// <summary>One download: its files (in Folder\Sub), the release asset that holds them, and what needs it.</summary>
    public sealed record ModelSet(string Key, string Sub, string Title, string Purpose, string Asset, FileSpec[] Files)
    {
        public long Bytes => Files.Sum(f => f.Size);
    }

    public const string ReleaseBase = "https://github.com/Neo-626/DiscDiffractStudio/releases/download/v1.0.0/";

    public static readonly ModelSet Cutout = new("cutout", "cutout", "抠图模型（SAM 2.1 large、InSPyReNet）", "涂抹选人物",
        "DiscDiffractStudio-models-cutout-v1.0.0.zip",
        [
            new("sam2.1_large_encoder.onnx", 852_861_733, "53B6F2B7EC33246049548F50F6CAAB818BD9C982F78C5CA702B9A84AF3CD94A3"),
            new("sam2.1_large_decoder.onnx", 16_607_384, "DC0C1628C2B89BE088371D415772977F4DC39B6279F9DD0354352C4784D2749D"),
            new("inspyrenet_base.onnx", 395_187_966, "1F320881515BA62E0033A6A9B0F3A3AEC1FD8987C43C1D88BA6A4B95D89D7438"),
        ]);

    public static readonly ModelSet Depth = new("depth", "depth_anything_v2_small", "深度估计模型（Depth Anything V2 Small）", "一张照片做立体",
        "DiscDiffractStudio-models-depth-v1.0.0.zip",
        [new("model.onnx", 99_060_839, "AFB6A5C28F3B6BF1618C6E43F02073EF9DFDC70E937502D51603E57B0A1DF10C")]);

    static string? folder;
    /// <summary>The tests: another place for the downloads than the release (a server of their own).</summary>
    internal static string DownloadBase { get; set; } = ReleaseBase;

    /// <summary>Where the models are (or go): DDSTUDIO_MODELS when the program was started with it; else the program's
    /// own models folder, or %AppData%\DiscDiffractStudio\models when the program's folder cannot be written
    /// (or already holds them there).</summary>
    public static string Folder => folder ??= Choose();

    /// <summary>The tests: models in a folder of their own.</summary>
    internal static void UseFolder(string? path) => folder = path;

    static string Choose()
    {
        if (Environment.GetEnvironmentVariable("DDSTUDIO_MODELS") is { Length: > 0 } given) return given;
        string exeDir = Path.GetDirectoryName(Environment.ProcessPath) ?? AppContext.BaseDirectory;
        string beside = Path.Combine(exeDir, "models");
        string local = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "DiscDiffractStudio", "models");
        foreach (string place in new[] { beside, local })
            if (Missing(Cutout, place).Count == 0 || Missing(Depth, place).Count == 0) return place;
        return Writable(exeDir) ? beside : local;
    }

    static bool Writable(string dir)
    {
        try
        {
            string probe = Path.Combine(dir, $".write-test-{Environment.ProcessId}");
            File.WriteAllText(probe, "");
            File.Delete(probe);
            return true;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException) { return false; }
    }

    /// <summary>The files of a set that are not there (or not of their size).</summary>
    public static IReadOnlyList<FileSpec> Missing(ModelSet set, string? at = null)
    {
        string dir = Path.Combine(at ?? Folder, set.Sub);
        return set.Files.Where(f =>
        {
            var info = new FileInfo(Path.Combine(dir, f.Name));
            return !info.Exists || info.Length != f.Size;
        }).ToList();
    }

    /// <summary>The set is there where the engine looks for it: the models folder; a package that carries the models in
    /// its engine; a development folder's tools\downloads (the engine's own order, dvdgrating/cutout.py, depth3d.py).</summary>
    public static bool Ready(ModelSet set)
    {
        if (Missing(set).Count == 0) return true;
        string exeDir = Path.GetDirectoryName(Environment.ProcessPath) ?? AppContext.BaseDirectory;
        if (Missing(set, Path.Combine(exeDir, "engine", "_internal", "models")).Count == 0) return true;
        // (a packaged engine does not look in the development folder, even when the package lies inside it)
        if (Engine.EngineClient.FindPackaged() is null && Engine.EngineClient.FindRoot() is string root)
        {
            string dev = Path.Combine(root, "tools", "downloads");
            string sub = set.Key == "cutout" ? "cutout_onnx" : set.Sub;
            if (set.Files.All(f => new FileInfo(Path.Combine(dev, sub, f.Name)) is { Exists: true } i && i.Length == f.Size)) return true;
        }
        return false;
    }

    /// <summary>Downloads the set's release asset into the models folder (not the system's temp folder: it is large),
    /// then installs it. progress: (bytes done, bytes in all; 0 when not known).</summary>
    public static async Task Download(ModelSet set, IProgress<(long Done, long Total)>? progress, CancellationToken stop,
                                      IProgress<(long Done, long Total)>? installing = null)
    {
        Directory.CreateDirectory(Folder);
        string zip = Path.Combine(Folder, set.Asset + ".download");
        try
        {
            await Fetch(set, zip, progress, stop);
            await Task.Run(() => Install(zip, set, installing, stop), stop);
        }
        finally { try { File.Delete(zip); } catch (IOException) { } }   // stopped, failed or installed: the zip goes
    }

    static async Task Fetch(ModelSet set, string zip, IProgress<(long Done, long Total)>? progress, CancellationToken stop)
    {
        using (var http = new HttpClient { Timeout = Timeout.InfiniteTimeSpan })
        {
            http.DefaultRequestHeaders.UserAgent.ParseAdd("DiscDiffractStudio");
            using var answer = await http.GetAsync(DownloadBase + set.Asset, HttpCompletionOption.ResponseHeadersRead, stop);
            if (!answer.IsSuccessStatusCode)
                throw new IOException($"下载没有成功（服务器回答 {(int)answer.StatusCode}）。可以在浏览器里下载 {set.Asset}，再用“选择已下载的压缩包…”。");
            long total = answer.Content.Headers.ContentLength ?? 0;
            await using var from = await answer.Content.ReadAsStreamAsync(stop);
            await using var to = new FileStream(zip, FileMode.Create, FileAccess.Write, FileShare.None, 1 << 20, useAsync: true);
            var buffer = new byte[1 << 20];
            long done = 0;
            int n;
            while ((n = await from.ReadAsync(buffer, stop)) > 0)
            {
                await to.WriteAsync(buffer.AsMemory(0, n), stop);
                done += n;
                progress?.Report((done, total));
            }
        }
    }

    /// <summary>Installs a set from a zip (the release asset, downloaded here or by hand): its files are found by name
    /// anywhere in the zip, written next to their place, checked by size and SHA-256, and only then put in place; the
    /// license texts in it go to the models folder's licenses. A zip without them, or with other contents, changes
    /// nothing.</summary>
    public static void Install(string zip, ModelSet set, IProgress<(long Done, long Total)>? progress, CancellationToken stop)
    {
        using var archive = ZipFile.OpenRead(zip);
        var entries = set.Files.Select(f => (Spec: f, Entry: archive.Entries.FirstOrDefault(e => e.Name.Equals(f.Name, StringComparison.OrdinalIgnoreCase)
                                                                                            && e.FullName.Replace('\\', '/').Contains(set.Sub + "/", StringComparison.OrdinalIgnoreCase))))
                               .ToList();
        var absent = entries.Where(e => e.Entry is null).Select(e => e.Spec.Name).ToList();
        if (absent.Count > 0)
            throw new InvalidDataException($"这个压缩包里没有{set.Title}的 {string.Join("、", absent)}：要的是 {set.Asset}。");
        string dir = Path.Combine(Folder, set.Sub);
        Directory.CreateDirectory(dir);
        long total = set.Bytes, done = 0;
        var written = new List<(string Part, string Final)>();
        string? current = null;                            // the file being written (deleted when it fails)
        try
        {
            foreach (var (spec, entry) in entries)
            {
                string final = Path.Combine(dir, spec.Name), part = final + ".part";
                current = part;
                using (var from = entry!.Open())
                using (var to = new FileStream(part, FileMode.Create, FileAccess.Write, FileShare.None, 1 << 20))
                using (var sha = IncrementalHash.CreateHash(HashAlgorithmName.SHA256))
                {
                    var buffer = new byte[1 << 20];
                    long size = 0;
                    int n;
                    while ((n = from.Read(buffer, 0, buffer.Length)) > 0)
                    {
                        stop.ThrowIfCancellationRequested();
                        to.Write(buffer, 0, n);
                        sha.AppendData(buffer, 0, n);
                        size += n;
                        progress?.Report((done + size, total));
                    }
                    string got = Convert.ToHexString(sha.GetHashAndReset());
                    if (size != spec.Size || !got.Equals(spec.Sha256, StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException($"压缩包里的 {spec.Name} 和发布的不一样（可能没下载完整）：重新下载一次。");
                }
                written.Add((part, final));
                current = null;
                done += spec.Size;
            }
            foreach (var (part, final) in written) File.Move(part, final, overwrite: true);
            written.Clear();
            foreach (var e in archive.Entries.Where(e => e.Name.Length > 0 && e.FullName.Replace('\\', '/').Contains("licenses/", StringComparison.OrdinalIgnoreCase)))
            {
                string licenses = Path.Combine(Folder, "licenses");
                Directory.CreateDirectory(licenses);
                e.ExtractToFile(Path.Combine(licenses, e.Name), overwrite: true);
            }
        }
        finally
        {
            foreach (var (part, _) in written) try { File.Delete(part); } catch (IOException) { }
            if (current is not null) try { File.Delete(current); } catch (IOException) { }
        }
    }

    /// <summary>Which set a zip holds (by its files' names), or null.</summary>
    public static ModelSet? SetIn(string zip)
    {
        try
        {
            using var archive = ZipFile.OpenRead(zip);
            foreach (var set in new[] { Cutout, Depth })
                if (set.Files.All(f => archive.Entries.Any(e => e.Name.Equals(f.Name, StringComparison.OrdinalIgnoreCase)
                                                             && e.FullName.Replace('\\', '/').Contains(set.Sub + "/", StringComparison.OrdinalIgnoreCase))))
                    return set;
        }
        catch (Exception e) when (e is IOException or InvalidDataException or UnauthorizedAccessException) { }
        return null;
    }
}
