using System.Globalization;
using System.Numerics;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace DiscDiffractStudio.Model;

/// <summary>Something in an object that Python would refuse (ProjectError, TypeError, ValueError, ...): the object
/// then has no frame and is not drawn, as studio.model.Document.frame returns None.</summary>
public sealed class PlaceError(string message) : Exception(message);

/// <summary>Python's float(), int() and truthiness on values read from JSON (what Place does with them).</summary>
public static class Js
{
    static bool IsIntLiteral(string raw) => raw.IndexOfAny(['.', 'e', 'E']) < 0;

    public static bool Has(JsonObject o, string key) => o.ContainsKey(key);

    /// <summary>obj.get(key) is not None</summary>
    public static bool Given(JsonObject o, string key) => o.TryGetPropertyValue(key, out var n) && n is not null;

    public static JsonNode? Get(JsonObject o, string key) => o.TryGetPropertyValue(key, out var n) ? n : null;

    /// <summary>bool(value) as Python.</summary>
    public static bool Truthy(JsonNode? n)
    {
        switch (n)
        {
            case null: return false;
            case JsonArray a: return a.Count > 0;
            case JsonObject o: return o.Count > 0;
            case JsonValue v when v.TryGetValue(out JsonElement e):
                return e.ValueKind switch
                {
                    JsonValueKind.True => true,
                    JsonValueKind.False => false,
                    JsonValueKind.Null => false,
                    JsonValueKind.String => e.GetString()!.Length > 0,
                    JsonValueKind.Number => IsIntLiteral(e.GetRawText()) ? BigInteger.Parse(e.GetRawText(), CultureInfo.InvariantCulture) != 0
                                                                           : double.Parse(e.GetRawText(), CultureInfo.InvariantCulture) != 0,
                    _ => true,
                };
            case JsonValue v:
                if (v.TryGetValue(out bool b)) return b;
                if (v.TryGetValue(out string? s)) return s!.Length > 0;
                if (v.TryGetValue(out double d)) return d != 0;
                if (v.TryGetValue(out int i)) return i != 0;
                if (v.TryGetValue(out long l)) return l != 0;
                return true;
        }
        return true;
    }

    /// <summary>The value as Python's json.load has it: long/BigInteger for integer literals, double otherwise,
    /// bool, string; null for JSON null; the node itself for lists and dicts.</summary>
    public static object? Py(JsonNode? n)
    {
        switch (n)
        {
            case null: return null;
            case JsonArray or JsonObject: return n;
            case JsonValue v when v.TryGetValue(out JsonElement e):
                switch (e.ValueKind)
                {
                    case JsonValueKind.True: return true;
                    case JsonValueKind.False: return false;
                    case JsonValueKind.Null: return null;
                    case JsonValueKind.String: return e.GetString();
                    case JsonValueKind.Number:
                        string raw = e.GetRawText();
                        if (IsIntLiteral(raw)) return BigInteger.Parse(raw, CultureInfo.InvariantCulture);
                        return double.Parse(raw, NumberStyles.Float, CultureInfo.InvariantCulture);
                }
                return null;
            case JsonValue v:
                if (v.TryGetValue(out bool b)) return b;
                if (v.TryGetValue(out string? s)) return s;
                if (v.TryGetValue(out double d)) return d;
                if (v.TryGetValue(out float f)) return (double)f;
                if (v.TryGetValue(out int i)) return new BigInteger(i);
                if (v.TryGetValue(out long l)) return new BigInteger(l);
                return null;
        }
        return null;
    }

    /// <summary>float(value) as Python (TypeError / ValueError become PlaceError).</summary>
    public static double Float(JsonNode? n) => Float(Py(n));

    public static double Float(object? v)
    {
        switch (v)
        {
            case bool b: return b ? 1.0 : 0.0;
            case BigInteger i: return (double)i;
            case double d: return d;
            case string s: return FloatOfText(s);
        }
        throw new PlaceError("不是数");
    }

    static double FloatOfText(string s)
    {
        string t = s.Trim().Replace("_", "");
        string low = t.ToLowerInvariant().TrimStart('+');
        bool neg = low.StartsWith('-');
        if (neg) low = low[1..];
        if (low is "inf" or "infinity") return neg ? double.NegativeInfinity : double.PositiveInfinity;
        if (low == "nan") return double.NaN;
        if (t.Length == 0 || !double.TryParse(t, NumberStyles.Float, CultureInfo.InvariantCulture, out double d)
            || t.Contains("Infinity") || t.Contains("NaN"))
            throw new PlaceError($"{s} 不是数");
        return d;
    }

    /// <summary>int(value) as Python: whole numbers as they are, floats cut toward zero, text of digits.</summary>
    public static BigInteger Int(JsonNode? n) => Int(Py(n));

    public static BigInteger Int(object? v)
    {
        switch (v)
        {
            case bool b: return b ? 1 : 0;
            case BigInteger i: return i;
            case double d:
                if (double.IsNaN(d) || double.IsInfinity(d)) throw new PlaceError("不是有限的数");
                return new BigInteger(Math.Truncate(d));
            case string s:
                string t = s.Trim().Replace("_", "");
                if (t.Length > 0 && BigInteger.TryParse(t, NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture, out var r)) return r;
                throw new PlaceError($"{s} 不是整数");
        }
        throw new PlaceError("不是整数");
    }

    /// <summary>tuple(float(v) for v in value): a list, the characters of a text, the keys of a dict.</summary>
    public static double[] Floats(JsonNode? n)
    {
        switch (n)
        {
            case JsonArray a: return a.Select(Float).ToArray();
            case JsonObject o: return o.Select(kv => Float((object?)kv.Key)).ToArray();
            case JsonValue v when Py(v) is string s: return s.Select(ch => Float((object?)ch.ToString())).ToArray();
        }
        throw new PlaceError("不是一列数");
    }
}

/// <summary>presets.Place, the part that says where an object sits: its centre, its rectangle, its own size and how
/// it is turned (quarter turns or free). Same rules, same errors (dvdgrating/presets.py).</summary>
public sealed class Place
{
    public const double Radius = 43.0;
    public const double DefaultCell = 0.05;
    public const double ArrowUpright = 270.0;
    static readonly int[] Rotations = [0, 90, 180, 270];
    public static readonly Dictionary<int, int> SlotAngle = new() { [3] = 0, [12] = 90, [9] = 180, [6] = 270 };

    public readonly double Cell;
    public (double W, double H) Size;            // the rectangle on the disc (the box around a freely turned picture)
    public (double W, double H) OwnSize;         // the picture itself, upright
    public double TurnDeg;
    public bool Free;
    public double? Arrow;
    public double CX, CY;
    public int Slot;
    public bool Snapped;
    public int? DrawnFor;
    public int Quarter;
    public long Nx, Ny;
    public bool Sideways;
    readonly JsonObject obj;

    public bool Turned => Quarter != 0 || Free;

    public static (double X, double Y) SlotCentre(object? slot, double radius = Radius)
    {
        BigInteger s;
        try { s = Js.Int(slot); }
        catch (PlaceError) { throw new PlaceError($"slot {slot}: one of 12, 3, 6, 9 (o'clock)"); }
        if (s == 12) return (0.0, radius);
        if (s == 3) return (radius, 0.0);
        if (s == 6) return (0.0, -radius);
        if (s == 9) return (-radius, 0.0);
        throw new PlaceError($"slot {slot}: one of 12, 3, 6, 9 (o'clock)");
    }

    public static int NearestSlot(double x, double y)
    {
        if (Math.Abs(y) >= Math.Abs(x)) return y >= 0 ? 12 : 6;
        return x > 0 ? 3 : 9;
    }

    static int SlotOfAngle(long angle) => SlotAngle.First(kv => kv.Value == angle).Key;

    static (double, double) Pair(double[] v)
    {
        if (v.Length < 2) throw new PlaceError("要两个数");
        return (v[0], v[1]);
    }

    static (double W, double H) Bounding((double W, double H) size, double deg)
    {
        double a = Geo.Radians(deg);
        double c = Math.Abs(Math.Cos(a)), s = Math.Abs(Math.Sin(a));
        return (size.W * c + size.H * s, size.W * s + size.H * c);
    }

    public Place(JsonObject obj)
    {
        this.obj = obj;
        Cell = Js.Has(obj, "cell_mm") ? Js.Float(obj["cell_mm"]) : DefaultCell;
        Size = Js.Has(obj, "size_mm") ? Pair(Js.Floats(obj["size_mm"])) : (24.0, 24.0);
        OwnSize = Size;
        if (Js.Has(obj, "center_mm"))
        {
            var c = Js.Floats(obj["center_mm"]);
            if (c.Length != 2) throw new PlaceError("center_mm: x and y");
            (CX, CY) = (c[0], c[1]);
            Slot = NearestSlot(CX, CY);
            Snapped = false;
        }
        else
        {
            double radius = Js.Has(obj, "radius_mm") ? Js.Float(obj["radius_mm"]) : Radius;
            var slot = Js.Int(Js.Has(obj, "slot") ? Js.Py(obj["slot"]) : new BigInteger(12));
            if (slot < int.MinValue || slot > int.MaxValue) throw new PlaceError("slot");
            Slot = (int)slot;
            (CX, CY) = SlotCentre(new BigInteger(Slot), radius);
            Snapped = true;
        }
        bool hasArrow = Js.Given(obj, "arrow_deg");
        if (hasArrow)
        {
            if (Js.Truthy(Js.Get(obj, "rotation")) || Js.Given(obj, "drawn_for"))
                throw new PlaceError("\"arrow_deg\" says how the picture is turned: give it without \"rotation\" or \"drawn_for\"");
            double arrow;
            try { arrow = Js.Float(obj["arrow_deg"]); }
            catch (PlaceError) { arrow = double.NaN; }
            if (!double.IsFinite(arrow)) throw new PlaceError("arrow_deg: an angle in degrees, counter-clockwise from 3 o'clock");
            Arrow = Py.Mod(arrow, 360.0);
            double turn = Py.Mod(Arrow.Value - ArrowUpright, 360.0);
            double q = turn / 90.0;
            if (Math.Abs(q - Py.RoundInt(q)) < 1e-9)                    // a quarter turn: exactly what "rotation" does
            {
                Quarter = (int)Py.FloorMod((long)Py.RoundInt(q), 4);
                if (Quarter % 2 != 0) Size = (Size.H, Size.W);
                if (Snapped && Quarter != 0) DrawnFor = SlotOfAngle(Py.FloorMod(SlotAngle[Slot] - 90 * Quarter, 360));
            }
            else
            {
                Free = true;
                var (w, h) = Bounding(OwnSize, turn);
                // the box around the turned picture, in whole cells (a hair less, so that an exact fit is not a cell more)
                Size = (Math.Ceiling(w / Cell - 1e-6) * Cell, Math.Ceiling(h / Cell - 1e-6) * Cell);
            }
            TurnDeg = !Free ? 90.0 * Quarter : turn;
        }
        else if (Js.Given(obj, "drawn_for"))
        {
            if (!Snapped) throw new PlaceError("\"drawn_for\" goes with \"slot\", not with \"center_mm\": use \"rotation\"");
            if (Js.Truthy(Js.Get(obj, "rotation"))) throw new PlaceError("\"drawn_for\" and \"rotation\" say the same thing: give one of them");
            SlotCentre(Js.Py(obj["drawn_for"]));
            DrawnFor = (int)Js.Int(obj["drawn_for"]);
            Quarter = (int)Py.FloorMod(Py.FloorDiv(SlotAngle[Slot] - SlotAngle[DrawnFor.Value], 90), 4);
        }
        else if (Js.Truthy(Js.Get(obj, "rotation")))
        {
            long turn;
            try
            {
                var r = Js.Int(obj["rotation"]);
                turn = (long)BigInteger.Remainder(BigInteger.Remainder(r, 360) + 360, 360);
            }
            catch (PlaceError) { turn = -1; }
            if (!Rotations.Contains((int)turn) || Js.Float(obj["rotation"]) != (double)Js.Int(obj["rotation"]))
                throw new PlaceError("rotation: 0, 90, 180 or 270 (degrees counter-clockwise)");
            Quarter = (int)(turn / 90);
            if (Snapped && Quarter != 0) DrawnFor = SlotOfAngle(Py.FloorMod(SlotAngle[Slot] - turn, 360));
        }
        if (!Free)
        {
            TurnDeg = 90.0 * Quarter;
            if (Quarter % 2 != 0 && !hasArrow) OwnSize = (Size.H, Size.W);
        }
        if (Cell == 0) throw new PlaceError("cell_mm 0");
        double nx = Py.RoundInt(Size.W / Cell), ny = Py.RoundInt(Size.H / Cell);
        if (!double.IsFinite(nx) || !double.IsFinite(ny)) throw new PlaceError("cells");
        (Nx, Ny) = ((long)nx, (long)ny);
        // at 12 and 6 o'clock the tracks run left-right: the eyes get different u and turning the disc changes it
        Sideways = AsDrawn().Slot is 12 or 6;
    }

    /// <summary>The place the object is designed and drawn for (presets.Place.as_drawn).</summary>
    public Place AsDrawn()
    {
        if (!Turned) return this;
        var twin = new JsonObject();
        foreach (var (k, v) in obj)
            if (k is not ("drawn_for" or "rotation" or "arrow_deg")) twin[k] = v?.DeepClone();
        if (Free)
        {
            twin.Remove("slot");
            twin.Remove("radius_mm");
            double a = Geo.Radians(-TurnDeg);
            twin["center_mm"] = new JsonArray(CX * Math.Cos(a) - CY * Math.Sin(a), CX * Math.Sin(a) + CY * Math.Cos(a));
            twin["size_mm"] = new JsonArray(OwnSize.W, OwnSize.H);
            return new Place(twin);
        }
        if (Snapped)
        {
            twin["slot"] = DrawnFor is int d ? JsonValue.Create(d) : null;
        }
        else
        {
            double x = CX, y = CY;
            for (int i = 0; i < Quarter; i++) (x, y) = (y, -x);
            twin["center_mm"] = new JsonArray(x, y);
        }
        if (Quarter % 2 != 0) twin["size_mm"] = new JsonArray(Size.H, Size.W);
        return new Place(twin);
    }
}

/// <summary>studio.model.Frame: where a picture sits, its centre (mm, hub at 0, y up), its own size upright and its
/// turn (degrees counter-clockwise; the arrow from the picture to the viewer is at 270 + turn).</summary>
public sealed class Frame
{
    public double CX, CY, W, H, Turn;

    public Frame(double cx, double cy, double w, double h, double turn = 0.0)
    {
        (CX, CY, W, H) = (cx, cy, w, h);
        Turn = Geo.Wrap360(turn);
    }

    public static Frame OfPlace(Place p) => new(p.CX, p.CY, p.OwnSize.W, p.OwnSize.H, p.TurnDeg);

    /// <summary>Frame.copy() (the turn wrapped again; a value given to With() is set as it is, as copy(**kw)).</summary>
    public Frame Copy() => new(CX, CY, W, H, Turn);

    public Frame With(double? cx = null, double? cy = null, double? w = null, double? h = null, double? turn = null)
    {
        var f = Copy();
        if (cx is double a) f.CX = a;
        if (cy is double b) f.CY = b;
        if (w is double c) f.W = c;
        if (h is double d) f.H = d;
        if (turn is double t) f.Turn = t;
        return f;
    }

    public double Arrow => Geo.Wrap360(Geo.Upright + Turn);

    /// <summary>Bottom left, bottom right, top right, top left (as seen upright), on the disc.</summary>
    public (double X, double Y)[] Corners()
    {
        double a = Geo.Radians(Turn), c = Math.Cos(a), s = Math.Sin(a);
        var uv = new (double U, double V)[] { (-W / 2, -H / 2), (W / 2, -H / 2), (W / 2, H / 2), (-W / 2, H / 2) };
        return uv.Select(p => (CX + p.U * c - p.V * s, CY + p.U * s + p.V * c)).ToArray();
    }

    public (double X, double Y) ToDisc(double u, double v)
    {
        double a = Geo.Radians(Turn);
        return (CX + u * Math.Cos(a) - v * Math.Sin(a), CY + u * Math.Sin(a) + v * Math.Cos(a));
    }

    /// <summary>A disc point in the picture's own coordinates (u right, v up, as seen upright).</summary>
    public (double U, double V) Local(double x, double y)
    {
        double dx = x - CX, dy = y - CY, a = Geo.Radians(Turn);
        return (dx * Math.Cos(a) + dy * Math.Sin(a), -dx * Math.Sin(a) + dy * Math.Cos(a));
    }

    public bool Contains(double x, double y)
    {
        var (u, v) = Local(x, y);
        return Math.Abs(u) <= W / 2 && Math.Abs(v) <= H / 2;
    }

    public (double X, double Y) ArrowTip(double extra = 9.0)
    {
        double a = Geo.Radians(Arrow), r = H / 2 + extra;
        return (CX + r * Math.Cos(a), CY + r * Math.Sin(a));
    }

    /// <summary>What server.placed() takes: centre to 2 decimals, size to 1, arrow to 1 (Python's round).</summary>
    public JsonObject Place() => new()
    {
        ["center_mm"] = new JsonArray(Py.Round(CX, 2), Py.Round(CY, 2)),
        ["size_mm"] = new JsonArray(Py.Round(W, 1), Py.Round(H, 1)),
        ["arrow_deg"] = Py.Round(Arrow, 1),
    };

    public override string ToString() => $"({CX}, {CY}) {W}x{H} turn {Turn}";
}

/// <summary>The rest of studio.model and the rules of the disc canvas that do not need a window.</summary>
public static class Geo
{
    public const double Upright = Place.ArrowUpright;
    public static readonly (double Min, double Max) SizeLimits = (2.0, 130.0);
    public const double CentreLimit = 62.0;
    public const double SnapDeg = 3.0;                          // project.FACING_SNAP_DEG
    public const double DefaultAreaMm2 = 24.0 * 24.0;
    public static readonly Dictionary<int, (double X, double Y)> SlotPos = new()
    {
        [12] = (0.0, 43.0), [3] = (43.0, 0.0), [6] = (0.0, -43.0), [9] = (-43.0, 0.0),
    };

    public static double Radians(double deg) => deg * (Math.PI / 180.0);
    public static double Degrees(double rad) => rad * (180.0 / Math.PI);
    public static double Wrap360(double a) => Py.Mod(a, 360.0);
    public static double Wrap180(double a) => Py.Mod(a + 180.0, 360.0) - 180.0;
    public static double Hypot(double x, double y) => double.Hypot(x, y);

    /// <summary>best_arrows: upright as the disc is held, to the hub and away from it, along the circle.</summary>
    public static List<(double Angle, string Name)> BestArrows(double cx, double cy)
    {
        var out_ = new List<(double, string)> { (Upright, "正放") };
        if (Hypot(cx, cy) < 0.5) return out_;
        double phi = Degrees(Math.Atan2(cy, cx));
        out_.Add((Wrap360(phi + 180), "指向盘心"));
        out_.Add((Wrap360(phi), "背向盘心"));
        out_.Add((Wrap360(phi + 90), "沿圆周"));
        out_.Add((Wrap360(phi - 90), "沿圆周"));
        return out_;
    }

    /// <summary>shape_of: width and height (mm) of a new picture in the shape of its source (aspect = w / h).</summary>
    public static (double W, double H) ShapeOf(double aspect, double area = DefaultAreaMm2, double longest = 60.0)
    {
        aspect = Math.Max(aspect, 1e-3);
        double w = Math.Sqrt(area * aspect), h = Math.Sqrt(area / aspect);
        double k = Math.Min(1.0, longest / Math.Max(w, h));
        w = Math.Max(SizeLimits.Min, w * k);
        h = Math.Max(SizeLimits.Min, h * k);
        return (Py.Round(w, 1), Py.Round(h, 1));
    }

    /// <summary>turn_words: how to turn the disc so that a picture turned this much is upright.</summary>
    public static string TurnWords(double turn)
    {
        double t = Wrap360(turn);
        if (t < 0.05 || t > 359.95) return "";
        if (Math.Abs(t - 180) < 0.05) return "看时把盘转 180°";
        return t < 180 ? $"看时把盘顺时针转 {Py.Fixed(t, 0)}°" : $"看时把盘逆时针转 {Py.Fixed(360 - t, 0)}°";
    }

    /// <summary>A line about the arrow of a frame (in words like
    /// "看时把盘逆时针转 26°，让箭头朝着自己，再……"; 转正 is not used for turning the disc).</summary>
    public static string FacingNote(Frame f)
    {
        if (Hypot(f.CX, f.CY) < 0.5) return "";
        double psi = Degrees(Math.Atan2(f.CY, f.CX)) - f.Turn;
        (double Off, int Slot)? best = null;
        foreach (var (line, slot) in new[] { (90.0, 12), (270.0, 6), (0.0, 3), (180.0, 9) })
        {
            double off = Wrap180(psi - line);
            if (best is null || Math.Abs(off) < Math.Abs(best.Value.Off) - 1e-9) best = (off, slot);
        }
        var (o, s) = best!.Value;
        bool sideways = s is 12 or 6;
        if (Ui.Lang.English)
        {
            string howEn = sideways ? "turn the disc left and right" : "tilt the disc up and down";
            double tEn = Wrap360(f.Turn);
            string en = $"Arrow {Py.Fixed(f.Arrow, 1)}°: " + (tEn < 0.05 || tEn > 359.95 ? $"upright, {howEn}"
                        : $"when viewing, turn the disc {DiscTurnWords(tEn)}, point the arrow toward yourself, then {howEn}");
            if (Math.Abs(o) > SnapDeg)
                en += $"; {Py.Fixed(Math.Abs(o), 0)}° off the best direction" + (sideways ? $", the two eyes keep about {Py.Fixed(Math.Cos(Radians(Math.Abs(o))) * 100, 0)}% of their difference" : "");
            return en;
        }
        string how = sideways ? "左右转盘看" : "上下俯仰盘面看";
        string words = TurnWords(f.Turn);
        string text = $"箭头 {Py.Fixed(f.Arrow, 1)}°：" + (words.Length > 0 ? $"{words}，让箭头朝着自己，再{how}" : $"正放，{how}");
        if (Math.Abs(o) > SnapDeg)
        {
            double d = Radians(Math.Abs(o));
            text += $"；离最佳方向偏 {Py.Fixed(Math.Abs(o), 0)}°" + (sideways ? $"，两眼差别剩约 {Py.Fixed(Math.Cos(d) * 100, 0)}%" : "");
        }
        return text;
    }

    // ---- how a picture is looked at, and the arrow an effect needs ------------------------------------------------

    /// <summary>The two ways of looking: turning the disc left and right (the picture, once upright, sits on the
    /// 12/6 line: stereo, animation, colour) or tilting it (on the 3/9 line: two-frame flip, animation, single).</summary>
    public enum View { Turn, Tilt }

    /// <summary>presets.Place.sideways for a centre and an arrow: the centre turned back by the picture's turn
    /// (as_drawn) lands nearer the 12/6 line (Turn) or the 3/9 line (Tilt); exactly as Place works it out.</summary>
    public static View KindOf(double cx, double cy, double arrow)
    {
        double a = Py.Mod(arrow, 360.0);
        double turn = Py.Mod(a - Upright, 360.0);
        double q = turn / 90.0;
        double x = cx, y = cy;
        if (Math.Abs(q - Py.RoundInt(q)) < 1e-9)
        {
            long quarter = Py.FloorMod((long)Py.RoundInt(q), 4);
            for (int i = 0; i < quarter; i++) (x, y) = (y, -x);
        }
        else
        {
            double r = Radians(-turn);
            (x, y) = (cx * Math.Cos(r) - cy * Math.Sin(r), cx * Math.Sin(r) + cy * Math.Cos(r));
        }
        return Place.NearestSlot(x, y) is 12 or 6 ? View.Turn : View.Tilt;
    }

    /// <summary>presets.needed_view: stereo, colour and the (stereo) test chart are looked at by turning (the two eyes
    /// see different carriers), the two-frame flip by tilting; animation and single either way (null).</summary>
    public static View? Needs(string? preset) => preset switch
    {
        "stereo" or "color" or "chart" => View.Turn,
        "flip" or "colorflip" => View.Tilt,
        _ => null,
    };

    public static readonly string[] Effects = ["stereo", "animation", "color", "flip", "colorflip", "single"];

    public static string EffectName(string? preset) => preset switch
    {
        "stereo" => "立体", "animation" => "黑白动画", "color" => "彩色动画", "flip" => "黑白两帧切换", "colorflip" => "彩色两帧切换", "single" => "单张图",
        "chart" => "测试图", _ => preset ?? "自定义视图",
    };

    const double ArrowTol = 0.06;                                // presets._ARROW_TOL: arrows are kept to a tenth of a degree

    /// <summary>presets._off: |a - b| in degrees, the short way round.</summary>
    static double Off(double a, double b) => Math.Abs(Py.Mod(a - b + 180.0, 360.0) - 180.0);

    /// <summary>presets.arrow_name: "正放", "指向盘心", "背向盘心", "沿圆周" when the arrow is one of the best directions.</summary>
    public static string? ArrowName(double cx, double cy, double arrow, double tol = ArrowTol)
    {
        foreach (var (a, name) in BestArrows(cx, cy))
            if (Off(a, arrow) < tol) return name;
        return null;
    }

    /// <summary>Which of the best directions an arrow is on, as a relation to the hub (指向盘心, 背向盘心, 沿圆周; not 正放).</summary>
    public static string? Relation(double cx, double cy, double arrow) => ArrowName(cx, cy, arrow) is { } n && n != "正放" ? n : null;

    /// <summary>presets.turn_words: "顺时针转 57°", "逆时针转 26°", "转 180°" (turning the disc in its own plane).</summary>
    public static string DiscTurnWords(double turn)
    {
        double t = Py.Mod(turn, 360.0);
        if (Ui.Lang.English)
            return Math.Abs(t - 180.0) < 0.05 ? "180°" : t < 180.0 ? $"{Py.Fixed(t, 0)}° clockwise" : $"{Py.Fixed(360.0 - t, 0)}° counterclockwise";
        if (Math.Abs(t - 180.0) < 0.05) return "转 180°";
        return t < 180.0 ? $"顺时针转 {Py.Fixed(t, 0)}°" : $"逆时针转 {Py.Fixed(360.0 - t, 0)}°";
    }

    /// <summary>presets.arrow_for, the engine's own rule, so that the window and the engine
    /// agree: near the hub upright; the old arrow when the effect works either way or it already gives the way of
    /// looking needed; else upright when that gives it; else the best direction of that kind nearest the old arrow, a
    /// tie going to the same relation to the hub the old arrow had at its old centre (to the hub / away, by default
    /// away; for tilting the same way round).</summary>
    public static double ArrowFor(string? preset, double cx, double cy, double old = Upright, double? oldCx = null, double? oldCy = null)
    {
        old = Py.Mod(old, 360.0);
        var need = Needs(preset);
        if (Hypot(cx, cy) < 0.5) return Upright;
        if (need is null || KindOf(cx, cy, old) == need) return old;
        if (KindOf(cx, cy, Upright) == need) return Upright;
        double phi = Degrees(Math.Atan2(cy, cx));
        (double rx, double ry) = oldCx is double ox && oldCy is double oy && Hypot(ox, oy) >= 0.5 ? (ox, oy) : (cx, cy);
        double phiR = Degrees(Math.Atan2(ry, rx));
        if (need == View.Turn)
        {
            double toHub = Py.Mod(phi + 180.0, 360.0), away = Py.Mod(phi, 360.0);
            if (Math.Abs(Off(toHub, old) - Off(away, old)) > 1e-6) return Off(toHub, old) <= Off(away, old) ? toHub : away;
            return Off(old, phiR + 180.0) < Off(old, phiR) - 1e-6 ? toHub : away;
        }
        double ccw = Py.Mod(phi + 90.0, 360.0), cw = Py.Mod(phi - 90.0, 360.0);
        if (Math.Abs(Off(ccw, old) - Off(cw, old)) > 1e-6) return Off(ccw, old) <= Off(cw, old) ? ccw : cw;
        return Off(old, phiR + 90.0) < Off(old, phiR - 90.0) - 1e-6 ? ccw : cw;
    }

    /// <summary>presets.view_note: how a picture of this effect sits with this arrow and how it is looked at, e.g.
    /// "这幅图会斜着放，箭头背向盘心：看的时候先把盘顺时针转 57°，让箭头朝着自己，再左右慢慢转盘。", and why it is not
    /// upright (an effect this arrow cannot give is said by the hint rows).</summary>
    public static string ViewNote(string? preset, double cx, double cy, double arrow, int laid = 0)
    {
        if (laid != 0) return LaidNote(arrow, laid);
        if (Ui.Lang.English) return ViewNoteEn(preset, cx, cy, arrow);
        arrow = Py.Mod(arrow, 360.0);
        var kind = KindOf(cx, cy, arrow);
        string move = kind == View.Turn ? "左右慢慢转盘" : "上下俯仰盘面";
        double turn = Py.Mod(arrow - Upright, 360.0);
        string text;
        if (Off(turn, 0.0) < ArrowTol) text = $"正着放。看的时候{move}。";
        else
        {
            string how = Off(turn, 180.0) < ArrowTol ? "倒着放" : Math.Min(Off(turn, 90.0), Off(turn, 270.0)) < ArrowTol ? "横着放" : "斜着放";
            string? name = ArrowName(cx, cy, arrow, 3.0);                // presets.view_note: arrow_name(c, arrow, 3.0)
            text = $"这幅图会{how}" + (name is not null && name != "正放" ? $"，箭头{name}" : "") + $"：看的时候先把盘{DiscTurnWords(turn)}，让箭头朝着自己，再{move}。";
        }
        var need = Needs(preset);
        // an effect this arrow cannot give: the hint row (彩色动画要左右转着看, 这样放没有立体感, ...) says so with its button
        if (need is not null && need == kind && Hypot(cx, cy) >= 0.5 && KindOf(cx, cy, Upright) != need)
            text += (need == View.Turn ? "正着放在这里只能上下俯仰着看，" : "正着放在这里是左右转着看，") + $"做不了{EffectName(preset)}。";
        return text;
    }

    /// <summary>presets._laid_note: a 3D model laid along the track (ModelArc.HeadSide) is stood up by turning
    /// the disc a quarter less (head on the picture's right, side +1: the flashlight above its head) or more (side −1: the
    /// flashlight below its feet) than its picture is turned, and looked at by tilting.</summary>
    public static string LaidNote(double arrow, int side)
    {
        double net = Py.Mod(Py.Mod(arrow - Upright, 360.0) - (side > 0 ? 90.0 : -90.0), 360.0);
        bool stands = Math.Min(net, 360.0 - net) < ArrowTol;
        string text;
        if (Ui.Lang.English)
        {
            string lampEn = side > 0 ? "above the figure's head" : "below the figure's feet";
            text = stands
                ? $"The figure stands upright on the disc. Hold the flashlight {lampEn} and slowly tilt the disc up and down."
                : $"The figure lies on its side on the disc. To view it, first rotate the disc {DiscTurnWords(net)} so the figure stands upright, hold the flashlight {lampEn}, then slowly tilt the disc up and down.";
            return side > 0 ? text : text + LaidFlipHintEn;
        }
        string lamp = side > 0 ? "手电放在人物头顶上方" : "手电放在人物脚下方";
        text = stands ? $"人物在盘上是正立的：{lamp}，看的时候上下慢慢俯仰盘面。"
                      : $"人物横躺在盘上：看的时候先把盘{DiscTurnWords(net)}，让人物头朝上；{lamp}，再上下慢慢俯仰盘面。";
        return side > 0 ? text : text + LaidFlipHint;
    }

    /// <summary>presets.LAID_FLIP_HINT.</summary>
    public const string LaidFlipHint = "要手电在头顶，就在“选弧线…”里点“横躺”。";
    const string LaidFlipHintEn = " To have the flashlight above the head, click \"Lay down\" in \"Choose arc…\".";

    /// <summary>The names of the best directions in English (ArrowName gives them in Chinese, the rules compare those).</summary>
    public static string ArrowNameEn(string? name) => name switch
    {
        "指向盘心" => "toward the center", "背向盘心" => "away from the center", "沿圆周" => "along the circle", "正放" => "upright", _ => name ?? "",
    };

    static string LayEn(double turn) =>
        Off(turn, 180.0) < ArrowTol ? "upside down" : Math.Min(Off(turn, 90.0), Off(turn, 270.0)) < ArrowTol ? "sideways" : "at an angle";

    /// <summary>ViewNote in English (written whole: a sentence put together from translated pieces reads badly).</summary>
    static string ViewNoteEn(string? preset, double cx, double cy, double arrow)
    {
        arrow = Py.Mod(arrow, 360.0);
        var kind = KindOf(cx, cy, arrow);
        string move = kind == View.Turn ? "slowly turn the disc left and right" : "tilt the disc up and down";
        double turn = Py.Mod(arrow - Upright, 360.0);
        string effect = Ui.Lang.T(EffectName(preset));
        string text;
        if (Off(turn, 0.0) < ArrowTol) text = $"Upright. To view it, {move}.";
        else
        {
            string? name = ArrowName(cx, cy, arrow, 3.0);
            text = $"This picture sits {LayEn(turn)}" + (name is not null && name != "正放" ? $" with the arrow {ArrowNameEn(name)}" : "")
                   + $". To view it, first rotate the disc {DiscTurnWords(turn)} so the arrow points at you, then {move}.";
        }
        var need = Needs(preset);
        if (need is not null && need == kind && Hypot(cx, cy) >= 0.5 && KindOf(cx, cy, Upright) != need)
            text += (need == View.Turn ? " Placed upright here, it could only be viewed by tilting the disc up and down," : " Placed upright here, it would be viewed by turning the disc left and right,") + $" so {effect} would not work.";
        return text;
    }

    /// <summary>The status line after an effect got another arrow (the engine's arrow_for "status"): "彩色动画要左右转着看：
    /// 观看方向改成了背向盘心。"</summary>
    public static string ArrowStatus(string? preset, double cx, double cy, double arrow)
    {
        double turn = Py.Mod(arrow - Upright, 360.0);
        if (Ui.Lang.English)
        {
            string howEn = Off(turn, 0.0) < 0.05 ? "the picture is now upright"
                         : ArrowName(cx, cy, arrow) is { } n ? $"the arrow now points {ArrowNameEn(n)}" : $"the arrow is now at {Py.Fixed(arrow, 1)}°";
            return $"{NeedWords(preset)}, so {howEn}.";
        }
        string how = Off(turn, 0.0) < 0.05 ? "正放" : ArrowName(cx, cy, arrow) ?? $"箭头 {Py.Fixed(arrow, 1)}°";
        return $"{NeedWords(preset)}：观看方向改成了{how}。";                  // how to turn the disc: in the view note
    }

    /// <summary>What an effect needs, said plainly ("彩色动画要左右转着看").</summary>
    public static string NeedWords(string? preset) => Ui.Lang.English ? Needs(preset) switch
    {
        View.Turn => $"{Ui.Lang.T(EffectName(preset))} needs to be viewed by turning the disc left and right",
        View.Tilt => $"{Ui.Lang.T(EffectName(preset))} needs to be viewed by tilting the disc up and down",
        _ => "",
    } : Needs(preset) switch
    {
        View.Turn => $"{EffectName(preset)}要左右转着看",
        View.Tilt => $"{EffectName(preset)}要上下俯仰着看",
        _ => "",
    };

    /// <summary>A picture moved from `before` to `after` (the arrow not changed in the same step) keeps the way of looking
    /// its effect needs: when the new place no longer gives it, the arrow becomes ArrowFor.
    /// Returns the frame to use and a status line saying what happened (null when nothing needed saying).</summary>
    public static (Frame Frame, string? Note) KeepEffect(string? preset, string name, Frame before, Frame after)
    {
        bool moved = Math.Abs(after.CX - before.CX) > 1e-9 || Math.Abs(after.CY - before.CY) > 1e-9;
        bool turned = Math.Abs(Wrap180(after.Arrow - before.Arrow)) > 1e-9;
        if (!moved || Hypot(after.CX, after.CY) < 0.5) return (after, null);
        var need = Needs(preset);
        var was = KindOf(before.CX, before.CY, before.Arrow);
        var now = KindOf(after.CX, after.CY, after.Arrow);
        if (need is null)
        {
            if (preset is "animation" or "single" && now != was)
                return (after, Ui.Lang.English ? $"{name} was moved here and is now viewed by {(now == View.Turn ? "turning the disc left and right" : "tilting the disc up and down")}."
                                               : $"{name} 拖到这里后改成{(now == View.Turn ? "左右转着看" : "上下俯仰着看")}。");
            return (after, null);
        }
        if (now == need) return (after, null);
        if (turned) return (after, null);                    // the arrow was set on purpose: shown red, not fought
        double a = ArrowFor(preset, after.CX, after.CY, after.Arrow, before.CX, before.CY);
        var f = after.With(turn: Wrap360(Py.Round(a, 1) - Upright));
        return (f, Ui.Lang.English ? $"{NeedWords(preset)}, so {name} was adjusted after the move: it {ArrowChangeWords(f)}. Ctrl+Z to undo."
                                    : $"{NeedWords(preset)}：{name} 拖到这里后{ArrowChangeWords(f)}。Ctrl+Z 撤销。");
    }

    /// <summary>The status line after a picture was moved from `before` to `after`: what the
    /// automatic arrow did for an effect that needs a way of looking, or the way of looking an animation or a single
    /// picture changed to; null when there is nothing to say.</summary>
    public static string? MoveNote(string? preset, string name, Frame before, Frame after)
    {
        bool moved = Math.Abs(after.CX - before.CX) > 1e-9 || Math.Abs(after.CY - before.CY) > 1e-9;
        if (!moved || Hypot(after.CX, after.CY) < 0.5) return null;
        var need = Needs(preset);
        var now = KindOf(after.CX, after.CY, after.Arrow);
        bool turned = Math.Abs(Wrap180(after.Arrow - before.Arrow)) > 1e-9;
        if (need is not null)
        {
            if (turned && now == need && KindOf(after.CX, after.CY, before.Arrow) != need)
                return Ui.Lang.English ? $"{NeedWords(preset)}, so {name} was adjusted after the move: it {ArrowChangeWords(after)}. Ctrl+Z to undo."
                                       : $"{NeedWords(preset)}：{name} 拖到这里后{ArrowChangeWords(after)}。Ctrl+Z 撤销。";
            return null;
        }
        if (preset is "animation" or "single" && now != KindOf(before.CX, before.CY, before.Arrow))
            return Ui.Lang.English ? $"{name} was moved here and is now viewed by {(now == View.Turn ? "turning the disc left and right" : "tilting the disc up and down")}."
                                   : $"{name} 拖到这里后改成{(now == View.Turn ? "左右转着看" : "上下俯仰着看")}。";
        return null;
    }

    /// <summary>"改成斜着放，箭头背向盘心，看的时候先把盘顺时针转 90°" or "改成正着放": what an automatic arrow did.</summary>
    public static string ArrowChangeWords(Frame f)
    {
        double t = Py.Mod(Py.Round(f.Arrow, 1) - Upright, 360.0);
        if (Ui.Lang.English)
        {
            if (Off(t, 0.0) < ArrowTol) return "is now upright";
            string? relEn = Relation(f.CX, f.CY, f.Arrow);
            return $"now sits {LayEn(t)}" + (relEn is null ? "" : $" with the arrow {ArrowNameEn(relEn)}") + $"; to view it, first rotate the disc {DiscTurnWords(t)}";
        }
        if (Off(t, 0.0) < ArrowTol) return "改成正着放";
        string lay = Off(t, 180.0) < ArrowTol ? "倒着放" : Math.Min(Off(t, 90.0), Off(t, 270.0)) < ArrowTol ? "横着放" : "斜着放";
        string? rel = Relation(f.CX, f.CY, f.Arrow);
        return $"改成{lay}" + (rel is null ? "" : $"，箭头{rel}") + $"，看的时候先把盘{DiscTurnWords(t)}";
    }

    /// <summary>The crop of a picture whose content is turned on by `quarters` quarter turns clockwise:
    /// (l, t, r, b) -> (1-b, l, 1-t, r) for each; to 5 decimals as crop_to writes it; null stays null.</summary>
    public static double[]? TurnCrop(double[]? crop, int quarters)
    {
        if (crop is null) return null;
        double l = crop[0], t = crop[1], r = crop[2], b = crop[3];
        int q = (int)Py.FloorMod(quarters, 4);
        for (int i = 0; i < q; i++) (l, t, r, b) = (1 - b, l, 1 - t, r);
        return [Py.Round(l, 5), Py.Round(t, 5), Py.Round(r, 5), Py.Round(b, 5)];
    }

    /// <summary>The clock position a centre is on (within 0.06 mm), or null.</summary>
    public static int? SlotAt(double cx, double cy)
    {
        foreach (var (s, p) in SlotPos)
            if (Hypot(cx - p.X, cy - p.Y) < 0.06) return s;
        return null;
    }

    // ---- what dragging does ---------------------------------------------------------------------------------------

    /// <summary>Moving: snap to a clock position within 1.5 mm, to the axes within 1 mm (not with Alt), a tenth
    /// of a mm, inside +-62 mm; a picture facing the hub (or away, or along the circle) keeps facing it.</summary>
    public static Frame Move(Frame f0, double dx, double dy, bool alt)
    {
        double cx = f0.CX + dx, cy = f0.CY + dy;
        if (!alt)
        {
            (double X, double Y)? near = null;
            foreach (var p in SlotPos.Values)
                if (Hypot(cx - p.X, cy - p.Y) < 1.5) { near = p; break; }
            if (near is { } n) (cx, cy) = n;
            else
            {
                cx = Math.Abs(cx) < 1 ? 0.0 : cx;
                cy = Math.Abs(cy) < 1 ? 0.0 : cy;
            }
        }
        cx = Math.Max(-CentreLimit, Math.Min(CentreLimit, Py.Round(cx, 1)));
        cy = Math.Max(-CentreLimit, Math.Min(CentreLimit, Py.Round(cy, 1)));
        var f = f0.With(cx: cx, cy: cy);
        if (Math.Abs(Wrap180(f0.Turn - 90 * Py.RoundInt(f0.Turn / 90))) > 0.05 && Hypot(f.CX, f.CY) > 0.5 && Hypot(f0.CX, f0.CY) > 0.5)
        {
            if (BestArrows(f0.CX, f0.CY).Skip(1).Any(b => Math.Abs(Wrap180(b.Angle - f0.Arrow)) < 0.1))
            {
                double turned = Degrees(Math.Atan2(f.CY, f.CX) - Math.Atan2(f0.CY, f0.CX));
                f.Turn = Wrap360(Py.Round(f0.Turn + turned, 1));
            }
        }
        return f;
    }

    /// <summary>Turning by the arrow: toward the point (x, y); within 3 degrees of a best direction it snaps to
    /// it (not with Alt); a tenth of a degree.</summary>
    public static Frame Aim(Frame f0, double x, double y, bool alt)
    {
        double a = Wrap360(Degrees(Math.Atan2(y - f0.CY, x - f0.CX)));
        if (!alt)
        {
            foreach (var (b, _) in BestArrows(f0.CX, f0.CY))
                if (Math.Abs(Wrap180(a - b)) <= SnapDeg) { a = b; break; }
        }
        return f0.With(turn: Wrap360(Py.Round(a, 1) - Upright));
    }

    /// <summary>Scaling by a corner (0 bottom left, 1 bottom right, 2 top right, 3 top left, as seen upright): the
    /// opposite corner stays; the shape is kept unless Shift; 2 .. 130 mm; a tenth of a mm.</summary>
    public static Frame Corner(Frame f0, int corner, double x, double y, bool shift)
    {
        double w0 = f0.W, h0 = f0.H;
        int sx = corner is 1 or 2 ? 1 : -1, sy = corner >= 2 ? 1 : -1;
        double ax = -sx * w0 / 2, ay = -sy * h0 / 2;
        var (u, v) = f0.Local(x, y);
        double w = Math.Abs(u - ax), h = Math.Abs(v - ay);
        if (!shift)
        {
            double s = Math.Max(w / w0, h / h0);
            (w, h) = (w0 * s, h0 * s);
        }
        double most = Math.Min(1.0, SizeLimits.Max / Math.Max(w, h));
        double least = Math.Max(1.0, SizeLimits.Min / Math.Max(Math.Min(w, h), 1e-6));
        w = Py.Round(w * most * least, 1);
        h = Py.Round(h * most * least, 1);
        double mu = ax + sx * w / 2, mv = ay + sy * h / 2;
        var c = f0.ToDisc(mu, mv);
        return f0.With(w: w, h: h, cx: c.X, cy: c.Y);
    }
}
