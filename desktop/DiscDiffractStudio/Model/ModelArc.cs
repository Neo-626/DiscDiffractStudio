using System.Globalization;
using System.Numerics;
using System.Text.Json.Nodes;

namespace DiscDiffractStudio.Model;

/// <summary>The camera arc of a 3D model, in model
/// coordinates (glTF: metres, +Y up, the model's front toward +Z, posed):
/// {"pivot": [x, y, z], "axis": [x, y, z] (a unit vector), "start_deg": t1, "end_deg": t2}, 1° ≤ t2 − t1 ≤ 90°.
/// The angle t turns about the axis by the right-hand rule; the camera's direction (from the pivot toward the camera)
/// is c(t) = cos t·r0 + sin t·(axis × r0), r0 = (f − (f·axis)axis) normalised, f = +Z, or f = +X when that is
/// shorter than 1e-3. The disc's plane goes through the pivot, facing c(t_mid); the picture's up on the disc is the
/// axis, turned round when it points down (axis·Y &lt; 0). The radius is not chosen: it is the viewing distance. An axis
/// across the model lays it along the track (HeadSide).</summary>
public sealed record ModelArc(Vector3 Pivot, Vector3 Axis, double StartDeg, double EndDeg)
{
    public const double MinSpanDeg = 1.0, MaxSpanDeg = 90.0;
    /// <summary>How far the eye positions turn about the axis at 50 cm (the angle a real object would turn by).</summary>
    public const double EyeSpanDeg = 13.1;
    /// <summary>What a typed or dragged angle may be (the arc's middle is kept within ±180°).</summary>
    public const double AngleLimit = 360.0;

    public double SpanDeg => EndDeg - StartDeg;
    public double MidDeg => 0.5 * (StartDeg + EndDeg);
    /// <summary>The turn magnified: s ≈ (t2 − t1) / 13.1°.</summary>
    public double S => SpanDeg / EyeSpanDeg;

    /// <summary>The engine's default: the pivot in the middle of the model, the axis up, −20° .. +20° (s ≈ 3).</summary>
    public static ModelArc Default(Vector3 centre) => new(centre, Vector3.UnitY, -20, 20);

    /// <summary>r0 of the definition (in double precision, as the engine computes it).</summary>
    public static (double X, double Y, double Z) R0Of(Vector3 axis)
    {
        var a = Unit(axis);
        double d = a.Z;                                                      // f = +Z: r = f − (f·a)a
        (double X, double Y, double Z) r = (-d * a.X, -d * a.Y, 1 - d * a.Z);
        if (Math.Sqrt(r.X * r.X + r.Y * r.Y + r.Z * r.Z) < 1e-3)
        {
            d = a.X;                                                         // f = +X
            r = (1 - d * a.X, -d * a.Y, -d * a.Z);
        }
        double n = Math.Sqrt(r.X * r.X + r.Y * r.Y + r.Z * r.Z);
        return (r.X / n, r.Y / n, r.Z / n);
    }

    static (double X, double Y, double Z) Unit(Vector3 v)
    {
        double x = v.X, y = v.Y, z = v.Z, n = Math.Sqrt(x * x + y * y + z * z);
        return n > 0 ? (x / n, y / n, z / n) : (0, 1, 0);
    }

    public Vector3 R0 { get { var r = R0Of(Axis); return new Vector3((float)r.X, (float)r.Y, (float)r.Z); } }

    /// <summary>c(t): the unit vector from the pivot toward the camera at angle `deg`.</summary>
    public Vector3 Direction(double deg)
    {
        var a = Unit(Axis);
        var r = R0Of(Axis);
        // axis × r0
        double bx = a.Y * r.Z - a.Z * r.Y, by = a.Z * r.X - a.X * r.Z, bz = a.X * r.Y - a.Y * r.X;
        double t = deg * Math.PI / 180, c = Math.Cos(t), s = Math.Sin(t);
        return new Vector3((float)(c * r.X + s * bx), (float)(c * r.Y + s * by), (float)(c * r.Z + s * bz));
    }

    /// <summary>The angle of a direction about the axis (its part across the axis), in (−180°, 180°].</summary>
    public double AngleOf(Vector3 v)
    {
        var a = Unit(Axis);
        var r = R0Of(Axis);
        double bx = a.Y * r.Z - a.Z * r.Y, by = a.Z * r.X - a.X * r.Z, bz = a.X * r.Y - a.Y * r.X;
        double x = v.X * r.X + v.Y * r.Y + v.Z * r.Z, y = v.X * bx + v.Y * by + v.Z * bz;
        return Math.Atan2(y, x) * 180 / Math.PI;
    }

    /// <summary>The picture's up on the disc: the axis, turned round when it points down.</summary>
    public Vector3 DiscUp
    {
        get
        {
            var a = Vector3.Normalize(Axis);
            return Vector3.Dot(a, Vector3.UnitY) < 0 ? -a : a;
        }
    }

    /// <summary>The engine's arc.head_side: 0 when the model's up (+Y) comes out more up the picture (the
    /// frame's Y, DiscUp) than across it (its X = Y × c(t_mid)); else the model lies along the track, +1 with its head on
    /// the picture's right (the lamp's side: the flashlight above the head once the figure stands; the axis −X gives it),
    /// −1 on its left (the axis +X). Looked at by turning the disc a quarter so that the figure stands, and tilting it.</summary>
    public int HeadSide
    {
        get
        {
            var (y, x) = Frame();
            if (!(Math.Abs(x.Y) > Math.Abs(y.Y) + 1e-9)) return 0;
            return x.Y > 0 ? 1 : -1;
        }
    }

    /// <summary>The model lies along the track (HeadSide not 0).</summary>
    public bool Laid => HeadSide != 0;

    /// <summary>The frame's Y (the axis, turned round when it points down) and X = Y × c(t_mid), in double precision as
    /// the engine's arc.basis has them.</summary>
    (V3 Y, V3 X) Frame()
    {
        var a = Unit(Axis);
        var r = R0Of(Axis);
        double bx = a.Y * r.Z - a.Z * r.Y, by = a.Z * r.X - a.X * r.Z, bz = a.X * r.Y - a.Y * r.X;
        double t = MidDeg * Math.PI / 180, c = Math.Cos(t), s = Math.Sin(t);
        V3 z = new(c * r.X + s * bx, c * r.Y + s * by, c * r.Z + s * bz), y = a.Y < 0 ? new(-a.X, -a.Y, -a.Z) : new(a.X, a.Y, a.Z);
        return (y, V3.Cross(y, z));
    }

    readonly record struct V3(double X, double Y, double Z)
    {
        public static V3 Cross(V3 a, V3 b) => new(a.Y * b.Z - a.Z * b.Y, a.Z * b.X - a.X * b.Z, a.X * b.Y - a.Y * b.X);
        public Vector3 F => new((float)X, (float)Y, (float)Z);
    }

    /// <summary>Which way is up when the picture is looked at: DiscUp, or for a model laid along the track its head's side
    /// of the picture (its X, or −X): the disc is then turned a quarter to stand the figure up.</summary>
    public Vector3 FigureUp
    {
        get
        {
            int side = HeadSide;
            if (side == 0) return DiscUp;
            var x = Frame().X;
            return Vector3.Normalize(new Vector3((float)(side * x.X), (float)(side * x.Y), (float)(side * x.Z)));
        }
    }

    // ---- changes, each kept within the rules --------------------------------------------------------------------
    /// <summary>The axis a unit vector (+Y when it has no length), the span within 1°..90° (the end moved), the
    /// middle within ±180° (both ends moved by 360°).</summary>
    public ModelArc Normalized()
    {
        var axis = Axis;
        float len = axis.Length();
        axis = len > 1e-9f && float.IsFinite(len) ? axis / len : Vector3.UnitY;
        double t1 = Finite(StartDeg, -20), t2 = Finite(EndDeg, 20);
        if (t2 < t1) (t1, t2) = (t2, t1);
        if (t2 - t1 < MinSpanDeg) t2 = t1 + MinSpanDeg;
        if (t2 - t1 > MaxSpanDeg) t2 = t1 + MaxSpanDeg;
        double shift = 360.0 * Math.Ceiling((0.5 * (t1 + t2) - 180.0) / 360.0);    // the middle into (−180°, 180°]
        t1 -= shift;
        t2 -= shift;
        var pivot = float.IsFinite(Pivot.X) && float.IsFinite(Pivot.Y) && float.IsFinite(Pivot.Z) ? Pivot : Vector3.Zero;
        return new ModelArc(pivot, axis, t1, t2);
    }

    static double Finite(double v, double fallback) => double.IsFinite(v) ? Math.Clamp(v, -AngleLimit, AngleLimit) : fallback;

    /// <summary>The start moved to `deg`, kept 1°..90° below the end.</summary>
    public ModelArc WithStart(double deg) => (this with { StartDeg = Math.Clamp(Finite(deg, StartDeg), EndDeg - MaxSpanDeg, EndDeg - MinSpanDeg) }).Normalized();

    /// <summary>The end moved to `deg`, kept 1°..90° above the start.</summary>
    public ModelArc WithEnd(double deg) => (this with { EndDeg = Math.Clamp(Finite(deg, EndDeg), StartDeg + MinSpanDeg, StartDeg + MaxSpanDeg) }).Normalized();

    public ModelArc WithAxis(Vector3 axis) => (this with { Axis = axis }).Normalized();

    public ModelArc WithPivot(Vector3 pivot) => (this with { Pivot = pivot }).Normalized();

    // ---- JSON (the engine's, as the project keeps it) ---------------------------------------------------------------
    public JsonObject ToJson()
    {
        static JsonArray V(Vector3 v) => new(Math.Round((double)v.X, 6), Math.Round((double)v.Y, 6), Math.Round((double)v.Z, 6));
        return new JsonObject
        {
            ["pivot"] = V(Pivot), ["axis"] = V(Axis),
            ["start_deg"] = Math.Round(StartDeg, 4), ["end_deg"] = Math.Round(EndDeg, 4),
        };
    }

    /// <summary>An arc from the engine's JSON, normalised (see Normalized). FormatException when it is not one.</summary>
    public static ModelArc FromJson(JsonNode? node)
    {
        if (node is not JsonObject o) throw new FormatException("弧线不是一个 JSON 对象");
        Vector3 V(string key)
        {
            if (o[key] is not JsonArray a || a.Count != 3) throw new FormatException($"弧线的 {key} 要是三个数");
            return new Vector3((float)Number(a[0], key), (float)Number(a[1], key), (float)Number(a[2], key));
        }
        var axis = V("axis");
        if (!(axis.Length() > 1e-6f)) throw new FormatException("弧线的 axis 长度是 0");
        return new ModelArc(V("pivot"), axis, Number(o["start_deg"], "start_deg"), Number(o["end_deg"], "end_deg")).Normalized();
    }

    static double Number(JsonNode? n, string key)
    {
        double v = Js.Py(n) switch
        {
            double d => d,
            BigInteger i => (double)i,
            _ => throw new FormatException($"弧线的 {key} 不是数"),
        };
        if (!double.IsFinite(v)) throw new FormatException($"弧线的 {key} 不是有限的数");
        return v;
    }

    public override string ToString() =>
        string.Create(CultureInfo.InvariantCulture,
                      $"pivot ({Pivot.X:0.####}, {Pivot.Y:0.####}, {Pivot.Z:0.####}) axis ({Axis.X:0.####}, {Axis.Y:0.####}, {Axis.Z:0.####}) {StartDeg:0.##}°..{EndDeg:0.##}°");
}
