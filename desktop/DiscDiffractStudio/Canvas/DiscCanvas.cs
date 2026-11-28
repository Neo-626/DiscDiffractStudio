using System.Drawing.Drawing2D;
using System.Drawing.Imaging;
using System.Drawing.Text;
using DiscDiffractStudio.Model;
using DiscDiffractStudio.Ui;

namespace DiscDiffractStudio.Canvas;

/// <summary>The disc: where the pictures sit, moved, scaled, turned and cropped with the mouse,
/// drawn as mm on the disc times Unit pixels, double buffered. While the
/// mouse is down only the picture being changed and the selection are drawn again (the rest is a kept layer), and
/// nothing is written to the project; on release the form hands the new place to the engine.
/// Coordinates: mm, hub at 0, y up; on the screen y goes down.</summary>
public sealed class DiscCanvas : Control
{
    // sizes on the screen, in pixels at 96 DPI (Dpi makes them right for the screen the window is on)
    const float HandleHalf = 4;            // half size of a corner handle (8 px squares)
    const float CornerHit = 8;             // a press this near a corner takes hold of it
    const float ArrowHit = 10;
    const float TurnButton = 10;           // radius of the 画面转 90° button
    const float CropHit = 9;

    float Dpi => fixedSize is null && IsHandleCreated ? Theme.Dpi(this) / 96f : 1f;

    public HoloDocument? Document { get; private set; }
    public Pictures Pictures { get; }
    public (double Inner, double Outer) Ring { get; private set; } = (24.0, 57.5);
    public int? Selected { get; private set; }

    /// <summary>The worst issue of an object ("error" draws its outline red).</summary>
    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public Func<int, string?>? LevelOf { get; set; }

    /// <summary>Whether the picture of an object can be turned (it was put on the disc from a material).</summary>
    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public Func<int, bool>? CanTurn { get; set; }
    /// <summary>Why the picture of object k cannot be turned (said on the turn button's hover).</summary>
    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public Func<int, string>? TurnWhyNot { get; set; }

    /// <summary>An object drawn afresh at every paint instead of from the kept layer (its adjustments are being
    /// tried with a slider); -1: all of them (the project's adjustments).</summary>
    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public int? LiveIndex { get; set; }

    double zoom = 1.0;
    PointF pan;
    Size? fixedSize;                       // off-screen drawing at a fixed size

    enum Mode { Move, Corner, Arrow, Pan, Crop }
    sealed class DragState
    {
        public Mode Mode;
        public MouseButtons Button;
        public int Index;
        public double SX, SY;
        public Frame? F0;
        public int Corner;
        public bool Moved;
        public Point StartPx;
        public PointF Pan0;
        public string CropWhat = "";
        public (double X, double Y) CropStart;
        public double[] CropBox0 = [];
    }

    DragState? drag;
    (int Index, Frame Frame)? ghost;
    // places handed to the engine, shown until it has answered all of them (the newest; how many are out)
    readonly Dictionary<int, (Frame Frame, int Out)> pending = [];

    public event Action<int?>? SelectionChanged;
    /// <summary>A drag ended with a new frame for an object ("move", "corner", "arrow").</summary>
    public event Action<int, Frame, string>? FrameCommitted;
    public event Action<int, Frame, string>? Dragging;
    public event Action<double, double>? CursorMoved;
    public event Action? ViewChanged;
    /// <summary>The 画面转 90° button next to the arrow was pressed.</summary>
    public event Action<int>? TurnRequested;
    /// <summary>A right click (no drag): the object under it (or null), where on the screen, where on the disc (mm).</summary>
    public event Action<int?, Point, double, double>? ContextRequested;
    /// <summary>A double click on an object (crop mode is started by the form).</summary>
    public event Action<int>? DoubleClicked;
    /// <summary>Crop mode ended: true to keep the new crop, false to drop it.</summary>
    public event Action<bool>? CropEnded;
    /// <summary>The crop frame changed while dragging (for the status bar).</summary>
    public event Action<Frame>? CropDragging;
    /// <summary>A drag ended without its own mouse-up (the mouse was taken away, another button was pressed).</summary>
    public event Action? DragCancelled;
    /// <summary>A line for the status bar about what is under the mouse (the 画面转 90° button).</summary>
    public event Action<string?>? Hint;
    /// <summary>Something dropped onto the disc (files from Explorer, or a material from the shelf), with the screen point.</summary>
    public event Action<IDataObject, Point>? Dropped;

    public DiscCanvas(Pictures pictures)
    {
        Pictures = pictures;
        SetStyle(ControlStyles.AllPaintingInWmPaint | ControlStyles.UserPaint | ControlStyles.OptimizedDoubleBuffer
                 | ControlStyles.ResizeRedraw | ControlStyles.Selectable | ControlStyles.StandardDoubleClick, true);
        BackColor = Theme.CanvasBack;
        TabStop = true;
        AllowDrop = true;
        Pictures.Loaded += Invalidate;
    }

    // ---- what is shown -----------------------------------------------------------------------------------
    public void SetDocument(HoloDocument? doc)
    {
        Document = doc;
        pending.Clear();
        ghost = null;
        drag = null;
        crop = null;
        Selected = null;
        LiveIndex = null;
        Invalidate();
    }

    /// <summary>The project changed: draw it again (keepPending: places still out with the engine stay shown). A drag,
    /// a ghost or a crop of an object that is no longer there is dropped.</summary>
    public void Reload(bool keepPending = false)
    {
        if (!keepPending) pending.Clear();
        int n = Document?.Count ?? 0;
        foreach (var k in pending.Keys.Where(k => k >= n).ToList()) pending.Remove(k);
        if (drag is { Mode: not Mode.Pan } d && d.Index >= n) { drag = null; ghost = null; }
        if (ghost is { } g && g.Index >= n) ghost = null;
        if (crop is { } c && c.Index >= n) crop = null;
        if (Selected is int s && s >= n) Selected = null;
        if (LiveIndex is int l && l >= n) LiveIndex = null;
        Invalidate();
    }

    /// <summary>Esc: a drag in progress is dropped, the picture stays where it was.</summary>
    public bool CancelDrag()
    {
        if (drag is null) return false;
        bool cropDrag = drag.Mode == Mode.Crop;
        if (cropDrag && crop is { } c) crop = c with { Box = drag.CropBox0 };
        drag = null;
        ghost = null;
        if (Capture) Capture = false;
        Invalidate();
        return true;
    }

    public bool IsDragging => drag is not null;

    public void SetRing(double inner, double outer)
    {
        Ring = (inner, outer);
        Invalidate();
    }

    public void Select(int? index)
    {
        if (index is int k && (Document is null || k < 0 || k >= Document.Count)) index = null;
        if (Selected == index) return;
        Selected = index;
        Invalidate();
    }

    /// <summary>The engine has answered for object `index` (or failed): once every place handed to it is answered,
    /// the object is shown where the project has it.</summary>
    public void EndPending(int index)
    {
        if (pending.TryGetValue(index, out var p))
        {
            if (p.Out <= 1) pending.Remove(index);
            else pending[index] = (p.Frame, p.Out - 1);
        }
        Invalidate();
    }

    void AddPending(int index, Frame f)
    {
        int n = pending.TryGetValue(index, out var p) ? p.Out : 0;
        pending[index] = (f, n + 1);
    }

    public bool Busy => drag is { Moved: true } || pending.Count > 0;

    public Frame? FrameOf(int k)
    {
        if (Document is null || k < 0 || k >= Document.Count) return null;
        if (ghost is { } g && g.Index == k) return g.Frame;
        if (pending.TryGetValue(k, out var p)) return p.Frame;
        return Document.Frame(k);
    }

    // ---- the view (Unit px per mm, Origin = the middle + pan) ---------------------------------------------
    Size ViewSize => fixedSize ?? ClientSize;
    public double Zoom => zoom;
    public double Unit => Math.Max(1, Math.Min(ViewSize.Width, ViewSize.Height) - 70) / 120.0 * zoom;
    PointF Origin => new(ViewSize.Width / 2f + pan.X, ViewSize.Height / 2f + pan.Y);

    public PointF ToScreen(double x, double y)
    {
        var o = Origin;
        double u = Unit;
        return new PointF((float)(o.X + x * u), (float)(o.Y - y * u));
    }

    public (double X, double Y) ToWorld(double px, double py)
    {
        var o = Origin;
        return ((px - o.X) / Unit, (o.Y - py) / Unit);
    }

    public void FitDisc()
    {
        zoom = 1.0;
        pan = PointF.Empty;
        Invalidate();
        ViewChanged?.Invoke();
    }

    public void ZoomAt(double factor, PointF at)
    {
        var (x, y) = ToWorld(at.X, at.Y);
        zoom = Math.Clamp(zoom * factor, 0.5, 20.0);
        double u = Unit;
        pan = new PointF((float)(at.X - ViewSize.Width / 2.0 - x * u), (float)(at.Y - ViewSize.Height / 2.0 + y * u));
        Invalidate();
        ViewChanged?.Invoke();
    }

    public void ZoomCentre(double factor) => ZoomAt(factor, new PointF(ViewSize.Width / 2f, ViewSize.Height / 2f));

    /// <summary>Draw off the screen at this size.</summary>
    public void UseFixedSize(Size size)
    {
        fixedSize = size;
        Size = size;
    }

    // ---- hits ----------------------------------------------------------------------------------------------
    /// <summary>The topmost object under the point (mm): later in the list is drawn on top.</summary>
    public int? ObjectAt(double x, double y)
    {
        if (Document is null) return null;
        for (int k = Document.Count - 1; k >= 0; k--)
            if (FrameOf(k) is { } f && f.Contains(x, y)) return k;
        return null;
    }

    public double ArrowExtra => Math.Max(6.0, 26.0 * Dpi / Unit);       // the arrow's tip past the frame's edge (mm): 6, or 26 px if more

    int? CornerAt(Frame f, Point e)
    {
        var cs = f.Corners();
        for (int n = 0; n < 4; n++)
        {
            var p = ToScreen(cs[n].X, cs[n].Y);
            if (Math.Abs(p.X - e.X) <= CornerHit * Dpi && Math.Abs(p.Y - e.Y) <= CornerHit * Dpi) return n;
        }
        return null;
    }

    bool OnArrow(Frame f, Point e)
    {
        var t = f.ArrowTip(ArrowExtra);
        var p = ToScreen(t.X, t.Y);
        return Geo.Hypot(p.X - e.X, p.Y - e.Y) <= ArrowHit * Dpi;
    }

    /// <summary>Where the 画面转 90° button sits: beside the arrow's handle, to its right as seen along the arrow.</summary>
    public PointF TurnButtonAt(Frame f)
    {
        var t = f.ArrowTip(ArrowExtra);
        var p = ToScreen(t.X, t.Y);
        double a = Geo.Radians(f.Arrow);
        // screen direction of the arrow (y down), and the perpendicular to its right
        double dx = Math.Cos(a), dy = -Math.Sin(a);
        float off = 26 * Dpi;
        return new PointF((float)(p.X - dy * off), (float)(p.Y + dx * off));
    }

    bool OnTurnButton(Frame f, Point e)
    {
        var b = TurnButtonAt(f);
        return Geo.Hypot(b.X - e.X, b.Y - e.Y) <= TurnButton * Dpi + 2;
    }

    bool TurnAllowed(int k) => CanTurn?.Invoke(k) ?? true;

    // ---- the mouse ----------------------------------------------------------------------------------------
    protected override void OnMouseDown(MouseEventArgs e)
    {
        base.OnMouseDown(e);
        Focus();
        if (drag is not null)
        {
            // another button while one is held: the drag is dropped, as Esc would (nothing half-done is kept)
            if (e.Button != drag.Button && CancelDrag()) DragCancelled?.Invoke();
            return;
        }
        if (e.Clicks >= 2 && e.Button == MouseButtons.Left)
        {
            DoubleClickAt(e.Location);
            return;
        }
        Press(e.Location, e.Button, ModifierKeys);
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        base.OnMouseMove(e);
        if (drag is { } d && d.Button != MouseButtons.None && (e.Button & d.Button) == 0)
        {
            // the button was let go where this control did not hear it: the drag ends as Esc would end it
            if (CancelDrag()) DragCancelled?.Invoke();
            return;
        }
        MoveTo(e.Location, ModifierKeys);
    }

    protected override void OnMouseUp(MouseEventArgs e)
    {
        base.OnMouseUp(e);
        if (drag is { } d && e.Button != d.Button) return;            // only the button that started it ends it
        Release(e.Location);
    }

    protected override void OnMouseCaptureChanged(EventArgs e)
    {
        base.OnMouseCaptureChanged(e);
        // the mouse was taken away (Alt+Tab, the Windows key, a dialog): no mouse-up will come
        if (!Capture && drag is not null && CancelDrag()) DragCancelled?.Invoke();
    }

    protected override void OnMouseWheel(MouseEventArgs e)
    {
        base.OnMouseWheel(e);
        double notches = e.Delta / 120.0;
        if (notches != 0) ZoomAt(Math.Pow(1.15, notches), e.Location);
    }

    protected override void OnMouseLeave(EventArgs e)
    {
        base.OnMouseLeave(e);
        Cursor = Cursors.Default;
        Hint?.Invoke(null);
    }

    /// <summary>A button pressed at `p` (these three can also be called without a mouse, as the mouse would).</summary>
    public void Press(Point p, MouseButtons button, Keys modifiers = Keys.None)
    {
        if (Document is null) return;
        if (button is MouseButtons.Middle or MouseButtons.Right)
        {
            drag = new DragState { Mode = Mode.Pan, Button = button, StartPx = p, Pan0 = pan };
            return;
        }
        if (button != MouseButtons.Left) return;
        var (x, y) = ToWorld(p.X, p.Y);
        if (crop is not null)
        {
            CropPress(p, x, y);
            return;
        }
        var f = Selected is int sel ? FrameOf(sel) : null;
        if (f is not null && OnTurnButton(f, p))
        {
            if (TurnAllowed(Selected!.Value)) TurnRequested?.Invoke(Selected.Value);
            return;
        }
        if (f is not null && OnArrow(f, p))
        {
            drag = new DragState { Mode = Mode.Arrow, Button = button, Index = Selected!.Value, SX = x, SY = y, F0 = f };
            return;
        }
        if (f is not null && CornerAt(f, p) is int corner)
        {
            drag = new DragState { Mode = Mode.Corner, Button = button, Index = Selected!.Value, Corner = corner, SX = x, SY = y, F0 = f };
            return;
        }
        var k = ObjectAt(x, y);
        if (k is null)
        {
            if (Selected is not null) { Selected = null; SelectionChanged?.Invoke(null); Invalidate(); }
            drag = new DragState { Mode = Mode.Pan, Button = button, StartPx = p, Pan0 = pan };    // dragging the empty disc pans it
            return;
        }
        if (k != Selected) { Selected = k; SelectionChanged?.Invoke(k); Invalidate(); }
        drag = new DragState { Mode = Mode.Move, Button = button, Index = k.Value, SX = x, SY = y, F0 = FrameOf(k.Value) };
    }

    public void MoveTo(Point p, Keys modifiers)
    {
        var (x, y) = ToWorld(p.X, p.Y);
        CursorMoved?.Invoke(x, y);
        var d = drag;
        if (d is null)
        {
            Hover(p);
            return;
        }
        if (d.Mode == Mode.Pan)
        {
            if (Math.Abs(p.X - d.StartPx.X) + Math.Abs(p.Y - d.StartPx.Y) > 2) d.Moved = true;
            pan = new PointF(d.Pan0.X + p.X - d.StartPx.X, d.Pan0.Y + p.Y - d.StartPx.Y);
            Invalidate();
            return;
        }
        if (d.Mode == Mode.Crop)
        {
            CropDrag(x, y, (modifiers & Keys.Shift) != 0);
            return;
        }
        if (Document is null || d.Index >= Document.Count) { CancelDrag(); return; }
        if (Geo.Hypot(x - d.SX, y - d.SY) * Unit > 3) d.Moved = true;
        if (!d.Moved || d.F0 is null) return;
        bool alt = (modifiers & Keys.Alt) != 0, shift = (modifiers & Keys.Shift) != 0;
        Frame f = d.Mode switch
        {
            Mode.Move => Geo.Move(d.F0, x - d.SX, y - d.SY, alt),
            Mode.Arrow => Geo.Aim(d.F0, x, y, alt),
            _ => Geo.Corner(d.F0, d.Corner, x, y, shift),
        };
        if (d.Mode == Mode.Move)
        {
            // the effect stays possible: a picture that needs turning (or tilting) lies down as it crosses a diagonal
            var info = Document.Info(d.Index);
            f = Geo.KeepEffect(info.Preset, info.Name, d.F0, f).Frame;
        }
        ghost = (d.Index, f);
        Dragging?.Invoke(d.Index, f, d.Mode.ToString().ToLowerInvariant());
        Invalidate();
    }

    public void Release(Point? at = null)
    {
        var d = drag;
        drag = null;
        if (d is null) return;
        if (d.Mode == Mode.Pan)
        {
            if (d.Moved) ViewChanged?.Invoke();
            else if (d.Button == MouseButtons.Right && at is Point p)
            {
                var (x, y) = ToWorld(p.X, p.Y);
                var k = crop is null ? ObjectAt(x, y) : null;
                if (k is int sel && sel != Selected) { Selected = sel; SelectionChanged?.Invoke(sel); }
                ContextRequested?.Invoke(k, IsHandleCreated ? PointToScreen(p) : p, x, y);
            }
            ghost = null;
            Invalidate();
            return;
        }
        if (d.Mode == Mode.Crop)
        {
            Invalidate();
            return;
        }
        var g = ghost;
        ghost = null;
        if (d.Moved && g is { } gh && gh.Index == d.Index && Document is not null && gh.Index < Document.Count)
        {
            AddPending(d.Index, gh.Frame);
            FrameCommitted?.Invoke(d.Index, gh.Frame, d.Mode.ToString().ToLowerInvariant());
        }
        Invalidate();
    }

    void DoubleClickAt(Point p)
    {
        if (Document is null) return;
        if (crop is not null)
        {
            CropEnded?.Invoke(true);
            return;
        }
        var (x, y) = ToWorld(p.X, p.Y);
        if (ObjectAt(x, y) is int k)
        {
            drag = null;
            ghost = null;
            DoubleClicked?.Invoke(k);
        }
    }

    void Hover(Point p)
    {
        var (x, y) = ToWorld(p.X, p.Y);
        Cursor c = Cursors.Default;
        string? hint = null;
        if (crop is not null)
        {
            string? what = CropHitTest(p, x, y);
            c = what is null ? Cursors.Default : what == "move" ? Cursors.SizeAll : CropCursor(what);
        }
        else
        {
            var f = Selected is int sel ? FrameOf(sel) : null;
            if (f is not null && OnTurnButton(f, p))
            {
                c = TurnAllowed(Selected!.Value) ? Cursors.Hand : Cursors.No;
                hint = TurnAllowed(Selected.Value) ? "画面转 90°：箭头不动，画面在箭头下顺时针转 90°，宽高互换。" : TurnWhyNot?.Invoke(Selected.Value) ?? "这里画面不能转。";
            }
            else if (f is not null && OnArrow(f, p)) c = Cursors.Hand;
            else if (f is not null && CornerAt(f, p) is not null) c = Cursors.SizeNWSE;
            else if (ObjectAt(x, y) is not null) c = Cursors.SizeAll;
        }
        if (Cursor != c) Cursor = c;
        Hint?.Invoke(hint);
    }

    static Cursor CropCursor(string what) => what switch
    {
        "n" or "s" => Cursors.SizeNS,
        "e" or "w" => Cursors.SizeWE,
        "nw" or "se" => Cursors.SizeNWSE,
        _ => Cursors.SizeNESW,
    };

    /// <summary>A place set from the property panel or the keys (the same way as a drag ends).</summary>
    public void Commit(int index, Frame f, string mode = "panel")
    {
        AddPending(index, f);
        Invalidate();
        FrameCommitted?.Invoke(index, f, mode);
    }

    /// <summary>Show object `index` in frame `f` until the engine has answered a change made elsewhere (EndPending).</summary>
    public void Hold(int index, Frame f)
    {
        AddPending(index, f);
        Invalidate();
    }

    // ---- drops ------------------------------------------------------------------------------------------------
    protected override void OnDragEnter(DragEventArgs e)
    {
        base.OnDragEnter(e);
        e.Effect = e.Data is not null && (e.Data.GetDataPresent(DataFormats.FileDrop) || e.Data.GetDataPresent(typeof(MaterialRef))) ? DragDropEffects.Copy : DragDropEffects.None;
    }

    protected override void OnDragOver(DragEventArgs e)
    {
        base.OnDragOver(e);
        e.Effect = e.Data is not null && (e.Data.GetDataPresent(DataFormats.FileDrop) || e.Data.GetDataPresent(typeof(MaterialRef))) ? DragDropEffects.Copy : DragDropEffects.None;
    }

    protected override void OnDragDrop(DragEventArgs e)
    {
        base.OnDragDrop(e);
        if (e.Data is not null) Dropped?.Invoke(e.Data, new Point(e.X, e.Y));
    }

    // ---- cropping: the scale of the picture on the disc is kept ---------------------------------------------------
    sealed record CropState(int Index, Frame F0, Bitmap? Full, int W, int H, double[] Box0, double[] Box, double S);

    CropState? crop;

    public bool Cropping => crop is not null;
    public int? CropIndex => crop?.Index;

    /// <summary>Crop mode for object `index`: its whole first picture faintly around it, the part kept brightly; the
    /// edges and corners of that part are dragged (in pixels of the source picture).</summary>
    public void StartCrop(int index, Frame f0, Pictures.FullPicture full, double[]? cropNow)
    {
        CancelDrag();
        var (x0, y0, x1, y1) = Pictures.CropBox(full.W, full.H, cropNow, f0.W / f0.H);
        double s = f0.W / Math.Max(x1 - x0, 1);                          // mm per source pixel
        double[] box0 = [x0, y0, x1, y1];
        crop = new CropState(index, f0, full.Bitmap, full.W, full.H, box0, (double[])box0.Clone(), s);
        if (Selected != index) { Selected = index; SelectionChanged?.Invoke(index); }
        Invalidate();
    }

    public void EndCrop()
    {
        crop = null;
        if (drag?.Mode == Mode.Crop) drag = null;
        Cursor = Cursors.Default;
        Invalidate();
    }

    /// <summary>The crop as fractions (left, top, right, bottom) of the whole first picture.</summary>
    public double[] CropFractions()
    {
        var c = crop!;
        return [c.Box[0] / c.W, c.Box[1] / c.H, c.Box[2] / c.W, c.Box[3] / c.H];
    }

    /// <summary>The frame the picture gets with the crop as it is now.</summary>
    public Frame CropFrame()
    {
        var c = crop!;
        double x0 = c.Box[0], y0 = c.Box[1], x1 = c.Box[2], y1 = c.Box[3];
        double bx0 = c.Box0[0], by0 = c.Box0[1], bx1 = c.Box0[2], by1 = c.Box0[3];
        double du = ((x0 + x1) / 2 - (bx0 + bx1) / 2) * c.S;
        double dv = -((y0 + y1) / 2 - (by0 + by1) / 2) * c.S;
        double w = (x1 - x0) * c.S, h = (y1 - y0) * c.S;
        double k = Math.Min(1.0, Geo.SizeLimits.Max / Math.Max(w, h));
        var at = c.F0.ToDisc(du, dv);
        return c.F0.With(cx: at.X, cy: at.Y, w: Py.Round(w * k, 1), h: Py.Round(h * k, 1));
    }

    /// <summary>The crop box (source pixels) set directly.</summary>
    public void SetCropBox(double x0, double y0, double x1, double y1)
    {
        if (crop is null) return;
        crop = crop with { Box = [x0, y0, x1, y1] };
        Invalidate();
    }

    public double[] CropBoxNow => (double[])crop!.Box.Clone();

    (double X, double Y) Src(double x, double y)
    {
        var c = crop!;
        var (u, v) = c.F0.Local(x, y);
        return ((c.Box0[0] + c.Box0[2]) / 2 + u / c.S, (c.Box0[1] + c.Box0[3]) / 2 - v / c.S);
    }

    (double X, double Y) DiscOfSrc(double px, double py)
    {
        var c = crop!;
        return c.F0.ToDisc((px - (c.Box0[0] + c.Box0[2]) / 2) * c.S, -(py - (c.Box0[1] + c.Box0[3]) / 2) * c.S);
    }

    Dictionary<string, (double X, double Y)> CropHandles()
    {
        var b = crop!.Box;
        double xm = (b[0] + b[2]) / 2, ym = (b[1] + b[3]) / 2;
        return new()
        {
            ["nw"] = (b[0], b[1]), ["n"] = (xm, b[1]), ["ne"] = (b[2], b[1]), ["e"] = (b[2], ym),
            ["se"] = (b[2], b[3]), ["s"] = (xm, b[3]), ["sw"] = (b[0], b[3]), ["w"] = (b[0], ym),
        };
    }

    /// <summary>What a press at `p` takes hold of in crop mode: a handle, "move" (inside), or null (outside).</summary>
    string? CropHitTest(Point p, double x, double y)
    {
        foreach (var (name, (sx, sy)) in CropHandles())
        {
            var d = DiscOfSrc(sx, sy);
            var q = ToScreen(d.X, d.Y);
            if (Math.Abs(q.X - p.X) <= CropHit * Dpi && Math.Abs(q.Y - p.Y) <= CropHit * Dpi) return name;
        }
        var (px, py) = Src(x, y);
        var b = crop!.Box;
        return b[0] <= px && px <= b[2] && b[1] <= py && py <= b[3] ? "move" : null;
    }

    void CropPress(Point p, double x, double y)
    {
        string? what = CropHitTest(p, x, y);
        if (what is null)
        {
            CropEnded?.Invoke(true);                                   // a click outside: done
            return;
        }
        drag = new DragState { Mode = Mode.Crop, Button = MouseButtons.Left, Index = crop!.Index, CropWhat = what, CropStart = Src(x, y), CropBox0 = (double[])crop.Box.Clone() };
    }

    void CropDrag(double x, double y, bool shift)
    {
        var c = crop;
        var d = drag;
        if (c is null || d is null) return;
        var (sx, sy) = Src(x, y);
        double dx = sx - d.CropStart.X, dy = sy - d.CropStart.Y;
        double x0 = d.CropBox0[0], y0 = d.CropBox0[1], x1 = d.CropBox0[2], y1 = d.CropBox0[3];
        double least = Math.Max(Geo.SizeLimits.Min / c.S, 4.0);
        string what = d.CropWhat;
        double[] box;
        if (what == "move")
        {
            dx = Math.Min(Math.Max(dx, -x0), c.W - x1);
            dy = Math.Min(Math.Max(dy, -y0), c.H - y1);
            box = [x0 + dx, y0 + dy, x1 + dx, y1 + dy];
        }
        else
        {
            box = [x0, y0, x1, y1];
            if (what.Contains('w')) box[0] = Math.Min(Math.Max(0.0, x0 + dx), x1 - least);
            if (what.Contains('e')) box[2] = Math.Max(Math.Min(c.W, x1 + dx), x0 + least);
            if (what.Contains('n')) box[1] = Math.Min(Math.Max(0.0, y0 + dy), y1 - least);
            if (what.Contains('s')) box[3] = Math.Max(Math.Min(c.H, y1 + dy), y0 + least);
            if (shift && what.Length == 2)                             // Shift on a corner: keep the shape
            {
                double aspect = (x1 - x0) / (y1 - y0);
                double w = box[2] - box[0], h = box[3] - box[1];
                if (w / h > aspect) w = h * aspect; else h = w / aspect;
                if (what.Contains('w')) box[0] = box[2] - w; else box[2] = box[0] + w;
                if (what.Contains('n')) box[1] = box[3] - h; else box[3] = box[1] + h;
            }
        }
        crop = c with { Box = box };
        d.Moved = true;
        CropDragging?.Invoke(CropFrame());
        Invalidate();
    }

    // ---- drawing -------------------------------------------------------------------------------------------
    Bitmap? layer;
    string layerKey = "";
    // 管住纠错字节: where the solved rows go, a picture of the disc from -rowsExtent to rowsExtent mm
    Bitmap? rowsImage;
    double rowsExtent;
    int rowsVersion;

    /// <summary>Lay the picture of the solved rows over the disc (null: take it away).</summary>
    public void SetRows(Bitmap? image, double extentMm)
    {
        rowsImage?.Dispose();
        rowsImage = image;
        rowsExtent = extentMm;
        rowsVersion++;
        Invalidate();
    }

    internal bool HasRows => rowsImage is not null;

    protected override void OnPaint(PaintEventArgs e)
    {
        try { Render(e.Graphics); }
        catch (Exception ex)
        {
            // one bad frame must not leave the disc a red cross for the rest of the session
            Problem?.Invoke(ex);
            try { e.Graphics.Clear(Theme.CanvasBack); } catch (Exception) { }
        }
    }

    /// <summary>Something went wrong while drawing (the form writes it into window.log).</summary>
    public event Action<Exception>? Problem;

    protected override void OnPaintBackground(PaintEventArgs pevent) { }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            layer?.Dispose();
            rowsImage?.Dispose();
        }
        base.Dispose(disposing);
    }

    /// <summary>Everything, into a bitmap of the canvas size.</summary>
    public Bitmap RenderToBitmap()
    {
        var size = ViewSize;
        var bmp = new Bitmap(size.Width, size.Height, PixelFormat.Format32bppPArgb);
        using var g = Graphics.FromImage(bmp);
        Render(g);
        return bmp;
    }

    public void Render(Graphics g)
    {
        var size = ViewSize;
        if (size.Width < 4 || size.Height < 4) return;
        int n = Document?.Count ?? 0;
        int? dragged = ghost is { } gh0 && gh0.Index < n ? gh0.Index : null;
        int? live = LiveIndex is int li && (li == -1 || li < n) ? li : null;
        int? cropped = crop?.Index;
        string key = string.Join("|", size.Width, size.Height, zoom, pan.X, pan.Y, Ring.Inner, Ring.Outer, Document?.Revision ?? -1,
                                 Document?.GetHashCode() ?? 0, Pictures.Version, dragged ?? -1, live ?? -2, cropped ?? -1,
                                 live == -1 ? Pictures.TrialVersion : 0, LevelsKey(n), rowsVersion,
                                 string.Join(",", pending.Select(kv => $"{kv.Key}:{kv.Value.Frame}")));
        if (layer is null || layer.Size != size || key != layerKey)
        {
            layer?.Dispose();
            layer = new Bitmap(size.Width, size.Height, PixelFormat.Format32bppPArgb);
            using (var lg = Graphics.FromImage(layer)) DrawLayer(lg, size, dragged, live, cropped, live == -1);
            layerKey = key;
        }
        g.CompositingMode = CompositingMode.SourceCopy;
        g.InterpolationMode = InterpolationMode.NearestNeighbor;
        g.DrawImageUnscaled(layer, 0, 0);
        g.CompositingMode = CompositingMode.SourceOver;
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
        if (live is int lk && lk >= 0 && lk != dragged && lk != cropped && FrameOf(lk) is { } lf)
        {
            DrawPicture(g, lk, lf, interactive: true, dim: true);
            DrawOutline(g, lk, lf, selected: false);
        }
        if (dragged is int k && ghost is { } gh)
        {
            DrawPicture(g, k, gh.Frame, interactive: true, dim: false);
            DrawOutline(g, k, gh.Frame, selected: false);
        }
        if (crop is not null) DrawCrop(g);
        else if (Selected is int sel && sel < n && FrameOf(sel) is { } fs) DrawSelection(g, sel, fs);
        DrawOverlay(g, size);
    }

    string LevelsKey(int n)
    {
        if (LevelOf is null || n == 0) return "";
        var sb = new System.Text.StringBuilder(n);
        for (int k = 0; k < n; k++) sb.Append(LevelOf(k) == "error" ? 'e' : '.');
        return sb.ToString();
    }

    /// <summary>The kept layer: the disc, the empty clock positions and every picture but the one being dragged (or
    /// tried, or cropped).</summary>
    void DrawLayer(Graphics g, Size size, int? skip, int? live, int? cropped, bool interactive)
    {
        g.Clear(Theme.CanvasBack);
        g.SmoothingMode = SmoothingMode.AntiAlias;
        g.TextRenderingHint = TextRenderingHint.AntiAliasGridFit;
        g.PixelOffsetMode = PixelOffsetMode.HighQuality;
        float u = (float)Unit;
        var o = Origin;
        RectangleF Circle(double r) => new((float)(o.X - r * u), (float)(o.Y - r * u), (float)(2 * r * u), (float)(2 * r * u));
        using (var body = new SolidBrush(Theme.DiscBody)) g.FillEllipse(body, Circle(60));
        using (var ring = new GraphicsPath(FillMode.Alternate))
        using (var dark = new SolidBrush(Theme.Ring))
        {
            ring.AddEllipse(Circle(Ring.Outer));
            ring.AddEllipse(Circle(Ring.Inner));
            g.FillPath(dark, ring);
        }
        using (var edge = new Pen(Theme.DiscEdge, 1f))
        {
            g.DrawEllipse(edge, Circle(60));
            using var hole = new SolidBrush(Theme.CanvasBack);
            g.FillEllipse(hole, Circle(7.5));
            g.DrawEllipse(edge, Circle(7.5));
        }
        if (Document is null) return;
        int n = Document.Count;
        var frames = Enumerable.Range(0, n).Select(k => k == skip || k == cropped || (live is int l && l >= 0 && k == l) ? null : FrameOf(k)).ToArray();
        var all = Enumerable.Range(0, n).Select(FrameOf).ToArray();
        // empty clock positions: where a picture can go
        using (var dash = new Pen(Theme.SlotBox, 1f) { DashPattern = [4f, 3f] })
        using (var text = new SolidBrush(Theme.SlotText))
        using (var fmt = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center })
        {
            foreach (var (slot, (sx, sy)) in Geo.SlotPos)
            {
                if (all.Any(f => f is not null && Geo.Hypot(f.CX - sx, f.CY - sy) < 14)) continue;
                var a = ToScreen(sx - 12, sy + 12);
                var b = ToScreen(sx + 12, sy - 12);
                var r = RectangleF.FromLTRB(a.X, a.Y, b.X, b.Y);
                g.DrawRectangle(dash, r.X, r.Y, r.Width, r.Height);
                g.DrawString(Lang.T($"{slot} 点钟"), Theme.Small, text, r, fmt);
            }
        }
        for (int k = 0; k < n; k++)
            if (frames[k] is { } f) DrawPicture(g, k, f, interactive, dim: true);
        for (int k = 0; k < n; k++)
            if (frames[k] is { } f) DrawOutline(g, k, f, selected: false);
        if (rowsImage is not null)                          // 管住纠错字节: the solved rows, over the background
        {
            var a = ToScreen(-rowsExtent, rowsExtent);
            var b = ToScreen(rowsExtent, -rowsExtent);
            var mode = g.InterpolationMode;
            g.InterpolationMode = InterpolationMode.Bilinear;
            g.DrawImage(rowsImage, RectangleF.FromLTRB(a.X, a.Y, b.X, b.Y));
            g.InterpolationMode = mode;
        }
    }

    PointF[] Parallelogram(Frame f)
    {
        var tl = f.ToDisc(-f.W / 2, f.H / 2);
        var tr = f.ToDisc(f.W / 2, f.H / 2);
        var bl = f.ToDisc(-f.W / 2, -f.H / 2);
        return [ToScreen(tl.X, tl.Y), ToScreen(tr.X, tr.Y), ToScreen(bl.X, bl.Y)];
    }

    static readonly ImageAttributes Faint = MakeFaint();

    static ImageAttributes MakeFaint()
    {
        var a = new ImageAttributes();
        a.SetColorMatrix(new ColorMatrix { Matrix33 = 0.28f });     // outside the ring at 28 %
        a.SetWrapMode(WrapMode.TileFlipXY);
        return a;
    }

    static readonly ImageAttributes Edges = MakeEdges();

    static ImageAttributes MakeEdges()
    {
        var a = new ImageAttributes();
        a.SetWrapMode(WrapMode.TileFlipXY);
        return a;
    }

    /// <summary>One picture, upright in its own frame and turned with it; what lies outside the recordable ring is
    /// drawn faint (it is not written), unless it is being dragged.</summary>
    void DrawPicture(Graphics g, int k, Frame f, bool interactive, bool dim)
    {
        if (Document is null || k < 0 || k >= Document.Count) return;
        var info = Document.Info(k);
        var pts = Parallelogram(f);
        double longPx = Math.Max(f.W, f.H) * Unit;
        string? problem = null;
        Bitmap? bmp = info.Chart ? null : Pictures.Get(info, out problem, (int)longPx);
        if (bmp is null)
        {
            DrawPlaceholder(g, f, info.Chart ? "测试图" : problem ?? "没有图", info.Chart);
            return;
        }
        g.InterpolationMode = interactive ? InterpolationMode.Bilinear : InterpolationMode.HighQualityBicubic;
        g.PixelOffsetMode = PixelOffsetMode.Half;
        var src = new Rectangle(0, 0, bmp.Width, bmp.Height);
        if (!dim)
        {
            g.DrawImage(bmp, pts, src, GraphicsUnit.Pixel, Edges);
            return;
        }
        g.DrawImage(bmp, pts, src, GraphicsUnit.Pixel, Faint);
        var state = g.Save();
        using (var ring = RingPath()) g.SetClip(ring, CombineMode.Intersect);
        g.DrawImage(bmp, pts, src, GraphicsUnit.Pixel, Edges);
        g.Restore(state);
    }

    GraphicsPath RingPath()
    {
        var o = Origin;
        float u = (float)Unit;
        var p = new GraphicsPath(FillMode.Alternate);
        foreach (double r in new[] { Ring.Outer, Ring.Inner })
            p.AddEllipse((float)(o.X - r * u), (float)(o.Y - r * u), (float)(2 * r * u), (float)(2 * r * u));
        return p;
    }

    void DrawPlaceholder(Graphics g, Frame f, string text, bool chart)
    {
        var cs = f.Corners().Select(c => ToScreen(c.X, c.Y)).ToArray();
        using var path = new GraphicsPath();
        path.AddPolygon(cs);
        if (chart)
        {
            // the built-in test chart: a checkerboard here (what is written is the engine's chart)
            var state = g.Save();
            g.SetClip(path, CombineMode.Intersect);
            using (var back = new SolidBrush(Color.FromArgb(70, 74, 82))) g.FillPath(back, path);
            using var light = new SolidBrush(Color.FromArgb(150, 156, 166));
            for (int i = 0; i < 8; i++)
                for (int j = 0; j < 8; j++)
                {
                    if ((i + j) % 2 == 1) continue;
                    double u0 = -f.W / 2 + f.W * i / 8, u1 = u0 + f.W / 8, v0 = f.H / 2 - f.H * j / 8, v1 = v0 - f.H / 8;
                    var q = new[] { f.ToDisc(u0, v0), f.ToDisc(u1, v0), f.ToDisc(u1, v1), f.ToDisc(u0, v1) }.Select(c => ToScreen(c.X, c.Y)).ToArray();
                    g.FillPolygon(light, q);
                }
            g.Restore(state);
        }
        else
        {
            using var back = new SolidBrush(Color.FromArgb(70, 74, 82));
            g.FillPath(back, path);
        }
        var c0 = ToScreen(f.CX, f.CY);
        using var fmt = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
        var size = g.MeasureString(text, Theme.Small);
        if (size.Width < Math.Min(f.W, f.H) * Unit * 1.4)
        {
            using var shade = new SolidBrush(Color.FromArgb(150, 20, 22, 26));
            g.FillRectangle(shade, c0.X - size.Width / 2 - 4, c0.Y - size.Height / 2 - 2, size.Width + 8, size.Height + 4);
            g.DrawString(Lang.T(text), Theme.Small, Brushes.White, c0, fmt);
        }
    }

    bool OutOfRing(Frame f)
    {
        var cs = f.Corners();
        double far = cs.Max(c => Geo.Hypot(c.X, c.Y)), near = cs.Min(c => Geo.Hypot(c.X, c.Y));
        return far > Ring.Outer + 1e-6 || (near < Ring.Inner - 1e-6 && !f.Contains(0, 0));
    }

    /// <summary>The frame of a picture (dashed when part of it is outside the ring, red with an error) and its name at
    /// its top left corner as seen upright.</summary>
    void DrawOutline(Graphics g, int k, Frame f, bool selected)
    {
        var pts = f.Corners().Select(c => ToScreen(c.X, c.Y)).ToArray();
        bool error = k >= 0 && LevelOf?.Invoke(k) == "error";
        using (var pen = new Pen(selected ? (error ? Theme.Error : Theme.Selection) : error ? Theme.Error : Theme.Outline, selected ? 1.7f : error ? 1.6f : 1.2f))
        {
            if (OutOfRing(f)) pen.DashPattern = [6f, 4f];
            g.DrawPolygon(pen, pts);
        }
        if (selected || Document is null || k < 0 || k >= Document.Count) return;
        double inset = 4 / Unit;
        var at = f.ToDisc(-f.W / 2 + inset, f.H / 2 - inset);
        var p = ToScreen(at.X, at.Y);
        var state = g.Save();
        g.TranslateTransform(p.X, p.Y);
        g.RotateTransform((float)-f.Turn);
        string name = Document.Info(k).Name;
        var size = g.MeasureString(name, Theme.Small);
        using (var back = new SolidBrush(Color.FromArgb(150, 20, 22, 28))) g.FillRectangle(back, 0, 0, size.Width + 2, size.Height);
        g.DrawString(name, Theme.Small, Brushes.White, 1, 0);
        g.Restore(state);
    }

    /// <summary>The selected picture: blue frame, white corner handles, a small 上 at the middle of its top edge, the
    /// arrow toward the viewer with its round handle (red when the effect cannot be seen that way), the 画面转 90°
    /// button beside it; while the arrow is dragged, the best directions as dashed lines with their names.</summary>
    void DrawSelection(Graphics g, int k, Frame f)
    {
        DrawOutline(g, k, f, selected: true);
        var pts = f.Corners().Select(c => ToScreen(c.X, c.Y)).ToArray();
        using (var outline = new Pen(Theme.Selection, 1.5f))
            foreach (var p in pts)
            {
                float h = HandleHalf * Dpi;
                var r = new RectangleF(p.X - h, p.Y - h, 2 * h, 2 * h);
                g.FillRectangle(Brushes.White, r);
                g.DrawRectangle(outline, r.X, r.Y, r.Width, r.Height);
            }
        DrawUp(g, f);
        var o = ToScreen(f.CX, f.CY);
        double extra = ArrowExtra;
        if (drag is { Mode: Mode.Arrow, Moved: true })
        {
            double r = f.H / 2 + extra;
            using var dash = new Pen(Theme.Guide, 1.2f) { DashPattern = [3f, 3f] };
            using var fmt = new StringFormat { Alignment = StringAlignment.Center, LineAlignment = StringAlignment.Center };
            using var label = new SolidBrush(Theme.SectionText);
            using var pill = new SolidBrush(Color.FromArgb(225, 255, 255, 255));
            foreach (var (a, zh) in Geo.BestArrows(f.CX, f.CY))
            {
                string name = Lang.T(zh);                                // drawn, not a control: translated here
                var e = ToScreen(f.CX + r * Math.Cos(Geo.Radians(a)), f.CY + r * Math.Sin(Geo.Radians(a)));
                g.DrawLine(dash, o, e);
                var at = new PointF(e.X + (e.X - o.X) * 0.12f, e.Y + (e.Y - o.Y) * 0.12f);
                var s = g.MeasureString(name, Theme.Small);
                g.FillRectangle(pill, at.X - s.Width / 2 - 3, at.Y - s.Height / 2 - 1, s.Width + 6, s.Height + 2);
                g.DrawString(name, Theme.Small, label, at, fmt);
            }
        }
        var need = Document is not null && k < Document.Count ? Geo.Needs(Document.Info(k).Preset) : null;
        bool wrong = need is not null && Geo.Hypot(f.CX, f.CY) >= 0.5 && Geo.KindOf(f.CX, f.CY, f.Arrow) != need;
        var colour = wrong ? Theme.Error : Theme.Arrow;
        var tip = f.ArrowTip(extra);
        var t = ToScreen(tip.X, tip.Y);
        using (var under = new Pen(Color.FromArgb(210, 255, 255, 255), 5f) { StartCap = LineCap.Round, EndCap = LineCap.Round })
            g.DrawLine(under, o, t);
        using (var arrow = new Pen(colour, 2.6f))
        {
            arrow.CustomEndCap = new AdjustableArrowCap(4.2f, 4.6f, true);
            g.DrawLine(arrow, o, t);
        }
        float kd = Dpi;
        using (var ringWhite = new Pen(Color.White, 2.5f * kd)) g.DrawEllipse(ringWhite, t.X - 6 * kd, t.Y - 6 * kd, 12 * kd, 12 * kd);
        using (var ringEdge = new Pen(colour, 1.2f * kd)) g.DrawEllipse(ringEdge, t.X - 7.6f * kd, t.Y - 7.6f * kd, 15.2f * kd, 15.2f * kd);
        if (drag is not { Moved: true }) DrawTurnButton(g, f, TurnAllowed(k));
    }

    /// <summary>A small "上" inside the frame at the middle of its top edge: what the program takes as the picture's up.</summary>
    void DrawUp(Graphics g, Frame f)
    {
        double inset = 3 / Unit;
        var at = f.ToDisc(0, f.H / 2 - inset);
        var p = ToScreen(at.X, at.Y);
        var state = g.Save();
        g.TranslateTransform(p.X, p.Y);
        g.RotateTransform((float)-f.Turn);
        var size = g.MeasureString("上", Theme.Small);
        using (var back = new SolidBrush(Color.FromArgb(215, 255, 255, 255))) g.FillRectangle(back, -size.Width / 2 - 1, 0, size.Width + 2, size.Height);
        using (var text = new SolidBrush(Theme.Selection)) g.DrawString(Lang.T("上"), Theme.Small, text, -size.Width / 2, 0);
        g.Restore(state);
    }

    void DrawTurnButton(Graphics g, Frame f, bool enabled)
    {
        var b = TurnButtonAt(f);
        float r = TurnButton * Dpi;
        using (var fill = new SolidBrush(enabled ? Color.White : Color.FromArgb(225, 236, 238, 242))) g.FillEllipse(fill, b.X - r, b.Y - r, 2 * r, 2 * r);
        using (var edge = new Pen(enabled ? Theme.Selection : Theme.Guide, 1.4f * Dpi)) g.DrawEllipse(edge, b.X - r, b.Y - r, 2 * r, 2 * r);
        // a clockwise round arrow
        float a = r * 0.55f;
        using var pen = new Pen(enabled ? Theme.Selection : Theme.Guide, 1.6f * Dpi) { EndCap = LineCap.ArrowAnchor };
        g.DrawArc(pen, b.X - a, b.Y - a, 2 * a, 2 * a, -60, 300);
    }

    /// <summary>Crop mode: the whole picture faintly, the kept part brightly, a yellow frame with eight handles.</summary>
    void DrawCrop(Graphics g)
    {
        var c = crop!;
        var bx = c.Box;
        PointF[] Para(double x0, double y0, double x1, double y1)
        {
            var tl = DiscOfSrc(x0, y0);
            var tr = DiscOfSrc(x1, y0);
            var bl = DiscOfSrc(x0, y1);
            return [ToScreen(tl.X, tl.Y), ToScreen(tr.X, tr.Y), ToScreen(bl.X, bl.Y)];
        }
        if (c.Full is { } full)
        {
            double sc = (double)full.Width / c.W;
            g.InterpolationMode = InterpolationMode.Bilinear;
            g.PixelOffsetMode = PixelOffsetMode.Half;
            using (var faint = new ImageAttributes())
            {
                faint.SetColorMatrix(new ColorMatrix { Matrix00 = 0.55f, Matrix11 = 0.55f, Matrix22 = 0.55f, Matrix33 = 150 / 255f });
                faint.SetWrapMode(WrapMode.TileFlipXY);
                g.DrawImage(full, Para(0, 0, c.W, c.H), new RectangleF(0, 0, full.Width, full.Height), GraphicsUnit.Pixel, faint);
            }
            var part = new RectangleF((float)(bx[0] * sc), (float)(bx[1] * sc), (float)Math.Max((bx[2] - bx[0]) * sc, 1), (float)Math.Max((bx[3] - bx[1]) * sc, 1));
            g.DrawImage(full, Para(bx[0], bx[1], bx[2], bx[3]), part, GraphicsUnit.Pixel, Edges);
        }
        var corners = new[] { DiscOfSrc(bx[0], bx[3]), DiscOfSrc(bx[2], bx[3]), DiscOfSrc(bx[2], bx[1]), DiscOfSrc(bx[0], bx[1]) }
            .Select(p => ToScreen(p.X, p.Y)).ToArray();
        using (var pen = new Pen(Theme.Crop, 2f)) g.DrawPolygon(pen, corners);
        using var fill = new SolidBrush(Theme.Crop);
        using var edge = new Pen(Theme.CropEdge, 1f);
        float h = 5 * Dpi;
        foreach (var (_, (sx, sy)) in CropHandles())
        {
            var d = DiscOfSrc(sx, sy);
            var q = ToScreen(d.X, d.Y);
            g.FillRectangle(fill, q.X - h, q.Y - h, 2 * h, 2 * h);
            g.DrawRectangle(edge, q.X - h, q.Y - h, 2 * h, 2 * h);
        }
    }

    /// <summary>Bottom left: the zoom and how to move the view; bottom right: a 10 mm scale bar.</summary>
    void DrawOverlay(Graphics g, Size size)
    {
        using var brush = new SolidBrush(Theme.OverlayText);
        string mode = crop is not null ? " · 裁剪：Enter 或双击完成，Esc 取消" : "";
        g.DrawString(Lang.T($"缩放 {Py.Fixed(zoom * 100, 0)}% · 滚轮缩放 / 中键平移{mode}"), Theme.Small, brush, 12, size.Height - 28);
        float w = (float)(10 * Unit);
        if (w < size.Width / 2f)
        {
            float x = size.Width - w - 25, y = size.Height - 45;
            using var pen = new Pen(Theme.OverlayText, 1.5f);
            g.DrawLine(pen, x, y, x + w, y);
            g.DrawLine(pen, x, y - 4, x, y + 4);
            g.DrawLine(pen, x + w, y - 4, x + w, y + 4);
            using var fmt = new StringFormat { Alignment = StringAlignment.Center };
            g.DrawString("10 mm", Theme.Small, brush, new PointF(x + w / 2, y + 5), fmt);
        }
    }
}
