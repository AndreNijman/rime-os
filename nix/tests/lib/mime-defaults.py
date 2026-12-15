# Default applications as a session resolves them (nix/modules/desktop.nix rimeSessionMimeapps), inlined into
# checks.desktop and checks.desktops-together-login with builtins.readFile. Each takes the machine first.
#
# The competitor stands in for a Flatpak app that claims a type it is not the obvious handler for (Filelight, a
# disk-usage tool, claiming inode/directory): a launcher plus the mimeinfo.cache flatpak writes, in the system Flatpak
# export dir, which precedes the system profile on XDG_DATA_DIRS. Its Exec is an absolute path (xdg-mime skips an entry
# whose binary it cannot find) that leaves a marker, so a launch that reaches it is visible.
import re as _md_re
import shlex as _md_shlex

MIME_EXPORTS = "/var/lib/flatpak/exports/share/applications"
MIME_COMPETITOR = "org.example.MimeCompetitor.desktop"
MIME_MARKER = "/tmp/rime-test-mime-competitor-ran"
# GLib's own resolver, from the test's nixpkgs: the system profile has no `gio` command (glib's bin output is not in
# it), while every GTK app, Thunar and the GTK portal resolve through the same library. Set by the including script.
MIME_GIO = "gio"


def mime_plant(vm, types):
    """The competitor, claiming every type in `types`, where a system Flatpak's launchers are exported."""
    entry = (
        "[Desktop Entry]\nType=Application\nName=Rime test competitor\n"
        f"Exec=/run/current-system/sw/bin/touch {MIME_MARKER}\nMimeType={';'.join(types)};\n"
    )
    cache = "[MIME Cache]\n" + "".join(f"{t}={MIME_COMPETITOR};\n" for t in types)
    vm.succeed(f"install -d {MIME_EXPORTS}")
    vm.succeed(f"printf %s {_md_shlex.quote(entry)} > {MIME_EXPORTS}/{MIME_COMPETITOR}")
    vm.succeed(f"printf %s {_md_shlex.quote(cache)} > {MIME_EXPORTS}/mimeinfo.cache")
    vm.succeed(f"rm -f {MIME_MARKER}")


def mime_unplant(vm):
    vm.succeed(f"rm -f {MIME_EXPORTS}/{MIME_COMPETITOR} {MIME_EXPORTS}/mimeinfo.cache {MIME_MARKER}")


def mime_session_env(vm, pid):
    """The environment of a process in the session: what anything the session starts inherits."""
    out = vm.succeed(f"tr '\\0' '\\n' < /proc/{pid}/environ")
    return dict(l.split("=", 1) for l in out.splitlines() if "=" in l)


def mime_as(env, cmd, desktop=None):
    """`cmd` as rime with exactly `env` (XDG_CURRENT_DESKTOP replaced when `desktop` is given), untranslated."""
    e = dict(env)
    if desktop is not None:
        e["XDG_CURRENT_DESKTOP"] = desktop
    e["LC_ALL"] = "C"
    return "runuser -u rime -- env -i " + " ".join(_md_shlex.quote(f"{k}={v}") for k, v in sorted(e.items())) + " " + cmd


def mime_default(vm, env, mimetype, desktop=None):
    """(xdg-mime's answer, gio's answer): xdg-utils is what xdg-open (Rime Shell's opener) resolves with, GLib what
    GTK, `gio open` and the portal's OpenURI resolve with."""
    xm = vm.succeed(mime_as(env, f"xdg-mime query default {_md_shlex.quote(mimetype)}", desktop)).strip()
    out = vm.succeed(mime_as(env, f"{MIME_GIO} mime {_md_shlex.quote(mimetype)}", desktop))
    first = out.splitlines()[0] if out.strip() else ""
    m = _md_re.match(r'^Default application for .*: (\S+\.desktop)$', first)
    return xm, (m.group(1) if m else first)


def mime_check(vm, env, mimetype, want, desktop=None, why=""):
    """None when both tools answer `want`, else what they answered: a caller collecting every miss before failing."""
    got = mime_default(vm, env, mimetype, desktop)
    where = desktop if desktop is not None else env.get("XDG_CURRENT_DESKTOP")
    print(f"default for {mimetype} (XDG_CURRENT_DESKTOP={where}): xdg-mime {got[0]}, gio {got[1]}")
    if got == (want, want):
        return None
    return f"{mimetype} under XDG_CURRENT_DESKTOP={where}: (xdg-mime, gio) = {got}, expected {want} {why}"


def mime_expect(vm, env, mimetype, want, desktop=None, why=""):
    miss = mime_check(vm, env, mimetype, want, desktop, why)
    assert miss is None, miss


def mime_user_choice(vm, env, mimetype, desktop=None):
    """The user's own ~/.config/mimeapps.list names the competitor: it must win over every system list."""
    f = "/home/rime/.config/mimeapps.list"
    vm.succeed(f"test ! -e {f}")
    vm.succeed("install -d -o rime -g users /home/rime/.config")
    vm.succeed(f"printf '[Default Applications]\\n%s=%s\\n' {_md_shlex.quote(mimetype)} {MIME_COMPETITOR} > {f}")
    vm.succeed(f"chown rime:users {f}")
    try:
        mime_expect(vm, env, mimetype, MIME_COMPETITOR, desktop, "(the user's own choice)")
    finally:
        vm.succeed(f"rm -f {f}")


def mime_exports_first(env):
    """The system Flatpak export dir precedes the system profile on the session's XDG_DATA_DIRS (nixpkgs' flatpak
    module), so the competitor stands where a real Flatpak app would."""
    xdd = env.get("XDG_DATA_DIRS", "").split(":")
    print("XDG_DATA_DIRS:", xdd)
    exports, system = "/var/lib/flatpak/exports/share", "/run/current-system/sw/share"
    assert exports in xdd and system in xdd and xdd.index(exports) < xdd.index(system), xdd


def mime_baseline(vm, env, mimetype):
    """Under a desktop with no list of its own the competitor wins: proof it is in front of the system's handlers, so
    an assertion that it does not win measures the session's list and nothing else."""
    mime_exports_first(env)
    mime_expect(vm, env, mimetype, MIME_COMPETITOR, "X-Rime-Test", "(the competitor is first on XDG_DATA_DIRS)")


def mime_open_folder(vm, env, folder, proc):
    """xdg-open on a folder with the session's environment, as Rime Shell runs it: the file manager (`proc`, a process
    name) starts and the competitor does not. Under KDE xdg-open hands the folder to kde-open (KIO), under GNOME to
    `gio open`, elsewhere it resolves through xdg-mime itself."""
    running = f"pgrep -u rime -f -- '^([^ ]*/)?\\.?{proc}(-wrapped)?( |$)'"
    vm.fail(running)  # not already running: what starts below was started by the open
    vm.succeed(f"install -d -o rime -g users {_md_shlex.quote(folder)}")
    if "WAYLAND_DISPLAY" not in env:
        # A compositor's own environment (cosmic-comp's) has no WAYLAND_DISPLAY; what it starts does, and xdg-open's
        # generic path refuses to open anything without a display.
        sock = vm.succeed("ls /run/user/1000 | grep -E '^wayland-[0-9]+$' | head -n1").strip()
        assert sock, "no Wayland socket under /run/user/1000"
        env = dict(env, WAYLAND_DISPLAY=sock)
    log = "/tmp/rime-test-xdg-open.log"
    opener = f"XDG_UTILS_DEBUG_LEVEL=2 xdg-open \"$1\" > {log} 2>&1 < /dev/null"
    # Nothing of the driver's stdout may stay open in what keeps running (Thunar, in the foreground of xdg-open).
    vm.succeed(mime_as(env, f"setsid -f sh -c {_md_shlex.quote(opener)} sh {_md_shlex.quote(folder)}") + " > /dev/null 2>&1 < /dev/null")
    try:
        vm.wait_until_succeeds(running, timeout=90)
        vm.sleep(5)
        vm.fail(f"test -e {MIME_MARKER}")
    finally:
        print(vm.execute(f"cat {log}; ls -l {MIME_MARKER}; ps -u rime -o pid,comm,args --no-headers | cut -c1-160")[1])
