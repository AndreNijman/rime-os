# Which programs play, record or hold off sleep: "<kind> <pid>" on each line, then "done", for rime-memory. A Flatpak's sound
# carries a number from inside its sandbox, so that one is named by its id.
busctl --system --json=short call org.freedesktop.login1 /org/freedesktop/login1 org.freedesktop.login1.Manager ListInhibitors 2>/dev/null | jq -r '
  .data[0][] | select(.[3] == "block" and (.[0] | test("sleep|shutdown|idle"))) | (if .[0] | test("sleep|shutdown") then "saving " else "playing " end) + (.[5] | tostring)' &
pw-dump 2>/dev/null | jq -r '
  (map(select(.type == "PipeWire:Interface:Client") | { key: (.id | tostring), value: .info.props }) | from_entries) as $clients
  | .[] | select(.type == "PipeWire:Interface:Node" and .info.state == "running") | .info.props as $n
  | ($clients[($n["client.id"] // -1) | tostring] // {}) as $c
  | ($n["media.class"] // "") as $class
  | (if ($class | startswith("Stream/Input/")) then "recording" elif ($class | startswith("Stream/Output/")) then "playing" else empty end)
    + " " + (($n["pipewire.access.portal.app_id"] // $c["pipewire.access.portal.app_id"] // "") as $app
      | if $app != "" then "app:" + $app else ($n["application.process.id"] // $c["application.process.id"] // $c["pipewire.sec.pid"] // 0 | tostring) end)' &
wait
echo done
