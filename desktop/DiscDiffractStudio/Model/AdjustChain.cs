// The layers of dvdgrating/adjust.py made ready for pixels (apply_one per pixel), for the .NET window.
using System;
using System.Collections.Generic;
using System.Linq;
using System.Runtime.CompilerServices;
using System.Threading.Tasks;

namespace DiscDiffractStudio.Model;

/// <summary>
/// A chain of adjustment layers (as Adjust.Chain gives them) made ready for pixels: the tone table, the PCHIP
/// curve, the white balance and the colour-band values are worked out once. Immutable, so one chain can serve
/// many threads. ApplySrgb is adjust.apply() for one pixel; nothing in apply() mixes pixels, so pixel by pixel
/// gives the numbers numpy gives array by array.
/// </summary>
public sealed class AdjustChain
{
    private readonly AdjustStep[] _steps;

    private AdjustChain(AdjustStep[] steps) => _steps = steps;

    /// <summary>No layers: apply() hands the picture back as it is.</summary>
    public static AdjustChain None { get; } = new(Array.Empty<AdjustStep>());

    /// <summary>The layers in order, as Adjust.Chain gives them (every layer given runs, as in apply()).</summary>
    public static AdjustChain Compile(IEnumerable<AdjustLayer> layers) => new(layers.Select(l => new AdjustStep(l)).ToArray());

    public int Count => _steps.Length;

    public bool IsEmpty => _steps.Length == 0;

    /// <summary>apply(srgb, layers) for one pixel: sRGB 0..1 in, sRGB 0..1 out (unchanged when there are no layers).</summary>
    [MethodImpl(MethodImplOptions.AggressiveOptimization)]
    public void ApplySrgb(ref double r, ref double g, ref double b)
    {
        foreach (var s in _steps)
        {
            r = Srgb.ToLinear(r);
            g = Srgb.ToLinear(g);
            b = Srgb.ToLinear(b);
            s.Run(ref r, ref g, ref b);
        }
    }

    /// <summary>The same, with the first layer's srgb_to_linear already done (8-bit pictures look it up in
    /// Srgb.ByteToLinear). Needs at least one layer. sRGB 0..1 out.</summary>
    [MethodImpl(MethodImplOptions.AggressiveOptimization)]
    public void ApplyFromLinear(ref double r, ref double g, ref double b)
    {
        var steps = _steps;
        steps[0].Run(ref r, ref g, ref b);
        for (int i = 1; i < steps.Length; i++)
        {
            r = Srgb.ToLinear(r);
            g = Srgb.ToLinear(g);
            b = Srgb.ToLinear(b);
            steps[i].Run(ref r, ref g, ref b);
        }
    }
}

/// <summary>apply_one() of one layer for one pixel, from its linear light on (after srgb_to_linear) to sRGB.</summary>
internal sealed class AdjustStep
{
    private readonly bool _wb;
    private readonly double _wb0, _wb1, _wb2;
    private readonly bool _exposure;
    private readonly double _gain;
    private readonly double[]? _tone, _toneX, _toneSlope;
    private readonly Pchip? _curve;
    private readonly bool _colour, _hsl, _hueAny, _satAny, _lumAny;
    private readonly double _vib, _sat;
    private readonly double[] _hue = new double[8], _hslSat = new double[8], _lum = new double[8];

    public AdjustStep(AdjustLayer adj)
    {
        double t = adj.Temperature / 100, ti = adj.Tint / 100;
        if (t != 0 || ti != 0)
        {
            double w0 = Math.Pow(2.0, 0.35 * t), w1 = Math.Pow(2.0, -0.25 * ti), w2 = Math.Pow(2.0, -0.35 * t);
            double dot = (w0 * AdjustNum.LumaR + w1 * AdjustNum.LumaG) + w2 * AdjustNum.LumaB;   // wb @ LUMA (numpy's dot of 3)
            _wb = true;                                                                     // white keeps its luminance
            _wb0 = w0 / dot;
            _wb1 = w1 / dot;
            _wb2 = w2 / dot;
        }
        if (adj.Exposure != 0)
        {
            _exposure = true;
            _gain = Math.Pow(2.0, adj.Exposure);
        }
        if (adj.Contrast != 0 || adj.Highlights != 0 || adj.Shadows != 0 || adj.Whites != 0 || adj.Blacks != 0)
        {
            _tone = Adjust.ToneLut(adj);
            int n = _tone.Length;
            _toneX = Adjust.Linspace01(n);
            _toneSlope = new double[Math.Max(n - 1, 0)];
            for (int i = 0; i < n - 1; i++)
            {
                double invDx = 1.0 / (_toneX[i + 1] - _toneX[i]);
                _toneSlope[i] = (_tone[i + 1] - _tone[i]) * invDx;
            }
        }
        if (adj.HasCurve)
        {
            var pts = adj.CurvePreset is not null ? Adjust.CurvePoints(adj.CurvePreset) : Adjust.CheckPoints(adj.CurvePoints!);
            _curve = new Pchip(pts.Select(p => p.X).ToArray(), pts.Select(p => p.Y).ToArray());
        }
        _vib = adj.Vibrance / 100;
        _sat = adj.Saturation / 100;
        _hsl = adj.HasHsl;
        for (int i = 0; i < 8; i++)
        {
            _hue[i] = adj.HslHue[i] / 100;
            _hslSat[i] = adj.HslSaturation[i] / 100;
            _lum[i] = adj.HslLuminance[i] / 100;
            _hueAny |= _hue[i] != 0;
            _satAny |= _hslSat[i] != 0;
            _lumAny |= _lum[i] != 0;
        }
        _colour = _vib != 0 || _sat != 0 || _hsl;
    }

    /// <summary>Linear light in (r, g, b of srgb_to_linear), sRGB 0..1 out.</summary>
    [MethodImpl(MethodImplOptions.AggressiveOptimization)]
    public void Run(ref double r, ref double g, ref double b)
    {
        if (_wb)
        {
            r *= _wb0;
            g *= _wb1;
            b *= _wb2;
        }
        if (_exposure)
        {
            r *= _gain;
            g *= _gain;
            b *= _gain;
        }
        if (_tone is not null) Tone(ref r, ref g, ref b);
        r = AdjustNum.Clip01(r);
        g = AdjustNum.Clip01(g);
        b = AdjustNum.Clip01(b);
        if (_curve is not null)
        {
            r = Srgb.ToLinear(AdjustNum.Clip01(_curve.Evaluate(Srgb.FromLinear(r))));
            g = Srgb.ToLinear(AdjustNum.Clip01(_curve.Evaluate(Srgb.FromLinear(g))));
            b = Srgb.ToLinear(AdjustNum.Clip01(_curve.Evaluate(Srgb.FromLinear(b))));
        }
        if (_colour) Colour(ref r, ref g, ref b);
        r = Srgb.FromLinear(r);
        g = Srgb.FromLinear(g);
        b = Srgb.FromLinear(b);
    }

    /// <summary>The tone controls: the luminance through the tone table, the colour ratios kept.</summary>
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    private void Tone(ref double r, ref double g, ref double b)
    {
        double y = AdjustNum.Max(AdjustNum.Luma(r, g, b), 0.0);
        double x = Math.Pow(AdjustNum.Clip(y, 0.0, 1.0), 1.0 / Adjust.Gamma);
        double y2 = Math.Pow(Interp(x), Adjust.Gamma);
        if (y > 1e-6)
        {
            double k = y2 / AdjustNum.Max(y, 1e-6);
            r *= k;
            g *= k;
            b *= k;
        }
        else
        {
            r = y2;
            g = y2;
            b = y2;
        }
    }

    /// <summary>np.interp(x, np.linspace(0, 1, n), tone) (numpy's compiled_base.c, slopes worked out beforehand).</summary>
    [MethodImpl(MethodImplOptions.AggressiveOptimization)]
    private double Interp(double x)
    {
        double[] xp = _toneX!, fp = _tone!, sl = _toneSlope!;
        int n = xp.Length;
        if (double.IsNaN(x)) return x;
        if (x > xp[n - 1]) return fp[n - 1];
        if (x < xp[0]) return fp[0];
        int j = (int)(x * (n - 1));
        if (j > n - 1) j = n - 1;
        while (j < n - 1 && xp[j + 1] <= x) j++;
        while (j > 0 && xp[j] > x) j--;
        if (j == n - 1) return fp[j];
        if (xp[j] == x) return fp[j];
        double slope = sl[j];
        double res = slope * (x - xp[j]) + fp[j];
        if (double.IsNaN(res))
        {
            res = slope * (x - xp[j + 1]) + fp[j + 1];
            if (double.IsNaN(res) && fp[j] == fp[j + 1]) res = fp[j];
        }
        return res;
    }

    /// <summary>Vibrance, saturation and the colour bands: hue and chroma changed in OKLCh, then the luminance put
    /// back (times what the bands' luminance asks), then out-of-gamut colours moved toward their grey.</summary>
    [MethodImpl(MethodImplOptions.AggressiveOptimization)]
    private void Colour(ref double r, ref double g, ref double b)
    {
        double y0 = AdjustNum.Luma(r, g, b);
        var (L, A, B) = Adjust.LinToOklab(r, g, b);
        double C = Math.Sqrt(A * A + B * B);                     // np.hypot: the C runtime's _hypot gives exactly this here
        double h = Math.Atan2(B, A) * (180.0 / Math.PI);          // np.degrees(np.arctan2(b, a))
        double factor = 1.0;
        double yTarget = y0;
        if (_hsl)
        {
            Adjust.BandWeights(h, out int i0, out double w0, out int i1, out double w1);
            double gate = AdjustNum.Clip(C / Adjust.ChromaGate, 0.0, 1.0);
            // w @ vals (numpy's dgemv): the two shares times their bands' values, summed. A part that is all 0
            // changes nothing (h + 0, 1 * 1, y0 * 1 ** 2.2) and is skipped.
            if (_hueAny) h = h + gate * (w0 * _hue[i0] + w1 * _hue[i1]) * Adjust.HueTurnDeg;
            if (_satAny) factor = factor * (1 + gate * (w0 * _hslSat[i0] + w1 * _hslSat[i1]));
            if (_lumAny) yTarget = y0 * Math.Pow(1 + 0.5 * gate * (w0 * _lum[i0] + w1 * _lum[i1]), Adjust.Gamma);
        }
        if (_sat != 0) factor = factor * (1 + _sat);
        if (_vib != 0) factor = factor * (1 + _vib * (1 - AdjustNum.Clip(C / 0.25, 0.0, 1.0)));
        C = C * AdjustNum.Max(factor, 0.0);
        double rad = h * (Math.PI / 180.0);                       // np.radians
        var (lr, lg, lb) = Adjust.OklabToLin(L, C * Math.Cos(rad), C * Math.Sin(rad));
        r = AdjustNum.Clip01(lr);
        g = AdjustNum.Clip01(lg);
        b = AdjustNum.Clip01(lb);
        double y1 = AdjustNum.Luma(r, g, b);
        double k = y1 > 1e-9 ? yTarget / AdjustNum.Max(y1, 1e-9) : 1.0;
        r *= k;
        g *= k;
        b *= k;
        // out of gamut (a channel above 1): toward the grey of the same luminance, as far as needed
        double yt = AdjustNum.Clip(yTarget, 0.0, 1.0);
        double top = AdjustNum.Max(AdjustNum.Max(r, g), b);
        double t = top > 1.0 ? (1.0 - yt) / AdjustNum.Max(top - yt, 1e-9) : 1.0;
        double tc = AdjustNum.Clip(t, 0.0, 1.0);
        r = AdjustNum.Clip01(yt + tc * (r - yt));
        g = AdjustNum.Clip01(yt + tc * (g - yt));
        b = AdjustNum.Clip01(yt + tc * (b - yt));
    }
}

/// <summary>Parallel.For over rows (or pixels), in a few chunks per processor.</summary>
internal static class RowParallel
{
    public static void For(int count, int minPerChunk, Action<int, int> body)
    {
        if (count <= 0) return;
        int chunks = Math.Min(Environment.ProcessorCount * 3, (count + Math.Max(1, minPerChunk) - 1) / Math.Max(1, minPerChunk));
        if (chunks <= 1)
        {
            body(0, count);
            return;
        }
        Parallel.For(0, chunks, c =>
        {
            int a = (int)((long)count * c / chunks), e = (int)((long)count * (c + 1) / chunks);
            if (a < e) body(a, e);
        });
    }
}
