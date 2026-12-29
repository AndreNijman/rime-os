# systemd stops starting mounts for the rest of a second once it has seen five. A phone's start has its five in the first
# 50 ms, and then everything stood still for 0.9 s: /tmp and /run/wrappers waited, and every service waits for those.
# (systemd: src/core/mount.c, docs/ENVIRONMENT.md)
{
  systemd.managerEnvironment.SYSTEMD_DEFAULT_MOUNT_RATE_LIMIT_BURST = "100";
}
