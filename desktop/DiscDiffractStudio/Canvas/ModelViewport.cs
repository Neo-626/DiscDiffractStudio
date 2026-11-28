using System.Diagnostics;
using System.Drawing.Drawing2D;
using System.Numerics;
using DiscDiffractStudio.Model;
using DiscDiffractStudio.Ui;

namespace DiscDiffractStudio.Canvas;

/// <summary>The 3D view of the 选弧线 window: the posed model, and over it the camera arc to choose — the pivot, the
/// axis through it (a handle at its tip), a ring round the axis through the pivot, the arc from start to end on it
/// with a handle at each end, and where the camera is now (the scrub angle). An inset in the bottom right corner shows
/// what that camera sees, in grey, as the disc shows only brightness.
///
/// Drawn with OpenGL 4.x core through opengl32.dll (ModelGlRenderer); where only Windows' GDI Generic GL 1.1 is to be
/// had (no driver), or HOLO_VIEWPORT_SOFTWARE=1, with the software rasteriser (ModelSoftRaster). Drawn only when
/// something changed, at once while the mouse is dragged.
///
/// The mouse: left drag on empty space turns the view, the wheel zooms the view (never a parameter), right or
/// middle drag pans; a click (no drag; a double click the same) on the model puts the pivot in the middle of the model
/// along the pointer's line of sight — halfway between the first and the last place that line meets the parts shown
/// (on the one place, when it meets the model only once); dragging the axis tip turns the axis about the pivot;
/// dragging a ring handle sets the start or the end (start &lt; end, 1°..90°).
///
/// Drawn over everything (never handles): the model's axes at the pivot (X red, Y green, Z blue, the negative half
/// dashed, lettered), so that a pivot inside the body is seen, and a gizmo in a corner showing where the model's +X,
/// +Y, +Z point in the view.</summary>
public sealed class ModelViewport : Control
{
    /// <summary>The self-test of the fallback: Windows' GDI Generic pixel format chosen, as on a machine without a GL driver.</summary>
    public static bool ForceGenericGl { get; set; }
    /// <summary>Wait for the GPU after each frame (the self-test's timings then include its work).</summary>
    public static bool FinishEachFrame { get; set; }
    static bool SoftwareAsked => Environment.GetEnvironmentVariable("HOLO_VIEWPORT_SOFTWARE") is "1" or "true";

    ModelGlRenderer? gl;
    ModelSoftRaster? soft;
    bool software;
    string glFailure = "";
    DdMesh? mesh;
    bool[] visible = [];
    ModelArc arc = ModelArc.Default(Vector3.Zero);
    double scrub = 0.5;
    Vector3 centre;
    float radius = 1;

    // the viewer's camera (not a parameter of the arc)
    Vector3 target;
    float yaw = 0.6f, pitch = 0.3f, dist = 4f;
    const float Fov = 35f * MathF.PI / 180f;

    // the frame drawn last: picking and hit tests use it
    Matrix4x4 vp;
    int fw = 1, fh = 1;
    Rectangle inset, gizmo;
    Vector2? pivotAt, tipAt, startAt, endAt, scrubAt;
    Vector2 gizmoCentre;
    readonly Vector2[] gizmoEnds = new Vector2[3];

    enum Grab { None, Pending, Orbit, Pan, Axis, Start, End, Light }
    Grab grab, hover;
    Point downAt, last;
    bool posted, dirty;

    /// <summary>The arc changed by the mouse (pivot, axis, start, end).</summary>
    public event Action<ModelArc>? ArcEdited;
    /// <summary>After ArcEdited for a click on the model: how many times the line of sight met the model (1: the pivot
    /// is on the one surface it met, as on an open mesh).</summary>
    public event Action<int>? PivotPicked;

    // ---- 选光照: the lights shown round the model and dragged, instead of the arc --------------------------------------
    /// <summary>What 选光照 shows: up to four lights (directions toward them in the model's axes, their brightness), the
    /// one chosen, the ambient light, and whether the model is drawn in two flat levels (lit / shadowed) at Shadow.</summary>
    public sealed class ViewLights
    {
        public readonly List<(Vector3 Dir, float Power)> Lights = [];
        public int Selected = -1;
        public float Ambient = 0.3f;
        public bool Toon;
        public float Shadow = 0.8f;
    }

    /// <summary>Each light's colour (its handle here, its button in 选光照).</summary>
    public static readonly Color[] LightColours =
        [Color.FromArgb(255, 206, 60), Color.FromArgb(255, 140, 60), Color.FromArgb(90, 190, 255), Color.FromArgb(235, 110, 200)];

    ViewLights? lights;
    readonly Vector2?[] lightAt = new Vector2?[4];
    int dragLight = -1, hoverLight = -1;

    /// <summary>Lights to show and drag (null: the arc, as 选弧线 has it). Changed in place by the caller: RequestRedraw.</summary>
    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public ViewLights? Lights
    {
        get => lights;
        set { lights = value; RequestRedraw(); }
    }

    /// <summary>A light's handle pressed.</summary>
    public event Action<int>? LightPicked;
    /// <summary>A light dragged: its new direction (model axes, toward the light).</summary>
    public event Action<int, Vector3>? LightDragged;
    /// <summary>A light's handle let go.</summary>
    public event Action<int>? LightReleased;

    /// <summary>How far from the model's centre the lights' handles are.</summary>
    public float LightRadius => 1.35f * radius;
    internal Vector2? LightHandleAt(int i) => i >= 0 && i < lightAt.Length ? lightAt[i] : null;

    public ModelViewport()
    {
        SetStyle(ControlStyles.Opaque | ControlStyles.UserPaint | ControlStyles.AllPaintingInWmPaint | ControlStyles.Selectable, true);
        SetStyle(ControlStyles.OptimizedDoubleBuffer, false);
        BackColor = Color.FromArgb(0x24, 0x28, 0x30);
    }

    protected override CreateParams CreateParams
    {
        get
        {
            var cp = base.CreateParams;
            cp.ClassStyle |= 0x20;                                           // CS_OWNDC: the GL context keeps its DC
            return cp;
        }
    }

    // ---- what it shows ----------------------------------------------------------------------------------------------
    public DdMesh? Mesh => mesh;
    public IReadOnlyList<bool> PartsShown => visible;
    public bool UsesOpenGl => gl is not null;
    /// <summary>"OpenGL 4.6 · NVIDIA …", or that the software view draws (why: GlFailure, written into window.log).</summary>
    public string RendererText => gl is not null ? $"OpenGL {gl.Major}.{gl.Minor} · {gl.Renderer}"
                                 : software ? "软件画，没有可用的 OpenGL 驱动，慢一些" : "";
    internal string GlFailure => glFailure;
    internal ModelGlRenderer? GlRenderer => gl;

    /// <summary>The arc shown (normalised); changing it here raises no event.</summary>
    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public ModelArc Arc
    {
        get => arc;
        set { arc = value.Normalized(); RequestRedraw(); }
    }

    /// <summary>Where the camera of the inset is along the arc: 0 at the start, 1 at the end.</summary>
    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    public double Scrub
    {
        get => scrub;
        set { scrub = Math.Clamp(double.IsFinite(value) ? value : 0.5, 0, 1); RequestRedraw(); }
    }

    public double ScrubDeg => arc.StartDeg + scrub * arc.SpanDeg;

    /// <summary>A model to show: `shown` says which parts (null: those not hidden by default). keepView: the camera
    /// stays where it is (another frame of the same model).</summary>
    public void SetMesh(DdMesh m, IReadOnlyList<bool>? shown = null, bool keepView = false)
    {
        mesh = m;
        visible = shown is not null && shown.Count == m.Parts.Length ? shown.ToArray() : m.Parts.Select(p => !p.HiddenByDefault).ToArray();
        Measure();
        if (!keepView) FrameAll();
        soft?.Dispose();
        soft = null;
        if (gl is not null)
        {
            try { gl.SetMesh(m); }
            catch (Exception e) { FallBack(e.Message); }
        }
        RequestRedraw();
    }

    public void SetVisible(int part, bool on)
    {
        if (part < 0 || part >= visible.Length || visible[part] == on) return;
        visible[part] = on;
        Measure();
        RequestRedraw();
    }

    void Measure()
    {
        if (mesh is null) return;
        (centre, radius) = mesh.Sphere(visible);
    }

    /// <summary>The whole model and the arc's handles in view, from the front a little to the right and above.</summary>
    public void FrameAll()
    {
        target = centre;
        dist = ((arc.Pivot - centre).Length() + 1.25f * radius) / MathF.Sin(Fov / 2);
        yaw = 0.6f;
        pitch = 0.3f;
        RequestRedraw();
    }

    /// <summary>选光照: the view from `towardEye` (a direction from the model's centre), the model and the lights'
    /// handles round it in view. (The view's up stays the model's +Y; `discUp` only turns it over when it points down.)</summary>
    public void LookAlong(Vector3 towardEye, Vector3 discUp)
    {
        if (towardEye.LengthSquared() < 1e-12f) return;
        var d = Vector3.Normalize(towardEye);
        target = centre;
        yaw = MathF.Atan2(d.X, d.Z);
        pitch = Math.Clamp(MathF.Asin(Math.Clamp(d.Y, -1f, 1f)), -1.5f, 1.5f);
        dist = 1.7f * LightRadius / MathF.Sin(Fov / 2);
        RequestRedraw();
    }

    /// <summary>The ring's radius: only a sign (the real radius is the viewing distance).</summary>
    public float RingRadius => 1.1f * radius;
    /// <summary>How far the axis line reaches from the pivot each way; its tip handle is at +this.</summary>
    public float AxisLength => 1.2f * radius;
    /// <summary>How far the model's X, Y, Z marked at the pivot reach each way (short of the turning axis's tip).</summary>
    public float PivotAxisLength => 0.35f * radius;
    /// <summary>The centre of the box round the parts shown (放回模型中心).</summary>
    public Vector3 ModelCentre => centre;
    float DpiScale => Theme.Dpi(this) / 96f;

    // ---- drawing on demand ------------------------------------------------------------------------------------------
    /// <summary>Drawn once the messages waiting now are handled (many changes in a row: one frame).</summary>
    public void RequestRedraw()
    {
        dirty = true;
        if (posted || !IsHandleCreated || IsDisposed) return;
        posted = true;
        BeginInvoke(() =>
        {
            posted = false;
            if (dirty) RenderNow();
        });
    }

    /// <summary>Milliseconds per frame drawn, and per mouse move during a drag (from the message to the frame shown).</summary>
    internal readonly List<double> FrameMs = [], MoveMs = [];
    internal int Frames { get; private set; }

    /// <summary>Draw now and show it.</summary>
    public void RenderNow()
    {
        dirty = false;
        if (!IsHandleCreated || IsDisposed) return;
        int w = Math.Max(1, ClientSize.Width), h = Math.Max(1, ClientSize.Height);
        long t0 = Stopwatch.GetTimestamp();
        var f = BuildFrame(w, h);
        if (gl is not null)
        {
            try { gl.Render(f, FinishEachFrame); }
            catch (Exception e)
            {
                FallBack(e.Message);
                return;
            }
        }
        else if (software) RenderSoftware(f);
        else return;
        Frames++;
        Note(FrameMs, Stopwatch.GetElapsedTime(t0).TotalMilliseconds);
    }

    static void Note(List<double> list, double ms)
    {
        if (list.Count > 20000) list.RemoveRange(0, 10000);
        list.Add(ms);
    }

    protected override void OnPaint(PaintEventArgs e) => RenderNow();

    protected override void OnResize(EventArgs e)
    {
        base.OnResize(e);
        RequestRedraw();
    }

    // ---- OpenGL, or the software view -------------------------------------------------------------------------------
    protected override void OnHandleCreated(EventArgs e)
    {
        base.OnHandleCreated(e);
        posted = false;                                                  // a redraw posted to a window before is gone with it
        RequestRedraw();                                                 // a window off the screen gets no WM_PAINT
        if (software) return;
        if (SoftwareAsked)
        {
            software = true;
            glFailure = "HOLO_VIEWPORT_SOFTWARE";
            return;
        }
        gl = ModelGlRenderer.TryCreate(Handle, ForceGenericGl, out glFailure);
        if (gl is null)
        {
            MainFormLog("3D view: no OpenGL 3.3+, software view: " + glFailure);
            // the window has a GL pixel format now: a fresh window for the software view (GDI only)
            software = true;
            BeginInvoke(Renew);
            return;
        }
        if (mesh is not null)
        {
            try { gl.SetMesh(mesh); }
            catch (Exception ex) { FallBack(ex.Message); }
        }
    }

    void FallBack(string why)
    {
        gl?.Dispose();
        gl = null;
        software = true;
        glFailure = why;
        MainFormLog("3D view: OpenGL failed, software view: " + why);
        if (IsHandleCreated) BeginInvoke(Renew);
    }

    void Renew()
    {
        if (!IsDisposed && IsHandleCreated) RecreateHandle();
    }

    static void MainFormLog(string s)
    {
        try { MainForm.LogWindow(s); } catch (Exception) { }
    }

    protected override void OnHandleDestroyed(EventArgs e)
    {
        gl?.Dispose();
        gl = null;
        base.OnHandleDestroyed(e);
    }

    protected override void Dispose(bool disposing)
    {
        if (disposing)
        {
            gl?.Dispose();
            gl = null;
            soft?.Dispose();
            soft = null;
        }
        base.Dispose(disposing);
    }

    void RenderSoftware(SceneFrame f)
    {
        if (mesh is not null && soft is null) soft = new ModelSoftRaster(mesh);
        if (soft is null || !f.HasMesh)
        {
            using var g = CreateGraphics();
            g.Clear(BackColor);
            return;
        }
        var s = soft;
        s.Resize(f.W, f.H);
        var all = new Rectangle(0, 0, f.W, f.H);
        s.Clear(all, f.Background);
        s.Draw(f.Main, all, f.Visible);
        using (var g = Graphics.FromImage(s.OverlayBitmap()))
        {
            g.SmoothingMode = SmoothingMode.AntiAlias;
            foreach (var l in f.Overlay.Lines) SoftLine(g, l, s, depthTested: true);
            foreach (var item in f.Overlay.Top)
            {
                if (item.Line is { } l) SoftLine(g, l, s, depthTested: false);
                else SoftDot(g, item.Dot);
            }
            foreach (var d in f.Overlay.Dots) SoftDot(g, d);
        }
        if (f.Inset.Width > 2 && f.Inset.Height > 2)
        {
            s.Clear(f.Inset, f.InsetBackground);
            s.Draw(f.InsetPass, f.Inset, f.Visible);
            using var g = Graphics.FromImage(s.OverlayBitmap());
            g.SmoothingMode = SmoothingMode.AntiAlias;
            foreach (var l in f.Overlay.InsetLines) SoftLine(g, l, s, depthTested: false);
        }
        s.Blit(Handle);
    }

    static void SoftLine(Graphics g, OverlayLine l, ModelSoftRaster s, bool depthTested)
    {
        using var plain = new Pen(l.Colour, l.Width) { StartCap = LineCap.Round, EndCap = LineCap.Round };
        using var faint = new Pen(Color.FromArgb((int)(l.Colour.A * l.HiddenAlpha), l.Colour), l.Width) { StartCap = LineCap.Round, EndCap = LineCap.Round };
        var p = l.Points;
        for (int i = 0; i + 1 < p.Length; i++)
        {
            var a = p[i];
            var b = p[i + 1];
            if (float.IsNaN(a.Z) || float.IsNaN(b.Z)) continue;
            if (!depthTested)
            {
                g.DrawLine(plain, a.X, a.Y, b.X, b.Y);
                continue;
            }
            // in pieces of a few pixels, each plain or faint by the depth under its middle; runs alike drawn as one
            float len = MathF.Sqrt((b.X - a.X) * (b.X - a.X) + (b.Y - a.Y) * (b.Y - a.Y));
            int n = Math.Clamp((int)MathF.Ceiling(len / 5f), 1, 2000);
            int from = 0;
            bool? run = null;
            for (int k = 0; k <= n; k++)
            {
                bool hidden = false;
                if (k < n)
                {
                    float u = (k + 0.5f) / n;
                    int x = (int)(a.X + u * (b.X - a.X)), y = (int)(a.Y + u * (b.Y - a.Y));
                    if (x >= 0 && y >= 0 && x < s.W && y < s.H) hidden = a.Z + u * (b.Z - a.Z) - 1e-4f > s.Depth[y * s.W + x];
                }
                if (run is bool r && (k == n || hidden != r))
                {
                    float u0 = from / (float)n, u1 = k / (float)n;
                    g.DrawLine(r ? faint : plain, a.X + u0 * (b.X - a.X), a.Y + u0 * (b.Y - a.Y), a.X + u1 * (b.X - a.X), a.Y + u1 * (b.Y - a.Y));
                    from = k;
                }
                if (k < n && run != hidden) run = hidden;
            }
        }
    }

    static void SoftDot(Graphics g, OverlayDot d)
    {
        if (d.RimWidth > 0)
        {
            using var rim = new SolidBrush(d.Rim);
            float r = d.Radius + d.RimWidth;
            g.FillEllipse(rim, d.At.X - r, d.At.Y - r, 2 * r, 2 * r);
        }
        using var fill = new SolidBrush(d.Fill);
        g.FillEllipse(fill, d.At.X - d.Radius, d.At.Y - d.Radius, 2 * d.Radius, 2 * d.Radius);
    }

    // ---- the frame: cameras and the overlay ------------------------------------------------------------------------
    Vector3 Eye => target + dist * new Vector3(MathF.Cos(pitch) * MathF.Sin(yaw), MathF.Sin(pitch), MathF.Cos(pitch) * MathF.Cos(yaw));

    SceneFrame BuildFrame(int w, int h)
    {
        var eye = Eye;
        var view = Matrix4x4.CreateLookAt(eye, target, Vector3.UnitY);
        float reach = (eye - centre).Length();
        float extent = 2.6f * radius + (arc.Pivot - centre).Length();
        float near = MathF.Max(MathF.Max(reach - extent, reach * 0.01f), 1e-4f), far = Math.Max(reach + extent, near * 2);
        var proj = Matrix4x4.CreatePerspectiveFieldOfView(Fov, w / (float)h, near, far);
        vp = view * proj;
        fw = w;
        fh = h;
        inset = mesh is null || lights is not null ? Rectangle.Empty : InsetRect(w, h);     // (选光照 has the engine's picture beside it)
        var f = new SceneFrame
        {
            W = w, H = h, HasMesh = mesh is not null, Visible = visible, Inset = inset,
            Main = new ModelPass(vp, eye, lights is null ? ModelScene.RigFor(eye, target, Vector3.UnitY) : LightsNow(), Grey: false),
            Background = BackColor.ToArgb() & 0xFFFFFF,
        };
        if (mesh is not null)
        {
            f.InsetPass = InsetPass(inset);
            f.Overlay = lights is null ? BuildOverlay(view) : BuildLightOverlay(view);
        }
        else
        {
            pivotAt = tipAt = startAt = endAt = scrubAt = null;
            Array.Clear(lightAt);
            gizmo = Rectangle.Empty;
        }
        return f;
    }

    Rectangle InsetRect(int w, int h)
    {
        int margin = (int)Math.Round(10 * DpiScale);
        int iw = Math.Min((int)Math.Round(w / 3.0), w - 2 * margin);
        int ih = Math.Min((int)Math.Round(iw * 1.2), h - 2 * margin);
        if (iw < 40 || ih < 40) return Rectangle.Empty;
        return new Rectangle(w - margin - iw, h - margin - ih, iw, ih);
    }

    /// <summary>What the arc's camera sees at the scrub angle: from pivot + R·c(t) toward the pivot, up the way the
    /// picture is looked at (the axis, turned round when it points down; for a model laid along the track its head,
    /// ModelArc.FigureUp), nearly orthographic (R twelve times the model's reach from the pivot), the whole model in the
    /// frame at every angle, in grey, with the lights turning with the camera.</summary>
    ModelPass InsetPass(Rectangle r)
    {
        var c = arc.Direction(ScrubDeg);
        var up = arc.FigureUp;
        float e = (centre - arc.Pivot).Length() + radius;
        float R = 12 * e;
        var eyeI = arc.Pivot + R * c;
        var view = Matrix4x4.CreateLookAt(eyeI, arc.Pivot, up);
        float aspect = r.Height > 0 ? r.Width / (float)r.Height : 1;
        float half = 1.06f * e / MathF.Min(1, aspect) / insetZoom;   // the wheel over the inset magnifies it about the pivot
        var proj = Matrix4x4.CreatePerspectiveFieldOfView(2 * MathF.Atan(half / R), aspect, R - 1.6f * e, R + 1.6f * e);
        return new ModelPass(view * proj, eyeI, lights is null ? ModelScene.RigFor(eyeI, arc.Pivot, up) : LightsNow(), Grey: true);
    }

    ModelLight LightsNow() => ModelScene.Custom(lights!.Lights, lights.Ambient, lights.Toon, lights.Shadow);

    /// <summary>选光照's overlay: a line from the model's centre to each light's handle (a disc in the light's colour,
    /// the chosen one larger with a white rim, a light turned off grey), the corner gizmo, the inset's frame.</summary>
    Overlay BuildLightOverlay(Matrix4x4 view)
    {
        float s = DpiScale;
        var o = new Overlay();
        pivotAt = tipAt = startAt = endAt = scrubAt = null;
        Array.Clear(lightAt);
        var pc = Project(centre);
        var white = Color.FromArgb(250, 250, 250);
        var dark = Color.FromArgb(20, 22, 26);
        var off = Color.FromArgb(120, 124, 132);
        var toEye = Vector3.Normalize(Eye - centre);
        bool Behind(int i) => Vector3.Dot(Vector3.Normalize(lights!.Lights[i].Dir), toEye) < 0;     // on the far side of the model
        for (int i = 0; i < lights!.Lights.Count && i < lightAt.Length; i++)
        {
            var (dir, power) = lights.Lights[i];
            if (dir.LengthSquared() < 1e-12f) continue;
            var q = Project(centre + LightRadius * Vector3.Normalize(dir));
            lightAt[i] = At(q);
            var colour = power > 0 ? LightColours[i] : off;
            o.Lines.Add(new OverlayLine([pc, q], (i == lights.Selected ? 2.2f : 1.4f) * s, Color.FromArgb(200, colour)));
        }
        if (ShowAxisHints) Gizmo(o, view, s);
        else gizmo = Rectangle.Empty;
        // the handles last: the chosen one on top
        for (int pass = 0; pass < 2; pass++)
            for (int i = 0; i < lights.Lights.Count && i < lightAt.Length; i++)
            {
                if (lightAt[i] is not { } at || (i == lights.Selected) != (pass == 1)) continue;
                var colour = lights.Lights[i].Power > 0 ? LightColours[i] : off;
                bool big = i == lights.Selected || i == hoverLight || i == dragLight;
                // a light behind the model: half seen through it, a little smaller
                if (Behind(i)) colour = Color.FromArgb(120, colour);
                o.Dots.Add(new OverlayDot(at, (big ? 9.5f : 7f) * (Behind(i) ? 0.8f : 1f) * s, colour, i == lights.Selected ? white : Color.FromArgb(Behind(i) ? 110 : 255, dark),
                                          (i == lights.Selected ? 2.5f : 1.5f) * s));
            }
        if (!inset.IsEmpty)
        {
            float x0 = inset.Left - 0.5f, y0 = inset.Top - 0.5f, x1 = inset.Right + 0.5f, y1 = inset.Bottom + 0.5f;
            o.InsetLines.Add(new OverlayLine([new(x0, y0, 0), new(x1, y0, 0), new(x1, y1, 0), new(x0, y1, 0), new(x0, y0, 0)], 1.5f * s, Color.FromArgb(120, 128, 140)));
        }
        return o;
    }

    /// <summary>The light whose handle is under pixel p (within 12 px), or -1.</summary>
    int HitLight(Point p)
    {
        if (lights is null) return -1;
        float best = 12 * DpiScale;
        int hit = -1;
        var m = new Vector2(p.X + 0.5f, p.Y + 0.5f);
        for (int i = 0; i < lightAt.Length; i++)
        {
            if (lightAt[i] is not { } q || inset.Contains((int)q.X, (int)q.Y)) continue;
            float d = Vector2.Distance(q, m);
            if (d < best || d <= best && lights.Selected == i) { best = d; hit = i; }
        }
        return hit;
    }

    /// <summary>A light's handle follows the pointer over the sphere of its handles (as the axis tip does).</summary>
    void DragLight(Point m)
    {
        if (lights is null || dragLight < 0 || dragLight >= lights.Lights.Count) return;
        var (o, d) = Ray(m.X + 0.5f, m.Y + 0.5f);
        var c = centre;
        float L = LightRadius;
        var (dirNow, power) = lights.Lights[dragLight];
        var tipNow = c + L * Vector3.Normalize(dirNow);
        var oc = o - c;
        float b = Vector3.Dot(oc, d), disc = b * b - (oc.LengthSquared() - L * L);
        Vector3 q;
        float t1 = -b - MathF.Sqrt(Math.Max(0, disc)), t2 = -b + MathF.Sqrt(Math.Max(0, disc));
        if (disc >= 0 && t2 > 0)
        {
            var q1 = o + Math.Max(0, t1) * d;
            var q2 = o + t2 * d;
            q = t1 > 0 && (q1 - tipNow).LengthSquared() <= (q2 - tipNow).LengthSquared() ? q1 : q2;
        }
        else
        {
            var closest = o + Math.Max(0, -b) * d;
            var away = closest - c;
            if (away.LengthSquared() < 1e-12f) return;
            q = c + L * Vector3.Normalize(away);
        }
        var dir = q - c;
        if (dir.LengthSquared() < 1e-12f) return;
        dir = Vector3.Normalize(dir);
        lights.Lights[dragLight] = (dir, power);
        RenderNow();
        LightDragged?.Invoke(dragLight, dir);
    }

    /// <summary>A point of the model in pixels of the view (x, y from the top left) and its NDC depth; NaN depth when
    /// it is behind the camera.</summary>
    Vector3 Project(Vector3 p)
    {
        var c = Vector4.Transform(new Vector4(p, 1), vp);
        if (c.W <= 1e-6f) return new Vector3(0, 0, float.NaN);
        return new Vector3((c.X / c.W + 1) * 0.5f * fw, (1 - c.Y / c.W) * 0.5f * fh, c.Z / c.W);
    }

    static Vector2? At(Vector3 q) => float.IsNaN(q.Z) ? null : new Vector2(q.X, q.Y);

    public Vector3 RingPoint(double deg) => arc.Pivot + RingRadius * arc.Direction(deg);

    Overlay BuildOverlay(Matrix4x4 view)
    {
        float s = DpiScale;
        var o = new Overlay();
        var a = Vector3.Normalize(arc.Axis);
        var p = arc.Pivot;
        float rho = RingRadius, L = AxisLength;
        var r0 = arc.R0;
        var b = Vector3.Cross(a, r0);
        Vector3 Ring(double deg)
        {
            double t = deg * Math.PI / 180;
            return p + rho * ((float)Math.Cos(t) * r0 + (float)Math.Sin(t) * b);
        }
        var grey = Color.FromArgb(175, 182, 194);
        var gold = Color.FromArgb(255, 210, 74);
        var cyan = Color.FromArgb(0, 200, 220);
        var ring = new Vector3[257];
        for (int i = 0; i <= 256; i++) ring[i] = Project(Ring(i * 360.0 / 256));
        o.Lines.Add(new OverlayLine(ring, 1.5f * s, grey));
        // where 0° is (the model's front, as far as the axis allows): a short tick outward
        o.Lines.Add(new OverlayLine([Project(p + rho * r0), Project(p + rho * 1.14f * r0)], 2f * s, grey));
        o.Lines.Add(new OverlayLine([Project(p - L * a), Project(p + L * a)], 2.5f * s, cyan));
        int n = Math.Max(2, (int)Math.Ceiling(arc.SpanDeg) + 1);
        var arcPts = new Vector3[n];
        for (int i = 0; i < n; i++) arcPts[i] = Project(Ring(arc.StartDeg + arc.SpanDeg * i / (n - 1)));
        var start = arcPts[0];
        var end = arcPts[^1];
        var pv = Project(p);
        var cam = Project(Ring(ScrubDeg));
        o.Lines.Add(new OverlayLine([pv, start], 1.2f * s, Color.FromArgb(150, gold)));
        o.Lines.Add(new OverlayLine([pv, end], 1.2f * s, Color.FromArgb(150, gold)));
        o.Lines.Add(new OverlayLine([pv, cam], 1.5f * s, Color.FromArgb(210, 255, 255, 255)));
        o.Lines.Add(new OverlayLine(arcPts, 4f * s, gold));
        var tip = Project(p + L * a);
        pivotAt = At(pv);
        tipAt = At(tip);
        startAt = At(start);
        endAt = At(end);
        scrubAt = At(cam);
        var dark = Color.FromArgb(20, 22, 26);
        var white = Color.FromArgb(250, 250, 250);
        float R(Grab g, float r) => (hover == g || grab == g ? 1.3f : 1f) * r * s;
        if (scrubAt is { } sc) o.Dots.Add(new OverlayDot(sc, 4.5f * s, white, dark, 1.5f * s));
        if (pivotAt is { } pa) o.Dots.Add(new OverlayDot(pa, 4.5f * s, white, dark, 1.5f * s));
        if (startAt is { } st) o.Dots.Add(new OverlayDot(st, R(Grab.Start, 7), Color.FromArgb(60, 200, 110), white, 1.5f * s));
        if (endAt is { } en) o.Dots.Add(new OverlayDot(en, R(Grab.End, 7), Color.FromArgb(240, 80, 70), white, 1.5f * s));
        if (tipAt is { } tp) o.Dots.Add(new OverlayDot(tp, R(Grab.Axis, 7), cyan, white, 1.5f * s));
        if (ShowAxisHints)
        {
            ModelAxes(o, p, pv, s);
            Gizmo(o, view, s);
        }
        else gizmo = Rectangle.Empty;
        if (!inset.IsEmpty)
        {
            float x0 = inset.Left - 0.5f, y0 = inset.Top - 0.5f, x1 = inset.Right + 0.5f, y1 = inset.Bottom + 0.5f;
            o.InsetLines.Add(new OverlayLine([new(x0, y0, 0), new(x1, y0, 0), new(x1, y1, 0), new(x0, y1, 0), new(x0, y0, 0)], 1.5f * s, Color.FromArgb(120, 128, 140)));
            // the pivot is the middle of the inset (the layer that stays where it is on the disc)
            float cx = inset.Left + inset.Width / 2f, cy = inset.Top + inset.Height / 2f, k = 6 * s;
            var mark = Color.FromArgb(150, gold);
            o.InsetLines.Add(new OverlayLine([new(cx - k, cy, 0), new(cx + k, cy, 0)], 1f * s, mark));
            o.InsetLines.Add(new OverlayLine([new(cx, cy - k, 0), new(cx, cy + k, 0)], 1f * s, mark));
        }
        return o;
    }

    static readonly Color AxisEdge = Color.FromArgb(18, 20, 24);
    static readonly (Vector3 Dir, Color Colour, char Letter)[] ModelAxesList =
        [(Vector3.UnitX, ModelScene.AxisX, 'X'), (Vector3.UnitY, ModelScene.AxisY, 'Y'), (Vector3.UnitZ, ModelScene.AxisZ, 'Z')];

    /// <summary>The model's X, Y, Z at the pivot, over everything (so that a pivot inside the body is seen): PivotAxisLength
    /// each way, the positive half plain, the negative half dashed, the letter past the positive end; a dark edge round
    /// every stroke keeps them seen on any colour of the model (the edges all first: where two axes cross, no edge cuts
    /// the other's colour).</summary>
    void ModelAxes(Overlay o, Vector3 p, Vector3 pv, float s)
    {
        if (float.IsNaN(pv.Z)) return;
        var c = new Vector2(pv.X, pv.Y);
        float len = PivotAxisLength, w = 2.2f * s, edge = w + 2.4f * s;
        var strokes = new List<(Vector2 A, Vector2 B, Color Colour, float Width)>();
        foreach (var (dir, colour, letter) in ModelAxesList)
        {
            if (At(Project(p + len * dir)) is { } tip)
            {
                strokes.Add((c, tip, colour, w));
                var along = tip - c;
                float n = along.Length();
                var away = n > 4 * s ? along / n : Vector2.Normalize(new Vector2(1, -1));
                Letter(strokes, letter, tip + away * 9.5f * s, 3.1f * s, 4.4f * s, colour, 1.8f * s);
            }
            if (At(Project(p - len * dir)) is { } back)
            {
                // dashes from the pivot outward, a dash every 8.5 px (scaled)
                float n = Vector2.Distance(c, back), dash = 5f * s, step = 8.5f * s;
                var u = n > 1e-3f ? (back - c) / n : Vector2.Zero;
                for (float a = 0; a < n; a += step)
                    strokes.Add((c + a * u, c + MathF.Min(n, a + dash) * u, Mix(colour, AxisEdge, 0.25f), 0.8f * w));
            }
        }
        foreach (var (a, b, _, width) in strokes) o.TopLine(a, b, width + (edge - w), AxisEdge);
        foreach (var (a, b, colour, width) in strokes) o.TopLine(a, b, width, colour);
    }

    /// <summary>A letter X, Y or Z as strokes, centred at `at`, half as wide as hw and half as tall as hh (pixels).</summary>
    static void Letter(List<(Vector2, Vector2, Color, float)> strokes, char letter, Vector2 at, float hw, float hh, Color colour, float width)
    {
        Vector2 P(float x, float y) => at + new Vector2(x * hw, y * hh);           // y down, as on the screen
        switch (letter)
        {
            case 'X':
                strokes.Add((P(-1, -1), P(1, 1), colour, width));
                strokes.Add((P(-1, 1), P(1, -1), colour, width));
                break;
            case 'Y':
                strokes.Add((P(-1, -1), P(0, 0.05f), colour, width));
                strokes.Add((P(1, -1), P(0, 0.05f), colour, width));
                strokes.Add((P(0, 0.05f), P(0, 1), colour, width));
                break;
            default:
                strokes.Add((P(-1, -1), P(1, -1), colour, width));
                strokes.Add((P(1, -1), P(-1, 1), colour, width));
                strokes.Add((P(-1, 1), P(1, 1), colour, width));
                break;
        }
    }

    static Color Mix(Color a, Color b, float k) =>
        Color.FromArgb((int)(a.R + (b.R - a.R) * k), (int)(a.G + (b.G - a.G) * k), (int)(a.B + (b.B - a.B) * k));

    /// <summary>The gizmo in the top right corner (top left when the inset would be in the way): where the model's +X,
    /// +Y, +Z point in this view (a lettered disc at each end, the negative ends as plain rings), those farther from the
    /// viewer drawn first. Only the view's turn counts, not where it looks from.</summary>
    void Gizmo(Overlay o, Matrix4x4 view, float s)
    {
        float R = 30 * s, endR = 8.5f * s, backR = 5.5f * s, half = R + endR + 3 * s;
        int margin = (int)Math.Round(10 * s), size = (int)MathF.Ceiling(2 * half);
        var box = new Rectangle(fw - margin - size, margin, size, size);
        if (!inset.IsEmpty && Rectangle.Inflate(inset, margin, margin).IntersectsWith(box)) box.X = margin;
        if (fw < 2 * size + 3 * margin || fh < size + 2 * margin || !inset.IsEmpty && Rectangle.Inflate(inset, margin, margin).IntersectsWith(box))
        {
            gizmo = Rectangle.Empty;
            return;
        }
        gizmo = box;
        var c = new Vector2(box.Left + box.Width / 2f, box.Top + box.Height / 2f);
        gizmoCentre = c;
        o.TopDot(new OverlayDot(c, half, Color.FromArgb(30, 255, 255, 255), default, 0));
        var back = Color.FromArgb(0x24, 0x28, 0x30);
        var ends = new List<(float Depth, int Axis, bool Plus)>();
        for (int i = 0; i < 3; i++)
        {
            var v = Vector3.TransformNormal(ModelAxesList[i].Dir, view);          // x right, y up, z toward the viewer
            gizmoEnds[i] = c + new Vector2(v.X, -v.Y) * R;
            ends.Add((v.Z, i, true));
            ends.Add((-v.Z, i, false));
        }
        var letters = new List<(Vector2, Vector2, Color, float)>();
        foreach (var (_, i, plus) in ends.OrderBy(e => e.Depth))
        {
            var colour = ModelAxesList[i].Colour;
            if (plus)
            {
                o.TopLine(c, gizmoEnds[i], 2.2f * s, colour);
                o.TopDot(new OverlayDot(gizmoEnds[i], endR, colour, default, 0));
                letters.Clear();
                Letter(letters, ModelAxesList[i].Letter, gizmoEnds[i], 2.9f * s, 4.1f * s, AxisEdge, 1.7f * s);
                foreach (var (a, b, col, width) in letters) o.TopLine(a, b, width, col);
            }
            else o.TopDot(new OverlayDot(2 * c - gizmoEnds[i], backR, Mix(colour, back, 0.6f), colour, 1.3f * s));
        }
    }

    // ---- the mouse --------------------------------------------------------------------------------------------------
    (Vector3 O, Vector3 D) Ray(float x, float y)
    {
        Matrix4x4.Invert(vp, out var inv);
        float nx = 2 * x / fw - 1, ny = 1 - 2 * y / fh;
        var a = Vector4.Transform(new Vector4(nx, ny, 0, 1), inv);
        var b = Vector4.Transform(new Vector4(nx, ny, 1, 1), inv);
        var A = new Vector3(a.X, a.Y, a.Z) / a.W;
        var B = new Vector3(b.X, b.Y, b.Z) / b.W;
        return (A, Vector3.Normalize(B - A));
    }

    Vector3 Unproject(float x, float y, float ndcZ)
    {
        Matrix4x4.Invert(vp, out var inv);
        var q = Vector4.Transform(new Vector4(2 * x / fw - 1, 1 - 2 * y / fh, ndcZ, 1), inv);
        return new Vector3(q.X, q.Y, q.Z) / q.W;
    }

    /// <summary>The surface point of the model under pixel `p` (depth read back from the frame drawn last), or null.</summary>
    internal Vector3? Pick(Point p)
    {
        if (mesh is null || inset.Contains(p) || p.X < 0 || p.Y < 0 || p.X >= fw || p.Y >= fh) return null;
        float z;
        if (gl is not null)
        {
            float d = gl.DepthAt(p.X, p.Y);
            if (d >= 0.9999999f) return null;
            z = 2 * d - 1;
        }
        else if (soft is not null && soft.W == fw && soft.H == fh)
        {
            z = soft.Depth[p.Y * soft.W + p.X];
            if (!float.IsFinite(z)) return null;
        }
        else return null;
        return Unproject(p.X + 0.5f, p.Y + 0.5f, z);
    }

    /// <summary>The pivot a click at pixel `p` gives: halfway between the first and the last place the line of sight
    /// through the pixel meets the parts shown (a ray cast on the CPU, DdMesh.Cast), the one place when it meets them
    /// once; and how many places. Null where it meets nothing, on the inset, or outside the view.</summary>
    internal (Vector3 Point, int Hits)? PickInside(Point p)
    {
        if (mesh is null || inset.Contains(p) || p.X < 0 || p.Y < 0 || p.X >= fw || p.Y >= fh) return null;
        var (o, d) = Ray(p.X + 0.5f, p.Y + 0.5f);
        long t0 = Stopwatch.GetTimestamp();
        var (hits, first, last) = mesh.Cast(o, d, visible);
        LastCastMs = Stopwatch.GetElapsedTime(t0).TotalMilliseconds;
        Note(CastMs, LastCastMs);
        if (hits == 0) return null;
        return (o + 0.5f * (first + last) * d, hits);
    }

    Grab HitTest(Point p)
    {
        float best = 11 * DpiScale;
        var hit = Grab.None;
        var m = new Vector2(p.X + 0.5f, p.Y + 0.5f);
        foreach (var (g, at) in new[] { (Grab.Start, startAt), (Grab.End, endAt), (Grab.Axis, tipAt) })
        {
            if (at is not { } q || inset.Contains((int)q.X, (int)q.Y)) continue;
            float d = Vector2.Distance(q, m);
            if (d < best) { best = d; hit = g; }
        }
        return hit;
    }

    protected override void OnMouseDown(MouseEventArgs e)
    {
        base.OnMouseDown(e);
        if (CanFocus && !Focused) Focus();                               // commits a number being typed elsewhere
        if (mesh is null || grab != Grab.None) return;
        last = downAt = e.Location;
        if (e.Button == MouseButtons.Left && lights is not null)
        {
            // 选光照: a light's handle is taken; anywhere else a drag turns the view
            int i = HitLight(e.Location);
            if (i >= 0)
            {
                grab = Grab.Light;
                dragLight = i;
                lights.Selected = i;
                RenderNow();
                LightPicked?.Invoke(i);
            }
            else grab = Grab.Pending;
        }
        else if (e.Button == MouseButtons.Left)
        {
            var h = HitTest(e.Location);
            grab = h != Grab.None ? h : Grab.Pending;
            if (h != Grab.None) RenderNow();
        }
        else if (e.Button is MouseButtons.Right or MouseButtons.Middle) grab = Grab.Pan;
        else return;
        Capture = true;
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        base.OnMouseMove(e);
        // the button state comes from what OnMouseDown saw (not from e.Button: messages sent by code carry none)
        int dx = e.X - last.X, dy = e.Y - last.Y;
        switch (grab)
        {
            case Grab.None when lights is not null:
                int hl = mesh is null ? -1 : HitLight(e.Location);
                if (hl != hoverLight)
                {
                    hoverLight = hl;
                    Cursor = hl < 0 ? Cursors.Default : Cursors.Hand;
                    RenderNow();
                }
                break;
            case Grab.Light:
                DragLight(e.Location);
                break;
            case Grab.None:
                var h = mesh is null ? Grab.None : HitTest(e.Location);
                if (h != hover)
                {
                    hover = h;
                    Cursor = h == Grab.None ? Cursors.Default : Cursors.Hand;
                    RenderNow();
                }
                break;
            case Grab.Pending:
                var drag = SystemInformation.DragSize;
                if (Math.Abs(e.X - downAt.X) * 2 > drag.Width || Math.Abs(e.Y - downAt.Y) * 2 > drag.Height)
                {
                    grab = Grab.Orbit;
                    Orbit(e.X - downAt.X, e.Y - downAt.Y);
                }
                break;
            case Grab.Orbit:
                Orbit(dx, dy);
                break;
            case Grab.Pan:
                Pan(dx, dy);
                break;
            case Grab.Axis:
                DragAxis(e.Location);
                break;
            case Grab.Start:
            case Grab.End:
                DragHandle(grab, e.Location);
                break;
        }
        last = e.Location;
    }

    protected override void OnMouseUp(MouseEventArgs e)
    {
        base.OnMouseUp(e);
        var was = grab;
        if (was == Grab.None) return;
        if (was == Grab.Pan && e.Button == MouseButtons.Left) return;    // another button let go: the drag goes on
        if (was != Grab.Pan && e.Button != MouseButtons.Left) return;
        grab = Grab.None;
        Capture = false;
        if (was == Grab.Light)
        {
            int i = dragLight;
            dragLight = -1;
            RenderNow();
            LightReleased?.Invoke(i);
            return;
        }
        // a click (the second of a double click as well): the pivot into the middle of the model under the pointer
        if (was == Grab.Pending && lights is null && PickInside(e.Location) is { } q)
        {
            arc = arc.WithPivot(q.Point);
            RenderNow();
            ArcEdited?.Invoke(arc);
            PivotPicked?.Invoke(q.Hits);
            return;
        }
        RenderNow();
    }

    protected override void OnMouseCaptureChanged(EventArgs e)
    {
        base.OnMouseCaptureChanged(e);
        if (!Capture && grab != Grab.None)
        {
            bool light = grab == Grab.Light;
            int i = dragLight;
            grab = Grab.None;
            dragLight = -1;
            RequestRedraw();
            if (light) LightReleased?.Invoke(i);
        }
    }

    protected override void OnMouseLeave(EventArgs e)
    {
        base.OnMouseLeave(e);
        if ((hover != Grab.None || hoverLight >= 0) && grab == Grab.None)
        {
            hover = Grab.None;
            hoverLight = -1;
            RequestRedraw();
        }
    }

    /// <summary>The wheel zooms the view, nothing else; over the inset it magnifies the inset (1 to 12 times, about the
    /// pivot in its middle).</summary>
    protected override void OnMouseWheel(MouseEventArgs e)
    {
        base.OnMouseWheel(e);
        if (e is HandledMouseEventArgs h) h.Handled = true;
        if (mesh is null) return;
        if (!inset.IsEmpty && inset.Contains(e.Location))
        {
            SetInsetZoom(insetZoom * MathF.Pow(1.15f, e.Delta / 120f));
            InsetZoomChanged?.Invoke(insetZoom);
            return;
        }
        dist = Math.Clamp(dist * MathF.Pow(0.88f, e.Delta / 120f), 0.15f * radius, 60f * radius);
        RenderNow();
    }

    /// <summary>A double click on the inset puts its magnification back to 1 (the whole model at every angle).</summary>
    protected override void OnMouseDoubleClick(MouseEventArgs e)
    {
        base.OnMouseDoubleClick(e);
        if (!inset.IsEmpty && inset.Contains(e.Location) && insetZoom != 1f)
        {
            SetInsetZoom(1f);
            InsetZoomChanged?.Invoke(insetZoom);
        }
    }

    float insetZoom = 1f;
    /// <summary>How many times the inset is magnified (the wheel over it, or 选弧线's 镜头远近 slider; 1: the whole model
    /// at every angle).</summary>
    public float InsetZoom => insetZoom;
    /// <summary>The wheel or a double click over the inset changed its magnification (the slider follows).</summary>
    public event Action<float>? InsetZoomChanged;

    /// <summary>The inset's magnification, 1 to 12.</summary>
    public void SetInsetZoom(float zoom)
    {
        float z = Math.Clamp(float.IsFinite(zoom) ? zoom : 1f, 1f, InsetZoomMost);
        if (z == insetZoom) return;
        insetZoom = z;
        RenderNow();
    }

    public const float InsetZoomMost = 12f;

    void Orbit(int dx, int dy)
    {
        yaw -= dx * 0.008f;
        pitch = Math.Clamp(pitch + dy * 0.008f, -1.5f, 1.5f);
        RenderNow();
    }

    void Pan(int dx, int dy)
    {
        var eye = Eye;
        var back = Vector3.Normalize(eye - target);
        var right = Vector3.Normalize(Vector3.Cross(Vector3.UnitY, back));
        var up = Vector3.Cross(back, right);
        float perPixel = 2 * dist * MathF.Tan(Fov / 2) / Math.Max(1, fh);
        target += (-dx * right + dy * up) * perPixel;
        RenderNow();
    }

    /// <summary>The axis tip follows the pointer over a sphere round the pivot (an arcball): the point of the sphere
    /// under the pointer nearer to where the tip was; past the sphere's edge, its edge.</summary>
    void DragAxis(Point m)
    {
        var (o, d) = Ray(m.X + 0.5f, m.Y + 0.5f);
        var c = arc.Pivot;
        float L = AxisLength;
        var tipNow = c + L * Vector3.Normalize(arc.Axis);
        var oc = o - c;
        float b = Vector3.Dot(oc, d), disc = b * b - (oc.LengthSquared() - L * L);
        Vector3 q;
        float t1 = -b - MathF.Sqrt(Math.Max(0, disc)), t2 = -b + MathF.Sqrt(Math.Max(0, disc));
        if (disc >= 0 && t2 > 0)
        {
            var q1 = o + Math.Max(0, t1) * d;
            var q2 = o + t2 * d;
            q = t1 > 0 && (q1 - tipNow).LengthSquared() <= (q2 - tipNow).LengthSquared() ? q1 : q2;
        }
        else
        {
            var closest = o + Math.Max(0, -b) * d;
            var away = closest - c;
            if (away.LengthSquared() < 1e-12f) return;
            q = c + L * Vector3.Normalize(away);
        }
        var axis = q - c;
        if (axis.LengthSquared() < 1e-12f) return;
        arc = arc.WithAxis(Vector3.Normalize(axis));
        RenderNow();
        ArcEdited?.Invoke(arc);
    }

    /// <summary>A ring handle: the angle where the pointer's ray meets the ring's plane (seen edge-on: the ring's
    /// nearest point on the screen), taken the way round nearest to where the handle was, to a tenth of a degree, kept
    /// 1°..90° from the other end.</summary>
    void DragHandle(Grab which, Point m)
    {
        var a = Vector3.Normalize(arc.Axis);
        var (o, d) = Ray(m.X + 0.5f, m.Y + 0.5f);
        double deg = double.NaN;
        float den = Vector3.Dot(d, a);
        if (MathF.Abs(den) > 0.12f)
        {
            float t = Vector3.Dot(arc.Pivot - o, a) / den;
            if (t > 0) deg = arc.AngleOf(o + t * d - arc.Pivot);
        }
        if (double.IsNaN(deg))
        {
            var mm = new Vector2(m.X + 0.5f, m.Y + 0.5f);
            float best = float.MaxValue;
            for (int i = 0; i < 720; i++)
            {
                var q = Project(RingPoint(i * 0.5));
                if (float.IsNaN(q.Z)) continue;
                float dd = Vector2.DistanceSquared(new Vector2(q.X, q.Y), mm);
                if (dd < best) { best = dd; deg = i * 0.5; }
            }
            if (double.IsNaN(deg)) return;
        }
        double prev = which == Grab.Start ? arc.StartDeg : arc.EndDeg;
        deg += 360.0 * Math.Round((prev - deg) / 360.0);
        deg = Math.Round(deg, 1);
        var next = which == Grab.Start ? arc.WithStart(deg) : arc.WithEnd(deg);
        if (next == arc) return;
        arc = next;
        RenderNow();
        ArcEdited?.Invoke(arc);
    }

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == 0x0200 && grab is Grab.Orbit or Grab.Pan or Grab.Axis or Grab.Start or Grab.End or Grab.Light)
        {
            long t0 = Stopwatch.GetTimestamp();
            base.WndProc(ref m);
            Note(MoveMs, Stopwatch.GetElapsedTime(t0).TotalMilliseconds);
            return;
        }
        base.WndProc(ref m);
    }

    // ---- for the self-test ------------------------------------------------------------------------------------------
    internal Vector2? PivotAt => pivotAt;
    internal Vector2? AxisTipAt => tipAt;
    internal Vector2? StartHandleAt => startAt;
    internal Vector2? EndHandleAt => endAt;
    internal Vector2? ScrubMarkAt => scrubAt;
    internal Rectangle InsetBounds => inset;
    internal (float Yaw, float Pitch, float Distance, Vector3 Target) ViewState => (yaw, pitch, dist, target);
    internal float ModelRadius => radius;
    internal Vector3 EyeAt => Eye;
    internal Rectangle GizmoBounds => gizmo;
    internal Vector2 GizmoCentre => gizmoCentre;
    /// <summary>Where the gizmo's +X, +Y, +Z ends are drawn (pixels of the view).</summary>
    internal IReadOnlyList<Vector2> GizmoEnds => gizmoEnds;
    /// <summary>The model's axes at the pivot and the corner gizmo drawn (the self-test compares frames with and
    /// without them).</summary>
    [System.ComponentModel.DesignerSerializationVisibility(System.ComponentModel.DesignerSerializationVisibility.Hidden)]
    internal bool ShowAxisHints { get; set; } = true;
    /// <summary>Milliseconds of the ray cast of each click on the model (the last one: LastCastMs).</summary>
    internal readonly List<double> CastMs = [];
    internal double LastCastMs { get; private set; } = double.NaN;

    internal Vector2? ScreenOf(Vector3 p) => At(Project(p));

    /// <summary>The frame drawn last, as a picture (from the frame buffer or the software buffer, never the screen).</summary>
    internal Bitmap Snapshot() => gl?.Capture() ?? soft?.Capture() ?? new Bitmap(Math.Max(1, fw), Math.Max(1, fh));
}
