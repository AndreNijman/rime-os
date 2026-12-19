# Rime's look as the other desktops take it (docs/nixos/desktops.md §12.17): one place, read by the desktops' defaults
# (nix/desktops/default.nix), by checks.desktops-eval and by checks.desktops-look-*. Pure data, no pkgs.
#
# Each value is what Rime's own sessions already use, never a new choice:
#
#   accent       Rime Blue, read from the brand palette (files/branding/ridge/src/palette.json, rime_blue): the colour of
#                the Origin mark in the greeter and Rime Shell (checks.desktops-eval compares the three).
#   accentLight  Rime Blue Deep (palette.json rime_blue_deep): the brand's accent on a light ground (docs/branding.md),
#                for a desktop's light theme.
#   colorScheme  dark: the GNOME colour-scheme key Rime's sessions default to (nix/modules/desktop.nix, the dconf default).
#   gnomeAccent  GNOME's accent: one of a fixed set (org.gnome.desktop.interface accent-color, GNOME 50), so the member
#                libadwaita itself picks for Rime Blue (adw_accent_color_nearest_from_rgba: OKLCH hue 231.7, above its
#                230 degree line between teal and blue). It is what a libadwaita app shows in Plasma and COSMIC, which
#                hand it Rime Blue through the portal.
#   cursor       the cursor theme and size Rime's Hyprland session exports (files/desktop/hypr/rime/session.lua; labwc's
#                environment has the same size).
#   wallpaper    the image Rime Shell and the greeter show (nix/modules/desktop.nix installs it).
let
  palette = builtins.fromJSON (builtins.readFile ../../files/branding/ridge/src/palette.json);

  digits = {
    "0" = 0; "1" = 1; "2" = 2; "3" = 3; "4" = 4; "5" = 5; "6" = 6; "7" = 7; "8" = 8; "9" = 9;
    a = 10; b = 11; c = 12; d = 13; e = 14; f = 15;
  };
  # "#91C2DC" -> [ 145 194 220 ]; anything but six hex digits after a # fails evaluation.
  rgb =
    hex:
    let
      h = builtins.match "#([0-9a-fA-F]{2})([0-9a-fA-F]{2})([0-9a-fA-F]{2})" hex;
      lower = builtins.replaceStrings [ "A" "B" "C" "D" "E" "F" ] [ "a" "b" "c" "d" "e" "f" ];
      digit = s: i: digits.${lower (builtins.substring i 1 s)};
      byte = s: digit s 0 * 16 + digit s 1;
    in
    if h == null then throw "look.nix: ${hex} is not #RRGGBB" else map byte h;
in
rec {
  accent = palette.rime_blue;
  accentLight = palette.rime_blue_deep;
  accentRgb = rgb accent;
  accentLightRgb = rgb accentLight;
  colorScheme = "prefer-dark";
  gnomeAccent = "blue";
  cursor = {
    theme = "Adwaita";
    size = 24;
  };
  wallpaper = "/run/current-system/sw/share/backgrounds/rime/default.jpg";
}
