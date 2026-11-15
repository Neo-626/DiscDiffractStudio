// A 33 x 33 x 33 look-up table of Pictures.finish, for showing the adjustments live while a slider is dragged.
using System;
using System.Runtime.CompilerServices;
using System.Runtime.Intrinsics;
using System.Threading.Tasks;

namespace DiscDiffractStudio.Model;

/// <summary>
/// The fast way to show adjustments while a slider moves: Pictures.finish (adjustments, grey for the grey presets,
/// brightness, sRGB) worked out exactly for 33 x 33 x 33 colours, and every pixel of an 8-bit picture interpolated
/// trilinearly between the eight around it. Build once per change of the sliders (a few ms), apply per picture
/// (under a millisecond for 480 x 480); show PictureFinish's exact result when the slider is let go.
/// <para>The 33 levels of each channel are not evenly spread: level = 255 (i / 32)^1.5, rounded to a whole 8-bit
/// level (0, 1, 4, 7, 11, 16, ... 231, 243, 255), so they are 1 to 5 levels apart in the darks, where the
/// adjustments bend most, and 12 at the top. Tried on sample pictures against even steps, extra
/// nodes near black and other exponents: exponents 1.45 to 1.6 were best (mean error 0.124 levels against 0.191
/// for even steps, 99th percentile 2 against 3). Pixels on a node level get the exact result.</para>
/// </summary>
public sealed class AdjustLut
{
    /// <summary>Nodes per channel.</summary>
    public const int Size = 33;

    private static readonly double[] s_defaultNodes = MakeDefaultNodes();

    /// <summary>The default node positions per channel, as sRGB 0..1 (8-bit level / 255).</summary>
    public static ReadOnlySpan<double> DefaultNodes => s_defaultNodes;

    private readonly float[] _table;                            // Size^3 nodes x 4: r, g, b on the 0..255 scale, 0
    private readonly int[] _offR = new int[256], _offG = new int[256], _offB = new int[256];
    private readonly float[] _fracR = new float[256];           // the same fractions on every channel
    private readonly double[] _nodes;

    private AdjustLut(float[] table, double[] nodes)
    {
        _table = table;
        _nodes = nodes;
        for (int q = 0; q < 256; q++)
        {
            double v = q / 255.0;
            int i = 0;
            while (i < Size - 2 && nodes[i + 1] <= v) i++;
            double f = (v - nodes[i]) / (nodes[i + 1] - nodes[i]);
            _offR[q] = i * Size * Size * 4;
            _offG[q] = i * Size * 4;
            _offB[q] = i * 4;
            _fracR[q] = (float)f;
        }
    }

    /// <summary>The node positions per channel (sRGB 0..1).</summary>
    public double[] Nodes => (double[])_nodes.Clone();

    /// <summary>The exact finish at every node (Size^3 x 4 floats: r, g, b on the 0..255 scale, 0; red slowest).</summary>
    public float[] Table => (float[])_table.Clone();

    private static double[] MakeDefaultNodes()
    {
        var levels = new double[Size];
        for (int i = 0; i < Size; i++) levels[i] = Math.Round(255.0 * Math.Pow(i / (Size - 1.0), 1.5));
        for (int i = 1; i < Size; i++) levels[i] = Math.Max(levels[i], levels[i - 1] + 1);   // (never needed for 1.5)
        var nodes = new double[Size];
        for (int i = 0; i < Size; i++) nodes[i] = levels[i] / 255.0;
        return nodes;
    }

    /// <summary>Works out the table: the exact Pictures.finish (before its 8 bits) at every node colour.</summary>
    /// <param name="nodes">Node positions per channel, sRGB 0..1, rising, from 0 to 1 (default: DefaultNodes).</param>
    public static AdjustLut Build(AdjustChain chain, bool colour, double brightness, ReadOnlySpan<double> nodes = default)
    {
        double[] nd = nodes.IsEmpty ? s_defaultNodes : nodes.ToArray();
        if (nd.Length != Size || nd[0] != 0 || nd[Size - 1] != 1)
            throw new ArgumentException($"{Size} nodes from 0 to 1 are needed", nameof(nodes));
        for (int i = 1; i < Size; i++)
            if (!(nd[i] > nd[i - 1])) throw new ArgumentException("the nodes must rise", nameof(nodes));
        var lin0 = new double[Size];
        for (int i = 0; i < Size; i++) lin0[i] = Srgb.ToLinear(nd[i]);       // the first srgb_to_linear, as for bytes
        var table = new float[Size * Size * Size * 4];
        Parallel.For(0, Size, i => BuildSlice(table, i, lin0, chain, colour, brightness));
        return new AdjustLut(table, nd);
    }

    [MethodImpl(MethodImplOptions.AggressiveOptimization)]
    private static void BuildSlice(float[] table, int i, double[] lin0, AdjustChain chain, bool colour, double brightness)
    {
        for (int j = 0; j < Size; j++)
            for (int k = 0; k < Size; k++)
            {
                double r = lin0[i], g = lin0[j], b = lin0[k];
                if (!chain.IsEmpty)
                {
                    chain.ApplyFromLinear(ref r, ref g, ref b);
                    r = Srgb.ToLinear(r);
                    g = Srgb.ToLinear(g);
                    b = Srgb.ToLinear(b);
                }
                int o = ((i * Size + j) * Size + k) * 4;
                if (colour)
                {
                    table[o] = (float)(PictureFinish.Shown(r, brightness) * 255.0);
                    table[o + 1] = (float)(PictureFinish.Shown(g, brightness) * 255.0);
                    table[o + 2] = (float)(PictureFinish.Shown(b, brightness) * 255.0);
                }
                else
                {
                    float v = (float)(PictureFinish.Shown(AdjustNum.Luma(r, g, b), brightness) * 255.0);
                    table[o] = v;
                    table[o + 1] = v;
                    table[o + 2] = v;
                }
            }
    }

    /// <summary>The table on a packed 8-bit RGB picture (src and dst may be the same).</summary>
    public unsafe void Apply(byte[] src, byte[] dst, int width, int height)
    {
        long need = 3L * width * height;
        if (width <= 0 || height <= 0 || src.Length < need || dst.Length < need)
            throw new ArgumentException($"{width} x {height} RGB needs {need} bytes");
        fixed (byte* s = src, d = dst)
            Apply(s, 3 * width, d, 3 * width, width, height, 3, false);
    }

    /// <summary>The table on 8-bit bitmap rows: stride in bytes, 3 or 4 bytes a pixel (the 4th is copied), RGB or
    /// BGR order. src and dst may be the same.</summary>
    public unsafe void Apply(byte* src, int srcStride, byte* dst, int dstStride, int width, int height,
                             int bytesPerPixel = 3, bool bgr = false)
    {
        if (bytesPerPixel is not (3 or 4)) throw new ArgumentOutOfRangeException(nameof(bytesPerPixel));
        nint sp = (nint)src, dp = (nint)dst;
        RowParallel.For(height, 16, (y0, y1) => ApplyRows((byte*)sp, srcStride, (byte*)dp, dstStride, width, y0, y1, bytesPerPixel, bgr));
    }

    [MethodImpl(MethodImplOptions.AggressiveOptimization)]
    private unsafe void ApplyRows(byte* src, int srcStride, byte* dst, int dstStride, int width, int y0, int y1, int bpp, bool bgr)
    {
        const int sN = Size * 4, sNN = Size * Size * 4;
        int ri = bgr ? 2 : 0, bi = bgr ? 0 : 2, ai = bpp == 4 ? 3 : 0;
        var half = Vector128.Create(0.5f);
        fixed (float* table = _table, fr = _fracR)
        fixed (int* oR = _offR, oG = _offG, oB = _offB)
        {
            for (int y = y0; y < y1; y++)
            {
                byte* s = src + (long)y * srcStride;
                byte* d = dst + (long)y * dstStride;
                for (int x = 0; x < width; x++, s += bpp, d += bpp)
                {
                    int r = s[ri], g = s[1], b = s[bi];
                    float* p = table + oR[r] + oG[g] + oB[b];
                    var tb = Vector128.Create(fr[b]);
                    var tg = Vector128.Create(fr[g]);
                    var tr = Vector128.Create(fr[r]);
                    var v000 = Vector128.Load(p);
                    var v001 = Vector128.Load(p + 4);
                    var v010 = Vector128.Load(p + sN);
                    var v011 = Vector128.Load(p + sN + 4);
                    var v100 = Vector128.Load(p + sNN);
                    var v101 = Vector128.Load(p + sNN + 4);
                    var v110 = Vector128.Load(p + sNN + sN);
                    var v111 = Vector128.Load(p + sNN + sN + 4);
                    var c00 = v000 + (v001 - v000) * tb;
                    var c01 = v010 + (v011 - v010) * tb;
                    var c10 = v100 + (v101 - v100) * tb;
                    var c11 = v110 + (v111 - v110) * tb;
                    var c0 = c00 + (c01 - c00) * tg;
                    var c1 = c10 + (c11 - c10) * tg;
                    var c = c0 + (c1 - c0) * tr;
                    var iv = Vector128.ConvertToInt32(c + half);    // the values are 0..255: truncation is the +0.5 rounding
                    byte a = s[ai];                                 // read before writing: src may be dst
                    d[ri] = (byte)iv.GetElement(0);
                    d[1] = (byte)iv.GetElement(1);
                    d[bi] = (byte)iv.GetElement(2);
                    if (bpp == 4) d[3] = a;
                }
            }
        }
    }
}
