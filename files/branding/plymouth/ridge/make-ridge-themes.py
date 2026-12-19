#!/usr/bin/env python3
"""Build the Drift boot splash themes from the adaptive brand templates (files/branding/ridge).

    make-ridge-themes.py <templates dir> <accents.json> <rime-os.script> <font file> <out dir> [image dir prefix]
                         [frames dir]

Writes <out dir>/rime-os (the default, the mark in Rime Blue) and <out dir>/rime-os-accent-00 .. -23 (the mark in the
24 hue slots of accents.json: slot n = hue n*15 deg at Rime Blue's lightness and saturation, the buckets
rime-plymouth-accent picks from the owner's matugen accent).

The mark is one colour, the accent; the wordmark is off-white. The lockup is rendered as eight images on one canvas:
lockup-base (the wordmark alone), lockup-bottom (the bottom plate) and lockup-top-0 .. lockup-top-5 (the top plate
at six points of its slide: 0 is SLIDE units back along the cut, 5 is at rest), so the script can slide the plate
in by crossfading still images and run a wave through the mark. The canvas is the lockup with PAD units clear above
and below it, for the displaced plate. An accent theme owns only what carries the accent (the plate images, bullet,
its script's HI_ line and its .plymouth); every neutral image is a relative symlink into rime-os, so 24 accents cost
the initrd a few KB each.

With a frames dir, also writes <frames dir>/<theme>.png and <theme>-hd.png: the splash's settled frame (both plates
at rest and at full colour, the wordmark, on black) on a 4:3 canvas of 1200 and 2400 lines, laid out exactly as
rime-os.script lays the lockup out on a screen of that height (centred, its middle at 46 % of the height) from the
same images. Scaled
to a screen's height and centred, which is what the login screen does with it (files/desktop/rime-greet/shell.qml,
sway-greet.conf), it is that screen's splash on any screen at least as wide as 4:3.

Needs resvg on PATH and the Python standard library. Used by nix/pkgs/rime-plymouth.nix (pinned resvg).
"""
import base64
import json
import math
import os
import re
import subprocess
import sys
import tempfile

TEMPLATES, ACCENTS, SCRIPT, FONT, OUT = (os.path.abspath(a) for a in sys.argv[1:6])
PREFIX = sys.argv[6] if len(sys.argv) > 6 else "/etc/plymouth/themes"
FRAMES = os.path.abspath(sys.argv[7]) if len(sys.argv) > 7 else None

FG = "#FAFAFA"               # off-white: the wordmark on charcoal (palette.json off_white)
# Sizes at the 1200-line reference screen; -hd is drawn for a 2400-line screen (the script scales once).
LOCKUP_H = 112               # px: the symbol's height
BULLET = 12                  # px: passphrase bullet diameter
PROMPT_PT = 17               # px: fallback prompt text size
PROMPT = "Enter passphrase to unlock"

SYMBOL_H = 36.194           # the symbol's height in template units (files/branding/ridge/src/rime-drift-symbol.svg)
SLIDE = 5.0                 # how far back along the cut the top plate starts, in template units
NTOP = 6                    # lockup-top-0 .. lockup-top-5
PAD = 2.7                   # units clear above and below the lockup: room for the displaced top plate
NEUTRAL = ["lockup-base", "prompt"]
PLATES = ["lockup-bottom"] + [f"lockup-top-{k}" for k in range(NTOP)]
COLOURED = PLATES + ["bullet"]


def resvg(svg_text, png, height=None):
    with tempfile.NamedTemporaryFile("w", suffix=".svg", delete=False) as f:
        f.write(svg_text)
        src = f.name
    cmd = ["resvg", "--skip-system-fonts", "--use-font-file", FONT]
    if height:
        cmd += ["--height", str(height)]
    subprocess.run(cmd + [src, png], check=True)
    os.unlink(src)


def template():
    t = open(os.path.join(TEMPLATES, "rime-lockup-horizontal.svg.in")).read()
    x, y, w, h = (float(v) for v in re.search(r'viewBox="([^"]+)"', t).group(1).split())
    return t, (x, y, w, h)


def canvas_units():
    """The canvas height in template units, and the fraction of it left clear above (and below) the lockup."""
    _, (_, _, _, h) = template()
    return h + 2 * PAD, PAD / (h + 2 * PAD)


def lockup(fg, accent, plate=None, step=NTOP - 1):
    """The horizontal lockup, padded by PAD above and below, with the wordmark in `fg` and `plate` ("top",
    "bottom", or both when None) in `accent`, the top plate at slide position `step`; whatever is not drawn is
    fill="none", so every image shares one canvas."""
    t, (x, y, w, h) = template()
    vb = f'viewBox="{x:g} {y - PAD:g} {w:g} {h + 2 * PAD:g}"'
    t = re.sub(r'viewBox="[^"]+"', vb, t, count=1)
    t = re.sub(r' width="[^"]+" height="[^"]+"', "", t, count=1)
    back = SLIDE * (1 - step / (NTOP - 1))
    dx, dy = back * math.cos(math.radians(30)), -back * 0.5
    for p in ("top", "bottom"):
        fill = accent if plate in (None, p) else "none"
        move = f' transform="translate({dx:.3f} {dy:.3f})"' if p == "top" and back else ""
        t, n = re.subn(rf'(<path id="{p}") fill="\{{\{{accent\}}\}}"', rf'\g<1>{move} fill="{fill}"', t)
        assert n == 1, f"the template must have exactly one {p} plate in the accent"
    assert "{{accent}}" not in t, "the template has an accent fill outside the two plates"
    return t.replace("{{fg}}", fg)


def canvas_px(k):
    return round(LOCKUP_H * k * canvas_units()[0] / SYMBOL_H)


def dot(colour, size, alpha=1.0):  # the passphrase bullet
    r = size / 2
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 {size} {size}">'
            f'<circle cx="{r}" cy="{r}" r="{r - 0.5}" fill="{colour}" fill-opacity="{alpha}"/></svg>')


def prompt(size):
    # Width generous enough for the text at this size; resvg trims nothing, the script centres the image.
    w, hgt = int(size * 16), int(size * 1.9)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{hgt}" viewBox="0 0 {w} {hgt}">'
            f'<text x="{w / 2}" y="{size * 1.35}" text-anchor="middle" font-family="DejaVu Sans" '
            f'font-size="{size}" fill="#FAFAFA">{PROMPT}</text></svg>')


def hi_line(hexc, label):
    r, g, b = (int(hexc[i:i + 2], 16) / 255 for i in (1, 3, 5))
    return f"HI_R = {r:.3f}; HI_G = {g:.3f}; HI_B = {b:.3f};   # {hexc.upper()} ({label}, the mark)"


def theme_file(name, title, desc):
    return (f"[Plymouth Theme]\nName={title}\nDescription={desc}\nModuleName=script\n\n[script]\n"
            f"ImageDir={PREFIX}/{name}\nScriptFile={PREFIX}/{name}/rime-os.script\n")


def coloured(d, accent):
    for suffix, k in (("", 1), ("-hd", 2)):
        resvg(lockup("none", accent, "bottom"), os.path.join(d, f"lockup-bottom{suffix}.png"), canvas_px(k))
        for step in range(NTOP):
            resvg(lockup("none", accent, "top", step), os.path.join(d, f"lockup-top-{step}{suffix}.png"),
                  canvas_px(k))
        resvg(dot(accent, BULLET * k), os.path.join(d, f"bullet{suffix}.png"))


def png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    assert head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR", path
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


def frame(theme_dir, name):
    """The settled splash as rime-os.script draws it: lx = cx - int(LW/2), ly = int(h*0.46) - int(LH/2)."""
    for suffix, h in (("", 1200), ("-hd", 2400)):
        w = h * 4 // 3
        layers = []
        for img in ["lockup-base", "lockup-bottom", f"lockup-top-{NTOP - 1}"]:
            p = os.path.realpath(os.path.join(theme_dir, f"{img}{suffix}.png"))
            lw, lh = png_size(p)
            x, y = w // 2 - lw // 2, int(h * 0.46) - lh // 2
            data = base64.b64encode(open(p, "rb").read()).decode()
            layers.append(f'<image x="{x}" y="{y}" width="{lw}" height="{lh}" href="data:image/png;base64,{data}"/>')
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">'
               f'<rect width="{w}" height="{h}" fill="#000000"/>' + "".join(layers) + "</svg>")
        resvg(svg, os.path.join(FRAMES, f"{name}{suffix}.png"))


def script_for(hexc, label):
    text = open(SCRIPT).read()
    want = f"LOCKUP_PAD = {canvas_units()[1]:.4f};"
    assert want in text, f"rime-os.script must say {want} (the canvas this generator draws)"
    new, n = re.subn(r"^HI_R = .*$", hi_line(hexc, label), text, count=1, flags=re.M)
    assert n == 1, "the script must have one HI_R line"
    return new


def main():
    acc = json.load(open(ACCENTS))
    base = acc["base"]
    os.makedirs(OUT, exist_ok=True)

    d = os.path.join(OUT, "rime-os")
    os.makedirs(d)
    for suffix, k in (("", 1), ("-hd", 2)):
        resvg(lockup(FG, "none"), os.path.join(d, f"lockup-base{suffix}.png"), canvas_px(k))
        resvg(prompt(PROMPT_PT * k), os.path.join(d, f"prompt{suffix}.png"))
    coloured(d, base)
    open(os.path.join(d, "rime-os.script"), "w").write(script_for(base, "Rime Blue"))
    open(os.path.join(d, "rime-os.plymouth"), "w").write(
        theme_file("rime-os", "Rime OS", "Rime OS boot splash: the Drift mark in Rime Blue"))
    if FRAMES:
        os.makedirs(FRAMES, exist_ok=True)
        frame(d, "rime-os")

    for nn, hexc in sorted(acc["slots"].items()):
        name = f"rime-os-accent-{nn}"
        d = os.path.join(OUT, name)
        os.makedirs(d)
        for img in NEUTRAL:
            for suffix in ("", "-hd"):
                os.symlink(f"../rime-os/{img}{suffix}.png", os.path.join(d, f"{img}{suffix}.png"))
        coloured(d, hexc)
        open(os.path.join(d, "rime-os.script"), "w").write(script_for(hexc, f"slot {nn}, hue {int(nn) * 15} deg"))
        open(os.path.join(d, f"{name}.plymouth"), "w").write(theme_file(
            name, f"Rime OS accent {nn}",
            f"Rime OS boot splash, the mark at hue {int(nn) * 15} deg (follows the owner's matugen accent)"))
        if FRAMES:
            frame(d, name)


if __name__ == "__main__":
    main()
