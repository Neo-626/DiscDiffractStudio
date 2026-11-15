using System.Globalization;
using System.Numerics;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace DiscDiffractStudio.Model;

/// <summary>Python's number rules where the project's geometry needs them to come out the same (float %, //,
/// round(x, n), repr, "{:.nf}").</summary>
public static class Py
{
    /// <summary>a % b for floats, as Python: the sign of the divisor (Objects/floatobject.c, float_rem).</summary>
    public static double Mod(double a, double b)
    {
        double mod = a % b;                                         // C# % on doubles is C's fmod
        if (mod != 0)
        {
            if ((b < 0) != (mod < 0)) mod += b;
        }
        else
        {
            mod = Math.CopySign(0.0, b);
        }
        return mod;
    }

    /// <summary>a % b for ints, as Python (the sign of the divisor).</summary>
    public static long FloorMod(long a, long b)
    {
        long r = a % b;
        if (r != 0 && ((r < 0) != (b < 0))) r += b;
        return r;
    }

    /// <summary>a // b for ints, as Python (rounded down).</summary>
    public static long FloorDiv(long a, long b)
    {
        long q = a / b, r = a % b;
        if (r != 0 && ((r < 0) != (b < 0))) q -= 1;
        return q;
    }

    /// <summary>round(x, n) as Python: the double nearest to x correctly rounded to n decimals, ties to even on the
    /// exact binary value (floatobject.c, double_round). round(-0.04, 1) is -0.0.</summary>
    public static double Round(double x, int ndigits)
    {
        if (double.IsNaN(x) || double.IsInfinity(x) || x == 0.0) return x;
        if (ndigits > 22) return x;
        long bits = BitConverter.DoubleToInt64Bits(x);
        bool negative = bits < 0;
        int exp = (int)((bits >> 52) & 0x7FF);
        long frac = bits & 0xFFFFFFFFFFFFFL;
        BigInteger m = exp == 0 ? frac : frac | (1L << 52);
        int e = exp == 0 ? -1074 : exp - 1075;
        BigInteger num = m * BigInteger.Pow(10, Math.Max(ndigits, 0));
        BigInteger den = ndigits < 0 ? BigInteger.Pow(10, -ndigits) : BigInteger.One;
        if (e >= 0) num <<= e; else den <<= -e;
        BigInteger q = BigInteger.DivRem(num, den, out BigInteger r);
        int c = (r * 2).CompareTo(den);
        if (c > 0 || (c == 0 && !q.IsEven)) q += 1;
        string text = ndigits >= 0 ? q.ToString(CultureInfo.InvariantCulture) + "E-" + ndigits.ToString(CultureInfo.InvariantCulture)
                                   : q.ToString(CultureInfo.InvariantCulture) + "E" + (-ndigits).ToString(CultureInfo.InvariantCulture);
        double v = double.Parse(text, NumberStyles.Float, CultureInfo.InvariantCulture);
        return negative ? -v : v;
    }

    /// <summary>round(x) as Python (to an integer, ties to even).</summary>
    public static double RoundInt(double x) => Math.Round(x, MidpointRounding.ToEven);

    /// <summary>f"{x:.nf}" as Python (the exact value rounded, ties to even).</summary>
    public static string Fixed(double x, int n)
    {
        double r = Round(x, n);
        return r.ToString("F" + n.ToString(CultureInfo.InvariantCulture), CultureInfo.InvariantCulture);
    }

    /// <summary>repr(float) as Python writes it into JSON: the shortest digits that read back the same, ".0" on
    /// whole numbers, an exponent (e-05, e+16) outside 1e-4 .. 1e16 (pystrtod.c, format_float_short, mode 'r').</summary>
    public static string Repr(double v)
    {
        if (double.IsNaN(v)) return "NaN";
        if (double.IsPositiveInfinity(v)) return "Infinity";
        if (double.IsNegativeInfinity(v)) return "-Infinity";
        if (v == 0) return double.IsNegative(v) ? "-0.0" : "0.0";
        string r = Math.Abs(v).ToString("R", CultureInfo.InvariantCulture);
        int ePos = r.IndexOfAny(['E', 'e']);
        int exp10 = 0;
        string mant = r;
        if (ePos >= 0)
        {
            exp10 = int.Parse(r[(ePos + 1)..], NumberStyles.AllowLeadingSign, CultureInfo.InvariantCulture);
            mant = r[..ePos];
        }
        int dot = mant.IndexOf('.');
        string intPart = dot >= 0 ? mant[..dot] : mant;
        string all = intPart + (dot >= 0 ? mant[(dot + 1)..] : "");
        string trimmed = all.TrimStart('0');
        int lead = all.Length - trimmed.Length;
        int decpt = intPart.Length - lead + exp10;                 // value = 0.DIGITS x 10^decpt
        string digits = trimmed.TrimEnd('0');
        if (digits.Length == 0) return v < 0 ? "-0.0" : "0.0";
        var sb = new StringBuilder();
        if (v < 0) sb.Append('-');
        if (decpt <= -4 || decpt > 16)
        {
            sb.Append(digits[0]);
            if (digits.Length > 1) sb.Append('.').Append(digits, 1, digits.Length - 1);
            int e = decpt - 1;
            sb.Append('e').Append(e < 0 ? '-' : '+').Append(Math.Abs(e).ToString("00", CultureInfo.InvariantCulture));
        }
        else if (decpt <= 0)
        {
            sb.Append("0.").Append('0', -decpt).Append(digits);
        }
        else if (decpt >= digits.Length)
        {
            sb.Append(digits).Append('0', decpt - digits.Length).Append(".0");
        }
        else
        {
            sb.Append(digits, 0, decpt).Append('.').Append(digits, decpt, digits.Length - decpt);
        }
        return sb.ToString();
    }
}

/// <summary>JSON written exactly as Python's json.dump(data, f, ensure_ascii=False, indent=2) writes it
/// (project.save), so that a project saved here is byte for byte the file the Python programs write.</summary>
public static class PyJson
{
    static readonly JsonDocumentOptions ReadOptions = new() { MaxDepth = 512 };

    /// <summary>Parse JSON text (a BOM is skipped, as Python's utf-8-sig). Numbers keep the text they were written with.
    /// A key given twice in an object keeps its first place and takes the last value, as Python's json.load does
    /// (a dict); JsonNode.Parse itself would only fail later, on the first look into such an object.</summary>
    public static JsonNode? Parse(string text)
    {
        if (text.Length > 0 && text[0] == '﻿') text = text[1..];
        using var doc = JsonDocument.Parse(text, ReadOptions);
        return Rebuild(doc.RootElement);
    }

    static JsonNode? Rebuild(JsonElement e)
    {
        switch (e.ValueKind)
        {
            case JsonValueKind.Object:
                var o = new JsonObject();
                foreach (var p in e.EnumerateObject()) o[p.Name] = Rebuild(p.Value);
                return o;
            case JsonValueKind.Array:
                var a = new JsonArray();
                foreach (var item in e.EnumerateArray()) a.Add(Rebuild(item));
                return a;
            case JsonValueKind.Null:
                return null;
            default:
                return JsonValue.Create(e.Clone());
        }
    }

    /// <summary>json.dumps(node, ensure_ascii=False, indent=indent); indent null: one line with ", " and ": ".</summary>
    public static string Dumps(JsonNode? node, int? indent = 2)
    {
        var sb = new StringBuilder(4096);
        Write(sb, node, indent, 0);
        return sb.ToString();
    }

    /// <summary>The bytes project.save writes: the indented text, a final newline, every "\n" as "\r\n" (Python's
    /// text mode on Windows), UTF-8 without BOM.</summary>
    public static byte[] FileBytes(JsonNode? node) => new UTF8Encoding(false).GetBytes((Dumps(node, 2) + "\n").Replace("\n", "\r\n"));

    /// <summary>project.save: write to path.tmp, then put it in place of path (the .tmp is taken away again when
    /// that fails).</summary>
    public static void WriteFile(JsonNode? node, string path)
    {
        string tmp = path + ".tmp";
        try
        {
            File.WriteAllBytes(tmp, FileBytes(node));
            File.Move(tmp, path, overwrite: true);
        }
        catch
        {
            try { if (File.Exists(tmp)) File.Delete(tmp); } catch (Exception) { }
            throw;
        }
    }

    static void Write(StringBuilder sb, JsonNode? node, int? indent, int level)
    {
        switch (node)
        {
            case null:
                sb.Append("null");
                return;
            case JsonObject obj:
                if (obj.Count == 0) { sb.Append("{}"); return; }
                sb.Append('{');
                bool first = true;
                foreach (var (key, value) in obj)
                {
                    if (!first) sb.Append(indent is null ? ", " : ",");
                    first = false;
                    if (indent is int n) sb.Append('\n').Append(' ', n * (level + 1));
                    String(sb, key);
                    sb.Append(": ");
                    Write(sb, value, indent, level + 1);
                }
                if (indent is int m) sb.Append('\n').Append(' ', m * level);
                sb.Append('}');
                return;
            case JsonArray arr:
                if (arr.Count == 0) { sb.Append("[]"); return; }
                sb.Append('[');
                for (int i = 0; i < arr.Count; i++)
                {
                    if (i > 0) sb.Append(indent is null ? ", " : ",");
                    if (indent is int n) sb.Append('\n').Append(' ', n * (level + 1));
                    Write(sb, arr[i], indent, level + 1);
                }
                if (indent is int k) sb.Append('\n').Append(' ', k * level);
                sb.Append(']');
                return;
            case JsonValue val:
                Value(sb, val);
                return;
        }
    }

    static void Value(StringBuilder sb, JsonValue val)
    {
        if (val.TryGetValue(out JsonElement el))
        {
            switch (el.ValueKind)
            {
                case JsonValueKind.String: String(sb, el.GetString()!); return;
                case JsonValueKind.Number: sb.Append(el.GetRawText()); return;          // the number as it was written
                case JsonValueKind.True: sb.Append("true"); return;
                case JsonValueKind.False: sb.Append("false"); return;
                case JsonValueKind.Null: sb.Append("null"); return;
                default: sb.Append(el.GetRawText()); return;
            }
        }
        // values made here: the .NET type says what Python would have (int, float, bool, str)
        if (val.TryGetValue(out string? s)) { String(sb, s!); return; }
        if (val.TryGetValue(out bool b)) { sb.Append(b ? "true" : "false"); return; }
        if (val.TryGetValue(out int i)) { sb.Append(i.ToString(CultureInfo.InvariantCulture)); return; }
        if (val.TryGetValue(out long l)) { sb.Append(l.ToString(CultureInfo.InvariantCulture)); return; }
        if (val.TryGetValue(out double d)) { sb.Append(Py.Repr(d)); return; }
        if (val.TryGetValue(out float f)) { sb.Append(Py.Repr(f)); return; }
        if (val.TryGetValue(out decimal m)) { sb.Append(m.ToString(CultureInfo.InvariantCulture)); return; }
        sb.Append(val.ToJsonString());
    }

    /// <summary>A string as Python's encoder writes it with ensure_ascii=False: " and \ escaped, \n \r \t \b \f short,
    /// the other control characters below 0x20 as \u00xx, everything else as it is.</summary>
    static void String(StringBuilder sb, string s)
    {
        sb.Append('"');
        foreach (char c in s)
        {
            switch (c)
            {
                case '"': sb.Append("\\\""); break;
                case '\\': sb.Append("\\\\"); break;
                case '\n': sb.Append("\\n"); break;
                case '\r': sb.Append("\\r"); break;
                case '\t': sb.Append("\\t"); break;
                case '\b': sb.Append("\\b"); break;
                case '\f': sb.Append("\\f"); break;
                default:
                    if (c < 0x20) sb.Append("\\u").Append(((int)c).ToString("x4", CultureInfo.InvariantCulture));
                    else sb.Append(c);
                    break;
            }
        }
        sb.Append('"');
    }
}
