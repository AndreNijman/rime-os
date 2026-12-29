# GStreamer's plugins, in one folder for every app that plays or records.
#
# GStreamer keeps an index of its plugins in ~/.cache. nixpkgs gives each app its own list of plugin folders, but they
# all write the same index file: an app whose list differs from the last one's throws the index away and makes its own
# before its window opens. So opening Videos after Music, or Camera after Videos, paid for it every time. With one
# folder for all of them it is made once for each version of Rime, soon after the login, and not while someone waits.
{ config, lib, pkgs, ... }:

let
  plugins = pkgs.buildEnv {
    name = "rime-media-plugins";
    paths = map lib.getLib (with pkgs.gst_all_1; [
      gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad gst-plugins-ugly gst-plugins-rs gst-libav
      pkgs.pipewire pkgs.libcamera # cameras
    ]);
    pathsToLink = [ "/lib/gstreamer-1.0" ];
  };
  path = "${plugins}/lib/gstreamer-1.0";
in
{
  # For apps.nix: the app with that folder instead of its own list. The programs nixpkgs makes to set an app's variables
  # carry the command that made them, so each is made again with one more variable, and no app is compiled again.
  _module.args.withMediaPlugins = package: pkgs.symlinkJoin {
    inherit (package) name;
    paths = [ package ];
    nativeBuildInputs = [ pkgs.makeBinaryWrapper pkgs.binutils ];
    postBuild = ''
      changed=
      for program in ${package}/bin/*; do
        name=$(basename "$program")
        command=$(strings -a "$program" | awk '/^makeCWrapper / { on = 1 } on { print } !/\\$/ { on = 0 }')
        case "$command" in *GST_PLUGIN_SYSTEM_PATH_1_0*) ;; *) continue ;; esac
        remake() {
          local target=$1
          shift
          rm "$out/bin/$name"
          makeBinaryWrapper "$target" "$out/bin/$name" "$@" --set GST_PLUGIN_SYSTEM_PATH_1_0 ${path}
        }
        eval "remake ''${command#makeCWrapper }"
        changed=1
      done
      [ -n "$changed" ] || { echo "${package.name} has no list of media plugins to replace"; exit 1; }
      # The bus and systemd start apps by their full path.
      find $out/share -name '*.service' | while read -r file; do
        sed "s|${package}/bin/|$out/bin/|g" "$file" > service
        rm "$file" # a link to the first package's
        mv service "$file"
      done
    '';
  };

  # Programs nixpkgs gives no list, such as the web pages inside Mail and Notes, would write an empty index.
  environment.sessionVariables.GST_PLUGIN_SYSTEM_PATH_1_0 = path;

  systemd.user.services.rime-media-index = {
    description = "Index the media plugins before an app needs them";
    environment.GST_PLUGIN_SYSTEM_PATH_1_0 = path;
    serviceConfig = {
      Type = "oneshot";
      # Any program that starts GStreamer brings the index up to date. nixpkgs' front for this one adds folders of its own.
      ExecStart = "${lib.getBin pkgs.gst_all_1.gstreamer}/bin/.gst-inspect-1.0-wrapped --exists filesrc";
      Nice = 19;
      CPUSchedulingPolicy = "idle";
      IOSchedulingClass = "idle";
    };
  };
  # After the shell's own start. With the index in place this takes a few hundredths of a second.
  systemd.user.timers.rime-media-index = {
    description = "Index the media plugins after the login";
    wantedBy = [ "timers.target" ];
    timerConfig.OnStartupSec = "15s";
  };
}
