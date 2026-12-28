# nixosModules.default: every Rime module plus the overlay that provides pkgs.rime.*.
# This is the entry point; the per-area modules in the flake (nixosModules.base, ...) expect it.
{ overlay }:

{
  imports = [
    ./base.nix
    ./desktop.nix
    ./services.nix
    ./kernel.nix
    ./gaming.nix
    ./security.nix
    ./packages-catalogue.nix
    ./flathub.nix
    ./fedora-parity.nix
    ./boot.nix
    ./luks.nix
    ./hostlayer.nix
    ./tuning.nix
    ./rename-compat.nix
    ./update.nix
    ./greeting.nix
    ./terminal.nix
    ./keymap.nix
    ./luks-tpm.nix
    ./rootfs.nix
    ./virtualization.nix
    ./desktops.nix
    ./integrations.nix
    ./avahi-resolvconf.nix
    ./gnome-keyring-client-race.nix
    ./crash.nix
    ./anticheat.nix
    ../earbuds
  ];

  nixpkgs.overlays = [ overlay ];
}
