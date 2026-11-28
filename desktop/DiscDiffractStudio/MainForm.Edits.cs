using System.Text.Json.Nodes;
using DiscDiffractStudio.Engine;
using DiscDiffractStudio.Model;
using DiscDiffractStudio.Ui;

namespace DiscDiffractStudio;

/// <summary>Every change of the project goes through here, one at a time (editGate): through the engine where its
/// rules decide (server.Editor.update_object), or made here (undo, delete, order, adjustments). A change aimed at
/// "object k" that waited while the objects changed places (delete, undo, ...) is dropped, never applied to another.</summary>
public sealed partial class MainForm
{
    static readonly string[] SlowKeys = ["preset", "count", "first", "last", "turn", "period_range", "flip_vertical", "pick", "depth3d", "float"];

    /// <summary>Change object `index` the way server.Editor.update_object does (the engine works it out); one undo step.
    /// `pendingFor`: the canvas shows a place for it until the answer; `note`: said in the status bar when it worked.</summary>
    public Task<bool> Edit(int index, JsonObject changes, int? pendingFor = null, string? note = null, string? busy = null)
    {
        bool slow = SlowKeys.Any(changes.ContainsKey) || changes["converge"] is JsonValue cv && cv.TryGetValue(out string? cs) && cs!.StartsWith("auto", StringComparison.Ordinal);
        return Run("update_object", index, new JsonObject { ["index"] = index, ["changes"] = changes.DeepClone() }, slow, pendingFor, note, busy);
    }

    /// <summary>An engine command that changes object `index` and answers {"project", "notice"?}, in turn with every other
    /// change: dropped when the objects changed places while it waited; one undo step; nothing when the project comes
    /// back unchanged (`unchanged` is said then). `fallback`: what to do instead when the engine does not know the command.</summary>
    async Task<bool> Run(string cmd, int index, JsonObject args, bool slow, int? pendingFor = null, string? note = null, string? busy = null,
                         string? unchanged = null, Func<Task<bool>>? fallback = null)
    {
        var d = doc;
        int structure = d.Structure;
        bool ok = false, failed = false, same = false, fellBack = false;
        await editGate.WaitAsync();
        try
        {
            if (d != doc || index >= d.Count) return false;
            if (d.Structure != structure)
            {
                failed = Status("这一步没做：对象刚换了位置，请再做一次。");
                return false;
            }
            if (busy is not null || slow) Status(busy ?? "正在重新取帧、生成对象……");
            string before = d.BeforeChange();
            var result = await engine.CallAsync(cmd, Args(d, args));
            if (d != doc) return false;
            if (result is JsonObject r && r["project"] is JsonObject p)
            {
                r.Remove("project");
                if (PyJson.Dumps(p, null) == before && unchanged is not null) same = true;
                else d.Apply(p, before);
                ok = true;
                if (r["notice"] is JsonValue nv && nv.TryGetValue(out string? notice) && !string.IsNullOrEmpty(notice)) note = note is null ? notice : note + " " + notice;
            }
        }
        catch (EngineError e) when (fallback is not null && Unknown(e)) { fellBack = true; }
        catch (EngineError e) { failed = Status("没改成：" + e.Message); }
        catch (Exception e) { Fault(e); failed = true; }
        finally
        {
            if (pendingFor is int k) canvas.EndPending(k);
            editGate.Release();
            if (d == doc && !fellBack)
            {
                AfterChange(note: !failed && note is null && !same);
                if (same) Status(unchanged!);
                else if (ok && note is not null) Status(note);
                else if (ok && slow) Status("改好了。");
            }
        }
        if (fellBack) return await fallback!();
        return ok && !same;
    }

    /// <summary>{project, path, rev} of a document (its project copied) and more.</summary>
    static JsonObject Args(HoloDocument d, JsonObject? more = null)
    {
        var args = new JsonObject { ["project"] = d.Data.DeepClone(), ["path"] = d.Path, ["rev"] = d.Revision };
        if (more is not null)
            foreach (var (k, v) in more.ToList())
            {
                more.Remove(k);
                args[k] = v;
            }
        return args;
    }

    /// <summary>A change made here, after the engine's changes still out; it says itself what it did (false: nothing
    /// changed). `structure`: the objects' order it was asked for, else it is dropped.</summary>
    async Task<bool> Mutate(Func<bool> change, int? structure = null)
    {
        var d = doc;
        bool changed = false;
        await editGate.WaitAsync();
        try
        {
            if (d != doc) return false;
            if (structure is int s && d.Structure != s)
            {
                Status("这一步没做：对象刚换了位置，请再做一次。");
                return false;
            }
            int before = d.Structure;
            canvas.CancelDrag();
            changed = change();
            if (d.Structure != before)
            {
                canvas.Reload(keepPending: false);
                pictures.ForgetStandIns();
            }
        }
        catch (Exception e) { Fault(e); }
        finally { editGate.Release(); }
        if (d == doc) AfterChange(note: false);
        return changed;
    }

    async Task Undo()
    {
        if (canvas.Cropping) { await FinishCrop(false); return; }
        canvas.CancelDrag();
        await Mutate(() => doc.Undo() && Status("撤销了一步。"));
    }

    async Task Redo()
    {
        canvas.CancelDrag();
        await Mutate(() => doc.Redo() && Status("重做了一步。"));
    }

    async Task DeleteSelected()
    {
        if (canvas.Selected is not int k) return;
        int structure = doc.Structure;
        canvas.CancelDrag();
        // the selection goes at once: pressing Delete again before the change is done deletes nothing more
        canvas.Select(null);
        SelectionMoved();
        await Mutate(() =>
        {
            if (k >= doc.Count) return false;
            string name = doc.Name(k);
            doc.Delete(k);
            return Status($"删掉了 {name}。Ctrl+Z 撤销。");
        }, structure);
    }

    async Task MoveOrder(int delta)
    {
        if (canvas.Selected is not int k) return;
        int structure = doc.Structure;
        await Mutate(() =>
        {
            int j = doc.MoveOrder(k, delta);
            if (j == k) return Status(delta < 0 ? "已经在最前面了。" : "已经在最后面了。") && false;
            canvas.Select(j);
            return Status($"{doc.Name(j)} 挪到了第 {j + 1} 位，列表里靠后的画在上面。");
        }, structure);
    }

    /// <summary>A copy of the selected object, 4 mm to the right and down (model.Document.duplicate): one undo step.</summary>
    async Task Duplicate()
    {
        if (canvas.Selected is not int k) return;
        var d = doc;
        int structure = d.Structure;
        await editGate.WaitAsync();
        bool ok = false;
        try
        {
            if (d != doc || d.Structure != structure || k >= d.Count || d.Objects[k] is not JsonObject obj) return;
            string before = d.BeforeChange();
            var f = d.Frame(k);
            var data = (JsonObject)d.Data.DeepClone();
            var copy = (JsonObject)obj.DeepClone();
            copy["name"] = d.FreeName();
            ((JsonArray)data["objects"]!).Add(copy);
            int at = d.Count;
            if (f is not null)
            {
                var g = f.With(cx: Math.Min(Geo.CentreLimit, f.CX + 4), cy: Math.Max(-Geo.CentreLimit, f.CY - 4));
                var req = new JsonObject
                {
                    ["project"] = data, ["path"] = d.Path, ["rev"] = d.Revision, ["index"] = at, ["changes"] = new JsonObject { ["place"] = g.Place() },
                };
                var call = engine.CallAsync("update_object", req);
                req.Remove("project");                                // the request is written already; `data` is ours again
                var result = await call;
                if (d != doc) return;
                if (result is JsonObject r && r["project"] is JsonObject p)
                {
                    r.Remove("project");
                    data = p;
                }
            }
            d.Apply(data, before);
            canvas.Select(at);
            ok = Status($"复制了一份：{d.Name(at)}，放在 {d.Name(k)} 右下 4 mm，盖在它上面。");
        }
        catch (EngineError e) { Status("没复制成：" + e.Message); }
        catch (Exception e) { Fault(e); }
        finally
        {
            editGate.Release();
            if (d == doc)
            {
                if (ok) pictures.ForgetStandIns();
                AfterChange(note: false);
            }
        }
    }

    // ---- where a picture sits -------------------------------------------------------------------------------------
    /// <summary>A new place for object k from a drag, the keys or the panel: the effect is kept possible
    /// and the change goes to the engine (placed(), the convergence measured again).</summary>
    async Task EditPlace(int k, Frame f, string mode)
    {
        if (k >= doc.Count) { canvas.EndPending(k); return; }
        var info = doc.Info(k);
        string? note = null;
        if (info.Frame is { } before)
        {
            note = Geo.MoveNote(info.Preset, info.Name, before, f);
            if (mode == "arrow" && Geo.Needs(info.Preset) is { } need && Geo.KindOf(f.CX, f.CY, f.Arrow) != need)
                note = $"{Geo.NeedWords(info.Preset)}：现在这个观看方向不行，箭头标红了。";
        }
        await Edit(k, new JsonObject { ["place"] = f.Place() }, pendingFor: k, note: note, busy: RedrawBusy(k, f, info.Crop, recropped: false));
    }

    const double RedrawRatio = 1.15;                                 // server.REDRAW_RATIO

    /// <summary>A 3D model drawn as outlines and flat tones has the lines of its preview frames drawn for the picture's
    /// size and crop (millimetres on the disc): the engine draws the 32 frames again (one to four seconds) when the
    /// crop changes, or when the size has moved more than 15 % from the one they were drawn for (server.update_object).
    /// What the status bar says while it does, or null when this change draws nothing again. `f`, `crop`: the object's
    /// frame and crop after the change.</summary>
    string? RedrawBusy(int k, Frame f, double[]? crop, bool recropped)
    {
        if (k < 0 || k >= doc.Count || doc.Objects[k] is not JsonObject o || !IsModel(k)) return null;
        if (o["model"] is not JsonObject md || md["drawing"] is not JsonObject) return null;
        const string busy = "正在按新的大小重画预览图……";
        if (recropped) return busy;
        double was = Ui.Reply.D(md["frames_mm_per_px"]) ?? 0.0;
        if (was <= 0) return busy;
        if ((md["framing"] as JsonObject)?["size_px"] is not JsonArray px || px.Count != 2
            || Ui.Reply.L(px[0]) is not long w || Ui.Reply.L(px[1]) is not long h || w < 1 || h < 1 || f.W <= 0 || f.H <= 0) return null;
        var (_, y0, _, y1) = Pictures.CropBox((int)w, (int)h, crop, f.W / f.H);      // views.frame_scale
        double now = f.H / Math.Max(y1 - y0, 1);
        return now / was > RedrawRatio || now / was < 1 / RedrawRatio ? busy : null;
    }

    /// <summary>A place set from the property panel or the keys: kept as an effect needs it, shown at once, then
    /// handed to the engine (the same way as a drag ends).</summary>
    void PutFrame(int k, Frame f, bool keepEffect = true)
    {
        if (k >= doc.Count) return;
        var info = doc.Info(k);
        var before = canvas.FrameOf(k);
        if (keepEffect && before is not null) f = Geo.KeepEffect(info.Preset, info.Name, before, f).Frame;
        canvas.Commit(k, f);
    }

    void Nudge(double dx, double dy)
    {
        if (canvas.Selected is not int sel || canvas.FrameOf(sel) is not { } f) return;
        PutFrame(sel, f.With(cx: Math.Max(-Geo.CentreLimit, Math.Min(Geo.CentreLimit, f.CX + dx)),
                             cy: Math.Max(-Geo.CentreLimit, Math.Min(Geo.CentreLimit, f.CY + dy))));
    }

    void ToSlot(int k, int slot)
    {
        if (canvas.FrameOf(k) is not { } f) return;
        var (x, y) = Geo.SlotPos[slot];
        PutFrame(k, f.With(cx: x, cy: y));
    }

    bool CanTurnPicture(int k) => k >= 0 && k < doc.Count && doc.Info(k).HasSource && !IsModel(k);

    /// <summary>Why 画面转 90° is greyed for object k (a 3D model has its own reason).</summary>
    string TurnWhyNot(int k) => k >= 0 && k < doc.Count && IsModel(k) ? ModelTurnWhy : "这个对象不是从素材放上来的，画面不能在这里转。";

    const string ModelTurnWhy = "3D 模型的朝向由弧线定：要换方向就改观看方向，或在“选弧线…”里改轴。";

    /// <summary>A 3D model object (its source has "model"): turned by its arc, not as a picture.</summary>
    bool IsModel(int k) => k >= 0 && k < doc.Count && doc.Objects[k] is JsonObject o && (o["source"] as JsonObject)?["model"] is JsonObject;

    /// <summary>画面转 90°: the content turns clockwise under the arrow, which stays; the frame's
    /// width and height swap so that the whole picture still shows; the crop turns with it; the frames are taken again
    /// (the convergence measured again); one undo step. `by`: 90, 180 or 270 more (clockwise).</summary>
    internal async Task<bool> TurnPicture(int k, int by)
    {
        if (k < 0 || k >= doc.Count || doc.Objects[k] is not JsonObject) return false;
        if (!CanTurnPicture(k))
        {
            Status(IsModel(k) ? "3D 模型不按画面转：要换方向就改观看方向，或在“选弧线…”里改轴。"
                              : "这个对象不是从素材放上来的，画面不能在这里转。");
            return false;
        }
        int quarters = (int)Py.FloorMod(by / 90, 4);
        if (quarters == 0 || canvas.FrameOf(k) is not { } shown) return false;
        var d = doc;
        int structure = d.Structure;
        // on the disc at once (no waiting): the picture as it is, turned, in its frame with width
        // and height swapped; the engine takes the frames again behind it
        var info = d.Info(k);
        for (int i = 0; i < quarters; i++) pictures.HoldTurned(info);
        var held = quarters % 2 == 1 ? shown.With(w: shown.H, h: shown.W) : shown.Copy();
        canvas.Hold(k, held);
        if (k == canvas.Selected)
        {
            ShowPlace(held);
            preview.TurnShown(quarters);                              // the diffraction preview turns with it at once
        }
        if (turning.TryGetValue(k, out var busy) && busy.Doc == d && busy.Structure == structure)
        {
            // clicked again while the frames are still being taken: the turns are added up and done in one go
            turning[k] = busy with { More = (busy.More + quarters) % 4, Holds = busy.Holds + 1 };
            return true;
        }
        turning[k] = (d, structure, 0, 1);
        bool ok = false;
        try
        {
            ok = await TurnOnce(k, quarters);
            while (ok && d == doc && d.Structure == structure && turning.TryGetValue(k, out var q) && q.More != 0)
            {
                turning[k] = q with { More = 0 };
                ok = await TurnOnce(k, q.More);
            }
        }
        finally
        {
            int holds = turning.TryGetValue(k, out var e) ? e.Holds : 1;
            turning.Remove(k);
            if (d == doc && d.Structure == structure)
            {
                for (int i = 0; i < holds; i++) canvas.EndPending(k);
                pictures.EndTurned(k);
                canvas.Invalidate();
                if (k == canvas.Selected) RefreshInspector();
                Schedule(previewOnly: true);                          // the preview of the frames as they are now
            }
        }
        return ok;
    }

    /// <summary>Turns asked for while the frames of an object are being taken: (project, the order of its objects,
    /// quarter turns still to do, places held on the disc).</summary>
    readonly Dictionary<int, (HoloDocument Doc, int Structure, int More, int Holds)> turning = [];

    /// <summary>One request to the engine: the picture of object k `quarters` quarter turns further (clockwise).</summary>
    async Task<bool> TurnOnce(int k, int quarters)
    {
        if (k < 0 || k >= doc.Count || doc.Objects[k] is not JsonObject obj || doc.Frame(k) is not { } f) return false;
        var src = obj["source"] as JsonObject;
        int now = src?["turn"] is JsonNode t && Js.Py(t) is not null ? (int)Py.FloorMod((long)Js.Int(t), 360) : 0;
        int target = (int)Py.FloorMod(now + 90 * quarters, 360);
        if (doc.SourceOf(k) is { } source)
        {
            settings.LastTurn[StudioSettings.SourceKey(source)] = target;
            settings.Save();
        }
        string words = target switch { 0 => "原样", 90 => "顺时针转 90°", 180 => "转 180°", _ => "逆时针转 90°" };
        string note = $"画面方向改成了“{words}”：箭头没动，" + (quarters % 2 == 1 ? "宽高互换了。" : "宽高不变。") + "Ctrl+Z 撤销。";
        // the engine's turn_picture (one update_object: the size swapped, the crop turned, the frames taken again);
        // the same change made here for an engine that does not have that command
        Task<bool> Here()
        {
            var g = quarters % 2 == 1 ? f.With(w: f.H, h: f.W) : f.Copy();
            var changes = new JsonObject { ["turn"] = target, ["place"] = g.Place() };
            if (doc.Info(k).Crop is { } crop) changes["crop"] = new JsonArray(Geo.TurnCrop(crop, quarters)!.Select(v => (JsonNode?)v).ToArray());
            return Edit(k, changes, note: note, busy: "正在按新的画面方向重新取帧……");
        }
        return await Run("turn_picture", k, new JsonObject { ["index"] = k, ["by"] = quarters * 90 }, slow: true, note: note,
                         busy: "正在按新的画面方向重新取帧……", fallback: Here);
    }

    // ---- cropping ---------------------------------------------------------------------------------------------------
    /// <summary>Crop mode for object k (double-click, the menu, the panel's 裁剪…), once its whole picture is read.</summary>
    internal void StartCrop(int k)
    {
        if (k < 0 || k >= doc.Count) return;
        var info = doc.Info(k);
        if (info.Chart || info.FirstPath is null || info.Frame is null)
        {
            Status("这个对象没有可以裁剪的图片。");
            return;
        }
        var full = pictures.Full(info.FirstPath, info.FirstFrame);
        if (full is null)
        {
            Status("正在读整张图……");
            pendingCrop = (doc, k, info.FirstPath, info.FirstFrame);
            return;
        }
        if (full.Bitmap is null)
        {
            Status("读不出这张图，不能裁剪：" + (full.Problem ?? ""));
            return;
        }
        if (canvas.Selected != k) Select(k);
        canvas.StartCrop(k, canvas.FrameOf(k) ?? info.Frame, full, info.Crop);
        Status("裁剪：拖黄色的边和角改范围，拖中间移动，按住 Shift 拖角保持形状。");
    }

    (HoloDocument Doc, int Index, string Path, int? Frame)? pendingCrop;

    /// <summary>A whole picture arrived: crop mode starts if it was waiting for it.</summary>
    void CropPictureArrived()
    {
        if (pendingCrop is not { } p || p.Doc != doc) { pendingCrop = null; return; }
        if (pictures.Full(p.Path, p.Frame) is null) return;
        pendingCrop = null;
        StartCrop(p.Index);
    }

    /// <summary>Crop mode ends: the new crop and frame (the picture keeps its scale) go to the engine (Document.crop_to).</summary>
    internal async Task FinishCrop(bool keep)
    {
        if (!canvas.Cropping || canvas.CropIndex is not int k) return;
        if (!keep)
        {
            canvas.EndCrop();
            Status("取消了裁剪。");
            return;
        }
        var box = canvas.CropFractions().Select(v => Py.Round(Math.Min(Math.Max(v, 0.0), 1.0), 5)).ToArray();
        var f = canvas.CropFrame();
        canvas.EndCrop();
        bool full = box[0] <= 1e-4 && box[1] <= 1e-4 && box[2] >= 1 - 1e-4 && box[3] >= 1 - 1e-4;
        var old = k < doc.Count ? doc.Info(k).Crop : null;
        bool same = old is null ? full : !full && old.Zip(box).All(p => Math.Abs(p.First - p.Second) < 1e-9);
        if (same && canvas.FrameOf(k) is { } now && Math.Abs(now.W - f.W) < 1e-9 && Math.Abs(now.H - f.H) < 1e-9)
        {
            Status("裁剪没有变。");
            return;
        }
        var changes = new JsonObject { ["crop"] = full ? null : new JsonArray(box.Select(v => (JsonNode?)v).ToArray()), ["place"] = f.Place() };
        canvas.Hold(k, f);                                            // shown in its new frame until the engine answers
        await Edit(k, changes, pendingFor: k, note: "裁剪好了。Ctrl+Z 撤销。", busy: RedrawBusy(k, f, full ? null : box, recropped: !same));
    }

    /// <summary>恢复整张图: the whole first picture again, at the same scale, centred where the whole picture's middle is.</summary>
    internal async Task ClearCrop()
    {
        if (canvas.Selected is not int k || k >= doc.Count) return;
        var info = doc.Info(k);
        if (info.Crop is null || info.FirstPath is null || canvas.FrameOf(k) is not { } f) return;
        var full = pictures.Full(info.FirstPath, info.FirstFrame) ?? await WaitFull(info.FirstPath, info.FirstFrame);
        if (full is null || full.W == 0) { Status("读不出整张图。"); return; }
        var (x0, y0, x1, y1) = Pictures.CropBox(full.W, full.H, info.Crop, f.W / f.H);
        double s = f.W / Math.Max(x1 - x0, 1);
        double du = (full.W / 2.0 - (x0 + x1) / 2.0) * s, dv = -(full.H / 2.0 - (y0 + y1) / 2.0) * s;
        double w = full.W * s, h = full.H * s, lim = Math.Min(1.0, Geo.SizeLimits.Max / Math.Max(w, h));
        var at = f.ToDisc(du, dv);
        var g = f.With(cx: at.X, cy: at.Y, w: Py.Round(w * lim, 1), h: Py.Round(h * lim, 1));
        await Edit(k, new JsonObject { ["crop"] = null, ["place"] = g.Place() }, note: "恢复了整张图。", busy: RedrawBusy(k, g, null, recropped: true));
    }

    /// <summary>原图比例: the object in the shape of the part of its picture it shows, its area kept.</summary>
    internal async Task ResetAspect()
    {
        if (canvas.Selected is not int k || k >= doc.Count) return;
        var info = doc.Info(k);
        if (info.FirstPath is null || canvas.FrameOf(k) is not { } f) return;
        var full = pictures.Full(info.FirstPath, info.FirstFrame) ?? await WaitFull(info.FirstPath, info.FirstFrame);
        if (full is null || full.W == 0 || full.H == 0) { Status("读不出整张图，量不出原图比例。"); return; }
        var crop = info.Crop ?? [0, 0, 1, 1];
        double a = (crop[2] - crop[0]) * full.W / Math.Max((crop[3] - crop[1]) * full.H, 1e-6);
        double area = f.W * f.H, w = Math.Sqrt(area * a), h = Math.Sqrt(area / a), lim = Math.Min(1.0, Geo.SizeLimits.Max / Math.Max(w, h));
        var g = f.With(w: Py.Round(w * lim, 1), h: Py.Round(h * lim, 1));
        if (Math.Abs(g.W - f.W) < 0.05 && Math.Abs(g.H - f.H) < 0.05) { Status("已经是原图比例。"); return; }
        PutFrame(k, g, keepEffect: false);
    }

    async Task<Pictures.FullPicture?> WaitFull(string path, int? frame)
    {
        for (int i = 0; i < 400; i++)
        {
            await Task.Delay(25);
            if (pictures.Full(path, frame) is { } f) return f;
        }
        return null;
    }

    /// <summary>铺满全盘: as big as the recordable ring, in the middle.</summary>
    void WholeDisc()
    {
        if (canvas.Selected is not int k || canvas.FrameOf(k) is not { } f) return;
        double side = Math.Ceiling(2 * canvas.Ring.Outer), a = f.W / f.H;
        var (w, h) = a >= 1 ? (side, side / a) : (side * a, side);
        PutFrame(k, f.With(cx: 0, cy: 0, w: Math.Min(130.0, Py.Round(w, 1)), h: Math.Min(130.0, Py.Round(h, 1))), keepEffect: false);
    }

    // ---- the right-click menu ------------------------------------------------------------------------------------
    readonly ContextMenuStrip context = new();

    internal void ShowContextMenu(int? k, Point screen, double x, double y)
    {
        context.Items.Clear();
        if (k is int i && i < doc.Count)
        {
            var info = doc.Info(i);
            var turn = new ToolStripMenuItem("画面转 90°", null, (_, _) => _ = TurnPicture(i, 90)) { Enabled = CanTurnPicture(i) };
            if (!CanTurnPicture(i)) turn.ToolTipText = TurnWhyNot(i);
            context.Items.Add(turn);
            context.Items.Add(new ToolStripMenuItem("裁剪…", null, (_, _) => StartCrop(i)) { Enabled = !info.Chart && info.FirstPath is not null });
            context.Items.Add(new ToolStripMenuItem("恢复整张图", null, (_, _) => _ = ClearCrop()) { Enabled = info.Crop is not null });
            context.Items.Add(new ToolStripMenuItem("按原图比例", null, (_, _) => _ = ResetAspect()) { Enabled = info.FirstPath is not null });
            context.Items.Add(new ToolStripSeparator());
            foreach (int slot in new[] { 12, 3, 6, 9 })
            {
                int s = slot;
                context.Items.Add(new ToolStripMenuItem($"放到 {s} 点钟", null, (_, _) => ToSlot(i, s)));
            }
            context.Items.Add(new ToolStripSeparator());
            context.Items.Add(new ToolStripMenuItem("复制一份", null, (_, _) => _ = Duplicate()) { ShortcutKeyDisplayString = "Ctrl+D" });
            // the same words, the same way round, as the list's buttons (上移 = earlier in the list, drawn below)
            context.Items.Add(new ToolStripMenuItem("上移", null, (_, _) => _ = MoveOrder(-1)));
            context.Items.Add(new ToolStripMenuItem("下移", null, (_, _) => _ = MoveOrder(1)));
            context.Items.Add(new ToolStripMenuItem("删除", null, (_, _) => _ = DeleteSelected()) { ShortcutKeyDisplayString = "Delete" });
        }
        else
        {
            var put = new ToolStripMenuItem("把素材放到这里");
            foreach (var m in shelf.Materials.Take(30))
            {
                var mat = m;
                put.DropDownItems.Add(new ToolStripMenuItem(mat.Name, null, (_, _) => _ = PlaceMaterial(mat, new PointF((float)x, (float)y))));
            }
            put.Enabled = put.DropDownItems.Count > 0;
            context.Items.Add(put);
            context.Items.Add(new ToolStripMenuItem("导入素材…", null, (_, _) => LayoutUi.Run(this, ImportMaterial)));
            context.Items.Add(new ToolStripMenuItem("整盘", null, (_, _) => canvas.FitDisc()));
        }
        ContextShown?.Invoke(context);
        if (!Quiet) context.Show(screen);
    }

    /// <summary>The right-click menu about to be shown (also when Quiet, where it is not shown).</summary>
    internal event Action<ContextMenuStrip>? ContextShown;

    // ---- automatic adjustments --------------------------------------------------------------------------------------
    /// <summary>自动拉亮 (server.Editor.auto_adjust): the engine works the numbers out; one undo step.</summary>
    internal Task<bool> AutoAdjust(int k) =>
        Run("auto_adjust", k, new JsonObject { ["index"] = k }, slow: false, busy: "正在算自动拉亮……",
            note: "自动拉亮了这幅图，改的是调色里的曝光和阴影。Ctrl+Z 撤销。", unchanged: "自动拉亮：这幅图不需要。");

    /// <summary>缩小 / 放宽取帧范围 (server.Editor.auto_span): the frames taken again from a stretch of the material
    /// that suits the effect; one undo step.</summary>
    internal Task<bool> AutoSpan(int k) =>
        Run("auto_span", k, new JsonObject { ["index"] = k }, slow: true, busy: "正在重新取帧……", unchanged: "取帧范围已经合适，不用改。");

    // ---- after any change ---------------------------------------------------------------------------------------------
    /// <summary>After any change: the disc, the list, the panel, the title, the commands, the background work (note:
    /// the status bar describes the selected object; false when it says what just happened).</summary>
    void AfterChange(bool note = true)
    {
        if (InvokeRequired)
        {
            BeginInvoke(() => AfterChange(note));
            return;
        }
        try
        {
            canvas.Reload(keepPending: true);
            FillList();
            RefreshInspector();
            if (note) ObjectNote();
            Text = (doc.Dirty ? "● " : "") + $"{doc.Title} — {AppName}";
            UpdateCommands();
            Schedule();
        }
        catch (Exception e) { Fault(e); }
    }

    /// <summary>Menus and buttons as the project and the selection allow.</summary>
    void UpdateCommands()
    {
        undoItem.Enabled = undoButton.Enabled = doc.CanUndo;
        redoItem.Enabled = redoButton.Enabled = doc.CanRedo;
        bool sel = canvas.Selected is int k && k < doc.Count;
        deleteItem.Enabled = duplicateItem.Enabled = upItem.Enabled = downItem.Enabled = sel;
        var info = sel ? doc.Info(canvas.Selected!.Value) : null;
        turnItem.Enabled = Selected is int ts && CanTurnPicture(ts);
        cropItem.Enabled = info is { Chart: false, FirstPath: not null };
        uncropItem.Enabled = info?.Crop is not null;
        aspectItem.Enabled = info?.FirstPath is not null;
    }

    void FillList()
    {
        syncingList = true;
        try
        {
            list.BeginUpdate();
            list.Items.Clear();
            foreach (var o in doc.Infos())
                list.Items.Add(new ListViewItem([o.Name, Lang.T(o.Effect), Lang.T(o.Where)], levels.TryGetValue(o.Index, out var l) && l == "error" ? "error" : "none"));
            if (canvas.Selected is int k && k < list.Items.Count)
            {
                list.Items[k].Selected = true;
                list.Items[k].EnsureVisible();
            }
            // each column as wide as its widest entry (or its title)
            foreach (ColumnHeader c in list.Columns)
            {
                int w = TextRenderer.MeasureText(c.Text, list.Font).Width;
                foreach (ListViewItem item in list.Items)
                    w = Math.Max(w, TextRenderer.MeasureText(item.SubItems[c.Index].Text, list.Font).Width);
                c.Width = w + LayoutUi.Px(list, c.Index == 0 ? 30 : 14);
            }
        }
        finally
        {
            list.EndUpdate();
            syncingList = false;
        }
    }

    void SyncList()
    {
        syncingList = true;
        try
        {
            list.SelectedIndices.Clear();
            if (canvas.Selected is int k && k < list.Items.Count)
            {
                list.Items[k].Selected = true;
                list.Items[k].EnsureVisible();
            }
        }
        finally { syncingList = false; }
    }

    /// <summary>The selection changed (the disc, the list, a dialog): list, panel, commands, status, background.</summary>
    void SelectionMoved()
    {
        SyncList();
        EndTrials();
        RefreshInspector();
        ObjectNote();
        UpdateCommands();
        Schedule();
    }

    void OnDragging(int index, Frame f, string mode)
    {
        Status(mode == "arrow" ? Geo.FacingNote(f) : FrameText(index, f));
        if ((DateTime.Now - lastPanelUpdate).TotalMilliseconds < 80) return;        // the panel at most every 80 ms
        lastPanelUpdate = DateTime.Now;
        if (index == canvas.Selected) ShowPlace(f);
    }

    string FrameText(int k, Frame f) =>
        k < doc.Count ? $"{doc.Name(k)}：中心 X {Py.Fixed(f.CX, 1)}、Y {Py.Fixed(f.CY, 1)} mm，{Py.Fixed(f.W, 1)} × {Py.Fixed(f.H, 1)} mm，箭头 {Py.Fixed(f.Arrow, 1)}°。" : "";

    void ObjectNote()
    {
        // a selected object: its numbers are in the panel's 位置、大小、观看方向 boxes (FrameText only while dragging)
        if (canvas.Selected is int k && k < doc.Count && canvas.FrameOf(k) is not null) Status("");
        else if (doc.Count == 0) Status("空工程。先导入素材，或按 Ctrl+O 打开已有的工程。");
        else Status("点盘面上的图选中它。");
    }
}
