# rime.claudeCode: Anthropic's Claude Code as `claude` in the phone's terminal. docs/nixos/mobile.md.
{ config, lib, pkgs, ... }:

{
  options.rime.claudeCode.enable = lib.mkEnableOption ''
    Claude Code in the terminal. Anthropic's licence has not been checked for redistribution, so a published release
    cannot carry it (nix/redistributable.nix)
  '';

  # A PC installs it for each user through npm (nix/catalogue/catalogue.nix), and that build needs nix-ld, which the
  # phone leaves out. nixpkgs' build is Anthropic's own ARM binary, linked for NixOS, with its self-update off.
  config = lib.mkIf config.rime.claudeCode.enable {
    environment.systemPackages = [ pkgs.claude-code ];
  };
}
