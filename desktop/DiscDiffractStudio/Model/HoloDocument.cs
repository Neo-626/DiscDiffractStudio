using System.Globalization;
using System.Numerics;
using System.Text;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace DiscDiffractStudio.Model;

/// <summary>A project file that cannot be opened (what project.load refuses), said in plain words.</summary>
public sealed class ProjectFileError(string message) : Exception(message);

/// <summary>What the window shows of one object: worked out once per change of the project.</summary>
public sealed record ObjectInfo(int Index, string Name, string? Preset, Frame? Frame, string? FirstPath, int? FirstFrame,
                                string? FirstSpecText, double[]? Crop, bool Colour, double Brightness, bool Chart, string Effect, string Where)
{
    /// <summary>The project's adjustments (Project.resolved's "adjust_all") and the object's own, as in the file.</summary>
    public JsonNode? AdjustAll { get; init; }
    public JsonNode? OwnAdjust { get; init; }
    /// <summary>The object was put on the disc from a material (it has "source"): its effect, frames and picture
    /// direction can be changed, which takes the frames again.</summary>
    public bool HasSource { get; init; }
    /// <summary>How many pictures its views are made from (the frames list; 2 for stereo and flip, 1 for single).</summary>
    public int Pictures { get; init; }
    /// <summary>"cells" unless the file says otherwise (only cells objects take picture adjustments).</summary>
    public string Sampling { get; init; } = "cells";
}

/// <summary>The project as the window holds it: the JSON of the .ddstudio.json file (fields it does not know are kept as
/// they are), its path, undo and redo (dvdgrating/project.py and studio/model.py, Document).</summary>
public sealed class HoloDocument
{
    /// <summary>Project files: *.ddstudio.json; *.holo.json (the older name) are opened too, 另存为 writes the new one.</summary>
    public const string Extension = ".ddstudio.json";
    public const string OldExtension = ".holo.json";
    public static bool IsProjectFile(string path) =>
        path.EndsWith(Extension, StringComparison.OrdinalIgnoreCase) || path.EndsWith(OldExtension, StringComparison.OrdinalIgnoreCase);
    /// <summary>The file dialogs' filter for opening: both kinds.</summary>
    public const string OpenFilter = "工程文件 (*.ddstudio.json)|*.ddstudio.json;*.holo.json|所有文件|*.*";   // (the old name opens, unnamed)
    public const int UndoDepth = 100;
    static readonly string[] ImageKeys = ["left", "right", "a", "b", "image", "depth"];
    // "figure_layer" (人物浮动 with the figure in colour): the picture, the figure's cut-out, what the disc is drawn with
    static readonly string[] FigureKeys = ["image", "alpha", "shown"];

    public JsonObject Data { get; private set; }
    public string? Path { get; private set; }
    public bool Dirty { get; private set; }
    public int Revision { get; private set; }
    /// <summary>Goes up whenever objects may have changed places in the list (deleted, added, moved, undone): what
    /// was worked out for "object k" before such a change may now be about another object.</summary>
    public int Structure { get; private set; }
    // each snapshot with the folder its relative paths were written for (another folder after 另存为)
    readonly List<(string Base, string Json)> undo = [], redo = [];
    ObjectInfo[]? infos;

    HoloDocument(JsonObject data, string? path)
    {
        Data = data;
        Path = path is null ? null : System.IO.Path.GetFullPath(path);
    }

    /// <summary>The folder the paths in the project are relative to (Project.base).</summary>
    public string Base => Path is null ? Environment.CurrentDirectory : System.IO.Path.GetDirectoryName(Path)!;

    /// <summary>The file has been read from or written to (a new project only has the path it is planned to get).</summary>
    public bool OnDisk { get; private set; }

    public string Title => Path is null ? "未命名" : DisplayName(Path);

    public static string DisplayName(string path)
    {
        string name = System.IO.Path.GetFileName(path);
        foreach (string ext in new[] { Extension, OldExtension })
            if (name.EndsWith(ext, StringComparison.OrdinalIgnoreCase)) return name[..^ext.Length];
        return name;
    }

    /// <summary>A new, empty project; `plannedPath` is where it goes when first saved (its pictures are written next
    /// to it before that); `calibration`: the numbers read from a DiscImageStudio project (the start window), written
    /// into it (without: "auto").</summary>
    public static HoloDocument CreateNew(string? plannedPath = null, JsonNode? calibration = null) =>
        new(new JsonObject
        {
            ["version"] = 1, ["calibration"] = calibration?.DeepClone() ?? "auto", ["objects"] = new JsonArray(),
            // a new project uses the reversed turning direction; projects without "viewing" keep the original one
            ["viewing"] = new JsonObject { ["reverse_turn"] = true },
        }, plannedPath);

    /// <summary>project.load: UTF-8 (a BOM is fine), an object with a list "objects", version 1. Every reason it cannot
    /// be opened is a ProjectFileError in plain Chinese.</summary>
    public static HoloDocument Load(string path)
    {
        byte[] bytes;
        try { bytes = File.ReadAllBytes(path); }
        catch (Exception e) when (e is FileNotFoundException or DirectoryNotFoundException)
        {
            throw new ProjectFileError($"找不到 {path}：文件已经不在了，可能被移走或删掉了。");
        }
        catch (UnauthorizedAccessException) { throw new ProjectFileError($"没有权限读 {path}。"); }
        catch (Exception e) when (e is IOException or ArgumentException or NotSupportedException)
        {
            throw new ProjectFileError($"打不开 {path}：{e.Message}");
        }
        string text;
        try { text = new UTF8Encoding(false, true).GetString(bytes); }
        catch (DecoderFallbackException) { throw new ProjectFileError($"{path} 不是 UTF-8 文字，不是工程文件。"); }
        JsonNode? node;
        try { node = PyJson.Parse(text); }
        catch (Exception e) when (e is System.Text.Json.JsonException or ArgumentException or InvalidOperationException)
        {
            throw new ProjectFileError($"{path} 不是完整的 JSON，打不开：{e.Message}");
        }
        if (node is not JsonObject data || (data.ContainsKey("objects") && data["objects"] is not JsonArray))
            throw new ProjectFileError($"{path} 不是工程文件：里面要有一个对象列表 objects。");
        if (data.ContainsKey("version") && !(Js.Py(data["version"]) is BigInteger v && v == 1 || Js.Py(data["version"]) is double d && d == 1
                                             || Js.Py(data["version"]) is bool b && b))
            throw new ProjectFileError($"{path} 是第 {data["version"]?.ToJsonString()} 版的工程，这个程序只认第 1 版。");
        return new HoloDocument(data, path) { OnDisk = true };
    }

    /// <summary>The project as text, as project.save writes it (without the final newline).</summary>
    public string Text() => PyJson.Dumps(Data, 2);

    /// <summary>Save. Without a path: the file it is (Editor.save(None): nothing rewritten, whatever its name). With a
    /// path (另存为): ".ddstudio.json" added when missing, and, for another file, the relative paths written again for its
    /// folder (server.Editor.save). The new project is worked out on a copy and only taken over once the file is
    /// written: a save that fails leaves the open project exactly as it was.</summary>
    public void Save(string? path = null)
    {
        string target;
        JsonObject data = Data;
        string? oldBase = null;
        if (path is null)
            target = Path ?? throw new InvalidOperationException("the project has no file name yet");
        else
        {
            target = System.IO.Path.GetFullPath(IsProjectFile(path) ? path : path + Extension);
            if (!string.Equals(target, Path, StringComparison.Ordinal) && Count > 0)
            {
                oldBase = Base;
                data = (JsonObject)Data.DeepClone();
                Rebase(data, oldBase, System.IO.Path.GetDirectoryName(target)!);
            }
        }
        Directory.CreateDirectory(System.IO.Path.GetDirectoryName(target)!);
        PyJson.WriteFile(data, target);
        Data = data;
        Path = target;
        OnDisk = true;
        Dirty = false;
        Revision++;
        infos = null;
    }

    // ---- undo (studio/model.py, Document: the project text before each change, at most 100) -------------
    public bool CanUndo => undo.Count > 0;
    public bool CanRedo => redo.Count > 0;
    public int UndoCount => undo.Count;

    string Snapshot() => PyJson.Dumps(Data, null);

    void Push(List<(string Base, string Json)> stack, string json)
    {
        if (stack.Count == 0 || stack[^1].Json != json || stack[^1].Base != Base)
        {
            stack.Add((Base, json));
            if (stack.Count > UndoDepth) stack.RemoveRange(0, stack.Count - UndoDepth);
        }
    }

    /// <summary>Call before a change: the project as it is now goes on the undo stack.</summary>
    public void Checkpoint()
    {
        Push(undo, Snapshot());
        redo.Clear();
    }

    /// <summary>A change worked out elsewhere (the engine): `before` (Snapshot text taken before it) goes on the
    /// undo stack, the new project takes the place of the old.</summary>
    public void Apply(JsonObject newData, string before)
    {
        int count = Count;
        Push(undo, before);
        redo.Clear();
        Data = newData;
        if (Count != count) Structure++;
        Changed();
    }

    public string BeforeChange() => Snapshot();

    public bool Undo()
    {
        if (undo.Count == 0) return false;
        var s = undo[^1];
        undo.RemoveAt(undo.Count - 1);
        redo.Add((Base, Snapshot()));
        Restore(s);
        return true;
    }

    public bool Redo()
    {
        if (redo.Count == 0) return false;
        var s = redo[^1];
        redo.RemoveAt(redo.Count - 1);
        undo.Add((Base, Snapshot()));
        Restore(s);
        return true;
    }

    /// <summary>A snapshot back in place; one made for another folder (before 另存为 into another folder) has its
    /// relative paths written again for this one, object by object, as far as they can be.</summary>
    void Restore((string Base, string Json) s)
    {
        var data = (JsonObject)PyJson.Parse(s.Json)!;
        if (!string.Equals(s.Base, Base, StringComparison.OrdinalIgnoreCase)) Rebase(data, s.Base, Base);
        Data = data;
        Structure++;
        Changed();
    }

    void Changed()
    {
        Dirty = true;
        Revision++;
        infos = null;
    }

    /// <summary>Take object `index` off the list (an undo step).</summary>
    public void Delete(int index)
    {
        Checkpoint();
        Objects.RemoveAt(index);
        Structure++;
        Changed();
    }

    /// <summary>Put object `index` delta places further down the list (drawn later, on top): model.Document.move_order.
    /// Returns its new index; an undo step when it moved.</summary>
    public int MoveOrder(int index, int delta)
    {
        int j = Math.Max(0, Math.Min(Count - 1, index + delta));
        if (j == index) return j;
        Checkpoint();
        var obj = Objects[index];
        Objects.RemoveAt(index);
        Objects.Insert(j, obj);
        Structure++;
        Changed();
        return j;
    }

    /// <summary>A small change made here (no engine rule involved: the adjustments, the brightness): `change` gets
    /// the object, one undo step.</summary>
    public void ChangeObject(int index, Action<JsonObject> change)
    {
        if (Objects[index] is not JsonObject obj) throw new PlaceError("对象不是一个 JSON 对象");
        string before = Snapshot();
        change(obj);
        if (Snapshot() == before) return;
        Push(undo, before);
        redo.Clear();
        Changed();
    }

    /// <summary>A change of the project itself (its adjustments): one undo step.</summary>
    public void ChangeProject(Action<JsonObject> change)
    {
        string before = Snapshot();
        change(Data);
        if (Snapshot() == before) return;
        Push(undo, before);
        redo.Clear();
        Changed();
    }

    /// <summary>server.Editor._free_name: the name a new object gets, 图1, 图2 … (Picture 1 … in the English window), the
    /// first number not used.</summary>
    public string FreeName(string? wanted = null)
    {
        var used = Enumerable.Range(0, Count).Select(Name).ToHashSet(StringComparer.Ordinal);
        if (!string.IsNullOrEmpty(wanted) && !used.Contains(wanted)) return wanted;
        string stem = Ui.Lang.English ? "Picture " : "图";
        for (int k = 1; ; k++)
            if (!used.Contains(stem + k)) return stem + k;
    }

    // ---- objects -----------------------------------------------------------------------------------------
    /// <summary>Project.objects (made empty when the file has none, as Python's setdefault).</summary>
    public JsonArray Objects
    {
        get
        {
            if (Data["objects"] is JsonArray a) return a;
            var made = new JsonArray();
            Data["objects"] = made;
            return made;
        }
    }

    public int Count => Data["objects"] is JsonArray a ? a.Count : 0;

    public static string Letter(int k) => k < 26 ? ((char)('A' + k)).ToString() : $"O{k + 1}";

    /// <summary>project.names(): "name", or A, B, C ... by position.</summary>
    public string Name(int k)
    {
        var o = Objects[k] as JsonObject;
        var n = o is null ? null : Js.Get(o, "name");
        if (!Js.Truthy(n)) return Letter(k);
        return Js.Py(n) switch
        {
            string s => s,
            bool b => b ? "True" : "False",
            double d => Py.Repr(d),
            BigInteger i => i.ToString(CultureInfo.InvariantCulture),
            _ => n!.ToJsonString(),
        };
    }

    /// <summary>Project.resolved: the object with its image paths absolute and frame patterns written out.</summary>
    public JsonObject Resolved(int index)
    {
        if (Objects[index] is not JsonObject obj) throw new PlaceError("对象不是一个 JSON 对象");
        var res = (JsonObject)obj.DeepClone();
        string b = Base;
        foreach (string key in ImageKeys)
            if (res.ContainsKey(key)) res[key] = Paths.AbsSpec(res[key], b);
        if (res.ContainsKey("frames")) res["frames"] = Paths.ExpandFrames(res["frames"], b, Js.Get(res, "count"));
        if (res["tint"] is JsonObject tint && tint.ContainsKey("mask")) tint["mask"] = Paths.AbsSpec(tint["mask"], b);
        if (res["figure_layer"] is JsonObject layer)
            foreach (string key in FigureKeys)
                if (layer.ContainsKey(key)) layer[key] = Paths.AbsSpec(layer[key], b);
        if (res["views"] is JsonArray views)
            foreach (var v in views)
                if (v is JsonObject vo && vo.ContainsKey("image")) vo["image"] = Paths.AbsSpec(vo["image"], b);
        if (Js.Truthy(Js.Get(Data, "adjust"))) res["adjust_all"] = Data["adjust"]!.DeepClone();
        return res;
    }

    /// <summary>Document.frame: where object `index` sits, or null when Place refuses it.</summary>
    public Frame? Frame(int index) => Info(index).Frame;

    /// <summary>The images an object's views are made from, in view order (server.Editor._picture_frames and
    /// presets._frames_of); the first one is what the object is drawn with.</summary>
    public static JsonNode? FirstSpec(JsonObject res)
    {
        string? preset = Js.Py(Js.Get(res, "preset")) as string;
        if (preset == "chart") return null;
        if (res.ContainsKey("views"))
        {
            if (res["views"] is not JsonArray views) throw new PlaceError("views");
            foreach (var v in views)
                if (v is not JsonObject vo || !vo.ContainsKey("image")) throw new PlaceError("views[].image");
            return views.Count == 0 ? null : views[0]!["image"];
        }
        if (preset == "stereo" && res.ContainsKey("depth"))
        {
            if (!res.ContainsKey("image")) throw new PlaceError("image");
            return res["image"];
        }
        switch (preset)
        {
            case "stereo":
                if (res.ContainsKey("left") && res.ContainsKey("right")) return res["left"];
                if (res.ContainsKey("image") && res.ContainsKey("depth")) return res["image"];
                throw new PlaceError("stereo takes \"left\" and \"right\", or \"image\" and \"depth\"");
            case "flip" or "colorflip":
                if (res.ContainsKey("a") && res.ContainsKey("b")) return res["a"];
                throw new PlaceError($"{preset} takes \"a\" and \"b\"");
            case "single":
                if (res.ContainsKey("image")) return res["image"];
                throw new PlaceError("single takes \"image\"");
            case "animation" or "color":
                if (res["frames"] is not JsonArray fr || fr.Count == 0) throw new PlaceError($"{preset} takes \"frames\": a list of images");
                return fr[0];
        }
        return null;
    }

    /// <summary>The list's words for a 人物浮动 object (its figure and its background each grey or in colour).</summary>
    public static string FloatWords(bool colourFigure, bool colourBack) => (colourFigure, colourBack) switch
    {
        (false, false) => "人物浮动",
        (true, false) => "人物浮动 人物彩色",
        (false, true) => "人物浮动 背景彩色",
        _ => "人物浮动 全彩",
    };

    /// <summary>Everything the window shows of object `index` (cached until the project changes).</summary>
    public ObjectInfo Info(int index)
    {
        if (infos is null || infos.Length != Count) infos = new ObjectInfo[Count];
        return infos[index] ??= MakeInfo(index);
    }

    public IReadOnlyList<ObjectInfo> Infos() => Enumerable.Range(0, Count).Select(Info).ToList();

    ObjectInfo MakeInfo(int k)
    {
        var obj = Objects[k] as JsonObject;
        string name = Name(k);
        string? preset = obj is null ? null : Js.Py(Js.Get(obj, "preset")) as string;
        Frame? frame = null;
        JsonObject? res = null;
        try
        {
            res = Resolved(k);
            frame = Model.Frame.OfPlace(new Place(res));
        }
        catch (Exception) { }                                      // Document.frame: such an object is not drawn
        string? firstPath = null, firstText = null;
        int? firstFrame = null;
        try
        {
            res ??= Resolved(k);
            if (FirstSpec(res) is JsonNode spec)
            {
                (firstPath, firstFrame) = Paths.SplitSpec(spec);
                firstText = spec is JsonValue ? (string)spec! : spec.ToJsonString();
            }
        }
        catch (Exception) { firstPath = null; firstFrame = null; }  // drawn as a grey box
        double[]? crop = null;
        if (obj is not null && obj["crop"] is JsonArray c && c.Count == 4)
        {
            try { crop = c.Select(Js.Float).ToArray(); } catch (PlaceError) { crop = null; }
        }
        bool colour = preset is "color" or "colorflip" || (obj is not null && Js.Truthy(Js.Get(obj, "tint")));
        // 人物浮动 (an 黑白动画, or a 彩色动画 when its background is in colour): with the figure written apart (人物彩色
        // or 背景彩色) its frames hold the background alone; the disc shows the picture the engine made for that
        var floatSpec = (obj?["source"] as JsonObject)?["float"] as JsonObject;
        bool floating = preset is "animation" or "color" && floatSpec is not null;
        bool colourFigure = floating && Js.Py(floatSpec!["figure"]) is "colour" or "color";
        bool colourBack = floating && Js.Py(floatSpec!["background"]) is "colour" or "color";
        if (floating && res?["figure_layer"] is JsonObject figureLayer && Js.Py(figureLayer["shown"]) is string shown && File.Exists(shown))
        {
            (firstPath, firstFrame, firstText) = (shown, null, shown);
            colour = true;
        }
        double brightness = 1.0;
        if (obj is not null && Js.Has(obj, "brightness"))
        {
            try { brightness = Js.Float(obj["brightness"]); } catch (PlaceError) { brightness = 1.0; }
        }
        // the list's words for the effect and the place
        string kind = !string.IsNullOrEmpty(preset) ? preset : obj is not null && obj.ContainsKey("views") ? "views" : "";
        string effect = kind switch
        {
            "stereo" => "立体", "animation" => "黑白动画", "color" => "彩色动画", "flip" => "黑白两帧切换", "colorflip" => "彩色两帧切换", "single" => "单张图",
            "chart" => "测试图", "views" => "自定义视图", _ => kind,
        };
        // 立体 from one photograph with more than two views is a 黑白动画 of those views (depth3d.py)
        bool depthViews = preset == "animation" && (obj?["source"] as JsonObject)?["depth3d"] is JsonObject;
        if (floating)
        {
            effect = FloatWords(colourFigure, colourBack);
            if (!colourBack && obj?["frames"] is JsonArray ff && ff.Count != 8) effect += $" {ff.Count} 帧";
        }
        else if (depthViews && obj?["frames"] is JsonArray dv) effect = $"立体 {dv.Count} 个视角";
        // a 3D model: written as 二值全息 or 光栅拼接 (Ui.ModelWrite: its "write", else as its drawing says)
        else if (preset == "animation" && (obj?["source"] as JsonObject)?["model"] is JsonObject)
            effect = Ui.ModelWrite.Of(obj) == Ui.ModelWrite.Mosaic ? "3D 模型 光栅拼接" : "3D 模型 二值全息";
        else if (kind is "animation" or "color" && obj?["frames"] is JsonArray frames) effect += $" {frames.Count} 帧";
        string where = frame is null ? "—" : Geo.SlotAt(frame.CX, frame.CY) is int s ? $"{s} 点钟"
                                                 : $"{Py.Fixed(frame.CX, 0)}, {Py.Fixed(frame.CY, 0)}";
        int pictures = preset switch
        {
            "stereo" or "flip" or "colorflip" => 2,
            "single" or "chart" => 1,
            _ => obj?["frames"] is JsonArray fl ? fl.Count : obj?["views"] is JsonArray vl ? vl.Count : 1,
        };
        string sampling = obj is not null && Js.Py(Js.Get(obj, "sampling")) is string sm ? sm : "cells";
        return new ObjectInfo(k, name, preset, frame, firstPath, firstFrame, firstText, crop, colour, brightness,
                              preset == "chart", effect, where)
        {
            AdjustAll = Js.Truthy(Js.Get(Data, "adjust")) ? Data["adjust"] : null,
            OwnAdjust = obj is null ? null : Js.Get(obj, "adjust"),
            HasSource = obj?["source"] is JsonObject src && src.ContainsKey("path"),
            Pictures = pictures,
            Sampling = sampling,
        };
    }

    /// <summary>The material an object was made from ("source"."path", absolute): a path, or a list of paths (a
    /// sequence); null when it was not put on the disc from a material.</summary>
    public JsonNode? SourceOf(int index)
    {
        if (Objects[index] is not JsonObject obj || obj["source"] is not JsonObject src || src["path"] is not JsonNode p) return null;
        string b = Base;
        return p is JsonArray list
            ? new JsonArray(list.Select(q => (JsonNode?)JsonValue.Create(Paths.NormPath(Paths.Join(b, Js.Py(q) as string ?? "")))).ToArray())
            : JsonValue.Create(Paths.NormPath(Paths.Join(b, Js.Py(p) as string ?? "")));
    }

    // ---- saving into another folder (server.Editor._rebase) -------------------------------------------------
    /// <summary>The relative paths of `data` (written for `oldBase`) written again for `newBase`, as server.Editor._rebase
    /// does, but without looking at any file: each listed picture on its own (a "count" does not drop the ones it
    /// does not pick), a frame pattern as a pattern, and an object whose paths cannot be read is left as it is.</summary>
    public static void Rebase(JsonObject data, string oldBase, string newBase)
    {
        if (data["objects"] is not JsonArray objects) return;
        foreach (var node in objects)
        {
            if (node is not JsonObject obj) continue;
            try
            {
                var copy = (JsonObject)obj.DeepClone();
                foreach (string key in ImageKeys)
                    if (copy.ContainsKey(key)) copy[key] = Paths.Relative(Paths.AbsSpec(copy[key], oldBase), newBase);
                if (copy["frames"] is JsonArray list)
                    copy["frames"] = new JsonArray(list.Select(p => (JsonNode?)Paths.Relative(Paths.AbsSpec(p, oldBase), newBase)).ToArray());
                else if (Js.Py(copy["frames"]) is string pattern)
                    copy["frames"] = Paths.Relative(JsonValue.Create(Paths.IsAbs(pattern) ? pattern : Paths.Join(oldBase, pattern)), newBase);
                if (copy["tint"] is JsonObject tint && tint.ContainsKey("mask"))
                    tint["mask"] = Paths.Relative(Paths.AbsSpec(tint["mask"], oldBase), newBase);
                if (copy["figure_layer"] is JsonObject layer)
                    foreach (string key in FigureKeys)
                        if (layer.ContainsKey(key)) layer[key] = Paths.Relative(Paths.AbsSpec(layer[key], oldBase), newBase);
                if (copy["views"] is JsonArray views)
                    foreach (var v in views)
                        if (v is JsonObject vo && vo.ContainsKey("image")) vo["image"] = Paths.Relative(Paths.AbsSpec(vo["image"], oldBase), newBase);
                if (copy["source"] is JsonObject src && src.ContainsKey("path"))
                {
                    var p = src["path"];
                    src["path"] = p is JsonArray seq
                        ? new JsonArray(seq.Select(q => (JsonNode?)Paths.Relative(JsonValue.Create(Paths.Join(oldBase, (string)q!)), newBase)).ToArray())
                        : Paths.Relative(JsonValue.Create(Paths.Join(oldBase, (string)p!)), newBase);
                }
                foreach (var (k, v) in copy.ToList()) obj[k] = v?.DeepClone();
            }
            catch (Exception e) when (e is PlaceError or InvalidOperationException or InvalidCastException or FormatException) { }
        }
    }
}

/// <summary>Paths as the Python side writes and reads them on Windows: ntpath.normpath / isabs / join, glob,
/// frames.split_spec, project._abs / expand_frames / _natural, importer.relative.</summary>
public static class Paths
{
    /// <summary>frames.split_spec: a path, optionally followed by [index]; or {"file", "frame"}.</summary>
    public static (string Path, int? Index) SplitSpec(JsonNode? spec)
    {
        if (spec is JsonObject o)
        {
            if (!o.ContainsKey("file")) throw new PlaceError("file");
            object? fr = Js.Py(Js.Get(o, "frame"));
            return ((string)o["file"]!, fr is null ? null : (int)Js.Int(fr));
        }
        string s = Js.Py(spec) as string ?? throw new PlaceError("图片要写成路径");
        if (s.EndsWith(']') && s.Contains('['))
        {
            int at = s.LastIndexOf('[');
            return (s[..at], (int)Js.Int((object)s[(at + 1)..^1]));
        }
        return (s, null);
    }

    /// <summary>project._abs: the spec with its path made absolute against `base` (normpath).</summary>
    public static JsonNode AbsSpec(JsonNode? spec, string baseDir)
    {
        if (spec is JsonObject o)
        {
            var copy = (JsonObject)o.DeepClone();
            if (!copy.ContainsKey("file")) throw new PlaceError("file");
            copy["file"] = AbsSpec(copy["file"], baseDir);
            return copy;
        }
        var (path, index) = SplitSpec(spec);
        path = NormPath(IsAbs(path) ? path : Join(baseDir, path));
        return JsonValue.Create(index is null ? path : $"{path}[{index}]")!;
    }

    /// <summary>ntpath.isabs (Python 3.13): a drive and a root, or a UNC path.</summary>
    public static bool IsAbs(string s)
    {
        string t = (s.Length > 3 ? s[..3] : s).Replace('/', '\\');
        return (t.Length >= 3 && t[1] == ':' && t[2] == '\\') || t.StartsWith(@"\\", StringComparison.Ordinal);
    }

    static (string Drive, string Root, string Tail) SplitRoot(string p)
    {
        p = p.Replace('/', '\\');
        if (p.StartsWith(@"\\", StringComparison.Ordinal))
        {
            // UNC: \\server\share\...
            int i = p.IndexOf('\\', 2);
            if (i < 0) return (p, "", "");
            int j = p.IndexOf('\\', i + 1);
            if (j < 0) return (p, "", "");
            return (p[..j], "\\", p[(j + 1)..]);
        }
        if (p.Length >= 2 && p[1] == ':')
        {
            if (p.Length >= 3 && p[2] == '\\') return (p[..2], "\\", p[3..]);
            return (p[..2], "", p[2..]);
        }
        if (p.StartsWith('\\')) return ("", "\\", p[1..]);
        return ("", "", p);
    }

    /// <summary>ntpath.join(a, b) for the cases a project has.</summary>
    public static string Join(string a, string b)
    {
        var (bd, br, _) = SplitRoot(b);
        if (bd.Length > 0 && (br.Length > 0 || !string.Equals(bd, SplitRoot(a).Drive, StringComparison.OrdinalIgnoreCase))) return b;
        if (br.Length > 0) return SplitRoot(a).Drive + b.Replace('/', '\\');
        if (bd.Length > 0) b = b[2..];
        if (a.Length == 0) return b;
        return a.EndsWith('\\') || a.EndsWith('/') || a.EndsWith(':') ? a + b : a + "\\" + b;
    }

    /// <summary>ntpath.normpath.</summary>
    public static string NormPath(string path)
    {
        var (drive, root, tail) = SplitRoot(path.Replace('/', '\\'));
        string prefix = drive + root;
        var comps = tail.Split('\\').ToList();
        int i = 0;
        while (i < comps.Count)
        {
            if (comps[i].Length == 0 || comps[i] == ".") comps.RemoveAt(i);
            else if (comps[i] == "..")
            {
                if (i > 0 && comps[i - 1] != "..") { comps.RemoveRange(i - 1, 2); i--; }
                else if (i == 0 && root.Length > 0) comps.RemoveAt(i);
                else i++;
            }
            else i++;
        }
        if (prefix.Length == 0 && comps.Count == 0) comps.Add(".");
        return prefix + string.Join('\\', comps);
    }

    /// <summary>project.expand_frames: a list of images, or a pattern ("head/*.png", sorted the natural way, 2
    /// before 10); `count` picks that many, evenly spread, the first and the last included.</summary>
    public static JsonArray ExpandFrames(JsonNode? entry, string baseDir, JsonNode? count)
    {
        List<JsonNode?> items;
        if (Js.Py(entry) is string pattern)
        {
            string full = IsAbs(pattern) ? pattern : Join(baseDir, pattern);
            var found = Glob(full).OrderBy(p => Natural(System.IO.Path.GetFileName(p)), NaturalComparer.Instance).ToList();
            if (found.Count == 0) throw new PlaceError($"no image matches {pattern}");
            items = found.Select(p => (JsonNode?)JsonValue.Create(p)).ToList();
        }
        else if (entry is JsonArray arr) items = arr.ToList();
        else throw new PlaceError("frames: a list of images or a pattern");
        var abs = items.Select(s => AbsSpec(s, baseDir)).ToList();
        if (Js.Truthy(count))
        {
            object? c = Js.Py(count);
            double cv = c switch { BigInteger i => (double)i, double d => d, bool b => b ? 1 : 0, _ => throw new PlaceError("count") };
            if (cv != abs.Count)
            {
                if (cv > abs.Count || cv < 1) throw new PlaceError($"count {cv}: there are {abs.Count} frames");
                List<int> picks;
                if (cv == 1) picks = [0];
                else if (c is double) throw new PlaceError("count 要是整数");        // range() of a float
                else
                {
                    int n = (int)cv;
                    picks = Enumerable.Range(0, n).Select(k => (int)Py.RoundInt((double)(k * (abs.Count - 1)) / (n - 1))).ToList();
                }
                abs = picks.Select(k => abs[k].DeepClone()).ToList();
            }
        }
        return new JsonArray(abs.ToArray());
    }

    /// <summary>project._natural: text split into runs of digits (compared as numbers) and the rest (lower case).</summary>
    public static List<object> Natural(string text)
    {
        var parts = new List<object>();
        var sb = new StringBuilder();
        bool digits = false;
        foreach (char ch in text)
        {
            bool d = char.IsDigit(ch);
            if (d != digits)
            {
                parts.Add(digits ? DigitsValue(sb.ToString()) : sb.ToString().ToLowerInvariant());
                sb.Clear();
                digits = d;
            }
            sb.Append(ch);
        }
        parts.Add(digits ? DigitsValue(sb.ToString()) : sb.ToString().ToLowerInvariant());
        if (digits) parts.Add("");
        return parts;
    }

    static BigInteger DigitsValue(string s)
    {
        BigInteger v = 0;
        foreach (char ch in s) v = v * 10 + (int)char.GetNumericValue(ch);
        return v;
    }

    sealed class NaturalComparer : IComparer<List<object>>
    {
        public static readonly NaturalComparer Instance = new();

        public int Compare(List<object>? x, List<object>? y)
        {
            for (int i = 0; i < Math.Min(x!.Count, y!.Count); i++)
            {
                int c = (x[i], y[i]) switch
                {
                    (BigInteger a, BigInteger b) => a.CompareTo(b),
                    (string a, string b) => string.CompareOrdinal(a, b),
                    _ => 0,
                };
                if (c != 0) return c;
            }
            return x.Count.CompareTo(y.Count);
        }
    }

    // ---- glob.glob (Python 3.13, Windows): wildcards * ? [..] in any part, names starting with "." only when
    // the pattern does, case-insensitive, in the order the folder lists them ------------------------------------
    static bool HasMagic(string s) => s.IndexOfAny(['*', '?', '[']) >= 0;

    public static IEnumerable<string> Glob(string pattern) => GlobIn(pattern, false);

    /// <summary>ntpath.split: (head without trailing separators, last part).</summary>
    static (string Head, string Tail) Split(string p)
    {
        var (d, r, rest) = SplitRoot(p);
        int i = rest.Length;
        while (i > 0 && rest[i - 1] is not ('\\' or '/')) i--;
        return (d + r + rest[..i].TrimEnd('\\', '/'), rest[i..]);
    }

    static bool LExists(string p) => File.Exists(p) || Directory.Exists(p);

    /// <summary>glob._iglob (not recursive).</summary>
    static IEnumerable<string> GlobIn(string pathname, bool dirOnly)
    {
        var (dirname, basename) = Split(pathname);
        if (!HasMagic(pathname))
        {
            if (basename.Length > 0 ? LExists(pathname) : Directory.Exists(dirname)) yield return pathname;
            yield break;
        }
        if (dirname.Length == 0)
        {
            foreach (string n in Glob1("", basename, dirOnly)) yield return n;
            yield break;
        }
        IEnumerable<string> dirs = dirname != pathname && HasMagic(dirname) ? GlobIn(dirname, true).ToList() : [dirname];
        foreach (string d in dirs)
        {
            IEnumerable<string> names = HasMagic(basename) ? Glob1(d, basename, dirOnly)
                : (basename.Length > 0 ? LExists(JoinName(d, basename)) : Directory.Exists(d)) ? [basename] : [];
            foreach (string n in names) yield return JoinName(d, n);
        }
    }

    /// <summary>ntpath.join(dir, name) for a plain name.</summary>
    static string JoinName(string dir, string name)
    {
        if (dir.Length == 0) return name;
        if (dir.EndsWith('\\') || dir.EndsWith('/')) return dir + name;
        var (d, r, rest) = SplitRoot(dir);
        if (rest.Length == 0 && r.Length == 0 && d.EndsWith(':')) return dir + name;     // "D:" + "x" is "D:x"
        return dir + "\\" + name;
    }

    static IEnumerable<string> Glob1(string dir, string pattern, bool dirOnly)
    {
        string where = dir.Length == 0 ? "." : dir;
        if (!Directory.Exists(where)) yield break;
        IEnumerable<string> entries;
        try { entries = (dirOnly ? Directory.EnumerateDirectories(where) : Directory.EnumerateFileSystemEntries(where)).Select(System.IO.Path.GetFileName)!; }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException) { yield break; }
        var rx = new Regex(FnTranslate(pattern.ToLowerInvariant()), RegexOptions.Singleline | RegexOptions.CultureInvariant);
        bool hidden = pattern.StartsWith('.');
        foreach (string name in entries.ToList())
        {
            if (!hidden && name.StartsWith('.')) continue;
            if (rx.IsMatch(name.ToLowerInvariant())) yield return name;
        }
    }

    /// <summary>fnmatch.translate: * ? [seq] [!seq], the rest literal, the whole name.</summary>
    static string FnTranslate(string pat)
    {
        var sb = new StringBuilder("^(?:");
        int i = 0, n = pat.Length;
        while (i < n)
        {
            char c = pat[i++];
            if (c == '*') { sb.Append(".*"); while (i < n && pat[i] == '*') i++; }
            else if (c == '?') sb.Append('.');
            else if (c == '[')
            {
                int j = i;
                if (j < n && pat[j] == '!') j++;
                if (j < n && pat[j] == ']') j++;
                while (j < n && pat[j] != ']') j++;
                if (j >= n) sb.Append("\\[");
                else
                {
                    string stuff = pat[i..j].Replace("\\", "\\\\");
                    i = j + 1;
                    if (stuff.StartsWith('!')) stuff = "^" + stuff[1..];
                    else if (stuff.StartsWith('^')) stuff = "\\" + stuff;
                    sb.Append('[').Append(stuff).Append(']');
                }
            }
            else sb.Append(Regex.Escape(c.ToString()));
        }
        return sb.Append(")$").ToString();
    }

    /// <summary>importer.relative: a path as a project file in `base` writes it, relative with forward slashes
    /// where it can be (another drive: absolute).</summary>
    public static JsonNode Relative(JsonNode? spec, string baseDir)
    {
        var (path, index) = SplitSpec(spec);
        string full = NormPath(IsAbs(path) ? path : Join(Environment.CurrentDirectory, path));
        string start = NormPath(IsAbs(baseDir) ? baseDir : Join(Environment.CurrentDirectory, baseDir));
        string rel;
        if (!string.Equals(SplitRoot(full).Drive, SplitRoot(start).Drive, StringComparison.OrdinalIgnoreCase)) rel = full;
        else
        {
            var a = SplitRoot(start).Tail.Split('\\', StringSplitOptions.RemoveEmptyEntries);
            var b = SplitRoot(full).Tail.Split('\\', StringSplitOptions.RemoveEmptyEntries);
            int common = 0;
            while (common < a.Length && common < b.Length && string.Equals(a[common], b[common], StringComparison.OrdinalIgnoreCase)) common++;
            var parts = Enumerable.Repeat("..", a.Length - common).Concat(b.Skip(common)).ToList();
            rel = parts.Count == 0 ? "." : string.Join('/', parts);
        }
        return JsonValue.Create(index is null ? rel : $"{rel}[{index}]")!;
    }
}
