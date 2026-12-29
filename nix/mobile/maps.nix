# Maps that work without internet: Pure Maps in front, OSM Scout Server behind it for the drawing, the search and the
# routes, all from maps the user has downloaded.
#
# The server starts when something asks it for a map and leaves again when nothing has for two minutes, so it costs
# nothing while the phone is idle.
{ lib, pkgs, ... }:

let
  server = pkgs.rime.mobile-osmscout-server;
  port = 8553; # Pure Maps has it built in
in
{
  rime.mobile.apps = {
    maps = {
      name = "Maps";
      package = pkgs.rime.mobile-pure-maps;
      desktop = "io.github.rinigus.PureMaps";
    };
    map-downloads = {
      name = "Offline Maps";
      package = server;
      desktop = "osmscout-server";
    };
  };

  # The server's own switch for this writes these units to the user's folder, with a store path that goes stale.
  systemd.user.sockets.osmscout-server = {
    description = "Offline maps";
    wantedBy = [ "sockets.target" ];
    # Root has a manager of its own while someone is logged in as root over the cable. It would take the port first.
    unitConfig.ConditionUser = "!@system";
    socketConfig.ListenStream = "127.0.0.1:${toString port}";
  };
  systemd.user.services.osmscout-server = {
    description = "Offline maps";
    path = [ pkgs.gnutar ]; # unpacks downloaded maps
    serviceConfig = {
      ExecStart = "${lib.getExe' server "osmscout-server"} --systemd --quiet";
      # Its maps folder is "Maps", under wherever it runs.
      WorkingDirectory = "%h/.local/share/osmscout-server";
    };
  };
  systemd.user.tmpfiles.rules = [ "d %h/.local/share/osmscout-server/Maps - - - -" ];

  environment.etc."xdg/osmscout-server/osmscout-server.conf".text = lib.generators.toINI { } {
    http-listener = {
      host = "127.0.0.1";
      inherit port;
    };
    # Which languages it can read an address in. All of them take several times the memory.
    geocoder-nlp.languages = "en";
    request-mapper.idle_timeout = 120; # seconds; its own default is half an hour
  };
}
