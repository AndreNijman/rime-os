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
| KDE Plasma | `share/icons/breeze-dark/places/22/start-here-kde-plasma-symbolic.svg`, its one colour made white, framed to its artwork | breeze-icons | LGPL-3.0-or-later |
| COSMIC | `share/icons/Cosmic/scalable/places/start-here-symbolic.svg`, its one colour made white, framed to its artwork | cosmic-icons | CC BY-SA 4.0 (the repository's README: "Cosmic Icons" by System76) |
| Rime Safe Graphics | Rime's Drift mark, `files/branding/ridge/templates/rime-symbol-small.svg.in` in the picker's text colour | this repository | Rime's own artwork (`docs/branding.md`) |

GNOME's foot is a symbolic icon: one flat colour, Adwaita's dark grey
(`#2e3436`), meant to be recoloured. On the login screen's dark background it is
white, the colour of the foot in GNOME's logo for dark backgrounds
(`gnome-logo-text-dark.svg` in gnome-control-center). That is the only change
Plasma's mark is Breeze Dark's symbolic one, the chevron and dots in the one
text colour Breeze sets through a stylesheet (`#fcfcfc`), made white the same
way. The 64 px artwork's coloured dots shrink to a pixel or two at the picker's
size.

COSMIC ships no logo in any of its packages, and none is in the pop-os
repositories (searched 2026-12-16: cosmic-epoch, cosmic-session,
cosmic-greeter, cosmic-initial-setup, cosmic-settings, cosmic-icons, the
pop-os website). Its glyph is therefore COSMIC's own start-here icon from
cosmic-icons, four rounded squares (the launcher's symbol), made white. It is
the icon COSMIC uses for itself, not a COSMIC logo.

Plasma's and COSMIC's icons draw their artwork inside a margin (3..19 of 22
units, 3..13 of 16), so at the picker's size they would look smaller than the
others. The build moves each one's `viewBox` in to 1 unit around the artwork
(2..20, 2..14); the artwork itself is untouched. These colour and frame changes
are the only edits made to any logo.

Rime Safe Graphics is Rime's recovery session, not a desktop project's, so on
NixOS it carries Rime's own Drift mark in the picker's text colour (read from
the greeter's palette at build time). The bootc image's picker has no icon
for it, so there Safe Graphics and Gaming Mode show the picker's generic desktop
icon, as does any session whose `Icon=` is missing or does not load.
