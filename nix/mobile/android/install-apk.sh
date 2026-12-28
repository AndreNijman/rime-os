#!/usr/bin/env bash
# Opens an APK: asks first, because a page or a message can hand one over, then lets Android install it.
set -euo pipefail

apk=${1:?an APK file}
if [ ! -d /var/lib/waydroid/rootfs ]; then
  zenity --info --title="Android" --text="Android isn't set up yet. Set it up, then open this file again." || true
  exec waydroid init --client
fi
zenity --question --title="Install Android app" --no-markup \
  --text="Install ${apk##*/}?"$'\n\n'"Only install apps from people you trust." \
  --ok-label="Install" --cancel-label="Cancel" || exit 0
notify-send --app-name=Android "Android" "Installing ${apk##*/}" || true
exec waydroid app install "$apk"
