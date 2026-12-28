# Rime's colours and fonts in the starting apps, for GTK and KDE alike.
#
# The three colours are the shell's defaults and the mixes are its surface roles (rime-shell src/theme/roles.js).
{ lib, pkgs, ... }:

let
  background = "121315";
  accent = "B2C8EC";
  text = "E3E2E6";

  # a·(1 − k) + b·k for each of the three channels, as the shell mixes its own.
  mix = a: b: k:
    let
      channel = hex: i: lib.fromHexString (builtins.substring (i * 2) 2 hex);
      mixed = i: builtins.floor (channel a i * (1 - k) + channel b i * k + 0.5);
    in
    lib.concatMapStrings (i: lib.fixedWidthString 2 "0" (lib.toHexString (mixed i))) [ 0 1 2 ];

  role = lib.mapAttrs (_: c: "#${c}") {
    inherit background accent text;
    raised = mix background text 0.05;
    overlay = mix background text 0.08;
    high = mix background text 0.12;
    selected = mix background accent 0.16;
    outline = mix background text 0.24;
    secondary = mix text background 0.28;
  };

  # libadwaita: every GTK 4 app here.
  gtk4 = pkgs.writeText "rime-gtk4.css" ''
    :root {
      --accent-bg-color: ${role.accent};
      --accent-fg-color: ${role.background};
      --accent-color: ${role.accent};
      --window-bg-color: ${role.background};
      --window-fg-color: ${role.text};
      --view-bg-color: ${role.background};
      --view-fg-color: ${role.text};
      --headerbar-bg-color: ${role.background};
      --headerbar-backdrop-color: ${role.background};
      --headerbar-fg-color: ${role.text};
      --sidebar-bg-color: ${role.raised};
      --sidebar-backdrop-color: ${role.raised};
      --sidebar-fg-color: ${role.text};
      --secondary-sidebar-bg-color: ${role.raised};
      --secondary-sidebar-backdrop-color: ${role.raised};
      --secondary-sidebar-fg-color: ${role.text};
      --card-bg-color: ${role.overlay};
      --card-fg-color: ${role.text};
      --dialog-bg-color: ${role.overlay};
      --dialog-fg-color: ${role.text};
      --popover-bg-color: ${role.high};
      --popover-fg-color: ${role.text};
      --overview-bg-color: ${role.raised};
      --overview-fg-color: ${role.text};
      --thumbnail-bg-color: ${role.high};
      --thumbnail-fg-color: ${role.text};
    }
  '';

  font = "Noto Sans 11";
  # No window buttons: the switcher closes apps, and the close button sits where a thumb reaches for the menu.
  buttons = "appmenu:";

  # GTK 3's Adwaita: Mail.
  gtk3 = pkgs.writeText "rime-gtk3.css" ''
    @define-color theme_bg_color ${role.background};
    @define-color theme_fg_color ${role.text};
    @define-color theme_base_color ${role.background};
    @define-color theme_text_color ${role.text};
    @define-color theme_selected_bg_color ${role.accent};
    @define-color theme_selected_fg_color ${role.background};
    @define-color borders ${role.outline};
    window, .background, stack, .view, list, scrolledwindow, viewport { background-color: ${role.background}; color: ${role.text}; }
    headerbar, .titlebar { background: ${role.background}; border-color: ${role.high}; box-shadow: none; }
    .frame > list, list.frame { background-color: ${role.overlay}; }
    entry { background: ${role.overlay}; color: ${role.text}; border-color: ${role.outline}; }
    entry:focus { border-color: ${role.accent}; box-shadow: inset 0 0 0 1px ${role.accent}; }
    selection, row:selected, .view:selected { background-color: ${role.accent}; color: ${role.background}; }
    button { background: ${role.high}; color: ${role.text}; border-color: transparent; box-shadow: none; text-shadow: none; }
    button.flat { background: transparent; }
    button.suggested-action { background: ${role.accent}; color: ${role.background}; }
    button.suggested-action label { color: ${role.background}; text-shadow: none; }
    popover.background, menu { background-color: ${role.high}; color: ${role.text}; }
  '';

  # KDE's apps take their colours from this file, not from the desktop's light or dark setting.
  kdeglobals = lib.generators.toINI { } (
    let
      # As r,g,b: Qt's own reader of this file, which the Qt 5 apps use, takes no other form.
      rgb = hex: lib.concatMapStringsSep "," (i: toString (lib.fromHexString (builtins.substring (1 + i * 2) 2 hex))) [ 0 1 2 ];
      colours = normal: alternate: lib.mapAttrs (_: rgb) {
        BackgroundNormal = normal;
        BackgroundAlternate = alternate;
        DecorationFocus = role.accent;
        DecorationHover = role.accent;
        ForegroundNormal = role.text;
        ForegroundInactive = role.secondary;
        ForegroundActive = role.accent;
        ForegroundLink = role.accent;
        ForegroundVisited = role.accent;
        ForegroundNegative = "#ff938c";
        ForegroundNeutral = "#ffc252";
        ForegroundPositive = "#78e9ab";
      };
    in
    {
      General.ColorScheme = "RimeMobile";
      General.Name = "Rime Mobile";
      General.font = "Noto Sans,11,-1,5,50,0,0,0,0,0";
      Icons.Theme = "breeze-dark";
      "Colors:Window" = colours role.background role.raised;
      "Colors:View" = colours role.background role.raised;
      "Colors:Header" = colours role.background role.raised;
      "Colors:Button" = colours role.high role.selected;
      "Colors:Tooltip" = colours role.high role.overlay;
      "Colors:Complementary" = colours role.background role.raised;
      "Colors:Selection" = colours role.accent role.accent // lib.mapAttrs (_: rgb) {
        ForegroundNormal = role.background;
        ForegroundInactive = role.background;
        ForegroundActive = role.background;
        ForegroundLink = role.background;
      };
    }
  );
in
{
  fonts = {
    packages = [ pkgs.noto-fonts pkgs.noto-fonts-color-emoji pkgs.jetbrains-mono ];
    # Without these NixOS answers "sans-serif", which is what the shell asks for, with DejaVu Sans.
    fontconfig.defaultFonts = {
      sansSerif = [ "Noto Sans" ];
      serif = [ "Noto Serif" ];
      monospace = [ "JetBrains Mono" ];
      emoji = [ "Noto Color Emoji" ];
    };
  };

  programs.dconf.profiles.user.databases = [
    {
      settings = {
        "org/gnome/desktop/interface" = {
          color-scheme = "prefer-dark";
          font-name = font;
          document-font-name = font;
          monospace-font-name = "JetBrains Mono 11";
        };
        "org/gnome/desktop/wm/preferences".button-layout = buttons;
        # Music draws its cover art blurred behind the whole window otherwise.
        "com/github/neithern/g4music".blur-mode = lib.gvariant.mkUint32 0;
      };
    }
  ];

  # Qt's Material style, for the Qt apps that are not KDE's (Maps). Not sessionVariables: those go through pam_env too,
  # which takes the # of a colour for a comment.
  environment.variables = {
    QT_QUICK_CONTROLS_MATERIAL_THEME = "Dark";
    QT_QUICK_CONTROLS_MATERIAL_ACCENT = role.accent;
    QT_QUICK_CONTROLS_MATERIAL_PRIMARY = role.background;
    QT_QUICK_CONTROLS_MATERIAL_BACKGROUND = role.background;
    QT_QUICK_CONTROLS_MATERIAL_FOREGROUND = role.text;
  };

  # GTK reads custom colours only from the user's own folder. These links appear at login where there is no file yet,
  # so a file the user puts there wins.
  systemd.user.tmpfiles.rules = [
    "L %h/.config/gtk-4.0/gtk.css - - - - ${gtk4}"
    "L %h/.config/gtk-3.0/gtk.css - - - - ${gtk3}"
  ];
  environment.etc = {
    # GTK 4 learns the desktop's settings from the portal alone. With no answer it falls back on this file, and without
    # the file on a PC's three window buttons.
    "xdg/gtk-4.0/settings.ini".text = ''
      [Settings]
      gtk-decoration-layout=${buttons}
      gtk-font-name=${font}
    '';
    # Mail is GTK 3, which has no light or dark setting to follow.
    "xdg/gtk-3.0/settings.ini".text = ''
      [Settings]
      gtk-application-prefer-dark-theme=1
      gtk-decoration-layout=${buttons}
      gtk-font-name=${font}
    '';
    "xdg/kdeglobals".text = kdeglobals;
  };
}
