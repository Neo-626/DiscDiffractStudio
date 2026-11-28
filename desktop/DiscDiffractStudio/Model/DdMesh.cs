using System.Numerics;
using System.Runtime.InteropServices;
using System.Text;

namespace DiscDiffractStudio.Model;

/// <summary>A DDMESH1 file that cannot be read (what is wrong with it, in words the window can show).</summary>
public sealed class DdMeshError(string message) : Exception(message);

/// <summary>glTF's alpha modes: OPAQUE, MASK (cut at AlphaCutoff), BLEND (the 3D view cuts it at 0.5).</summary>
public enum DdAlphaMode { Opaque = 0, Mask = 1, Blend = 2 }

/// <summary>One part of the model (a glTF primitive with its material): the triangles Indices[FirstIndex ..
/// FirstIndex + IndexCount).</summary>
public sealed record DdMeshPart(string Name, int FirstIndex, int IndexCount, int TextureId, Vector4 BaseColor, DdAlphaMode AlphaMode,
                                float AlphaCutoff, bool DoubleSided, bool HiddenByDefault)
{
    public int Triangles => IndexCount / 3;

    /// <summary>The alpha below which a pixel is left out: -1 for opaque parts, the cutoff for MASK, 0.5 for BLEND.</summary>
    public float CutAt => AlphaMode switch
    {
        DdAlphaMode.Mask => float.IsFinite(AlphaCutoff) ? AlphaCutoff : 0.5f,
        DdAlphaMode.Blend => 0.5f,
        _ => -1f,
    };
}

/// <summary>A base colour texture: Width x Height RGBA bytes, row 0 the picture's top row (glTF UV (0, 0) is its
/// top left corner).</summary>
public sealed class DdMeshTexture(int width, int height, byte[] rgba)
{
    public int Width { get; } = width;
    public int Height { get; } = height;
    public byte[] Rgba { get; } = rgba;
}

/// <summary>The posed model as the engine hands it to the window (command model_open writes it into a temporary
/// file). Little endian:
/// char[8] "DDMESH1\0", int32 version = 1, int32 nVertices, nIndices, nParts, nTextures, float32[3] bboxMin, bboxMax;
/// per texture int32 w, h, then w*h*4 bytes RGBA; per part int32 nameLen + UTF-8 name, int32 firstIndex, indexCount,
/// textureId (-1: none), float32[4] baseColorFactor, int32 alphaMode (0 opaque, 1 MASK, 2 BLEND), float32 alphaCutoff,
/// int32 doubleSided, int32 hiddenByDefault; then float32 positions[nV*3], normals[nV*3], uvs[nV*2], uint32
/// indices[nIndices]. Model coordinates: metres, +Y up, the model's front toward +Z.</summary>
public sealed class DdMesh
{
    public const int FormatVersion = 1;
    static readonly byte[] Magic = "DDMESH1\0"u8.ToArray();
    // far more than any model the window is for; a header beyond these is a broken file
    const int MaxVertices = 50_000_000, MaxIndices = 300_000_000, MaxParts = 100_000, MaxTextures = 10_000, MaxTextureSide = 16384;

    public required float[] Positions { get; init; }
    public required float[] Normals { get; init; }
    public required float[] Uvs { get; init; }
    public required uint[] Indices { get; init; }
    public required DdMeshPart[] Parts { get; init; }
    public required DdMeshTexture[] Textures { get; init; }
    /// <summary>The bounding box the file states.</summary>
    public Vector3 BoundsMin { get; init; }
    public Vector3 BoundsMax { get; init; }
    /// <summary>The box of each part's own vertices (measured here).</summary>
    public required (Vector3 Min, Vector3 Max)[] PartBounds { get; init; }
    public string Path { get; init; } = "";

    public int VertexCount => Positions.Length / 3;
    public int TriangleCount => Indices.Length / 3;

    public static DdMesh Read(string path)
    {
        try
        {
            using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read, 1 << 20);
            return Read(fs, path);
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or ArgumentException or NotSupportedException)
        {
            throw new DdMeshError("网格文件打不开：" + e.Message);
        }
    }

    /// <summary>Read a whole DDMESH1 stream (it must be seekable: its length is checked before anything large is
    /// allocated). Throws DdMeshError on anything that does not fit the format.</summary>
    public static DdMesh Read(Stream s, string path = "")
    {
        long length = s.Length;
        var r = new Reader(s, length);
        Span<byte> magic = stackalloc byte[8];
        r.Bytes(magic, "文件头");
        if (!magic.SequenceEqual(Magic))
            throw new DdMeshError("不是 DDMESH1 网格文件，开头不对");
        int version = r.Int("版本号");
        if (version != FormatVersion) throw new DdMeshError($"网格文件的版本是 {version}，这个程序只读版本 {FormatVersion}");
        int nV = r.Int("顶点数"), nI = r.Int("下标数"), nP = r.Int("部件数"), nT = r.Int("贴图数");
        if (nV <= 0 || nV > MaxVertices) throw new DdMeshError($"网格文件的顶点数不对：{nV}");
        if (nI <= 0 || nI > MaxIndices || nI % 3 != 0) throw new DdMeshError($"网格文件的三角形下标数不对：{nI}，要是 3 的倍数");
        if (nP <= 0 || nP > MaxParts) throw new DdMeshError($"网格文件的部件数不对：{nP}");
        if (nT < 0 || nT > MaxTextures) throw new DdMeshError($"网格文件的贴图数不对：{nT}");
        var bmin = new Vector3(r.Float("包围盒"), r.Float("包围盒"), r.Float("包围盒"));
        var bmax = new Vector3(r.Float("包围盒"), r.Float("包围盒"), r.Float("包围盒"));

        var textures = new DdMeshTexture[nT];
        for (int i = 0; i < nT; i++)
        {
            int w = r.Int("贴图大小"), h = r.Int("贴图大小");
            if (w <= 0 || h <= 0 || w > MaxTextureSide || h > MaxTextureSide)
                throw new DdMeshError($"网格文件的第 {i + 1} 张贴图大小不对：{w} × {h}");
            long bytes = (long)w * h * 4;
            if (bytes > int.MaxValue) throw new DdMeshError($"网格文件的第 {i + 1} 张贴图太大：{w} × {h}");
            r.Need(bytes, "贴图");
            var rgba = new byte[bytes];
            r.Bytes(rgba, "贴图");
            textures[i] = new DdMeshTexture(w, h, rgba);
        }

        var parts = new DdMeshPart[nP];
        for (int i = 0; i < nP; i++)
        {
            int nameLen = r.Int("部件名");
            if (nameLen < 0 || nameLen > 65536) throw new DdMeshError($"网格文件的第 {i + 1} 个部件名长度不对：{nameLen}");
            var nameBytes = new byte[nameLen];
            r.Need(nameLen, "部件名");
            r.Bytes(nameBytes, "部件名");
            string name = Encoding.UTF8.GetString(nameBytes);
            int first = r.Int("部件数据"), count = r.Int("部件数据"), tex = r.Int("部件数据");
            var factor = new Vector4(r.Float("部件数据"), r.Float("部件数据"), r.Float("部件数据"), r.Float("部件数据"));
            int mode = r.Int("部件数据");
            float cutoff = r.Float("部件数据");
            int twoSided = r.Int("部件数据"), hidden = r.Int("部件数据");
            string which = $"第 {i + 1} 个部件“{name}”";
            if (first < 0 || count < 0 || first % 3 != 0 || count % 3 != 0 || (long)first + count > nI)
                throw new DdMeshError($"网格文件的{which}的三角形范围不对：从 {first} 起 {count} 个下标，一共只有 {nI} 个");
            if (tex < -1 || tex >= nT) throw new DdMeshError($"网格文件的{which}用的贴图不存在：{tex}，一共只有 {nT} 张");
            if (mode is < 0 or > 2) throw new DdMeshError($"网格文件的{which}的透明方式不对：{mode}");
            if (!float.IsFinite(factor.X) || !float.IsFinite(factor.Y) || !float.IsFinite(factor.Z) || !float.IsFinite(factor.W))
                throw new DdMeshError($"网格文件的{which}的颜色不是数");
            parts[i] = new DdMeshPart(name, first, count, tex, factor, (DdAlphaMode)mode, cutoff, twoSided != 0, hidden != 0);
        }

        long need = (long)nV * 8 * 4 + (long)nI * 4;
        r.Need(need, "顶点和三角形");
        var pos = new float[nV * 3];
        var nrm = new float[nV * 3];
        var uv = new float[nV * 2];
        var idx = new uint[nI];
        r.Bytes(MemoryMarshal.AsBytes(pos.AsSpan()), "顶点位置");
        r.Bytes(MemoryMarshal.AsBytes(nrm.AsSpan()), "法线");
        r.Bytes(MemoryMarshal.AsBytes(uv.AsSpan()), "UV");
        r.Bytes(MemoryMarshal.AsBytes(idx.AsSpan()), "三角形下标");
        if (s.Position != length) throw new DdMeshError($"网格文件比内容多出 {length - s.Position} 个字节，写文件的程序和这里对格式的理解不一样");
        if (!BitConverter.IsLittleEndian) throw new DdMeshError("这台电脑不是小端字节序");

        uint bad = 0;
        foreach (uint k in idx) bad |= k >= (uint)nV ? 1u : 0u;
        if (bad != 0)
        {
            int at = Array.FindIndex(idx, k => k >= (uint)nV);
            throw new DdMeshError($"网格文件的第 {at} 个三角形下标 {idx[at]} 超出了顶点数 {nV}");
        }
        for (int i = 0; i < pos.Length; i++)
            if (!float.IsFinite(pos[i])) throw new DdMeshError($"网格文件的第 {i / 3} 个顶点的位置不是数");

        var bounds = new (Vector3, Vector3)[nP];
        for (int p = 0; p < nP; p++)
        {
            var lo = new Vector3(float.PositiveInfinity);
            var hi = new Vector3(float.NegativeInfinity);
            var part = parts[p];
            for (int k = part.FirstIndex; k < part.FirstIndex + part.IndexCount; k++)
            {
                int v = (int)idx[k];
                var q = new Vector3(pos[3 * v], pos[3 * v + 1], pos[3 * v + 2]);
                lo = Vector3.Min(lo, q);
                hi = Vector3.Max(hi, q);
            }
            bounds[p] = (lo, hi);
        }
        var mesh = new DdMesh
        {
            Positions = pos, Normals = nrm, Uvs = uv, Indices = idx, Parts = parts, Textures = textures, BoundsMin = bmin, BoundsMax = bmax,
            PartBounds = bounds, Path = path,
        };
        mesh.PrepareRayCast();                                            // here, off the window's thread
        return mesh;
    }

    // ---- where a ray meets the model (a click puts the pivot in the middle of the model along it) -----------------
    /// <summary>Triangles per block: a box round each block's triangles (in the file's order, within one part)
    /// lets a ray skip most of them.</summary>
    const int BlockTriangles = 256;
    int[]? partBlock;                                                     // the first block of each part; [nParts]: the count
    Vector3[]? blockLo, blockHi;

    /// <summary>The boxes of the blocks (done once; Read does it, a mesh made in memory on the first cast).</summary>
    public void PrepareRayCast()
    {
        if (partBlock is not null) return;
        var first = new int[Parts.Length + 1];
        for (int p = 0; p < Parts.Length; p++) first[p + 1] = first[p] + (Parts[p].Triangles + BlockTriangles - 1) / BlockTriangles;
        var lo = new Vector3[first[^1]];
        var hi = new Vector3[first[^1]];
        for (int p = 0; p < Parts.Length; p++)
        {
            int t0 = Parts[p].FirstIndex / 3, n = Parts[p].Triangles;
            for (int b = 0; b < first[p + 1] - first[p]; b++)
            {
                var l = new Vector3(float.PositiveInfinity);
                var h = new Vector3(float.NegativeInfinity);
                int end = Math.Min(n, (b + 1) * BlockTriangles);
                for (int t = b * BlockTriangles; t < end; t++)
                    for (int k = 0; k < 3; k++)
                    {
                        int v = (int)Indices[3 * (t0 + t) + k];
                        var q = new Vector3(Positions[3 * v], Positions[3 * v + 1], Positions[3 * v + 2]);
                        l = Vector3.Min(l, q);
                        h = Vector3.Max(h, q);
                    }
                lo[first[p] + b] = l;
                hi[first[p] + b] = h;
            }
        }
        blockLo = lo;
        blockHi = hi;
        partBlock = first;
    }

    /// <summary>Where the ray origin + t·dir (t &gt; 0) meets the triangles of the parts shown (all of them when
    /// `visible` is null): both faces count; a point an alpha cut leaves out (MASK, BLEND cut at 0.5, as drawn) does
    /// not. The number of hits and the t of the first and of the last (NaN when none). Möller–Trumbore, after a test
    /// of each part's box and each block's box.</summary>
    public (int Hits, float First, float Last) Cast(Vector3 origin, Vector3 dir, IReadOnlyList<bool>? visible)
    {
        PrepareRayCast();
        static float Inv(float d) => 1f / (MathF.Abs(d) > 1e-12f ? d : (d < 0 ? -1e-12f : 1e-12f));
        var inv = new Vector3(Inv(dir.X), Inv(dir.Y), Inv(dir.Z));
        int hits = 0;
        float tFirst = float.PositiveInfinity, tLast = float.NegativeInfinity;
        for (int p = 0; p < Parts.Length; p++)
        {
            if (visible is not null && p < visible.Count && !visible[p]) continue;
            var part = Parts[p];
            if (part.IndexCount == 0 || !Through(origin, inv, PartBounds[p].Min, PartBounds[p].Max)) continue;
            int t0 = part.FirstIndex / 3, n = part.Triangles, b0 = partBlock![p], nb = partBlock[p + 1] - b0;
            for (int b = 0; b < nb; b++)
            {
                if (!Through(origin, inv, blockLo![b0 + b], blockHi![b0 + b])) continue;
                int end = Math.Min(n, (b + 1) * BlockTriangles);
                for (int t = b * BlockTriangles; t < end; t++)
                {
                    int tri = t0 + t;
                    if (!Meet(tri, origin, dir, out float d, out float u, out float v)) continue;
                    if (part.CutAt >= 0 && CutAway(part, tri, u, v)) continue;
                    hits++;
                    if (d < tFirst) tFirst = d;
                    if (d > tLast) tLast = d;
                }
            }
        }
        return hits == 0 ? (0, float.NaN, float.NaN) : (hits, tFirst, tLast);
    }

    /// <summary>The ray meets the box (slabs; the box a little larger, so that a ray along a flat part still counts).</summary>
    static bool Through(Vector3 o, Vector3 inv, Vector3 lo, Vector3 hi)
    {
        var pad = new Vector3(1e-6f + 1e-5f * MathF.Max(hi.X - lo.X, MathF.Max(hi.Y - lo.Y, hi.Z - lo.Z)));
        var a = (lo - pad - o) * inv;
        var b = (hi + pad - o) * inv;
        var near = Vector3.Min(a, b);
        var far = Vector3.Max(a, b);
        float enter = MathF.Max(near.X, MathF.Max(near.Y, near.Z)), leave = MathF.Min(far.X, MathF.Min(far.Y, far.Z));
        return leave >= MathF.Max(enter, 0);
    }

    /// <summary>Möller–Trumbore: the ray meets triangle `tri` at distance t &gt; 0, barycentric (u, v) of its second and third corner.</summary>
    bool Meet(int tri, Vector3 o, Vector3 dir, out float t, out float u, out float v)
    {
        t = u = v = 0;
        var P = Positions;
        int i0 = 3 * (int)Indices[3 * tri], i1 = 3 * (int)Indices[3 * tri + 1], i2 = 3 * (int)Indices[3 * tri + 2];
        var p0 = new Vector3(P[i0], P[i0 + 1], P[i0 + 2]);
        var e1 = new Vector3(P[i1], P[i1 + 1], P[i1 + 2]) - p0;
        var e2 = new Vector3(P[i2], P[i2 + 1], P[i2 + 2]) - p0;
        var pv = Vector3.Cross(dir, e2);
        float det = Vector3.Dot(e1, pv);
        if (det == 0 || !float.IsFinite(det)) return false;
        float id = 1 / det;
        var s = o - p0;
        u = Vector3.Dot(s, pv) * id;
        if (u < 0 || u > 1) return false;
        var q = Vector3.Cross(s, e1);
        v = Vector3.Dot(dir, q) * id;
        if (v < 0 || u + v > 1) return false;
        t = Vector3.Dot(e2, q) * id;
        return t > 0;
    }

    /// <summary>The point (u, v) of the triangle is left out by its part's alpha cut (the nearest texel, as the
    /// software view samples it).</summary>
    bool CutAway(DdMeshPart part, int tri, float u, float v)
    {
        float cut = part.CutAt * 255f, fa = part.BaseColor.W;
        if (part.TextureId < 0 || part.TextureId >= Textures.Length) return 255f * fa < cut;
        int a = (int)Indices[3 * tri], b = (int)Indices[3 * tri + 1], c = (int)Indices[3 * tri + 2];
        float w = 1 - u - v;
        float tu = w * Uvs[2 * a] + u * Uvs[2 * b] + v * Uvs[2 * c];
        float tv = w * Uvs[2 * a + 1] + u * Uvs[2 * b + 1] + v * Uvs[2 * c + 1];
        if (!float.IsFinite(tu) || !float.IsFinite(tv)) return false;
        tu -= MathF.Floor(tu);
        tv -= MathF.Floor(tv);
        var tx = Textures[part.TextureId];
        int x = Math.Min(tx.Width - 1, (int)(tu * tx.Width)), y = Math.Min(tx.Height - 1, (int)(tv * tx.Height));
        return tx.Rgba[4 * (y * tx.Width + x) + 3] * fa < cut;
    }

    /// <summary>The box round the parts shown (all of them when none is; never empty).</summary>
    public (Vector3 Min, Vector3 Max) Box(IReadOnlyList<bool>? visible)
    {
        var lo = new Vector3(float.PositiveInfinity);
        var hi = new Vector3(float.NegativeInfinity);
        for (int p = 0; p < Parts.Length; p++)
        {
            if (visible is not null && p < visible.Count && !visible[p]) continue;
            if (Parts[p].IndexCount == 0) continue;
            lo = Vector3.Min(lo, PartBounds[p].Min);
            hi = Vector3.Max(hi, PartBounds[p].Max);
        }
        if (!(lo.X <= hi.X)) return visible is null ? (Vector3.Zero, Vector3.Zero) : Box(null);
        return (lo, hi);
    }

    /// <summary>The centre of that box and a radius round it (half its diagonal; at least a millimetre).</summary>
    public (Vector3 Centre, float Radius) Sphere(IReadOnlyList<bool>? visible)
    {
        var (lo, hi) = Box(visible);
        return ((lo + hi) * 0.5f, Math.Max(1e-3f, (hi - lo).Length() * 0.5f));
    }

    /// <summary>Reads with a clear message when the file ends too soon.</summary>
    sealed class Reader(Stream s, long length)
    {
        readonly byte[] four = new byte[4];

        public void Need(long bytes, string what)
        {
            if (length - s.Position < bytes)
                throw new DdMeshError($"网格文件不完整：读到{what}时文件就结束了，还要 {bytes} 字节，只剩 {length - s.Position}");
        }

        public void Bytes(Span<byte> into, string what)
        {
            Need(into.Length, what);
            s.ReadExactly(into);
        }

        public int Int(string what)
        {
            Bytes(four, what);
            return BitConverter.ToInt32(four, 0);
        }

        public float Float(string what)
        {
            Bytes(four, what);
            return BitConverter.ToSingle(four, 0);
        }
    }
}
