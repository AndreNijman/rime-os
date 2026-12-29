# Rime's colours and fonts in the starting apps, for GTK and KDE alike.
{ lib, pkgs, ... }:

let
  # The dark look. gtk4.css has it too, with the light one beside it: GTK 3 and KDE's apps cannot change with the
  # desktop's setting.
  role = {
    background = "#151515";
    card = "#222222";
    raised = "#343434";
    outline = "#4a4a4a";
    text = "#ffffff";
    secondary = "#a3a3a3";
    selected = "#ffffff";
    onSelected = "#151515";
  };

  # libadwaita: every GTK 4 app here.
  gtk4 = ./gtk4.css;

  font = "Figtree 12";
  # One file for each weight. The variable files draw a letter as pieces that overlap, and Qt leaves a small hole where
  # they meet (h, n, £). With both kinds installed Qt takes either.
  figtree = pkgs.runCommand "figtree-static-${pkgs.figtree.version}" { } ''
    mkdir -p $out/share/fonts/truetype
    cp ${pkgs.figtree}/share/fonts/truetype/*.ttf $out/share/fonts/truetype/
    rm $out/share/fonts/truetype/*\[wght\].ttf
  '';
  icons = "Rime"; # nix/pkgs/mobile-icons
  # No window buttons: the switcher closes apps, and the close button sits where a thumb reaches for the menu.
  buttons = "appmenu:";

  # GTK 3's Adwaita: Mail.
  gtk3 = pkgs.writeText "rime-gtk3.css" ''
    @define-color theme_bg_color ${role.background};
    @define-color theme_fg_color ${role.text};
    @define-color theme_base_color ${role.background};
    @define-color theme_text_color ${role.text};
    @define-color theme_selected_bg_color ${role.selected};
    @define-color theme_selected_fg_color ${role.onSelected};
    @define-color borders ${role.outline};
    window, .background, stack, .view, list, scrolledwindow, viewport { background-color: ${role.background}; color: ${role.text}; }
    headerbar, .titlebar { background: ${role.background}; border-color: transparent; box-shadow: none; padding: 0 12px; }
    .frame > list, list.frame { background-color: ${role.card}; }
    entry { background: ${role.card}; color: ${role.text}; border-color: transparent; border-radius: 999px; }
    entry:focus { border-color: ${role.selected}; box-shadow: inset 0 0 0 1px ${role.selected}; }
    selection, row:selected, .view:selected { background-color: ${role.selected}; color: ${role.onSelected}; }
    button { background: ${role.raised}; color: ${role.text}; border-color: transparent; border-radius: 999px; box-shadow: none; text-shadow: none; }
    button.flat { background: transparent; }
    button.suggested-action { background: ${role.selected}; color: ${role.onSelected}; }
    button.suggested-action label { color: ${role.onSelected}; text-shadow: none; }
    popover.background, menu { background-color: ${role.raised}; color: ${role.text}; }
  '';

  # KDE's apps take their colours from this file, not from the desktop's light or dark setting.
  kdeglobals = lib.generators.toINI { } (
    let
      # As r,g,b: Qt's own reader of this file, which the Qt 5 apps use, takes no other form.
      rgb = hex: lib.concatMapStringsSep "," (i: toString (lib.fromHexString (builtins.substring (1 + i * 2) 2 hex))) [ 0 1 2 ];
      colours = normal: alternate: lib.mapAttrs (_: rgb) {
        BackgroundNormal = normal;
        BackgroundAlternate = alternate;
        DecorationFocus = role.selected;
        DecorationHover = role.selected;
        ForegroundNormal = role.text;
        ForegroundInactive = role.secondary;
        ForegroundActive = role.selected;
        ForegroundLink = role.selected;
        ForegroundVisited = role.selected;
        ForegroundNegative = "#ff938c";
        ForegroundNeutral = "#ffc252";
        ForegroundPositive = "#78e9ab";
      };
    in
    {
      General.ColorScheme = "RimeMobile";
      General.Name = "Rime Mobile";
      General.font = "Figtree,12,-1,5,50,0,0,0,0,0";
      Icons.Theme = "breeze-dark";
      "Colors:Window" = colours role.background role.card;
      "Colors:View" = colours role.background role.card;
      "Colors:Header" = colours role.background role.card;
      "Colors:Button" = colours role.raised role.card;
      "Colors:Tooltip" = colours role.raised role.card;
      "Colors:Complementary" = colours role.background role.card;
      "Colors:Selection" = colours role.selected role.selected // lib.mapAttrs (_: rgb) {
        ForegroundNormal = role.onSelected;
        ForegroundInactive = role.onSelected;
        ForegroundActive = role.onSelected;
        ForegroundLink = role.onSelected;
      };
    }
  );
in
{
  fonts = {
    packages = [ figtree pkgs.noto-fonts pkgs.noto-fonts-color-emoji pkgs.jetbrains-mono ];
    # Without these NixOS answers "sans-serif", which is what the shell asks for, with DejaVu Sans.
    fontconfig.defaultFonts = {
      sansSerif = [ "Noto Sans" ];
      serif = [ "Noto Serif" ];
      monospace = [ "JetBrains Mono" ];
      emoji = [ "Noto Color Emoji" ];
    };
  };

  # NixOS makes these only beside an X server. Without one a GTK app reads every folder of hicolor's icons, more than 700,
  # twice before its first window.
  gtk.iconCache.enable = true;

  programs.dconf.profiles.user.databases = [
    {
      settings = {
        "org/gnome/desktop/interface" = {
          color-scheme = "prefer-dark";
          font-name = font;
          icon-theme = icons;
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
    QT_QUICK_CONTROLS_MATERIAL_ACCENT = role.selected;
    QT_QUICK_CONTROLS_MATERIAL_PRIMARY = role.background;
    QT_QUICK_CONTROLS_MATERIAL_BACKGROUND = role.background;
    QT_QUICK_CONTROLS_MATERIAL_FOREGROUND = role.text;
  };

  # GTK reads custom colours only from the user's own folder. These links appear at login where there is no file yet,
  # so a file the user puts there wins. They lead to a fixed place, so each new version of Rime brings its own look.
  systemd.user.tmpfiles.rules = [
    "L %h/.config/gtk-4.0/gtk.css - - - - /etc/xdg/rime-gtk/gtk4.css"
    "L %h/.config/gtk-3.0/gtk.css - - - - /etc/xdg/rime-gtk/gtk3.css"
  ];
  # The first versions linked to their own copy in the store, which a later version left in place.
  systemd.user.services.rime-gtk-old-links = {
    description = "Remove the links to an earlier version's look";
    wantedBy = [ "basic.target" ];
    before = [ "systemd-tmpfiles-setup.service" "basic.target" ];
    unitConfig.DefaultDependencies = false;
    serviceConfig.Type = "oneshot";
    script = ''
      for version in 3 4; do
        link="$HOME/.config/gtk-$version.0/gtk.css"
        case "$(readlink "$link")" in
          /nix/store/*-gtk"$version".css) rm "$link" ;;
        esac
      done
    '';
  };
  environment.etc = {
    # GTK 4 learns the desktop's settings from the portal alone. With no answer it falls back on this file, and without
    # the file on a PC's three window buttons.
    "xdg/gtk-4.0/settings.ini".text = ''
      [Settings]
      gtk-decoration-layout=${buttons}
      gtk-font-name=${font}
      gtk-icon-theme-name=${icons}
    '';
    # Mail is GTK 3, which has no light or dark setting to follow.
    "xdg/gtk-3.0/settings.ini".text = ''
      [Settings]
      gtk-application-prefer-dark-theme=1
      gtk-decoration-layout=${buttons}
      gtk-font-name=${font}
      gtk-icon-theme-name=${icons}
    '';
    "xdg/kdeglobals".text = kdeglobals;
    "xdg/rime-gtk/gtk4.css".source = gtk4;
    "xdg/rime-gtk/gtk3.css".source = gtk3;
  };
}
