# Keeps the processors at 80% of their highest clock or more until the lock screen is up. The kernel raises a clock only as
# fast as the load shows, and a start is one short load after another. A core slowed down for heat stays slowed down.
{ pkgs, ... }:

let
  clocks = pkgs.writeShellScript "rime-start-clocks" ''
    lowest() {
      local policy highest
      for policy in /sys/devices/system/cpu/cpufreq/policy*; do
        if [ -e "$policy/cpuinfo_max_freq" ]; then
          if [ "$1" = up ]; then
            read -r highest < "$policy/cpuinfo_max_freq"
            echo "$((highest * 80 / 100))" > "$policy/scaling_min_freq"
          else
            echo "$(< "$policy/cpuinfo_min_freq")" > "$policy/scaling_min_freq"
          fi
        fi
      done
    }
    if [ "$1" = up ]; then
      while read -r now _ < /proc/uptime && [ "''${now%.*}" -lt 10 ]; do
        # Again and again: rimed sets the lowest clock when it starts.
        lowest up
        ${pkgs.coreutils}/bin/sleep 0.5
      done
    else
      lowest down
    fi
  '';
in
{
  systemd.services.rime-start-clocks = {
    description = "Quick processors for the start";
    unitConfig.DefaultDependencies = false;
    wantedBy = [ "sysinit.target" ];
    # Only a start has use for it, not an update on the running phone.
    restartIfChanged = false;
    serviceConfig = {
      Type = "exec";
      ExecStart = "${clocks} up";
      # However it ends.
      ExecStopPost = "${clocks} down";
    };
  };
}
