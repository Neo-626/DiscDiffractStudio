using System.Drawing.Imaging;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace DiscDiffractStudio.Model;

/// <summary>The diffraction preview, drawn here in the window (nothing about the picture may
/// wait for the engine). The engine hands over a kit once per object and geometry (dvdgrating/engine.py,
/// cmd_preview_kit): the response tables of the carriers, the nominal pose, and per view the picture before any
/// adjustment with its channel, gain and share of the turns. From it this class works out what
/// project.preview / viewing.render_grid work out, for any pose, adjustment and brightness, in a few ms:
/// <code>
///   level  = valid * gain * brightness * channel(linear(adjusted picture))          (presets, multiview.Picture.build)
///   share  = round(level in 32 steps, with the cell's dither) * the view's share of the turns   (Picture.area_shares)
///   XYZ    = (1 - sum of shares) * response(filler, u) + sum of share * response(carrier, u * stretch)
/// </code>
/// then the blur, the exposure and sRGB as viewing.xyz_to_srgb8. Checked against the engine's own preview:
/// the mean difference is under 1.2 of 255 levels.
/// <para>The exposure is fixed per kit: white is what a pure white picture shows at the design pose. So a darker
/// picture, a lower brightness or exposure show darker here, as they do on the disc (the engine's own preview
/// sets the exposure by the picture itself, which hides them).</para>
/// One thread at a time works with a kit (the window's preview worker).</summary>
public sealed class PreviewKit
{
    /// <summary>The adjustments the picture is shown with: the project's layer, the object's own, the brightness.</summary>
    public sealed record Tone(JsonNode? All, JsonNode? Own, double Brightness)
    {
        public string Key { get; } = PyJson.Dumps(All, null) + "&" + PyJson.Dumps(Own, null) + "|" + Brightness.ToString("R", CultureInfo.InvariantCulture);
    }

    sealed class View
    {
        public float[] Table = [];
        public double Factor, Gain;
        public int Channel;                                  // 0 luminance, 1 R, 2 G, 3 B
        public byte[]? Rgb;                                  // H x W x 3, sRGB, before any adjustment
        public float[]? Valid;                               // how much of the cell is the picture's
        public float[]? Stretch;
        public float[]? Share;                               // as built (a kit that does not follow the adjustments)
    }

    public int Width { get; private set; }
    public int Height { get; private set; }
    /// <summary>The adjustments and the brightness are worked in here; false: the kit holds for those it was made with.</summary>
    public bool FollowsTone { get; private set; }
    public int Views => views.Count;

    int n, levels, quarter;
    double uMax, blurPx;
    double? planeDeg;
    float[] gx = [], gy = [], dither = [], offLayout = [], offPicture = [];
    bool[] inside = [];
    double[] eyeLeft = [], eyeRight = [], lamp = [];
    readonly List<View> views = [];
    double? white;
    string? sharesKey;
    float[][]? sharesKept;

    // ---- reading the engine's answer ---------------------------------------------------------------------------
    static byte[] Bytes(JsonNode? node)
    {
        if (node is JsonValue v)
        {
            if (v.TryGetValue(out JsonElement e) && e.ValueKind == JsonValueKind.String) return e.GetBytesFromBase64();
            if (v.TryGetValue(out string? s) && s is not null) return Convert.FromBase64String(s);
        }
        throw new FormatException("预览底稿里少了一块数据。");
    }

    static float[] Floats(JsonNode? node, int count)
    {
        var b = Bytes(node);
        if (b.Length != 4 * count) throw new FormatException("预览底稿里的一块数据大小不对。");
        return MemoryMarshal.Cast<byte, float>(b).ToArray();
    }

    static double D(JsonNode? node) => Js.Float(node!);

    static double[] Vec(JsonNode? node) => node is JsonArray a && a.Count == 3 ? [D(a[0]), D(a[1]), D(a[2])] : throw new FormatException("预览底稿里的观看姿势不对。");

    public static PreviewKit Parse(JsonObject o)
    {
        var k = new PreviewKit
        {
            Width = (int)Js.Int(o["w"]!), Height = (int)Js.Int(o["h"]!), n = (int)Js.Int(o["n"]!), levels = (int)Js.Int(o["levels"]!),
            uMax = D(o["u_max"]), blurPx = D(o["blur_px"]), FollowsTone = Js.Truthy(o["tone"]),
        };
        int w = k.Width, h = k.Height, count = w * h;
        if (w < 2 || h < 2 || count > 1 << 22 || k.n < 2) throw new FormatException("预览底稿的大小不对。");
        var tables = new Dictionary<string, float[]>();
        foreach (var (key, t) in o["tables"] as JsonObject ?? []) tables[key] = Floats(t, 3 * k.n);
        float[] Table(JsonNode? key) => tables.TryGetValue(Js.Py(key) as string ?? "", out var t) ? t : throw new FormatException("预览底稿里少了一张响应表。");
        k.offLayout = Table(o["off_layout"]);
        k.offPicture = Table(o["off_picture"]);
        var ins = Bytes(o["inside"]);
        if (ins.Length != count) throw new FormatException("预览底稿里的一块数据大小不对。");
        k.inside = Array.ConvertAll(ins, b => b != 0);
        k.dither = Floats(o["dither"], count);
        var pose = o["pose"] as JsonObject ?? throw new FormatException("预览底稿里没有观看姿势。");
        k.eyeLeft = Vec(pose["left"]);
        k.eyeRight = Vec(pose["right"]);
        k.lamp = Vec(pose["lamp"]);
        k.planeDeg = Js.Py(pose["plane_deg"]) is null ? null : D(pose["plane_deg"]);
        k.quarter = (int)Js.Int(pose["quarter"]!);
        // the share of the picture written for the disc turned in its own plane, and how far either way (absent: none;
        // a kit without the turns' range: 90 degrees clockwise)
        k.Turn90Share = Js.Py(o["turn90"]) is null ? 0.0 : D(o["turn90"]);
        k.SpinMax = k.Turn90Share > 0 ? (Js.Py(o["spin_max"]) is null ? 90.0 : D(o["spin_max"])) : 0.0;
        k.SpinMin = k.Turn90Share > 0 && Js.Py(o["spin_min"]) is not null ? D(o["spin_min"]) : 0.0;
        // the window's 大图 group: the way of turning used, the one recommended, the picture's span round the
        // hub, how far from its clock line the turned part begins (presets.spin_info)
        if (o["spin_group"] is JsonObject sg)
        {
            k.SpinWays = Js.Py(sg["ways"]) as string;
            k.SpinRecommended = Js.Py(sg["recommended"]) as string;
            k.SpinSpanDeg = Js.Py(sg["span_deg"]) is null ? 0.0 : D(sg["span_deg"]);
            k.SpinFromDeg = Js.Py(sg["from_deg"]) is null ? null : D(sg["from_deg"]);
        }
        var g = o["grid"] as JsonObject ?? throw new FormatException("预览底稿里没有取样的网格。");
        double step = D(g["step"]);
        k.gx = new float[count];
        k.gy = new float[count];
        if (Js.Py(g["kind"]) as string == "turned")
        {
            double a = D(g["deg"]) * Math.PI / 180.0, cx = D(g["cx"]), cy = D(g["cy"]), wm = D(g["w_mm"]), hm = D(g["h_mm"]);
            double ca = Math.Cos(a), sa = Math.Sin(a);
            for (int y = 0; y < h; y++)
            {
                double ly = hm / 2 - (y + 0.5) * step;
                for (int x = 0; x < w; x++)
                {
                    double lx = -wm / 2 + (x + 0.5) * step;
                    k.gx[y * w + x] = (float)(cx + lx * ca - ly * sa);
                    k.gy[y * w + x] = (float)(cy + lx * sa + ly * ca);
                }
            }
        }
        else
        {
            double x0 = D(g["x0"]), y1 = D(g["y1"]);
            for (int y = 0; y < h; y++)
                for (int x = 0; x < w; x++)
                {
                    k.gx[y * w + x] = (float)(x0 + (x + 0.5) * step);
                    k.gy[y * w + x] = (float)(y1 - (y + 0.5) * step);
                }
        }
        foreach (var node in (o["views"] as JsonArray ?? []).Concat(o["extra"] as JsonArray ?? []))
        {
            if (node is not JsonObject v) continue;
            var view = new View { Table = Table(v["table"]), Stretch = Js.Py(v["stretch"]) is null ? null : Floats(v["stretch"], count) };
            if (v["rgb"] is not null)
            {
                view.Rgb = Bytes(v["rgb"]);
                if (view.Rgb.Length != 3 * count) throw new FormatException("预览底稿里的一块数据大小不对。");
                var valid = Bytes(v["valid"]);
                if (valid.Length != count) throw new FormatException("预览底稿里的一块数据大小不对。");
                view.Valid = Array.ConvertAll(valid, b => b / 255f);
                view.Factor = D(v["factor"]);
                view.Gain = D(v["gain"]);
                view.Channel = (Js.Py(v["channel"]) as string) switch { "R" => 1, "G" => 2, "B" => 3, _ => 0 };
            }
            else view.Share = Floats(v["share"], count);
            k.views.Add(view);
        }
        if (k.views.Count == 0) throw new FormatException("预览底稿里没有画面。");
        if (k.views.Any(v => v.Rgb is null)) k.FollowsTone = false;
        return k;
    }

    // ---- the shares of the views (they change with the adjustments) ------------------------------------------------
    float[][] Shares(Tone tone)
    {
        string key = FollowsTone ? tone.Key : "";
        if (sharesKept is not null && sharesKey == key) return sharesKept;
        var shares = new float[views.Count][];
        AdjustLut? lut = null;
        if (FollowsTone)
        {
            AdjustChain chain;
            try { chain = AdjustChain.Compile(Adjust.Chain(tone.All, tone.Own)); }
            catch (AdjustError) { chain = AdjustChain.None; }
            if (!chain.IsEmpty) lut = AdjustLut.Build(chain, colour: true, brightness: 1.0);
        }
        var seen = new Dictionary<(byte[], int, double, double), int>();       // views that show the same picture
        for (int v = 0; v < views.Count; v++)
        {
            var view = views[v];
            if (view.Rgb is null) { shares[v] = view.Share!; continue; }
            var same = (view.Rgb, view.Channel, view.Gain, view.Factor);
            if (seen.TryGetValue(same, out int first) && ReferenceEquals(views[first].Valid, view.Valid)) { shares[v] = shares[first]; continue; }
            seen[same] = v;
            shares[v] = Share(view, lut, tone.Brightness);
        }
        sharesKey = key;
        sharesKept = shares;
        return shares;
    }

    float[] Share(View view, AdjustLut? lut, double brightness)
    {
        int count = Width * Height;
        var share = new float[count];
        byte[] rgb = view.Rgb!;
        byte[]? rented = null;
        if (lut is not null)
        {
            rented = System.Buffers.ArrayPool<byte>.Shared.Rent(3 * count);
            lut.Apply(rgb, rented, Width, Height);
            rgb = rented;
        }
        var lin = Srgb.ByteToLinearArray;
        double gain = view.Gain * brightness, factor = view.Factor;
        int ch = view.Channel, lv = levels;
        var valid = view.Valid!;
        var src = rgb;
        RowParallel.For(count, 8192, (p0, p1) =>
        {
            for (int p = p0; p < p1; p++)
            {
                int i = 3 * p;
                double r = lin[src[i]], g = lin[src[i + 1]], b = lin[src[i + 2]];
                double c = ch switch { 1 => r, 2 => g, 3 => b, _ => AdjustNum.Luma(r, g, b) };
                double level = Math.Clamp(valid[p] * gain * c, 0.0, 1.0);
                double q = Math.Clamp(Math.Floor((level + dither[p]) * lv + 0.5), 0.0, lv) / lv;
                share[p] = (float)(q * factor);
            }
        });
        if (rented is not null) System.Buffers.ArrayPool<byte>.Shared.Return(rented);
        return share;
    }

    /// <summary>The shares of a pure white picture, no adjustment, full brightness: what the exposure is set by.</summary>
    float[][] WhiteShares()
    {
        var shares = new float[views.Count][];
        int count = Width * Height;
        for (int v = 0; v < views.Count; v++)
        {
            var view = views[v];
            if (view.Rgb is null) { shares[v] = view.Share!; continue; }
            var s = new float[count];
            for (int p = 0; p < count; p++)
            {
                double level = Math.Clamp(view.Valid![p] * view.Gain, 0.0, 1.0);
                s[p] = (float)(Math.Clamp(Math.Floor((level + dither[p]) * levels + 0.5), 0.0, levels) / levels * view.Factor);
            }
            shares[v] = s;
        }
        return shares;
    }

    // ---- the pose ---------------------------------------------------------------------------------------------------
    static double[] Quarters(double[] v, int k)
    {
        double x = v[0], y = v[1];
        for (int i = ((k % 4) + 4) % 4; i > 0; i--) (x, y) = (-y, x);
        return [x, y, v[2]];
    }

    /// <summary>The share of the picture written for the disc turned in its own plane (0: none).</summary>
    public double Turn90Share { get; private set; }

    /// <summary>How far that part asks the disc to be turned at most: clockwise (positive) and counter-clockwise
    /// (negative or 0), degrees (the preview's 转盘 slider runs over them).</summary>
    public double SpinMax { get; private set; }
    public double SpinMin { get; private set; }

    /// <summary>大图: "both" (对称) or "clockwise" (顺时针), the way used; null: no turned part.</summary>
    public string? SpinWays { get; private set; }
    public string? SpinRecommended { get; private set; }
    public double SpinSpanDeg { get; private set; }
    public double? SpinFromDeg { get; private set; }

    /// <summary>The eyes and the lamp with the disc turned spinDeg clockwise in its own plane: seen from the disc they go
    /// that far counter-clockwise about the hub (viewing.plane_turned; quarter turns exactly).</summary>
    static double[] Spun(double[] p, double spinDeg)
    {
        if (spinDeg == 0) return p;
        double q = spinDeg / 90.0;
        if (Math.Abs(q - Math.Round(q)) < 1e-9) return Quarters(p, (int)Math.Round(q));
        double b = spinDeg * Math.PI / 180.0;
        return [Math.Cos(b) * p[0] - Math.Sin(b) * p[1], Math.Sin(b) * p[0] + Math.Cos(b) * p[1], p[2]];
    }

    /// <summary>viewing.Pose.turned, then plane_turned / quarter_turned as project.preview applies them (spinDeg: the
    /// disc first turned that many degrees clockwise in its own plane, any angle; negative: counter-clockwise).</summary>
    double[] Posed(double[] v, double turnDeg, double tiltDeg, double spinDeg = 0)
    {
        double a = turnDeg * Math.PI / 180.0, t = tiltDeg * Math.PI / 180.0;
        double x = Math.Cos(a) * v[0] + Math.Sin(a) * v[2], y = v[1], z = -Math.Sin(a) * v[0] + Math.Cos(a) * v[2];
        double[] p = [x, Math.Cos(t) * y - Math.Sin(t) * z, Math.Sin(t) * y + Math.Cos(t) * z];
        p = Spun(p, spinDeg);
        if (planeDeg is double deg)
        {
            double q = deg / 90.0;
            if (Math.Abs(q - Math.Round(q)) < 1e-9) return Quarters(p, (int)Math.Round(q));
            double b = deg * Math.PI / 180.0;
            return [Math.Cos(b) * p[0] - Math.Sin(b) * p[1], Math.Sin(b) * p[0] + Math.Cos(b) * p[1], p[2]];
        }
        return Quarters(p, quarter);
    }

    // ---- what one eye sees -------------------------------------------------------------------------------------------
    /// <summary>Linear XYZ (3 a point) as viewing.render_grid works it out, the blur included.</summary>
    float[] Render(double[] eye, double[] light, float[][] shares)
    {
        int w = Width, h = Height, top = n - 1;
        var xyz = new float[3 * w * h];
        double scale = top / uMax;
        var vs = views;
        RowParallel.For(h, 4, (y0, y1) =>
        {
            for (int p = y0 * w; p < y1 * w; p++)
            {
                double X = gx[p], Y = gy[p];
                double dx = eye[0] - X, dy = eye[1] - Y, d = Math.Sqrt(dx * dx + dy * dy + eye[2] * eye[2]);
                double ax = dx / d, ay = dy / d;
                dx = light[0] - X;
                dy = light[1] - Y;
                d = Math.Sqrt(dx * dx + dy * dy + light[2] * light[2]);
                ax += dx / d;
                ay += dy / d;
                double u = (ax * Y - ay * X) / Math.Sqrt(X * X + Y * Y);          // viewing.tangential_u
                int o = 3 * p;
                if (!inside[p])
                {
                    Look(offLayout, u, scale, top, 1f, xyz, o);
                    continue;
                }
                float total = 0;
                for (int v = 0; v < vs.Count; v++)
                {
                    float sh = shares[v][p];
                    if (sh <= 0) continue;
                    total += sh;
                    Look(vs[v].Table, vs[v].Stretch is { } st ? u * st[p] : u, scale, top, sh, xyz, o);
                }
                Look(offPicture, u, scale, top, 1f - total, xyz, o);
            }
        });
        if (blurPx > 0) Blur(xyz, w, h, blurPx);
        return xyz;
    }

    /// <summary>np.interp(|u|, the table's u, the table) times `weight`, added to xyz[o..o+2].</summary>
    static void Look(float[] table, double u, double scale, int top, float weight, float[] xyz, int o)
    {
        double a = Math.Abs(u) * scale;
        if (!(a >= 0)) a = 0;                                                  // the hub itself: no direction
        if (a > top) a = top;
        int i = Math.Min((int)a, top - 1);
        float f = (float)(a - i);
        int t = 3 * i;
        xyz[o] += weight * (table[t] + (table[t + 3] - table[t]) * f);
        xyz[o + 1] += weight * (table[t + 1] + (table[t + 4] - table[t + 1]) * f);
        xyz[o + 2] += weight * (table[t + 2] + (table[t + 5] - table[t + 2]) * f);
    }

    /// <summary>scipy.ndimage.gaussian_filter(sigma, mode "nearest") on each of the three planes.</summary>
    static void Blur(float[] xyz, int w, int h, double sigma)
    {
        int radius = (int)(4.0 * sigma + 0.5);
        if (radius < 1) return;
        var kernel = new float[2 * radius + 1];
        double sum = 0;
        for (int i = -radius; i <= radius; i++) sum += kernel[i + radius] = (float)Math.Exp(-0.5 * i * i / (sigma * sigma));
        for (int i = 0; i < kernel.Length; i++) kernel[i] = (float)(kernel[i] / sum);
        var tmp = new float[xyz.Length];
        RowParallel.For(h, 8, (y0, y1) =>
        {
            for (int y = y0; y < y1; y++)
                for (int x = 0; x < w; x++)
                {
                    float a = 0, b = 0, c = 0;
                    for (int i = -radius; i <= radius; i++)
                    {
                        int s = 3 * (y * w + Math.Clamp(x + i, 0, w - 1));
                        float kw = kernel[i + radius];
                        a += kw * xyz[s];
                        b += kw * xyz[s + 1];
                        c += kw * xyz[s + 2];
                    }
                    int o = 3 * (y * w + x);
                    tmp[o] = a;
                    tmp[o + 1] = b;
                    tmp[o + 2] = c;
                }
        });
        RowParallel.For(h, 8, (y0, y1) =>
        {
            for (int y = y0; y < y1; y++)
                for (int x = 0; x < w; x++)
                {
                    float a = 0, b = 0, c = 0;
                    for (int i = -radius; i <= radius; i++)
                    {
                        int s = 3 * (Math.Clamp(y + i, 0, h - 1) * w + x);
                        float kw = kernel[i + radius];
                        a += kw * tmp[s];
                        b += kw * tmp[s + 1];
                        c += kw * tmp[s + 2];
                    }
                    int o = 3 * (y * w + x);
                    xyz[o] = a;
                    xyz[o + 1] = b;
                    xyz[o + 2] = c;
                }
        });
    }

    /// <summary>np.percentile(the Y of both eyes, 99.7).</summary>
    static double Percentile(float[] a, float[] b, double percent)
    {
        var y = new float[(a.Length + b.Length) / 3];
        int k = 0;
        for (int i = 1; i < a.Length; i += 3) y[k++] = a[i];
        for (int i = 1; i < b.Length; i += 3) y[k++] = b[i];
        Array.Sort(y);
        double at = (y.Length - 1) * percent / 100.0;
        int lo = (int)Math.Floor(at), hi = Math.Min(lo + 1, y.Length - 1);
        return y[lo] + (y[hi] - y[lo]) * (at - lo);
    }

    /// <summary>The exposure: what a pure white picture shows at the design pose (a kit that does not follow the
    /// adjustments: its own picture, as the engine's preview).</summary>
    double White()
    {
        if (white is double known) return known;
        var shares = FollowsTone ? WhiteShares() : Shares(new Tone(null, null, 1.0));
        double wv = Percentile(Render(Posed(eyeLeft, 0, 0), Posed(lamp, 0, 0), shares), Render(Posed(eyeRight, 0, 0), Posed(lamp, 0, 0), shares), 99.7);
        white = wv = wv > 1e-12 ? wv : 1.0;
        return wv;
    }

    // ---- to the screen -------------------------------------------------------------------------------------------
    static readonly float[] Gamma = MakeGamma();

    static float[] MakeGamma()
    {
        var t = new float[4097];
        for (int i = 0; i < t.Length; i++) t[i] = (float)(Srgb.FromLinear(i / 4096.0) * 255.0);
        return t;
    }

    static byte ToByte(double v)
    {
        double a = Math.Clamp(v, 0.0, 1.0) * 4096.0;
        int i = Math.Min((int)a, 4095);
        return (byte)(Gamma[i] + (Gamma[i + 1] - Gamma[i]) * (a - i) + 0.5);
    }

    /// <summary>viewing.xyz_to_srgb8 into a bitmap (turned upright for an object laid on its side; upright also when the
    /// disc is turned in its own plane, as project.preview shows it).</summary>
    Bitmap Shown(float[] xyz, double whiteY, double spinDeg = 0)
    {
        int w = Width, h = Height;
        var bgra = new byte[4 * w * h];
        RowParallel.For(w * h, 8192, (p0, p1) =>
        {
            for (int p = p0; p < p1; p++)
            {
                double X = xyz[3 * p] / whiteY, Y = xyz[3 * p + 1] / whiteY, Z = xyz[3 * p + 2] / whiteY;
                double r = 3.2406 * X - 1.5372 * Y - 0.4986 * Z, g = -0.9689 * X + 1.8758 * Y + 0.0415 * Z, b = 0.0557 * X - 0.2040 * Y + 1.0570 * Z;
                double low = Math.Min(r, Math.Min(g, b));
                if (low < 0)                                                  // out of gamut: toward grey of the same luminance
                {
                    double t = Y / Math.Max(Y - low, 1e-12);
                    r = Y + (r - Y) * t;
                    g = Y + (g - Y) * t;
                    b = Y + (b - Y) * t;
                }
                r = Math.Max(r, 0.0);
                g = Math.Max(g, 0.0);
                b = Math.Max(b, 0.0);
                double high = Math.Max(r, Math.Max(g, b));
                if (high > 1.0)
                {
                    double s = Math.Max(high, 1e-12);
                    r /= s;
                    g /= s;
                    b /= s;
                }
                int o = 4 * p;
                bgra[o] = ToByte(b);
                bgra[o + 1] = ToByte(g);
                bgra[o + 2] = ToByte(r);
                bgra[o + 3] = 255;
            }
        });
        var bmp = new Bitmap(w, h, PixelFormat.Format32bppPArgb);
        var data = bmp.LockBits(new Rectangle(0, 0, w, h), ImageLockMode.WriteOnly, PixelFormat.Format32bppPArgb);
        try
        {
            for (int y = 0; y < h; y++) Marshal.Copy(bgra, y * 4 * w, data.Scan0 + y * data.Stride, 4 * w);
        }
        finally { bmp.UnlockBits(data); }
        int k = (planeDeg is null ? quarter : 0) % 4;                              // np.rot90(image, -k): k quarter turns clockwise
        k = (k + 4) % 4;
        if (k == 1) bmp.RotateFlip(RotateFlipType.Rotate90FlipNone);
        else if (k == 2) bmp.RotateFlip(RotateFlipType.Rotate180FlipNone);
        else if (k == 3) bmp.RotateFlip(RotateFlipType.Rotate270FlipNone);
        return bmp;
    }

    /// <summary>What the left and the right eye see with these adjustments, the disc turned and tilted by some degrees
    /// (project.preview; spinDeg: first turned that much clockwise in its own plane): two bitmaps the caller owns.</summary>
    public (Bitmap Left, Bitmap Right) Picture(Tone tone, double turnDeg, double tiltDeg, double spinDeg = 0)
    {
        double whiteY = White();
        var shares = Shares(tone);
        var light = Posed(lamp, turnDeg, tiltDeg, spinDeg);
        var left = Render(Posed(eyeLeft, turnDeg, tiltDeg, spinDeg), light, shares);
        var right = Render(Posed(eyeRight, turnDeg, tiltDeg, spinDeg), light, shares);
        return (Shown(left, whiteY, spinDeg), Shown(right, whiteY, spinDeg));
    }

    /// <summary>The same as raw sRGB bytes (r, g, b a point, turned upright as the bitmaps are) with a given exposure:
    /// to compare with the engine's preview. white null: this kit's own exposure.</summary>
    internal (byte[] Left, byte[] Right, double White) Raw(Tone tone, double turnDeg, double tiltDeg, double? whiteY = null, double spinDeg = 0)
    {
        double wv = whiteY ?? White();
        var shares = Shares(tone);
        var light = Posed(lamp, turnDeg, tiltDeg, spinDeg);
        byte[] Rgb(float[] xyz)
        {
            using var bmp = Shown(xyz, wv, spinDeg);
            var data = bmp.LockBits(new Rectangle(0, 0, bmp.Width, bmp.Height), ImageLockMode.ReadOnly, PixelFormat.Format32bppPArgb);
            try
            {
                var rgb = new byte[3 * bmp.Width * bmp.Height];
                for (int y = 0; y < bmp.Height; y++)
                    for (int x = 0; x < bmp.Width; x++)
                    {
                        int s = y * data.Stride + 4 * x, o = 3 * (y * bmp.Width + x);
                        rgb[o] = Marshal.ReadByte(data.Scan0, s + 2);
                        rgb[o + 1] = Marshal.ReadByte(data.Scan0, s + 1);
                        rgb[o + 2] = Marshal.ReadByte(data.Scan0, s);
                    }
                return rgb;
            }
            finally { bmp.UnlockBits(data); }
        }
        return (Rgb(Render(Posed(eyeLeft, turnDeg, tiltDeg, spinDeg), light, shares)),
                Rgb(Render(Posed(eyeRight, turnDeg, tiltDeg, spinDeg), light, shares)), wv);
    }
}
