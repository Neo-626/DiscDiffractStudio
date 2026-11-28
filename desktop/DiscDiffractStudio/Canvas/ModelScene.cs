// What the 3D view of the 选弧线 window draws, shared by its two ways of drawing (OpenGL, ModelGlRenderer; the software
// rasteriser, ModelSoftRaster): the camera passes, the lights, and the overlay in pixels.
using System.Numerics;

namespace DiscDiffractStudio.Canvas;

/// <summary>Three lights and an ambient term, directions toward the lights in model coordinates; K = (key, fill,
/// rim, ambient). 选光照 adds a fourth light (L3, K3) and Toon: the surface drawn at its colour where it
/// gets at least ToonSplit of the lights' total and at Shadow times it elsewhere, as the engine's 贴图原色两档明暗 splits
/// it (the ambient term is not used then).</summary>
internal readonly record struct ModelLight(Vector3 L0, Vector3 L1, Vector3 L2, Vector4 K)
{
    public Vector3 L3 { get; init; }
    public float K3 { get; init; }
    public bool Toon { get; init; }
    public float Shadow { get; init; }
    /// <summary>The engine's toon.LIT_SPLIT.</summary>
    public const float ToonSplit = 0.35f;
}

/// <summary>One view of the model: its view-projection (System.Numerics, row vectors; NDC z in 0..1), where the
/// eye is (the normals are turned toward it), the lights, colour or grey.</summary>
internal readonly record struct ModelPass(Matrix4x4 ViewProj, Vector3 Eye, ModelLight Light, bool Grey);

internal static class ModelScene
{
    /// <summary>sRGB taken as a 2.2 power (textures to linear light and back) in both ways of drawing.</summary>
    public const float Gamma = 2.2f;
    /// <summary>Rec. 709 luminance of linear RGB (as the engine's adjust.LUMA): the grey the disc shows.</summary>
    public static readonly Vector3 Luma = new(0.2126f, 0.7152f, 0.0722f);

    /// <summary>The model's axes as the view marks them (at the pivot, in the corner gizmo, the words by the pivot's
    /// number boxes): X red, Y green, Z blue (the usual convention); none of them the cyan of the turning axis.</summary>
    public static readonly Color AxisX = Color.FromArgb(240, 64, 82), AxisY = Color.FromArgb(130, 214, 30), AxisZ = Color.FromArgb(48, 140, 255);

    /// <summary>The lights turn with the camera: a key light from upper left in front, a fill from the right, a rim
    /// light from behind and above, and ambient. right/up/back: the camera's axes (back points toward the viewer).</summary>
    public static ModelLight Rig(Vector3 right, Vector3 up, Vector3 back)
    {
        Vector3 W(float x, float y, float z) => Vector3.Normalize(right * x + up * y + back * z);
        return new ModelLight(W(-0.55f, 0.6f, 0.6f), W(0.85f, 0.05f, 0.35f), W(0.0f, 0.55f, -0.85f), new Vector4(0.78f, 0.32f, 0.42f, 0.2f));
    }

    /// <summary>选光照's lights (up to four: directions toward them in model coordinates, their brightness), the ambient
    /// light, and the two-level look: scaled so that the lights and the ambient light add up to the rig's 1.72 (the
    /// engine exposes its pictures by themselves; only the lights against each other count).</summary>
    public static ModelLight Custom(IReadOnlyList<(Vector3 Dir, float Power)> lights, float ambient, bool toon, float shadow)
    {
        var d = new Vector3[4];
        var k = new float[4];
        for (int i = 0; i < 4 && i < lights.Count; i++)
        {
            var (dir, power) = lights[i];
            if (power <= 0 || dir.LengthSquared() < 1e-12f) continue;
            d[i] = Vector3.Normalize(dir);
            k[i] = power;
        }
        float sum = k.Sum() + Math.Max(0, ambient);
        float scale = sum > 1e-9f ? 1.72f / sum : 0;
        return new ModelLight(d[0], d[1], d[2], new Vector4(k[0] * scale, k[1] * scale, k[2] * scale, Math.Max(0, ambient) * scale))
        {
            L3 = d[3], K3 = k[3] * scale, Toon = toon, Shadow = Math.Clamp(shadow, 0, 1),
        };
    }

    /// <summary>The lights for a camera at `eye` looking at `target` with `up`.</summary>
    public static ModelLight RigFor(Vector3 eye, Vector3 target, Vector3 up)
    {
        var back = Vector3.Normalize(eye - target);
        var right = Vector3.Cross(up, back);
        right = right.LengthSquared() > 1e-12f ? Vector3.Normalize(right) : Vector3.UnitX;
        return Rig(right, Vector3.Cross(back, right), back);
    }
}

/// <summary>A line of the overlay: points in pixels of the view (x, y from the top left) with their NDC depth z (NaN:
/// behind the camera, left out). Depth-tested lines are drawn plain where nothing of the model is in front of them and
/// faint (HiddenAlpha) where something is.</summary>
internal sealed class OverlayLine(Vector3[] points, float width, Color colour, float hiddenAlpha = 0.28f)
{
    public readonly Vector3[] Points = points;
    public readonly float Width = width;
    public readonly Color Colour = colour;
    public readonly float HiddenAlpha = hiddenAlpha;
}

/// <summary>A round marker (a handle) in pixels, drawn over everything of the main view.</summary>
internal readonly record struct OverlayDot(Vector2 At, float Radius, Color Fill, Color Rim, float RimWidth);

/// <summary>One thing of the overlay's top layer: a line (when Line is set) or a round marker.</summary>
internal readonly record struct OverlayItem(OverlayLine? Line, OverlayDot Dot);

/// <summary>What is drawn over the model: the main view's lines (depth-tested); then, without a depth test and in
/// their order, the top layer (the model's axes at the pivot, the corner gizmo: opaque lines in pixels, z unused, with
/// round ends, and round markers); then the dots (the handles, over everything); then — after the inset — the inset's
/// own lines (its frame).</summary>
internal sealed class Overlay
{
    public readonly List<OverlayLine> Lines = [];
    public readonly List<OverlayItem> Top = [];
    public readonly List<OverlayDot> Dots = [];
    public readonly List<OverlayLine> InsetLines = [];

    public void TopLine(Vector2 a, Vector2 b, float width, Color colour) =>
        Top.Add(new OverlayItem(new OverlayLine([new(a, 0), new(b, 0)], width, colour), default));

    public void TopDot(OverlayDot d) => Top.Add(new OverlayItem(null, d));
}

/// <summary>Everything one frame draws.</summary>
internal sealed class SceneFrame
{
    public int W, H;
    public ModelPass Main;
    public Rectangle Inset;                 // top-left origin; empty: no inset
    public ModelPass InsetPass;
    public IReadOnlyList<bool> Visible = [];
    public Overlay Overlay = new();
    public int Background = 0x242830, InsetBackground = 0x101010;    // the inset: pure grey (the disc shows brightness only)
    public bool HasMesh;
}
