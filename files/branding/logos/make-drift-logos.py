#!/usr/bin/env python3
"""Draw the bootc image's logo files: the Drift mark in each colourway, square and transparent.

    make-drift-logos.py            (from anywhere; writes next to this file)

For each colourway directory: rime-drift-<name>.svg (the vector, on a 512 x 512 canvas), rime-drift-<name>.png
(512 px) and rime-drift-<name>-{16,32,64,128,256,512,1024}.png. The mark is one flat colour, centred, its width
15/16 of the side (as the NixOS square symbol); 24 px and smaller use the small-size master, whose wider gap stays
open. The geometry comes from ../ridge/src/rime-drift-symbol{,-small}.svg; Containerfile.base installs the
chartreuse set as the hicolor icon rime-os-logo.

Needs python3 (standard library) and resvg on PATH. The outputs are committed; rerun only when a master changes.
"""
import os
import re
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "..", "ridge", "src")
WAYS = {"chartreuse": ("chartreuse", "#D9F99D"), "gold": ("gold", "#FDE047"),
        "mono-black": ("black", "#000000"), "mono-white": ("white", "#FFFFFF")}
SIZES = [16, 32, 64, 128, 256, 512, 1024]
SMALL_MAX = 24
SIDE = 512.0


def polygons(name):
    return re.findall(r'<polygon id="(\w+)" points="([^"]+)"', open(os.path.join(SRC, name)).read())


def svg(colour, small):
    polys = polygons("rime-drift-symbol-small.svg" if small else "rime-drift-symbol.svg")
    s = SIDE * 15 / 16 / 44
    tx, ty = (SIDE - 44 * s) / 2, (SIDE - 36.194 * s) / 2
    body = "".join(f'<polygon id="{i}" points="{p}"/>' for i, p in polys)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">\n'
            f'  <title>Rime Drift mark{" (small-size master)" if small else ""}</title>\n'
            f'  <g fill="{colour}" transform="translate({tx:.3f} {ty:.3f}) scale({s:.5f})">{body}</g>\n</svg>\n')


def main():
    for d, (name, colour) in WAYS.items():
        out = os.path.join(HERE, d)
        os.makedirs(out, exist_ok=True)
        for f in os.listdir(out):
            if f.startswith(("rime-spark-", "rime-drift-")):
                os.remove(os.path.join(out, f))
        big = os.path.join(out, f"rime-drift-{name}.svg")
        open(big, "w").write(svg(colour, False))
        small = os.path.join(out, ".small.svg")
        open(small, "w").write(svg(colour, True))
        subprocess.run(["resvg", "-w", "512", big, os.path.join(out, f"rime-drift-{name}.png")], check=True)
        for n in SIZES:
            subprocess.run(["resvg", "-w", str(n), small if n <= SMALL_MAX else big,
                            os.path.join(out, f"rime-drift-{name}-{n}.png")], check=True)
        os.remove(small)


if __name__ == "__main__":
    main()
