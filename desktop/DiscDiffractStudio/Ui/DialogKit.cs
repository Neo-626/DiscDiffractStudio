using System.Diagnostics;
using System.Drawing.Drawing2D;
using System.Globalization;
using System.Numerics;
using System.Runtime.InteropServices;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using DiscDiffractStudio.Engine;
using DiscDiffractStudio.Model;

namespace DiscDiffractStudio.Ui;

/// <summary>What the dialogs and the material shelf do through the outside world, each replaceable (as BurnServices
/// is): showing a window modally, asking a question, opening a file with its
/// program or in Explorer, choosing files. With <see cref="OffScreen"/> every window of ours opens beyond the screens
/// (x ≥ 4000) without taking the focus, and the replacements answer every question: nothing reaches the screen.</summary>
public static class DialogServices
{
    /// <summary>When set, the dialogs open off the screen and never take the focus.</summary>
    public static bool OffScreen { get; set; }

    /// <summary>Show a dialog modally and hand back how it was closed.</summary>
    public static Func<Form, IWin32Window?, Task<DialogResult>> ShowModal { get; set; } =
        (form, owner) => Task.FromResult(owner is null ? form.ShowDialog() : form.ShowDialog(owner));

    /// <summary>A question or a warning (MessageBox.Show).</summary>
    public static Func<IWin32Window?, string, string, MessageBoxButtons, MessageBoxIcon, DialogResult> Ask { get; set; } =
        (owner, text, title, buttons, icon) => owner is null ? MessageBox.Show(Lang.T(text), Lang.T(title), buttons, icon)
                                                            : MessageBox.Show(owner, Lang.T(text), Lang.T(title), buttons, icon);

    /// <summary>Open a file with the program Windows has for it (the help page in the browser).</summary>
    public static Action<string> OpenInShell { get; set; } = path =>
    {
        using var p = Process.Start(new ProcessStartInfo(path) { UseShellExecute = true });
    };

    /// <summary>Show a file selected in Explorer.</summary>
    public static Action<string> ShowInFolder { get; set; } = path =>
    {
        using var p = Process.Start("explorer.exe", "/select,\"" + path + "\"");
    };

    /// <summary>A file or folder chooser (OpenFileDialog, SaveFileDialog, FolderBrowserDialog).</summary>
    public static Func<CommonDialog, IWin32Window?, DialogResult> Pick { get; set; } =
        (dialog, owner) =>
        {
            Lang.Fix(dialog);
            return owner is null ? dialog.ShowDialog() : dialog.ShowDialog(owner);
        };

    /// <summary>One of our dialogs is about to be shown (code driving the window can take it from here and work it).</summary>
    public static event Action<Form>? Opening;

    internal static Task<DialogResult> Show(DialogForm form, IWin32Window? owner)
    {
        form.OwnerWindow = owner;
        Lang.Attach(form);                                                // in English: every text of it translated
        Opening?.Invoke(form);
        return ShowModal(form, owner);
    }
}

/// <summary>A dialog: every size written for 96 DPI and scaled by
/// Windows (AutoScaleMode.Dpi), Microsoft YaHei UI 10 pt, kept inside the screen's working area; build the controls,
/// then call CompleteLayout(). It grows to its content when it is shown (never past the screen).</summary>
public class DialogForm : Form
{
    internal IWin32Window? OwnerWindow;

    protected DialogForm(string title, int width, int height)
    {
        SuspendLayout();
        AutoScaleDimensions = new SizeF(96f / Theme.TestScale, 96f / Theme.TestScale);
        AutoScaleMode = AutoScaleMode.Dpi;
        Font = Theme.Dialog;
        Text = title;
        BackColor = Theme.Card;
        ShowIcon = false;
        ShowInTaskbar = false;
        MinimizeBox = false;
        MaximizeBox = false;
        KeyPreview = true;
        ClientSize = new Size(width, height);
        MinimumSize = new Size(Math.Min(width, 440), 300);
        StartPosition = FormStartPosition.CenterParent;
        if (DialogServices.OffScreen)
        {
            StartPosition = FormStartPosition.Manual;
            var v = SystemInformation.VirtualScreen;
            Location = new Point(Math.Max(4000, v.Right + 200), Math.Max(0, v.Top));
        }
    }

    protected void CompleteLayout() => ResumeLayout(true);

    protected override bool ShowWithoutActivation => DialogServices.OffScreen || base.ShowWithoutActivation;

    protected override CreateParams CreateParams
    {
        get
        {
            var cp = base.CreateParams;
            if (DialogServices.OffScreen) cp.ExStyle |= 0x08000000 | 0x00000080;        // WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
            return cp;
        }
    }

    /// <summary>The content that decides the height (set by the dialog), and the parts that are always there.</summary>
    protected Control? Content;
    protected Panel? Scroller;
    protected Control? BottomBar;

    protected override void OnLoad(EventArgs e)
    {
        base.OnLoad(e);
        FitContent(centre: true);
    }

    protected override void OnShown(EventArgs e)
    {
        base.OnShown(e);
        FitWorkingArea();
    }

    protected override void OnDpiChanged(DpiChangedEventArgs e)
    {
        base.OnDpiChanged(e);
        if (IsHandleCreated && !IsDisposed) BeginInvoke(FitWorkingArea);
    }

    /// <summary>As tall as the content wants (only ever taller, so that nothing jumps while it is used), inside the
    /// screen; centred on the window that opened it the first time.</summary>
    protected void FitContent(bool centre = false)
    {
        if (Content is null || Scroller is null || !IsHandleCreated || WindowState != FormWindowState.Normal) return;
        PerformLayout();
        int want = Content.Height + Scroller.Padding.Vertical + (BottomBar is { Visible: true } ? BottomBar.Height : 0);
        int h = want + (Height - ClientSize.Height);
        if (!DialogServices.OffScreen)
        {
            var area = Screen.FromControl(this).WorkingArea;
            h = Math.Min(h, area.Height - 2 * Inset(area));
        }
        if (h > Height) Height = h;
        if (centre) Centre();
        FitWorkingArea();
    }

    static int Inset(Rectangle area) => Math.Min(12, Math.Min(area.Width, area.Height) / 20);

    void Centre()
    {
        if (DialogServices.OffScreen) return;
        Rectangle around = Screen.FromControl(this).WorkingArea;
        if (OwnerWindow is not null && Control.FromHandle(OwnerWindow.Handle) is Control c && c.FindForm() is Form f && f.Visible
            && f.WindowState != FormWindowState.Minimized)
            around = f.Bounds;
        Location = new Point(around.Left + (around.Width - Width) / 2, around.Top + Math.Max(0, (around.Height - Height) / 3));
    }

    void FitWorkingArea()
    {
        if (DialogServices.OffScreen || WindowState != FormWindowState.Normal) return;
        var area = Screen.FromControl(this).WorkingArea;
        int inset = Inset(area);
        area.Inflate(-inset, -inset);
        MinimumSize = new Size(Math.Min(MinimumSize.Width, area.Width), Math.Min(MinimumSize.Height, area.Height));
        Size = new Size(Math.Min(Width, area.Width), Math.Min(Height, area.Height));
        Location = new Point(Math.Clamp(Left, area.Left, Math.Max(area.Left, area.Right - Width)),
                             Math.Clamp(Top, area.Top, Math.Max(area.Top, area.Bottom - Height)));
    }

    /// <summary>The usual frame of a dialog: a white scrolling body with `content` (a DialogStack) and a bar of
    /// buttons at the bottom.</summary>
    protected void Frame(DialogStack content, Control buttons, int padding = 16)
    {
        Content = content;
        Scroller = DialogLayout.ScrollBody(content, padding);
        BottomBar = buttons;
        Controls.Add(Scroller);          // the Fill part first, then what is docked around it
        Controls.Add(buttons);
    }
}

/// <summary>Children one under the other, each as wide as the stack: labels wrap,
/// native inputs keep their own height.</summary>
public class DialogStack : FlowLayoutPanel
{
    bool fitting;

    public DialogStack()
    {
        FlowDirection = FlowDirection.TopDown;
        WrapContents = false;
        AutoSize = true;
        AutoSizeMode = AutoSizeMode.GrowAndShrink;
        Dock = DockStyle.Top;
        Margin = Padding.Empty;
    }

    protected override void OnSizeChanged(EventArgs e) { base.OnSizeChanged(e); FitChildren(); }
    protected override void OnPaddingChanged(EventArgs e) { base.OnPaddingChanged(e); FitChildren(); }
    protected override void OnFontChanged(EventArgs e) { base.OnFontChanged(e); FitChildren(); }
    protected override void OnDpiChangedAfterParent(EventArgs e) { base.OnDpiChangedAfterParent(e); FitChildren(); }

    protected override void OnControlAdded(ControlEventArgs e)
    {
        if (e.Control is { } child)
        {
            child.Dock = DockStyle.None;
            child.Anchor = AnchorStyles.Top | AnchorStyles.Left;
            if (child is UpDownBase or ComboBox || child is TextBox { Multiline: false }) child.AutoSize = true;
        }
        base.OnControlAdded(e);
        FitChildren();
    }

    void FitChildren()
    {
        if (fitting) return;
        fitting = true;
        try
        {
            int available = Math.Max(1, ClientSize.Width - Padding.Horizontal);
            bool rewrapped = false;
            foreach (Control child in Controls)
            {
                int width = Math.Max(1, available - child.Margin.Horizontal);
                rewrapped |= child.Width != width;
                int height = child switch
                {
                    UpDownBase input => input.PreferredHeight,
                    ComboBox input => input.PreferredHeight,
                    TextBox { Multiline: false } input => input.PreferredHeight,
                    _ => child.MinimumSize.Height,
                };
                var minimum = new Size(width, height);
                if (child.MinimumSize != minimum || child.MaximumSize.Width != width)
                {
                    child.MinimumSize = Size.Empty;
                    child.MaximumSize = new Size(width, 0);
                    child.MinimumSize = minimum;
                }
                if (child.Width != width) child.Width = width;
                if (child is UpDownBase or ComboBox || child is TextBox { Multiline: false }) child.Height = height;
            }
            // texts that wrapped to more lines (a scroll bar came and made the stack narrower) make it taller: the
            // panel around it lays it out again once they have their new heights (otherwise a dialog on a 1366×768
            // screen keeps its old height and cuts its last note)
            if (rewrapped && AutoSize && Parent is { } p && IsHandleCreated)
                BeginInvoke(() => { if (!IsDisposed && !p.IsDisposed) p.PerformLayout(); });
        }
        finally { fitting = false; }
    }
}

/// <summary>A row of controls that wraps when it gets narrow.</summary>
public class DialogRow : FlowLayoutPanel
{
    bool fitting;

    public DialogRow()
    {
        FlowDirection = FlowDirection.LeftToRight;
        WrapContents = true;
        AutoSize = true;
        AutoSizeMode = AutoSizeMode.GrowAndShrink;
        Margin = new Padding(0, 0, 0, 2);
    }

    protected override void OnLayout(LayoutEventArgs e)
    {
        if (fitting) return;
        fitting = true;
        try
        {
            int available = Math.Max(1, ClientSize.Width - Padding.Horizontal);
            foreach (Control child in Controls)
                if (child.AutoSize && child is not (UpDownBase or ComboBox or TextBox))
                    child.MaximumSize = new Size(Math.Max(1, available - child.Margin.Horizontal), 0);
            base.OnLayout(e);
        }
        finally { fitting = false; }
    }
}

/// <summary>A caption at the left and its inputs at the right, laid out here (a table in a flowing stack measures its
/// rows too tall): the caption is `captionWidth` wide at 96 DPI so that the rows of a dialog line up, the inputs
/// wrap in the rest, and the row is exactly as tall as they need.</summary>
public sealed class FieldRow : Panel
{
    readonly Label caption;
    readonly Control content;
    readonly int captionWidth;
    bool fitting;

    public FieldRow(string text, Control content, int captionWidth)
    {
        this.content = content;
        this.captionWidth = captionWidth;
        caption = new Label { Text = text, AutoSize = true, ForeColor = Theme.SectionText, Margin = Padding.Empty };
        content.AutoSize = false;
        content.Dock = DockStyle.None;
        content.Anchor = AnchorStyles.Top | AnchorStyles.Left;
        content.Margin = Padding.Empty;
        Margin = new Padding(0, 0, 0, 2);
        Controls.Add(caption);
        Controls.Add(content);
    }

    public Label Caption => caption;

    int Indent => DialogLayout.Px(this, captionWidth);

    Size Need(int width)
    {
        int w = Math.Max(1, width - Indent);
        int h = content.GetPreferredSize(new Size(w, 0)).Height;
        return new Size(width, Math.Max(h, caption.PreferredHeight + DialogLayout.Px(this, 10)));
    }

    public override Size GetPreferredSize(Size proposedSize) =>
        Need(proposedSize.Width > 1 && proposedSize.Width < int.MaxValue / 2 ? proposedSize.Width : Width);

    protected override void OnLayout(LayoutEventArgs levent)
    {
        base.OnLayout(levent);
        if (fitting) return;
        fitting = true;
        try
        {
            var need = Need(ClientSize.Width);
            content.SetBounds(Indent, 0, Math.Max(1, ClientSize.Width - Indent), need.Height);
            caption.Location = new Point(0, DialogLayout.Px(this, 6));
            if (Height != need.Height) Height = need.Height;
        }
        finally { fitting = false; }
    }
}

/// <summary>A thin progress line (drawn here: the native bar does not show in a picture made with DrawToBitmap), with a
/// running stripe while the length of the work is not known.</summary>
public sealed class ProgressLine : Control
{
    int value, maximum = 1000, phase;
    System.Windows.Forms.Timer? spin;

    public ProgressLine()
    {
        SetStyle(ControlStyles.OptimizedDoubleBuffer | ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.ResizeRedraw, true);
        BackColor = Theme.Card;
        Height = 8;
        MinimumSize = new Size(0, 8);                    // the stack keeps this height (it sizes the width only)
        Margin = new Padding(0, 10, 0, 6);
        TabStop = false;
    }

    protected override void OnDpiChangedAfterParent(EventArgs e)
    {
        base.OnDpiChangedAfterParent(e);
        MinimumSize = new Size(MinimumSize.Width, DialogLayout.Px(this, 8));
    }

    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        int h = DialogLayout.Px(this, 8);
        if (MinimumSize.Height != h) MinimumSize = new Size(MinimumSize.Width, h);
    }

    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public int Value
    {
        get => value;
        set { this.value = Math.Clamp(value, 0, maximum); Invalidate(); }
    }

    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public int Maximum
    {
        get => maximum;
        set { maximum = Math.Max(1, value); Invalidate(); }
    }

    /// <summary>Running while it is not known how long the work takes.</summary>
    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public bool Running
    {
        get => spin is { Enabled: true };
        set
        {
            if (value)
            {
                if (spin is null)
                {
                    spin = new System.Windows.Forms.Timer { Interval = 30 };
                    spin.Tick += (_, _) => { phase = (phase + 2) % 100; Invalidate(); };
                }
                spin.Start();
            }
            else spin?.Stop();
            Invalidate();
        }
    }

    protected override void OnPaint(PaintEventArgs e)
    {
        var g = e.Graphics;
        g.Clear(BackColor);
        g.SmoothingMode = SmoothingMode.AntiAlias;
        float h = Math.Max(2, Height - 1f), r = h / 2;
        using var track = new SolidBrush(Color.FromArgb(0xE3, 0xE8, 0xEF));
        using var fill = new SolidBrush(Theme.Primary);
        Bar(g, track, 0, Width - 1, h, r);
        if (Running)
        {
            float seg = Width * 0.28f, x = (Width + seg) * phase / 100f - seg;
            float a = Math.Max(0, x), b = Math.Min(Width - 1, x + seg);
            if (b > a + 1) Bar(g, fill, a, b - a, h, r);
        }
        else if (value > 0) Bar(g, fill, 0, Math.Max(h, (Width - 1) * value / (float)maximum), h, r);
    }

    static void Bar(Graphics g, Brush brush, float x, float w, float h, float r)
    {
        using var path = new GraphicsPath();
        if (w <= 2 * r) { path.AddEllipse(x, 0, Math.Max(1, w), h); }
        else
        {
            path.AddArc(x, 0, 2 * r, h, 90, 180);
            path.AddArc(x + w - 2 * r, 0, 2 * r, h, 270, 180);
            path.CloseFigure();
        }
        g.FillPath(brush, path);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) spin?.Dispose();
        base.Dispose(disposing);
    }
}

/// <summary>A native check box whose text wraps (only the preferred size is changed).</summary>
public sealed class DialogCheckBox : CheckBox
{
    public DialogCheckBox() { AutoSize = true; Margin = new Padding(0, 2, 0, 6); }

    public override Size GetPreferredSize(Size proposedSize)
    {
        int glyph = DialogLayout.Px(this, 22);
        int limit = MaximumSize.Width > 0 ? MaximumSize.Width : int.MaxValue;
        int width = proposedSize.Width > 0 && proposedSize.Width < int.MaxValue / 2 ? Math.Min(proposedSize.Width, limit) : limit;
        if (width == int.MaxValue) width = TextRenderer.MeasureText(Text, Font).Width + glyph + Padding.Horizontal + 2;
        var text = TextRenderer.MeasureText(Text, Font, new Size(Math.Max(1, width - glyph - Padding.Horizontal), int.MaxValue),
                                            TextFormatFlags.WordBreak | TextFormatFlags.TextBoxControl);
        int w = Math.Min(width, text.Width + glyph + Padding.Horizontal + 2);
        return new Size(Math.Max(glyph + 1, w), Math.Max(DialogLayout.Px(this, 20), text.Height + DialogLayout.Px(this, 4)) + Padding.Vertical);
    }
}

/// <summary>The bits every dialog is made of.</summary>
public static class DialogLayout
{
    public static readonly Font TitleFont = new(Theme.FontName, 11f * Theme.TestScale, FontStyle.Bold);
    public static readonly Font HeadFont = new(Theme.FontName, 10f * Theme.TestScale, FontStyle.Bold);
    public static readonly Font SmallFont = new(Theme.FontName, 9f * Theme.TestScale);
    public static readonly Color Bad = Color.FromArgb(0xC0, 0x39, 0x2B);
    public static readonly Color Good = Color.FromArgb(0x19, 0x69, 0x4B);
    public static readonly Color Line = Color.FromArgb(0xE0, 0xE5, 0xED);

    public static int Px(Control c, int n)
    {
        int dpi = c.FindForm() is { IsHandleCreated: true } f ? f.DeviceDpi : c.IsHandleCreated ? c.DeviceDpi : 96;
        return (int)Math.Round(n * dpi * Theme.TestScale / 96.0);
    }

    public static Label Title(string text) =>
        new() { Text = text, AutoSize = true, Font = TitleFont, ForeColor = Theme.SectionText, Margin = new Padding(0, 0, 0, 4) };

    public static Label Head(string text, int top = 8) =>
        new() { Text = text, AutoSize = true, Font = HeadFont, ForeColor = Theme.SectionText, Margin = new Padding(0, top, 0, 6) };

    public static Label Plain(string text, int left = 0, int bottom = 6) =>
        new() { Text = text, AutoSize = true, ForeColor = Theme.SectionText, Margin = new Padding(left, 0, 0, bottom) };

    public static Label Muted(string text, int left = 0, int bottom = 6) =>
        new() { Text = text, AutoSize = true, ForeColor = Theme.Muted, Margin = new Padding(left, 0, 0, bottom) };

    /// <summary>The caption at the left of a row of inputs (as wide as `width` so that the rows line up).</summary>
    public static Label RowLabel(string text, int width = 0) =>
        new()
        {
            Text = text, AutoSize = width == 0, Width = width, Height = 28, TextAlign = ContentAlignment.MiddleLeft,
            ForeColor = Theme.SectionText, Margin = new Padding(0, 0, 6, 4),
        };

    /// <summary>A word between inputs ("帧，从第"), on their middle line.</summary>
    public static Label Between(string text, bool muted = false) =>
        new()
        {
            Text = text, AutoSize = true, ForeColor = muted ? Theme.Muted : Theme.SectionText, Margin = new Padding(2, 6, 2, 0),
        };

    public static NumericUpDown Number(decimal min, decimal max, int decimals, decimal step, decimal value, int width = 70) =>
        new()
        {
            Minimum = min, Maximum = max, DecimalPlaces = decimals, Increment = step, Value = Math.Clamp(value, min, max),
            Width = width, BorderStyle = BorderStyle.FixedSingle, TextAlign = HorizontalAlignment.Right, Margin = new Padding(2, 2, 4, 4),
        };

    public static ComboBox Choice(int width, IEnumerable<string> items)
    {
        var c = new QuietComboBox { DropDownStyle = ComboBoxStyle.DropDownList, Width = width, Margin = new Padding(0, 2, 6, 4), FlatStyle = FlatStyle.System };
        foreach (string s in items) c.Items.Add(s);
        if (c.Items.Count > 0) c.SelectedIndex = 0;
        return c;
    }

    /// <summary>A button as the window makes them (native look); what it does is wrapped so that a failure is shown.</summary>
    public static Button Button(string text, Action action)
    {
        var b = new Button
        {
            Text = text, AutoSize = true, MinimumSize = new Size(80, 34), Padding = new Padding(8, 3, 8, 3), Margin = new Padding(3),
            FlatStyle = FlatStyle.System, UseVisualStyleBackColor = true,
        };
        b.Click += (_, _) => Run(b, action);
        return b;
    }

    public static Button AsyncButton(string text, Func<Task> action)
    {
        var b = Button(text, () => { });
        b.Click += (_, _) => RunAsync(b, action);
        return b;
    }

    /// <summary>The one blue button of a dialog (what it is for).</summary>
    public static PrimaryButton Primary(string text) =>
        new() { Text = text, AutoSize = true, MinimumSize = new Size(96, 34), Padding = new Padding(14, 3, 14, 3), Margin = new Padding(3) };

    /// <summary>The bar at the bottom: buttons at the left (what can be done with a result) and at the right
    /// (cancel, then the main action).</summary>
    public static Control ButtonBar(Control[] left, Control[] right)
    {
        var bar = new TableLayoutPanel
        {
            Dock = DockStyle.Bottom, AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, ColumnCount = 2, RowCount = 1,
            Padding = new Padding(12, 9, 12, 8), BackColor = Theme.Window, Margin = Padding.Empty,
        };
        bar.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        bar.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        bar.Paint += (_, e) =>
        {
            using var pen = new Pen(Line);
            e.Graphics.DrawLine(pen, 0, 0, bar.Width, 0);
        };
        var l = new FlowLayoutPanel { AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, WrapContents = true, Dock = DockStyle.Fill, Margin = Padding.Empty, BackColor = Theme.Window };
        var r = new FlowLayoutPanel { AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, WrapContents = false, Anchor = AnchorStyles.Right | AnchorStyles.Top, Margin = Padding.Empty, BackColor = Theme.Window };
        l.Controls.AddRange(left);
        r.Controls.AddRange(right);
        bar.Controls.Add(l, 0, 0);
        bar.Controls.Add(r, 1, 0);
        return bar;
    }

    /// <summary>The white scrolling body of a dialog.</summary>
    public static Panel ScrollBody(Control content, int padding = 20)
    {
        var panel = new Panel { Dock = DockStyle.Fill, AutoScroll = true, Padding = new Padding(padding), BackColor = Theme.Card };
        panel.Controls.Add(content);
        return panel;
    }

    /// <summary>A caption at the left (`captionWidth` wide, so that the rows line up) and its inputs at the right.</summary>
    public static FieldRow Field(string caption, Control content, int captionWidth) => new(caption, content, captionWidth);

    /// <summary>Inputs in a row that wraps when it gets narrow.</summary>
    public static DialogRow Inputs(params Control[] controls)
    {
        var row = new DialogRow { Margin = Padding.Empty };
        row.Controls.AddRange(controls);
        return row;
    }

    /// <summary>A line under a field, lined up with its inputs.</summary>
    public static Label FieldNote(string text, int captionWidth, Color? color = null) =>
        new() { Text = text, AutoSize = true, ForeColor = color ?? Theme.Muted, Margin = new Padding(captionWidth, 0, 0, 6), Visible = text.Length > 0 };

    /// <summary>An input that takes the room and a button after it.</summary>
    public static TableLayoutPanel InputRow(Control input, Control action, string? caption = null, int captionWidth = 0)
    {
        var row = new TableLayoutPanel
        {
            ColumnCount = caption is null ? 2 : 3, RowCount = 1, AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, Margin = new Padding(0, 0, 0, 6),
        };
        if (caption is not null)
        {
            row.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
            var label = RowLabel(caption, captionWidth);
            label.Anchor = AnchorStyles.Left;
            row.Controls.Add(label, 0, 0);
        }
        row.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 100));
        row.ColumnStyles.Add(new ColumnStyle(SizeType.AutoSize));
        input.Dock = DockStyle.Fill;
        input.Margin = new Padding(0, 3, 6, 0);
        action.Anchor = AnchorStyles.Left | AnchorStyles.Top;
        action.AutoSize = true;
        if (action is Button b) { b.MinimumSize = new Size(72, 30); b.Margin = new Padding(0); }
        row.Controls.Add(input, caption is null ? 0 : 1, 0);
        row.Controls.Add(action, caption is null ? 1 : 2, 0);
        return row;
    }

    public static void Run(Control owner, Action action)
    {
        try { action(); }
        catch (Exception e) { Fail(owner, e); }
    }

    public static async void RunAsync(Control owner, Func<Task> action)
    {
        try { await action(); }
        catch (Exception e) { Fail(owner, e); }
    }

    public static void Fail(Control owner, Exception e) =>
        DialogServices.Ask(owner.FindForm(), e.Message, "操作未完成", MessageBoxButtons.OK, MessageBoxIcon.Warning);
}

/// <summary>Requests to the engine from the dialogs: every one carries the project as it is now (its JSON, the path of
/// its file and its revision).</summary>
internal static class EngineCalls
{
    public static Task<JsonNode?> Call(IStudioHost host, string cmd, JsonObject? more = null) => CallWith(host, host.Document.Data, cmd, more);

    /// <summary>The same with another project JSON (a changed copy, e.g. another calibration to show its numbers).</summary>
    public static Task<JsonNode?> CallWith(IStudioHost host, JsonObject project, string cmd, JsonObject? more = null)
    {
        EngineClient engine = host.Engine ?? throw new EngineError("没有找到后台引擎，这一步做不了。");
        var doc = host.Document;
        var args = new JsonObject { ["project"] = project.DeepClone(), ["path"] = doc.Path, ["rev"] = doc.Revision };
        if (more is not null)
            foreach (var (k, v) in more) args[k] = v?.DeepClone();
        return engine.CallAsync(cmd, args);
    }
}

/// <summary>Values read from the engine's answers, as Python wrote them.</summary>
internal static class Reply
{
    public static string? S(JsonNode? n) => Js.Py(n) as string;

    public static double? D(JsonNode? n) => Js.Py(n) switch { double d => d, BigInteger i => (double)i, _ => null };

    public static long? L(JsonNode? n) => Js.Py(n) switch
    {
        BigInteger i when i >= long.MinValue && i <= long.MaxValue => (long)i,
        double d when Math.Abs(d) < 9e15 && d == Math.Floor(d) => (long)d,
        _ => null,
    };

    public static bool B(JsonNode? n) => Js.Py(n) is bool b ? b : Js.Truthy(n);

    public static IEnumerable<string> Strings(JsonNode? n) =>
        n is JsonArray a ? a.Select(S).OfType<string>() : S(n) is string s ? [s] : [];

    public static string Fixed(double v, int n) => Py.Fixed(v, n);
}

/// <summary>PNG pictures sent by the engine as base64 text.</summary>
internal static class PngData
{
    public static Bitmap? Decode(JsonNode? node)
    {
        string? b64 = Reply.S(node);
        if (string.IsNullOrEmpty(b64)) return null;
        try
        {
            byte[] bytes = Convert.FromBase64String(b64);
            using var ms = new MemoryStream(bytes);
            using var img = Image.FromStream(ms);
            return new Bitmap(img);
        }
        catch (Exception e) when (e is FormatException or ArgumentException or ExternalException) { return null; }
    }

    /// <summary>The pictures of an answer: {"pngs": [...]}, {"png": ...}, or the text itself.</summary>
    public static List<JsonNode?> All(JsonNode? result) => result switch
    {
        JsonObject o when o["pngs"] is JsonArray a => a.ToList(),
        JsonObject o when o.ContainsKey("png") => [o["png"]],
        JsonArray a => a.ToList(),
        JsonValue v => [v],
        _ => [],
    };

    /// <summary>Draw `img` as large as fits in `box`, in its middle (its own shape kept).</summary>
    public static void DrawFitted(Graphics g, Image img, RectangleF box)
    {
        float k = Math.Min(box.Width / img.Width, box.Height / img.Height);
        float w = img.Width * k, h = img.Height * k;
        var old = g.InterpolationMode;
        g.InterpolationMode = InterpolationMode.HighQualityBicubic;
        g.DrawImage(img, box.Left + (box.Width - w) / 2, box.Top + (box.Height - h) / 2, w, h);
        g.InterpolationMode = old;
    }
}

/// <summary>Words and keys for materials (studio/model.py material_kind_text, importer).</summary>
internal static class MaterialText
{
    public static readonly string[] StillExt = [".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".gif"];
    public static readonly string[] ImageExt = [".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp", ".gif"];
    public static readonly string[] VideoExt = [".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".wmv", ".mpg", ".mpeg", ".flv"];

    public static string Kind(string kind) => kind switch
    {
        "image" => "图片", "sequence" => "图片序列", "animation" => "动图", "video" => "视频", "stack" => "数组", "model" => "3D 模型", _ => kind,
    };

    // (a 3D model has no picture size: the engine says 1×1)
    public static string Info(MaterialRef m) => m.Kind == "model" ? Lang.T(Kind(m.Kind))
        : $"{Lang.T(Kind(m.Kind))} · " + (m.Frames > 1 ? Lang.English ? $"{m.Frames} frames · " : $"{m.Frames} 帧 · " : "") + $"{m.Width}×{m.Height}";

    /// <summary>Editor._add_material: the name of a source (a file or folder: its name; a list: the first and how many).</summary>
    public static string NameOf(JsonNode source)
    {
        if (source is JsonArray a)
        {
            var first = a.Count > 0 ? Reply.S(a[0]) ?? "" : "";
            return $"{Path.GetFileName(first)} 等 {a.Count} 张";
        }
        return Path.GetFileName((Reply.S(source) ?? "").TrimEnd('\\', '/'));
    }

    public static bool IsStill(string path) => StillExt.Contains(Path.GetExtension(path).ToLowerInvariant());

    /// <summary>The first picture file of a source C# can read itself (a picture, the first of a list or of a
    /// folder sorted the natural way, as importer._files_of); null for videos, arrays and the rest.</summary>
    public static string? FirstStill(JsonNode source)
    {
        try
        {
            if (source is JsonArray a) return a.Count > 0 && Reply.S(a[0]) is string f && IsStill(f) ? f : null;
            string? p = Reply.S(source);
            if (p is null) return null;
            if (Directory.Exists(p))
            {
                var files = Directory.EnumerateFiles(p).Where(f => ImageExt.Contains(Path.GetExtension(f).ToLowerInvariant()))
                                     .OrderBy(f => Path.GetFileName(f), NaturalOrder.Instance).ToList();
                return files.Count > 0 && IsStill(files[0]) ? files[0] : null;
            }
            return File.Exists(p) && IsStill(p) ? p : null;
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or ArgumentException) { return null; }
    }

    /// <summary>importer._natural: digits compared as numbers, the rest in lower case.</summary>
    sealed class NaturalOrder : IComparer<string>
    {
        public static readonly NaturalOrder Instance = new();
        static readonly Regex Digits = new(@"(\d+)", RegexOptions.CultureInvariant);

        public int Compare(string? x, string? y)
        {
            var a = Digits.Split(x ?? "");
            var b = Digits.Split(y ?? "");
            for (int i = 0; i < Math.Min(a.Length, b.Length); i++)
            {
                int c = i % 2 == 1
                    ? BigInteger.Parse(a[i], CultureInfo.InvariantCulture).CompareTo(BigInteger.Parse(b[i], CultureInfo.InvariantCulture))
                    : string.CompareOrdinal(a[i].ToLowerInvariant(), b[i].ToLowerInvariant());
                if (c != 0) return c;
            }
            return a.Length.CompareTo(b.Length);
        }
    }

    /// <summary>A small picture of a still picture file, made here (the shelf; videos go to the engine).</summary>
    public static Bitmap? StillThumb(string path, int longSide)
    {
        try
        {
            using var ms = new MemoryStream(File.ReadAllBytes(path));
            using var img = Image.FromStream(ms, false, false);
            double k = Math.Min(1.0, (double)longSide / Math.Max(img.Width, img.Height));
            int w = Math.Max(1, (int)Math.Round(img.Width * k)), h = Math.Max(1, (int)Math.Round(img.Height * k));
            var bmp = new Bitmap(w, h);
            using var g = Graphics.FromImage(bmp);
            g.Clear(Color.Black);                               // transparent parts are black, as frames.open_rgb makes them
            g.InterpolationMode = InterpolationMode.HighQualityBicubic;
            g.PixelOffsetMode = PixelOffsetMode.HighQuality;
            g.DrawImage(img, new Rectangle(0, 0, w, h));
            return bmp;
        }
        catch (Exception e) when (e is ArgumentException or OutOfMemoryException or ExternalException or IOException or UnauthorizedAccessException)
        {
            return null;
        }
    }
}
