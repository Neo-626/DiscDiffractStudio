using System.Text.Json.Nodes;
using DiscDiffractStudio.Model;

namespace DiscDiffractStudio.Ui;

/// <summary>The picture adjustments of one layer (the object's own, or the project's for every object): the ten basic
/// sliders, the curve, the eight colour bands (分色调整), 重置 and, for an object, 自动拉亮. Dragging says the
/// adjustments at every step (Live: the disc shows them through the look-up table);
/// letting go, typing or a double-click says them once more (Commit: written into the project).</summary>
public sealed class AdjustPanel : VerticalStack
{
    static readonly (string Key, string Name, double Lo, double Hi, double Step, int Decimals)[] Basic =
    [
        ("exposure", "曝光 / EV", -4, 4, 0.05, 2), ("contrast", "对比度", -100, 100, 1, 0), ("highlights", "高光", -100, 100, 1, 0),
        ("shadows", "阴影", -100, 100, 1, 0), ("whites", "白色", -100, 100, 1, 0), ("blacks", "黑色", -100, 100, 1, 0),
        ("temperature", "色温", -100, 100, 1, 0), ("tint", "色调", -100, 100, 1, 0), ("vibrance", "鲜艳度", -100, 100, 1, 0),
        ("saturation", "饱和度", -100, 100, 1, 0),
    ];
    static readonly (string Key, string Name)[] Curves = [("linear", "线性"), ("medium", "中对比"), ("strong", "强对比")];
    static readonly (string Key, string Name)[] Tabs = [("hue", "色相"), ("saturation", "饱和度"), ("luminance", "明亮度")];

    readonly Dictionary<string, AdjustmentSlider> sliders = [];
    readonly Dictionary<string, AdjustmentSlider> bands = [];
    readonly ComboBox curve = new QuietComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Margin = new Padding(0, 0, 0, 4) };
    readonly CheckBox hslOpen = new() { Text = "分色调整", AutoSize = true, Margin = new Padding(0, 6, 0, 2) };
    readonly VerticalStack hslBox = new() { Visible = false, BackColor = Theme.Card };
    readonly RadioButton[] tabs;
    readonly Label note = new() { AutoSize = true, ForeColor = Theme.Muted, Margin = new Padding(0, 6, 0, 2) };
    readonly Dictionary<string, Dictionary<string, double>> hsl = [];
    JsonNode? current;
    string tab = "luminance";
    bool loading;

    public Button? AutoButton { get; }
    public Button ResetButton { get; }
    public event Action<JsonObject?>? Live;
    public event Action<JsonObject?>? Commit;

    public AdjustPanel(bool forObject, Action? auto)
    {
        BackColor = Theme.Card;
        foreach (var (key, name, lo, hi, step, dec) in Basic)
        {
            var s = new AdjustmentSlider(key, name, lo, hi, step, dec);
            s.Live += (_, _) => { if (!loading) Live?.Invoke(Now()); };
            s.Commit += (_, _) => { if (!loading) Commit?.Invoke(Now()); };
            sliders[key] = s;
            Controls.Add(s);
        }
        Controls.Add(new Label { Text = "曲线", AutoSize = true, ForeColor = Theme.Muted, Margin = new Padding(0, 6, 0, 3) });
        foreach (var (_, name) in Curves) curve.Items.Add(name);
        curve.SelectedIndex = 0;
        curve.SelectionChangeCommitted += (_, _) =>
        {
            if (loading) return;
            var now = Now();
            Live?.Invoke(now);
            Commit?.Invoke(now);
        };
        Controls.Add(curve);
        Controls.Add(hslOpen);
        hslOpen.CheckedChanged += (_, _) => { hslBox.Visible = hslOpen.Checked; };
        var tabRow = new FlowLayoutPanel { AutoSize = true, WrapContents = false, Margin = new Padding(0, 2, 0, 2), BackColor = Theme.Card };
        tabs = Tabs.Select(t => new RadioButton { Text = t.Name, AutoSize = true, Tag = t.Key, Checked = t.Key == tab, Margin = new Padding(0, 0, 10, 0) }).ToArray();
        foreach (var r in tabs)
        {
            r.CheckedChanged += (_, _) =>
            {
                if (!r.Checked) return;
                tab = (string)r.Tag!;
                ShowBands();
            };
            tabRow.Controls.Add(r);
        }
        hslBox.Controls.Add(tabRow);
        foreach (var band in Adjust.Bands)
        {
            var s = new AdjustmentSlider(band, Adjust.BandNames[band], -100, 100, 1, 0);
            string b = band;
            s.Live += (_, v) =>
            {
                if (loading) return;
                Band(b)[tab] = v;
                Live?.Invoke(Now());
            };
            s.Commit += (_, v) =>
            {
                if (loading) return;
                Band(b)[tab] = v;
                Commit?.Invoke(Now());
            };
            bands[band] = s;
            hslBox.Controls.Add(s);
        }
        Controls.Add(hslBox);
        var row = new WrappingFlowPanel { BackColor = Theme.Card, Margin = new Padding(0, 6, 0, 0) };
        if (forObject && auto is not null)
        {
            AutoButton = LayoutUi.Button("自动拉亮", auto);
            row.Controls.Add(AutoButton);
        }
        ResetButton = LayoutUi.Button("重置", () =>
        {
            Show(null);
            Live?.Invoke(null);
            Commit?.Invoke(null);
        });
        row.Controls.Add(ResetButton);
        Controls.Add(row);
        note.Text = "拖动滑块时盘面上立即显示效果，松手后写进工程；双击滑块回到 0。";
        Controls.Add(note);
    }

    public IReadOnlyDictionary<string, AdjustmentSlider> Sliders => sliders;
    public IReadOnlyDictionary<string, AdjustmentSlider> BandSliders => bands;
    public bool Dragging => sliders.Values.Any(s => s.Dragging) || bands.Values.Any(s => s.Dragging);

    Dictionary<string, double> Band(string b)
    {
        if (!hsl.TryGetValue(b, out var d)) hsl[b] = d = [];
        return d;
    }

    /// <summary>The layer as the project has it, into the sliders (not while one is held).</summary>
    public void Show(JsonNode? adjust)
    {
        if (Dragging) return;
        loading = true;
        try
        {
            current = adjust?.DeepClone();
            AdjustLayer? layer = null;
            try { layer = Adjust.Normalise(adjust); }
            catch (AdjustError) { }
            foreach (var (key, _, _, _, _, _) in Basic) sliders[key].SetValue(layer?.Get(key) ?? 0.0);
            int c = layer?.CurvePreset switch { "medium" => 1, "strong" => 2, null when layer?.CurvePoints is not null => 3, _ => 0 };
            if (c == 3)
            {
                if (curve.Items.Count == 3) curve.Items.Add("自定");
            }
            else if (curve.Items.Count == 4) curve.Items.RemoveAt(3);
            curve.SelectedIndex = c;
            hsl.Clear();
            if (layer is not null)
                for (int b = 0; b < 8; b++)
                    for (int k = 0; k < 3; k++)
                        if (layer.Hsl(k)[b] != 0) Band(Adjust.Bands[b])[Adjust.HslKeys[k]] = layer.Hsl(k)[b];
            if (layer?.HasHsl == true && !hslOpen.Checked) hslOpen.Checked = true;
            ShowBands();
            bool auto = adjust is JsonObject o && StillAuto(o);
            note.Text = auto ? "曝光和阴影是“自动拉亮”算的，可以再调。拖动滑块时盘面上立即显示效果；双击滑块回到 0。"
                             : "拖动滑块时盘面上立即显示效果，松手后写进工程；双击滑块回到 0。";
        }
        finally { loading = false; }
    }

    void ShowBands()
    {
        bool was = loading;
        loading = true;
        try
        {
            foreach (var (band, s) in bands)
                s.SetValue(hsl.TryGetValue(band, out var d) && d.TryGetValue(tab, out double v) ? v : 0.0);
        }
        finally { loading = was; }
    }

    /// <summary>The adjustments the sliders say now, as the engine keeps them (adjust.normalise: numbers as floats,
    /// nothing that does nothing; the "auto" record kept while exposure or shadows are still set; a curve given as
    /// points in the file kept).</summary>
    public JsonObject? Now()
    {
        var o = new JsonObject();
        foreach (var (key, _, _, _, step, _) in Basic)
        {
            double val = Py.RoundInt(sliders[key].Value / step) * step;
            if (Math.Abs(val) > 1e-9) o[key] = Py.Round(val, 3);
        }
        int c = curve.SelectedIndex;
        if (c is 1 or 2) o["curve"] = Curves[c].Key;
        else if (c == 3 && current is JsonObject cur && cur["curve"] is JsonNode cv) o["curve"] = cv.DeepClone();
        var h = new JsonObject();
        foreach (var band in Adjust.Bands)
        {
            if (!hsl.TryGetValue(band, out var d)) continue;
            var vals = new JsonObject();
            foreach (var key in Adjust.HslKeys)
                if (d.TryGetValue(key, out double v) && Math.Abs(v) > 1e-9) vals[key] = Py.RoundInt(v);
            if (vals.Count > 0) h[band] = vals;
        }
        if (h.Count > 0) o["hsl"] = h;
        if (current is JsonObject cj && cj["auto"] is JsonObject auto && (o.ContainsKey("exposure") || o.ContainsKey("shadows")))
        {
            o["auto"] = auto.DeepClone();
            if (!StillAuto(o)) o.Remove("auto");                // exposure or shadows changed by hand: not automatic now
        }
        try { return Adjust.Normalise(o)?.ToJson(); }
        catch (AdjustError) { return null; }
    }

    /// <summary>The adjustments still hold the numbers 自动拉亮 gave (a record without them is taken at its
    /// word).</summary>
    static bool StillAuto(JsonObject o)
    {
        if (o["auto"] is not JsonObject a) return false;
        if (a["values"] is not JsonObject v) return true;
        // within half a slider step: the slider's own rounding (exposure in 0.05 EV, the automatic number in 0.01) is
        // not a change by hand
        foreach (var (key, _, _, _, step, _) in Basic.Where(b => b.Key is "exposure" or "shadows"))
        {
            double want = Reply.D(v[key]) ?? 0, have = Reply.D(o[key]) ?? 0;
            if (Math.Abs(want - have) > step / 2 + 1e-6) return false;
        }
        return true;
    }
}
