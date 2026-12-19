# Rime in COSMIC's panel (docs/nixos/desktops.md §6, D10): cosmic-applet-rime, a libcosmic panel applet showing Gaming
# and Update, read from rimed over the system bus by the zbus-only crate rime-cosmic-model (model/), which
# checks.settings-quicksettings-cosmic runs alone against the fake rimed.
#
# passthru.panelDefaults puts the applet in the panel: share/cosmic/com.system76.CosmicPanel.Panel/v1/plugins_wings is
# cosmic-panel's own default (from its source, data/default_schema) with org.rimeos.CosmicAppletRime before the power
# applet. cosmic-config reads system defaults from $XDG_DATA_DIRS/cosmic (NixOS links /share/cosmic); nixpkgs'
# cosmic-panel installs none, so this is the only copy. It is a default: a user who already has a panel config (they
# changed the panel) keeps theirs and adds Rime in COSMIC Settings -> Desktop -> Panel -> Applets.
#
# passthru.theme { dark, light } is COSMIC's dark and light themes with those accents, as system defaults
# (docs/nixos/desktops.md §12.17): share/cosmic/com.system76.CosmicTheme.{Dark,Light}/v2/* (the built theme every COSMIC
# app reads) and com.system76.CosmicTheme.{Dark,Light}.Builder/v2/accent (what COSMIC Settings rebuilds the theme
# from). rime-cosmic-theme (theme/) sets the accent on the builder cosmic-settings ships and builds the theme with
# libcosmic's own ThemeBuilder: the same function, library and input COSMIC Settings uses when a person picks that
# accent, so the result is the theme COSMIC Settings would write for them. Every key is written (the accent reaches most
# of them: focus and selection colours), each replacing cosmic-settings' file where it is installed (hiPrio). The build
# fails if a key the shipped theme has is missing, if the accent or the mode is not the one asked for, and it logs
# which keys the accent changed and where a build of the unchanged builder already differs from the shipped theme.
{
  lib,
  rustPlatform,
  libcosmicAppHook,
  pkg-config,
  dbus,
  cosmic-panel,
  cosmic-settings,
  runCommand,
}:

let
  appletId = "org.rimeos.CosmicAppletRime";
  # The applet the Rime entry goes before in the panel's right wing (the session/power menu stays last).
  before = "com.system76.CosmicAppletPower";

  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./Cargo.toml
      ./Cargo.lock
      ./model
      ./applet
      ./theme
      ./data
    ];
  };

  cargoDeps = rustPlatform.fetchCargoVendor {
    inherit src;
    name = "cosmic-applet-rime-vendor";
    hash = "sha256-3FeOW6+uyg8AVhvSAYveowrPe70E3tTJEA9rNiIsbQc=";
  };

  panelDefaults =
    runCommand "rime-cosmic-panel-defaults"
      {
        schema = "${cosmic-panel.src}/data/default_schema";
        inherit appletId before;
      }
      ''
        d=$out/share/cosmic
        mkdir -p $d
        cp -r $schema/com.system76.CosmicPanel $schema/com.system76.CosmicPanel.Panel $d/
        chmod -R u+w $d
        f=$d/com.system76.CosmicPanel.Panel/v1/plugins_wings
        grep -F "\"$before\"" $f >/dev/null || {
          echo "cosmic-panel's default panel no longer lists $before:"; cat $f; exit 1; }
        sed -i "s/\"$before\"/\"$appletId\", \"$before\"/" $f
        grep -F "\"$appletId\", \"$before\"" $f >/dev/null
      '';
  # Build-time only: nothing of it reaches a system, only the files `theme` writes with it.
  themeTool = rustPlatform.buildRustPackage {
    pname = "rime-cosmic-theme";
    version = "1";
    inherit src cargoDeps;
    cargoBuildFlags = [ "-p" "rime-cosmic-theme" ];
    doCheck = false;
    meta.mainProgram = "rime-cosmic-theme";
  };

  theme =
    { dark, light }:
    runCommand "rime-cosmic-theme"
      {
        nativeBuildInputs = [ themeTool ];
        inherit dark light;
      }
      ''
        export HOME=$TMPDIR/home XDG_CONFIG_HOME=$TMPDIR/config XDG_DATA_DIRS=${cosmic-settings}/share
        mkdir -p $HOME $XDG_CONFIG_HOME
        rime-cosmic-theme $TMPDIR/gen "$dark" "$light"
        # diff exits 1 when the trees differ, which is expected here; 2 is trouble (pipefail).
        d() { diff -rq "$1" "$2" || [ $? = 1 ]; }
        keys() { d "$1" "$2" | sed -n 's|^Files .*/\([^/]*\) and .* differ$|\1|p' | sort | tr '\n' ' '; }
        for mode in Dark Light; do
          t=cosmic/com.system76.CosmicTheme.$mode/v2
          b=cosmic/com.system76.CosmicTheme.$mode.Builder/v2
          shipped=${cosmic-settings}/share/$t
          if [ $mode = Dark ]; then want=$dark is_dark=true; else want=$light is_dark=false; fi
          # Every key the shipped theme has is built (libcosmic also has keys the shipped theme predates).
          if [ -n "$(d $shipped $TMPDIR/gen/rime/$t | grep "^Only in $shipped" || true)" ]; then
            d $shipped $TMPDIR/gen/rime/$t >&2
            echo "$mode: the built theme lacks keys the shipped one has" >&2; exit 1
          fi
          grep -qx "$is_dark" $TMPDIR/gen/rime/$t/is_dark
          grep -qiF "base: \"''${want}FF\"," $TMPDIR/gen/rime/$t/accent
          grep -qF Some $TMPDIR/gen/rime/$b/accent
          # For the record: what the accent changes, and where the theme built from the shipped builder already
          # differs from the shipped theme.
          echo "$mode: the accent changes: $(keys $TMPDIR/gen/stock/$t $TMPDIR/gen/rime/$t)"
          echo "$mode: the shipped builder's own theme differs from the shipped theme in: $(keys $shipped $TMPDIR/gen/stock/$t)"
          mkdir -p $out/share/$t $out/share/$b
          cp $TMPDIR/gen/rime/$t/* $out/share/$t/
          cp $TMPDIR/gen/rime/$b/accent $out/share/$b/accent
        done
        # cosmic-settings' builders name no accent: the one written here is the only one.
        grep -qx None ${cosmic-settings}/share/cosmic/com.system76.CosmicTheme.Dark.Builder/v2/accent
        grep -qx None ${cosmic-settings}/share/cosmic/com.system76.CosmicTheme.Light.Builder/v2/accent
      '';
in
rustPlatform.buildRustPackage {
  pname = "cosmic-applet-rime";
  version = "1";
  inherit src cargoDeps;

  nativeBuildInputs = [
    pkg-config
    libcosmicAppHook
  ];
  buildInputs = [ dbus ];

  cargoBuildFlags = [
    "-p"
    "cosmic-applet-rime"
  ];
  # The model's tests need the fake rimed on a private bus: checks.settings-quicksettings-cosmic runs them.
  doCheck = false;

  postInstall = ''
    install -Dm0644 data/${appletId}.desktop $out/share/applications/${appletId}.desktop
  '';

  passthru = {
    inherit appletId panelDefaults theme themeTool;
  };

  meta = {
    description = "Rime's Gaming Mode and updates in COSMIC's panel";
    license = lib.licenses.mit;
    platforms = lib.platforms.linux;
    mainProgram = "cosmic-applet-rime";
  };
}
