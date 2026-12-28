# mobile-apps: every app in rime.mobile.apps opens and fits the phone's screen.
#
# Not a VM: hosted ARM runners have no KVM, and Firefox under emulation takes minutes. The apps run natively in the
# build sandbox, under a headless labwc at the 7a's 1080x2400 and scale 2.5, with rime-mobile's own system profile and
# /etc in the places the phone has them. apps.py measures and decides. `mobile-apps.shots` is the pictures and the
# report, which exist even when an app does not fit.
{ pkgs, self, machine ? self.nixosConfigurations.rime-mobile }:

let
  inherit (pkgs) lib;
  inherit (machine) config;

  # The phone has one system bus; here nothing answers on it, as on a phone whose modem and location are off.
  shots = pkgs.runCommand "rime-mobile-apps-shots" {
    nativeBuildInputs = with pkgs; [ bubblewrap ffmpeg-headless ];
    apps = builtins.toJSON (lib.mapAttrs (_: a: a.desktop) config.rime.mobile.apps);
    passAsFile = [ "apps" ];
  } ''
    mkdir -p $out etc files
    for f in ${config.system.build.etc}/etc/*; do ln -s "$f" etc/; done
    rm -f etc/passwd etc/group etc/hosts etc/machine-id
    cp /etc/group /etc/hosts etc/
    echo "alice:x:$(id -u):$(id -g):Alice:/build:/run/current-system/sw/bin/bash" > etc/passwd
    echo 0123456789abcdef0123456789abcdef > etc/machine-id

    ffmpeg -v error -f lavfi -i testsrc2=size=1280x720:rate=24:duration=4 -c:v libvpx -b:v 1M files/clip.webm
    ffmpeg -v error -f lavfi -i sine=frequency=330:duration=20 -metadata title=Test -metadata artist=Rime files/song.flac
    ffmpeg -v error -f lavfi -i mandelbrot=size=1600x1200 -frames:v 1 files/photo.png

    bwrap --bind /nix /nix --bind "$NIX_BUILD_TOP" "$NIX_BUILD_TOP" --dev-bind /dev /dev --proc /proc --tmpfs /tmp \
      --bind "$PWD/etc" /etc --tmpfs /run \
      --ro-bind ${pkgs.mesa} /run/opengl-driver \
      --ro-bind ${config.system.path} /run/current-system/sw \
      --ro-bind ${pkgs.gnome-keyring}/bin /run/wrappers/bin \
      --setenv PATH ${lib.makeBinPath (with pkgs; [ labwc grim wlr-randr wtype zenity dbus coreutils bash gtk4.dev gtk3.dev ])} \
      ${pkgs.python3.withPackages (p: [ p.pillow ])}/bin/python3 ${./apps.py} "$appsPath" files $out
  '';
in
pkgs.runCommand "rime-mobile-apps" { passthru = { inherit shots; }; } ''
  cat ${shots}/report.txt
  grep -qx 'every app fits' ${shots}/report.txt
  touch $out
''
