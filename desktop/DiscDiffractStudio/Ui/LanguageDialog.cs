namespace DiscDiffractStudio.Ui;

/// <summary>The language, chosen at the first start: English or 简体中文, in both languages.
/// 帮助 → Language… shows it again; the choice is kept in the settings and takes effect at the next start.</summary>
internal sealed class LanguageDialog : Form
{
    readonly RadioButton english, chinese;

    public string Choice => english.Checked ? "en" : "zh";

    public LanguageDialog(string? current)
    {
        Text = "Disc Diffraction Studio";
        FormBorderStyle = FormBorderStyle.FixedDialog;
        MaximizeBox = MinimizeBox = false;
        StartPosition = FormStartPosition.CenterScreen;
        AutoScaleMode = AutoScaleMode.Dpi;
        Font = Theme.Main;
        BackColor = Theme.Card;
        AutoSize = true;
        AutoSizeMode = AutoSizeMode.GrowAndShrink;
        Padding = new Padding(22, 18, 22, 16);
        var stack = new FlowLayoutPanel { FlowDirection = FlowDirection.TopDown, AutoSize = true, WrapContents = false, BackColor = Theme.Card };
        stack.Controls.Add(new Label { Text = "Choose the language / 选择语言", AutoSize = true, Font = Theme.Bold, Margin = new Padding(0, 0, 0, 10) });
        english = new RadioButton { Text = "English", AutoSize = true, Margin = new Padding(2, 2, 0, 4) };
        chinese = new RadioButton { Text = "简体中文", AutoSize = true, Margin = new Padding(2, 2, 0, 12) };
        (current == "zh" ? chinese : english).Checked = true;
        stack.Controls.Add(english);
        stack.Controls.Add(chinese);
        var ok = new Button { Text = "Continue / 继续", AutoSize = true, MinimumSize = new Size(120, 32), DialogResult = DialogResult.OK };
        stack.Controls.Add(ok);
        Controls.Add(stack);
        AcceptButton = ok;
    }

    /// <summary>Ask, and keep the answer in the settings. Returns "en" or "zh".</summary>
    public static string Ask(StudioSettings settings, IWin32Window? owner = null)
    {
        using var dlg = new LanguageDialog(settings.Language);
        if ((owner is null ? dlg.ShowDialog() : dlg.ShowDialog(owner)) == DialogResult.OK || settings.Language is null)
        {
            settings.Language = dlg.Choice;
            settings.Save();
        }
        return settings.Language ?? dlg.Choice;
    }
}
