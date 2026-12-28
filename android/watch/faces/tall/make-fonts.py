#!/usr/bin/env python3
"""Makes the Rime Tall face's three fonts. Run it by hand after changing something; the results are committed.

    pip install fonttools skia-pathops
    ./make-fonts.py Figtree.ttf

tall.ttf and tall_thin.ttf hold Rime's drawn numerals, 0 to 9 and the colon, at two strokes. The drawings are those of
rime-shell's src/mobile/numerals.js: centre lines in a box, so that a thinner stroke is a lighter numeral and not a
squeezed one. One em is the height of a numeral. small.ttf is Figtree Medium (SIL Open Font License, see
OFL-Figtree.txt) cut down to Latin letters, figures and punctuation.
"""
import math
import sys
from pathlib import Path

import pathops
from fontTools import subset
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.cu2quPen import Cu2QuPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.svgLib.path import parse_path
from fontTools.ttLib import TTFont
from fontTools.varLib.instancer import instantiateVariableFont

OUT = Path(__file__).parent / "res/font"
H = 1000
WIDE = 430          # a numeral's width
GAP = 62            # between two numerals
SHARE = {"1": 0.62, ":": 0.34}
STROKES = {"tall": 88, "tall_thin": 22}


def lines(n, w, h, s):
    a = s / 2
    x0, x1, y0, y1 = a, w - a, a, h - a
    r, cx, m, end = (x1 - x0) / 2, w / 2, h * 0.47, s * 0.15

    def p(x, y): return f"{x:.2f} {y:.2f}"
    def M(x, y): return "M" + p(x, y)
    def L(x, y): return "L" + p(x, y)
    def A(x, y, back=False): return f"A{r:.2f} {r:.2f} 0 0 {0 if back else 1} {p(x, y)}"

    return {
        "0": lambda: M(x0, y0 + r) + A(x1, y0 + r) + L(x1, y1 - r) + A(x0, y1 - r) + "Z",
        "2": lambda: M(x0, y0 + r + end) + L(x0, y0 + r) + A(x1, y0 + r) + L(x1, h * 0.3)
        + f"C{p(x1, h * 0.58)} {p(x0, h * 0.6)} {p(x0, y1)}" + L(w, y1),
        "3": lambda: M(x0, y0 + r + end) + L(x0, y0 + r) + A(x1, y0 + r) + L(x1, m - r) + A(cx, m)
        + L(cx - r * 0.25, m) + M(cx, m) + A(x1, m + r) + L(x1, y1 - r) + A(x0, y1 - r) + L(x0, y1 - r - end),
        "4": lambda: M(x0 + r * 0.95 + s * 0.12, -s) + L(x0, h * 0.7) + L(w, h * 0.7)
        + M(x1 - r * 0.42, h * 0.42) + L(x1 - r * 0.42, h),
        "5": lambda: M(x1, y0) + L(x0, y0) + L(x0, h * 0.4 + r) + A(x1, h * 0.4 + r) + L(x1, y1 - r)
        + A(x0, y1 - r) + L(x0, y1 - r - end),
        "6": lambda: M(x1, y0 + r + end) + L(x1, y0 + r) + A(x0, y0 + r, True) + L(x0, y1 - r) + A(x1, y1 - r, True)
        + L(x1, h * 0.4 + r) + A(x0, h * 0.4 + r, True),
        "7": lambda: M(0, y0) + L(x1, y0) + L(x0 + r * 0.5, h + s),
        "8": lambda: M(x0, y0 + r) + A(x1, y0 + r) + L(x1, m - r) + A(x0, m - r) + "Z"
        + M(x0, m + r) + A(x1, m + r) + L(x1, y1 - r) + A(x0, y1 - r) + "Z",
        "9": lambda: M(x0, y1 - r - end) + L(x0, y1 - r) + A(x1, y1 - r, True) + L(x1, y0 + r) + A(x0, y0 + r, True)
        + L(x0, h * 0.6 - r) + A(x1, h * 0.6 - r, True),
    }[n]()


def one(w, h, s):
    a = s / 2
    x0, x1, y0, y1 = a * 0.8, w - a, a + w * 0.42, a * 1.3
    far = math.hypot(x1 - x0, y1 - y0)
    dx, dy = (x1 - x0) / far, (y1 - y0) / far
    nx, ny = dy * a, -dx * a

    def p(x, y): return f"{x:.2f} {y:.2f}"
    return (f"M{p(x0 + nx, y0 + ny)}L{p(x1 + nx, y1 + ny)}A{a:.2f} {a:.2f} 0 0 1 {p(x1 + a, y1)}L{p(x1 + a, h)}"
            f"L{p(x1 - a, h)}L{p(x1 - a, y0 - ny + dy / dx * (x1 - a - x0 + nx))}L{p(x0 - nx, y0 - ny)}Z")


def glyph(n, stroke):
    w = WIDE * SHARE.get(n, 1)
    drawn = pathops.Path()
    if n == ":":
        # A dot's radius is 0.58 of the stroke. A thin numeral's needs more, or it is lost.
        r = max(0.58 * stroke, 20)
        d = "".join(f"M{w / 2 - r} {y}a{r} {r} 0 1 1 {2 * r} 0a{r} {r} 0 1 1 {-2 * r} 0Z" for y in (H * 0.36, H * 0.64))
        parse_path(d, drawn.getPen())
    elif n == "1":
        parse_path(one(w, H, stroke), drawn.getPen())
    else:
        parse_path(lines(n, w, H, stroke), drawn.getPen())
        drawn.stroke(stroke, pathops.LineCap.BUTT_CAP, pathops.LineJoin.ROUND_JOIN, 4)
    drawn.convertConicsToQuads()
    box = pathops.Path()
    parse_path(f"M0 0H{w}V{H}H0Z", box.getPen())
    drawn = pathops.op(drawn, box, pathops.PathOp.INTERSECTION, fix_winding=True)
    pen = TTGlyphPen(None)
    # Up is down in SVG, and half of the gap goes on either side.
    drawn.draw(TransformPen(Cu2QuPen(pen, 0.5, reverse_direction=True), (1, 0, 0, -1, GAP / 2, H)))
    return pen.glyph(), round(w + GAP)


def numerals(name, stroke):
    chars = "0123456789:"
    order = [".notdef"] + [f"uni{ord(c):04X}" for c in chars]
    glyphs, widths = {".notdef": TTGlyphPen(None).glyph()}, {".notdef": 500}
    for c, g in zip(chars, order[1:]):
        glyphs[g], widths[g] = glyph(c, stroke)
    fb = FontBuilder(H, isTTF=True)
    fb.setupGlyphOrder(order)
    fb.setupCharacterMap({ord(c): g for c, g in zip(chars, order[1:])})
    fb.setupGlyf(glyphs)
    fb.setupHorizontalMetrics({g: (widths[g], fb.font["glyf"][g].xMin if glyphs[g].numberOfContours else 0) for g in order})
    fb.setupHorizontalHeader(ascent=H, descent=0)
    fb.setupNameTable({"familyName": "Rime Tall", "styleName": "Thin" if "thin" in name else "Regular"})
    fb.setupOS2(sTypoAscender=H, sTypoDescender=0, sTypoLineGap=0, usWinAscent=H, usWinDescent=0)
    fb.setupPost(keepGlyphNames=False)
    fb.font["head"].created = fb.font["head"].modified = 0
    fb.font.recalcTimestamp = False
    fb.save(OUT / f"{name}.ttf")


def small(source):
    font = TTFont(source, recalcTimestamp=False)
    instantiateVariableFont(font, {"wght": 500}, inplace=True)
    options = subset.Options(layout_features=["kern", "mark", "ccmp", "locl"], hinting=False, notdef_outline=True)
    s = subset.Subsetter(options)
    s.populate(unicodes=[*range(0x20, 0x7F), *range(0xA0, 0x180), 0x2019, 0x202F])
    s.subset(font)
    font.save(OUT / "small.ttf")


for name, stroke in STROKES.items():
    numerals(name, stroke)
small(sys.argv[1])
