// OpenGL through opengl32.dll + wglGetProcAddress, no package: the calls the 3D view needs.
// Function pointers: C# 9 delegate* unmanaged.
using System.Runtime.InteropServices;

namespace DiscDiffractStudio.Canvas;

internal static unsafe class GlWin
{
    [StructLayout(LayoutKind.Sequential)]
    public struct PFD
    {
        public ushort nSize, nVersion; public uint dwFlags;
        public byte iPixelType, cColorBits, cRedBits, cRedShift, cGreenBits, cGreenShift, cBlueBits, cBlueShift,
            cAlphaBits, cAlphaShift, cAccumBits, cAccumRedBits, cAccumGreenBits, cAccumBlueBits, cAccumAlphaBits,
            cDepthBits, cStencilBits, cAuxBuffers, iLayerType, bReserved;
        public uint dwLayerMask, dwVisibleMask, dwDamageMask;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct BITMAPINFOHEADER
    {
        public uint biSize; public int biWidth, biHeight; public ushort biPlanes, biBitCount;
        public uint biCompression, biSizeImage; public int biXPelsPerMeter, biYPelsPerMeter; public uint biClrUsed, biClrImportant;
    }

    public const uint PFD_DRAW_TO_WINDOW = 0x4, PFD_SUPPORT_OPENGL = 0x20, PFD_DOUBLEBUFFER = 0x1, PFD_GENERIC_FORMAT = 0x40,
                      PFD_GENERIC_ACCELERATED = 0x1000;

    [DllImport("user32.dll")] public static extern IntPtr GetDC(IntPtr hwnd);
    [DllImport("user32.dll")] public static extern int ReleaseDC(IntPtr hwnd, IntPtr hdc);
    [DllImport("gdi32.dll")] public static extern int ChoosePixelFormat(IntPtr hdc, ref PFD pfd);
    [DllImport("gdi32.dll")] public static extern int DescribePixelFormat(IntPtr hdc, int i, uint n, ref PFD pfd);
    [DllImport("gdi32.dll")] public static extern bool SetPixelFormat(IntPtr hdc, int i, ref PFD pfd);
    [DllImport("gdi32.dll")] public static extern bool SwapBuffers(IntPtr hdc);
    [DllImport("gdi32.dll")] public static extern int SetDIBitsToDevice(IntPtr hdc, int x, int y, uint w, uint h, int sx, int sy,
        uint start, uint lines, void* bits, ref BITMAPINFOHEADER bmi, uint usage);
    [DllImport("gdi32.dll")] public static extern int GdiFlush();
    [DllImport("opengl32.dll")] public static extern IntPtr wglCreateContext(IntPtr hdc);
    [DllImport("opengl32.dll")] public static extern bool wglMakeCurrent(IntPtr hdc, IntPtr ctx);
    [DllImport("opengl32.dll")] public static extern bool wglDeleteContext(IntPtr ctx);
    [DllImport("opengl32.dll")] public static extern IntPtr wglGetCurrentContext();
    [DllImport("opengl32.dll", CharSet = CharSet.Ansi, BestFitMapping = false)] public static extern IntPtr wglGetProcAddress(string name);
}

internal static unsafe class Gl
{
    public const uint COLOR_BUFFER_BIT = 0x4000, DEPTH_BUFFER_BIT = 0x100, DEPTH_TEST = 0x0B71, SCISSOR_TEST = 0x0C11, BLEND = 0x0BE2,
        LESS = 0x0201, LEQUAL = 0x0203, GREATER = 0x0204, ALWAYS = 0x0207, TRIANGLES = 4, UNSIGNED_INT = 0x1405, FLOAT = 0x1406,
        UNSIGNED_BYTE = 0x1401, TEXTURE_2D = 0x0DE1, RGBA = 0x1908, RGBA8 = 0x8058, BGRA = 0x80E1, DEPTH_COMPONENT = 0x1902,
        TEXTURE_MIN_FILTER = 0x2801, TEXTURE_MAG_FILTER = 0x2800, LINEAR = 0x2601, LINEAR_MIPMAP_LINEAR = 0x2703,
        TEXTURE_WRAP_S = 0x2802, TEXTURE_WRAP_T = 0x2803, REPEAT = 0x2901, TEXTURE0 = 0x84C0, ARRAY_BUFFER = 0x8892,
        ELEMENT_ARRAY_BUFFER = 0x8893, STATIC_DRAW = 0x88E4, STREAM_DRAW = 0x88E0, VERTEX_SHADER = 0x8B31,
        FRAGMENT_SHADER = 0x8B30, COMPILE_STATUS = 0x8B81, LINK_STATUS = 0x8B82, VENDOR = 0x1F00, RENDERER = 0x1F01,
        VERSION = 0x1F02, SHADING_LANGUAGE_VERSION = 0x8B8C, UNPACK_ALIGNMENT = 0x0CF5, PACK_ALIGNMENT = 0x0D05,
        FRAMEBUFFER = 0x8D40, READ_FRAMEBUFFER = 0x8CA8, DRAW_FRAMEBUFFER = 0x8CA9, RENDERBUFFER = 0x8D41,
        COLOR_ATTACHMENT0 = 0x8CE0, DEPTH_ATTACHMENT = 0x8D00, DEPTH_COMPONENT24 = 0x81A6, NEAREST = 0x2600,
        MAX_SAMPLES = 0x8D57, FRAMEBUFFER_COMPLETE = 0x8CD5, BACK = 0x0405, MAJOR_VERSION = 0x821B, MINOR_VERSION = 0x821C,
        SRC_ALPHA = 0x0302, ONE_MINUS_SRC_ALPHA = 0x0303, MAX_TEXTURE_SIZE = 0x0D33;

    public static delegate* unmanaged<uint, byte*> GetString;
    public static delegate* unmanaged<uint, int*, void> GetIntegerv;
    public static delegate* unmanaged<int, int, int, int, void> Viewport, Scissor;
    public static delegate* unmanaged<float, float, float, float, void> ClearColor;
    public static delegate* unmanaged<uint, void> Clear, Enable, Disable, DepthFunc, GenerateMipmap, ActiveTexture, UseProgram,
        CompileShader, LinkProgram, EnableVertexAttribArray, BindVertexArray, ReadBuffer, DeleteProgram, DeleteShader;
    public static delegate* unmanaged<byte, void> DepthMask;
    public static delegate* unmanaged<uint, uint, void> BlendFunc;
    public static delegate* unmanaged<uint, int, uint, void*, void> DrawElements;
    public static delegate* unmanaged<uint, int, int, void> DrawArrays;
    public static delegate* unmanaged<int, uint*, void> GenTextures, GenBuffers, GenVertexArrays, GenFramebuffers, GenRenderbuffers,
        DeleteTextures, DeleteBuffers, DeleteVertexArrays, DeleteFramebuffers, DeleteRenderbuffers;
    public static delegate* unmanaged<uint, uint, void> BindTexture, BindBuffer, AttachShader, BindFramebuffer, BindRenderbuffer;
    public static delegate* unmanaged<uint, int, int, int, int, int, uint, uint, void*, void> TexImage2D;
    public static delegate* unmanaged<uint, uint, int, void> TexParameteri;
    public static delegate* unmanaged<uint, int, void> PixelStorei;
    public static delegate* unmanaged<int, int, int, int, uint, uint, void*, void> ReadPixels;
    public static delegate* unmanaged<void> Finish;
    public static delegate* unmanaged<uint> GetError;
    public static delegate* unmanaged<uint, nint, void*, uint, void> BufferData;
    public static delegate* unmanaged<uint, int, uint, byte, int, void*, void> VertexAttribPointer;
    public static delegate* unmanaged<uint, uint> CreateShader;
    public static delegate* unmanaged<uint> CreateProgram;
    public static delegate* unmanaged<uint, int, byte**, int*, void> ShaderSource;
    public static delegate* unmanaged<uint, uint, int*, void> GetShaderiv, GetProgramiv;
    public static delegate* unmanaged<uint, int, int*, byte*, void> GetShaderInfoLog, GetProgramInfoLog;
    public static delegate* unmanaged<uint, byte*, int> GetUniformLocation;
    public static delegate* unmanaged<int, int, byte, float*, void> UniformMatrix4fv;
    public static delegate* unmanaged<int, float, float, void> Uniform2f;
    public static delegate* unmanaged<int, float, float, float, void> Uniform3f;
    public static delegate* unmanaged<int, float, float, float, float, void> Uniform4f;
    public static delegate* unmanaged<int, float, void> Uniform1f;
    public static delegate* unmanaged<int, int, void> Uniform1i;
    public static delegate* unmanaged<uint, int, uint, int, int, void> RenderbufferStorageMultisample;
    public static delegate* unmanaged<uint, uint, int, int, void> RenderbufferStorage;
    public static delegate* unmanaged<uint, uint, uint, uint, void> FramebufferRenderbuffer;
    public static delegate* unmanaged<uint, uint> CheckFramebufferStatus;
    public static delegate* unmanaged<int, int, int, int, int, int, int, int, uint, uint, void> BlitFramebuffer;
    public static delegate* unmanaged<int, int> SwapIntervalEXT;
    public static delegate* unmanaged<IntPtr, IntPtr, int*, IntPtr> CreateContextAttribsARB;

    static IntPtr lib;

    public static IntPtr P(string name)
    {
        IntPtr p = GlWin.wglGetProcAddress(name);
        long v = p.ToInt64();
        if (v is 0 or 1 or 2 or 3 or -1)
        {
            if (lib == IntPtr.Zero) lib = NativeLibrary.Load("opengl32.dll");
            NativeLibrary.TryGetExport(lib, name, out p);
        }
        return p;
    }

    /// <summary>The two WGL extensions: needs a (legacy) context current.</summary>
    public static void LoadWgl()
    {
        CreateContextAttribsARB = (delegate* unmanaged<IntPtr, IntPtr, int*, IntPtr>)P("wglCreateContextAttribsARB");
        SwapIntervalEXT = (delegate* unmanaged<int, int>)P("wglSwapIntervalEXT");
    }

    /// <summary>Every function the view uses; false (and the name) when one is missing.</summary>
    public static bool Load(out string missing)
    {
        missing = "";
        var all = new List<(string Name, IntPtr P)>();
        IntPtr Q(string name) { var p = P(name); all.Add((name, p)); return p; }
        GetString = (delegate* unmanaged<uint, byte*>)Q("glGetString");
        GetIntegerv = (delegate* unmanaged<uint, int*, void>)Q("glGetIntegerv");
        Viewport = (delegate* unmanaged<int, int, int, int, void>)Q("glViewport");
        Scissor = (delegate* unmanaged<int, int, int, int, void>)Q("glScissor");
        ClearColor = (delegate* unmanaged<float, float, float, float, void>)Q("glClearColor");
        Clear = (delegate* unmanaged<uint, void>)Q("glClear");
        Enable = (delegate* unmanaged<uint, void>)Q("glEnable");
        Disable = (delegate* unmanaged<uint, void>)Q("glDisable");
        DepthFunc = (delegate* unmanaged<uint, void>)Q("glDepthFunc");
        DepthMask = (delegate* unmanaged<byte, void>)Q("glDepthMask");
        BlendFunc = (delegate* unmanaged<uint, uint, void>)Q("glBlendFunc");
        GenerateMipmap = (delegate* unmanaged<uint, void>)Q("glGenerateMipmap");
        ActiveTexture = (delegate* unmanaged<uint, void>)Q("glActiveTexture");
        UseProgram = (delegate* unmanaged<uint, void>)Q("glUseProgram");
        DeleteProgram = (delegate* unmanaged<uint, void>)Q("glDeleteProgram");
        DeleteShader = (delegate* unmanaged<uint, void>)Q("glDeleteShader");
        CompileShader = (delegate* unmanaged<uint, void>)Q("glCompileShader");
        LinkProgram = (delegate* unmanaged<uint, void>)Q("glLinkProgram");
        EnableVertexAttribArray = (delegate* unmanaged<uint, void>)Q("glEnableVertexAttribArray");
        BindVertexArray = (delegate* unmanaged<uint, void>)Q("glBindVertexArray");
        ReadBuffer = (delegate* unmanaged<uint, void>)Q("glReadBuffer");
        DrawElements = (delegate* unmanaged<uint, int, uint, void*, void>)Q("glDrawElements");
        DrawArrays = (delegate* unmanaged<uint, int, int, void>)Q("glDrawArrays");
        GenTextures = (delegate* unmanaged<int, uint*, void>)Q("glGenTextures");
        GenBuffers = (delegate* unmanaged<int, uint*, void>)Q("glGenBuffers");
        GenVertexArrays = (delegate* unmanaged<int, uint*, void>)Q("glGenVertexArrays");
        GenFramebuffers = (delegate* unmanaged<int, uint*, void>)Q("glGenFramebuffers");
        GenRenderbuffers = (delegate* unmanaged<int, uint*, void>)Q("glGenRenderbuffers");
        DeleteTextures = (delegate* unmanaged<int, uint*, void>)Q("glDeleteTextures");
        DeleteBuffers = (delegate* unmanaged<int, uint*, void>)Q("glDeleteBuffers");
        DeleteVertexArrays = (delegate* unmanaged<int, uint*, void>)Q("glDeleteVertexArrays");
        DeleteFramebuffers = (delegate* unmanaged<int, uint*, void>)Q("glDeleteFramebuffers");
        DeleteRenderbuffers = (delegate* unmanaged<int, uint*, void>)Q("glDeleteRenderbuffers");
        BindTexture = (delegate* unmanaged<uint, uint, void>)Q("glBindTexture");
        BindBuffer = (delegate* unmanaged<uint, uint, void>)Q("glBindBuffer");
        AttachShader = (delegate* unmanaged<uint, uint, void>)Q("glAttachShader");
        BindFramebuffer = (delegate* unmanaged<uint, uint, void>)Q("glBindFramebuffer");
        BindRenderbuffer = (delegate* unmanaged<uint, uint, void>)Q("glBindRenderbuffer");
        TexImage2D = (delegate* unmanaged<uint, int, int, int, int, int, uint, uint, void*, void>)Q("glTexImage2D");
        TexParameteri = (delegate* unmanaged<uint, uint, int, void>)Q("glTexParameteri");
        PixelStorei = (delegate* unmanaged<uint, int, void>)Q("glPixelStorei");
        ReadPixels = (delegate* unmanaged<int, int, int, int, uint, uint, void*, void>)Q("glReadPixels");
        Finish = (delegate* unmanaged<void>)Q("glFinish");
        GetError = (delegate* unmanaged<uint>)Q("glGetError");
        BufferData = (delegate* unmanaged<uint, nint, void*, uint, void>)Q("glBufferData");
        VertexAttribPointer = (delegate* unmanaged<uint, int, uint, byte, int, void*, void>)Q("glVertexAttribPointer");
        CreateShader = (delegate* unmanaged<uint, uint>)Q("glCreateShader");
        CreateProgram = (delegate* unmanaged<uint>)Q("glCreateProgram");
        ShaderSource = (delegate* unmanaged<uint, int, byte**, int*, void>)Q("glShaderSource");
        GetShaderiv = (delegate* unmanaged<uint, uint, int*, void>)Q("glGetShaderiv");
        GetProgramiv = (delegate* unmanaged<uint, uint, int*, void>)Q("glGetProgramiv");
        GetShaderInfoLog = (delegate* unmanaged<uint, int, int*, byte*, void>)Q("glGetShaderInfoLog");
        GetProgramInfoLog = (delegate* unmanaged<uint, int, int*, byte*, void>)Q("glGetProgramInfoLog");
        GetUniformLocation = (delegate* unmanaged<uint, byte*, int>)Q("glGetUniformLocation");
        UniformMatrix4fv = (delegate* unmanaged<int, int, byte, float*, void>)Q("glUniformMatrix4fv");
        Uniform2f = (delegate* unmanaged<int, float, float, void>)Q("glUniform2f");
        Uniform3f = (delegate* unmanaged<int, float, float, float, void>)Q("glUniform3f");
        Uniform4f = (delegate* unmanaged<int, float, float, float, float, void>)Q("glUniform4f");
        Uniform1f = (delegate* unmanaged<int, float, void>)Q("glUniform1f");
        Uniform1i = (delegate* unmanaged<int, int, void>)Q("glUniform1i");
        RenderbufferStorageMultisample = (delegate* unmanaged<uint, int, uint, int, int, void>)Q("glRenderbufferStorageMultisample");
        RenderbufferStorage = (delegate* unmanaged<uint, uint, int, int, void>)Q("glRenderbufferStorage");
        FramebufferRenderbuffer = (delegate* unmanaged<uint, uint, uint, uint, void>)Q("glFramebufferRenderbuffer");
        CheckFramebufferStatus = (delegate* unmanaged<uint, uint>)Q("glCheckFramebufferStatus");
        BlitFramebuffer = (delegate* unmanaged<int, int, int, int, int, int, int, int, uint, uint, void>)Q("glBlitFramebuffer");
        foreach (var (name, p) in all)
            if (p == IntPtr.Zero) { missing = name; return false; }
        return true;
    }

    public static string Str(uint name)
    {
        byte* s = GetString(name);
        return s == null ? "" : Marshal.PtrToStringAnsi((IntPtr)s) ?? "";
    }

    public static uint Program(string vs, string fs)
    {
        uint Sh(uint kind, string src)
        {
            uint s = CreateShader(kind);
            byte[] b = System.Text.Encoding.ASCII.GetBytes(src);
            fixed (byte* p = b)
            {
                byte* pp = p;
                int len = b.Length;
                ShaderSource(s, 1, &pp, &len);
            }
            CompileShader(s);
            int ok;
            GetShaderiv(s, COMPILE_STATUS, &ok);
            if (ok == 0)
            {
                byte* log = stackalloc byte[4096];
                int n;
                GetShaderInfoLog(s, 4096, &n, log);
                throw new InvalidOperationException("shader: " + Marshal.PtrToStringAnsi((IntPtr)log, n));
            }
            return s;
        }
        uint prog = CreateProgram();
        uint v = Sh(VERTEX_SHADER, vs), f = Sh(FRAGMENT_SHADER, fs);
        AttachShader(prog, v);
        AttachShader(prog, f);
        LinkProgram(prog);
        DeleteShader(v);
        DeleteShader(f);
        int lk;
        GetProgramiv(prog, LINK_STATUS, &lk);
        if (lk == 0)
        {
            byte* log = stackalloc byte[4096];
            int n;
            GetProgramInfoLog(prog, 4096, &n, log);
            throw new InvalidOperationException("link: " + Marshal.PtrToStringAnsi((IntPtr)log, n));
        }
        return prog;
    }

    public static int Loc(uint prog, string name)
    {
        byte[] b = System.Text.Encoding.ASCII.GetBytes(name + "\0");
        fixed (byte* p = b) return GetUniformLocation(prog, p);
    }
}
