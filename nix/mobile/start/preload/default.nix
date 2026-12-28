# Reads the starting apps' programs and libraries into memory once after a start, so that the first opening of an app is
# as quick as the second. On a Pixel 7a an app took 0.1 to 1.0 s longer to open while its files were still in storage.
#
# It waits until the phone has settled, runs only when nothing else wants the processor or the storage, and holds
# nothing: Linux drops these files again as soon as a program needs the memory.
{ config, lib, pkgs, ... }:

let
  # Signal and what else comes with it are plain packages (nix/mobile/default.nix).
  others = lib.filter (p: lib.elem (lib.getName p) [ "signal-desktop" "localsend" "proton-authenticator" ]) config.environment.systemPackages;
  apps = lib.mapAttrsToList (_: a: a.package) (config.rime.mobile.apps or { }) ++ others;
  files = pkgs.runCommand "rime-app-files" { nativeBuildInputs = [ (pkgs.python3.withPackages (p: [ p.pyelftools ])) ]; } ''
    python3 -I ${./files.py} ${lib.escapeShellArgs apps} > $out
    test -s $out
  '';
in
lib.mkIf (apps != [ ]) {
  systemd.services.rime-preload = {
    description = "Read the apps' files into memory";
    serviceConfig = {
      Type = "oneshot";
      CPUSchedulingPolicy = "idle";
      IOSchedulingClass = "idle";
      DynamicUser = true;
    };
    # Not when memory is short already.
    script = ''
      free=$(${pkgs.gawk}/bin/awk '/^MemAvailable:/ { print int($2 / 1024) }' /proc/meminfo)
      if [ "$free" -lt 2500 ]; then echo "only $free MB free, leaving it"; exit; fi
      ${pkgs.findutils}/bin/xargs -d '\n' ${pkgs.coreutils}/bin/cat < ${files} > /dev/null
    '';
  };
  systemd.timers.rime-preload = {
    description = "Read the apps' files into memory after a start";
    wantedBy = [ "timers.target" ];
    timerConfig = { OnBootSec = "25s"; AccuracySec = "5s"; };
  };
}
