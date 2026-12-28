# What Rime starts on every computer and a phone has no use for. Each ran while the shell was loading.
{ lib, ... }:

{
  # Finds no lid and stops.
  systemd.services.rime-lid.enable = false;
  # Looks for an NVIDIA card.
  systemd.user.timers.rime-gpu-notice.enable = false;
  # Checks a file that was checked when the system was built.
  systemd.services.logrotate-checkconf.enable = false;
  # Network drives of the NFS kind: a mount and two services at every start, for a drive nobody opens on a phone.
  boot.supportedFilesystems.nfs = lib.mkForce false;
  # Loads a keyboard layout and a font for text consoles, which the phone never shows. It failed at one start of a 7a.
  systemd.services.systemd-vconsole-setup.enable = false;
  systemd.services.reload-systemd-vconsole-setup.enable = false;
}
