# Shell functions of the two Chromium launchers (this folder's and ../whatsapp): a browser without a window stays only
# where a site may send notifications. It takes about 170 MB on a Pixel 7a, for nothing on a phone where none does.
''
  # Chromium keeps a site's push subscription in the profile, under this name, for as long as the site has one.
  subscribed() { grep -qs '"push_messaging_application_id_map":{"' "$profile/Default/Preferences"; }

  # run_browser <extension that keeps it running> <extension otherwise> <service> <arguments...>
  run_browser() {
    stays=$1 ends=$2 service=$3; shift 3
    instead=exec
    if subscribed; then browser --load-extension="$stays" "$@"; fi
    instead= status=0
    if [ -n "$ends" ]; then browser --load-extension="$ends" "$@" || status=$?; else browser "$@" || status=$?; fi
    # The first site that may send some: from here on it waits for them.
    if subscribed; then systemctl --user start --no-block "$service"; fi
    return $status
  }
''
