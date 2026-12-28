"""Rime's icons for GTK's apps: folders, files and the starting apps, each one shape cut on the 30 degree line of
Rime's mark, with the top half slid one step along it. The shapes are the home screen's, on its grid of 64.

usage: draw.py THEME_DIR"""
import pathlib
import sys

FOLDER, PAGE, INK, GROUND, WHITE = "#8f8f8f", "#c8c8c8", "#151515", "#262626", "#ffffff"

CUT = ('<clipPath id="hi"><path d="M-8 -20H72V7.7L-8 53.9Z"/></clipPath>'
       '<clipPath id="lo"><path d="M-8 56.3 72 10.1V84H-8Z"/></clipPath>')


def cut(shape):
    return (f'<g clip-path="url(#lo)" transform="translate(1.3 -.2)">{shape}</g>'
            f'<g transform="translate(-2.9 1.2)"><g clip-path="url(#hi)">{shape}</g></g>')


def fill(d, colour):
    return f'<path d="{d}" fill="{colour}"/>'


def line(d, colour, width):
    return f'<path d="{d}" fill="none" stroke="{colour}" stroke-width="{width}" stroke-linecap="round" stroke-linejoin="round"/>'


def svg(body, box="0 0 64 64"):
    return f'<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128" viewBox="{box}"><defs>{CUT}</defs>{body}</svg>\n'


# --- Signs, about 12 wide around 0,0: what a folder is for, or what is in a file.
SIGNS = {
    "documents": lambda c: line("M-4 -4.5H4M-4 0H4M-4 4.5H1", c, 2.4),
    "download": lambda c: line("M0 -6V3M-4 -.8 0 3.2 4 -.8M-5 7H5", c, 2.4),
    "music": lambda c: fill("M-2.2 -5.4 5.4 -7V3.6A2.5 2.5 0 1 1 3.2 1.2V-3.2L0 -2.5V5.4A2.5 2.5 0 1 1 -2.2 3Z", c),
    "pictures": lambda c: fill("M-8 5.5-3 -1.5.2 2.6 3 -1 8 5.5Z", c) + f'<circle cx="-2.6" cy="-5" r="2" fill="{c}"/>',
    "videos": lambda c: fill("M-4 -6.2V6.2L6.4 0Z", c),
    "share": lambda c: line("M-4.5 0 4 -4.6M-4.5 0 4 4.6", c, 2) + "".join(
        f'<circle cx="{x}" cy="{y}" r="2.6" fill="{c}"/>' for x, y in ((-4.8, 0), (4.4, -4.8), (4.4, 4.8))),
    "remote": lambda c: f'<circle r="6.2" fill="none" stroke="{c}" stroke-width="2.2"/>' + line("M-6 0H6M0 -6C-3.4 -2.6-3.4 2.6 0 6M0 -6C3.4 -2.6 3.4 2.6 0 6", c, 1.8),
    "templates": lambda c: line("M-5.5 -5.5H2.5V2.5H-5.5ZM-1 5.8H5.8V-1", c, 2.2),
    "home": lambda c: fill("M0 -7 7 -1V6.5H2V1.5H-2V6.5H-7V-1Z", c),
    "desktop": lambda c: line("M-6.5 -5H6.5V3H-6.5ZM-3 6.8H3", c, 2.2),
    "star": lambda c: fill("M0 -7 2.1 -2.4 7 -1.9 3.3 1.5 4.4 6.4 0 3.8-4.4 6.4-3.3 1.5-7 -1.9-2.1 -2.4Z", c),
    "open": lambda c: line("M-5 0H5M1.4 -3.8 5.2 0 1.4 3.8", c, 2.4),
    "code": lambda c: line("M-3 -4.8-7 0-3 4.8M3 -4.8 7 0 3 4.8", c, 2.4),
    "run": lambda c: line("M-5.5 -4.6-1 0-5.5 4.6M1.5 5H6", c, 2.4),
    "sheet": lambda c: line("M-6.5 -5H6.5V5H-6.5ZM-6.5 0H6.5M-1.5 -5V5", c, 1.9),
    "slides": lambda c: line("M-6.5 -5.5H6.5V3H-6.5ZM0 3V6.5", c, 2.2),
    "drawing": lambda c: line("M-5.5 5.5-4.6 1.6 3.4 -6.2 6.2 -3.4-1.6 4.6Z", c, 2.2),
    "font": lambda c: line("M-5 6 0 -6 5 6M-3.3 2H3.3", c, 2.4),
    "person": lambda c: f'<circle cy="-3.6" r="3.3" fill="{c}"/>' + fill("M-6.2 6.6A6.2 5.4 0 0 1 6.2 6.6Z", c),
    "seal": lambda c: f'<circle cy="-2" r="4.4" fill="none" stroke="{c}" stroke-width="2.4"/>' + fill("M-3 2.8V8L0 6.2 3 8V2.8Z", c),
    "part": lambda c: line("M-5.5 -5.5H5.5V5.5H-5.5ZM-2 -8V-6M2 -8V-6M-2 6V8M2 6V8M-8 -2H-6M-8 2H-6M6 -2H8M6 2H8", c, 1.9),
    "link": lambda c: line("M-5 5 5 -5M-1.5 -5H5V1.5", c, 2.4),
    "none": lambda c: "",
}


def sign(name, colour, x, y, scale=1.0):
    return f'<g transform="translate({x} {y}) scale({scale})">{SIGNS[name](colour)}</g>'


# --- Folders, files and drives, filling the grid: they stand on the page itself.
def folder(name):
    shape = fill("M9.5 9H24l7.500 8H54.500A6.500 6.500 0 0 1 61 23.500V49a6.500 6.500 0 0 1-6.500 6.500H9.500A6.500 6.500 0 0 1 3 49V15.500A6.500 6.500 0 0 1 9.500 9Z", FOLDER)
    return svg(cut(shape) + sign(name, INK, 45.5, 41.5, 1.3))


def page(name):
    shape = fill("M15 4H49a5 5 0 0 1 5 5V43.500L37.500 60H15a5 5 0 0 1-5-5V9a5 5 0 0 1 5-5Z", PAGE)
    return svg(cut(shape) + sign(name, INK, 35, 45, 1.05))


def drive(name):
    shape = fill("M10 14H54a6 6 0 0 1 6 6V44a6 6 0 0 1-6 6H10a6 6 0 0 1-6-6V20a6 6 0 0 1 6-6Z", FOLDER)
    return svg(cut(shape) + sign(name, INK, 47, 40, 1.05))


def trash(full):
    body = fill("M12 20H52L49 53.500A6 6 0 0 1 43 59H21a6 6 0 0 1-6-5.500Z", FOLDER) + fill("M25 6H39l2 5H54a2.500 2.500 0 0 1 0 5H10a2.500 2.500 0 0 1 0-5H23Z", FOLDER)
    return svg(cut(body) + (sign("documents", INK, 38, 44, 1.1) if full else ""))


PLACES = {
    "folder": "none", "folder-open": "open", "folder-drag-accept": "open", "folder-documents": "documents",
    "folder-download": "download", "folder-music": "music", "folder-pictures": "pictures", "folder-videos": "videos",
    "folder-publicshare": "share", "folder-remote": "remote", "folder-templates": "templates", "inode-directory": "none",
    "network-workgroup": "remote", "user-bookmarks": "star", "user-desktop": "desktop", "user-home": "home",
}
FILES = {
    "text-x-generic": "documents", "text-x-preview": "documents", "text-x-script": "code", "text-html": "remote",
    "application-x-generic": "none", "application-x-executable": "run", "application-x-sharedlib": "part",
    "application-x-addon": "part", "application-x-firmware": "part", "application-certificate": "seal",
    "audio-x-generic": "music", "video-x-generic": "videos", "image-x-generic": "pictures", "font-x-generic": "font",
    "inode-symlink": "link", "model": "templates", "package-x-generic": "download", "x-package-repository": "download",
    "x-office-addressbook": "person", "x-office-document": "documents", "x-office-document-template": "documents",
    "x-office-drawing": "drawing", "x-office-presentation": "slides", "x-office-presentation-template": "slides",
    "x-office-spreadsheet": "sheet", "x-office-spreadsheet-template": "sheet",
}
DRIVES = {
    "drive-harddisk": "none", "drive-multidisk": "none", "drive-removable-media": "none", "media-removable": "none",
    "media-flash": "none", "network-server": "remote",
}

# --- Apps: white on the home screen's ground.
APPS = {
    "mail": lambda: cut('<rect x="12.5" y="17" width="39" height="30" rx="5" fill="#fff"/>' + line("m16 22.500 16 12 16-12", GROUND, 3)),
    "weather": lambda: cut(fill("M23 47a10 10 0 0 1-1-20 13.500 13.500 0 0 1 25.500-1A10.700 10.700 0 0 1 43 47Z", WHITE)),
    "music": lambda: cut(fill("M26.500 19.200 47 14.500v24.300a6.300 6.300 0 1 1-4.500-6V24.200l-11.500 2.700v17.300a6.300 6.300 0 1 1-4.500-6Z", WHITE)),
    "contacts": lambda: cut('<circle cx="32" cy="23" r="9.5" fill="#fff"/>' + fill("M13.500 50.500C13.500 41 21 36.500 32 36.500S50.500 41 50.500 50.500Z", WHITE)),
    "passwords": lambda: cut(line("M23.500 30V22.500a8.500 8.500 0 0 1 17 0V30", WHITE, 5) + '<rect x="15.5" y="28" width="33" height="23" rx="5.5" fill="#fff"/>'),
    "videos": lambda: cut('<path d="M22 16.500V47.500L48.500 32Z" fill="#fff" stroke="#fff" stroke-width="5" stroke-linejoin="round"/>'),
    "documents": lambda: cut(fill("M21 12.500H37L47 22.500V47.500a4 4 0 0 1-4 4H21a4 4 0 0 1-4-4v-31a4 4 0 0 1 4-4Z", WHITE) + line("M24 40H40M24 32H31", GROUND, 3)),
    "recorder": lambda: cut('<rect x="24.500" y="11.500" width="15" height="25" rx="7.500" fill="#fff"/>') + line("M18.500 31A13.500 13.500 0 0 0 45.500 31M32 45V51.500", WHITE, 4),
}
APP_IDS = {
    "org.gnome.Geary": "mail", "org.gnome.Weather": "weather", "com.github.neithern.g4music": "music",
    "org.gnome.Contacts": "contacts", "org.gnome.World.Secrets": "passwords", "org.gnome.Showtime": "videos",
    "org.gnome.Papers": "documents", "org.kde.krecorder": "recorder",
}


def app(name):
    # Drawn larger on its ground than at home, where the ground is wider than any picture set into it.
    return svg(f'<rect width="64" height="64" rx="19" fill="{GROUND}"/><g transform="translate(32 32) scale(1.1) translate(-32 -32)">{APPS[name]()}</g>')


def main():
    theme = pathlib.Path(sys.argv[1])
    drawn = {("places", n): folder(s) for n, s in PLACES.items()}
    drawn |= {("mimetypes", n): page(s) for n, s in FILES.items()}
    drawn |= {("devices", n): drive(s) for n, s in DRIVES.items()}
    drawn |= {("places", "user-trash"): trash(False), ("places", "user-trash-full"): trash(True)}
    drawn |= {("apps", n): app(s) for n, s in APP_IDS.items()}
    for (kind, name), picture in drawn.items():
        file = theme / "scalable" / kind / f"{name}.svg"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(picture)


main()
