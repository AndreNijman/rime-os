# What Rime starts on every computer and a phone has no use for. Each ran while the shell was loading.
{
  # Finds no lid and stops.
  systemd.services.rime-lid.enable = false;
  # Looks for an NVIDIA card.
  systemd.user.timers.rime-gpu-notice.enable = false;
  # Checks a file that was checked when the system was built.
  systemd.services.logrotate-checkconf.enable = false;
}
