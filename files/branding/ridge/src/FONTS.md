# Wordmark typeface

The wordmark in this directory is an OUTLINE: no font is needed to use, render or regenerate any brand asset.
`outline-wordmarks.py` drew it once from the font below; run it again only to change the typeface or the tracking.

| Wordmark | Typeface | Instance | Tracking | Licence |
|---|---|---|---|---|
| `rime` (`rime-wordmark.svg`) | Archivo (`Archivo[wdth,wght].ttf`, or its static instance `ArchivoExpanded-SemiBold.ttf`) | wdth 125, wght 600 (Archivo Expanded SemiBold) | -0.012 em | SIL OFL 1.1, `OFL-Archivo.txt` |

The i's tittle is not the font's dot: `outline-wordmarks.py` replaces it with a pointy-top hexagon, the Drift mark's
own shape, 1.06 times the width of the dot and centred where the dot was.

Source of the font: Google Fonts, family Archivo (Omnibus-Type, version 2.001). The committed outline was drawn
from the static instance Archivo Expanded SemiBold. The variable font in the google/fonts tree (`ofl/archivo/`,
nixpkgs `google-fonts.override { fonts = [ "Archivo" ]; }`) instanced at wdth 125, wght 600 is the same design.

The OFL allows embedding the outlined glyphs in a logo; the licence text sits next to the outline so the
attribution travels with it. The font was not renamed or modified, and is not redistributed here.

The Origin brand's wordmark (Golos Text 600) went with the Origin mark.
