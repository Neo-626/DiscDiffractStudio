// Port of dvdgrating/multiview.py srgb_to_linear / linear_to_srgb, for the .NET window.
using System;
using System.Runtime.CompilerServices;

namespace DiscDiffractStudio.Model;

/// <summary>The sRGB transfer functions of dvdgrating.multiview, value for value (both clip to 0..1 first).</summary>
public static class Srgb
{
    /// <summary>srgb_to_linear: v / 12.92 up to 0.04045, else ((v + 0.055) / 1.055) ** 2.4.</summary>
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static double ToLinear(double v)
    {
        v = AdjustNum.Clip(v, 0.0, 1.0);
        return v <= 0.04045 ? v / 12.92 : Math.Pow((v + 0.055) / 1.055, 2.4);
    }

    /// <summary>linear_to_srgb: v * 12.92 up to 0.0031308, else 1.055 * v ** (1 / 2.4) - 0.055.</summary>
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static double FromLinear(double v)
    {
        v = AdjustNum.Clip(v, 0.0, 1.0);
        return v <= 0.0031308 ? v * 12.92 : 1.055 * Math.Pow(v, 1.0 / 2.4) - 0.055;
    }

    private static readonly double[] s_byteToLinear = MakeByteTable();

    /// <summary>ToLinear(k / 255.0) for every 8-bit level k (the engine reads a picture as bytes / 255.0): the same
    /// numbers, looked up.</summary>
    public static ReadOnlySpan<double> ByteToLinear => s_byteToLinear;

    internal static double[] ByteToLinearArray => s_byteToLinear;

    private static double[] MakeByteTable()
    {
        var t = new double[256];
        for (int k = 0; k < 256; k++) t[k] = ToLinear(k / 255.0);
        return t;
    }
}
