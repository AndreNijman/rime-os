# Start the display driver, once per boot. After OmaMobile's omamobile-lynx-display-start.
#
# A driver that hangs the phone must not do so at every start: the marker is on disk before the driver loads and goes
# away after it. A start that finds one leaves the screen on the bootloader's framebuffer. Remove it to try again.
set -u

root=${RIME_DISPLAY_ROOT:-}
marker=$root/var/lib/rime/display-started
controller=$root/sys/bus/platform/devices/1c240000.display-controller
allow=$root/sys/module/gs_dsim_cmd/parameters/allow_tx

if [ -e "$marker" ]; then
  echo "the last start of the display driver never finished; staying on the simple framebuffer. To retry: rm $marker"
  exit 0
fi
mkdir -p "${marker%/*}"
echo started > "$marker"
sync "$marker" "${marker%/*}"

modprobe gs_dsim_cmd || true
# Some 7a phones have another panel (S6E3FC3), which must never get this one's commands.
panel=
read -r -a words < "$root/proc/cmdline"
for word in "${words[@]}"; do
  case $word in exynos_drm.panel_name=*) panel=${word#*=} ;; esac
done
case $panel in
  s6e3fc5 | s6e3fc5.* | sdc-s6e3fc5 | sdc-s6e3fc5.*)
    if echo 1 > "$allow"; then
      # The saved brightness could not reach the panel before now (default.nix).
      mkdir -p "$root/run/rime"
      touch "$root/run/rime/panel-commands"
      # The controller waits for the panel, which udev may take a second to reach. Only now: it must find commands allowed.
      modprobe panel_samsung_s6e3fc5 || true
      systemctl start "systemd-backlight@backlight:1c2c0000.dsi.0.service" || echo "the saved brightness was not restored"
    fi
    ;;
  *) echo "panel '${panel:-unnamed}' is not an S6E3FC5, so it gets no commands" ;;
esac

status=1
if modprobe gs_decon; then
  for _ in $(seq 300); do
    case $(readlink -f "$controller/driver") in */gs-decon) status=0; break ;; esac
    sleep 0.05
  done
fi
if [ "$status" = 0 ]; then echo "the display driver is up"; else echo "the display driver did not start; dmesg says why"; fi

rm -f "$marker"
sync "${marker%/*}"
exit "$status"
