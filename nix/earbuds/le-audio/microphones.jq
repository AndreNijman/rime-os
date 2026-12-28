# What each connected LE Audio device's microphone endpoints announce. The object paths hold addresses, so they are
# not printed. Capabilities are length, type, value (Bluetooth Assigned Numbers, "Codec_Specific_Capabilities").

def ltv: if length < 2 or .[0] == 0 then [] else [{type: .[1], value: .[2:.[0] + 1]}] + (.[.[0] + 1:] | ltv) end;
def bits($names): . as $n | [range($names | length) | select(($n / pow(2; .) | floor) % 2 == 1) | $names[.]];
def number: to_entries | map(.value * pow(256; .key)) | add // 0;
def list: if length == 0 then "none" else join(", ") end;

def rates: ["8 kHz", "11.025 kHz", "16 kHz", "22.05 kHz", "24 kHz", "32 kHz", "44.1 kHz", "48 kHz", "88.2 kHz", "96 kHz"];
def contexts: ["unspecified", "conversational", "media", "game", "instructional", "voice assistants", "live",
  "sound effects", "notifications", "ringtone", "alerts", "emergency alarm"];

.data[0] as $all
| [ $all | to_entries[]
    | .value["org.bluez.MediaEndpoint1"] as $e
    | select($e != null and $e.Device != null and ($e.UUID.data | ascii_downcase | startswith("00002bcb")))
    | {device: $all[$e.Device.data]["org.bluez.Device1"].Alias.data, e: $e} ] as $found
| if ($found | length) == 0 then "No connected device offers a microphone over LE Audio."
  else $found | to_entries[]
    | .key as $i | .value.e as $e | ($e.Capabilities.data // [] | ltv) as $caps
    | "microphone \($i + 1): \(.value.device)",
      "  codec: \(if $e.Codec.data == 6 then "LC3" else "number \($e.Codec.data)" end)",
      "  position: \($e.Locations.data // 0 | if . == 0 then "mono" else bits(["left", "right"]) | list end)",
      "  rates: \($caps | map(select(.type == 1).value | number)[0] // 0 | bits(rates) | list)",
      "  channels in one stream: \($caps | map(select(.type == 3).value[0])[0] // 1 | bits(["1", "2", "3", "4"]) | list)",
      "  bytes in a frame: \($caps | map(select(.type == 4).value | "\(.[0:2] | number) to \(.[2:4] | number)")[0] // "not said")",
      "  meant for: \($e.SupportedContext.data // 0 | bits(contexts) | list)",
      "  open to now: \($e.Context.data // 0 | bits(contexts) | list)"
  end
