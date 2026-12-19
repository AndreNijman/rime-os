#!/usr/bin/env python3
"""Outline the wordmark into src/*.svg so no font is needed at runtime.

Run once when the typeface or the tracking changes (make-ridge-assets.sh never needs the fonts):

  nix shell --impure --expr 'let p = (builtins.getFlake "github:NixOS/nixpkgs/<rev in flake.lock>")
    .legacyPackages.x86_64-linux; in p.python3.withPackages (q: [ q.fonttools ])' \
    --command python3 outline-wordmarks.py <fonts dir>...

where the <fonts dir>s hold one of the TTFs named in WORDMARKS: the variable font (instanced at the axes given) or
the static instance (FONTS.md). Coordinates are font units with the y axis flipped; y = 0 is the top of the ink.

The i's tittle is not the font's: it is replaced by a pointy-top hexagon, the Drift mark's own shape, of the same
width as the font's dot and centred where the dot was.
"""
import math
import os
import sys

from fontTools.pens.boundsPen import BoundsPen
from fontTools.pens.recordingPen import RecordingPen
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

HERE = os.path.dirname(os.path.abspath(__file__))
FONTS = sys.argv[1:] or ["."]

# text, font files (first found wins), variation axes, tracking (em, between letters), metric, output
WORDMARKS = [
    ("rime", ["Archivo[wdth,wght].ttf", "ArchivoExpanded-SemiBold.ttf"], {"wdth": 125, "wght": 600}, -0.012,
     "xheight", "rime-wordmark.svg"),
]
HEX_K = math.cos(math.radians(30))  # a pointy-top hexagon's width / its height
HEX_GROW = 1.06                     # the hexagon's width / the font's square dot's width


def fmt(v):
    return ("%.1f" % v).rstrip("0").rstrip(".")


def contours(glyph):
    rp = RecordingPen()
    glyph.draw(rp)
    out, cur = [], []
    for op, args in rp.value:
        cur.append((op, args))
        if op in ("closePath", "endPath"):
            out.append(cur)
            cur = []
    return out


def replay(contour, pen):
    for op, args in contour:
        getattr(pen, op)(*args)


def outline(text, paths, axes, track, metric, out):
    found = [os.path.join(d, p) for p in paths for d in FONTS if os.path.exists(os.path.join(d, p))]
    if not found:
        sys.exit(f"none of {paths} in {FONTS}")
    font = TTFont(found[0])
    if "fvar" in font:
        font = instancer.instantiateVariableFont(font, axes)
    upm = font["head"].unitsPerEm
    os2 = font["OS/2"]
    gs, cmap, hmtx = font.getGlyphSet(), font.getBestCmap(), font["hmtx"]
    x, placed, tittle = 0.0, [], None
    for ch in text:
        name = cmap[ord(ch)]
        for c in contours(gs[name]):
            bp = BoundsPen(gs)
            replay(c, TransformPen(bp, (1, 0, 0, 1, x, 0)))
            if ch == "i" and bp.bounds[1] > os2.sxHeight * 0.9:
                tittle = bp.bounds
            else:
                placed.append((c, x))
        x += hmtx[name][0] + track * upm
    if tittle is None:
        sys.exit("no tittle found on the i")
    tcx, tcy = (tittle[0] + tittle[2]) / 2, (tittle[1] + tittle[3]) / 2
    r = (tittle[2] - tittle[0]) / (2 * HEX_K) * HEX_GROW
    hexagon = [(tcx + r * math.cos(math.radians(a)), tcy + r * math.sin(math.radians(a)))
               for a in (90, 30, -30, -90, -150, 150)]
    bp = BoundsPen(gs)
    for c, dx in placed:
        replay(c, TransformPen(bp, (1, 0, 0, 1, dx, 0)))
    for p in hexagon:
        bp.moveTo(p)
        bp.closePath()
    x0, y0, x1, y1 = bp.bounds
    svgs = []
    for c, dx in placed:
        sp = SVGPathPen(gs, ntos=fmt)
        replay(c, TransformPen(sp, (1, 0, 0, -1, dx - x0, y1)))
        svgs.append(sp.getCommands())
    # one <path> per letter, as before: merge the contours of each letter
    letters, i = [], 0
    for ch in text:
        n = len([c for c in contours(gs[cmap[ord(ch)]])]) - (1 if ch == "i" else 0)
        letters.append("".join(svgs[i:i + n]))
        i += n
    hex_d = "M" + "L".join(f"{fmt(px - x0)} {fmt(y1 - py)}" for px, py in hexagon) + "Z"
    letters[text.index("i")] += hex_d
    unit = os2.sxHeight if metric == "xheight" else os2.sCapHeight
    family = font["name"].getDebugName(4)
    body = "\n".join(f'    <path d="{d}"/>' for d in letters)
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {fmt(x1 - x0)} {fmt(y1 - y0)}" '
           f'width="{fmt(x1 - x0)}" height="{fmt(y1 - y0)}" data-baseline="{fmt(y1)}" data-{metric}="{unit}">\n'
           f'  <title>{text}: {family} {axes}, tracking {track} em, hexagon tittle, outlined (no font needed)</title>\n'
           f'  <g fill="#212224">\n{body}\n  </g>\n</svg>\n')
    with open(os.path.join(HERE, out), "w") as f:
        f.write(svg)
    print(out, family, axes, "upm", upm, metric, unit, "ink", round(x1 - x0), "x", round(y1 - y0))


for spec in WORDMARKS:
    outline(*spec)
