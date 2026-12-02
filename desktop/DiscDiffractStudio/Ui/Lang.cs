using System.Reflection;
using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

namespace DiscDiffractStudio.Ui;

/// <summary>The window in English or in Chinese. The program's texts are written in Chinese; in English every text is
/// looked up where it is shown (labels, buttons, menus, combo boxes, tool tips, message boxes, what is drawn on the
/// canvas, what the engine says) in the catalogue data/lang_en.json (embedded; its sentences are collected from the
/// sources, interpolations as {0}, {1}, ...). A text that is not in it whole is translated
/// sentence by sentence; what fills a placeholder is translated in turn. A user's own names and paths stay as they are.
/// The engine's reports are translated the same way on its side (dvdgrating/lang.py, the same catalogue).</summary>
public static class Lang
{
    public static bool English { get; private set; }
    public static string Code => English ? "en" : "zh";

    sealed record Pattern(Regex Re, string En, string Key, int Weight);

    static readonly Dictionary<string, string> exact = new(StringComparer.Ordinal);
    static readonly List<Pattern> patterns = [];
    static readonly Dictionary<string, string> cache = new(StringComparer.Ordinal);
    static readonly object gate = new();
    static readonly Regex Cjk = new(@"[　-〿㐀-鿿＀-￯]", RegexOptions.Compiled);
    static readonly Regex Hole = new(@"\{(\d+)(?:[,:][^{}]*)?\}", RegexOptions.Compiled);

    /// <summary>Texts that had Chinese left after translation (to find what the catalogue still lacks).</summary>
    public static readonly HashSet<string> Missing = new(StringComparer.Ordinal);

    public static bool HasChinese(string? s) => s is not null && Cjk.IsMatch(s);

    /// <summary>Switch the language ("en" or "zh") for this run.</summary>
    public static void Use(string code)
    {
        lock (gate)
        {
            English = code == "en";
            cache.Clear();
            if (English && exact.Count == 0) Load();
        }
    }

    static void Load()
    {
        using var stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("lang_en.json");
        if (stream is null) return;
        var map = JsonSerializer.Deserialize<Dictionary<string, string>>(stream) ?? [];
        foreach (var (zh, en) in map)
        {
            if (string.IsNullOrEmpty(en)) continue;
            if (!Hole.IsMatch(zh))
            {
                exact[Unescape(zh)] = Unescape(en);
                continue;
            }
            // a template: its literal parts must say something (Chinese), else it would match anything
            var literal = Hole.Replace(zh, "");
            if (!HasChinese(literal)) continue;
            var sb = new StringBuilder("^");
            int at = 0;
            string key = "";
            foreach (Match m in Hole.Matches(zh))
            {
                string part = Unescape(zh[at..m.Index]);
                if (part.Length > key.Length) key = part;
                sb.Append(Regex.Escape(part)).Append($"(?<p{m.Groups[1].Value}>.*?)");
                at = m.Index + m.Length;
            }
            string tail = Unescape(zh[at..]);
            if (tail.Length > key.Length) key = tail;
            sb.Append(Regex.Escape(tail)).Append(@"\z");                                // \z: $ would also match before a last line break
            patterns.Add(new Pattern(new Regex(sb.ToString(), RegexOptions.Singleline | RegexOptions.CultureInvariant), en, key, Cjk.Matches(literal).Count));
        }
        var ordered = patterns.OrderByDescending(p => p.Weight).ToList();          // the most specific first; ties keep the catalogue's
        patterns.Clear();                                                          // order (a stable sort, as the engine's lang.py)
        patterns.AddRange(ordered);
    }

    static string Unescape(string s) => s.Replace("{{", "{").Replace("}}", "}");

    /// <summary>The text in the language in use: unchanged in Chinese, or when it has no Chinese in it.</summary>
    public static string T(string? s)
    {
        if (s is null) return "";
        if (!English || !HasChinese(s)) return s;
        lock (gate)
        {
            if (cache.TryGetValue(s, out var hit)) return hit;
        }
        string result = Whole(s, 0) ?? Sentences(s);
        // a template whose placeholder spans sentences ("正着放。看的时候{0}。" over two sentences) only when the
        // sentences one by one leave more Chinese
        if (HasChinese(result) && Whole(s, 0, loose: true) is { } wide && Cjk.Matches(wide).Count < Cjk.Matches(result).Count) result = wide;
        if (HasChinese(result))                                                 // a line put together from pieces
        {
            string joined = string.Concat(Regex.Split(s, @"(?<=\n)").Where(l => l.Length > 0).Select(LineJoined));
            if (Cjk.Matches(joined).Count < Cjk.Matches(result).Count) result = joined;
        }
        result = Tidy(result);
        lock (gate)
        {
            if (cache.Count > 20000) cache.Clear();
            cache[s] = result;
            if (HasChinese(result)) Missing.Add(s);
        }
        return result;
    }

    /// <summary>The whole text from the catalogue (exactly, or as one of its templates), or null.</summary>
    static string? Whole(string s, int depth, bool loose = false)
    {
        if (exact.TryGetValue(s, out var en)) return en;
        string trimmed = s.Trim();
        if (trimmed.Length != s.Length && exact.TryGetValue(trimmed, out en)) return s[..(s.Length - s.TrimStart().Length)] + en;
        // a known text inside marks, numbers or a name ("▾  对象", "● 提示"): the part from its first to its last Chinese character
        var first = Cjk.Match(s);
        if (first.Success)
        {
            int a = first.Index, b = s.Length - 1;
            while (b > a && !Cjk.IsMatch(s[b].ToString())) b--;
            if ((a > 0 || b < s.Length - 1) && exact.TryGetValue(s[a..(b + 1)], out en)) return s[..a] + en + s[(b + 1)..];
        }
        if (depth > 3) return null;
        // in quotation marks (“…”): the inside, quoted the English way
        if (s.Length > 2 && s[0] == '“' && s[^1] == '”' && s.IndexOf('“', 1) < 0)
            return Whole(s[1..^1], depth + 1) is { } q ? "\"" + q + "\"" : null;
        // a template behind leading spaces or line breaks (an indented line)
        if (trimmed.Length > 0 && trimmed.Length != s.Length && s.TrimEnd().Length == s.Length)
            return Whole(trimmed, depth + 1) is { } w ? s[..(s.Length - s.TrimStart().Length)] + w : null;
        foreach (var p in patterns)
        {
            if (p.Key.Length > 0 && !s.Contains(p.Key, StringComparison.Ordinal)) continue;
            var m = p.Re.Match(s);
            if (!m.Success) continue;
            // a short template ("{0} 到 {1}") is for short texts only, not for a sentence that happens to hold its word
            if (p.Weight <= 2 && (s.Length > 40 || m.Groups.Cast<Group>().Skip(1).Any(g => g.Value.IndexOfAny(['。', '，', '；', '：', '（']) >= 0)))
                continue;
            // a placeholder holds a value, not sentences (unless asked for: T's last resort)
            if (!loose && m.Groups.Cast<Group>().Skip(1).Any(g => g.Value.IndexOfAny(['。', '\n', '：']) >= 0)) continue;
            string filled = Hole.Replace(p.En, h =>
            {
                var g = m.Groups["p" + h.Groups[1].Value];
                return g.Success ? Value(g.Value, depth + 1) : h.Value;
            });
            return Unescape(filled);
        }
        return null;
    }

    /// <summary>What fills a placeholder: a number or a name stays, a phrase is translated in turn.</summary>
    static string Value(string v, int depth)
    {
        if (!HasChinese(v)) return v;
        if (v.Contains('、'))                                    // a list ("上下错开约0.21毫米、边上转动约0.30毫米"): item by item
        {
            var items = v.Split('、').Select(x => HasChinese(x) ? Whole(x, depth + 1) : x).ToList();
            if (items.All(x => x is not null && !HasChinese(x))) return string.Join(", ", items);
        }
        string en = Whole(v, depth) ?? (depth < 3 ? Sentences(v) : v);
        if (!HasChinese(en) || en != v) return en;             // translated (a name or a path may keep its Chinese)
        // words put together with spaces ("动画 8"): each word on its own
        var words = v.Split(' ');
        return words.Length > 1 ? string.Join(" ", words.Select(w => HasChinese(w) ? Whole(w, depth + 1) ?? w : w)) : en;
    }

    // a text put together from several pieces is split line by line, then sentence by sentence, then at semicolons:
    // each piece is looked up whole before it is split further (a catalogue sentence may hold a semicolon)
    static readonly Regex[] Levels = [new(@"(?<=\n)", RegexOptions.Compiled), new(@"(?<=[。！？])", RegexOptions.Compiled), new(@"(?<=；)", RegexOptions.Compiled)];

    static readonly char[][] Ends = [['\n'], ['。', '！', '？'], ['；']];

    static string Sentences(string s) => Split(s, 0);

    static string Split(string s, int level)
    {
        if (level >= Levels.Length) return Clauses(s);
        var pieces = Levels[level].Split(s).Where(p => p.Length > 0).ToList();
        if (pieces.Count <= 1) return Split(s, level + 1);
        var sb = new StringBuilder();
        for (int i = 0; i < pieces.Count; i++)
        {
            // the longest run of pieces from here that the catalogue has whole (a hint's sentence and the clauses after it)
            string? en = null;
            for (int j = pieces.Count - 1; j > i && en is null; j--)
            {
                if (i == 0 && j == pieces.Count - 1) continue;                  // the whole text: already tried
                en = Whole(string.Concat(pieces.Skip(i).Take(j - i + 1)), 1);
                if (en is not null) i = j;
            }
            string piece = pieces[i];
            if (en is null) en = Whole(piece, 1);
            if (en is null)
            {
                string body = piece.TrimEnd(Ends[level]);                         // only this level's mark: the next level splits the rest
                string end = piece[body.Length..];
                en = body.Length > 0 ? (Whole(body, 1) ?? Split(body, level + 1)) + end : end;
            }
            if (sb.Length > 0 && sb[^1] != '\n' && sb[^1] != ' ' && !en.StartsWith('\n')) sb.Append(' ');
            sb.Append(en);
        }
        return sb.ToString();
    }

    /// <summary>A sentence the catalogue does not have whole: split at its first colon or comma and tried in parts.</summary>
    static string Clauses(string s)
    {
        foreach (char sep in new[] { '：', '，' })
        {
            int at = s.IndexOf(sep);
            if (at <= 0 || at >= s.Length - 1) continue;
            string a = s[..(at + 1)], b = s[(at + 1)..];
            string? ea = Whole(a, 1) ?? Whole(a[..^1], 1);
            if (ea is null && !HasChinese(a[..^1])) ea = a[..^1];          // a name or a number before the colon ("A：...")
            if (ea is null) continue;
            if (!ea.EndsWith(':') && !ea.EndsWith(',') && Whole(a, 1) is null) ea += sep == '：' ? ":" : ",";
            return ea + " " + (Whole(b, 1) ?? Sentences(b));
        }
        // clause by clause at every comma, then item by item in a list ("上下错开约0.21毫米、边上转动约0.30毫米")
        foreach (char sep in new[] { '，', '、' })
        {
            var parts = s.Split(sep);
            if (parts.Length <= 1) continue;
            var ens = parts.Select(p => p.Length == 0 ? p : Whole(p, 1) ?? p).ToList();
            if (ens.Where((e, k) => e != parts[k]).Any()) return string.Join(", ", ens);
        }
        return s;
    }

    // a line the code put together from pieces ("…" + "，箭头{0}" + "：…"): the catalogue has each piece, starting with
    // its mark. The last resort, where the rest leaves Chinese: the line is cut before every comma, colon, semicolon,
    // list comma and opening bracket and before and after every sentence end, and the longest runs of cuts the catalogue
    // has whole are taken (dvdgrating/lang.py does the same)
    static readonly Regex JoinCut = new(@"(?=[，：；、（。！？])|(?<=[。！？])", RegexOptions.Compiled);
    const string JoinMarks = "，：；、（";

    static string LineJoined(string line)
    {
        string core = line.TrimEnd('\n');
        string std = Whole(line, 0) ?? Sentences(line);
        if (!HasChinese(std) || core.Length == 0) return std;
        string j = Joined(core) + line[core.Length..];
        return Cjk.Matches(j).Count < Cjk.Matches(std).Count ? j : std;
    }

    static string Joined(string s)
    {
        var pieces = JoinCut.Split(s).Where(p => p.Length > 0).ToList();
        var sb = new StringBuilder();
        int i = 0;
        while (i < pieces.Count)
        {
            string? en = null;
            for (int j = pieces.Count - 1; j >= i; j--)
            {
                if (i == 0 && j == pieces.Count - 1) continue;                  // the whole line: already tried
                en = Whole(string.Concat(pieces.Skip(i).Take(j - i + 1)), 1);
                if (en is not null && !HasChinese(en)) { i = j + 1; break; }   // a template half filled with Chinese is no match
                en = null;
            }
            if (en is null)
            {
                string piece = pieces[i++];
                en = Whole(piece, 1);                                           // (a user's Chinese name in it)
                if (en is null)
                {
                    string mark = JoinMarks.Contains(piece[0]) ? piece[..1] : "";
                    string body = piece[mark.Length..];
                    en = mark + (body.Length > 0 ? Whole(body, 1) ?? Sentences(body) : "");
                }
            }
            if (sb.Length > 0 && ".!?".Contains(sb[^1]) && en.Length > 0 && en[0] != ' ' && en[0] != '\n') sb.Append(' ');
            sb.Append(en);
        }
        return sb.ToString();
    }

    static readonly (string Zh, string En)[] Punctuation =
    [
        ("。", ". "), ("，", ", "), ("：", ": "), ("；", "; "), ("！", "! "), ("？", "? "), ("（", " ("), ("）", ") "),
        ("、", ", "), ("“", "\""), ("”", "\""), ("‘", "'"), ("’", "'"), ("《", "\""), ("》", "\""), ("～", "~"), ("　", " "),
        ("【", "["), ("】", "]"), ("．", "."), ("／", "/"), ("＋", "+"), ("－", "-"), ("％", "%"), ("＝", "="), ("·", "·"),
    ];
    static readonly Regex Spaces = new(@"[ ]{2,}", RegexOptions.Compiled);
    static readonly Regex SpaceBeforePunct = new(@" +([.,:;!?)])", RegexOptions.Compiled);

    /// <summary>Full-width punctuation left by values (lists like 1、2、3) made ASCII; spaces tidied.</summary>
    static string Tidy(string s)
    {
        if (!Cjk.IsMatch(s)) return s;
        foreach (var (zh, en) in Punctuation) s = s.Replace(zh, en, StringComparison.Ordinal);
        s = SpaceBeforePunct.Replace(Spaces.Replace(s, " "), "$1");
        return s.Replace(" \n", "\n").TrimEnd(' ');
    }

    // ---- where texts are shown ------------------------------------------------------------------------------------------
    /// <summary>Every label, button, check box, group and menu of `root` (and what is added to it later) shows its text
    /// translated, now and whenever it changes; combo boxes and list boxes show their items translated. Text boxes and
    /// number fields hold typed input: they are left alone.</summary>
    public static void Attach(Control root)
    {
        if (!English) return;
        Hook(root);
    }

    static readonly HashSet<object> hooked = new(ReferenceEqualityComparer.Instance);

    static void Hook(Control c)
    {
        lock (hooked)
        {
            if (!hooked.Add(c)) return;
        }
        if (Shows(c))
        {
            Fix(c);
            c.TextChanged += (_, _) => Fix(c);
        }
        if (c is ComboBox combo)
        {
            combo.FormattingEnabled = true;
            combo.Format += (_, e) => { if (e.Value is string v) e.Value = T(v); };
        }
        if (c is ListBox list)
        {
            list.FormattingEnabled = true;
            list.Format += (_, e) => { if (e.Value is string v) e.Value = T(v); };
        }
        if (c is ToolStrip strip)
        {
            foreach (ToolStripItem item in strip.Items) HookItem(item);
            strip.ItemAdded += (_, e) => HookItem(e.Item!);
        }
        if (c is ListView view)
        {
            foreach (ColumnHeader h in view.Columns) h.Text = T(h.Text);
        }
        foreach (Control child in c.Controls) Hook(child);
        c.ControlAdded += (_, e) => { if (e.Control is not null) Hook(e.Control); };
    }

    static bool Shows(Control c) => c is Label or ButtonBase or GroupBox or Form or TabPage or LinkLabel ||
                                    ((c is not (TextBoxBase or ComboBox or NumericUpDown or ListBox or UserControl)) && c.GetType().Name != "NumberBox"
                                     && c.Text.Length > 0 && c.Controls.Count == 0);

    static void Fix(Control c)
    {
        string t = c.Text;
        if (!HasChinese(t))
        {
            if (t.Contains('&')) PlainAmpersand(c);                    // English written by the program itself
            return;
        }
        string en = T(t);
        if (en == t) return;
        if (en.Contains('&') && !t.Contains('&')) PlainAmpersand(c);
        c.Text = en;
    }

    /// <summary>"B&W animation": the ampersand is part of the name, not a shortcut-key mark (which would show "BW").</summary>
    static void PlainAmpersand(Control c)
    {
        if (c is ButtonBase b) b.UseMnemonic = false;
        else if (c is Label l) l.UseMnemonic = false;
    }

    static void HookItem(ToolStripItem item)
    {
        lock (hooked)
        {
            if (!hooked.Add(item)) return;
        }
        void FixItem()
        {
            if (HasChinese(item.Text))
            {
                string t = item.Text, en = T(t);
                item.Text = en.Contains('&') && !t.Contains('&') ? en.Replace("&", "&&") : en;   // "B&W flip": not a shortcut key
            }
            if (HasChinese(item.ToolTipText)) item.ToolTipText = T(item.ToolTipText);
            if (item is ToolStripMenuItem m && HasChinese(m.ShortcutKeyDisplayString)) m.ShortcutKeyDisplayString = T(m.ShortcutKeyDisplayString);
        }
        FixItem();
        item.TextChanged += (_, _) => FixItem();
        if (item is ToolStripDropDownItem drop)
        {
            foreach (ToolStripItem sub in drop.DropDownItems) HookItem(sub);
            drop.DropDown.ItemAdded += (_, e) => HookItem(e.Item!);
        }
    }

    /// <summary>A file dialog's title and filter in the language in use.</summary>
    public static void Fix(CommonDialog dialog)
    {
        if (!English || dialog is not FileDialog f) return;
        f.Title = T(f.Title);
        f.Filter = T(f.Filter);
    }
}
