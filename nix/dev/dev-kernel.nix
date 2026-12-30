# dev-kernel: Rime's kernel built incrementally and booted in QEMU (docs/nixos/dev-kernel.md).
#
#   app     apps.x86_64-linux.dev-kernel (nix run .#dev-kernel): ./dev-kernel.sh. It takes the kernel's source, patches,
#           config and tools from the checkout it is run in.
#   check   checks.x86_64-linux.dev-kernel (no VM, no kernel build): shellcheck, flake8, the refusals, and
#           ./dev-kernel-suite.sh on a small fake build tree, against a mutant.
{ pkgs }:

let
  app = pkgs.writeShellApplication {
    name = "dev-kernel";
    runtimeInputs = with pkgs; [ coreutils cpio findutils gawk gnugrep gnused kmod python3 qemu_test ];
    text = ''
      export DEVKERNEL_QUICK=${./dev-kernel-quick.py} DEVKERNEL_MODULES=${./dev-kernel.modules}
      export DEVKERNEL_INIT=${./dev-kernel-init} DEVKERNEL_BUSYBOX=${pkgs.pkgsStatic.busybox}/bin/busybox
    ''
    + builtins.readFile ./dev-kernel.sh;
  };

  # Mutant: a .c file is taken to belong to its own object without looking for others that include it.
  mutant = pkgs.runCommand "dev-kernel-quick-mutant.py" { } ''
    substitute ${./dev-kernel-quick.py} $out --replace-fail 'if [os.path.normpath(u) for u in users] != [cmd]:' 'if False:'
  '';

  check =
    pkgs.runCommand "rime-dev-kernel-check"
      { nativeBuildInputs = [ pkgs.python3 pkgs.python3Packages.flake8 pkgs.binutils pkgs.stdenv.cc ]; }
      ''
        set -euo pipefail
        echo "== the app builds (writeShellApplication shellchecks dev-kernel.sh): ${app}"
        flake8 --max-line-length 160 ${./dev-kernel-quick.py}
        bash -n ${./dev-kernel-init}
        echo "== refusals"
        for a in "" frobnicate "build extra" "--name ../x path" "--keep"; do
          rc=0; HOME=$PWD ${app}/bin/dev-kernel $a > /dev/null 2>&1 || rc=$?
          [ $rc = 2 ] || { echo "FAIL: 'dev-kernel $a' gave $rc, not a usage error"; exit 1; }
        done
        echo "== a tree without the version suffix is neither built nor booted"
        export RIME_DEVKERNEL_ROOT=$PWD/trees
        t=$PWD/trees/default; mkdir -p $t/source $t/build/include/config
        echo 'makeFlags=()' > $t/env.sh
        echo 'CONFIG_LOCALVERSION="-cachyos1-rime1"' > $t/build/.config
        echo 7.3.10-cachyos1-rime1 > $t/build/include/config/kernel.release
        echo x > $t/build/vmlinux
        for a in build boot; do
          if ${app}/bin/dev-kernel $a > refused.log 2>&1; then echo "FAIL: '$a' took a tree without the suffix"; exit 1; fi
          grep -F "no -qemu-only in" refused.log || { cat refused.log; exit 1; }
        done
        echo "== the suite"
        bash ${./dev-kernel-suite.sh} ${./dev-kernel-quick.py}
        echo "== the mutant (does not look for files that include a changed .c): the suite must fail"
        if bash ${./dev-kernel-suite.sh} ${mutant} > mutant.log 2>&1; then echo "FAIL: the mutant passed"; exit 1; fi
        grep -F "FAIL: a .c file that another object includes" mutant.log
        echo ok > $out
      '';
in
{
  inherit app check;
}
