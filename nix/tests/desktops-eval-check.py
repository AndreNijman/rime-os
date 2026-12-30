"""checks.desktops-eval: see nix/tests/desktops.nix. argv: facts.json sources.json."""
import json
import re
import sys

inp = json.load(open(sys.argv[1]))
sources = json.load(open(sys.argv[2]))
variants = inp["variants"]
look = inp["look"]
failures, passed = [], 0


def check(ok, what):
    global passed
    if ok:
        passed += 1
        print(f"ok: {what}")
    else:
        failures.append(what)
        print(f"FAIL: {what}")


WALLPAPER = look["wallpaper"]
ACCENT = look["accent"].lower()
ACCENT_RGB = ",".join(map(str, look["accentRgb"]))

# One accent: look.nix (the brand palette), the greeter's mark and Rime Shell's mark.
greeter = re.findall(r'edition === "rime"\s*\?\s*"(#[0-9a-fA-F]{6})"', open(sources["greeter"]).read())
check(greeter == [ACCENT], f"the greeter's Drift mark is look.nix's accent {ACCENT} ({greeter})")
shell = re.findall(r'brandAccent:\s*"(#[0-9a-fA-F]{6})"', open(sources["shell"]).read())
check([x.lower() for x in shell] == [ACCENT], f"Rime Shell's Drift mark (RimeMark.qml brandAccent) is {ACCENT} ({shell})")
check(ACCENT_RGB == ",".join(str(int(ACCENT[i:i + 2], 16)) for i in (1, 3, 5)), f"look.nix's accentRgb is {ACCENT} ({ACCENT_RGB})")
# One cursor: the one Rime's Hyprland session exports.
session = open(sources["session"]).read()
cursor = (re.findall(r'hl\.env\("XCURSOR_THEME", "([^"]+)"\)', session), re.findall(r'hl\.env\("XCURSOR_SIZE", "([^"]+)"\)', session))
check(cursor == ([look["cursor"]["theme"]], [str(look["cursor"]["size"])]),
      f"look.nix's cursor is the one Rime's Hyprland session exports ({cursor})")
GNOME_LOOK = {"color-scheme": look["colorScheme"], "accent-color": look["gnomeAccent"],
              "cursor-theme": look["cursor"]["theme"], "cursor-size": look["cursor"]["size"]}
KDEGLOBALS = (f"[General]\nAccentColor={ACCENT_RGB}\naccentColorFromWallpaper=false\n\n"
              "[KDE]\nLookAndFeelPackage=org.rimeos.desktop\n")
RIME_SESSIONS = {"hyprland", "niri", "rime-labwc", "rime-safe-graphics"}
APPS_BIN = "/nix/var/nix/profiles/rime-apps/bin"
plain = variants["plain"]
# The opt-in anti-cheat entry (docs/nixos/anticheat.md) `requires` gaming: only the two gaming bases get a twin, and
# none while the catalogue does not offer it.
# A mutant (desktops.nix) evaluates only the variants it names; the checks on the whole set are left to the real run.
if not inp.get("subset"):
    plain_sets = {n: v for n, v in variants.items() if "anticheat" not in n.split("-")}
    twins = sorted(n for n in variants if "anticheat" in n.split("-"))
    check(len(plain_sets) == 4 * 2 ** len(inp["ids"]),
          f"{len(plain_sets)} release variants without the anti-cheat entry (4 bases x every combination of "
          f"{len(inp['ids'])} desktops)")
    want_twins = 2 * 2 ** len(inp["ids"]) if inp["anticheatOffered"] else 0
    check(len(twins) == want_twins,
          f"{len(twins)} anti-cheat twins == {want_twins} (offered: {inp['anticheatOffered']}; the 2 gaming bases x "
          f"every combination of {len(inp['ids'])} desktops when offered)")
    check(all("gaming" in n.split("-") and "-".join(p for p in n.split("-") if p != "anticheat") in plain_sets
              for n in twins),
          "every anti-cheat variant carries gaming and is the twin of a variant without it")
    check(any(sorted(v["desktops"]) == sorted(inp["ids"]) for v in variants.values()), "a variant carries every desktop")
for name, v in sorted(variants.items()):
    check(f"-nixos-system-rime-{name}-" in v["toplevel"], f"{name}: evaluates to its own toplevel")
    check(v["desktops"] == v["wanted"], f"{name}: carries exactly the desktops its name says ({v['desktops']} == {v['wanted']})")
    check(v["askPassword"] is not None, f"{name}: programs.ssh.askPassword has a value ({v['askPassword']})")
    if "gnome" in v["desktops"]:
        check("seahorse" in (v["askPassword"] or ""), f"{name}: ssh asks through GNOME's askpass ({v['askPassword']})")
    check(v["ppd"] is False, f"{name}: power-profiles-daemon is off")
    check(v["system76Power"] is False, f"{name}: system76-power is off")
    for where, found in v["forbiddenPackages"].items():
        check(found == [], f"{name}: no power-profiles-daemon/system76-power package in {where} ({found})")
    check(v["loginKwallet"] is False, f"{name}: no pam_kwallet in the login stack greetd uses (D12)")
    check(v["appStores"] == [], f"{name}: no desktop app store is installed ({v['appStores']})")
    check(not v["setEnvHasQt6ct"], f"{name}: qt6ct is not in /etc/set-environment")
    check(not v["setEnvHasElectronHint"], f"{name}: ELECTRON_OZONE_PLATFORM_HINT is not in /etc/set-environment")
    # No desktop's Qt theme reaches another's session (D7): none is global.
    check(not v["setEnvHasQtTheme"], f"{name}: no QT_QPA_PLATFORMTHEME in /etc/set-environment ({v['qtTheme']})")
    # An app `rime install` puts in the rime-apps profile is found by its bare name in every session, from the login
    # on and without one after the install (the profile does not exist until the first install; PATH names it anyway).
    bins = [p + "/bin" for p in v["profiles"]]
    check(APPS_BIN in bins, f"{name}: the rime-apps profile is in environment.profiles ({v['profiles']})")
    # Its PATH lines: the profiles' one, and the ones that put ~/.local/bin (localBinInPath) and the wrappers first.
    login_path = [e for line in v["setEnvPath"] for e in line.split('"')[1].split(":")]
    check(all(b in login_path for b in bins),
          f"{name}: /etc/set-environment's PATH (every login shell, so GNOME, Plasma, COSMIC and niri) has every profile")
    sys_path = v["systemdPath"].strip()
    check(sys_path.startswith('PATH="') and all(b in sys_path.split('"')[1].split(":") for b in bins),
          f"{name}: environment.d's PATH (the user manager before a session imports one) has every profile")
    session_path = v["rimeSessionPath"].split(":")
    check(session_path == [v["wrapperDir"]] + bins,
          f"{name}: the PATH Rime's Hyprland and labwc sessions set is the wrappers then every profile, in order "
          f"({v['rimeSessionPath']})")
    wrappers = v["sessionWrappers"]
    check(len(wrappers) >= 4, f"{name}: the session wrappers are read ({[w['name'] for w in wrappers]})")
    for w in wrappers:
        check(re.search(r"(^|[\s;])(export\s+)?PATH=", w["text"], re.MULTILINE) is None,
              f"{name}: session wrapper {w['name']} leaves the login's PATH as it is")
    sessions = set(v["sessions"])
    check(RIME_SESSIONS <= sessions, f"{name}: Rime's sessions are offered ({sorted(sessions)})")
    for s in v["wantSessions"]:
        check(s in sessions, f"{name}: session {s} is offered by the greeter")
    check(v["kernel"] == plain["kernel"], f"{name}: kernel is plain's")
    check(v["initrd"] == plain["initrd"], f"{name}: initrd is plain's")
    check(v["kernelParams"] == plain["kernelParams"], f"{name}: kernel parameters are plain's")
    check(v["greetd"] and v["otherDisplayManagers"] == [], f"{name}: greetd is the only display manager")
    check(v["updateUnitRestartIfChanged"] is False,
          f"{name}: a switch never restarts rime-update.service, the unit Updates.Apply runs the update in")
    check(v["updateUnitStopOnRemoval"] is False, f"{name}: a switch never stops rime-update.service on removal")
    if v["blueman"]:
        check(v["bluemanOverride"], f"{name}: blueman's autostart is overridden (NotShowIn GNOME/KDE/COSMIC)")
    if "kde" in v["desktops"]:
        check(v["kwalletOverride"], f"{name}: kwallet-pam's autostart runs only in Plasma")
        check(v["pushCondition"] == "XDG_CURRENT_DESKTOP=KDE" and v["pushDropin"] == "asDropin",
              f"{name}: KUnifiedPush's distributor starts only in Plasma, by a drop-in over the package's unit "
              f"({v['pushCondition']!r}, {v['pushDropin']!r})")
        check(v["kwalletrc"] is not None and "apiEnabled=false" in v["kwalletrc"],
              f"{name}: KWallet's Secret Service API is off ({v['kwalletrc']!r})")
        check(v["baloofilerc"] == "[Basic Settings]\nIndexing-Enabled=false\n",
              f"{name}: Baloo's indexing default is off ({v['baloofilerc']!r})")
    else:
        check(v["baloofilerc"] is None, f"{name}: no Baloo default without Plasma ({v['baloofilerc']!r})")
    check(not v["merkuro"] and v["merkuroPackages"] == [],
          f"{name}: Merkuro is not installed (programs.kde-pim.merkuro {v['merkuro']}, packages {v['merkuroPackages']})")
    if "gnome" in v["desktops"]:
        check(v["kimpanels"] == [v["kimpanelForShell"]],
              f"{name}: kimpanel is the build for this GNOME Shell, once ({v['kimpanels']})")
        ext = v["dconfDefaults"].get("org/gnome/shell", {}).get("enabled-extensions", [])
        check("kimpanel@kde.org" in ext, f"{name}: kimpanel is enabled ({ext})")
        bg = v["dconfDefaults"].get("org/gnome/desktop/background", {})
        lock = v["dconfDefaults"].get("org/gnome/desktop/screensaver", {})
        check({bg.get("picture-uri"), bg.get("picture-uri-dark"), lock.get("picture-uri")} == {"file://" + WALLPAPER},
              f"{name}: GNOME's desktop and lock screen default to Rime's wallpaper ({bg}, {lock})")
    # Rime's look, only where its desktop is (desktops.md §12.17).
    iface = v["dconfInterface"]
    if "gnome" in v["desktops"]:
        got = {k: iface.get(k) for k in GNOME_LOOK}
        check(got == GNOME_LOOK, f"{name}: GNOME's dconf defaults are Rime's look ({got})")
    else:
        extra = sorted(set(iface) - {"color-scheme", "gtk-theme"})
        check(extra == [], f"{name}: no GNOME look key without GNOME ({extra})")
    # Num Lock on at the desktop's start, only where that desktop is (desktops.md §12.18).
    numlock = v["dconfDefaults"].get("org/gnome/desktop/peripherals/keyboard", {}).get("numlock-state")
    check(numlock == (True if "gnome" in v["desktops"] else None), f"{name}: GNOME's numlock-state default ({numlock})")
    want_kcm = "[Keyboard]\nNumLock=0\n" if "kde" in v["desktops"] else None
    check(v["kcminputrc"] == want_kcm, f"{name}: kcminputrc turns Num Lock on with Plasma only ({v['kcminputrc']!r})")
    want_cosmic = ["(numlock_state: BootOn)"] if "cosmic" in v["desktops"] else []
    check(v["cosmicKeyboard"] == want_cosmic, f"{name}: COSMIC's keyboard_config with COSMIC only ({v['cosmicKeyboard']})")
    if "kde" in v["desktops"]:
        check(v["kdeglobals"] == KDEGLOBALS, f"{name}: kdeglobals names Rime's global theme and Rime Blue ({v['kdeglobals']!r})")
    else:
        check(v["kdeglobals"] is None, f"{name}: no kdeglobals without Plasma ({v['kdeglobals']!r})")
    want = (["rime-plasma-look"] if "kde" in v["desktops"] else []) + (["rime-cosmic-theme"] if "cosmic" in v["desktops"] else [])
    check(sorted(v["lookPackages"]) == sorted(want), f"{name}: the look packages are its desktops' ({v['lookPackages']})")
    if "cosmic" in v["desktops"]:
        # cosmic-bg 1.12 reads one entry for each mode.
        entries = dict(v["cosmicBackgrounds"])
        want = {f"/share/cosmic/com.system76.CosmicBackground.{mode}/v1/all" for mode in ("Dark", "Light")}
        check(len(v["cosmicBackgrounds"]) == 2 and set(entries) == want
              and all(f'source: Path("{WALLPAPER}")' in t and "filter_by_theme: true," in t for t in entries.values()),
              f"{name}: cosmic-bg's dark and light entries are Rime's wallpaper, in a form cosmic-bg parses ({entries})")
    if "cosmic" in v["desktops"]:
        check(v["system76Scheduler"] is False, f"{name}: system76-scheduler is off")
        check("rime-cosmic-session" in v["sessionPackages"] and "cosmic-session" not in v["sessionPackages"],
              f"{name}: COSMIC's session is Rime's wrapper, which sets its Qt theme ({v['sessionPackages']})")
        check(v["cosmicSetup"] != [] and all(v["cosmicSetup"]),
              f"{name}: COSMIC Initial Setup is Rime's (it does not turn the screen reader on): {v['cosmicSetup']}")
        check(v["cosmicSettingsDaemon"] != [] and all(v["cosmicSettingsDaemon"]),
              f"{name}: COSMIC's settings daemon is Rime's (a logout's SIGTERM ends it, desktops.md §12.19): "
              f"{v['cosmicSettingsDaemon']}")

print(f"desktops-eval: {passed} passed, {len(failures)} failed")
if failures:
    for f in failures:
        print(f"  {f}")
    sys.exit(1)
