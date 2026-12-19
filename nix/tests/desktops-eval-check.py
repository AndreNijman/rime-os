"""checks.desktops-eval: see nix/tests/desktops.nix. argv: facts.json."""
import json
import sys

inp = json.load(open(sys.argv[1]))
variants = inp["variants"]
failures, passed = [], 0


def check(ok, what):
    global passed
    if ok:
        passed += 1
        print(f"ok: {what}")
    else:
        failures.append(what)
        print(f"FAIL: {what}")


WALLPAPER = "/run/current-system/sw/share/backgrounds/rime/default.jpg"
RIME_SESSIONS = {"hyprland", "niri", "rime-labwc", "rime-safe-graphics"}
plain = variants["plain"]
# The opt-in anti-cheat entry (docs/nixos/anticheat.md) `requires` gaming: only the two gaming bases get a twin, and
# none while the catalogue does not offer it (experimental).
plain_sets = {n: v for n, v in variants.items() if "anticheat" not in n.split("-")}
twins = sorted(n for n in variants if "anticheat" in n.split("-"))
check(len(plain_sets) == 4 * 2 ** len(inp["ids"]),
      f"{len(plain_sets)} release variants without the anti-cheat entry (4 bases x every combination of "
      f"{len(inp['ids'])} desktops)")
want_twins = 2 * 2 ** len(inp["ids"]) if inp["anticheatOffered"] else 0
check(len(twins) == want_twins,
      f"{len(twins)} anti-cheat twins == {want_twins} (offered: {inp['anticheatOffered']}; the 2 gaming bases x every "
      f"combination of {len(inp['ids'])} desktops when offered)")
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
    if "cosmic" in v["desktops"]:
        texts = v["cosmicBackgrounds"]
        check(len(texts) == 1 and f'source: Path("{WALLPAPER}")' in texts[0] and "filter_by_theme: true," in texts[0],
              f"{name}: cosmic-bg's default entry is Rime's wallpaper, in a form cosmic-bg parses ({texts})")
    if "cosmic" in v["desktops"]:
        check(v["system76Scheduler"] is False, f"{name}: system76-scheduler is off")
        check("rime-cosmic-session" in v["sessionPackages"] and "cosmic-session" not in v["sessionPackages"],
              f"{name}: COSMIC's session is Rime's wrapper, which sets its Qt theme ({v['sessionPackages']})")
        check(v["cosmicSetup"] != [] and all(v["cosmicSetup"]),
              f"{name}: COSMIC Initial Setup is Rime's (it does not turn the screen reader on): {v['cosmicSetup']}")

print(f"desktops-eval: {passed} passed, {len(failures)} failed")
if failures:
    for f in failures:
        print(f"  {f}")
    sys.exit(1)
