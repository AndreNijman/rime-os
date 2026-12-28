# The phone kernel's checks:
#
#   mobile-kernel-config-fresh  ./config is what ./config.nix generates from the pin, and check-config.py refuses a
#                               fragment option that did not take effect
#   mobile-kernel-gate          the built kernel (./gate.py): committed config, built-in boot drivers, Image format and
#                               size, the 7a's device tree with its bring-up nodes off, its modules, all signed
#
# `pkgs` builds and runs the checks; `mobilePkgs` is the aarch64 package set the kernel is built with.
{ pkgs, mobilePkgs }:

let
  kernel = import ./. { pkgs = mobilePkgs; };
  config = mobilePkgs.callPackage ./config.nix { };
in
{
  mobile-kernel-config-fresh =
    pkgs.runCommand "rime-mobile-kernel-config-fresh"
      {
        nativeBuildInputs = [
          pkgs.diffutils
          pkgs.python3Minimal
        ];
      }
      ''
        if ! diff -u ${./config} ${config}; then
          echo "nix/mobile/kernel/config is stale: copy ${config} over it (nix/mobile/kernel/README.md)"
          exit 1
        fi

        # The checker must refuse a dropped option, a wrong value and a stale drop list.
        check() { python3 -I ${./check-config.py} "$@" >log 2>&1; }
        printf 'CONFIG_A=y\nCONFIG_B=m\n# CONFIG_C is not set\n' >final
        printf 'CONFIG_A=y\n# CONFIG_C is not set\n' >good
        printf 'CONFIG_B=y\n' >wrong
        printf 'CONFIG_GONE=y\n' >gone
        : >none
        echo CONFIG_GONE >drops
        echo CONFIG_A >stale
        check final --drops none good || { cat log; exit 1; }
        check final --drops drops good gone || { cat log; exit 1; }
        ! check final --drops none good wrong || { echo "a wrong value passed"; exit 1; }
        ! check final --drops none good gone || { echo "a dropped option passed"; exit 1; }
        ! check final --drops stale good || { echo "a stale drop list passed"; exit 1; }
        ! check final --drops drops good || { echo "a drop no fragment asks for passed"; exit 1; }
        echo "config is fresh; check-config.py refuses its four mutants" | tee $out
      '';

  mobile-kernel-gate =
    pkgs.runCommand "rime-mobile-kernel-gate-${kernel.modDirVersion}"
      {
        nativeBuildInputs = [
          pkgs.python3Minimal
          pkgs.dtc
          pkgs.kmod
          pkgs.lz4
        ];
      }
      ''
        python3 -I ${./gate.py} ${kernel} ${kernel.dev} ${kernel.modules} ${kernel.modDirVersion} ${./config} | tee $out
      '';
}
