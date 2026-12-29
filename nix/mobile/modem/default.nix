# The modem package, its shim and its check. `tools` come from pkgs, so pkgs is what runs on the phone.
{ pkgs }:

rec {
  source = pkgs.callPackage ./source.nix { };
  # Compiled for Android on any builder, so the phone's package set and a PC's give the same file.
  shim = pkgs.callPackage ./shim.nix { inherit source; };
  rime-modem = pkgs.callPackage ./package.nix {
    inherit source shim;
    tools = with pkgs; [ bash coreutils util-linux gnugrep gnused gawk kmod systemd ];
  };
  # The same scripts for a phone test, to be copied into libDir. They take their tools from PATH.
  standalone = libDir: pkgs.callPackage ./package.nix { inherit source shim libDir; tools = null; };
  lpac = pkgs.callPackage ./lpac.nix { };
  radio = pkgs.callPackage ./radio.nix { inherit source lpac; };
  check = pkgs.callPackage ./tests.nix { inherit rime-modem; };
  radioChecks = pkgs.callPackage ./tests-radio.nix { inherit radio lpac; };
}
