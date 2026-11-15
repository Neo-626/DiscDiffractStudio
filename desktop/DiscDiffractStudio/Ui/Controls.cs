using System.Drawing.Drawing2D;

namespace DiscDiffractStudio.Ui;

/// <summary>Sizes written for 96 DPI, made right for the screen the control is on.</summary>
public static class LayoutUi
{
    public static int Px(Control c, int n) => (int)Math.Round(n * Theme.Dpi(c) / 96.0);

    /// <summary>A button as every button of the window is made: native look, at least
    /// 62 x 32; what it does is wrapped so that a failure is shown, not thrown.</summary>
    public static Button Button(string text, Action action, string? tip = null, ToolTip? tips = null)
    {
        var b = new Button
        {
            Text = text, AutoSize = true, Height = 32, MinimumSize = new Size(62, 32), Margin = new Padding(2, 0, 4, 2),
            FlatStyle = FlatStyle.System, UseVisualStyleBackColor = true,
        };
        b.Click += (_, _) => Run(b, action);
        if (tip is not null && tips is not null) tips.SetToolTip(b, Lang.T(tip));
        return b;
    }

    public static void Run(Control owner, Action action)
    {
        try { action(); }
        catch (Exception e) { Fail(owner, e); }
    }

    /// <summary>When set (the window driven from code), no message box may appear; what would have been shown goes here instead.</summary>
    public static Action<string>? QuietReport;

    public static void Fail(Control owner, Exception e)
    {
        if (QuietReport is { } q) { q("操作未完成：" + e.Message); return; }
        MessageBox.Show(owner.FindForm(), Lang.T(e.Message), Lang.T("操作未完成"), MessageBoxButtons.OK, MessageBoxIcon.Warning);
    }

    /// <summary>A message box, or (QuietReport set) a line in the report; returns `quiet` there.</summary>
    public static DialogResult Ask(IWin32Window? owner, string text, string caption, MessageBoxButtons buttons, MessageBoxIcon icon,
                                   DialogResult quiet = DialogResult.No)
    {
        if (QuietReport is { } q) { q($"{caption}：{text}"); return quiet; }
        return owner is null ? MessageBox.Show(Lang.T(text), Lang.T(caption), buttons, icon) : MessageBox.Show(owner, Lang.T(text), Lang.T(caption), buttons, icon);
    }

    /// <summary>The window kept inside the working area of its screen (a little
    /// inset), never larger. Nothing for a maximised window, or one placed by hand (e.g. off the screen).</summary>
    public static void FitWorkingArea(Form f)
    {
        if (f.WindowState != FormWindowState.Normal || f.StartPosition == FormStartPosition.Manual || !f.IsHandleCreated) return;
        var area = Screen.FromControl(f).WorkingArea;
        int inset = Math.Min(12, Math.Min(area.Width, area.Height) / 20);
        area.Inflate(-inset, -inset);
        if (f.MinimumSize.Width > area.Width || f.MinimumSize.Height > area.Height)
            f.MinimumSize = new Size(Math.Min(f.MinimumSize.Width, area.Width), Math.Min(f.MinimumSize.Height, area.Height));
        var size = new Size(Math.Min(f.Width, area.Width), Math.Min(f.Height, area.Height));
        if (size != f.Size) f.Size = size;
        var at = new Point(Math.Clamp(f.Left, area.Left, area.Right - f.Width), Math.Clamp(f.Top, area.Top, area.Bottom - f.Height));
        if (at != f.Location) f.Location = at;
    }

    /// <summary>The nearest panel above `c` that scrolls (for a wheel turned over a field that does not take it).</summary>
    public static ScrollableControl? ScrollerOf(Control c)
    {
        for (var p = c.Parent; p is not null; p = p.Parent)
            if (p is ScrollableControl s && s.AutoScroll) return s;
        return null;
    }
}

/// <summary>The order children were added in, kept: WinForms moves a child that was hidden when its window is made
/// (shown for the first time) in the list of children, and a flow panel lays its children out in that list's order,
/// so sections and rows shown later would come out in another order (e.g. 亮度 above 对象).</summary>
internal sealed class ChildOrder(Control owner)
{
    readonly List<Control> intended = [];
    bool fixing;

    public void Added(Control c)
    {
        if (!intended.Contains(c)) intended.Add(c);
    }

    public void Removed(Control c) => intended.Remove(c);

    public void Keep()
    {
        if (fixing) return;
        fixing = true;
        try
        {
            for (int i = 0; i < intended.Count; i++)
                if (owner.Controls.GetChildIndex(intended[i], false) is int at && at >= 0 && at != i) owner.Controls.SetChildIndex(intended[i], i);
        }
        finally { fixing = false; }
    }
}

/// <summary>Children one under the other, each as wide as the stack: native heights are kept.</summary>
public class VerticalStack : FlowLayoutPanel
{
    readonly ChildOrder order;

    public VerticalStack()
    {
        order = new ChildOrder(this);
        FlowDirection = FlowDirection.TopDown;
        WrapContents = false;
        AutoSize = true;
        AutoSizeMode = AutoSizeMode.GrowAndShrink;
        Dock = DockStyle.Top;
        Margin = Padding.Empty;
    }

    protected override void OnControlAdded(ControlEventArgs e)
    {
        base.OnControlAdded(e);
        if (e.Control is not null) order.Added(e.Control);
    }

    protected override void OnControlRemoved(ControlEventArgs e)
    {
        base.OnControlRemoved(e);
        if (e.Control is not null) order.Removed(e.Control);
    }

    protected override void OnLayout(LayoutEventArgs e)
    {
        order.Keep();
        int width = Math.Max(0, ClientSize.Width - Padding.Horizontal);
        foreach (Control c in Controls)
        {
            int w = Math.Max(0, width - c.Margin.Horizontal);
            if (c.AutoSize)
            {
                if (c.MaximumSize.Width != w || c.MinimumSize.Width != w)
                {
                    c.MaximumSize = new Size(w, 0);
                    c.MinimumSize = new Size(w, c.MinimumSize.Height);
                }
            }
            else if (c.Width != w) c.Width = w;
        }
        base.OnLayout(e);
    }
}

/// <summary>A row that wraps when it gets narrow.</summary>
public class WrappingFlowPanel : FlowLayoutPanel
{
    readonly ChildOrder order;

    public WrappingFlowPanel()
    {
        order = new ChildOrder(this);
        FlowDirection = FlowDirection.LeftToRight;
        WrapContents = true;
        AutoSize = true;
        AutoSizeMode = AutoSizeMode.GrowAndShrink;
    }

    protected override void OnControlAdded(ControlEventArgs e)
    {
        base.OnControlAdded(e);
        if (e.Control is not null) order.Added(e.Control);
    }

    protected override void OnControlRemoved(ControlEventArgs e)
    {
        base.OnControlRemoved(e);
        if (e.Control is not null) order.Removed(e.Control);
    }

    protected override void OnLayout(LayoutEventArgs e)
    {
        order.Keep();
        int width = ClientSize.Width - Padding.Horizontal;
        if (width > 40)
            foreach (Control c in Controls)
            {
                // only what sizes itself to its text; a fixed size stays (a maximum with height 0 would squash it)
                int w = Math.Max(10, width - c.Margin.Horizontal);
                if (c.AutoSize && c.MaximumSize.Width != w) c.MaximumSize = new Size(w, 0);
            }
        base.OnLayout(e);
    }
}

/// <summary>A section of the property panel: a flat grey header that opens and closes it, a white body.</summary>
public sealed class InspectorSection : VerticalStack
{
    readonly Button header;
    readonly string title;
    public VerticalStack Body { get; }

    public InspectorSection(string title, bool open = true)
    {
        this.title = title;
        Margin = new Padding(0, 0, 0, 8);
        header = new Button
        {
            FlatStyle = FlatStyle.Flat, AutoSize = false, Height = 36, TextAlign = ContentAlignment.MiddleLeft,
            BackColor = Theme.SectionHeader, ForeColor = Theme.SectionText, Padding = new Padding(8, 4, 8, 4), Margin = Padding.Empty,
            Cursor = Cursors.Hand, UseVisualStyleBackColor = false,
        };
        header.FlatAppearance.BorderSize = 0;
        header.FlatAppearance.MouseOverBackColor = Color.FromArgb(0xDD, 0xE3, 0xEB);
        Body = new VerticalStack { BackColor = Theme.Card, Padding = new Padding(10, 8, 10, 12), Margin = Padding.Empty, Visible = open };
        header.Click += (_, _) => Open = !Open;
        Controls.Add(header);
        Controls.Add(Body);
        UpdateHeader();
    }

    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public bool Open
    {
        get => Body.Visible;
        set { Body.Visible = value; UpdateHeader(); }
    }

    void UpdateHeader() => header.Text = (Body.Visible ? "▾  " : "▸  ") + title;

    public string Title => title;
}

/// <summary>The one saturated blue button of the window (刻录光盘…); pale when it cannot be used yet.</summary>
public sealed class PrimaryButton : Button
{
    public PrimaryButton()
    {
        SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer, true);
        FlatStyle = FlatStyle.Flat;
        FlatAppearance.BorderSize = 0;
        ForeColor = Color.White;
        BackColor = Theme.Primary;
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.Clear(Parent?.BackColor ?? Theme.Card);
        g.SmoothingMode = SmoothingMode.AntiAlias;
        var r = new RectangleF(0.5f, 0.5f, Width - 1.5f, Height - 2.5f);
        using var path = new GraphicsPath();
        float k = 4f * Theme.Dpi(this) / 96f;
        path.AddArc(r.Left, r.Top, 2 * k, 2 * k, 180, 90);
        path.AddArc(r.Right - 2 * k, r.Top, 2 * k, 2 * k, 270, 90);
        path.AddArc(r.Right - 2 * k, r.Bottom - 2 * k, 2 * k, 2 * k, 0, 90);
        path.AddArc(r.Left, r.Bottom - 2 * k, 2 * k, 2 * k, 90, 90);
        path.CloseFigure();
        using var fill = new SolidBrush(Enabled ? Theme.Primary : Theme.PrimaryOff);
        g.FillPath(fill, path);
        TextRenderer.DrawText(g, Text, Font, Rectangle.Round(r), Color.White,
                              TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.SingleLine);
    }
}

/// <summary>The three columns: list | disc | properties, with splitters the user can drag. The
/// side widths are kept in 96-DPI units; only a drag by the user changes them.</summary>
public sealed class EditorWorkspace : Panel
{
    readonly SplitContainer outer, inner;
    bool applying;
    public int LeftWidth { get; private set; }
    public int RightWidth { get; private set; }
    public event Action? WidthsChanged;

    public EditorWorkspace(Control left, Control centre, Control right, int leftWidth = 200, int rightWidth = 340)
    {
        (LeftWidth, RightWidth) = (leftWidth, rightWidth);
        Dock = DockStyle.Fill;
        BackColor = Theme.Window;
        outer = new SplitContainer { Dock = DockStyle.Fill, FixedPanel = FixedPanel.Panel1, BackColor = Theme.Window, TabStop = false };
        inner = new SplitContainer { Dock = DockStyle.Fill, FixedPanel = FixedPanel.Panel2, BackColor = Theme.Window, TabStop = false };
        left.Dock = centre.Dock = right.Dock = DockStyle.Fill;
        outer.Panel1.Controls.Add(left);
        outer.Panel2.Controls.Add(inner);
        inner.Panel1.Controls.Add(centre);
        inner.Panel2.Controls.Add(right);
        Controls.Add(outer);
        outer.SplitterMoved += (_, _) => Moved();
        inner.SplitterMoved += (_, _) => Moved();
    }

    public void SetWidths(int left, int right)
    {
        (LeftWidth, RightWidth) = (left, right);
        Apply();
    }

    void Moved()
    {
        if (applying || !IsHandleCreated) return;
        double k = 96.0 / Theme.Dpi(this);
        LeftWidth = (int)Math.Round(outer.SplitterDistance * k);
        RightWidth = (int)Math.Round((inner.Width - inner.SplitterDistance - inner.SplitterWidth) * k);
        WidthsChanged?.Invoke();
    }

    protected override void OnLayout(LayoutEventArgs levent)
    {
        base.OnLayout(levent);
        Apply();
    }

    void Apply()
    {
        if (Width <= 0) return;
        applying = true;
        try
        {
            int splitter = Math.Max(6, LayoutUi.Px(this, 7));
            outer.SplitterWidth = inner.SplitterWidth = splitter;
            int minSide = LayoutUi.Px(this, 130), minCentre = LayoutUi.Px(this, 90);
            int total = outer.Width;
            int l = Math.Clamp(LayoutUi.Px(this, LeftWidth), Math.Min(minSide, total / 4), Math.Max(minSide, total - minCentre - minSide - 2 * splitter));
            if (outer.SplitterDistance != l && l > 0 && l < total - splitter) outer.SplitterDistance = l;
            int innerTotal = inner.Width;
            int r = Math.Clamp(LayoutUi.Px(this, RightWidth), Math.Min(LayoutUi.Px(this, 230), innerTotal / 3), Math.Max(LayoutUi.Px(this, 230), innerTotal - minCentre - splitter));
            int d = innerTotal - r - splitter;
            if (d > 0 && inner.SplitterDistance != d) inner.SplitterDistance = d;
        }
        catch (InvalidOperationException) { }
        finally { applying = false; }
    }
}
