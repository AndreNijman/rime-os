# Earbuds on the phone (`nix/mobile/earbuds`)

`rime.earbuds` gives the phone Bluetooth audio and the controls of Sony's WF-1000XM6. `rime-mobile` turns it on.

**Nothing here has met real earbuds or a phone yet.** The protocol code is checked against packets that other people
recorded from real pairs, and the service against a simulated pair on a private D-Bus. The list at the end is what a
first run with the hardware has to answer.

## Who does what

| What | Done by |
| --- | --- |
| Pairing, reconnecting | BlueZ. A device has to be paired and trusted; it then connects when it leaves its case |
| LDAC, AAC and SBC, LDAC's changing bitrate, volume on the earbuds | PipeWire and WirePlumber, with their defaults |
| Music and call profile opened together | WirePlumber, by the module's `51-rime-earbuds` rule, for headsets and headphones only |
| The earbuds' microphones while an app records | WirePlumber, which changes to the headset profile and back |
| Play, pause and skip on the earbuds | `mpris-proxy`, for any player with MPRIS |
| Battery of each earbud and the case, noise control, and everything in Sony's list below | `rime-buds` |

## `rime-buds`

A user service, `rime-buds.service`, holds the earbuds' control channel (Sony's protocol over RFCOMM; BlueZ hands it the
open socket). It opens the channel when the earbuds connect, reads everything, and closes it after a while without use,
because the earbuds serve one controller at a time. The next change opens it again. It never polls the earbuds: they
announce what changes while the channel is open.

```
rime-buds status            # in words; --json for one line of JSON
rime-buds watch             # a line of JSON now, and one at every change
rime-buds set noise ambient # `rime-buds set --help` lists all of them
rime-buds disable           # leave the channel to another program, until `enable`
```

`set` answers after reading the change back, and fails with the reason otherwise. A change the earbuds acknowledge and
then drop is a failure too. Turning multipoint or the connection mode over makes the earbuds reconnect; `set` waits up to
30 seconds for them.

In the JSON every key is always there. `null` means that the earbuds do not have it or that it was not read yet.

| Setting | Values |
| --- | --- |
| `noise` | `nc`, `ambient`, `off`, `cycle` |
| `ambient-level`, `auto-ambient`, `focus-on-voice` | the range in `caps.ambient_level`; `on`, `off` |
| `speak-to-chat`, `-sensitivity`, `-timeout` | `on`, `off`; `auto`, `high`, `low`; `short`, `standard`, `long`, `never` |
| `equaliser`, `equaliser-bands` | a preset in `caps.equaliser_presets`; ten gains from -6 to 6 dB, 31 Hz to 16 kHz |
| `connection-mode` | `quality`, `stable`, `low-latency` |
| `touch-left`, `touch-right` | `playback`, `noise`, `none` |
| `auto-power-off` | `when-removed`, `5-min` to `3-hours`, `never` |
| `dsee`, `pause-when-removed`, `multipoint`, `sidetone`, `one-bud-noise` | `on`, `off` |
| `voice-volume` | -2 to 2 |
| `play-from`, `connect-device`, `disconnect-device` | the address of a device in `devices` |

The code starts from [xmctl](https://github.com/Sylonin/xmctl). `nix/mobile/earbuds/NOTICE` names every source.

## What stays with Sony's app

Firmware updates, Adaptive Sound Control, 360 Reality Audio setup, Find Your Equalizer and the ear tip fitting test. The
earbuds keep their settings themselves, so what the app sets on another phone holds here.

## Not known until there is hardware

- Whether the earbuds take each change the way the simulated pair does.
- Whether LDAC needs `connection-mode quality`. Others report so; it is not confirmed.
- Call audio on the Pixel 7a. It runs over SCO, which this phone's Bluetooth chip may route past the processor.
- Calls on the mobile network. ModemManager's telephony is not connected to the headset profile yet
  (`bluez5.hfphsp-backend-native-modem`), because the 7a's modem does not work on Linux yet.
- LE Audio. The controls above use Bluetooth Classic.
