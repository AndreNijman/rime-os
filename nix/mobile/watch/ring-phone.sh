# rime-ring-phone: ring through the phone's own speaker for a minute, whatever the volume is and whatever earbuds are
# connected, then put the volume back. SIGTERM ends it early.
sound="${1:?usage: rime-ring-phone SOUND}"

# The first sink that is a sound card and not Bluetooth.
sink="$(pw-dump | jq -r 'first(.[] | select(.info.props."media.class" == "Audio/Sink" and .info.props."device.api" == "alsa")
  | "\(.id) \(.info.props."node.name")") // ""')"
[ -n "$sink" ] || { echo "rime-ring-phone: no speaker" >&2; exit 1; }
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
wpctl set-volume "$id" 1.0
end=$((SECONDS + 60))
while [ "$SECONDS" -lt "$end" ]; do
  pw-play --target "${sink#* }" --media-role Alarm "$sound" &
  player=$!
  wait "$player" || { echo "rime-ring-phone: the sound did not play" >&2; exit 1; }
  player=""
  sleep 0.3
done
