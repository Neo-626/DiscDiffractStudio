// Port of scipy.interpolate.PchipInterpolator (scipy 1.18) as dvdgrating/adjust.py uses it for the tone curve.
using System;
using System.Runtime.CompilerServices;

namespace DiscDiffractStudio.Model;

/// <summary>
/// scipy.interpolate.PchipInterpolator, number for number: the derivatives of PchipInterpolator._find_derivatives
/// and _edge_case (Fritsch-Butland weighted harmonic means inside, Moler's one-sided ends), the coefficients of
/// CubicHermiteSpline and the evaluation of PPoly (interval search, then the powers of s = x - x_i summed from the
/// constant term up, as scipy's evaluate_poly1 does; not Horner). Extrapolates with the end pieces, like scipy.
/// </summary>
public sealed class Pchip
{
    private readonly double[] _x;
    private readonly double[] _c0, _c1, _c2, _c3;   // scipy's c[0..3]: the factors of s^3, s^2, s, 1 per piece

    /// <param name="x">Breakpoints, strictly increasing, finite, at least 2.</param>
    /// <param name="y">Values at the breakpoints, finite.</param>
    public Pchip(ReadOnlySpan<double> x, ReadOnlySpan<double> y)
    {
        int n = x.Length;
        if (n < 2) throw new ArgumentException("`x` must contain at least 2 elements.");
        if (y.Length != n) throw new ArgumentException("The length of `y` doesn't match the length of `x`");
        for (int i = 0; i < n; i++)
        {
            if (!double.IsFinite(x[i])) throw new ArgumentException("`x` must contain only finite values.");
            if (!double.IsFinite(y[i])) throw new ArgumentException("`y` must contain only finite values.");
        }
        var hk = new double[n - 1];
        var mk = new double[n - 1];
        for (int k = 0; k < n - 1; k++)
        {
            hk[k] = x[k + 1] - x[k];
            if (!(hk[k] > 0)) throw new ArgumentException("`x` must be strictly increasing sequence.");
            mk[k] = (y[k + 1] - y[k]) / hk[k];
        }

        // _find_derivatives
        var dk = new double[n];
        if (n == 2)
        {
            dk[0] = mk[0];                                  // two points: a straight line
            dk[1] = mk[0];
        }
        else
        {
            for (int k = 1; k < n - 1; k++)
            {
                double m0 = mk[k - 1], m1 = mk[k];
                bool condition = AdjustNum.Sign(m1) != AdjustNum.Sign(m0) || m1 == 0 || m0 == 0;
                if (condition)
                {
                    dk[k] = 0.0;
                    continue;
                }
                double w1 = 2 * hk[k] + hk[k - 1];
                double w2 = hk[k] + 2 * hk[k - 1];
                double whmean = (w1 / m0 + w2 / m1) / (w1 + w2);
                dk[k] = 1.0 / whmean;
            }
            dk[0] = EdgeCase(hk[0], hk[1], mk[0], mk[1]);
            dk[n - 1] = EdgeCase(hk[n - 2], hk[n - 3], mk[n - 2], mk[n - 3]);
        }

        // CubicHermiteSpline.__init__
        _x = x.ToArray();
        _c0 = new double[n - 1];
        _c1 = new double[n - 1];
        _c2 = new double[n - 1];
        _c3 = new double[n - 1];
        for (int k = 0; k < n - 1; k++)
        {
            double dx = hk[k];
            double slope = (y[k + 1] - y[k]) / dx;
            double t = (dk[k] + dk[k + 1] - 2 * slope) / dx;
            _c0[k] = t / dx;
            _c1[k] = (slope - dk[k]) / dx - t;
            _c2[k] = dk[k];
            _c3[k] = y[k];
        }
    }

    /// <summary>PchipInterpolator._edge_case: the one-sided three-point estimate, kept in shape.</summary>
    private static double EdgeCase(double h0, double h1, double m0, double m1)
    {
        double d = ((2 * h0 + h1) * m0 - h0 * m1) / (h0 + h1);
        bool mask = AdjustNum.Sign(d) != AdjustNum.Sign(m0);
        bool mask2 = AdjustNum.Sign(m0) != AdjustNum.Sign(m1) && Math.Abs(d) > 3.0 * Math.Abs(m0);
        if (mask) d = 0.0;
        else if (mask2) d = 3.0 * m0;
        return d;
    }

    /// <summary>The breakpoints (a copy).</summary>
    public double[] Breakpoints => (double[])_x.Clone();

    /// <summary>scipy's PPoly.c as [4][pieces] (a copy): the factors of s^3, s^2, s and 1.</summary>
    public double[][] Coefficients => new[] { (double[])_c0.Clone(), (double[])_c1.Clone(), (double[])_c2.Clone(), (double[])_c3.Clone() };

    /// <summary>The curve at x (PPoly.__call__ with extrapolate=True).</summary>
    [MethodImpl(MethodImplOptions.AggressiveOptimization)]
    public double Evaluate(double xv)
    {
        int i = FindInterval(xv);
        if (i < 0) return double.NaN;
        double s = xv - _x[i];
        double res = 0.0 + _c3[i];
        res = res + _c2[i] * s;
        double z = s * s;
        res = res + _c1[i] * z;
        z = z * s;
        res = res + _c0[i] * z;
        return res;
    }

    /// <summary>scipy's find_interval: x[i] &lt;= xval &lt; x[i + 1]; the last piece for the last breakpoint and
    /// above, the first below; -1 for a NaN.</summary>
    [MethodImpl(MethodImplOptions.AggressiveInlining)]
    private int FindInterval(double xval)
    {
        int nx = _x.Length;
        double a = _x[0], b = _x[nx - 1];
        if (!(a <= xval && xval <= b))
        {
            if (xval < a) return 0;
            if (xval > b) return nx - 2;
            return -1;
        }
        if (xval == b) return nx - 2;
        int lo = 0, hi = nx - 2;                  // the largest i with x[i] <= xval (then xval < x[i + 1])
        while (lo < hi)
        {
            int mid = (lo + hi + 1) >> 1;
            if (_x[mid] <= xval) lo = mid;
            else hi = mid - 1;
        }
        return lo;
    }
}
