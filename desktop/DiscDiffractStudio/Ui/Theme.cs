namespace DiscDiffractStudio.Ui;

/// <summary>Colours and fonts.</summary>
public static class Theme
{
    /// <summary>Only when HOLO_TEST_SCALE is set (e.g. 1.5): the window drawn as Windows draws it at 150 %
    /// screen scaling, on a screen at 100 %: the fonts and every size written for 96 DPI times the factor.
    /// 1 when the variable is not set. Declared first: the fonts below use it.</summary>
    public static readonly float TestScale = ReadTestScale();

    static float ReadTestScale()
    {
        string? s = Environment.GetEnvironmentVariable("HOLO_TEST_SCALE");
        return float.TryParse(s, System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out float k)
               && k >= 1f && k <= 3f ? k : 1f;
    }

    /// <summary>The DPI a control is drawn for (its screen's, times TestScale).</summary>
    public static float Dpi(Control c) => (c.IsHandleCreated ? c.DeviceDpi : 96) * TestScale;

    static Color Hex(int rgb) => Color.FromArgb(255, (rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF);

    // window
    public static readonly Color Window = Hex(0xF4F7FB);          // the gaps around the panels
    public static readonly Color Card = Hex(0xFFFFFF);            // menu, button row, list, section bodies
    public static readonly Color Inspector = Hex(0xF4F6F9);
    public static readonly Color SectionHeader = Hex(0xE7EBF1);
    public static readonly Color SectionText = Hex(0x28313F);
    public static readonly Color LayerName = Hex(0x374456);
    public static readonly Color Muted = Hex(0x708090);           // SlateGray: captions, hints
    public static readonly Color Primary = Hex(0x256ED2);         // the one blue button
    public static readonly Color PrimaryOff = Hex(0xA8C3EA);

    // the disc
    public static readonly Color CanvasBack = Hex(0xEBEFF4);
    public static readonly Color DiscBody = Hex(0xD5DCE6);
    public static readonly Color DiscEdge = Hex(0x98A5B8);
    public static readonly Color Ring = Hex(0x262A33);            // dark, so that grey pictures show as on the disc
    public static readonly Color Selection = Hex(0x2D86E5);
    public static readonly Color Arrow = Hex(0x009BAA);
    public static readonly Color Outline = Hex(0xCFD5DE);
    public static readonly Color SlotBox = Hex(0x6C7482);
    public static readonly Color SlotText = Hex(0x8F97A5);
    public static readonly Color Guide = Hex(0x9AA3B1);
    public static readonly Color OverlayText = Hex(0x56606E);
    public static readonly Color Error = Hex(0xD64545);           // an object with an error: its outline
    public static readonly Color Crop = Hex(0xFFD24A);            // the crop frame and its handles
    public static readonly Color CropEdge = Hex(0x3A3000);

    // the hint list: a drawn dot per row: red must be changed, orange spoils the picture, grey minor or
    // never burned, green all checks passed
    public static readonly Color DotRed = Hex(0xD93025);
    public static readonly Color DotOrange = Hex(0xE8710A);
    public static readonly Color DotGrey = Hex(0x9AA3AE);
    public static readonly Color DotGreen = Hex(0x1E8E3E);
    public static readonly Color Text = Hex(0x26303D);
    public static readonly Color PreviewBack = Hex(0x1D2027);

    public const string FontName = "Microsoft YaHei UI";
    public static readonly Font Main = new(FontName, 9.5f * TestScale);
    public static readonly Font Bold = new(FontName, 9.5f * TestScale, FontStyle.Bold);
    public static readonly Font Small = new(FontName, 9f * TestScale);
    public static readonly Font Dialog = new(FontName, 10f * TestScale);
}
