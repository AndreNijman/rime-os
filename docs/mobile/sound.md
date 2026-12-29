# The Pixel 7a's sound

Two speakers (the top one is also the earpiece) and the microphones. The microphones work on a 7a. The speakers have
not played there yet. The same drivers play and record on OmaMobile's Pixel 7 and 7 Pro.

## How sound gets out

PipeWire plays to an ordinary ALSA card. Behind it is the AoC, the phone's audio and sensor processor, whose firmware
`rime-wifi.service` already starts for Wi-Fi. It sends the sound over one digital link to two Cirrus CS35L41 amplifiers,
which run a small DSP of their own. The microphones hang off the AoC directly.

| Piece | Where |
| --- | --- |
| Drivers | in the pinned kernel: `aoc_alsa_dev` (the card), `snd_soc_cs35l41_spi` (the amplifiers) |
| Device tree | `nix/mobile/images/overlays/sound.dtso`, on top of `wifi` |
| Start and guard | `nix/mobile/sound`, `rime-sound.service` |
| Firmware | `aoc.bin` and `cirrus/cs35l41-dsp1-spk-prot-lynx*`, from the owner's factory image (`rime-mobile-provision firmware`), in `/lib/firmware/updates` |

The overlay and the module go into an image together. Without the module nothing starts the amplifiers, and without the
overlay `rime-sound.service` skips itself.

## Protecting the speakers

Small speakers burn out from heat and tear from movement, at levels that don't sound extreme. Google's firmware for the
amplifiers' DSP models both and turns the sound down in time. It needs each speaker's resistance, which the factory
measured and left in the phone's `persist` partition. So:

- `rime-sound` alone loads the amplifiers' driver, and mutes both before anything else. PipeWire gets the card after that.
- The speakers come on only with the firmware loaded, the factory's calibration written and read back, and the kernel's
  own limits in place (0 dB digital, 10.5 dB analog). Then `rime-sound` plays silence for two seconds, still muted: the DSPs
  start with the first sound, and nothing can be read from them before. The level goes up only after both have shown that
  they run without an error, with the calibration, and keep counting.
- While something plays, it checks every second that both DSPs run without an error, use the calibration, stay below
  80 °C at the coil and keep counting, and that no level is above its setting. Any failure mutes both until
  `systemctl restart rime-sound`. The microphones keep working.
- While nothing plays it sleeps. The DSPs pause then, so their heartbeat stands still. Stopping it, or a crash, mutes both.
- A start that hung the phone leaves sound off at the next one. `rime-sound retry` allows it again.

The calibration is read and never written, printed or logged.

`rime.mobile.sound.speakers`, or `rime-sound speakers` on one phone, sets how loud they may go:

| | Digital | Analog | |
| --- | --- | --- | --- |
| `off` | muted | | The default until the 7a has passed its first tests. Microphones only |
| `quiet` | -20 dB | 6.5 dB | First sound |
| `everyday` | -10 dB | 10.5 dB | What OmaMobile uses for music on the 7 and 7 Pro |

The earpiece always gets -20 dB and 6.5 dB, past the DSP, as on Google's own route.

## The earpiece

`rime-sound-route earpiece` and `rime-sound-route speaker` change where the phone's one output is heard, for the phone's
user, in the middle of a call and without touching the microphone. When the output closes, a few seconds after the last
sound, it goes back to the speakers, so an alarm after a call is heard.

## By hand

    rime-sound status                          # what is playing, and the state of both DSPs
    rime-sound speakers off|quiet|everyday|default
    rime-sound tone /tmp/tone.wav              # a soft 440 Hz tone, -30 dB, to play with paplay
    rime-sound mute

`checks.aarch64-linux.mobile-sound` runs all of it on a made-up card with the 7a's names.
