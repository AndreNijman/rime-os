# Session logos the login screen shows

The session picker draws each desktop's logo to the left of its name. It reads
the path from the session entry's `Icon=` line. A logo comes from the package
that provides the desktop whenever that package ships one. The three below are
vendored because their packages ship no logo: Hyprland's and niri's in any
distribution, labwc's in Fedora's (the bootc image) only.

| File | What it is | Source | Licence |
|---|---|---|---|
| `hyprland.svg` | The official Hyprland short logo, byte for byte. | `https://hypr.land/imgs/logo/hyprland_short.svg`, fetched 2026-12-15 (sha256 `c7e675df…ffe4ca`). | "Hyprland" and the logo are trademarks of Hyprland Development. Its trademark policy lets a project use the official logo, unaltered, to identify Hyprland as a component it uses. The policy states no copyright licence for the file, and the BSD-3-Clause licence of Hyprland's code does not cover it. |
| `niri.svg` | niri's simple icon (`niri-icon-smol.svg`, the single-colour version for small sizes), byte for byte. | The niri repository, `docs/wiki/logo/niri-icon-smol.svg` at commit `c69464c1288789020d9a086f86c970a7dc49b8c7` (sha256 `28567614…1f18bd`). | CC BY-SA ("All versions of the logo are licensed under CC BY-SA", niri's Name and Logo page). Logo by the niri project. |

| `labwc.svg` | labwc's logo ("labwc logo #2"), byte for byte. | labwc's `data/labwc.svg`, as installed by the NixOS labwc 0.20.2 package at `share/icons/hicolor/scalable/apps/labwc.svg` (sha256 `ad64d4e5…bfaf`). | CC BY-SA 4.0, stated in the file. Logo by Johan Malm. |

No file is recoloured, cropped or otherwise edited. Replacing one means
fetching the new upstream file and updating its row here.

The other logos are not files in this repository. The NixOS build copies each
from a package at build time (`nix/modules/desktop.nix`, `nix/desktops/default.nix`):

| Session | File | Package | Licence |
|---|---|---|---|
| labwc (NixOS) | `share/icons/hicolor/scalable/apps/labwc.svg`, the same file as `labwc.svg` above | labwc | CC BY-SA 4.0 (stated in the file) |
| GNOME | `share/icons/Adwaita/symbolic/places/start-here-symbolic.svg`, its one colour made white | adwaita-icon-theme | LGPL-3.0-or-later or CC-BY-SA-3.0 |
| KDE Plasma | `share/icons/breeze-dark/places/32/start-here-kde.svg` | breeze-icons | LGPL-3.0-or-later |

GNOME's foot is a symbolic icon: one flat colour, Adwaita's dark grey
(`#2e3436`), meant to be recoloured. On the login screen's dark background it is
white, the colour of the foot in GNOME's logo for dark backgrounds
(`gnome-logo-text-dark.svg` in gnome-control-center). That is the only change
made to any logo. Plasma's comes from Breeze Dark, the Breeze variant for dark
backgrounds, at 32 px: Breeze's artwork for small sizes, the chevron and dots in
one light colour. The 64 px artwork's coloured dots shrink to a pixel or two at
the picker's size. COSMIC ships no logo in
any of its packages, so COSMIC, Rime Safe Graphics and Gaming Mode show the
picker's generic desktop icon.
