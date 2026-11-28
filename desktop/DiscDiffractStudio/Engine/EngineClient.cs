using System.Collections.Concurrent;
using System.Diagnostics;
using System.Text;
using System.Text.Json.Nodes;
using DiscDiffractStudio.Model;

namespace DiscDiffractStudio.Engine;

/// <summary>An answer of the engine that says it could not do what was asked (its words, plain Chinese).</summary>
public sealed class EngineError(string message) : Exception(message);

/// <summary>A background request that a newer one with the same key took the place of before it was answered: its
/// result would be out of date, so nobody waits for it any more.</summary>
public sealed class EngineSuperseded() : Exception("有更新的同类请求，这一个不用了。");

/// <summary>A whole answer: the result, the document revision it was worked out for (when the engine says), and
/// whether the engine itself says it is out of date ("stale": a newer request with the same key arrived while it ran).</summary>
public sealed record EngineAnswer(JsonNode? Result, long? Rev, bool Stale);

/// <summary>The Python engine (scripts/holo_engine.py, dvdgrating/engine.py) as a process in the background: one
/// JSON request per line on its input, one answer per line on its output, matched by id.
/// Requests are written by a thread of their own, never by the caller (a full pipe would freeze the window); every
/// request has a time limit; background requests carry a key, and a newer request with the same key takes the place
/// of an older one still waiting.</summary>
public sealed class EngineClient : IDisposable
{
    sealed class Pending(long id, string cmd, string? key, TaskCompletionSource<EngineAnswer> tcs, DateTime deadline, int generation)
    {
        public readonly long Id = id;
        public readonly string Cmd = cmd;
        public readonly string? Key = key;
        public readonly TaskCompletionSource<EngineAnswer> Tcs = tcs;
        public readonly DateTime Deadline = deadline;
        public readonly int Generation = generation;
    }

    sealed class Session(Process process, BlockingCollection<(long Id, string Line)> queue, int generation)
    {
        public readonly Process Process = process;
        public readonly BlockingCollection<(long Id, string Line)> Queue = queue;
        public readonly int Generation = generation;
    }

    readonly object gate = new();
    readonly ConcurrentDictionary<long, Pending> waiting = new();
    readonly Dictionary<string, long> latest = [];               // key -> the id of the newest request with it
    readonly Func<ProcessStartInfo>? startInfo;                  // another program in place of the engine
    readonly string? rootError;
    readonly System.Threading.Timer watchdog;
    Session? running;
    int generation;
    long nextId;
    bool disposed;

    public string Root { get; }
    public string Python => Path.Combine(Root, ".venv", "Scripts", "python.exe");

    /// <summary>The packaged engine this program runs (engine\DiscDiffractStudioEngine.exe next to it, scripts\build_engine.py), or
    /// null when it runs the engine's Python source in the project folder. HOLO_ENGINE=source asks for the source
    /// even when a packaged one is there; HOLO_ENGINE=&lt;path of an exe&gt; names another packaged engine.</summary>
    public string? Packaged { get; }

    public static string? FindPackaged()
    {
        string? wish = Environment.GetEnvironmentVariable("HOLO_ENGINE");
        if (string.Equals(wish, "source", StringComparison.OrdinalIgnoreCase)) return null;
        if (!string.IsNullOrWhiteSpace(wish) && File.Exists(wish)) return Path.GetFullPath(wish);
        string here = Path.Combine(AppContext.BaseDirectory, "engine", "DiscDiffractStudioEngine.exe");
        return File.Exists(here) ? here : null;
    }
    public static string SettingsFolder => Ui.StudioSettings.Folder;

    /// <summary>Where the engine's own output (stderr) is written; it may be pointed elsewhere.</summary>
    public static string LogPath { get; set; } = Path.Combine(SettingsFolder, "engine.log");

    /// <summary>Answer some commands here instead of in the engine (return null to let the engine answer).
    /// Called on a pool thread with the command and the request as sent.</summary>
    public Func<string, JsonObject, Task<JsonNode?>?>? Intercept { get; set; }

    /// <summary>An export or a burn is going on in the engine (as its last status said): the engine is then never
    /// stopped, whatever else is slow.</summary>
    public bool LongJob { get; private set; }

    public bool Exporting { get; private set; }
    public bool Burning { get; private set; }

    /// <summary>How many requests are out (the window says "引擎在算…" while foreground ones are).</summary>
    public int Outstanding => waiting.Count;

    /// <summary>Requests out that someone waits for (not the background ones, which carry a key).</summary>
    public int ForegroundOutstanding => waiting.Values.Count(p => p.Key is null);

    /// <summary>Raised (on a pool thread) when the number of foreground requests out changes.</summary>
    public event Action? BusyChanged;

    public EngineClient(string? root = null)
    {
        string? found = root ?? FindRoot();
        Root = found ?? AppContext.BaseDirectory;
        Packaged = root is null ? FindPackaged() : null;              // a root named by the caller: its source engine
        if (found is null && Packaged is null) rootError = "找不到后台引擎：程序旁边的 engine 文件夹不见了，改不了对象，也导不出镜像。";
        watchdog = new System.Threading.Timer(_ => CheckDeadlines(), null, 250, 250);
    }

    /// <summary>Run another program in place of the engine (it gets the same requests).</summary>
    public EngineClient(string root, Func<ProcessStartInfo> start) : this(root) => startInfo = start;

    /// <summary>The project's folder: going up from the program, the first that has dvdgrating\ and the Python of .venv.</summary>
    public static string? FindRoot(string? from = null)
    {
        var dir = new DirectoryInfo(from ?? AppContext.BaseDirectory);
        for (; dir is not null; dir = dir.Parent)
            if (Directory.Exists(Path.Combine(dir.FullName, "dvdgrating")) && File.Exists(Path.Combine(dir.FullName, ".venv", "Scripts", "python.exe")))
                return dir.FullName;
        return null;
    }

    public bool Running { get { lock (gate) return running is { } r && !HasExited(r.Process); } }

    static bool HasExited(Process p)
    {
        try { return p.HasExited; }
        catch (Exception) { return true; }
    }

    // ---- the process ------------------------------------------------------------------------------------------
    Session Start()
    {
        if (rootError is not null) throw new EngineError(rootError);
        bool packaged = startInfo is null && Packaged is not null;
        var psi = startInfo?.Invoke() ?? new ProcessStartInfo(packaged ? Packaged! : Python);
        psi.WorkingDirectory = string.IsNullOrEmpty(psi.WorkingDirectory) ? (packaged ? Path.GetDirectoryName(Packaged)! : Root) : psi.WorkingDirectory;
        psi.UseShellExecute = false;
        psi.CreateNoWindow = true;
        psi.RedirectStandardInput = psi.RedirectStandardOutput = psi.RedirectStandardError = true;
        psi.StandardInputEncoding = psi.StandardOutputEncoding = psi.StandardErrorEncoding = new UTF8Encoding(false);
        if (startInfo is null && !packaged)
            foreach (string a in new[] { "-u", "-B", Path.Combine("scripts", "holo_engine.py") }) psi.ArgumentList.Add(a);
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        psi.Environment["PYTHONUTF8"] = "1";
        psi.Environment["HOLO_LANG"] = Ui.Lang.Code;                     // the reports it writes, in the window's language
        psi.Environment["DDSTUDIO_MODELS"] = Model.ModelFiles.Folder;    // where the downloaded models are installed
        RotateLog();                                                   // before the start: a failure leaves nothing behind
        var p = new Process { StartInfo = psi, EnableRaisingEvents = true };
        try { p.Start(); }
        catch (Exception e) { throw new EngineError($"引擎起不来：{e.Message}"); }
        FullSpeed(p);
        p.ErrorDataReceived += (_, e) => { try { Log(e.Data); } catch { } };
        p.BeginErrorReadLine();
        var r = new Session(p, new BlockingCollection<(long, string)>(), ++generation);
        var writer = new Thread(() => Write(r)) { IsBackground = true, Name = "engine requests" };
        var reader = new Thread(() => ReadAnswers(r)) { IsBackground = true, Name = "engine answers" };
        writer.Start();
        reader.Start();
        return r;
    }

    [System.Runtime.InteropServices.StructLayout(System.Runtime.InteropServices.LayoutKind.Sequential)]
    struct PowerThrottlingState { public uint Version, ControlMask, StateMask; }

    [System.Runtime.InteropServices.DllImport("kernel32.dll")]
    static extern bool SetProcessInformation(IntPtr process, int infoClass, ref PowerThrottlingState info, uint size);

    /// <summary>The process is never slowed down by Windows' power throttling (EcoQoS: a process without a window of
    /// its own may be put on the slow cores at a low clock): the engine answers the window while someone works it.
    /// Only this process's own setting (SetProcessInformation, ProcessPowerThrottling); nothing of the system's.</summary>
    public static void FullSpeed(Process p)
    {
        try
        {
            var s = new PowerThrottlingState { Version = 1, ControlMask = 1, StateMask = 0 };   // EXECUTION_SPEED: off
            SetProcessInformation(p.Handle, 4, ref s, (uint)System.Runtime.InteropServices.Marshal.SizeOf<PowerThrottlingState>());
        }
        catch (Exception) { }                                          // an older Windows: it simply runs as it is
    }

    static void RotateLog()
    {
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(LogPath)!);
            var log = new FileInfo(LogPath);
            if (log.Exists && log.Length > 2 << 20) File.Move(LogPath, LogPath + ".old", overwrite: true);
        }
        catch (Exception) { }                                          // a log that cannot be kept short is no reason to stop
    }

    static readonly object logGate = new();

    /// <summary>A line into engine.log; never throws (a read-only or locked log must not stop the program).</summary>
    public static void Log(string? line)
    {
        if (line is null) return;
        try
        {
            lock (logGate) File.AppendAllText(LogPath, $"{DateTime.Now:yyyy-MM-dd HH:mm:ss} {line}\r\n", new UTF8Encoding(false));
        }
        catch (Exception) { }
    }

    /// <summary>The requests of one process, written in order on this thread (the caller never waits for the pipe).</summary>
    void Write(Session r)
    {
        StreamWriter input;
        try
        {
            input = r.Process.StandardInput;
            input.AutoFlush = true;
        }
        catch (Exception e)
        {
            Log("engine input: " + e.Message);
            return;
        }
        foreach (var (id, line) in r.Queue.GetConsumingEnumerable())
        {
            try { input.WriteLine(line); }
            catch (Exception e)
            {
                Log("writing a request: " + e.Message);
                Fail(id, new EngineError($"引擎收不到请求，这一步没做成：{e.Message}。再试一次会重新启动它。"));
                try { r.Process.Kill(true); } catch (Exception) { }
                break;
            }
        }
        try { input.Close(); } catch (Exception) { }
    }

    void ReadAnswers(Session r)
    {
        try
        {
            string? line;
            while ((line = r.Process.StandardOutput.ReadLine()) is not null)
            {
                JsonObject? answer;
                try { answer = PyJson.Parse(line) as JsonObject; }
                catch (Exception) { Log("not an answer: " + Short(line)); continue; }
                if (answer?["id"] is not JsonValue idv || !idv.TryGetValue(out long id)) { Log("answer without id: " + Short(line)); continue; }
                if (!waiting.TryRemove(id, out var p)) continue;
                Forget(p);
                if (answer["ok"] is JsonValue ok && ok.TryGetValue(out bool good) && good)
                {
                    var result = answer["result"];
                    answer.Remove("result");
                    Observe(p.Cmd, result);
                    long? rev = RevOf(answer) ?? RevOf(result as JsonObject);
                    bool stale = IsTrue(answer["stale"]) || (result is JsonObject ro && IsTrue(ro["stale"]));
                    p.Tcs.TrySetResult(new EngineAnswer(result, rev, stale));
                }
                else
                {
                    Refused(p.Cmd);
                    bool stale = IsTrue(answer["stale"]);
                    string text = answer["error"] is JsonValue ev && ev.TryGetValue(out string? s) ? s! : "引擎没说出了什么错。";
                    if (stale) p.Tcs.TrySetResult(new EngineAnswer(null, RevOf(answer), true));
                    else p.Tcs.TrySetException(new EngineError(text));
                }
                Changed();
            }
        }
        catch (Exception e) { Log("reading answers: " + e.Message); }
        r.Queue.CompleteAdding();
        // the engine stopped: everything still waiting for it ends with an error
        foreach (var p in waiting.Values.Where(p => p.Generation == r.Generation).ToList())
            Fail(p.Id, new EngineError("引擎退出了，这一步没做成。再试一次会重新启动它。"));
        try { r.Process.Dispose(); } catch (Exception) { }
    }

    static string Short(string s) => s.Length > 300 ? s[..300] + "…" : s;

    static bool IsTrue(JsonNode? n) => n is JsonValue v && v.TryGetValue(out bool b) && b;

    static long? RevOf(JsonObject? o)
    {
        if (o?["rev"] is JsonValue v)
        {
            if (v.TryGetValue(out long l)) return l;
            if (v.TryGetValue(out double d)) return (long)d;
        }
        return null;
    }

    /// <summary>Keeps track of an export or a burn going on in the engine, from what it reports.</summary>
    void Observe(string cmd, JsonNode? result)
    {
        if (!cmd.StartsWith("export_", StringComparison.Ordinal) && !cmd.StartsWith("burn_", StringComparison.Ordinal)) return;
        if (result is not JsonObject o || o["state"] is not JsonValue sv || !sv.TryGetValue(out string? state)) return;
        if (cmd.StartsWith("export_", StringComparison.Ordinal)) Exporting = state == "running";
        else Burning = state is "checking" or "burning" or "verifying";
        LongJob = Exporting || Burning;
    }

    /// <summary>An export or burn step the engine refused (a file already there, a check that failed) did not start:
    /// the flags set when it was sent go back, else the window would think it still runs and refuse to close.</summary>
    void Refused(string cmd)
    {
        if (cmd == "export_start") Exporting = false;
        else if (cmd is "burn_check" or "burn_start" or "burn_verify") Burning = false;
        else return;
        LongJob = Exporting || Burning;
    }

    void Fail(long id, Exception e)
    {
        if (!waiting.TryRemove(id, out var p)) return;
        Forget(p);
        p.Tcs.TrySetException(e);
        Changed();
    }

    void Forget(Pending p)
    {
        if (p.Key is null) return;
        lock (gate)
            if (latest.TryGetValue(p.Key, out long id) && id == p.Id) latest.Remove(p.Key);
    }

    void Changed()
    {
        try { BusyChanged?.Invoke(); } catch (Exception) { }
    }

    void CheckDeadlines()
    {
        var now = DateTime.UtcNow;
        foreach (var p in waiting.Values)
        {
            if (p.Deadline > now) continue;
            // (the command's own name, add_object and such, goes to the log only)
            MainForm.LogWindow($"engine: no answer to {p.Cmd} in time");
            Fail(p.Id, new EngineError("后台引擎太久没有回答，这一步没做成。"));
            // a foreground request the window waits on: the engine is stuck, so it is started afresh (never while it
            // exports or burns: that work lives in it)
            if (p.Key is null && !LongJob)
            {
                Session? r;
                lock (gate) r = running;
                if (r is not null && r.Generation == p.Generation)
                {
                    Log($"no answer to {p.Cmd} in time: the engine is stopped and will be started again");
                    try { r.Process.Kill(true); } catch (Exception) { }
                }
            }
        }
    }

    // ---- requests ---------------------------------------------------------------------------------------------
    static TimeSpan DefaultLimit(string cmd) => cmd switch
    {
        "ping" or "ring" or "arrow_for" or "frames" or "calibration" => TimeSpan.FromSeconds(60),
        _ => TimeSpan.FromMinutes(5),
    };

    /// <summary>Send a request ({"id", "cmd", ...args}) and wait for its result, from any thread. The request is
    /// made into a line here, at once (so later changes to the project do not reach it), and written by the
    /// engine's own thread.</summary>
    public async Task<JsonNode?> CallAsync(string cmd, JsonObject? args = null, TimeSpan? timeout = null)
    {
        var a = await Send(cmd, args, null, timeout).ConfigureAwait(false);
        return a.Result;
    }

    /// <summary>A background request: a newer one with the same key takes the place of this one while it waits
    /// (this one then ends with EngineSuperseded); the answer says its revision and whether the engine found it
    /// out of date.</summary>
    public Task<EngineAnswer> AskAsync(string cmd, JsonObject? args, string key, TimeSpan? timeout = null) => Send(cmd, args, key, timeout);

    Task<EngineAnswer> Send(string cmd, JsonObject? args, string? key, TimeSpan? timeout)
    {
        var tcs = new TaskCompletionSource<EngineAnswer>(TaskCreationOptions.RunContinuationsAsynchronously);
        long id;
        string line;
        lock (gate)
        {
            if (disposed) throw new ObjectDisposedException(nameof(EngineClient));
            id = ++nextId;
            line = Line(id, cmd, key, args);
        }
        if (cmd is "export_start" or "burn_start" or "burn_verify" or "burn_check")
        {
            LongJob = true;
            if (cmd == "export_start") Exporting = true; else Burning = true;
        }
        var deadline = DateTime.UtcNow + (timeout ?? DefaultLimit(cmd));
        var hook = Intercept;
        if (hook is not null)
        {
            JsonObject req;
            try { req = (JsonObject)PyJson.Parse(line)!; }
            catch (Exception e) { return Task.FromException<EngineAnswer>(e); }
            var faked = hook(cmd, req);
            if (faked is not null)
            {
                var p = new Pending(id, cmd, key, tcs, deadline, -1);
                Supersede(p);
                waiting[id] = p;
                Changed();
                _ = faked.ContinueWith(t =>
                {
                    if (!waiting.TryRemove(id, out var q)) return;
                    Forget(q);
                    if (t.IsCompletedSuccessfully)
                    {
                        var res = t.Result;
                        long? rev = RevOf(res as JsonObject) ?? RevOf(req);
                        bool stale = res is JsonObject ro && IsTrue(ro["stale"]);
                        Observe(cmd, res);
                        q.Tcs.TrySetResult(new EngineAnswer(res, rev, stale));
                    }
                    else
                    {
                        Refused(cmd);
                        q.Tcs.TrySetException(t.Exception?.InnerException is EngineError ee ? ee : new EngineError(t.Exception?.InnerException?.Message ?? "假引擎出错。"));
                    }
                    Changed();
                }, TaskScheduler.Default);
                return tcs.Task;
            }
        }
        Session r;
        lock (gate)
        {
            try
            {
                if (running is null || HasExited(running.Process) || running.Queue.IsAddingCompleted) running = Start();
            }
            catch (EngineError e) { return Task.FromException<EngineAnswer>(e); }
            r = running;
            var p = new Pending(id, cmd, key, tcs, deadline, r.Generation);
            Supersede(p);
            waiting[id] = p;
            try { r.Queue.Add((id, line)); }
            catch (InvalidOperationException)
            {
                waiting.TryRemove(id, out _);
                Forget(p);
                return Task.FromException<EngineAnswer>(new EngineError("引擎刚退出，这一步没做成。再试一次会重新启动它。"));
            }
        }
        Changed();
        return tcs.Task;
    }

    /// <summary>A request with a key replaces the older one with the same key that is still waiting.</summary>
    void Supersede(Pending p)
    {
        if (p.Key is null) return;
        long old;
        lock (gate)
        {
            latest.TryGetValue(p.Key, out old);
            latest[p.Key] = p.Id;
        }
        if (old != 0 && waiting.TryRemove(old, out var q)) q.Tcs.TrySetException(new EngineSuperseded());
    }

    /// <summary>The request as one line of JSON (the arguments written as they are, nothing copied).</summary>
    static string Line(long id, string cmd, string? key, JsonObject? args)
    {
        var sb = new StringBuilder(1024);
        sb.Append("{\"id\": ").Append(id).Append(", \"cmd\": ").Append(PyJson.Dumps(JsonValue.Create(cmd), null));
        if (key is not null) sb.Append(", \"key\": ").Append(PyJson.Dumps(JsonValue.Create(key), null));
        if (args is not null)
            foreach (var (k, v) in args)
            {
                if (k is "id" or "cmd" || (k == "key" && key is not null)) continue;
                sb.Append(", ").Append(PyJson.Dumps(JsonValue.Create(k), null)).Append(": ").Append(PyJson.Dumps(v, null));
            }
        return sb.Append('}').ToString();
    }

    /// <summary>Call and wait (for a caller without a window).</summary>
    public JsonNode? Call(string cmd, JsonObject? args = null) => CallAsync(cmd, args).GetAwaiter().GetResult();

    /// <summary>{project, path, rev} of a document (the project copied), and more arguments.</summary>
    public static JsonObject ProjectArgs(HoloDocument doc, JsonObject? more = null)
    {
        var args = new JsonObject { ["project"] = doc.Data.DeepClone(), ["path"] = doc.Path, ["rev"] = doc.Revision };
        if (more is not null)
            foreach (var (k, v) in more) args[k] = v?.DeepClone();
        return args;
    }

    /// <summary>{calibration} and the path: all that "ring" reads, so that the request stays small.</summary>
    public static JsonObject RingArgs(HoloDocument doc) => new()
    {
        ["project"] = new JsonObject { ["version"] = 1, ["calibration"] = doc.Data["calibration"]?.DeepClone(), ["objects"] = new JsonArray() },
        ["path"] = doc.Path, ["rev"] = doc.Revision,
    };

    public void Dispose()
    {
        Session? r;
        lock (gate)
        {
            if (disposed) return;
            disposed = true;
            r = running;
            running = null;
        }
        watchdog.Dispose();
        foreach (var id in waiting.Keys.ToList()) Fail(id, new EngineError("程序在关，这一步没做。"));
        if (r is null) return;
        try { r.Queue.CompleteAdding(); } catch (Exception) { }
        try
        {
            if (!r.Process.WaitForExit(3000) && !LongJob) r.Process.Kill(true);
        }
        catch (Exception) { }
    }
}
