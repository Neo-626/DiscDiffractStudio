// Port of dvdgrating/adjust.py (picture adjustments: exposure, tone, white balance, colour, curve, colour bands),
// for the .NET window. Same checks, same error messages, same numbers.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace DiscDiffractStudio.Model;

/// <summary>An adjustment that cannot be applied (adjust.AdjustError); the message is the one the Python engine gives.</summary>
public sealed class AdjustError : Exception
{
    public AdjustError(string message) : base(message) { }
}

/// <summary>A point of a tone curve, 0..1 on both axes (input sRGB level, output sRGB level).</summary>
public readonly record struct CurvePoint(double X, double Y);

/// <summary>
/// One layer of picture adjustments: one dict of adjust.py. Every value is optional and 0 does nothing:
/// Exposure -4 .. 4 EV; Contrast, Highlights, Shadows, Whites, Blacks, Temperature, Tint, Vibrance, Saturation
/// -100 .. 100; a tone curve (a preset name or points); hue / saturation / luminance -100 .. 100 per colour band
/// (Adjust.Bands order). <see cref="Adjust.Normalise(JsonNode?)"/> makes one from the project file's JSON and
/// <see cref="ToJson"/> writes it back.
/// </summary>
public sealed class AdjustLayer
{
    public double Exposure { get; set; }
    public double Contrast { get; set; }
    public double Highlights { get; set; }
    public double Shadows { get; set; }
    public double Whites { get; set; }
    public double Blacks { get; set; }
    public double Temperature { get; set; }
    public double Tint { get; set; }
    public double Vibrance { get; set; }
    public double Saturation { get; set; }

    /// <summary>The curve as a preset name ("medium", "strong"; "linear" does nothing). Null when given as points.</summary>
    public string? CurvePreset { get; set; }

    /// <summary>The curve as points (sorted, ends at x = 0 and 1 once normalised). Null when given as a preset.</summary>
    public IReadOnlyList<CurvePoint>? CurvePoints { get; set; }

    /// <summary>Hue per colour band, -100 .. 100 (Adjust.Bands order); +100 turns that colour 30 degrees on in OKLCh.</summary>
    public double[] HslHue { get; } = new double[8];

    /// <summary>Saturation per colour band, -100 .. 100.</summary>
    public double[] HslSaturation { get; } = new double[8];

    /// <summary>Luminance per colour band, -100 .. 100.</summary>
    public double[] HslLuminance { get; } = new double[8];

    /// <summary>How automatic numbers came about ("auto" of the project file), kept as it was; adjusts nothing.</summary>
    public JsonObject? Auto { get; set; }

    /// <summary>A basic value by its key in the project file (exposure, contrast, ..., saturation).</summary>
    public double Get(string key) => key switch
    {
        "exposure" => Exposure,
        "contrast" => Contrast,
        "highlights" => Highlights,
        "shadows" => Shadows,
        "whites" => Whites,
        "blacks" => Blacks,
        "temperature" => Temperature,
        "tint" => Tint,
        "vibrance" => Vibrance,
        "saturation" => Saturation,
        _ => throw new ArgumentException($"not a basic adjustment: {key}", nameof(key)),
    };

    /// <summary>Sets a basic value by its key in the project file (no range check: Adjust.Normalise does that).</summary>
    public void Set(string key, double value)
    {
        switch (key)
        {
            case "exposure": Exposure = value; break;
            case "contrast": Contrast = value; break;
            case "highlights": Highlights = value; break;
            case "shadows": Shadows = value; break;
            case "whites": Whites = value; break;
            case "blacks": Blacks = value; break;
            case "temperature": Temperature = value; break;
            case "tint": Tint = value; break;
            case "vibrance": Vibrance = value; break;
            case "saturation": Saturation = value; break;
            default: throw new ArgumentException($"not a basic adjustment: {key}", nameof(key));
        }
    }

    /// <summary>The hsl array of a key: 0 hue, 1 saturation, 2 luminance.</summary>
    public double[] Hsl(int key) => key switch
    {
        0 => HslHue,
        1 => HslSaturation,
        2 => HslLuminance,
        _ => throw new ArgumentOutOfRangeException(nameof(key)),
    };

    public bool HasCurve => CurvePreset is not null || CurvePoints is not null;

    public bool HasHsl
    {
        get
        {
            for (int i = 0; i < 8; i++)
                if (HslHue[i] != 0 || HslSaturation[i] != 0 || HslLuminance[i] != 0) return true;
            return false;
        }
    }

    /// <summary>Nothing that would change a picture (what normalise() turns into None).</summary>
    public bool IsEmpty
    {
        get
        {
            foreach (var k in Adjust.BasicKeys)
                if (Get(k) != 0) return false;
            if (HasHsl) return false;
            if (CurvePreset is not null) return CurvePreset == "linear";
            if (CurvePoints is not null) return Adjust.IsLinear(CurvePoints);
            return true;
        }
    }

    /// <summary>The layer as the project file keeps it (only what is not 0; keys in adjust.py's order).</summary>
    public JsonObject ToJson()
    {
        var o = new JsonObject();
        foreach (var k in Adjust.BasicKeys)
        {
            double v = Get(k);
            if (v != 0) o[k] = v;
        }
        if (CurvePreset is not null)
        {
            o["curve"] = CurvePreset;
        }
        else if (CurvePoints is not null)
        {
            var a = new JsonArray();
            foreach (var p in CurvePoints) a.Add(new JsonArray(p.X, p.Y));
            o["curve"] = a;
        }
        var hsl = new JsonObject();
        for (int b = 0; b < 8; b++)
        {
            var d = new JsonObject();
            for (int k = 0; k < 3; k++)
                if (Hsl(k)[b] != 0) d[Adjust.HslKeys[k]] = Hsl(k)[b];
            if (d.Count > 0) hsl[Adjust.Bands[b]] = d;
        }
        if (hsl.Count > 0) o["hsl"] = hsl;
        if (Auto is not null) o["auto"] = Auto.DeepClone();
        return o;
    }

    public AdjustLayer Clone()
    {
        var c = new AdjustLayer();
        foreach (var k in Adjust.BasicKeys) c.Set(k, Get(k));
        c.CurvePreset = CurvePreset;
        c.CurvePoints = CurvePoints?.ToArray();
        HslHue.CopyTo(c.HslHue, 0);
        HslSaturation.CopyTo(c.HslSaturation, 0);
        HslLuminance.CopyTo(c.HslLuminance, 0);
        c.Auto = (JsonObject?)Auto?.DeepClone();
        return c;
    }

    public override string ToString() => ToJson().ToJsonString();
}

/// <summary>
/// dvdgrating/adjust.py: picture adjustments like a photo editor's: exposure and colour, a tone curve, hue /
/// saturation / lightness per colour. Two layers are applied one after the other: the project's (every object)
/// first, then the object's own. Every tone step is a monotone look-up table, so light and dark never swap.
/// <para>The numbers are those of the Python engine (numpy 2.5 / scipy 1.18 on this PC): the same formulas in the
/// same order, the same C runtime functions (pow, cbrt, atan2, sin, cos), PCHIP as scipy computes it, and the sums
/// of numpy's matrix products in the order its BLAS kernels use (see AdjustNum).</para>
/// </summary>
public static class Adjust
{
    private static readonly string[] s_toneKeys = { "contrast", "highlights", "shadows", "whites", "blacks" };
    private static readonly string[] s_colourKeys = { "temperature", "tint", "vibrance", "saturation" };
    private static readonly string[] s_basicKeys = new[] { "exposure" }.Concat(s_toneKeys).Concat(s_colourKeys).ToArray();
    private static readonly string[] s_bands = { "red", "orange", "yellow", "green", "aqua", "blue", "purple", "magenta" };
    private static readonly string[] s_hslKeys = { "hue", "saturation", "luminance" };
    private static readonly string[] s_curveNames = { "linear", "medium", "strong" };
    private static readonly Dictionary<string, CurvePoint[]> s_curves = new()
    {
        ["linear"] = new[] { new CurvePoint(0.0, 0.0), new CurvePoint(1.0, 1.0) },
        ["medium"] = new[] { new CurvePoint(0.0, 0.0), new CurvePoint(0.25, 0.21), new CurvePoint(0.75, 0.79), new CurvePoint(1.0, 1.0) },
        ["strong"] = new[] { new CurvePoint(0.0, 0.0), new CurvePoint(0.25, 0.16), new CurvePoint(0.75, 0.84), new CurvePoint(1.0, 1.0) },
    };

    /// <summary>Rec. 709 luminance weights of linear R, G, B (LUMA).</summary>
    public static ReadOnlySpan<double> Luma => new[] { AdjustNum.LumaR, AdjustNum.LumaG, AdjustNum.LumaB };

    public static IReadOnlyList<string> ToneKeys => s_toneKeys;
    public static IReadOnlyList<string> ColourKeys => s_colourKeys;

    /// <summary>exposure, then the tone keys, then the colour keys (BASIC_KEYS).</summary>
    public static IReadOnlyList<string> BasicKeys => s_basicKeys;

    /// <summary>The colour bands, in rising OKLCh hue: red, orange, yellow, green, aqua, blue, purple, magenta.</summary>
    public static IReadOnlyList<string> Bands => s_bands;

    public static IReadOnlyDictionary<string, string> BandNames { get; } = new Dictionary<string, string>
    {
        ["red"] = "红", ["orange"] = "橙", ["yellow"] = "黄", ["green"] = "绿",
        ["aqua"] = "青", ["blue"] = "蓝", ["purple"] = "紫", ["magenta"] = "洋红",
    };

    public static IReadOnlyList<string> HslKeys => s_hslKeys;

    /// <summary>The curve presets (CURVES): linear, medium, strong.</summary>
    public static IReadOnlyDictionary<string, CurvePoint[]> Curves => s_curves;

    /// <summary>The tone controls work on luminance ** (1 / Gamma), roughly how bright it looks.</summary>
    public const double Gamma = 2.2;

    /// <summary>Hue +100 in a band turns it this far (degrees).</summary>
    public const double HueTurnDeg = 30.0;

    /// <summary>OKLCh chroma at which a pixel counts fully as having a colour (greys stay put).</summary>
    public const double ChromaGate = 0.06;

    // ------------------------------------------------------------------------------------------- checking
    /// <summary>normalise(): a checked copy with the do-nothing entries left out; null when nothing is left.</summary>
    /// <exception cref="AdjustError">A value of the wrong kind or out of range, or a key it does not know.</exception>
    public static AdjustLayer? Normalise(JsonNode? adj)
    {
        if (adj is null) return null;
        if (adj is not JsonObject obj) throw new AdjustError("调色要写成 {\"exposure\": ..., ...}");
        var o = new AdjustLayer();
        foreach (var (k, v) in obj)
        {
            double x;
            if (k == "exposure")
            {
                x = AdjustText.Number(k, v, -4.0, 4.0);
            }
            else if (Array.IndexOf(s_toneKeys, k) >= 0 || Array.IndexOf(s_colourKeys, k) >= 0)
            {
                x = AdjustText.Number(k, v, -100.0, 100.0);
            }
            else if (k == "curve")
            {
                var pts = CurvePointsOf(v);
                if (!IsLinear(pts))
                {
                    if (AdjustText.IsString(v, out string? name))
                    {
                        o.CurvePreset = name;
                        o.CurvePoints = null;
                    }
                    else
                    {
                        o.CurvePoints = pts;
                        o.CurvePreset = null;
                    }
                }
                continue;
            }
            else if (k == "hsl")
            {
                if (v is not JsonObject h) throw new AdjustError("调色 hsl 要写成 {\"red\": {\"hue\": .., ...}, ...}");
                foreach (var (band, d) in h)
                {
                    int bi = Array.IndexOf(s_bands, band);
                    if (bi < 0 || d is not JsonObject dd)
                        throw new AdjustError($"调色 hsl：不认识的颜色 {AdjustText.Repr(band)}（{string.Join("、", s_bands)}）");
                    foreach (var (kk, vv) in dd)
                    {
                        int ki = Array.IndexOf(s_hslKeys, kk);
                        if (ki < 0) throw new AdjustError($"调色 hsl.{band}：不认识的 {AdjustText.Repr(kk)}（hue、saturation、luminance）");
                        double hx = AdjustText.Number($"hsl.{band}.{kk}", vv, -100.0, 100.0);
                        if (hx != 0) o.Hsl(ki)[bi] = hx;
                    }
                }
                continue;
            }
            else if (k == "auto")
            {
                if (v is JsonObject a) o.Auto = (JsonObject)a.DeepClone();
                continue;
            }
            else
            {
                throw new AdjustError($"调色：不认识的 {AdjustText.Repr(k)}");
            }
            if (x != 0) o.Set(k, x);
        }
        return o.IsEmpty ? null : o;
    }

    /// <summary>normalise() for a layer made in code (sliders): the same checks and messages; null when it does nothing.</summary>
    public static AdjustLayer? Normalise(AdjustLayer? layer)
    {
        if (layer is null) return null;
        var o = new AdjustLayer();
        foreach (var k in s_basicKeys)
        {
            double lim = k == "exposure" ? 4.0 : 100.0;
            double x = AdjustText.Check(k, layer.Get(k), -lim, lim);
            if (x != 0) o.Set(k, x);
        }
        if (layer.CurvePreset is not null)
        {
            if (!IsLinear(CurvePoints(layer.CurvePreset))) o.CurvePreset = layer.CurvePreset;
        }
        else if (layer.CurvePoints is not null)
        {
            var pts = CheckPoints(layer.CurvePoints);
            if (!IsLinear(pts)) o.CurvePoints = pts;
        }
        for (int b = 0; b < 8; b++)
            for (int k = 0; k < 3; k++)
            {
                double x = AdjustText.Check($"hsl.{s_bands[b]}.{s_hslKeys[k]}", layer.Hsl(k)[b], -100.0, 100.0);
                if (x != 0) o.Hsl(k)[b] = x;
            }
        o.Auto = (JsonObject?)layer.Auto?.DeepClone();
        return o.IsEmpty ? null : o;
    }

    /// <summary>curve_points() of a preset name.</summary>
    public static List<CurvePoint> CurvePoints(string? curve)
    {
        if (curve is null) return new List<CurvePoint>(s_curves["linear"]);
        if (!s_curves.TryGetValue(curve, out var pts))
            throw new AdjustError($"调色 curve：{AdjustText.Repr(curve)} 不是预设（{string.Join("、", s_curveNames)}）");
        return new List<CurvePoint>(pts);
    }

    /// <summary>curve_points(): [[x, y], ...] of a curve given as a preset name or as points, sorted, with the
    /// ends at x = 0 and 1.</summary>
    public static List<CurvePoint> CurvePointsOf(JsonNode? curve)
    {
        if (curve is null) return new List<CurvePoint>(s_curves["linear"]);
        if (AdjustText.IsString(curve, out string? name)) return CurvePoints(name);
        if (!AdjustText.TryPairs(curve, out var raw)) throw new AdjustError("调色 curve 要写成 [[x, y], ...]");
        return CheckPoints(raw);
    }

    /// <summary>The second half of curve_points(): sorted, checked, the ends added.</summary>
    public static List<CurvePoint> CheckPoints(IEnumerable<CurvePoint> points)
    {
        var pts = points.ToList();
        pts.Sort((p, q) => p.X != q.X ? p.X.CompareTo(q.X) : p.Y.CompareTo(q.Y));
        bool bad = pts.Count < 2;
        foreach (var p in pts)
            if (!(0 <= p.X && p.X <= 1 && 0 <= p.Y && p.Y <= 1)) bad = true;
        for (int i = 1; i < pts.Count; i++)
            if (pts[i].X == pts[i - 1].X) bad = true;
        if (bad) throw new AdjustError("调色 curve：至少两个点，x、y 都在 0 到 1 之间，x 不能重复");
        if (pts[0].X > 0) pts.Insert(0, new CurvePoint(0.0, pts[0].Y));
        if (pts[^1].X < 1) pts.Add(new CurvePoint(1.0, pts[^1].Y));
        return pts;
    }

    /// <summary>Whether points are CURVES["linear"]: exactly (0, 0), (1, 1).</summary>
    public static bool IsLinear(IReadOnlyList<CurvePoint> pts) =>
        pts.Count == 2 && pts[0].X == 0 && pts[0].Y == 0 && pts[1].X == 1 && pts[1].Y == 1;

    /// <summary>chain(): the layers that do something, checked, in order (the project's first, then the object's).</summary>
    public static List<AdjustLayer> Chain(params JsonNode?[] layers)
    {
        var res = new List<AdjustLayer>();
        foreach (var a in layers)
        {
            var n = Normalise(a);
            if (n is not null) res.Add(n);
        }
        return res;
    }

    /// <summary>chain() for layers made in code.</summary>
    public static List<AdjustLayer> Chain(IEnumerable<AdjustLayer?> layers)
    {
        var res = new List<AdjustLayer>();
        foreach (var a in layers)
        {
            var n = Normalise(a);
            if (n is not null) res.Add(n);
        }
        return res;
    }

    // ------------------------------------------------------------------------------------------- the tone curve of the basic controls
    /// <summary>np.linspace(0.0, 1.0, n).</summary>
    internal static double[] Linspace01(int n)
    {
        var y = new double[n];
        if (n == 1) return y;
        double step = 1.0 / (n - 1);
        for (int i = 0; i < n; i++) y[i] = i * step + 0.0;
        y[n - 1] = 1.0;
        return y;
    }

    /// <summary>tone_lut(): look-up table on x = luminance ** (1 / Gamma) in 0..1 (n points from 0 to 1):
    /// shadows, highlights, whites, blacks, contrast; made monotone.</summary>
    public static double[] ToneLut(AdjustLayer adj, int n = 1025)
    {
        var g = Linspace01(n);
        double a = adj.Shadows / 100;
        if (a != 0)
        {
            double c = a > 0 ? 2.5 * a : 0.9 * a;
            for (int i = 0; i < n; i++)
            {
                double gi = g[i], u = 1 - gi;
                g[i] = gi + c * gi * (u * u);
            }
        }
        a = adj.Highlights / 100;
        if (a != 0)
        {
            double c = a > 0 ? 0.9 * a : 2.5 * a;
            for (int i = 0; i < n; i++)
            {
                double gi = g[i];
                g[i] = gi + c * (gi * gi) * (1 - gi);
            }
        }
        a = adj.Whites / 100;
        if (a != 0)
        {
            double c = 0.3 * a;
            for (int i = 0; i < n; i++) g[i] = g[i] + c * Math.Pow(g[i], 3.0);
        }
        a = adj.Blacks / 100;
        if (a != 0)
        {
            double c = 0.3 * a;
            for (int i = 0; i < n; i++) g[i] = g[i] + c * Math.Pow(1 - g[i], 3.0);
        }
        a = adj.Contrast / 100;
        if (a != 0)
        {
            double c = 0.5 * a;
            for (int i = 0; i < n; i++)
            {
                double ci = AdjustNum.Clip(g[i], 0.0, 1.0), q = 2 * ci - 1;
                g[i] = ci + c * (ci - 0.5) * (1 - q * q);
            }
        }
        double run = 0.0;                                       // np.maximum.accumulate(np.clip(g, 0, 1)), clipped
        for (int i = 0; i < n; i++)
        {
            double v = AdjustNum.Clip(g[i], 0.0, 1.0);
            run = i == 0 ? v : AdjustNum.Max(run, v);
            g[i] = AdjustNum.Clip(run, 0.0, 1.0);
        }
        return g;
    }

    // ------------------------------------------------------------------------------------------- OKLab
    /// <summary>lin_to_oklab() of one linear RGB colour.</summary>
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static (double L, double A, double B) LinToOklab(double r, double g, double b)
    {
        double l = Math.Cbrt(AdjustNum.Row(r, g, b, 0.4122214708, 0.5363325363, 0.0514459929));
        double m = Math.Cbrt(AdjustNum.Row(r, g, b, 0.2119034982, 0.6806995451, 0.1073969566));
        double s = Math.Cbrt(AdjustNum.Row(r, g, b, 0.0883024619, 0.2817188376, 0.6299787005));
        return (AdjustNum.Row(l, m, s, 0.2104542553, 0.7936177850, -0.0040720468),
                AdjustNum.Row(l, m, s, 1.9779984951, -2.4285922050, 0.4505937099),
                AdjustNum.Row(l, m, s, 0.0259040371, 0.7827717662, -0.8086757660));
    }

    /// <summary>oklab_to_lin() of one OKLab colour.</summary>
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static (double R, double G, double B) OklabToLin(double L, double a, double b)
    {
        double l = Math.Pow(AdjustNum.Row(L, a, b, 1.0, 0.3963377774, 0.2158037573), 3.0);
        double m = Math.Pow(AdjustNum.Row(L, a, b, 1.0, -0.1055613458, -0.0638541728), 3.0);
        double s = Math.Pow(AdjustNum.Row(L, a, b, 1.0, -0.0894841775, -1.2914855480), 3.0);
        return (AdjustNum.Row(l, m, s, 4.0767416621, -3.3077115913, 0.2309699292),
                AdjustNum.Row(l, m, s, -1.2684380046, 2.6097574011, -0.3413193965),
                AdjustNum.Row(l, m, s, -0.0041960863, -0.7034186147, 1.7076147010));
    }

    private static readonly double[] s_bandHue = BandCentres();
    private static readonly int[] s_order = ArgSort(s_bandHue);
    private static readonly double[] s_ext = MakeExt();

    /// <summary>BAND_HUE: OKLCh hue (degrees) of each band's colour, in Bands order.</summary>
    public static ReadOnlySpan<double> BandHue => s_bandHue;

    private static double[] BandCentres()
    {
        double[,] rgb = { { 1, 0, 0 }, { 1, 0.5, 0 }, { 1, 1, 0 }, { 0, 1, 0 }, { 0, 1, 1 }, { 0, 0, 1 }, { 0.5, 0, 1 }, { 1, 0, 1 } };
        var h = new double[8];
        for (int i = 0; i < 8; i++)
        {
            var (_, a, b) = LinToOklab(Srgb.ToLinear(rgb[i, 0]), Srgb.ToLinear(rgb[i, 1]), Srgb.ToLinear(rgb[i, 2]));
            h[i] = AdjustNum.Mod(Math.Atan2(b, a) * (180.0 / Math.PI), 360.0);
        }
        return h;
    }

    private static int[] ArgSort(double[] v)
    {
        var idx = Enumerable.Range(0, v.Length).ToArray();
        Array.Sort((double[])v.Clone(), idx);
        return idx;
    }

    private static double[] MakeExt()
    {
        var e = new double[9];
        for (int i = 0; i < 8; i++) e[i] = s_bandHue[s_order[i]];
        e[8] = e[0] + 360.0;
        return e;
    }

    /// <summary>band_weights() for one hue h (degrees): a triangle between neighbouring centres. Gives the two
    /// bands that share the hue and their shares (summing to 1; the others are 0).</summary>
    [MethodImpl(MethodImplOptions.AggressiveOptimization)]
    public static void BandWeights(double h, out int bandA, out double weightA, out int bandB, out double weightB)
    {
        var ext = s_ext;
        double p = AdjustNum.Mod(h, 360.0);
        if (p < ext[0]) p = p + 360.0;
        int i = 0;                                  // np.searchsorted(ext, p, side="right") - 1, clipped to 0..7
        while (i < 9 && ext[i] <= p) i++;
        i = Math.Clamp(i - 1, 0, 7);
        double t = (p - ext[i]) / (ext[i + 1] - ext[i]);
        bandA = s_order[i];
        weightA = 1 - t;
        bandB = s_order[(i + 1) % 8];
        weightB = t;
    }

    /// <summary>band_weights(): the share of each of the 8 bands at hue h.</summary>
    public static double[] BandWeights(double h)
    {
        var w = new double[8];
        BandWeights(h, out int a, out double wa, out int b, out double wb);
        w[a] += wa;
        w[b] += wb;
        return w;
    }

    // ------------------------------------------------------------------------------------------- applying
    /// <summary>apply_one(): one layer on sRGB values 0..1, (r, g, b) after each other. Returns new sRGB 0..1.</summary>
    public static double[] ApplyOne(double[] srgb, AdjustLayer adj) => Apply(srgb, new[] { adj });

    /// <summary>apply(): every layer (as Chain() gives them) in turn on sRGB 0..1 values (r, g, b after each other).
    /// Returns a new array; with no layers a copy of the input.</summary>
    public static double[] Apply(double[] srgb, IReadOnlyList<AdjustLayer> layers)
    {
        if (srgb.Length % 3 != 0) throw new ArgumentException("sRGB values come in threes (r, g, b)", nameof(srgb));
        var res = (double[])srgb.Clone();
        if (layers.Count == 0) return res;
        var chain = AdjustChain.Compile(layers);
        RowParallel.For(res.Length / 3, 4096, (p0, p1) => ApplyRange(res, p0, p1, chain));
        return res;
    }

    [MethodImpl(MethodImplOptions.AggressiveOptimization)]
    private static void ApplyRange(double[] res, int p0, int p1, AdjustChain chain)
    {
        for (int p = p0; p < p1; p++)
        {
            int i = 3 * p;
            double r = res[i], g = res[i + 1], b = res[i + 2];
            chain.ApplySrgb(ref r, ref g, ref b);
            res[i] = r;
            res[i + 1] = g;
            res[i + 2] = b;
        }
    }
}

/// <summary>Python's ways with values and text, for normalise()'s checks and messages.</summary>
internal static class AdjustText
{
    /// <summary>_number(): float(v) in lo .. hi, or the AdjustError the engine gives.</summary>
    public static double Number(string name, JsonNode? v, double lo, double hi)
    {
        if (!TryFloat(v, out double x)) throw new AdjustError($"调色 {name}：{Repr(v)} 不是数");
        return Check(name, x, lo, hi);
    }

    public static double Check(string name, double x, double lo, double hi)
    {
        if (!double.IsFinite(x) || !(lo <= x && x <= hi))
            throw new AdjustError($"调色 {name}：{FormatG(x)} 不在 {FormatG(lo)} 到 {FormatG(hi)} 之间");
        return x;
    }

    public static bool IsString(JsonNode? v, out string? s)
    {
        if (v is JsonValue jv && jv.GetValueKind() == JsonValueKind.String)
        {
            s = jv.GetValue<string>();
            return true;
        }
        s = null;
        return false;
    }

    /// <summary>Python's float(v) of a JSON value: numbers, true / false, and strings that read as numbers.</summary>
    public static bool TryFloat(JsonNode? v, out double x)
    {
        x = 0;
        if (v is not JsonValue jv) return false;
        switch (jv.GetValueKind())
        {
            case JsonValueKind.Number:
                return double.TryParse(jv.ToJsonString(), NumberStyles.Float, CultureInfo.InvariantCulture, out x);
            case JsonValueKind.True:
                x = 1.0;
                return true;
            case JsonValueKind.False:
                x = 0.0;
                return true;
            case JsonValueKind.String:
                return TryFloatText(jv.GetValue<string>(), out x);
            default:
                return false;
        }
    }

    /// <summary>Python's float(str): spaces around, inf / infinity / nan, '_' between digits.</summary>
    public static bool TryFloatText(string text, out double x)
    {
        x = 0;
        string s = text.Trim();
        if (s.Length == 0) return false;
        string body = s.TrimStart('+', '-');
        bool neg = s.StartsWith('-');
        if (s.Length - body.Length <= 1)
        {
            string low = body.ToLowerInvariant();
            if (low is "inf" or "infinity")
            {
                x = neg ? double.NegativeInfinity : double.PositiveInfinity;
                return true;
            }
            if (low == "nan")
            {
                x = double.NaN;
                return true;
            }
        }
        if (s.Contains('_'))
        {
            for (int i = 0; i < s.Length; i++)
                if (s[i] == '_' && (i == 0 || i == s.Length - 1 || !char.IsAsciiDigit(s[i - 1]) || !char.IsAsciiDigit(s[i + 1])))
                    return false;
            s = s.Replace("_", "");
        }
        return double.TryParse(s, NumberStyles.AllowLeadingSign | NumberStyles.AllowDecimalPoint | NumberStyles.AllowExponent,
                               CultureInfo.InvariantCulture, out x);
    }

    /// <summary><c>(float(x), float(y)) for x, y in curve</c>; false where Python raises TypeError / ValueError.</summary>
    public static bool TryPairs(JsonNode curve, out List<CurvePoint> pairs)
    {
        pairs = new List<CurvePoint>();
        var items = Iterate(curve);
        if (items is null) return false;
        foreach (var item in items)
        {
            var xy = Iterate(item);
            if (xy is null || xy.Count != 2) return false;
            if (!TryFloat(xy[0], out double x) || !TryFloat(xy[1], out double y)) return false;
            pairs.Add(new CurvePoint(x, y));
        }
        return true;
    }

    /// <summary>What Python's iteration gives for a JSON value: the items of a list, the keys of a dict, the
    /// characters of a string; null when it cannot be iterated.</summary>
    private static List<JsonNode?>? Iterate(JsonNode? v)
    {
        switch (v)
        {
            case JsonArray a:
                return a.ToList();
            case JsonObject o:
                return o.Select(p => (JsonNode?)JsonValue.Create(p.Key)).ToList();
            case JsonValue jv when jv.GetValueKind() == JsonValueKind.String:
                return jv.GetValue<string>().Select(c => (JsonNode?)JsonValue.Create(c.ToString())).ToList();
            default:
                return null;
        }
    }

    /// <summary>Python's format(x, "g").</summary>
    public static string FormatG(double x)
    {
        if (double.IsNaN(x)) return "nan";
        if (double.IsPositiveInfinity(x)) return "inf";
        if (double.IsNegativeInfinity(x)) return "-inf";
        return x.ToString("G6", CultureInfo.InvariantCulture).Replace('E', 'e');
    }

    /// <summary>Python's repr() of a JSON value (as json.loads would have made it).</summary>
    public static string Repr(JsonNode? v)
    {
        switch (v)
        {
            case null:
                return "None";
            case JsonArray a:
                return "[" + string.Join(", ", a.Select(Repr)) + "]";
            case JsonObject o:
                return "{" + string.Join(", ", o.Select(p => Repr(p.Key) + ": " + Repr(p.Value))) + "}";
            case JsonValue jv:
                switch (jv.GetValueKind())
                {
                    case JsonValueKind.String: return Repr(jv.GetValue<string>());
                    case JsonValueKind.True: return "True";
                    case JsonValueKind.False: return "False";
                    case JsonValueKind.Number:
                        string raw = jv.ToJsonString();
                        bool integer = raw.TrimStart('-').All(char.IsAsciiDigit);
                        if (integer) return raw.TrimStart('-').TrimStart('0').Length == 0 ? "0" : raw;
                        return FloatRepr(double.Parse(raw, NumberStyles.Float, CultureInfo.InvariantCulture));
                    default: return "None";
                }
            default:
                return v.ToJsonString();
        }
    }

    /// <summary>Python's repr() of a str.</summary>
    public static string Repr(string s)
    {
        char q = s.Contains('\'') && !s.Contains('"') ? '"' : '\'';
        var sb = new StringBuilder();
        sb.Append(q);
        foreach (char c in s)
        {
            if (c == '\\') sb.Append("\\\\");
            else if (c == q) sb.Append('\\').Append(c);
            else if (c == '\n') sb.Append("\\n");
            else if (c == '\r') sb.Append("\\r");
            else if (c == '\t') sb.Append("\\t");
            else if (c < 0x20 || c == 0x7f) sb.Append("\\x").Append(((int)c).ToString("x2", CultureInfo.InvariantCulture));
            else sb.Append(c);
        }
        sb.Append(q);
        return sb.ToString();
    }

    /// <summary>Python's repr() of a float: the shortest digits that read back, fixed between 1e-4 and 1e16.</summary>
    public static string FloatRepr(double x)
    {
        if (double.IsNaN(x)) return "nan";
        if (double.IsInfinity(x)) return x > 0 ? "inf" : "-inf";
        string shortest = x.ToString("R", CultureInfo.InvariantCulture);
        bool neg = shortest.StartsWith('-');
        string m = neg ? shortest[1..] : shortest;
        int e10 = 0;
        int ei = m.IndexOfAny(new[] { 'E', 'e' });
        if (ei >= 0)
        {
            e10 = int.Parse(m[(ei + 1)..], NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture);
            m = m[..ei];
        }
        int dot = m.IndexOf('.');
        string intPart = dot >= 0 ? m[..dot] : m, frac = dot >= 0 ? m[(dot + 1)..] : "";
        string digits = (intPart + frac).TrimStart('0');
        int lead = (intPart + frac).Length - (intPart + frac).TrimStart('0').Length;
        int exp = intPart.Length - 1 + e10 - lead;                    // decimal exponent of the first digit
        digits = digits.TrimEnd('0');
        if (digits.Length == 0) return neg ? "-0.0" : "0.0";
        string body;
        if (exp < -4 || exp >= 16)
        {
            body = digits[..1] + (digits.Length > 1 ? "." + digits[1..] : "") + "e" + (exp < 0 ? "-" : "+") + Math.Abs(exp).ToString("00", CultureInfo.InvariantCulture);
        }
        else if (exp < 0)
        {
            body = "0." + new string('0', -exp - 1) + digits;
        }
        else if (digits.Length <= exp + 1)
        {
            body = digits + new string('0', exp + 1 - digits.Length) + ".0";
        }
        else
        {
            body = digits[..(exp + 1)] + "." + digits[(exp + 1)..];
        }
        return neg ? "-" + body : body;
    }
}
