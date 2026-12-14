#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-rime-writeback.sh — both editions cap dirty writeback with the same
#  two values.
#
#  The NixOS edition shipped vm.dirty_background_bytes / vm.dirty_bytes from
#  its first release (nix/modules/tuning.nix); the bootc image shipped nothing,
#  so a large Steam or btrfs write there flushed in multi-gigabyte bursts.
#  bootc now ships files/system/sysctl/90-rime-desktop-writeback.conf into
#  /usr/lib/sysctl.d. This reads the settings out of both sources and fails
#  when they differ, when either has none, or when the image stops installing
#  the file. The effective value inside the image (systemd-sysctl's merged
#  config) is asserted by Containerfile.base itself.
#
#  Run from anywhere: ./tests/test-rime-writeback.sh
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
cd "$(dirname "$0")/.." || exit 2

CONF="${RIME_WRITEBACK_CONF:-files/system/sysctl/90-rime-desktop-writeback.conf}"
NIX="${RIME_WRITEBACK_NIX:-nix/modules/tuning.nix}"
CF="${RIME_WRITEBACK_CF:-Containerfile.base}"
for f in "$CONF" "$NIX" "$CF"; do [ -f "$f" ] || { echo "FATAL: missing $f"; exit 2; }; done

pass=0; fail=0
ok()  { printf 'PASS  %s\n' "$1"; pass=$((pass+1)); }
bad() { printf 'FAIL  %s  %s\n' "$1" "$2"; fail=$((fail+1)); }

# vm.dirty_* settings in a sysctl.d text, one "key=value" per line, sorted.
settings() {
    sed -n -E 's#^[[:space:]]*-?vm[./](dirty_[a-z_]+)[[:space:]]*=[[:space:]]*([^[:space:]]+)[[:space:]]*$#vm.\1=\2#p' | LC_ALL=C sort
}

bootc="$(settings < "$CONF")"
# Only the text of the one environment.etc file in tuning.nix that is this
# setting: from its attribute name to the closing '' of the string.
nixos="$(awk '/environment\.etc\."sysctl\.d\/90-desktop-writeback\.conf"\.text/{p=1; next} p && /^[[:space:]]*'"''"';/{exit} p' "$NIX" | settings)"

n_bootc="$(printf '%s' "$bootc" | grep -c .)"
n_nixos="$(printf '%s' "$nixos" | grep -c .)"
if [ "$n_bootc" -eq 2 ] && [ "$n_nixos" -eq 2 ]; then
    ok "each edition sets two writeback values (bootc: $(echo "$bootc" | paste -sd' ' -))"
else
    bad "each edition sets two writeback values" "bootc=$n_bootc nixos=$n_nixos"
fi
if [ -n "$bootc" ] && [ "$bootc" = "$nixos" ]; then
    ok "bootc and NixOS set the same vm.dirty_* values"
else
    bad "bootc and NixOS set the same vm.dirty_* values" "bootc: [$(echo "$bootc" | paste -sd' ' -)] nixos: [$(echo "$nixos" | paste -sd' ' -)]"
fi
# Byte limits, never a ratio: a ratio would zero the matching *_bytes.
if printf '%s\n%s\n' "$bootc" "$nixos" | grep -E '_ratio=' >/dev/null; then
    bad "neither edition sets a dirty ratio" "$(printf '%s\n%s\n' "$bootc" "$nixos" | grep -E '_ratio=' | paste -sd' ' -)"
else
    ok "neither edition sets a dirty ratio"
fi
if grep -A1 -F "COPY $CONF" "$CF" | grep -F '/usr/lib/sysctl.d/90-rime-desktop-writeback.conf' >/dev/null; then
    ok "Containerfile.base installs the file into /usr/lib/sysctl.d"
else
    bad "Containerfile.base installs the file into /usr/lib/sysctl.d" "no COPY of $CONF"
fi

# ── mutants: each one breaks the parity and must be caught ──────────────────
if [ "${RIME_WRITEBACK_MUTANT:-0}" != 1 ]; then
    tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
    mutant() {  # $1 label, $2 which file (conf|nix|cf), $3 sed expression
        local src
        case "$2" in conf) src=$CONF ;; nix) src=$NIX ;; cf) src=$CF ;; esac
        sed -e "$3" "$src" > "$tmp/m"
        if cmp -s "$tmp/m" "$src"; then
            bad "mutant '$1' is caught" "the sed did not change $src; the mutant is stale"; return
        fi
        local env=(RIME_WRITEBACK_MUTANT=1)
        case "$2" in
            conf) env+=(RIME_WRITEBACK_CONF="$tmp/m") ;;
            nix)  env+=(RIME_WRITEBACK_NIX="$tmp/m") ;;
            cf)   env+=(RIME_WRITEBACK_CF="$tmp/m") ;;
        esac
        if env "${env[@]}" bash "$0" >/dev/null 2>&1; then
            bad "mutant '$1' is caught" "every assertion still passed"
        else
            ok "mutant '$1' is caught"
        fi
    }
    mutant "bootc value drifts" conf 's/^vm.dirty_bytes = 1073741824$/vm.dirty_bytes = 2147483648/'
    mutant "NixOS value drifts" nix 's/vm.dirty_background_bytes = 268435456/vm.dirty_background_bytes = 134217728/'
    mutant "bootc drops a key" conf '/^vm.dirty_background_bytes/d'
    mutant "bootc uses a ratio" conf 's/^vm.dirty_bytes = 1073741824$/vm.dirty_ratio = 10/'
    mutant "the image stops installing it" cf 's#/usr/lib/sysctl.d/90-rime-desktop-writeback.conf#/usr/lib/sysctl.d/unused/90-rime-desktop-writeback.conf#'
fi

printf 'rime-writeback: %d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
