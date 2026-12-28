# Pure Maps, with what it needs to open and to give directions before any map is downloaded.
{ pure-maps, libsForQt5 }:

pure-maps.overrideAttrs (old: {
  patches = (old.patches or [ ]) ++ [ ./phone.patch ]; # the back swipe, round header buttons and button rows that wrap
  # Its buttons draw with this QML module, which nixpkgs leaves out: without it no page opens.
  buildInputs = old.buildInputs ++ [ libsForQt5.qtgraphicaleffects ];

  # Online directions come from Stadia Maps by default, which refuses anyone without an account. OSRM's server is open.
  postPatch = (old.postPatch or "") + ''
    substituteInPlace poor/config.py --replace-fail '_default_router = "stadiamaps"' '_default_router = "osrm"'
    substituteInPlace poor/config.py --replace-fail '"basemap_light": ""' '"basemap_light": "night"'
    substituteInPlace routers/osrm.py --replace-fail 'URL = "http://' 'URL = "https://' --replace-fail 'URL_OPT = "http://' 'URL_OPT = "https://'
    # Its screens name it as the launcher does. Its About page keeps its own name.
    find qml -maxdepth 1 -name '*.qml' ! -name AboutPage.qml -exec sed -i '/^ \*/!s/Pure Maps/Maps/g' {} +
  '';

  # Its toolkit is Qt 5's own. Material can be given Rime's colours (nix/mobile/look.nix), and the "kde" theme reads the
  # rest, and the font, from the file KDE's apps use.
  qtWrapperArgs = (old.qtWrapperArgs or [ ]) ++ [
    "--set QT_QUICK_CONTROLS_STYLE Material"
    "--set QT_QPA_PLATFORMTHEME kde"
    "--set KDE_SESSION_VERSION 5"
  ];
})
