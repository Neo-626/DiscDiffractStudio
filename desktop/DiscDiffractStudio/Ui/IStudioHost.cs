namespace DiscDiffractStudio.Ui;

/// <summary>What the dialogs and the material shelf get from the main window (MainForm implements it).
/// Everything here is used on the window's thread.</summary>
public interface IStudioHost
{
    /// <summary>The owner for dialogs and message boxes.</summary>
    IWin32Window Window { get; }

    /// <summary>The project open now (it can be another one after 打开/新建: look it up again rather than keeping it).</summary>
    Model.HoloDocument Document { get; }

    /// <summary>The Python engine (never null: when it cannot start, its calls end with an EngineError saying why).</summary>
    Engine.EngineClient Engine { get; }

    /// <summary>Persisted in %APPDATA%\DiscDiffractStudio\settings.json: Recent; LastTurn (StudioSettings.SourceKey(source)
    /// -> 0/90/180/270, the 画面方向 last chosen for a material); Save().</summary>
    StudioSettings Settings { get; }

    /// <summary>The selected object (index into Document's objects), or null.</summary>
    int? Selected { get; }

    void Select(int? index);

    /// <summary>A new project worked out elsewhere (the engine's answer to add_object, set_calibration): one
    /// undo step; the selection is kept, or set to `select`; everything is shown again; `notice` goes to the status bar.</summary>
    void ApplyProject(System.Text.Json.Nodes.JsonObject project, string? notice = null, int? select = null);

    void SetStatus(string text);

    /// <summary>Asks to save unsaved changes (是/否/取消; a project never saved asks where): `why` is said in the
    /// question. False when the user cancelled (or saving failed); true otherwise, also when nothing needed saving.</summary>
    bool SaveFirst(string why);
}

/// <summary>A material on the shelf: Source is a path string or a JSON array of paths (a sequence of pictures).</summary>
public sealed record MaterialRef(System.Text.Json.Nodes.JsonNode Source, string Name, string Kind, int Frames, int Width, int Height);
