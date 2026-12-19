# Rime OS Plymouth Themes

Boot splash for Rime OS. **`rime-os-chartreuse` is the default** and the source
of every other theme: `Containerfile.rime` installs it plus the 24
`rime-os-accent-NN` themes (one per 15° of hue), and the initramfs starts the
splash in the one matching the owner's matugen accent
(`files/dracut/rime-plymouth-accent`). `rime-os-gold` is source art for the
other colourway and nothing installs it; it dates from when Gaming was a
separate edition.

**Animation: "Drift".** On a plain black screen the Drift mark's bottom plate
fades in (0.6 s), the top plate fades in at the start of its path and slides
along the cut into place (from 0.35 s, over 0.8 s; 5 of the mark's 44 units),
and the `rime` wordmark fades in beneath (from 0.9 s). From 2.2 s a slow wave
dims each plate by up to 45 % in turn, top then bottom, once every 2.4 s, until
the boot ends. Shutdown, reboot and update modes show the settled splash from
the first frame. The mark is centred where the spark was, 0.62 of the old
spark box tall (`S = odd(short * 0.18)`, the mark `0.62 * S`), and the wordmark
(x-height 15 px at 1200 lines) sits `0.036 * h` under the mark. At a LUKS prompt the splash dims, the wordmark gives way to
the prompt, each typed character adds an accent-coloured dot (the row
re-centres on a quick spring) and messages such as the keyboard layout appear
under the dots. The splash never draws a typed character.

The design follows from how a real `plymouthd` behaves, measured with its x11
renderer in a private Xvfb and an LD_PRELOAD frame probe: plymouth has no
vsync, truncates sprite positions to whole pixels, re-samples an image on every
`Image.Scale`/`Rotate`, and redraws a sprite only when its opacity moves by more
than 0.01. The script therefore scales every image once when it starts, nothing
moves, and each refresh (60 Hz, set by the script) only changes opacities, on
curves of real elapsed time that start and end at rest. The slide is no
exception: the top plate is six still images along its path, on one canvas
with the bottom plate, and each neighbouring pair is crossfaded. The header of
`rime-os.script` has the numbers for the "Convergence" animation this replaces.

## Files

| file | what |
|---|---|
| `rime-os-chartreuse/rime-os.script` | the splash; every other theme's script is this file with its own highlight line |
| `make-splash-art.sh chartreuse\|gold` | draws a colourway's images: the bottom plate and the top plate at six points of its slide, as 1x and `-hd` masters, the bullet, the wordmark and the fallback prompt (resvg and python3 for the mark and wordmark, ImageMagick 7 and JetBrains Mono for the rest) |
| `drift-art.py` | writes the vector sources of the plates and wordmark from the brand masters in `../ridge/src` (one shared canvas, the numbers the script hard-codes) |
| `make-accent-themes.sh` | hue-rotates the chartreuse images into the 24 accent themes and sets each script's highlight |
| `render-preview.py` | frame-exact offline render of the script on plymouth's arithmetic: 60 fps MP4, contact sheet, per-frame metrics |
| `render-preview.sh` | the old command: `./render-preview.sh <theme-dir> <out.gif>` |

After changing the script or the art, rerun `make-splash-art.sh chartreuse`,
`make-splash-art.sh gold` (it copies the script too), `make-accent-themes.sh`,
and the previews; `tests/test-rime-plymouth-accent.sh` fails if the accents
drift from the chartreuse script, if the preview's port of the curves goes
stale, or if a per-frame `Image.Scale`/`Rotate`, a frame counter, a gradient or
a sub-60 Hz refresh comes back.

Every file in a theme lands in the initramfs 25 times and PNG does not shrink
under zstd, so keep the image set small (30 KB per theme today).

## Previews

`previews/preview-chartreuse.gif`, `previews/preview-gold.gif` (30 fps). For the
full-rate version:

```sh
./render-preview.py rime-os-chartreuse /path/to/out --seconds 6              # boot
./render-preview.py rime-os-chartreuse /path/to/out --seconds 10 --password  # LUKS prompt
./render-preview.py rime-os-chartreuse /path/to/out --mode shutdown
```

It needs python3 with numpy and Pillow, and ffmpeg. Never test a splash with
`plymouthd` on the machine you are using: it takes over the VT and the DRM
device. Render it offline, or run `plymouthd` with its x11 renderer inside a
container with its own Xvfb and no access to `/dev/dri` or the host's display.

## Install (in the image build)

`Containerfile.rime` copies the themes into `/usr/share/plymouth/themes/`,
sets `rime-os-chartreuse` as the default and rebuilds the initramfs with
`--add "plymouth rime-plymouth-accent"`. The splash needs the `quiet splash`
kernel args, which the same file writes to
`/usr/lib/bootc/kargs.d/20-rime-plymouth.toml`. Text (the prompt, messages)
needs `plymouth-plugin-label`; the build asserts `label-freetype.so` and
`Plymouth.ttf` reach the initramfs, and if they ever do not, the script shows a
pre-rendered "Enter passphrase to unlock" instead of an invisible prompt.
