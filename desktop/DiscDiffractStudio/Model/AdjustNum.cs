// Port of the elementary steps under dvdgrating/adjust.py (numpy semantics), for the .NET window.
using System;
using System.Runtime.CompilerServices;

namespace DiscDiffractStudio.Model;

/// <summary>
/// The elementary steps of the picture adjustments, done the way numpy does them on this PC, so that the C# port
/// gives the numbers dvdgrating/adjust.py gives, to the last bit where the libraries allow it.
/// <para>numpy hands <c>v @ LUMA</c> (an (..., 3) array times a 3-vector) to OpenBLAS dgemv and <c>v @ M.T</c>
/// (times a 3x3 matrix) to dgemm. Their kernels on this PC (Haswell, with FMA) sum in the orders written below:
/// found by comparing with numpy 2.5 / OpenBLAS 0.3.34. On another CPU numpy may round the last bit
/// differently; that only moves values by about 1e-16.</para>
/// </summary>
internal static class AdjustNum
{
    public const double LumaR = 0.2126, LumaG = 0.7152, LumaB = 0.0722;

    /// <summary>np.clip(x, lo, hi): min(max(x, lo), hi), a NaN passes through.</summary>
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static double Clip(double x, double lo, double hi)
    {
        if (double.IsNaN(x)) return x;
        double m = x > lo ? x : lo;
        return m < hi ? m : hi;
    }

    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static double Clip01(double x) => Clip(x, 0.0, 1.0);

    /// <summary>np.maximum(a, b), and np.clip(a, b, None).</summary>
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static double Max(double a, double b) => (a >= b || double.IsNaN(a)) ? a : b;

    /// <summary><c>lin @ LUMA</c> for one pixel, as OpenBLAS dgemv sums it: fma(b, 0.0722, fma(r, 0.2126, g * 0.7152)).</summary>
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static double Luma(double r, double g, double b) =>
        Math.FusedMultiplyAdd(b, LumaB, Math.FusedMultiplyAdd(r, LumaR, g * LumaG));

    /// <summary>One output of <c>v @ M.T</c> (M 3x3, row m0 m1 m2) as OpenBLAS dgemm sums it: fma(v2, m2, fma(v1, m1, v0 * m0)).</summary>
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    public static double Row(double v0, double v1, double v2, double m0, double m1, double m2) =>
        Math.FusedMultiplyAdd(v2, m2, Math.FusedMultiplyAdd(v1, m1, v0 * m0));

    /// <summary><c>a % b</c> of numpy (np.remainder): fmod, then moved to the sign of b.</summary>
    public static double Mod(double a, double b)
    {
        double mod = a % b;                       // C# % on doubles is fmod (exact)
        if (mod != 0)
        {
            if ((b < 0) != (mod < 0)) mod += b;
        }
        else
        {
            mod = b < 0 ? -0.0 : 0.0;             // copysign(0, b)
        }
        return mod;
    }

    /// <summary>np.sign: 1, -1, 0, or NaN for a NaN (which then differs from everything, as in numpy).</summary>
    public static double Sign(double x) => x > 0 ? 1.0 : x < 0 ? -1.0 : x == 0 ? 0.0 : double.NaN;
}
