# mobile-image-boot: the phone's own kernel, ramdisk and root image start Rime, in an emulated arm64 machine with a disk
# laid out like the 7a's. It is the image set the phone gets (packages.aarch64-linux.rime-mobile-images-lynx) plus one
# unit that reports and turns the machine off. mobile-boot tests more of Rime, but with NixOS's kernel and initrd.
{ pkgs, self, images, kernel }:

let
  report = { pkgs, ... }: {
    systemd.services.mobile-image-report = {
      wantedBy = [ "multi-user.target" ];
      after = [ "multi-user.target" "rime-slot-success.service" ];
      serviceConfig.Type = "oneshot";
      path = [ pkgs.nix pkgs.kmod pkgs.util-linux ];
      script = ''
        say() { echo "<1>TEST $*" > /dev/kmsg; }
        systemctl is-active --quiet rimed.service && say "rimed active"
        say "failed: $(systemctl list-units --failed --plain --no-legend | cut -d " " -f 1 | sort | xargs)"
        [ ! -e /nix-path-registration ] && nix-store -q --references /run/current-system > /dev/null && say "store database loaded"
        [ -d "/run/booted-system/kernel-modules/lib/modules/$(uname -r)" ] && say "modules match"
        for p in /sys/block/vd*/vd*; do
          say "ro $(sed -n 's/^PARTNAME=//p' "$p/uevent") $(cat "$p/ro")"
        done
        journalctl -b --no-pager -p warning -o cat | tail -n 40 > /dev/ttyAMA0
        systemctl poweroff
      '';
    };
  };
  set = images.forSystem {
    nixosSystem = self.nixosConfigurations.rime-mobile.extendModules { modules = [ report ]; };
    inherit kernel;
  };
in
pkgs.runCommand "rime-mobile-image-boot" {
  nativeBuildInputs = [ pkgs.python3 pkgs.qemu pkgs.dtc pkgs.util-linux ];
  passthru = { inherit set; };
} ''
  python3 -B ${../../tests/mobile-stage1.py} ${set} ${images.sources} ${kernel}/Image - rime
  touch $out
''
