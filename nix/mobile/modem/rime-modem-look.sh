# Ask the running modem what it sees, with its radio off. Nothing is sent over the air, and no number of the phone or the
# SIM is printed. Run as root.
#
#   rime-modem-look     the radio, the SIM, and the names of the profiles on the eSIM chip

[[ $EUID == 0 ]] || { echo "rime-modem-look: run it as root" >&2; exit 1; }
if systemctl is-active --quiet omamobile-sitd; then
  echo "omamobile-sitd is running; its own answer:"
  exec omamobile-sit status
fi
[[ -e /dev/umts_ipc0 || -n ${OMAMOBILE_SIT_DEVICE:-} ]] || { echo "rime-modem-look: the modem isn't on" >&2; exit 1; }

# In a folder of its own. In the usual one the D-Bus bridge finds sitd, and NetworkManager switches the radio of any modem
# on as soon as the bridge shows it.
dir=$(mktemp -d)
log=$dir/log
export OMAMOBILE_SIT_RUN=$dir/run OMAMOBILE_SIT_STATE=$dir/state
sitd=
trap '[[ -z $sitd ]] || { kill "$sitd" 2>/dev/null; wait "$sitd"; }; rm -rf "$dir"' EXIT

# Without --bringup sitd only asks: no registration, no data, and the radio stays as it is.
omamobile-sitd > "$log" 2>&1 &
sitd=$!
state=null
for _ in $(seq 60); do
  sleep 1
  kill -0 "$sitd" 2>/dev/null || { cat "$log" >&2; sitd=; echo "rime-modem-look: sitd ended" >&2; exit 1; }
  state=$(omamobile-sit status --json 2>/dev/null) || { state=null; continue; }
  jq -e '.modem | (.radio // "unknown") != "unknown" and (.sim.state // "unknown") != "unknown"' <<< "$state" > /dev/null && break
done
jq -e .modem <<< "$state" > /dev/null || { cat "$log" >&2; echo "rime-modem-look: no answer from the modem" >&2; exit 1; }
jq -r '.modem | "radio: \(.radio // "unknown")\nSIM: \(.sim.state // "unknown")"' <<< "$state"

# Each profile has an ICCID, which belongs to a contract: names and states only.
if profiles=$(timeout 60 omamobile-esim profile list 2>/dev/null | jq -ec 'select(.type == "lpa" and .payload.code == 0) | .payload.data'); then
  jq -r '"eSIM profiles: \(length)", (.[] | "  \(.serviceProviderName // "no name"): \(.profileState // "unknown")")' <<< "$profiles"
else
  echo "eSIM chip: no answer"
fi
