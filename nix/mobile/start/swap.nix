# The same swap as Rime on a PC (nix/modules/fedora-parity.nix: compressed memory, zstd, as large as the RAM up to 8 GiB),
# set up after the phone's session has begun and not before.
#
# zram-generator makes it a unit of swap.target, and /tmp and with it every service wait for that: on a Pixel 7a 1.4 s of
# the start, most of it until udev had come round to the device. A phone that has just started has no use for swap yet.
{ lib, pkgs, ... }:

{
  zramSwap.enable = lib.mkForce false;

  # One page at a time. Linux reads eight, for a disk that has to seek; here the other seven are unpacked for nothing.
  boot.kernel.sysctl."vm.page-cluster" = 0;

  systemd.services.rime-swap = {
    description = "Set up compressed memory";
    wantedBy = [ "multi-user.target" ];
    after = [ "rime-phone.service" ];
    path = [ pkgs.kmod pkgs.util-linux pkgs.gawk pkgs.gnugrep ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    # An update on the running phone leaves the swap in use alone.
    restartIfChanged = false;
    script = ''
      modprobe zram
      if grep -q '^/dev/zram0 ' /proc/swaps; then exit; fi
      cd /sys/block/zram0
      echo zstd > comp_algorithm
      awk '/^MemTotal:/ { b = $2 * 1024; if (b > 8 * 2^30) b = 8 * 2^30; printf "%d\n", b }' /proc/meminfo > disksize
      mkswap --quiet /dev/zram0
      swapon --priority 5 /dev/zram0
    '';
  };
}
