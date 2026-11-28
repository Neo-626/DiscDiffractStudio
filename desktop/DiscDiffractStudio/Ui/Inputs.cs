using System.Globalization;
using System.Runtime.InteropServices;

namespace DiscDiffractStudio.Ui;

/// <summary>A number field of the property panel. A typed value counts on Enter or on leaving the field; the arrows
/// and the Up/Down keys count once the steps stop (300 ms), so that one gesture is one change and one undo step. The
/// wheel never changes it (it scrolls the panel). Enter does not beep. WrapAngle: a typed angle is brought into
/// 0..360 (-90 is 270, 450 is 90), the arrows still stop at the ends.</summary>
public class NumberBox : NumericUpDown
{
    readonly System.Windows.Forms.Timer settle = new() { Interval = 300 };
    bool quiet;

    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public bool WrapAngle { get; init; }

    /// <summary>The value was edited in the field (not raised for values the program shows).</summary>
    public event Action? Committed;

    public NumberBox(decimal min, decimal max, int decimals, decimal step)
    {
        Minimum = min;
        Maximum = max;
        DecimalPlaces = decimals;
        Increment = step;
        BorderStyle = BorderStyle.FixedSingle;
        Margin = new Padding(0, 0, 0, 5);
        TextAlign = HorizontalAlignment.Right;
        settle.Tick += (_, _) => { settle.Stop(); Raise(); };
    }

    void Raise()
    {
        if (!quiet) Committed?.Invoke();
    }

    /// <summary>A value from the project: shown without counting as an edit (and not while the field is being typed in).</summary>
    public void Show(double v)
    {
        if (ContainsFocus && UserEdit) return;
        if (double.IsNaN(v)) return;
        decimal d = (decimal)Math.Clamp(v, (double)Minimum, (double)Maximum);
        d = Math.Round(d, DecimalPlaces, MidpointRounding.ToEven);
        quiet = true;
        try
        {
            if (Value != d) Value = d;
        }
        finally { quiet = false; }
    }

    public double Number => (double)Value;

    /// <summary>Text typed into the field and Enter pressed, as the keyboard would (the window driven from code).</summary>
    internal void TypeText(string text)
    {
        // UpDownBase.Text's setter already takes a changed text as typed and validates it (as Enter does); validating
        // again here would make every typed value count twice (two undo steps)
        Text = text;
        if (UserEdit) ValidateEditText();
    }

    /// <summary>The inner edit field (where typing and the wheel go), for driving the window from code.</summary>
    internal TextBox? Edit => Controls.OfType<TextBox>().FirstOrDefault();

    public override void UpButton()
    {
        base.UpButton();
        Later();
    }

    public override void DownButton()
    {
        base.DownButton();
        Later();
    }

    void Later()
    {
        if (quiet) return;
        settle.Stop();
        settle.Start();
    }

    static bool TryRead(string text, out double v) =>
        double.TryParse(text, NumberStyles.Float, CultureInfo.CurrentCulture, out v)
        || double.TryParse(text, NumberStyles.Float, CultureInfo.InvariantCulture, out v);

    bool validating;

    protected override void ValidateEditText()
    {
        if (validating)
        {
            base.ValidateEditText();                                   // setting Text below comes back here
            return;
        }
        validating = true;
        try
        {
            bool edited = UserEdit;
            if (edited && WrapAngle && TryRead(Text, out double v) && double.IsFinite(v))
            {
                double w = Model.Py.Mod(Math.Round(v, 1, MidpointRounding.ToEven), 360.0);
                if (w >= 359.95) w = 0.0;
                Text = w.ToString("F" + DecimalPlaces.ToString(CultureInfo.InvariantCulture), CultureInfo.CurrentCulture);
                UserEdit = true;
            }
            base.ValidateEditText();
            if (edited && !quiet)
            {
                settle.Stop();
                Raise();
            }
        }
        finally { validating = false; }
    }

    protected override void OnLostFocus(EventArgs e)
    {
        base.OnLostFocus(e);
        if (settle.Enabled)
        {
            settle.Stop();
            Raise();
        }
    }

    protected override void OnKeyDown(KeyEventArgs e)
    {
        if (e.KeyCode == Keys.Enter) e.SuppressKeyPress = true;             // no beep (the value is still taken)
        base.OnKeyDown(e);
    }

    /// <summary>The wheel never changes a field (a wheel turned to scroll the panel would change whatever field the
    /// pointer happened to pass over): it is passed on, and the panel scrolls.</summary>
    protected override void OnMouseWheel(MouseEventArgs e)
    {
        if (e is HandledMouseEventArgs h) h.Handled = false;
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) settle.Dispose();
        base.Dispose(disposing);
    }
}

/// <summary>A drop-down list the wheel does not change: a wheel turned over it (Windows sends it to whatever is under
/// the pointer) scrolls the panel instead. Only while its list is open the wheel moves through the list.</summary>
public sealed class QuietComboBox : ComboBox
{
    const int WM_MOUSEWHEEL = 0x020A;

    [DllImport("user32.dll")] static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == WM_MOUSEWHEEL && !DroppedDown)
        {
            if (LayoutUi.ScrollerOf(this) is { IsHandleCreated: true } s) SendMessage(s.Handle, WM_MOUSEWHEEL, m.WParam, m.LParam);
            return;
        }
        base.WndProc(ref m);
    }
}

/// <summary>A TrackBar that leaves the wheel to the panel, says when the mouse lets go (or loses it), and when it is
/// double-clicked.</summary>
public sealed class QuietTrackBar : TrackBar
{
    const int WM_MOUSEWHEEL = 0x020A, WM_LBUTTONDOWN = 0x0201, WM_LBUTTONUP = 0x0202, WM_LBUTTONDBLCLK = 0x0203, WM_CAPTURECHANGED = 0x0215;
    long lastDown;
    Point lastAt;
    public bool Held { get; private set; }
    public event Action? Pressed;
    public event Action? Released;
    public event Action? DoubleClicked;

    [DllImport("user32.dll")] static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);

    public QuietTrackBar()
    {
        TickStyle = TickStyle.None;
        AutoSize = false;
        SmallChange = 1;
        LargeChange = 5;
    }

    protected override void WndProc(ref Message m)
    {
        switch (m.Msg)
        {
            case WM_MOUSEWHEEL:                                             // never moves the slider: the panel scrolls
                if (LayoutUi.ScrollerOf(this) is { IsHandleCreated: true } s) SendMessage(s.Handle, WM_MOUSEWHEEL, m.WParam, m.LParam);
                return;
            case WM_LBUTTONDBLCLK:
                DoubleClicked?.Invoke();
                return;
            case WM_LBUTTONDOWN:
            {
                long now = Environment.TickCount64;
                var at = new Point((short)((long)m.LParam & 0xFFFF), (short)(((long)m.LParam >> 16) & 0xFFFF));
                var dc = SystemInformation.DoubleClickSize;
                bool twice = now - lastDown <= SystemInformation.DoubleClickTime && Math.Abs(at.X - lastAt.X) <= dc.Width && Math.Abs(at.Y - lastAt.Y) <= dc.Height;
                lastDown = twice ? 0 : now;
                lastAt = at;
                if (twice)
                {
                    DoubleClicked?.Invoke();
                    return;
                }
                Held = true;
                Pressed?.Invoke();
                break;
            }
            case WM_LBUTTONUP:
                base.WndProc(ref m);
                if (Held) { Held = false; Released?.Invoke(); }
                return;
            case WM_CAPTURECHANGED:
                base.WndProc(ref m);
                if (Held) { Held = false; Released?.Invoke(); }
                return;
        }
        base.WndProc(ref m);
    }
}

/// <summary>An adjustment slider: a caption and a number field in one row, a slider under them. Dragging the slider
/// says the value at every step (Live: shown on the disc at once) and once more when let go (Commit: written into the
/// project); a typed value, the keys and a double-click (back to 0) commit at once.</summary>
public sealed class AdjustmentSlider : UserControl
{
    readonly Label caption = new() { AutoSize = true, ForeColor = Theme.Text, Margin = Padding.Empty };
    readonly NumberBox box;
    readonly QuietTrackBar track = new();
    readonly System.Windows.Forms.Timer keys = new() { Interval = 300 };
    readonly double step;
    bool syncing;

    public string Key { get; }
    public double Value { get; private set; }
    public event Action<AdjustmentSlider, double>? Live;
    public event Action<AdjustmentSlider, double>? Commit;

    public AdjustmentSlider(string key, string text, double min, double max, double step, int decimals)
    {
        Key = key;
        this.step = step;
        BackColor = Theme.Card;
        AutoSize = true;
        Margin = new Padding(0, 2, 0, 4);
        caption.Text = text;
        box = new NumberBox((decimal)min, (decimal)max, decimals, (decimal)step) { Margin = Padding.Empty };
        track.Minimum = (int)Math.Round(min / step);
        track.Maximum = (int)Math.Round(max / step);
        track.LargeChange = Math.Max(1, (track.Maximum - track.Minimum) / 20);
        Controls.Add(caption);
        Controls.Add(box);
        Controls.Add(track);
        track.Scroll += (_, _) =>
        {
            if (syncing) return;
            Value = track.Value * step;
            Show(box);
            Live?.Invoke(this, Value);
            if (!track.Held) { keys.Stop(); keys.Start(); }           // keys on the slider: once they stop
        };
        track.Released += () => { keys.Stop(); Commit?.Invoke(this, Value); };
        track.DoubleClicked += Reset;
        keys.Tick += (_, _) => { keys.Stop(); Commit?.Invoke(this, Value); };
        box.Committed += () =>
        {
            Value = Math.Round(box.Number / step) * step;
            ShowTrack();
            Commit?.Invoke(this, Value);
        };
        caption.DoubleClick += (_, _) => Reset();
    }

    public QuietTrackBar Track => track;
    public NumberBox Box => box;
    public bool Dragging => track.Held;

    void Reset()
    {
        keys.Stop();
        SetValue(0);
        Live?.Invoke(this, 0);
        Commit?.Invoke(this, 0);
    }

    void Show(NumberBox b) => b.Show(Value);

    void ShowTrack()
    {
        syncing = true;
        try { track.Value = Math.Clamp((int)Math.Round(Value / step), track.Minimum, track.Maximum); }
        finally { syncing = false; }
    }

    /// <summary>A value from the project (not while the slider is being dragged).</summary>
    public void SetValue(double v)
    {
        if (track.Held) return;
        Value = v;
        box.Show(v);
        ShowTrack();
    }

    protected override void OnLayout(LayoutEventArgs e)
    {
        base.OnLayout(e);
        int w = ClientSize.Width;
        int boxW = Math.Min(Math.Max(LayoutUi.Px(this, 76), TextRenderer.MeasureText("−1000", box.Font).Width + LayoutUi.Px(this, 28)), Math.Max(10, w / 2));
        int boxH = box.PreferredHeight;
        bool stacked = caption.PreferredWidth + LayoutUi.Px(this, 8) > w - boxW;
        int y = 0;
        if (stacked)
        {
            caption.Location = new Point(0, 0);
            y = caption.PreferredHeight + LayoutUi.Px(this, 3);
            box.SetBounds(w - boxW, y, boxW, boxH);
            y += boxH;
        }
        else
        {
            box.SetBounds(w - boxW, 0, boxW, boxH);
            caption.Location = new Point(0, Math.Max(0, (boxH - caption.PreferredHeight) / 2));
            y = boxH;
        }
        int trackH = Math.Max(boxH, LayoutUi.Px(this, 30));
        track.SetBounds(0, y + LayoutUi.Px(this, 3), w, trackH);
    }

    public override Size GetPreferredSize(Size proposedSize)
    {
        int w = proposedSize.Width > 0 && proposedSize.Width < 100000 ? proposedSize.Width : LayoutUi.Px(this, 300);
        int boxH = box.PreferredHeight;
        int boxW = Math.Max(LayoutUi.Px(this, 76), TextRenderer.MeasureText("−1000", box.Font).Width + LayoutUi.Px(this, 28));
        bool stacked = caption.PreferredWidth + LayoutUi.Px(this, 8) > w - Math.Min(boxW, w / 2);
        int h = (stacked ? caption.PreferredHeight + LayoutUi.Px(this, 3) : 0) + boxH + LayoutUi.Px(this, 3) + Math.Max(boxH, LayoutUi.Px(this, 30));
        return new Size(w, h);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing) keys.Dispose();
        base.Dispose(disposing);
    }
}
