# OSM Scout Server, as nixpkgs has it plus what it takes to build and to answer a route.
{ osmscout-server, valhalla, libsodium, jq }:

(osmscout-server.override {
  osrm-backend = null; # does not build in this nixpkgs, and nothing in the server uses it
}).overrideAttrs (old: {
  patches = (old.patches or [ ]) ++ [ ./phone.patch ]; # the back swipe and round header buttons
  # Its screens name it as the launcher does. Its About page keeps its own name.
  postPatch = (old.postPatch or "") + ''
    find gui/qml -name '*.qml' ! -name AboutPage.qml -exec sed -i '/^ \*/!s/OSM Scout Server/Offline Maps/g' {} +
    substituteInPlace gui/qml/StartPage.qml \
      --replace-fail 'Offline Maps is a part of the solution allowing you to have offline maps on device. ' 'Offline Maps keeps maps on your phone, so Maps works without internet.<br><br>' \
      --replace-fail 'With this server, you could download the maps to your device and use the ' 'You can download whole regions here. Maps then draws them, searches them and ' \
      --replace-fail 'downloaded data to locally render maps, search for addresses and POIs, and ' 'finds routes from the phone itself.<br><br>' \
      --replace-fail 'calculate the routes. Such operations requires server and an additional client ' 'Next, choose how much to install and which languages ' \
      --replace-fail 'accessing the server to run simultaneously on the device.<br><br>' 'addresses are written in.' \
      --replace-fail '"This wizard will help you to select the backends used by the server and " +' '""+' \
      --replace-fail '"the specify languages for parsing your search requests.<br><br>" +' '""+' \
      --replace-fail "\"Please choose 'Next' to start configuration.\"" '""'
  '';
  nativeBuildInputs = old.nativeBuildInputs ++ [ jq ];
  # ZeroMQ, which Valhalla brings in, leaves libsodium for the final link to find.
  buildInputs = old.buildInputs ++ [ libsodium ];
  env = old.env // { NIX_LDFLAGS = "-lsodium"; };

  # The server's Valhalla settings date from 3.4, and a newer Valhalla aborts the whole server over any it finds
  # missing. Its own generator fills those in; the server's values win. The two extracts are whole-planet files.
  # The server writes some numbers in at run time, and until then their names are not JSON: quoted for the merge only.
  postInstall = (old.postInstall or "") + ''
    settings=$out/share/osmscout-server/data/valhalla.json-3.4.0
    ${valhalla}/bin/valhalla_build_config > defaults.json
    sed -E 's/: ([A-Z][A-Z_]+)/: "@\1@"/' $settings > server.json
    jq -s '.[0] * .[1] | del(.mjolnir.tile_extract, .mjolnir.traffic_extract)' defaults.json server.json > merged.json
    sed -E 's/"@([A-Z_]+)@"/\1/' merged.json > $settings

    # What it is for, to someone looking for it in the app drawer. The launcher is called what its window is, or the
    # shell cannot tell that the two belong together.
    mv $out/share/applications/osmscout-server-gui.desktop $out/share/applications/osmscout-server.desktop
    substituteInPlace $out/share/applications/osmscout-server.desktop \
      --replace-fail 'Name=OSM Scout Server' 'Name=Offline Maps'
  '';

  # Its toolkit is Qt 5's own. Material can be given Rime's colours (nix/mobile/look.nix), and the "kde" theme reads the
  # rest, and the font, from the file KDE's apps use.
  qtWrapperArgs = (old.qtWrapperArgs or [ ]) ++ [
    "--set QT_QUICK_CONTROLS_STYLE Material"
    "--set QT_QPA_PLATFORMTHEME kde"
    "--set KDE_SESSION_VERSION 5"
  ];
})
