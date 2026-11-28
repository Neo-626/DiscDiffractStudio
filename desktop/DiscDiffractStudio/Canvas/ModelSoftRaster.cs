// The 3D view's fallback when there is no OpenGL driver (only Windows' "GDI Generic" GL 1.1): a software rasteriser
// in C#: vertex stage, triangle setup + binning into 8-row bands,
// the bands rasterised in parallel (half-space edge functions, z-buffer, perspective-correct UV, nearest texel, the
// alpha cut, per-vertex lighting), drawn the same way as the OpenGL view (ModelScene.cs: lights, sRGB, grey).
using System.Numerics;
using System.Runtime.InteropServices;
using DiscDiffractStudio.Model;

namespace DiscDiffractStudio.Canvas;

internal sealed unsafe class ModelSoftRaster : IDisposable
{
    public int W { get; private set; }
    public int H { get; private set; }
    /// <summary>0x00RRGGBB per pixel, top row first (pinned: a Bitmap is laid over it for the overlay).</summary>
    public int[] Color { get; private set; } = [];
    /// <summary>NDC z of the nearest surface per pixel (+∞: nothing).</summary>
    public float[] Depth { get; private set; } = [];
    Bitmap? overlayBitmap;

    readonly DdMesh m;
    readonly float[] sx, sy, sz, siw, sl;
    readonly int[] tb0, tb1, triPart;
    readonly int[][] tex;
    int[] counts = [], starts = [], list = [];
    const int BH = 8;

    static readonly float[] ToLinear = MakeToLinear();
    static readonly byte[] ToSrgb = MakeToSrgb();
    const int SrgbSteps = 4095;

    public ModelSoftRaster(DdMesh mesh)
    {
        m = mesh;
        int nv = m.VertexCount, nt = m.TriangleCount;
        sx = new float[nv]; sy = new float[nv]; sz = new float[nv]; siw = new float[nv]; sl = new float[nv];
        tb0 = new int[nt]; tb1 = new int[nt]; triPart = new int[nt];
        Array.Fill(triPart, -1);
        for (int p = 0; p < m.Parts.Length; p++)
        {
            var part = m.Parts[p];
            Array.Fill(triPart, p, part.FirstIndex / 3, part.IndexCount / 3);
        }
        tex = m.Textures.Select(t => MemoryMarshal.Cast<byte, int>(t.Rgba.AsSpan()).ToArray()).ToArray();
    }

    static float[] MakeToLinear()
    {
        var t = new float[256];
        for (int i = 0; i < 256; i++) t[i] = MathF.Pow(i / 255f, ModelScene.Gamma);
        return t;
    }

    static byte[] MakeToSrgb()
    {
        var t = new byte[SrgbSteps + 1];
        for (int i = 0; i <= SrgbSteps; i++) t[i] = (byte)Math.Clamp((int)MathF.Round(255f * MathF.Pow(i / (float)SrgbSteps, 1f / ModelScene.Gamma)), 0, 255);
        return t;
    }

    public void Resize(int w, int h)
    {
        if (w == W && h == H && Color.Length == w * h) return;
        overlayBitmap?.Dispose();
        overlayBitmap = null;
        W = w;
        H = h;
        Color = GC.AllocateArray<int>(w * h, pinned: true);
        Depth = new float[w * h];
    }

    /// <summary>A Bitmap over the colour buffer (GDI+ draws the overlay straight into it).</summary>
    public Bitmap OverlayBitmap() =>
        overlayBitmap ??= new Bitmap(W, H, W * 4, System.Drawing.Imaging.PixelFormat.Format32bppRgb, Marshal.UnsafeAddrOfPinnedArrayElement(Color, 0));

    public void Clear(Rectangle r, int rgb)
    {
        r.Intersect(new Rectangle(0, 0, W, H));
        if (r.Width <= 0 || r.Height <= 0) return;
        Parallel.For(r.Top, r.Bottom, y =>
        {
            Array.Fill(Color, rgb, y * W + r.Left, r.Width);
            Array.Fill(Depth, float.PositiveInfinity, y * W + r.Left, r.Width);
        });
    }

    /// <summary>Draw the parts shown into the rectangle `r` of the buffer (top-left origin).</summary>
    public void Draw(in ModelPass pass, Rectangle r, IReadOnlyList<bool> visible)
    {
        int vx = r.Left, vy = r.Top, vw = r.Width, vh = r.Height;
        if (vw <= 0 || vh <= 0) return;
        var M = pass.ViewProj;
        var eye = pass.Eye;
        var L = pass.Light;
        int nv = m.VertexCount, nt = m.TriangleCount;
        Parallel.For(0, (nv + 4095) / 4096, c =>
        {
            int v1 = Math.Min(nv, c * 4096 + 4096);
            fixed (float* P = m.Positions, N = m.Normals)
                for (int v = c * 4096; v < v1; v++)
                {
                    float x = P[3 * v], y = P[3 * v + 1], z = P[3 * v + 2];
                    float cx = x * M.M11 + y * M.M21 + z * M.M31 + M.M41;
                    float cy = x * M.M12 + y * M.M22 + z * M.M32 + M.M42;
                    float cz = x * M.M13 + y * M.M23 + z * M.M33 + M.M43;
                    float cw = x * M.M14 + y * M.M24 + z * M.M34 + M.M44;
                    if (cw < 1e-6f) { siw[v] = -1; continue; }
                    float iw = 1 / cw;
                    sx[v] = vx + (cx * iw * 0.5f + 0.5f) * vw;
                    sy[v] = vy + (0.5f - cy * iw * 0.5f) * vh;
                    sz[v] = cz * iw;
                    siw[v] = iw;
                    // the normal turned toward the eye (both sides of every surface are lit alike)
                    float nx = N[3 * v], ny = N[3 * v + 1], nz = N[3 * v + 2];
                    if (nx * (eye.X - x) + ny * (eye.Y - y) + nz * (eye.Z - z) < 0) { nx = -nx; ny = -ny; nz = -nz; }
                    float nn = nx * nx + ny * ny + nz * nz;
                    if (nn > 1e-12f) { float k = 1 / MathF.Sqrt(nn); nx *= k; ny *= k; nz *= k; }
                    float l0 = MathF.Max(0, nx * L.L0.X + ny * L.L0.Y + nz * L.L0.Z), l1 = MathF.Max(0, nx * L.L1.X + ny * L.L1.Y + nz * L.L1.Z);
                    float l2 = MathF.Max(0, nx * L.L2.X + ny * L.L2.Y + nz * L.L2.Z), l3 = MathF.Max(0, nx * L.L3.X + ny * L.L3.Y + nz * L.L3.Z);
                    if (L.Toon)
                    {
                        // 选光照: two flat levels, as the engine's 贴图原色两档明暗 splits lit from shadowed
                        float top = L.K.X + L.K.Y + L.K.Z + L.K3, got = L.K.X * l0 + L.K.Y * l1 + L.K.Z * l2 + L.K3 * l3;
                        sl[v] = top > 0 && got >= ModelLight.ToonSplit * top ? 1f : L.Shadow;
                    }
                    else sl[v] = L.K.W + L.K.X * l0 + L.K.Y * l1 + L.K.Z * l2 + L.K3 * l3;
                }
        });

        int nb = (H + BH - 1) / BH;
        Parallel.For(0, (nt + 8191) / 8192, c =>
        {
            int t1 = Math.Min(nt, c * 8192 + 8192);
            fixed (uint* I = m.Indices)
                for (int t = c * 8192; t < t1; t++)
                {
                    tb0[t] = -1;
                    int part = triPart[t];
                    if (part < 0 || part >= visible.Count || !visible[part]) continue;
                    uint i0 = I[3 * t], i1 = I[3 * t + 1], i2 = I[3 * t + 2];
                    if (siw[i0] < 0 || siw[i1] < 0 || siw[i2] < 0) continue;
                    float x0 = sx[i0], y0 = sy[i0], x1 = sx[i1], y1 = sy[i1], x2 = sx[i2], y2 = sy[i2];
                    float area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0);
                    if (MathF.Abs(area) < 1e-9f) continue;
                    float xmin = MathF.Min(x0, MathF.Min(x1, x2)), xmax = MathF.Max(x0, MathF.Max(x1, x2));
                    float ymin = MathF.Min(y0, MathF.Min(y1, y2)), ymax = MathF.Max(y0, MathF.Max(y1, y2));
                    if (xmax < vx || xmin > vx + vw - 1 || ymax < vy || ymin > vy + vh - 1) continue;
                    int a = Math.Max((int)ymin, vy), b = Math.Min((int)ymax, vy + vh - 1);
                    tb0[t] = a / BH;
                    tb1[t] = b / BH;
                }
        });
        if (counts.Length != nb) { counts = new int[nb]; starts = new int[nb + 1]; }
        Array.Clear(counts);
        for (int t = 0; t < nt; t++) { int a = tb0[t]; if (a < 0) continue; for (int k = a; k <= tb1[t]; k++) counts[k]++; }
        starts[0] = 0;
        for (int k = 0; k < nb; k++) starts[k + 1] = starts[k] + counts[k];
        if (list.Length < starts[nb]) list = new int[starts[nb] + starts[nb] / 4];
        Array.Copy(starts, counts, nb);                                   // counts reused as write cursors
        for (int t = 0; t < nt; t++) { int a = tb0[t]; if (a < 0) continue; for (int k = a; k <= tb1[t]; k++) list[counts[k]++] = t; }

        bool grey = pass.Grey;
        Parallel.For(0, nb, band =>
        {
            int by0 = Math.Max(band * BH, vy), by1 = Math.Min(band * BH + BH, vy + vh);
            if (by0 >= by1) return;
            fixed (uint* I = m.Indices) fixed (float* U = m.Uvs) fixed (int* C = Color) fixed (float* D = Depth)
            fixed (float* Lin = ToLinear) fixed (byte* Enc = ToSrgb)
                for (int k = starts[band]; k < starts[band + 1]; k++)
                {
                    int t = list[k];
                    var part = m.Parts[triPart[t]];
                    uint i0 = I[3 * t], i1 = I[3 * t + 1], i2 = I[3 * t + 2];
                    float x0 = sx[i0], y0 = sy[i0], x1 = sx[i1], y1 = sy[i1], x2 = sx[i2], y2 = sy[i2];
                    float area = (x1 - x0) * (y2 - y0) - (x2 - x0) * (y1 - y0);
                    if (area < 0) { (i1, i2) = (i2, i1); (x1, x2) = (x2, x1); (y1, y2) = (y2, y1); area = -area; }
                    float ia = 1 / area;
                    int xa = Math.Max((int)MathF.Floor(MathF.Min(x0, MathF.Min(x1, x2))), vx);
                    int xb = Math.Min((int)MathF.Ceiling(MathF.Max(x0, MathF.Max(x1, x2))), vx + vw - 1);
                    int ya = Math.Max((int)MathF.Floor(MathF.Min(y0, MathF.Min(y1, y2))), by0);
                    int yb = Math.Min((int)MathF.Ceiling(MathF.Max(y0, MathF.Max(y1, y2))), by1 - 1);
                    if (xa > xb || ya > yb) continue;
                    float z0 = sz[i0], z1 = sz[i1], z2 = sz[i2];
                    float w0 = siw[i0], w1 = siw[i1], w2 = siw[i2];
                    float u0 = U[2 * i0] * w0, u1 = U[2 * i1] * w1, u2 = U[2 * i2] * w2;
                    float v0 = U[2 * i0 + 1] * w0, v1 = U[2 * i1 + 1] * w1, v2 = U[2 * i2 + 1] * w2;
                    float s0 = sl[i0], s1 = sl[i1], s2 = sl[i2];
                    float a0x = -(y2 - y1), a1x = -(y0 - y2), a2x = -(y1 - y0);
                    var f = part.BaseColor;
                    float cut = part.CutAt * 255f;                         // < 0: opaque
                    int[]? tx = part.TextureId >= 0 ? tex[part.TextureId] : null;
                    int tw = tx is null ? 1 : m.Textures[part.TextureId].Width, th = tx is null ? 1 : m.Textures[part.TextureId].Height;
                    float fr = f.X, fg = f.Y, fb = f.Z, fa = f.W;
                    fixed (int* T = tx)
                        for (int y = ya; y <= yb; y++)
                        {
                            float py = y + 0.5f, px = xa + 0.5f;
                            float e0 = (x2 - x1) * (py - y1) - (y2 - y1) * (px - x1);
                            float e1 = (x0 - x2) * (py - y2) - (y0 - y2) * (px - x2);
                            float e2 = (x1 - x0) * (py - y0) - (y1 - y0) * (px - x0);
                            int row = y * W;
                            for (int x = xa; x <= xb; x++, e0 += a0x, e1 += a1x, e2 += a2x)
                            {
                                if (e0 < 0 || e1 < 0 || e2 < 0) continue;
                                float b0 = e0 * ia, b1 = e1 * ia, b2 = e2 * ia;
                                float z = b0 * z0 + b1 * z1 + b2 * z2;
                                int idx = row + x;
                                if (z >= D[idx]) continue;
                                float lr, lg, lb;
                                if (T != null)
                                {
                                    float iw = 1 / (b0 * w0 + b1 * w1 + b2 * w2);
                                    float u = (b0 * u0 + b1 * u1 + b2 * u2) * iw, v = (b0 * v0 + b1 * v1 + b2 * v2) * iw;
                                    u -= MathF.Floor(u);
                                    v -= MathF.Floor(v);
                                    int texel = T[Math.Min(th - 1, (int)(v * th)) * tw + Math.Min(tw - 1, (int)(u * tw))];
                                    if (cut >= 0 && (float)((uint)texel >> 24) * fa < cut) continue;
                                    lr = Lin[texel & 255] * fr;
                                    lg = Lin[(texel >> 8) & 255] * fg;
                                    lb = Lin[(texel >> 16) & 255] * fb;
                                }
                                else
                                {
                                    if (cut >= 0 && 255f * fa < cut) continue;
                                    lr = fr; lg = fg; lb = fb;
                                }
                                float s = b0 * s0 + b1 * s1 + b2 * s2;
                                if (grey)
                                {
                                    int g = Enc[(int)(Math.Clamp((0.2126f * lr + 0.7152f * lg + 0.0722f * lb) * s, 0f, 1f) * SrgbSteps)];
                                    C[idx] = (g << 16) | (g << 8) | g;
                                }
                                else
                                {
                                    int rr = Enc[(int)(Math.Clamp(lr * s, 0f, 1f) * SrgbSteps)];
                                    int gg = Enc[(int)(Math.Clamp(lg * s, 0f, 1f) * SrgbSteps)];
                                    int bb = Enc[(int)(Math.Clamp(lb * s, 0f, 1f) * SrgbSteps)];
                                    C[idx] = (rr << 16) | (gg << 8) | bb;
                                }
                                D[idx] = z;
                            }
                        }
                }
        });
    }

    public void Blit(IntPtr hwnd)
    {
        var bmi = new GlWin.BITMAPINFOHEADER { biSize = (uint)sizeof(GlWin.BITMAPINFOHEADER), biWidth = W, biHeight = -H, biPlanes = 1, biBitCount = 32 };
        IntPtr dc = GlWin.GetDC(hwnd);
        if (dc == IntPtr.Zero) return;
        try
        {
            fixed (int* p = Color) GlWin.SetDIBitsToDevice(dc, 0, 0, (uint)W, (uint)H, 0, 0, 0, (uint)H, p, ref bmi, 0);
            GlWin.GdiFlush();
        }
        finally { GlWin.ReleaseDC(hwnd, dc); }
    }

    public Bitmap Capture()
    {
        var bmp = new Bitmap(Math.Max(1, W), Math.Max(1, H), System.Drawing.Imaging.PixelFormat.Format32bppRgb);
        if (W == 0 || H == 0) return bmp;
        var d = bmp.LockBits(new Rectangle(0, 0, W, H), System.Drawing.Imaging.ImageLockMode.WriteOnly, bmp.PixelFormat);
        for (int y = 0; y < H; y++) Marshal.Copy(Color, y * W, d.Scan0 + y * d.Stride, W);
        bmp.UnlockBits(d);
        return bmp;
    }

    public void Dispose()
    {
        overlayBitmap?.Dispose();
        overlayBitmap = null;
    }
}
