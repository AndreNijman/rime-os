#!/usr/bin/env python3
"""Write the vector sources of the boot splash's Drift images, for make-splash-art.sh to render.

    drift-art.py <mark colour> <word colour> <out dir>

Reads the masters in ../ridge/src/ (the Drift symbol and the outlined `rime` wordmark) and writes:

  plate-bottom.svg       the bottom plate alone, at rest
  plate-top-0..5.svg     the top plate alone: 5 is its rest position, 0 is SLIDE units back along the cut
                         (up and right), the others evenly between. The splash crossfades neighbours to slide it.
  wordmark.svg           the wordmark in the given colour

Every plate image shares ONE canvas (CANVAS below, in master units), large enough for the displaced plate plus a
unit of margin for anti-aliasing, so the script places all seven sprites at the same pixel and only fades them.
rime-os.script hard-codes these numbers (PLATE_W, PLATE_H, PLATE_CY): change them together.

Standard library only.
"""
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "ridge", "src")
SLIDE = 5.0           # master units the top plate travels (the master is 44 units wide, 36.194 tall)
STEPS = 5             # plate-top-0 .. plate-top-STEPS
DX, DY = math.cos(math.radians(30)), -math.sin(math.radians(30))   # back along the cut: right and up
CANVAS = (-1.0, -1.0 + SLIDE * DY, 46.0, 36.194 + 2.0 - SLIDE * DY)   # x, y, w, h


def fmt(v):
    v = round(v, 3)
    return ("%.3f" % v).rstrip("0").rstrip(".") if v != int(v) else str(int(v))


def plates():
    text = open(os.path.join(SRC, "rime-drift-symbol.svg")).read()
    out = {}
    for pid, pts in re.findall(r'<polygon id="(\w+)" points="([^"]+)"', text):
        out[pid] = [tuple(float(v) for v in p.split(",")) for p in pts.split()]
    if sorted(out) != ["bottom", "top"]:
        sys.exit("rime-drift-symbol.svg: expected polygons top and bottom")
    return out


def canvas(body):
    x, y, w, h = CANVAS
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{fmt(x)} {fmt(y)} {fmt(w)} {fmt(h)}" '
            f'width="{fmt(w)}" height="{fmt(h)}">{body}</svg>\n')


def poly(pts, colour, dx=0.0, dy=0.0):
    return f'<polygon fill="{colour}" points="{" ".join(f"{fmt(px + dx)},{fmt(py + dy)}" for px, py in pts)}"/>'


def main():
    mark, word, out = sys.argv[1:4]
    os.makedirs(out, exist_ok=True)
    p = plates()
    with open(os.path.join(out, "plate-bottom.svg"), "w") as f:
        f.write(canvas(poly(p["bottom"], mark)))
    for k in range(STEPS + 1):
        d = SLIDE * (STEPS - k) / STEPS
        with open(os.path.join(out, f"plate-top-{k}.svg"), "w") as f:
            f.write(canvas(poly(p["top"], mark, d * DX, d * DY)))
    w = open(os.path.join(SRC, "rime-wordmark.svg")).read().replace('fill="#212224"', f'fill="{word}"')
    with open(os.path.join(out, "wordmark.svg"), "w") as f:
        f.write(w)
    x, y, cw, ch = CANVAS
    print(f"canvas {fmt(cw)} x {fmt(ch)} units; mark centre y {fmt(36.194 / 2 - y)} units from its top")


if __name__ == "__main__":
    main()
