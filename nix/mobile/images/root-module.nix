# What a NixOS configuration still needs to start from a Rime Mobile root image; forSystem adds it. The rest of the
# contract (root by label, no bootloader, the ordinary stage 2 script) is the system's own.
{ config, ... }:

{
  imports = [ ../slot-success/module.nix ../first-start/module.nix ];

  # The boot images carry the ramdisk (nix/mobile/stage1).
  boot.initrd.enable = false;

  # The image carries store paths but no Nix database. Load it on the first start, before anything runs Nix, and
  # remove the list only once the database holds it, so a phone that loses power here tries again.
  boot.postBootCommands = ''
    if [ -f /nix-path-registration ]; then
      ${config.nix.package.out}/bin/nix-store --load-db < /nix-path-registration && rm /nix-path-registration
    fi
  '';
}
