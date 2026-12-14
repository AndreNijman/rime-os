#!/usr/bin/env bash
# rime-open-browser (SUPER+W): which browser it opens, and that it asks glib for
# the default before it pays for xdg-settings.
#
# The shipped script runs against a fixture HOME whose only applications are
# probe .desktop files; each probe appends its own name to a log when it is
# launched, so "which browser opened" is read from what actually ran. gio is
# the real one (it does the resolution and the launch); xdg-settings and
# xdg-mime are recording stubs that answer like the real ones, so a run that
# reached them is visible. XDG_DATA_DIRS and XDG_CONFIG_DIRS point into the
# fixture: the host's own applications and mimeapps.list take no part.
#
# Why the stubs are counted: xdg-settings took 30 of the 38 ms between the key
# and the browser's exec (measured 2026-12-14); `gio mime` answers the same
# question in one process. A script that stops asking gio first still opens the
# right browser, so only the count catches it.
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
script="$here/../files/system/libexec/rime-open-browser"
command -v gio >/dev/null 2>&1 || { echo "FAIL: gio (glib) is required"; exit 1; }
command -v update-desktop-database >/dev/null 2>&1 || { echo "FAIL: update-desktop-database is required"; exit 1; }
[ -r "$script" ] || { echo "FAIL: $script missing"; exit 1; }

pass=0; fail=0
ok()  { echo "  PASS  $1"; pass=$((pass + 1)); }
bad() { echo "  FAIL  $1"; fail=$((fail + 1)); }

W="$(mktemp -d)"
trap 'rm -rf "$W"' EXIT
gio_bin="$(command -v gio)"

# fresh <name>: a new HOME, fixture dirs, stub bin and log for one case.
fresh() {
    C="$W/$1"
    mkdir -p "$C/home/.local/share/applications" "$C/home/.config" "$C/bin" \
             "$C/data" "$C/confdirs"
    : > "$C/launched"; : > "$C/stubs"
    for p in probe-a probe-b probe-c; do
        printf '#!/bin/sh\necho %s >> "%s"\n' "$p" "$C/launched" > "$C/bin/run-$p"
        chmod +x "$C/bin/run-$p"
        printf '[Desktop Entry]\nType=Application\nName=%s\nExec=%s %%u\nCategories=Network;WebBrowser;\nMimeType=x-scheme-handler/http;x-scheme-handler/https;\n' \
            "$p" "$C/bin/run-$p" > "$C/home/.local/share/applications/$p.desktop"
    done
    # Recording stubs: they answer what the real tools answer for the fixture's
    # user file (the first http= line), which is enough for the fallback path.
    cat > "$C/bin/xdg-settings" <<EOF
#!/bin/sh
echo xdg-settings >> "$C/stubs"
sed -n 's/^x-scheme-handler\/http=//p' "$C/home/.config/mimeapps.list" 2>/dev/null | head -n1 | cut -d';' -f1
EOF
    cat > "$C/bin/xdg-mime" <<EOF
#!/bin/sh
echo xdg-mime >> "$C/stubs"
sed -n 's/^x-scheme-handler\/https=//p' "$C/home/.config/mimeapps.list" 2>/dev/null | head -n1 | cut -d';' -f1
EOF
    chmod +x "$C/bin/xdg-settings" "$C/bin/xdg-mime"
}

# defaults <file> <id>: a mimeapps.list naming <id> for http and https.
defaults() {
    printf '[Default Applications]\nx-scheme-handler/http=%s\nx-scheme-handler/https=%s\n' "$2" "$2" > "$1"
}

run() {   # the shipped script, waited for its launch
    env -i HOME="$C/home" PATH="$C/bin:/usr/bin:/bin" \
        XDG_DATA_HOME="$C/home/.local/share" XDG_CONFIG_HOME="$C/home/.config" \
        XDG_DATA_DIRS="$C/data" XDG_CONFIG_DIRS="$C/confdirs" \
        XDG_CURRENT_DESKTOP="${DESKTOP:-Hyprland}" \
        bash "$script" > "$C/out" 2>&1
    local _
    for _ in $(seq 1 50); do [ -s "$C/launched" ] && break; sleep 0.05; done
}
launched() { tr '\n' ' ' < "$C/launched" | sed 's/ $//'; }
stub_calls() { wc -l < "$C/stubs" | tr -d ' '; }

# 1. The user's default is opened, and nothing slower was asked.
fresh user
defaults "$C/home/.config/mimeapps.list" probe-b.desktop
run
[ "$(launched)" = "probe-b" ] && ok "the user's default browser opens" \
    || bad "the user's default browser opens (launched: '$(launched)'; $(cat "$C/out"))"
[ "$(stub_calls)" = "0" ] && ok "  answered by gio: neither xdg-settings nor xdg-mime ran" \
    || bad "  answered by gio: neither xdg-settings nor xdg-mime ran (ran: $(tr '\n' ' ' < "$C/stubs"))"

# 2. A desktop-specific list beats the generic one, as the spec orders them.
fresh desktop
defaults "$C/home/.config/mimeapps.list" probe-a.desktop
defaults "$C/home/.config/hyprland-mimeapps.list" probe-c.desktop
DESKTOP=Hyprland run
[ "$(launched)" = "probe-c" ] && ok "hyprland-mimeapps.list wins in a Hyprland session" \
    || bad "hyprland-mimeapps.list wins in a Hyprland session (launched: '$(launched)')"

# 3. The user's file beats the system's.
fresh system
defaults "$C/confdirs/mimeapps.list" probe-a.desktop
defaults "$C/home/.config/mimeapps.list" probe-b.desktop
run
[ "$(launched)" = "probe-b" ] && ok "the user's mimeapps.list beats the system's" \
    || bad "the user's mimeapps.list beats the system's (launched: '$(launched)')"

# 4. A Flatpak default lives only in the Flatpak export dir, which is not in
# XDG_DATA_DIRS here (nothing guarantees it is for a keybind), while other
# browsers are where gio does look. Asked alone, gio answers with one of those.
fresh flatpak
fpdir="$C/home/.local/share/flatpak/exports/share/applications"
mkdir -p "$fpdir"
mv "$C/home/.local/share/applications/probe-c.desktop" "$fpdir/app.probe.C.desktop"
# The cache the image builds for /usr/share/applications; gio's fallback
# handler comes from it.
update-desktop-database "$C/home/.local/share/applications"
defaults "$C/home/.config/mimeapps.list" app.probe.C.desktop
run
[ "$(launched)" = "probe-c" ] && ok "a Flatpak default outside XDG_DATA_DIRS still opens" \
    || bad "a Flatpak default outside XDG_DATA_DIRS still opens (launched: '$(launched)'; $(cat "$C/out"))"

# A default naming an uninstalled browser is not cased here: gio returns the
# stale id as xdg-settings did, and the script's fallback then searches the
# real /usr/share/applications, which a hermetic test cannot use.

# 5. When gio gives no answer, xdg-settings is still asked.
fresh fallback
defaults "$C/home/.config/mimeapps.list" probe-a.desktop
cat > "$C/bin/gio" <<EOF
#!/bin/sh
if [ "\$1" = mime ]; then echo "No default applications for \"\$2\""; exit 0; fi
exec "$gio_bin" "\$@"
EOF
chmod +x "$C/bin/gio"
run
[ "$(launched)" = "probe-a" ] && grep -qx xdg-settings "$C/stubs" \
    && ok "with no answer from gio, xdg-settings decides" \
    || bad "with no answer from gio, xdg-settings decides (launched: '$(launched)', stubs: $(tr '\n' ' ' < "$C/stubs"))"

echo "test-rime-open-browser: passed=$pass failed=$fail"
[ "$fail" -eq 0 ]
