using System.Drawing.Drawing2D;

namespace DiscDiffractStudio.Ui;

/// <summary>The diffraction preview: what the two eyes see of the selected object in the
/// viewing model, left | right, worked out by the engine; a coarse picture first (marked 粗), then the fine one.
/// Two sliders turn the disc left-right and tilt it.</summary>
public sealed class PreviewPanel : UserControl
{
    readonly Label title = new() { Text = "衍射预览", Font = Theme.Bold, AutoSize = true, ForeColor = Theme.SectionText };
    readonly Label state = new() { AutoSize = true, ForeColor = Theme.Muted };
    readonly Label note = new() { Text = "左眼 | 右眼", AutoSize = true, ForeColor = Theme.Muted };
    readonly Picture picture = new();
    readonly Label turnLabel = new() { Text = "左右转", AutoSize = true, ForeColor = Theme.Text };
    readonly Label tiltLabel = new() { Text = "俯仰", AutoSize = true, ForeColor = Theme.Text };
    readonly QuietTrackBar turn = new() { Minimum = -150, Maximum = 150, SmallChange = 5, LargeChange = 25 };
    readonly QuietTrackBar tilt = new() { Minimum = -150, Maximum = 150, SmallChange = 5, LargeChange = 25 };
    readonly Label angles = new() { AutoSize = true, ForeColor = Theme.Muted };
    // 转盘: the disc turned in its own plane (its face kept toward the viewer, as a steering wheel is turned), for the
    // parts of a picture written for that, by as much as each part needs, either way round. Shown only for such a
    // picture; right: clockwise.
    readonly Label spinLabel = new() { Text = "转盘", AutoSize = true, ForeColor = Theme.Text, Visible = false };
    readonly QuietTrackBar spin = new() { Minimum = -90, Maximum = 90, SmallChange = 1, LargeChange = 5, Visible = false };
    readonly Button reset;

    /// <summary>The pose changed (a slider moved, the disc spun, or back to the design pose).</summary>
    public event Action? PoseChanged;

    public PreviewPanel()
    {
        BackColor = Theme.Card;
        Padding = new Padding(10, 8, 10, 8);
        reset = LayoutUi.Button("回到设计姿势", () => { SetPose(0, 0); spin.Value = Math.Clamp(0, spin.Minimum, spin.Maximum); PoseChanged?.Invoke(); });
        reset.Margin = Padding.Empty;
        Controls.AddRange([title, state, note, picture, turnLabel, turn, tiltLabel, tilt, spinLabel, spin, angles, reset]);
        turn.Scroll += (_, _) => Moved();
        tilt.Scroll += (_, _) => Moved();
        spin.Scroll += (_, _) => Moved();
        ShowAngles();
        Blank();
    }

    public double Turn => turn.Value / 10.0;
    public double Tilt => tilt.Value / 10.0;
    /// <summary>How far the disc is turned in its own plane, degrees (clockwise positive; only offered for a picture that
    /// has a part written for it, else 0).</summary>
    public double Spin => spin.Visible ? spin.Value : 0.0;
    internal QuietTrackBar SpinBar => spin;

    /// <summary>Offer 转盘 over these turns (degrees; counter-clockwise least ≤ 0 ≤ clockwise most), or not (both 0: the
    /// selected picture has no part written for a turned disc).</summary>
    public void OfferSpin(double least, double most)
    {
        bool on = least < 0 || most > 0;
        int lo = on ? (int)Math.Floor(Math.Min(least, 0)) : 0, hi = on ? (int)Math.Ceiling(Math.Max(most, 0)) : 0;
        if (spin.Visible == on && spin.Minimum == lo && spin.Maximum == hi) return;
        if (!on) spin.Value = Math.Clamp(0, spin.Minimum, spin.Maximum);
        else
        {
            int now = spin.Value;
            spin.Minimum = Math.Min(lo, now);                  // (the order keeps Minimum <= Value <= Maximum throughout)
            spin.Maximum = Math.Max(hi, now);
            spin.Value = Math.Clamp(now, lo, hi);
            spin.Minimum = lo;
            spin.Maximum = hi;
            spin.SmallChange = 1;
            spin.LargeChange = 5;
            spin.TickFrequency = 15;
        }
        spin.Visible = spinLabel.Visible = on;
        ShowAngles();
        PerformLayout();
    }
    public bool Coarse => picture.Coarse;
    public bool HasImage => picture.Image is not null;
    public string StateText => state.Text;
    public string BlankText => picture.Message;

    public void SetPose(double turnDeg, double tiltDeg)
    {
        turn.Value = Math.Clamp((int)Math.Round(turnDeg * 10), turn.Minimum, turn.Maximum);
        tilt.Value = Math.Clamp((int)Math.Round(tiltDeg * 10), tilt.Minimum, tilt.Maximum);
        ShowAngles();
    }

    void Moved()
    {
        ShowAngles();
        PoseChanged?.Invoke();
    }

    void ShowAngles() => angles.Text = $"左右转 {Turn:+0.0;-0.0;+0.0}°，俯仰 {Tilt:+0.0;-0.0;+0.0}°"
        + (spin.Visible ? (Spin == 0 ? "，转盘 0°" : $"，转盘往{(Spin > 0 ? "右" : "左")} {Math.Abs(Spin):0}°") : "");

    /// <summary>No picture: a line of text instead (nothing selected, an error, …).</summary>
    public void Blank(string text = "选中一个对象，这里显示两只眼睛看到的样子。")
    {
        picture.Set(null, false, text);
        state.Text = "";
        shownLeft?.Dispose();
        shownRight?.Dispose();
        shownLeft = shownRight = null;
    }

    /// <summary>画面转 90°: what is shown turns with the picture at once (clockwise quarter turns); the exact pictures
    /// take its place when the engine has taken the frames again.</summary>
    public void TurnShown(int quarters)
    {
        if (shownLeft is null || shownRight is null) return;
        var how = (((quarters % 4) + 4) % 4) switch
        {
            1 => RotateFlipType.Rotate90FlipNone, 2 => RotateFlipType.Rotate180FlipNone, 3 => RotateFlipType.Rotate270FlipNone, _ => RotateFlipType.RotateNoneFlipNone,
        };
        if (how == RotateFlipType.RotateNoneFlipNone) return;
        shownLeft.RotateFlip(how);
        shownRight.RotateFlip(how);
        ShowImages(shownLeft, shownRight, coarse: false);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            shownLeft?.Dispose();
            shownRight?.Dispose();
        }
        base.Dispose(disposing);
    }

    /// <summary>The engine is taking long over what the preview is drawn from (new frames, another effect): said
    /// quietly; the picture shown stays. Changes of the adjustments, the brightness and the pose never wait.</summary>
    public void Waiting(bool on)
    {
        string text = on ? "更新中…" : "";
        if (state.Text == text) return;
        state.Text = text;
        PerformLayout();
    }

    Bitmap? shownLeft, shownRight;

    /// <summary>The two eyes' pictures (the panel takes ownership of them).</summary>
    public void ShowImages(Bitmap left, Bitmap right, bool coarse)
    {
        int gap = 6;
        var both = new Bitmap(left.Width + gap + right.Width, Math.Max(left.Height, right.Height));
        using (var g = Graphics.FromImage(both))
        {
            g.Clear(Color.FromArgb(29, 29, 29));
            g.DrawImageUnscaled(left, 0, 0);
            g.DrawImageUnscaled(right, left.Width + gap, 0);
        }
        if (!ReferenceEquals(left, shownLeft)) shownLeft?.Dispose();
        if (!ReferenceEquals(right, shownRight)) shownRight?.Dispose();
        (shownLeft, shownRight) = (left, right);
        picture.Set(both, coarse, "");
        if (state.Text.Length > 0)
        {
            state.Text = "";
            PerformLayout();
        }
    }

    /// <summary>The least height that shows every control (the pictures 60 px tall at 96 DPI): the window never makes
    /// the preview shorter than this.</summary>
    public int LeastHeight
    {
        get
        {
            if (reset is null) return 0;
            int gap = LayoutUi.Px(this, 4);
            return Height - DisplayRectangle.Height + title.PreferredHeight + note.PreferredHeight + 4 * gap + LayoutUi.Px(this, 60)
                   + LayoutUi.Px(this, 28) + reset.PreferredSize.Height + LayoutUi.Px(this, 2)
                   + (spin.Visible ? LayoutUi.Px(this, 28) + gap : 0);
        }
    }

    protected override void OnLayout(LayoutEventArgs e)
    {
        base.OnLayout(e);
        if (reset is null) return;                                    // the constructor is still making the controls
        var r = DisplayRectangle;
        int x = r.Left, y = r.Top, w = r.Width;
        int gap = LayoutUi.Px(this, 4);
        title.Location = new Point(x, y);
        state.Location = new Point(r.Right - state.PreferredWidth, y + 1);
        y += title.PreferredHeight + gap;
        var wrap = new Size(Math.Max(1, w), 0);                       // a long note (English) goes on to a second line
        if (note.MaximumSize != wrap) note.MaximumSize = wrap;
        note.Location = new Point(x, y);
        y += note.PreferredHeight + gap;
        int trackH = LayoutUi.Px(this, 28);
        int spinH = spin.Visible ? trackH + gap : 0;                    // its own row under the sliders
        int bottom = r.Bottom - reset.PreferredSize.Height - angles.PreferredHeight - trackH - 2 * gap - spinH;
        int picH = Math.Max(LayoutUi.Px(this, 60), bottom - y);
        picture.SetBounds(x, y, w, picH);
        y += picH + gap;
        int lw = Math.Max(turnLabel.PreferredWidth, tiltLabel.PreferredWidth) + LayoutUi.Px(this, 4);
        int half = (w - LayoutUi.Px(this, 8)) / 2;
        turnLabel.Location = new Point(x, y + (trackH - turnLabel.PreferredHeight) / 2);
        turn.SetBounds(x + lw, y, Math.Max(20, half - lw), trackH);
        tiltLabel.Location = new Point(x + half + LayoutUi.Px(this, 8), y + (trackH - tiltLabel.PreferredHeight) / 2);
        tilt.SetBounds(x + half + LayoutUi.Px(this, 8) + lw, y, Math.Max(20, half - lw), trackH);
        y += trackH;
        if (spin.Visible)
        {
            int sw = Math.Max(lw, spinLabel.PreferredWidth + LayoutUi.Px(this, 4));
            spinLabel.Location = new Point(x, y + gap + (trackH - spinLabel.PreferredHeight) / 2);
            spin.SetBounds(x + sw, y + gap, Math.Max(20, w - sw), trackH);
            y += spinH;
        }
        angles.Location = new Point(x, y + (reset.PreferredSize.Height - angles.PreferredHeight) / 2 + gap);
        reset.SetBounds(r.Right - reset.PreferredSize.Width, y + gap, reset.PreferredSize.Width, reset.PreferredSize.Height);
    }

    /// <summary>The pictures, scaled to fit, on the dark preview background; "粗" on a coarse one.</summary>
    sealed class Picture : Control
    {
        public Bitmap? Image { get; private set; }
        public bool Coarse { get; private set; }
        public string Message { get; private set; } = "";

        public Picture()
        {
            SetStyle(ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.OptimizedDoubleBuffer | ControlStyles.ResizeRedraw, true);
            BackColor = Theme.PreviewBack;
        }

        public void Set(Bitmap? image, bool coarse, string message)
        {
            Image?.Dispose();
            Image = image;
            Coarse = coarse;
            Message = message;
            Invalidate();
        }

        protected override void OnPaint(PaintEventArgs e)
        {
            var g = e.Graphics;
            g.Clear(BackColor);
            if (Image is null)
            {
                TextRenderer.DrawText(g, Lang.T(Message), Font, ClientRectangle, Color.FromArgb(0x9A, 0xA3, 0xB1),
                                      TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter | TextFormatFlags.WordBreak);
                return;
            }
            double s = Math.Min((double)Width / Image.Width, (double)Height / Image.Height);
            int w = (int)(Image.Width * s), h = (int)(Image.Height * s);
            g.InterpolationMode = s >= 1 ? InterpolationMode.NearestNeighbor : InterpolationMode.HighQualityBilinear;
            g.PixelOffsetMode = PixelOffsetMode.Half;
            g.DrawImage(Image, new Rectangle((Width - w) / 2, (Height - h) / 2, w, h));
            if (Coarse)
            {
                using var f = new Font(Font.FontFamily, Font.Size, FontStyle.Bold);
                var size = TextRenderer.MeasureText("粗", f);
                var box = new Rectangle(Width - size.Width - 10, 6, size.Width + 6, size.Height + 2);
                using var back = new SolidBrush(Color.FromArgb(200, 232, 113, 10));
                g.FillRectangle(back, box);
                TextRenderer.DrawText(g, Lang.T("粗"), f, box, Color.White, TextFormatFlags.HorizontalCenter | TextFormatFlags.VerticalCenter);
            }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) Image?.Dispose();
            base.Dispose(disposing);
        }
    }
}
