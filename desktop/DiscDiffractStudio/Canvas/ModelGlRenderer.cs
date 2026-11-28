// The 3D view drawn with OpenGL 4.x core (3.3 at least) on the control's own window (CS_OWNDC +
// wglCreateContextAttribsARB). Everything is drawn into frame buffers
// of its own (4x multisampled, resolved into a plain one that keeps the main view's depth for picking and is read back
// for pictures), then copied to the window: what the window shows never depends on the window being on a screen.
using System.Numerics;
using System.Runtime.InteropServices;
using DiscDiffractStudio.Model;

namespace DiscDiffractStudio.Canvas;

internal sealed unsafe class ModelGlRenderer : IDisposable
{
    readonly IntPtr hwnd;
    IntPtr hdc, ctx;
    public string Vendor { get; private set; } = "";
    public string Renderer { get; private set; } = "";
    public string Version { get; private set; } = "";
    public int Major { get; private set; }
    public int Minor { get; private set; }
    public int Samples { get; private set; }

    uint meshProg, lineProg;
    int uMvp, uEye, uL0, uL1, uL2, uK, uGrey, uTex, uHasTex, uFactor, uCut, lSize, uL3, uK3, uToon, uShadow;
    uint vao, ebo, lvao, lvbo;
    readonly uint[] vbos = new uint[3];
    uint[] textures = [];
    DdMesh? mesh;
    uint msFbo, msColour, msDepth, fbo, colour, depth;
    int fbW, fbH;
    float[] lineData = new float[4096];

    ModelGlRenderer(IntPtr hwnd) { this.hwnd = hwnd; }

    /// <summary>A context on the window, or null (and why) when only a legacy one is to be had (GDI Generic 1.1, a
    /// machine without a driver) or anything fails. forceGeneric: choose the GDI Generic pixel format on purpose (the
    /// self-test of the fallback).</summary>
    public static ModelGlRenderer? TryCreate(IntPtr hwnd, bool forceGeneric, out string why)
    {
        var r = new ModelGlRenderer(hwnd);
        try
        {
            r.Init(forceGeneric);
            why = "";
            return r;
        }
        catch (Exception e)                                              // whatever it was: the software view takes over
        {
            why = e.Message;
            r.Dispose();
            return null;
        }
    }

    void Init(bool forceGeneric)
    {
        hdc = GlWin.GetDC(hwnd);
        if (hdc == IntPtr.Zero) throw new InvalidOperationException("GetDC failed");
        var pfd = new GlWin.PFD
        {
            nSize = (ushort)sizeof(GlWin.PFD), nVersion = 1, dwFlags = GlWin.PFD_DRAW_TO_WINDOW | GlWin.PFD_SUPPORT_OPENGL | GlWin.PFD_DOUBLEBUFFER,
            cColorBits = 32, cAlphaBits = 8, cDepthBits = 24, cStencilBits = 8,
        };
        int pf = GlWin.ChoosePixelFormat(hdc, ref pfd);
        if (forceGeneric)
        {
            // what a machine without a GL driver (or a plain Remote Desktop session) gets: Microsoft's GDI Generic
            pf = 0;
            var d = new GlWin.PFD();
            int nf = GlWin.DescribePixelFormat(hdc, 1, (uint)sizeof(GlWin.PFD), ref d);
            for (int i = 1; i <= nf && pf == 0; i++)
            {
                GlWin.DescribePixelFormat(hdc, i, (uint)sizeof(GlWin.PFD), ref d);
                if ((d.dwFlags & 0x25) == 0x25 && (d.dwFlags & GlWin.PFD_GENERIC_FORMAT) != 0 && (d.dwFlags & GlWin.PFD_GENERIC_ACCELERATED) == 0
                    && d.cColorBits >= 24 && d.cDepthBits >= 16) { pf = i; pfd = d; }
            }
        }
        if (pf == 0 || !GlWin.SetPixelFormat(hdc, pf, ref pfd)) throw new InvalidOperationException("SetPixelFormat failed");
        IntPtr legacy = GlWin.wglCreateContext(hdc);
        if (legacy == IntPtr.Zero || !GlWin.wglMakeCurrent(hdc, legacy)) throw new InvalidOperationException("wglCreateContext failed");
        Gl.LoadWgl();
        string legacyText = "";
        {
            var gs = (delegate* unmanaged<uint, byte*>)Gl.P("glGetString");
            if (gs != null)
            {
                string S(uint n) { byte* p = gs(n); return p == null ? "" : Marshal.PtrToStringAnsi((IntPtr)p) ?? ""; }
                Vendor = S(Gl.VENDOR); Renderer = S(Gl.RENDERER); Version = S(Gl.VERSION);
                legacyText = $"{Vendor} / {Renderer} / {Version}";
            }
        }
        if (Gl.CreateContextAttribsARB != null)
        {
            int* at = stackalloc int[7];
            foreach (var (maj, min) in new[] { (4, 6), (4, 5), (4, 3), (4, 1), (4, 0), (3, 3) })
            {
                at[0] = 0x2091; at[1] = maj; at[2] = 0x2092; at[3] = min; at[4] = 0x9126; at[5] = 1; at[6] = 0;   // core profile
                ctx = Gl.CreateContextAttribsARB(hdc, IntPtr.Zero, at);
                if (ctx != IntPtr.Zero) break;
            }
        }
        if (ctx == IntPtr.Zero)
        {
            GlWin.wglMakeCurrent(IntPtr.Zero, IntPtr.Zero);
            GlWin.wglDeleteContext(legacy);
            throw new InvalidOperationException("only a legacy OpenGL context: " + legacyText);
        }
        GlWin.wglMakeCurrent(hdc, ctx);
        GlWin.wglDeleteContext(legacy);
        if (!Gl.Load(out string missing)) throw new InvalidOperationException("OpenGL function missing: " + missing);
        Gl.LoadWgl();
        Vendor = Gl.Str(Gl.VENDOR); Renderer = Gl.Str(Gl.RENDERER); Version = Gl.Str(Gl.VERSION);
        int v;
        Gl.GetIntegerv(Gl.MAJOR_VERSION, &v); Major = v;
        Gl.GetIntegerv(Gl.MINOR_VERSION, &v); Minor = v;
        if (Major < 3 || Major == 3 && Minor < 3) throw new InvalidOperationException($"OpenGL {Major}.{Minor} is too old: {Vendor} / {Renderer}");
        Gl.GetIntegerv(Gl.MAX_SAMPLES, &v);
        Samples = v >= 4 ? 4 : 0;
        if (Gl.SwapIntervalEXT != null) Gl.SwapIntervalEXT(0);              // never wait for the screen while dragging

        meshProg = Gl.Program(MeshVs, MeshFs);
        uMvp = Gl.Loc(meshProg, "uMvp"); uEye = Gl.Loc(meshProg, "uEye"); uL0 = Gl.Loc(meshProg, "uL0"); uL1 = Gl.Loc(meshProg, "uL1");
        uL2 = Gl.Loc(meshProg, "uL2"); uK = Gl.Loc(meshProg, "uK"); uGrey = Gl.Loc(meshProg, "uGrey"); uTex = Gl.Loc(meshProg, "uTex");
        uHasTex = Gl.Loc(meshProg, "uHasTex"); uFactor = Gl.Loc(meshProg, "uFactor"); uCut = Gl.Loc(meshProg, "uCut");
        uL3 = Gl.Loc(meshProg, "uL3"); uK3 = Gl.Loc(meshProg, "uK3"); uToon = Gl.Loc(meshProg, "uToon"); uShadow = Gl.Loc(meshProg, "uShadow");
        lineProg = Gl.Program(LineVs, LineFs);
        lSize = Gl.Loc(lineProg, "uSize");
        uint b;
        Gl.GenVertexArrays(1, &b); lvao = b;
        Gl.GenBuffers(1, &b); lvbo = b;
        Gl.BindVertexArray(lvao);
        Gl.BindBuffer(Gl.ARRAY_BUFFER, lvbo);
        Gl.VertexAttribPointer(0, 3, Gl.FLOAT, 0, 28, null);
        Gl.EnableVertexAttribArray(0);
        Gl.VertexAttribPointer(1, 4, Gl.FLOAT, 0, 28, (void*)12);
        Gl.EnableVertexAttribArray(1);
        Gl.BindVertexArray(0);
        uint err = Gl.GetError();
        if (err != 0) throw new InvalidOperationException($"OpenGL error 0x{err:X} while setting up");
    }

    const string MeshVs = @"#version 330 core
layout(location=0) in vec3 aPos; layout(location=1) in vec3 aNrm; layout(location=2) in vec2 aUv;
uniform mat4 uMvp; out vec3 vN; out vec2 vUv; out vec3 vP;
void main(){ gl_Position = uMvp * vec4(aPos, 1.0); vN = aNrm; vUv = aUv; vP = aPos; }";

    // base colour (texture in sRGB to linear, times the factor), the alpha cut, both sides lit (the normal turned
    // toward the eye), four lights and ambient (or two flat levels), then colour or its luminance, back to sRGB
    const string MeshFs = @"#version 330 core
in vec3 vN; in vec2 vUv; in vec3 vP;
uniform sampler2D uTex; uniform int uHasTex; uniform vec4 uFactor; uniform float uCut;
uniform vec3 uEye; uniform vec3 uL0; uniform vec3 uL1; uniform vec3 uL2; uniform vec4 uK; uniform int uGrey;
uniform vec3 uL3; uniform float uK3; uniform int uToon; uniform float uShadow;
out vec4 o;
void main(){
  vec4 t = uHasTex != 0 ? texture(uTex, vUv) : vec4(1.0);
  if (uCut >= 0.0 && t.a * uFactor.a < uCut) discard;
  vec3 c = pow(t.rgb, vec3(2.2)) * uFactor.rgb;
  vec3 v = normalize(uEye - vP);
  vec3 n = dot(vN, vN) > 1e-12 ? normalize(vN) : v;
  if (dot(n, v) < 0.0) n = -n;
  float l0 = max(dot(n, uL0), 0.0), l1 = max(dot(n, uL1), 0.0), l2 = max(dot(n, uL2), 0.0), l3 = max(dot(n, uL3), 0.0);
  float l = uK.w + uK.x * l0 + uK.y * l1 + uK.z * l2 + uK3 * l3;
  if (uToon != 0) {
    float top = uK.x + uK.y + uK.z + uK3;
    l = (top > 0.0 && uK.x * l0 + uK.y * l1 + uK.z * l2 + uK3 * l3 >= 0.35 * top) ? 1.0 : uShadow;
  }
  vec3 lit = c * l;
  if (uGrey != 0) lit = vec3(dot(lit, vec3(0.2126, 0.7152, 0.0722)));
  o = vec4(pow(clamp(lit, 0.0, 1.0), vec3(1.0 / 2.2)), 1.0);
}";

    const string LineVs = @"#version 330 core
layout(location=0) in vec3 aP; layout(location=1) in vec4 aC;
uniform vec2 uSize; out vec4 vC;
void main(){ gl_Position = vec4(aP.x * 2.0 / uSize.x - 1.0, 1.0 - aP.y * 2.0 / uSize.y, aP.z, 1.0); vC = aC; }";

    const string LineFs = @"#version 330 core
in vec4 vC; out vec4 o; void main(){ o = vC; }";

    void Current()
    {
        if (GlWin.wglGetCurrentContext() != ctx) GlWin.wglMakeCurrent(hdc, ctx);
    }

    /// <summary>The model's buffers and textures (those of a model before are freed).</summary>
    public void SetMesh(DdMesh m)
    {
        Current();
        FreeMesh();
        mesh = m;
        uint b;
        Gl.GenVertexArrays(1, &b); vao = b;
        Gl.BindVertexArray(vao);
        fixed (uint* p = vbos) Gl.GenBuffers(3, p);
        Upload(0, m.Positions, 3);
        Upload(1, m.Normals, 3);
        Upload(2, m.Uvs, 2);
        Gl.GenBuffers(1, &b); ebo = b;
        Gl.BindBuffer(Gl.ELEMENT_ARRAY_BUFFER, ebo);
        fixed (uint* p = m.Indices) Gl.BufferData(Gl.ELEMENT_ARRAY_BUFFER, (nint)m.Indices.Length * 4, p, Gl.STATIC_DRAW);
        Gl.BindVertexArray(0);
        textures = new uint[m.Textures.Length];
        if (textures.Length > 0) fixed (uint* t = textures) Gl.GenTextures(textures.Length, t);
        Gl.PixelStorei(Gl.UNPACK_ALIGNMENT, 4);
        for (int i = 0; i < textures.Length; i++)
        {
            var tx = m.Textures[i];
            Gl.BindTexture(Gl.TEXTURE_2D, textures[i]);
            fixed (byte* px = tx.Rgba) Gl.TexImage2D(Gl.TEXTURE_2D, 0, (int)Gl.RGBA8, tx.Width, tx.Height, 0, Gl.RGBA, Gl.UNSIGNED_BYTE, px);
            Gl.GenerateMipmap(Gl.TEXTURE_2D);
            Gl.TexParameteri(Gl.TEXTURE_2D, Gl.TEXTURE_MIN_FILTER, (int)Gl.LINEAR_MIPMAP_LINEAR);
            Gl.TexParameteri(Gl.TEXTURE_2D, Gl.TEXTURE_MAG_FILTER, (int)Gl.LINEAR);
            Gl.TexParameteri(Gl.TEXTURE_2D, Gl.TEXTURE_WRAP_S, (int)Gl.REPEAT);
            Gl.TexParameteri(Gl.TEXTURE_2D, Gl.TEXTURE_WRAP_T, (int)Gl.REPEAT);
        }
        Gl.BindTexture(Gl.TEXTURE_2D, 0);
        uint err = Gl.GetError();
        if (err != 0) throw new InvalidOperationException($"OpenGL error 0x{err:X} while loading the model");
    }

    void Upload(uint slot, float[] data, int size)
    {
        Gl.BindBuffer(Gl.ARRAY_BUFFER, vbos[slot]);
        fixed (float* p = data) Gl.BufferData(Gl.ARRAY_BUFFER, (nint)data.Length * 4, p, Gl.STATIC_DRAW);
        Gl.VertexAttribPointer(slot, size, Gl.FLOAT, 0, size * 4, null);
        Gl.EnableVertexAttribArray(slot);
    }

    void FreeMesh()
    {
        if (vao != 0) { uint v = vao; Gl.DeleteVertexArrays(1, &v); vao = 0; }
        if (vbos[0] != 0) { fixed (uint* p = vbos) Gl.DeleteBuffers(3, p); Array.Clear(vbos); }
        if (ebo != 0) { uint v = ebo; Gl.DeleteBuffers(1, &v); ebo = 0; }
        if (textures.Length > 0) { fixed (uint* t = textures) Gl.DeleteTextures(textures.Length, t); textures = []; }
        mesh = null;
    }

    void EnsureFbos(int w, int h)
    {
        if (fbo != 0 && fbW == w && fbH == h) return;
        uint v;
        if (fbo == 0)
        {
            Gl.GenFramebuffers(1, &v); fbo = v;
            Gl.GenRenderbuffers(1, &v); colour = v;
            Gl.GenRenderbuffers(1, &v); depth = v;
            if (Samples > 0)
            {
                Gl.GenFramebuffers(1, &v); msFbo = v;
                Gl.GenRenderbuffers(1, &v); msColour = v;
                Gl.GenRenderbuffers(1, &v); msDepth = v;
            }
        }
        Gl.BindRenderbuffer(Gl.RENDERBUFFER, colour); Gl.RenderbufferStorage(Gl.RENDERBUFFER, Gl.RGBA8, w, h);
        Gl.BindRenderbuffer(Gl.RENDERBUFFER, depth); Gl.RenderbufferStorage(Gl.RENDERBUFFER, Gl.DEPTH_COMPONENT24, w, h);
        Gl.BindFramebuffer(Gl.FRAMEBUFFER, fbo);
        Gl.FramebufferRenderbuffer(Gl.FRAMEBUFFER, Gl.COLOR_ATTACHMENT0, Gl.RENDERBUFFER, colour);
        Gl.FramebufferRenderbuffer(Gl.FRAMEBUFFER, Gl.DEPTH_ATTACHMENT, Gl.RENDERBUFFER, depth);
        if (Gl.CheckFramebufferStatus(Gl.FRAMEBUFFER) != Gl.FRAMEBUFFER_COMPLETE) throw new InvalidOperationException("frame buffer incomplete");
        if (Samples > 0)
        {
            Gl.BindRenderbuffer(Gl.RENDERBUFFER, msColour); Gl.RenderbufferStorageMultisample(Gl.RENDERBUFFER, Samples, Gl.RGBA8, w, h);
            Gl.BindRenderbuffer(Gl.RENDERBUFFER, msDepth); Gl.RenderbufferStorageMultisample(Gl.RENDERBUFFER, Samples, Gl.DEPTH_COMPONENT24, w, h);
            Gl.BindFramebuffer(Gl.FRAMEBUFFER, msFbo);
            Gl.FramebufferRenderbuffer(Gl.FRAMEBUFFER, Gl.COLOR_ATTACHMENT0, Gl.RENDERBUFFER, msColour);
            Gl.FramebufferRenderbuffer(Gl.FRAMEBUFFER, Gl.DEPTH_ATTACHMENT, Gl.RENDERBUFFER, msDepth);
            if (Gl.CheckFramebufferStatus(Gl.FRAMEBUFFER) != Gl.FRAMEBUFFER_COMPLETE)
            {
                // no multisampling then (one plain buffer)
                Samples = 0;
                Gl.BindFramebuffer(Gl.FRAMEBUFFER, 0);
            }
        }
        Gl.BindRenderbuffer(Gl.RENDERBUFFER, 0);
        fbW = w;
        fbH = h;
    }

    /// <summary>One frame, shown on the window. finish: wait for the GPU (timings that include its work).</summary>
    public void Render(SceneFrame f, bool finish)
    {
        Current();
        int w = Math.Max(1, f.W), h = Math.Max(1, f.H);
        EnsureFbos(w, h);
        uint target = Samples > 0 ? msFbo : fbo;
        Gl.BindFramebuffer(Gl.FRAMEBUFFER, target);
        Gl.Disable(Gl.SCISSOR_TEST);
        Gl.Viewport(0, 0, w, h);
        ClearColour(f.Background);
        Gl.DepthMask(1);
        Gl.Clear(Gl.COLOR_BUFFER_BIT | Gl.DEPTH_BUFFER_BIT);
        Gl.Enable(Gl.DEPTH_TEST);
        Gl.DepthFunc(Gl.LESS);
        Gl.Disable(Gl.BLEND);
        if (f.HasMesh && mesh is not null) DrawMesh(f.Main, f.Visible);
        if (Samples > 0)
        {
            // the main view's depth into the plain buffer: what a click on the model reads
            Gl.BindFramebuffer(Gl.READ_FRAMEBUFFER, msFbo);
            Gl.BindFramebuffer(Gl.DRAW_FRAMEBUFFER, fbo);
            Gl.BlitFramebuffer(0, 0, w, h, 0, 0, w, h, Gl.DEPTH_BUFFER_BIT, Gl.NEAREST);
            Gl.BindFramebuffer(Gl.FRAMEBUFFER, msFbo);
        }
        // the overlay of the main view: faint where the model is in front, plain elsewhere, the handles on top
        Gl.DepthMask(0);
        Gl.Enable(Gl.BLEND);
        Gl.BlendFunc(Gl.SRC_ALPHA, Gl.ONE_MINUS_SRC_ALPHA);
        int nHidden = 0, nShown = 0, nDots = 0, nInset = 0;
        BuildLines(f.Overlay, w, h, ref nHidden, ref nShown, ref nDots, ref nInset);
        Gl.UseProgram(lineProg);
        Gl.Uniform2f(lSize, w, h);
        Gl.BindVertexArray(lvao);
        Gl.DepthFunc(Gl.GREATER);
        if (nHidden > 0) Gl.DrawArrays(Gl.TRIANGLES, 0, nHidden);
        Gl.DepthFunc(Gl.LEQUAL);
        if (nShown > 0) Gl.DrawArrays(Gl.TRIANGLES, nHidden, nShown);
        Gl.Disable(Gl.DEPTH_TEST);
        // the top layer (the model's axes at the pivot, the gizmo), then the handles: over everything
        if (nDots > 0) Gl.DrawArrays(Gl.TRIANGLES, nHidden + nShown, nDots);
        Gl.BindVertexArray(0);
        // the inset: what the arc's camera sees, in grey
        if (f.HasMesh && mesh is not null && f.Inset.Width > 2 && f.Inset.Height > 2)
        {
            var r = f.Inset;
            int gy = h - r.Bottom;
            Gl.Enable(Gl.SCISSOR_TEST);
            Gl.Scissor(r.Left, gy, r.Width, r.Height);
            Gl.Viewport(r.Left, gy, r.Width, r.Height);
            ClearColour(f.InsetBackground);
            Gl.DepthMask(1);
            Gl.Clear(Gl.COLOR_BUFFER_BIT | Gl.DEPTH_BUFFER_BIT);
            Gl.Enable(Gl.DEPTH_TEST);
            Gl.DepthFunc(Gl.LESS);
            Gl.Disable(Gl.BLEND);
            DrawMesh(f.InsetPass, f.Visible);
            Gl.Disable(Gl.SCISSOR_TEST);
            Gl.Viewport(0, 0, w, h);
            if (nInset > 0)
            {
                Gl.Disable(Gl.DEPTH_TEST);
                Gl.Enable(Gl.BLEND);
                Gl.UseProgram(lineProg);
                Gl.BindVertexArray(lvao);
                Gl.DrawArrays(Gl.TRIANGLES, nHidden + nShown + nDots, nInset);
                Gl.BindVertexArray(0);
            }
        }
        Gl.Disable(Gl.SCISSOR_TEST);
        if (Samples > 0)
        {
            Gl.BindFramebuffer(Gl.READ_FRAMEBUFFER, msFbo);
            Gl.BindFramebuffer(Gl.DRAW_FRAMEBUFFER, fbo);
            Gl.BlitFramebuffer(0, 0, w, h, 0, 0, w, h, Gl.COLOR_BUFFER_BIT, Gl.NEAREST);
        }
        Gl.BindFramebuffer(Gl.READ_FRAMEBUFFER, fbo);
        Gl.BindFramebuffer(Gl.DRAW_FRAMEBUFFER, 0);
        Gl.BlitFramebuffer(0, 0, w, h, 0, 0, w, h, Gl.COLOR_BUFFER_BIT, Gl.NEAREST);
        Gl.BindFramebuffer(Gl.FRAMEBUFFER, 0);
        GlWin.SwapBuffers(hdc);
        if (finish) Gl.Finish();
    }

    static void ClearColour(int rgb) => Gl.ClearColor(((rgb >> 16) & 255) / 255f, ((rgb >> 8) & 255) / 255f, (rgb & 255) / 255f, 1);

    void DrawMesh(in ModelPass pass, IReadOnlyList<bool> visible)
    {
        var m = mesh!;
        Gl.UseProgram(meshProg);
        var mvp = pass.ViewProj;
        Gl.UniformMatrix4fv(uMvp, 1, 0, &mvp.M11);
        Gl.Uniform3f(uEye, pass.Eye.X, pass.Eye.Y, pass.Eye.Z);
        var L = pass.Light;
        Gl.Uniform3f(uL0, L.L0.X, L.L0.Y, L.L0.Z);
        Gl.Uniform3f(uL1, L.L1.X, L.L1.Y, L.L1.Z);
        Gl.Uniform3f(uL2, L.L2.X, L.L2.Y, L.L2.Z);
        Gl.Uniform4f(uK, L.K.X, L.K.Y, L.K.Z, L.K.W);
        Gl.Uniform3f(uL3, L.L3.X, L.L3.Y, L.L3.Z);
        Gl.Uniform1f(uK3, L.K3);
        Gl.Uniform1i(uToon, L.Toon ? 1 : 0);
        Gl.Uniform1f(uShadow, L.Shadow);
        Gl.Uniform1i(uGrey, pass.Grey ? 1 : 0);
        Gl.Uniform1i(uTex, 0);
        Gl.ActiveTexture(Gl.TEXTURE0);
        Gl.BindVertexArray(vao);
        for (int p = 0; p < m.Parts.Length; p++)
        {
            if (p < visible.Count && !visible[p]) continue;
            var part = m.Parts[p];
            if (part.IndexCount == 0) continue;
            bool has = part.TextureId >= 0 && part.TextureId < textures.Length;
            Gl.BindTexture(Gl.TEXTURE_2D, has ? textures[part.TextureId] : 0);
            Gl.Uniform1i(uHasTex, has ? 1 : 0);
            Gl.Uniform4f(uFactor, part.BaseColor.X, part.BaseColor.Y, part.BaseColor.Z, part.BaseColor.W);
            Gl.Uniform1f(uCut, part.CutAt);
            Gl.DrawElements(Gl.TRIANGLES, part.IndexCount, Gl.UNSIGNED_INT, (void*)((long)part.FirstIndex * 4));
        }
        Gl.BindVertexArray(0);
    }

    // ---- the overlay as triangles in pixels: x, y, z (NDC), r, g, b, a ------------------------------------------
    int used;

    void Put(float x, float y, float z, Color c, float alpha)
    {
        if (used + 7 > lineData.Length) Array.Resize(ref lineData, lineData.Length * 2);
        lineData[used++] = x; lineData[used++] = y; lineData[used++] = z;
        lineData[used++] = c.R / 255f; lineData[used++] = c.G / 255f; lineData[used++] = c.B / 255f; lineData[used++] = c.A / 255f * alpha;
    }

    int Line(OverlayLine l, float alpha, bool flat)
    {
        int before = used;
        float hw = l.Width * 0.5f;
        var p = l.Points;
        for (int i = 0; i + 1 < p.Length; i++)
        {
            var a = p[i];
            var b = p[i + 1];
            if (float.IsNaN(a.Z) || float.IsNaN(b.Z)) continue;
            float dx = b.X - a.X, dy = b.Y - a.Y, len = MathF.Sqrt(dx * dx + dy * dy);
            if (len < 1e-4f) continue;
            float nx = -dy / len * hw, ny = dx / len * hw;
            // a little toward the eye: a line lying on a surface counts as in front of it
            float za = flat ? 0 : a.Z - 1e-4f, zb = flat ? 0 : b.Z - 1e-4f;
            Put(a.X + nx, a.Y + ny, za, l.Colour, alpha); Put(a.X - nx, a.Y - ny, za, l.Colour, alpha); Put(b.X + nx, b.Y + ny, zb, l.Colour, alpha);
            Put(b.X + nx, b.Y + ny, zb, l.Colour, alpha); Put(a.X - nx, a.Y - ny, za, l.Colour, alpha); Put(b.X - nx, b.Y - ny, zb, l.Colour, alpha);
        }
        return (used - before) / 7;
    }

    void Disc(Vector2 c, float r, Color colour, int n = 28)
    {
        for (int i = 0; i < n; i++)
        {
            float a0 = MathF.Tau * i / n, a1 = MathF.Tau * (i + 1) / n;
            Put(c.X, c.Y, 0, colour, 1);
            Put(c.X + r * MathF.Cos(a0), c.Y + r * MathF.Sin(a0), 0, colour, 1);
            Put(c.X + r * MathF.Cos(a1), c.Y + r * MathF.Sin(a1), 0, colour, 1);
        }
    }

    void Dot(OverlayDot d)
    {
        if (d.RimWidth > 0) Disc(d.At, d.Radius + d.RimWidth, d.Rim);
        Disc(d.At, d.Radius, d.Fill);
    }

    void BuildLines(Overlay o, int w, int h, ref int nHidden, ref int nShown, ref int nDots, ref int nInset)
    {
        used = 0;
        foreach (var l in o.Lines) nHidden += Line(l, l.HiddenAlpha, flat: false);
        foreach (var l in o.Lines) nShown += Line(l, 1f, flat: false);
        int before = used;
        foreach (var item in o.Top)
        {
            if (item.Line is not { } l)
            {
                Dot(item.Dot);
                continue;
            }
            // opaque lines with round ends (the letters' strokes meet without gaps)
            Line(l, 1f, flat: true);
            float r = l.Width * 0.5f;
            int n = Math.Clamp((int)(r * 3), 6, 16);
            foreach (var p in l.Points)
                if (!float.IsNaN(p.Z)) Disc(new Vector2(p.X, p.Y), r, l.Colour, n);
        }
        foreach (var d in o.Dots) Dot(d);
        nDots = (used - before) / 7;
        foreach (var l in o.InsetLines) nInset += Line(l, 1f, flat: true);
        Gl.BindBuffer(Gl.ARRAY_BUFFER, lvbo);
        fixed (float* p = lineData) Gl.BufferData(Gl.ARRAY_BUFFER, (nint)used * 4, p, Gl.STREAM_DRAW);    // a new store each frame
        Gl.BindBuffer(Gl.ARRAY_BUFFER, 0);
    }

    // ---- reading back -----------------------------------------------------------------------------------------------
    /// <summary>The depth (0..1 window depth) of the main view at pixel (x, y) from the top left; 1 where there is no model.</summary>
    public float DepthAt(int x, int y)
    {
        if (fbo == 0 || x < 0 || y < 0 || x >= fbW || y >= fbH) return 1;
        Current();
        float d = 1;
        Gl.BindFramebuffer(Gl.READ_FRAMEBUFFER, fbo);
        Gl.PixelStorei(Gl.PACK_ALIGNMENT, 4);
        Gl.ReadPixels(x, fbH - 1 - y, 1, 1, Gl.DEPTH_COMPONENT, Gl.FLOAT, &d);
        Gl.BindFramebuffer(Gl.READ_FRAMEBUFFER, 0);
        return d;
    }

    /// <summary>The last frame as a picture (read from the frame buffer, not from the screen).</summary>
    public Bitmap Capture()
    {
        int w = Math.Max(1, fbW), h = Math.Max(1, fbH);
        var bmp = new Bitmap(w, h, System.Drawing.Imaging.PixelFormat.Format32bppRgb);
        if (fbo == 0) return bmp;
        Current();
        var buf = new byte[w * h * 4];
        Gl.BindFramebuffer(Gl.READ_FRAMEBUFFER, fbo);
        Gl.PixelStorei(Gl.PACK_ALIGNMENT, 4);
        fixed (byte* p = buf) Gl.ReadPixels(0, 0, w, h, Gl.BGRA, Gl.UNSIGNED_BYTE, p);
        Gl.BindFramebuffer(Gl.READ_FRAMEBUFFER, 0);
        var d = bmp.LockBits(new Rectangle(0, 0, w, h), System.Drawing.Imaging.ImageLockMode.WriteOnly, bmp.PixelFormat);
        for (int y = 0; y < h; y++) Marshal.Copy(buf, (h - 1 - y) * w * 4, d.Scan0 + y * d.Stride, w * 4);
        bmp.UnlockBits(d);
        return bmp;
    }

    public uint Error()
    {
        Current();
        return Gl.GetError();
    }

    public void Dispose()
    {
        if (ctx != IntPtr.Zero)
        {
            GlWin.wglMakeCurrent(IntPtr.Zero, IntPtr.Zero);
            GlWin.wglDeleteContext(ctx);                                  // every buffer and texture with it
            ctx = IntPtr.Zero;
        }
        if (hdc != IntPtr.Zero)
        {
            GlWin.ReleaseDC(hwnd, hdc);
            hdc = IntPtr.Zero;
        }
        mesh = null;
    }
}
