using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using DiscDiffractStudio.Engine;
using DiscDiffractStudio.Model;
using DiscDiffractStudio.Ui;

namespace DiscDiffractStudio;

/// <summary>What the engine works out in the background: changes made
/// within 16 ms are asked about once; each kind of request has a key, so only the newest of a kind is worked out;
/// answers for an older revision, another object or another project are dropped. The diffraction preview is drawn
/// here in the window from a kit the engine gives once per object (see the end of this file). Nothing here ever
/// waits on the window's thread.</summary>
public sealed partial class MainForm
{
    readonly System.Windows.Forms.Timer bgTimer = new() { Interval = 16 };
    bool bgAll = true;
    Dictionary<int, string> levels = [];
    // for the checks: the object list's mark, and whether the last project check said `code` about object `name`
    internal string? LevelOf(int k) => levels.TryGetValue(k, out var l) ? l : null;
    internal bool Flagged(string name, string code) =>
        (lastIssues ?? []).OfType<JsonObject>().Any(i => Js.Py(i["object"]) as string == name && Js.Py(i["code"]) as string == code);
    /// <summary>Whether the last project check said `code` about the project itself (no object), for the checks.</summary>
    internal bool ProjectFlagged(string code) =>
        (lastIssues ?? []).OfType<JsonObject>().Any(i => Js.Py(i["object"]) is null && Js.Py(i["code"]) as string == code);
    /// <summary>The messages of the project check about object k (every level), for the checks.</summary>
    internal IEnumerable<string> HintTexts(int k) =>
        k < 0 || k >= doc.Count ? [] :
        (lastIssues ?? []).OfType<JsonObject>().Where(i => Js.Py(i["object"]) as string == doc.Info(k).Name)
                          .Select(i => Js.Py(i["message"]) as string ?? "");
    IReadOnlyList<HintRow>? lastHints;
    (HoloDocument Doc, int Index)? hintsFor;
    (HoloDocument Doc, int Index)? previewFor;
    long issuesRev = -1;
    bool? hintsKnown;
    JsonArray? lastIssues;

    /// <summary>Something changed: ask the engine again in 16 ms (everything, or only the preview: the pose sliders).</summary>
    internal void Schedule(bool previewOnly = false)
    {
        if (!previewOnly) bgAll = true;
        if (!bgTimer.Enabled) bgTimer.Start();
    }

    internal int BackgroundRounds { get; private set; }

    void BackgroundTick()
    {
        bgTimer.Stop();
        if (IsDisposed) return;
        BackgroundRounds++;
        var d = doc;
        int rev = d.Revision;
        int? k = canvas.Selected is int s && s < d.Count ? s : null;
        bool all = bgAll;
        bgAll = false;
        if (all) _ = AskIssues(d, rev);
        if (all) UpdateRows(d);
        if (k is int i)
        {
            if (all) _ = AskHints(d, i);
        }
        else hintsFor = null;
        UpdatePreview();
        _ = Prefetch();
    }

    static bool Unknown(EngineError e) => e.Message.Contains("不认识", StringComparison.Ordinal);

    // ---- 管住纠错字节: where the solved rows go (engine "po_rows", holo/overlay.py), laid over the disc -------------------
    string? rowsKey;
    internal int RowsAnswers { get; private set; }
    static readonly string[] PlaceKeys = ["slot", "center_mm", "size_mm", "radius_mm", "rotation", "drawn_for", "arrow_deg", "cell_mm"];

    /// <summary>Only where the pictures are matters: asked again when a picture moves, turns or changes size, or the
    /// calibration changes; switched off, the overlay goes.</summary>
    void UpdateRows(HoloDocument d)
    {
        bool on = Js.Truthy((d.Data["writing"] as JsonObject)?["steer_po"]);
        if (!on)
        {
            if (rowsKey is not null)
            {
                rowsKey = null;
                canvas.SetRows(null, 0);
                rowsNote.Text = "";
                rowsNote.Visible = false;
            }
            return;
        }
        string key = (d.Data["calibration"]?.ToJsonString() ?? "") + "|" + d.Path + "|"
                     + string.Join(";", d.Objects.OfType<JsonObject>().Select(o => string.Join(",", PlaceKeys.Select(k => o[k]?.ToJsonString() ?? ""))));
        if (key == rowsKey) return;
        rowsKey = key;
        _ = AskRows(d, key);
    }

    async Task AskRows(HoloDocument d, string key)
    {
        try
        {
            var a = await engine.AskAsync("po_rows", Args(d, new JsonObject { ["px"] = 600 }), "po_rows");
            if (d != doc || a.Stale || key != rowsKey || a.Result is not JsonObject r) return;
            byte[] png = Convert.FromBase64String(Js.Py(r["png"]) as string ?? "");
            Bitmap bmp;
            using (var ms = new MemoryStream(png))
            using (var read = new Bitmap(ms))
                bmp = new Bitmap(read);
            canvas.SetRows(bmp, Ui.Reply.D(r["extent_mm"]) ?? 60.0);
            rowsNote.Text = Js.Py(r["hint"]) as string ?? "";
            rowsNote.Visible = rowsNote.Text.Length > 0;
            RowsAnswers++;
        }
        catch (EngineSuperseded) { }
        catch (EngineError e)
        {
            if (d == doc && key == rowsKey)
            {
                rowsNote.Text = "解出来的字节放在哪里算不出来：" + e.Message;
                rowsNote.Visible = true;
            }
        }
        catch (Exception e) { Fault(e); }
    }

    // ---- the project check: marks in the list and on the disc -----------------------------------------------------
    async Task AskIssues(HoloDocument d, int rev)
    {
        try
        {
            var a = await engine.AskAsync("issues", Args(d), "issues");
            if (d != doc || a.Stale || a.Result is not JsonObject r) return;
            long answerRev = a.Rev ?? rev;
            if (answerRev < issuesRev) return;                     // never back to an older state
            issuesRev = answerRev;
            var issues = r["issues"] as JsonArray ?? [];
            lastIssues = (JsonArray)issues.DeepClone();
            var names = Enumerable.Range(0, d.Count).Select(d.Name).ToList();
            var got = new Dictionary<int, string>();
            if (r["levels"] is JsonObject lv)
            {
                foreach (var (key, v) in lv)
                    if (int.TryParse(key, out int k) && Js.Py(v) is string level) got[k] = level;
            }
            else
            {
                foreach (var i in issues.OfType<JsonObject>())
                {
                    string? level = Js.Py(i["level"]) as string;
                    int k = names.IndexOf(Js.Py(i["object"]) as string ?? "\u0000");
                    if (k < 0 || level is not ("error" or "experimental")) continue;
                    if (level == "error" || !got.ContainsKey(k)) got[k] = level;
                }
            }
            if (!got.OrderBy(p => p.Key).SequenceEqual(levels.OrderBy(p => p.Key)))
            {
                levels = got;
                FillList();
                canvas.Invalidate();
            }
            var errors = issues.OfType<JsonObject>().Where(i => Js.Py(i["level"]) as string == "error").ToList();
            if (errors.Count > 0 && canvas.Selected is null && d.Count > 0)
                Status($"有 {errors.Count} 处错误，生成 ISO 前要改：" + Plain(Js.Py(errors[0]["message"]) as string ?? ""));
            if (hintsKnown == false && hintsFor is { } h && h.Doc == d && canvas.Selected == h.Index) ShowFallbackHints(d, h.Index);
        }
        catch (EngineSuperseded) { }
        catch (EngineError) { }
        catch (Exception e) { Fault(e); }
    }

    // ---- the hint list ------------------------------------------------------------------------------------------------
    async Task AskHints(HoloDocument d, int k)
    {
        bool same = hintsFor is { } h && h.Doc == d && h.Index == k;
        hintList.Pending(newObject: !same);
        hintsFor = (d, k);
        if (hintsKnown == false)
        {
            ShowFallbackHints(d, k);
            return;
        }
        try
        {
            var a = await engine.AskAsync("hints", Args(d, new JsonObject { ["index"] = k }), $"hints:{k}");
            if (d != doc || canvas.Selected != k || a.Stale || a.Result is not JsonObject r) return;
            hintsKnown = true;
            var rows = (r["rows"] as JsonArray ?? []).OfType<JsonObject>()
                .Select(o => new HintRow(Js.Py(o["level"]) as string ?? "grey", Js.Py(o["text"]) as string ?? "", Js.Py(o["detail"]) as string ?? "", o["action"]?.DeepClone())
                {
                    Colour = Js.Py(o["colour"]) as string,
                    Items = (o["items"] as JsonArray ?? []).OfType<JsonObject>()
                            .Select(it => new HintItem(Js.Py(it["text"]) as string ?? "", it["action"]?.DeepClone())).ToList(),
                })
                .Where(x => x.Text.Length > 0).ToList();
            lastHints = rows;
            hintList.SetRows(rows);
        }
        catch (EngineSuperseded) { }
        catch (EngineError e) when (Unknown(e))
        {
            hintsKnown = false;
            if (d == doc && canvas.Selected == k) ShowFallbackHints(d, k);
        }
        catch (EngineError e)
        {
            if (d == doc && canvas.Selected == k) hintList.SetRows([new HintRow("info", "这幅图没法检查", Plain(e.Message), null)]);
        }
        catch (Exception e) { Fault(e); }
    }

    /// <summary>Until the engine has its hint rows: the project check alone, said plainly (errors first, the rest in one
    /// grey row; the engine's own words only in the details).</summary>
    void ShowFallbackHints(HoloDocument d, int k)
    {
        if (k >= d.Count) return;
        string name = d.Name(k);
        var mine = (lastIssues ?? []).OfType<JsonObject>().Where(i => Js.Py(i["object"]) as string == name && Js.Py(i["code"]) as string != "viewing").ToList();
        if (lastIssues is null)
        {
            hintList.SetRows([new HintRow("info", "正在检查……", "", null)]);
            return;
        }
        var rows = new List<HintRow>();
        var errors = mine.Where(i => Js.Py(i["level"]) as string == "error").ToList();
        foreach (var e in errors.Take(3)) rows.Add(new HintRow("error", "这幅图有错误，生成 ISO 前要改", Plain(Js.Py(e["message"]) as string ?? ""), null));
        // only errors: the other messages of the check are not hints
        if (rows.Count == 0) rows.Add(new HintRow("ok", "检查都通过了", "", null));
        lastHints = rows;
        hintList.SetRows(rows);
    }

    /// <summary>Text from the engine with file paths taken out.</summary>
    static string Plain(string s) => Regex.Replace(s, @"[A-Za-z]:[\\/][^\s，。；：）)]*", "某个文件");

    /// <summary>A hint row's button (each wired to what already exists, each undoable).</summary>
    async Task RunHintAction(HintRow row)
    {
        if (canvas.Selected is not int k || k >= doc.Count) return;
        var act = row.Action;
        var o = act as JsonObject;
        string? name = act is JsonValue v && v.TryGetValue(out string? s) ? s
            : o is not null ? (Js.Py(o["cmd"]) ?? Js.Py(o["kind"]) ?? Js.Py(o["action"]) ?? Js.Py(o["id"])) as string : null;
        try
        {
            if (o?["changes"] is JsonObject changes && name is null or "update_object")
            {
                bool slow = o["slow"] is JsonNode sl && Js.Truthy(sl);
                await Edit(k, (JsonObject)changes.DeepClone(), note: $"{row.ButtonText ?? "改"}：好了。Ctrl+Z 撤销。",
                           busy: slow ? "正在重新取帧、生成对象……" : null);
                return;
            }
            if (o?["arrow_deg"] is JsonNode an && Js.Py(an) is not null)
            {
                PutArrow(Js.Float(an));
                return;
            }
            if (o?["slot"] is JsonNode sn && Js.Py(sn) is not null)
            {
                ToSlot(k, (int)Js.Int(sn));
                return;
            }
            switch (name ?? row.ButtonText)
            {
                case "auto_adjust" or "brighten" or "自动拉亮":
                    await AutoAdjust(k);
                    break;
                case "auto_span" or "narrow_span" or "widen_span" or "缩小取帧范围" or "放宽取帧范围":
                    await AutoSpan(k);
                    break;
                case "converge_auto" or "auto_converge" or "自动会聚":
                    await Edit(k, new JsonObject { ["converge"] = "auto" }, note: "自动会聚好了。Ctrl+Z 撤销。", busy: "正在自动会聚……");
                    break;
                case "period_standard" or "standard" or "改回标准":
                    await Edit(k, new JsonObject { ["period_range"] = "standard" }, note: "载波范围改回了标准。Ctrl+Z 撤销。", busy: "正在按标准载波重新生成……");
                    break;
                case "slot12" or "to_12" or "放到 12 点":
                    ToSlot(k, 12);
                    break;
                case "face" or "align" or "facing" or "对准":
                    if (canvas.FrameOf(k) is { } f)
                    {
                        var kind = Geo.KindOf(f.CX, f.CY, f.Arrow);
                        var cands = Geo.BestArrows(f.CX, f.CY).Skip(1).Where(b => Geo.KindOf(f.CX, f.CY, b.Angle) == kind).ToList();
                        if (cands.Count > 0) PutArrow(cands.MinBy(b => Math.Abs(Geo.Wrap180(b.Angle - f.Arrow))).Angle);
                    }
                    break;
                default:
                    Status($"这一步没做成：{row.ButtonText ?? name}");
                    break;
            }
        }
        catch (Exception e) { Fault(e); }
    }

    // ---- the diffraction preview: drawn here, at once, from the engine's kit (Model/PreviewKit.cs) ------------------------
    // The engine is asked once per object and geometry (its place, size, frames, effect ...) for a kit; every change
    // of the adjustments, the brightness and the pose is drawn from the kit in the window, while the slider moves
    // (no 正在计算, nothing about the picture waits).
    const int KitsKept = 10;
    readonly Dictionary<string, PreviewKit> kits = [];
    readonly LinkedList<string> kitOrder = new();
    readonly HashSet<string> kitFixedTone = [];                  // objects whose kit holds only for the adjustments it was made with
    string? kitAsked;
    int kitEpoch;
    long kitWaitSince;
    (PreviewKit Kit, PreviewKit.Tone Tone, double Turn, double Tilt, double Spin, long Seq, HoloDocument Doc, int Index)? composeNext;
    bool composing;
    long composeSeq, composeShown;

    int PreviewSize => Math.Clamp(LayoutUi.Px(this, 220), 160, 330);

    /// <summary>What the kit of object k is made from, as far as the window can tell: the object without its
    /// adjustments and brightness, the calibration, where the project's files are. `tone`: the adjustments as text.</summary>
    string? KitSignature(HoloDocument d, int k, out string tone)
    {
        tone = "";
        if (k < 0 || k >= d.Count || d.Objects[k] is not JsonObject o) return null;
        var plain = (JsonObject)o.DeepClone();
        plain.Remove("adjust");
        plain.Remove("brightness");
        tone = PyJson.Dumps(d.Data["adjust"], null) + "&" + PyJson.Dumps(o["adjust"], null) + "&" + PyJson.Dumps(o["brightness"], null);
        return string.Join("|", PyJson.Dumps(plain, null), d.Data["calibration"]?.ToJsonString() ?? "null",
                           PyJson.Dumps(d.Data["viewing"], null), d.Base, PreviewSize, kitEpoch);
    }

    /// <summary>The adjustments object k is shown with now: those being tried with a slider, else the project's.</summary>
    PreviewKit.Tone ToneOf(HoloDocument d, int k)
    {
        var info = d.Info(k);
        var t = pictures.CurrentTrial;
        bool mine = t is not null && (t.Index is null || t.Index == k);
        JsonNode? all = mine && t!.OverrideProject ? t.ProjectAdjust : info.AdjustAll;
        JsonNode? own = mine && t!.Index is not null && t.OverrideOwn ? t.OwnAdjust : info.OwnAdjust;
        double brightness = mine && t!.Index is not null && t.Brightness is double b ? b : info.Brightness;
        return new PreviewKit.Tone(all?.DeepClone(), own?.DeepClone(), brightness);
    }

    /// <summary>The kits are forgotten (another project, files that may have changed).</summary>
    void ForgetKits()
    {
        kits.Clear();
        kitOrder.Clear();
        kitFixedTone.Clear();
        prefetchFailed.Clear();
        kitOfIndex.Clear();
        kitAsked = null;
        kitEpoch++;
    }

    /// <summary>Draw the preview of the selected object as it is now (its kit is asked for when it is not here yet;
    /// the picture shown stays until then).</summary>
    internal void UpdatePreview()
    {
        if (IsDisposed) return;
        var d = doc;
        if (canvas.Selected is not int k || k >= d.Count)
        {
            composeSeq++;
            composeNext = null;
            preview.Blank();
            preview.OfferSpin(0, 0);
            previewFor = null;
            return;
        }
        if (KitSignature(d, k, out string tone) is not string plain)
        {
            preview.Blank("这个对象没有预览。");
            return;
        }
        // 画面转 90° under way: the preview shown is already turned; the exact one comes with the new frames
        if (turning.TryGetValue(k, out var turn) && turn.Doc == d) return;
        string key = kitFixedTone.Contains(plain) ? plain + "#" + tone : plain;
        if (kits.TryGetValue(key, out var kit))
        {
            kitOrder.Remove(key);
            kitOrder.AddFirst(key);
            preview.Waiting(false);
            preview.OfferSpin(kit.SpinMin, kit.SpinMax);         // parts looked at with the disc turned in its own plane
            composeNext = (kit, ToneOf(d, k), preview.Turn, preview.Tilt, preview.Spin, ++composeSeq, d, k);
            if (!composing) _ = Compose();
            return;
        }
        // another object: its old picture would mislead; the same object changed: the old one stays until the new
        if (previewFor is not { } pf || pf.Doc != d || pf.Index != k) preview.Blank("");
        if (kitAsked != key) _ = AskKit(d, k, plain, key);
    }

    async Task AskKit(HoloDocument d, int k, string plain, string key)
    {
        kitAsked = key;
        kitWaitSince = Environment.TickCount64;
        _ = ShowWaiting(key);
        try
        {
            var a = await engine.AskAsync("preview_kit", Args(d, new JsonObject { ["index"] = k, ["size"] = PreviewSize }), $"kit:{k}");
            if (d != doc) return;
            if (a.Stale || a.Result is not JsonObject r)
            {
                // overtaken inside the engine: asked again, never left waiting for an answer that will not come
                if (kitAsked == key)
                {
                    kitAsked = null;
                    Schedule(previewOnly: true);
                }
                return;
            }
            var kit = await Task.Run(() => PreviewKit.Parse(r));
            if (d != doc) return;
            StoreKit(d, k, plain, key, kit);
            if (kitAsked == key) kitAsked = null;
            UpdatePreview();
        }
        catch (EngineSuperseded) { }
        catch (EngineError e)
        {
            if (kitAsked == key) kitAsked = null;
            if (d == doc && canvas.Selected == k) preview.Blank("预览算不出来：" + Plain(e.Message));
        }
        catch (FormatException e)
        {
            if (kitAsked == key) kitAsked = null;
            if (d == doc && canvas.Selected == k) preview.Blank("预览算不出来：" + e.Message);
        }
        catch (Exception e)
        {
            if (kitAsked == key) kitAsked = null;
            Fault(e);
        }
    }

    void StoreKit(HoloDocument d, int k, string plain, string key, PreviewKit kit)
    {
        string store = key;
        if (!kit.FollowsTone && !kitFixedTone.Contains(plain))
        {
            // this object's kit holds only for the adjustments it was made with: kept under those
            kitFixedTone.Add(plain);
            KitSignature(d, k, out string tone);
            store = plain + "#" + tone;
        }
        // the kit this object had before its place, size or frames changed is of no use any more
        if (kitOfIndex.TryGetValue(k, out string? before) && before != store && kits.Remove(before)) kitOrder.Remove(before);
        kitOfIndex[k] = store;
        kits[store] = kit;
        kitOrder.Remove(store);
        kitOrder.AddFirst(store);
        while (kitOrder.Count > KitsKept)
        {
            kits.Remove(kitOrder.Last!.Value);
            kitOrder.RemoveLast();
        }
        if (canvas.Selected == k && d == doc) RefreshBigSelected();     // 大图 needs the kit's numbers
    }

    readonly Dictionary<int, string> kitOfIndex = [];

    bool prefetching;
    readonly HashSet<string> prefetchFailed = [];

    /// <summary>The kits of the other objects are fetched behind the scenes, one at a time (the engine takes them
    /// after everything else), so that choosing any object shows its preview at once.</summary>
    async Task Prefetch()
    {
        if (prefetching) return;
        prefetching = true;
        try
        {
            var d = doc;
            for (int round = 0; round < 12 && d == doc && !IsDisposed; round++)
            {
                int? next = null;
                string plain = "", key = "";
                for (int k = 0; k < d.Count && k < KitsKept - 2; k++)
                {
                    if (k == canvas.Selected || KitSignature(d, k, out string tone) is not string p) continue;
                    string kk = kitFixedTone.Contains(p) ? p + "#" + tone : p;
                    if (kits.ContainsKey(kk) || prefetchFailed.Contains(kk)) continue;
                    (next, plain, key) = (k, p, kk);
                    break;
                }
                if (next is not int i) break;
                try
                {
                    var a = await engine.AskAsync("preview_kit", Args(d, new JsonObject { ["index"] = i, ["size"] = PreviewSize, ["prefetch"] = true }), "kit:pre");
                    if (d != doc) return;
                    if (a.Stale || a.Result is not JsonObject r) { prefetchFailed.Add(key); continue; }
                    var kit = await Task.Run(() => PreviewKit.Parse(r));
                    if (d != doc) return;
                    StoreKit(d, i, plain, key, kit);
                }
                catch (EngineSuperseded) { return; }
                catch (EngineError) { prefetchFailed.Add(key); }
                catch (FormatException) { prefetchFailed.Add(key); }
            }
        }
        catch (Exception e) { Fault(e); }
        finally { prefetching = false; }
    }

    /// <summary>Only when the engine takes really long over a kit (a first import of a long video, a very large
    /// picture) the panel says so; the picture shown stays meanwhile.</summary>
    async Task ShowWaiting(string key)
    {
        await Task.Delay(1500);
        if (!IsDisposed && kitAsked == key) preview.Waiting(true);
    }

    /// <summary>The newest picture asked for is worked out on a pool thread (a few ms); the ones in between are skipped.</summary>
    async Task Compose()
    {
        composing = true;
        try
        {
            while (composeNext is { } job)
            {
                composeNext = null;
                var (left, right) = await Task.Run(() => job.Kit.Picture(job.Tone, job.Turn, job.Tilt, job.Spin));
                if (IsDisposed || job.Doc != doc || canvas.Selected != job.Index || job.Seq < composeShown)
                {
                    left.Dispose();
                    right.Dispose();
                    continue;
                }
                preview.ShowImages(left, right, coarse: false);
                previewFor = (job.Doc, job.Index);
                composeShown = job.Seq;
                PreviewShown?.Invoke("fine", job.Seq);
            }
        }
        catch (Exception e) { Fault(e); }
        finally { composing = false; }
    }

    /// <summary>A preview was shown (quality, sequence number).</summary>
    internal event Action<string, long>? PreviewShown;

    /// <summary>No picture is being worked out and none is waited for.</summary>
    internal bool PreviewIdle => !composing && composeNext is null && kitAsked is null;

    /// <summary>The kit of the selected object, when it is here.</summary>
    internal PreviewKit? SelectedKit
    {
        get
        {
            if (canvas.Selected is not int k || KitSignature(doc, k, out string tone) is not string plain) return null;
            return kits.TryGetValue(kitFixedTone.Contains(plain) ? plain + "#" + tone : plain, out var kit) ? kit : null;
        }
    }

    internal PreviewKit.Tone SelectedTone => ToneOf(doc, canvas.Selected ?? 0);
}
