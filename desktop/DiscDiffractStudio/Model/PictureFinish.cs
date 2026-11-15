// Port of dvdgrating/studio/model.py Pictures.linear / Pictures.finish (what the disc shows of a picture),
// for the .NET window.
using System;
using System.Runtime.CompilerServices;

namespace DiscDiffractStudio.Model;

/// <summary>
/// What the disc shows of a picture, exactly as Pictures.finish works it out: the adjustments,
/// clipped, to linear light, grey through LUMA for the grey presets, times the object's brightness, back to sRGB,
/// to 8 bits with +0.5 rounding. Pictures are packed 8-bit RGB (row 0 = top), as numpy's (h, w, 3) uint8; the
/// pointer version takes bitmap rows (stride, 3 or 4 bytes a pixel, RGB or BGR order).
/// <para>Linear() + Quantise() is the split of Pictures.linear / finish: keep the linear picture and only
/// Quantise() again while the brightness is being tried.</para>
/// </summary>
public static class PictureFinish
{
    /// <summary>Pictures.linear: the linear light of the adjusted picture (grey, three equal values, for the grey
    /// presets), before brightness. 3 values a pixel.</summary>
    public static double[] Linear(byte[] rgb, int width, int height, AdjustChain chain, bool colour)
    {
        CheckSize(rgb.Length, width, height);
        var lin = new double[3L * width * height];
        RowParallel.For(height, 8, (y0, y1) => LinearRange(rgb, lin, y0 * width, y1 * width, chain, colour));
        return lin;
    }

    /// <summary>Pictures.linear of sRGB 0..1 values (3 a pixel).</summary>
    public static double[] Linear(double[] srgb, AdjustChain chain, bool colour)
    {
        if (srgb.Length % 3 != 0) throw new ArgumentException("sRGB values come in threes (r, g, b)", nameof(srgb));
        var lin = new double[srgb.Length];
        RowParallel.For(srgb.Length / 3, 4096, (p0, p1) => LinearRange(srgb, lin, p0, p1, chain, colour));
        return lin;
    }

    /// <summary>The rest of Pictures.finish on a Linear() result: times brightness, sRGB, 8 bits (+0.5).</summary>
    public static void Quantise(double[] linear, double brightness, byte[] dst)
    {
        if (dst.Length < linear.Length) throw new ArgumentException("dst is too small", nameof(dst));
        RowParallel.For(linear.Length / 3, 4096, (p0, p1) => QuantiseRange(linear, dst, 3 * p0, 3 * p1, brightness));
    }

    /// <summary>Pictures.finish of an 8-bit picture in one go (packed RGB in and out; src and dst may be the same).</summary>
    public static unsafe void Finish(byte[] src, byte[] dst, int width, int height, AdjustChain chain, bool colour, double brightness)
    {
        CheckSize(src.Length, width, height);
        CheckSize(dst.Length, width, height);
        fixed (byte* s = src, d = dst)
            Finish(s, 3 * width, d, 3 * width, width, height, 3, false, chain, colour, brightness);
    }

    /// <summary>Pictures.finish of sRGB 0..1 values (3 a pixel): 8-bit values out.</summary>
    public static byte[] Finish(double[] srgb, AdjustChain chain, bool colour, double brightness)
    {
        if (srgb.Length % 3 != 0) throw new ArgumentException("sRGB values come in threes (r, g, b)", nameof(srgb));
        var dst = new byte[srgb.Length];
        RowParallel.For(srgb.Length / 3, 4096, (p0, p1) => FinishRange(srgb, dst, p0, p1, chain, colour, brightness));
        return dst;
    }

    /// <summary>Pictures.finish of 8-bit bitmap rows: stride in bytes, 3 or 4 bytes a pixel (the 4th is copied),
    /// RGB or BGR order. src and dst may be the same.</summary>
    public static unsafe void Finish(byte* src, int srcStride, byte* dst, int dstStride, int width, int height,
                                     int bytesPerPixel, bool bgr, AdjustChain chain, bool colour, double brightness)
    {
        if (bytesPerPixel is not (3 or 4)) throw new ArgumentOutOfRangeException(nameof(bytesPerPixel));
        if (width <= 0 || height <= 0) throw new ArgumentOutOfRangeException(nameof(width), "width and height must be positive");
        nint sp = (nint)src, dp = (nint)dst;
        RowParallel.For(height, 8, (y0, y1) =>
            FinishRows((byte*)sp, srcStride, (byte*)dp, dstStride, width, y0, y1, bytesPerPixel, bgr, chain, colour, brightness));
    }

    [MethodImpl(MethodImplOptions.AggressiveOptimization)]
    private static unsafe void FinishRows(byte* src, int srcStride, byte* dst, int dstStride, int width, int y0, int y1,
                                          int bpp, bool bgr, AdjustChain chain, bool colour, double brightness)
    {
        var t = Srgb.ByteToLinearArray;
        int ri = bgr ? 2 : 0, bi = bgr ? 0 : 2;
        for (int y = y0; y < y1; y++)
        {
            byte* s = src + (long)y * srcStride;
            byte* d = dst + (long)y * dstStride;
            for (int x = 0; x < width; x++, s += bpp, d += bpp)
            {
                LinearFromBytes(t, s[ri], s[1], s[bi], chain, colour, out double r, out double g, out double b);
                if (colour)
                {
                    byte rr = ToByte(r, brightness), gg = ToByte(g, brightness), bb = ToByte(b, brightness);
                    d[ri] = rr;
                    d[1] = gg;
                    d[bi] = bb;
                }
                else
                {
                    byte v = ToByte(r, brightness);
                    d[0] = v;
                    d[1] = v;
                    d[2] = v;
                }
                if (bpp == 4) d[3] = s[3];
            }
        }
    }

    [MethodImpl(MethodImplOptions.AggressiveOptimization)]
    private static void LinearRange(byte[] rgb, double[] lin, int p0, int p1, AdjustChain chain, bool colour)
    {
        var t = Srgb.ByteToLinearArray;
        for (int p = p0; p < p1; p++)
        {
            int i = 3 * p;
            LinearFromBytes(t, rgb[i], rgb[i + 1], rgb[i + 2], chain, colour, out lin[i], out lin[i + 1], out lin[i + 2]);
        }
    }

    [MethodImpl(MethodImplOptions.AggressiveOptimization)]
    private static void LinearRange(double[] srgb, double[] lin, int p0, int p1, AdjustChain chain, bool colour)
    {
        for (int p = p0; p < p1; p++)
        {
            int i = 3 * p;
            LinearFromSrgb(srgb[i], srgb[i + 1], srgb[i + 2], chain, colour, out lin[i], out lin[i + 1], out lin[i + 2]);
        }
    }

    [MethodImpl(MethodImplOptions.AggressiveOptimization)]
    private static void QuantiseRange(double[] linear, byte[] dst, int i0, int i1, double brightness)
    {
        for (int i = i0; i < i1; i++) dst[i] = ToByte(linear[i], brightness);
    }

    [MethodImpl(MethodImplOptions.AggressiveOptimization)]
    private static void FinishRange(double[] srgb, byte[] dst, int p0, int p1, AdjustChain chain, bool colour, double brightness)
    {
        for (int p = p0; p < p1; p++)
        {
            int i = 3 * p;
            LinearFromSrgb(srgb[i], srgb[i + 1], srgb[i + 2], chain, colour, out double r, out double g, out double b);
            if (colour)
            {
                dst[i] = ToByte(r, brightness);
                dst[i + 1] = ToByte(g, brightness);
                dst[i + 2] = ToByte(b, brightness);
            }
            else
            {
                byte v = ToByte(r, brightness);
                dst[i] = v;
                dst[i + 1] = v;
                dst[i + 2] = v;
            }
        }
    }

    /// <summary>One pixel of Pictures.linear from 8-bit sRGB.</summary>
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    internal static void LinearFromBytes(double[] t, byte r8, byte g8, byte b8, AdjustChain chain, bool colour,
                                         out double r, out double g, out double b)
    {
        r = t[r8];                                  // srgb_to_linear of bytes / 255.0: the first layer's own, or
        g = t[g8];                                  // the finish's when there are no layers
        b = t[b8];
        if (!chain.IsEmpty)
        {
            chain.ApplyFromLinear(ref r, ref g, ref b);
            r = Srgb.ToLinear(r);                   // srgb_to_linear(np.clip(out, 0, 1))
            g = Srgb.ToLinear(g);
            b = Srgb.ToLinear(b);
        }
        if (!colour)
        {
            double v = AdjustNum.Luma(r, g, b);     // lin @ LUMA, repeated 3 times
            r = v;
            g = v;
            b = v;
        }
    }

    /// <summary>One pixel of Pictures.linear from sRGB 0..1.</summary>
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    internal static void LinearFromSrgb(double sr, double sg, double sb, AdjustChain chain, bool colour,
                                        out double r, out double g, out double b)
    {
        r = sr;
        g = sg;
        b = sb;
        chain.ApplySrgb(ref r, ref g, ref b);
        r = Srgb.ToLinear(r);
        g = Srgb.ToLinear(g);
        b = Srgb.ToLinear(b);
        if (!colour)
        {
            double v = AdjustNum.Luma(r, g, b);
            r = v;
            g = v;
            b = v;
        }
    }

    /// <summary>The value finish() shows before the 8 bits: clip(linear_to_srgb(clip(lin * b)), 0, 1).</summary>
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    internal static double Shown(double lin, double brightness)
    {
        if (brightness != 1.0) lin *= brightness;
        return AdjustNum.Clip01(Srgb.FromLinear(AdjustNum.Clip01(lin)));
    }

    /// <summary>(Shown * 255 + 0.5).astype(np.uint8).</summary>
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    internal static byte ToByte(double lin, double brightness) => (byte)(Shown(lin, brightness) * 255 + 0.5);

    /// <summary>Runs every path once on a few pixels (normalise, chain, the exact finish in colour and grey, the
    /// linear / quantise split, the look-up table), so that the code is compiled before the first real picture:
    /// call it once on a background thread when the window starts. Takes some tens of ms the first time.</summary>
    public static void WarmUp()
    {
        var layers = Adjust.Chain(
            new System.Text.Json.Nodes.JsonObject { ["exposure"] = 0.5, ["contrast"] = 10, ["temperature"] = 10, ["curve"] = "medium" },
            new System.Text.Json.Nodes.JsonObject
            {
                ["saturation"] = 10, ["vibrance"] = 10,
                ["hsl"] = new System.Text.Json.Nodes.JsonObject { ["red"] = new System.Text.Json.Nodes.JsonObject { ["hue"] = 10, ["saturation"] = 10, ["luminance"] = 10 } },
            });
        var chain = AdjustChain.Compile(layers);
        const int w = 16, h = 16;
        var src = new byte[3 * w * h];
        for (int i = 0; i < src.Length; i++) src[i] = (byte)(i * 37);
        var dst = new byte[src.Length];
        foreach (bool colour in new[] { true, false })
        {
            Finish(src, dst, w, h, chain, colour, 0.8);
            Finish(src, dst, w, h, AdjustChain.None, colour, 1.0);
            Quantise(Linear(src, w, h, chain, colour), 0.8, dst);
            AdjustLut.Build(chain, colour, 0.8).Apply(src, dst, w, h);
        }
    }

    private static void CheckSize(int length, int width, int height)
    {
        if (width <= 0 || height <= 0) throw new ArgumentOutOfRangeException(nameof(width), "width and height must be positive");
        long n = (long)width * height;
        if (length < 3 * n) throw new ArgumentException($"{width} x {height} RGB needs {3 * n} bytes, got {length}");
    }
}
