#!/usr/bin/env bash
# Render the boot splash's image masters for one colourway.
#
#   make-splash-art.sh chartreuse     -> rime-os-chartreuse/*.png
#   make-splash-art.sh gold           -> rime-os-gold/*.png
#
# Then run make-accent-themes.sh, which hue-rotates the chartreuse set into the
# 24 accent themes. Both outputs are committed; rerun only when the art changes.
#
# Every image here is drawn ONCE at splash start (rime-os.script scales each to
# the screen a single time and never again), so the per-frame work of the
# splash is opacity changes on fixed images. That is the point of the whole
# design: plymouth has no vsync, truncates sprite positions to whole pixels, and
# re-samples an image on every Image.Scale()/Rotate(), so anything that moves or
# resizes per frame steps and jitters. Light that fades does not. The Drift
# mark's slide is therefore six still images of the top plate along its path
# (plate-top-0..5), crossfaded: nothing is ever moved.
#
# Sizes are chosen so the script's one-time scale stays within ~0.7x-1.4x of a
# master on 1080p-4K screens (plymouth's resize is bilinear with no filtering:
# a large downscale aliases, a large upscale blurs), which is why the plates,
# wordmark, bullet and fallback prompt come in a 1x and an -hd master.
#
# Every file in a theme directory lands in the initramfs 25 times (24 accents +
# chartreuse), and PNG does not shrink under zstd: keep the set small.
#
# The Drift mark and the `rime` wordmark come from the brand masters in
# ../ridge/src (drift-art.py writes the vector sources). Needs resvg and
# python3 for those, ImageMagick 7 (magick) and the JetBrains Mono fonts (the
# shell's face) for the bullet and the fallback prompt.
set -euo pipefail
cd "$(dirname "$0")"
command -v resvg >/dev/null || { echo "resvg is needed" >&2; exit 1; }

WAY=${1:?usage: make-splash-art.sh chartreuse|gold}
case "$WAY" in
    chartreuse) LIGHT='#D9F99D' ;;   # the mark's one colour
    gold)       LIGHT='#FDE047' ;;
    *) echo "unknown colourway $WAY" >&2; exit 2 ;;
esac
OUT=rime-os-$WAY
FONT=$(fc-match -f '%{file}' 'JetBrains Mono:medium')
case "$FONT" in *JetBrainsMono-Medium*) ;; *) echo "JetBrains Mono Medium not found (got $FONT)" >&2; exit 1 ;; esac

TEXT='#D9DEEB'      # wordmark, the same neutral the shell and installer use
PROMPT='#D2D6DE'    # fallback prompt, matches the script's Image.Text colour
PNG=(-strip -define 'png:exclude-chunks=date,time')
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

mkdir -p "$OUT"
rm -f "$OUT"/comet.png "$OUT"/glow.png "$OUT"/flash.png "$OUT"/spark*.png "$OUT"/halo.png

# ── the Drift mark: the bottom plate and the top plate at six points of its slide
# One canvas for all seven (drift-art.py), so the script draws them at one
# position. The 1x master is 180 px tall (the mark itself 160), the hd one 360.
python3 drift-art.py "$LIGHT" "$TEXT" "$TMP/svg" >/dev/null
for p in plate-bottom plate-top-0 plate-top-1 plate-top-2 plate-top-3 plate-top-4 plate-top-5; do
    resvg -h 180 "$TMP/svg/$p.svg" "$TMP/$p.png"
    resvg -h 360 "$TMP/svg/$p.svg" "$TMP/$p-hd.png"
    magick "$TMP/$p.png" -depth 8 "${PNG[@]}" "$OUT/$p.png"
    magick "$TMP/$p-hd.png" -depth 8 "${PNG[@]}" "$OUT/$p-hd.png"
done

# ── password bullets: a dot in the mark's colour ─────────────────────────────
for s in 16:bullet 32:bullet-hd; do
    n=${s%%:*}; name=${s#*:}
    magick -size 256x256 xc:none -fill "$LIGHT" -draw 'circle 127.5,127.5 127.5,8' \
        -resize "${n}x${n}" -depth 8 "${PNG[@]}" "$OUT/$name.png"
done

# ── the wordmark: `rime`, the brand's outline, x-height 15 px at 1200 lines ──
# (765 units tall for an x-height of 526: 22 px; hd 44)
resvg -h 22 "$TMP/svg/wordmark.svg" "$TMP/wordmark.png"
resvg -h 44 "$TMP/svg/wordmark.svg" "$TMP/wordmark-hd.png"
magick "$TMP/wordmark.png" -depth 8 "${PNG[@]}" "$OUT/wordmark.png"
magick "$TMP/wordmark-hd.png" -depth 8 "${PNG[@]}" "$OUT/wordmark-hd.png"

# ── the prompt, for an initramfs whose Image.Text draws nothing ──────────────
# Image.Text() needs a label plugin and returns a 0x0 image without one; an
# encrypted machine whose prompt is invisible is the stranding case this repo
# has already shipped once. The script draws this instead when that happens.
for s in 17:prompt 34:prompt-hd; do
    n=${s%%:*}; name=${s#*:}
    magick -background none -fill "$PROMPT" -font "$FONT" -pointsize "$n" \
        label:'Enter passphrase to unlock' -trim +repage -depth 8 "${PNG[@]}" "$OUT/$name.png"
done

# The script is written once, in the chartreuse theme; the gold one is the
# same file with the gold highlight colour.
if [ "$WAY" = gold ]; then
    sed -E 's|^HI_R = .*|HI_R = 0.992; HI_G = 0.878; HI_B = 0.278;   # #FDE047 (gold highlight)|' \
        rime-os-chartreuse/rime-os.script > "$OUT/rime-os.script"
fi

du -cb "$OUT"/*.png | tail -1 | awk -v o="$OUT" '{ printf "%s: %d bytes of images\n", o, $1 }'
