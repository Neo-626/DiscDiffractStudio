using System.Drawing.Drawing2D;
using System.Text.Json.Nodes;

namespace DiscDiffractStudio.Ui;

/// <summary>A part of a row's details that has a button of its own (the engine's "items").</summary>
public sealed record HintItem(string Text, JsonNode? Action);

/// <summary>One row of the hint list (the engine's hints.hint_rows: {"level", "colour", "text", "detail", "items"?,
/// "action"?}; an action is {"label", "cmd", "changes"?, "slow"?}).</summary>
public sealed record HintRow(string Level, string Text, string Detail, JsonNode? Action)
{
    public IReadOnlyList<HintItem> Items { get; init; } = [];

    /// <summary>The dot's colour as the engine gives it ("#d93025"), when it does.</summary>
    public string? Colour { get; init; }

    /// <summary>The colour of the dot: red must be changed before export, orange spoils the picture, grey minor or
    /// never burned, green everything passed.</summary>
    public Color Dot
    {
        get
        {
            if (Colour is { Length: 7 } c && c[0] == '#' && int.TryParse(c[1..], System.Globalization.NumberStyles.HexNumber, null, out int rgb))
                return Color.FromArgb(255, (rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF);
            return Level.ToLowerInvariant() switch
            {
                var l when l.Contains("error") || l.Contains("red") || l.Contains("bad") => Theme.DotRed,
                var l when l.Contains("warn") || l.Contains("orange") => Theme.DotOrange,
                var l when l.Contains("ok") || l.Contains("good") || l.Contains("green") || l.Contains("pass") => Theme.DotGreen,
                _ => Theme.DotGrey,
            };
        }
    }

    /// <summary>The button's words, when the row has something the program can do (action as a word, or an object
    /// with "label").</summary>
    public string? ButtonText => Action switch
    {
        JsonObject o when o["label"] is JsonValue v && v.TryGetValue(out string? s) => s,
        JsonValue v when v.TryGetValue(out string? s) => ActionWords(s),
        _ => null,
    };

    static string ActionWords(string s) => s switch
    {
        "auto_adjust" or "brighten" => "自动拉亮",
        "auto_span" or "narrow_span" => "缩小取帧范围",
        "widen_span" => "放宽取帧范围",
        "converge_auto" or "auto_converge" => "自动会聚",
        "period_standard" or "standard" => "改回标准",
        "slot12" or "to_12" => "放到 12 点",
        "face" or "align" or "facing" => "对准",
        _ => s,
    };
}

/// <summary>The hint list: at most 5 one-line rows, each with a drawn coloured dot and, where the
/// program can fix it, a button; a click on a row opens its details. Rows are made once and only refilled. While a
/// newly selected object is checked, one grey "正在检查……" row keeps the height the list had; while the same object is
/// checked again, the old rows stay, faded.</summary>
public sealed class HintList : UserControl
{
    public const int MaxRows = 5;

    sealed class Slot
    {
        public readonly Dot Dot = new();
        public readonly Label Text = new() { AutoSize = false, AutoEllipsis = true, TextAlign = ContentAlignment.MiddleLeft, Cursor = Cursors.Hand, Margin = Padding.Empty };
        public readonly Button Button = new() { AutoSize = true, FlatStyle = FlatStyle.System, Margin = Padding.Empty, Visible = false };
        public readonly Label Detail = new() { AutoSize = false, ForeColor = Theme.Muted, Visible = false, Margin = Padding.Empty };
        // the buttons of the parts of the details that have one (made once; shown when the row is open)
        public readonly Button[] ItemButtons = Enumerable.Range(0, 3).Select(_ => new Button { AutoSize = true, FlatStyle = FlatStyle.System, Margin = Padding.Empty, Visible = false }).ToArray();
        public readonly List<HintItem> Acting = [];
        public HintRow? Row;
        public bool Open;
    }

    readonly List<Slot> slots = [];
    readonly ToolTip tips = new();
    IReadOnlyList<HintRow> rows = [];
    bool faded;
    int keepHeight;

    /// <summary>A row's button was pressed.</summary>
    public event Action<HintRow>? ActionClicked;

    public HintList()
    {
        BackColor = Theme.Card;
        AutoSize = true;
        Margin = Padding.Empty;
        for (int i = 0; i < MaxRows; i++)
        {
            var s = new Slot();
            s.Text.Click += (_, _) => Toggle(s);
            s.Dot.Click += (_, _) => Toggle(s);
            s.Button.Click += (_, _) => { if (s.Row is { } r) ActionClicked?.Invoke(r); };
            Controls.Add(s.Dot);
            Controls.Add(s.Text);
            Controls.Add(s.Button);
            Controls.Add(s.Detail);
            for (int b = 0; b < s.ItemButtons.Length; b++)
            {
                int at = b;
                s.ItemButtons[b].Click += (_, _) =>
                {
                    if (s.Row is { } r && at < s.Acting.Count) ActionClicked?.Invoke(new HintRow(r.Level, s.Acting[at].Text, "", s.Acting[at].Action));
                };
                Controls.Add(s.ItemButtons[b]);
            }
            slots.Add(s);
        }
        SetRows([]);
    }

    public IReadOnlyList<HintRow> Rows => rows;
    public bool Faded => faded;

    /// <summary>The rows to show (more than MaxRows: the last one says how many more).</summary>
    public void SetRows(IReadOnlyList<HintRow> list)
    {
        if (list.Count > MaxRows)
        {
            var kept = list.Take(MaxRows - 1).ToList();
            int more = list.Count - kept.Count;
            kept.Add(new HintRow("info", $"还有 {more} 条（点开）", string.Join("\n", list.Skip(MaxRows - 1).Select(r => r.Text + (r.Detail.Length > 0 ? "：" + r.Detail : ""))), null));
            list = kept;
        }
        rows = list;
        faded = false;
        keepHeight = 0;
        for (int i = 0; i < slots.Count; i++)
        {
            var s = slots[i];
            var row = i < list.Count ? list[i] : null;
            bool same = s.Row is not null && row is not null && s.Row.Text == row.Text;
            s.Row = row;
            s.Open = same && s.Open;
            s.Dot.Colour = row?.Dot ?? Theme.DotGrey;
            s.Text.Text = row?.Text ?? "";
            s.Text.ForeColor = Theme.Text;
            s.Detail.Text = row?.Detail ?? "";
            string? button = row?.ButtonText;
            s.Button.Text = button ?? "";
            s.Button.Visible = button is not null;
            tips.SetToolTip(s.Text, row is not null && row.Detail.Length > 0 ? Lang.T("点一下看说明") : null);
            bool on = row is not null;
            s.Dot.Visible = s.Text.Visible = on;
            s.Detail.Visible = on && s.Open && s.Detail.Text.Length > 0;
            s.Acting.Clear();
            if (row is not null) s.Acting.AddRange(row.Items.Where(it => it.Action is not null).Take(s.ItemButtons.Length));
            for (int b = 0; b < s.ItemButtons.Length; b++)
            {
                var ib = s.ItemButtons[b];
                ib.Text = b < s.Acting.Count ? new HintRow("", "", "", s.Acting[b].Action).ButtonText ?? "改" : "";
                ib.Visible = on && s.Open && b < s.Acting.Count;
            }
        }
        Relayout();
    }

    /// <summary>The object is being checked again (faded old rows), or a new one is (one grey row, same height).</summary>
    public void Pending(bool newObject)
    {
        if (newObject || rows.Count == 0)
        {
            int h = Height;
            SetRows([new HintRow("info", "正在检查……", "", null)]);
            keepHeight = rows.Count == 0 ? 0 : h;
        }
        else
        {
            faded = true;
            foreach (var s in slots) s.Text.ForeColor = Theme.Muted;
        }
        Relayout();
    }

    void Toggle(Slot s)
    {
        if (s.Row is null || s.Detail.Text.Length == 0) return;
        s.Open = !s.Open;
        s.Detail.Visible = s.Open;
        for (int b = 0; b < s.ItemButtons.Length; b++) s.ItemButtons[b].Visible = s.Open && b < s.Acting.Count;
        Relayout();
    }

    /// <summary>Open or close a row's details as a click would (the window driven from code).</summary>
    internal void ToggleRow(int i)
    {
        if (i >= 0 && i < slots.Count) Toggle(slots[i]);
    }

    void Relayout()
    {
        PerformLayout();
        Parent?.PerformLayout();
        Invalidate();
    }

    int RowHeight => Math.Max(LayoutUi.Px(this, 28), Font.Height + LayoutUi.Px(this, 10));

    protected override void OnLayout(LayoutEventArgs e)
    {
        base.OnLayout(e);
        Arrange(ClientSize.Width, apply: true);
    }

    int Arrange(int w, bool apply)
    {
        int y = 0, dot = LayoutUi.Px(this, 16), gap = LayoutUi.Px(this, 6), rh = RowHeight;
        foreach (var s in slots)
        {
            if (s.Row is null) continue;
            int bw = 0;
            if (s.Button.Visible) bw = Math.Max(s.Button.GetPreferredSize(Size.Empty).Width, LayoutUi.Px(this, 62));
            // one line; a text too long for it (English) takes a second line rather than ending in "…"
            int tw = Math.Max(10, w - dot - gap / 2 - (bw > 0 ? bw + gap : 0)), h = rh;
            if (TextRenderer.MeasureText(s.Text.Text, s.Text.Font, new Size(int.MaxValue, int.MaxValue), TextFormatFlags.SingleLine).Width > tw)
                h = Math.Max(rh, TextRenderer.MeasureText(s.Text.Text, s.Text.Font, new Size(tw, int.MaxValue),
                                                          TextFormatFlags.WordBreak | TextFormatFlags.TextBoxControl).Height + LayoutUi.Px(this, 8));
            if (apply)
            {
                int bh = Math.Min(rh - 2, LayoutUi.Px(this, 26));
                if (bw > 0) s.Button.SetBounds(w - bw, y + (h - bh) / 2, bw, bh);
                s.Dot.SetBounds(0, y, dot, h);
                s.Text.SetBounds(dot + gap / 2, y, tw, h);
            }
            y += h;
            if (s.Detail.Visible)
            {
                int dw = Math.Max(10, w - dot - gap / 2);
                var size = TextRenderer.MeasureText(s.Detail.Text, s.Detail.Font, new Size(dw, int.MaxValue), TextFormatFlags.WordBreak);
                if (apply) s.Detail.SetBounds(dot + gap / 2, y, dw, size.Height + LayoutUi.Px(this, 4));
                y += size.Height + LayoutUi.Px(this, 8);
                int x = dot + gap / 2, bh = LayoutUi.Px(this, 28), shown = 0;
                foreach (var ib in s.ItemButtons)
                {
                    if (!ib.Visible) continue;
                    int iw = Math.Max(ib.GetPreferredSize(Size.Empty).Width, LayoutUi.Px(this, 62));
                    if (apply) ib.SetBounds(x, y, iw, bh);
                    x += iw + gap;
                    shown++;
                }
                if (shown > 0) y += bh + LayoutUi.Px(this, 6);
            }
        }
        return Math.Max(y, keepHeight);
    }

    public override Size GetPreferredSize(Size proposedSize)
    {
        int w = proposedSize.Width > 0 && proposedSize.Width < 100000 ? proposedSize.Width : Math.Max(Width, LayoutUi.Px(this, 300));
        return new Size(w, Math.Max(Arrange(w, apply: false), LayoutUi.Px(this, 4)));
    }

    /// <summary>The round coloured dot at the start of a row (drawn, so that no font is needed for it).</summary>
    sealed class Dot : Control
    {
        Color colour = Theme.DotGrey;

        public Dot()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            BackColor = Theme.Card;
            Cursor = Cursors.Hand;
        }

        [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
        public Color Colour
        {
            get => colour;
            set { colour = value; Invalidate(); }
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            e.Graphics.Clear(BackColor);
            e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
            float d = 9f * Theme.Dpi(this) / 96f;
            using var b = new SolidBrush(Parent is HintList { Faded: true } ? Color.FromArgb(110, colour) : colour);
            e.Graphics.FillEllipse(b, (Width - d) / 2f, (Height - d) / 2f, d, d);
        }
    }
}
