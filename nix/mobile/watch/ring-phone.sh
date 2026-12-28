# ring-phone SOUND [SECONDS [FROM [TO]]]: ring through the phone's own speaker, whatever the volume is and whatever
# earbuds are connected, then put the volume back. It starts at volume FROM and gets louder until TO. SIGTERM ends it.
# rime-watch uses it to find the phone, rime-clock for alarms.
sound="${1:?usage: ring-phone SOUND [SECONDS [FROM [TO]]]}"
length="${2:-60}"

# The first sink that is a sound card and not Bluetooth.
sink="$(pw-dump | jq -r 'first(.[] | select(.info.props."media.class" == "Audio/Sink" and .info.props."device.api" == "alsa")
  | "\(.id) \(.info.props."node.name")") // ""')"
[ -n "$sink" ] || { echo "ring-phone: no speaker" >&2; exit 1; }
id="${sink%% *}"
was="$(wpctl get-volume "$id")"   # "Volume: 0.35" or "Volume: 0.35 [MUTED]"

player=""
restore() {
  trap - EXIT TERM INT
  [ -z "$player" ] || kill "$player" 2>/dev/null || true
  level="${was#Volume: }"
  wpctl set-volume "$id" "${level%% *}"
  case "$was" in *MUTED*) wpctl set-mute "$id" 1 ;; esac
}
trap restore EXIT
trap 'exit 0' TERM INT

wpctl set-mute "$id" 0
wpctl set-volume "$id" "${3:-1.0}"
end=$((SECONDS + length))
while [ "$SECONDS" -lt "$end" ]; do
  pw-play --target "${sink#* }" --media-role Alarm "$sound" &
  player=$!
  wait "$player" || { echo "ring-phone: the sound did not play" >&2; exit 1; }
  player=""
  wpctl set-volume -l "${4:-1.0}" "$id" 10%+
  sleep 0.3
done
