# Rime's own icons for the phone's GTK apps. What it lacks comes from Adwaita.
{ stdenvNoCC, python3, librsvg, gtk4 }:

stdenvNoCC.mkDerivation {
  name = "rime-mobile-icons";
  dontUnpack = true;
  nativeBuildInputs = [ python3 librsvg gtk4 ];
  installPhase = ''
    theme=$out/share/icons/Rime
    mkdir -p $theme
    cp ${./index.theme} $theme/index.theme
    python3 ${./draw.py} $theme
    # The shell shows apps' icons too, through Qt, whose SVG reader ignores the cut.
    mkdir -p $theme/384x384/apps
    for icon in $theme/scalable/apps/*.svg; do
      rsvg-convert -w 384 -h 384 "$icon" -o "$theme/384x384/apps/$(basename "$icon" .svg).png"
      rm "$icon"
    done
    rmdir $theme/scalable/apps
    gtk4-update-icon-cache $theme
  '';
}
