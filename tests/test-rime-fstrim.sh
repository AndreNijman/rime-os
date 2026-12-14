#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-rime-fstrim.sh — the weekly TRIM wrapper (files/system/libexec/rime-fstrim)
#  and the fstrim.service drop-in that runs it.
#
#  Stock fstrim.service stayed FAILED for a week whenever system sleep cut into
#  the trim: btrfs returns -ERESTARTSYS once the freezer runs, and with no signal
#  yet pending the value leaks out as "FITRIM ioctl failed: Unknown error 512"
#  (fstrim exit 32). And with an /etc/fstab present it trimmed only what fstab
#  lists, which on a bootc machine never includes the root filesystem.
#
#  Asserted, both directions, against the SHIPPED wrapper with fstrim stubbed
#  (the stub plays back a script of answers and records every call):
#    • every mounted filesystem is listed (mountinfo), with or without fstab;
#      an fstab X-fstrim.notrim line keeps the stock fstab-first order;
#    • a filesystem interrupted with 512 or EINTR is trimmed again, alone, and
#      the run succeeds; one that stays interrupted fails the run;
#    • any other error is NOT retried and keeps fstrim's status, even next to
#      an interrupted filesystem that a retry fixed;
#    • a btrfs mount with discard=async is left out of the list (one log line
#      each) and every other line reaches fstrim unchanged; a btrfs without
#      discard=async, and any other filesystem, is still trimmed; an fstab
#      X-fstrim.notrim list is passed unchanged;
#    • the drop-in really replaces ExecStart, and the image installs both files.
#
#  Nothing is trimmed: no real fstrim, no block device, no root.
#  Run from anywhere: ./tests/test-rime-fstrim.sh
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
set +e
cd "$(dirname "$0")" || exit 2

WRAP=../files/system/libexec/rime-fstrim
DROPIN=../files/system/units/10-rime-fstrim.conf
[ -f "$WRAP" ] || { echo "cannot find $WRAP"; exit 2; }
[ -f "$DROPIN" ] || { echo "cannot find $DROPIN"; exit 2; }

T=$(mktemp -d /tmp/rime-fstrim-test.XXXXXX)
trap 'rm -rf "$T"' EXIT

pass=0; fail=0
ok()  { printf 'PASS  %s\n' "$1"; pass=$((pass+1)); }
bad() { printf 'FAIL  %s  %s\n' "$1" "$2"; fail=$((fail+1)); }

# The stub: each call appends "LC_ALL=<v> <argv>" to calls and plays the next
# answer from plan ("<rc>|<output, \n-separated>"); past the end it succeeds.
cat > "$T/fstrim" <<'STUB'
#!/bin/bash
d="$(dirname "$0")"
printf 'LC_ALL=%s %s\n' "${LC_ALL:-}" "$*" >> "$d/calls"
# Keep what the list file held at call time: the wrapper removes a filtered copy on exit.
prev=""
for a in "$@"; do
    if [ "$prev" = --listed-in ]; then
        IFS=: read -r -a parts <<< "$a"
        last="${parts[${#parts[@]}-1]}"
        cat "$last" > "$d/listed" 2>/dev/null
    fi
    prev=$a
done
n=$(( $(wc -l < "$d/calls") ))
line="$(sed -n "${n}p" "$d/plan" 2>/dev/null)"
[ -n "$line" ] || exit 0
rc="${line%%|*}"; out="${line#*|}"
[ -n "$out" ] && printf '%b\n' "$out" >&2
exit "$rc"
STUB
chmod +x "$T/fstrim"

# Fixture mountinfo. PLAIN has no btrfs with discard=async (what every case
# below the discard section sees); ASYNC is a bootc machine: the btrfs root's
# five mounts with discard=async (optional fields and all), beside a btrfs
# with plain (synchronous) discard, a btrfs with no discard, an ext4 with
# discard, an xfs at a path that names btrfs and discard=async, and a btrfs
# with discard=async at a path with a space.
cat > "$T/mi.plain" <<'MI'
22 1 0:21 / /proc rw,nosuid,nodev,noexec,relatime shared:12 - proc proc rw
23 1 0:22 / /sys rw,nosuid,nodev,noexec,relatime shared:2 - sysfs sysfs rw,seclabel
61 1 259:3 / /etc rw,relatime shared:5 - ext4 /dev/nvme0n1p3 rw,seclabel,discard
70 1 259:4 /home /var/home rw,relatime shared:9 - btrfs /dev/nvme0n1p4 rw,seclabel,ssd,space_cache=v2,subvolid=256,subvol=/home
MI
cat > "$T/mi.async" <<'MI'
22 1 0:21 / /proc rw,nosuid,nodev,noexec,relatime shared:12 - proc proc rw
23 1 0:22 / /sys rw,nosuid,nodev,noexec,relatime shared:2 - sysfs sysfs rw,seclabel
29 1 0:31 / / ro,relatime shared:1 - overlay composefs ro,seclabel,lowerdir+=/run/ostree/.private/cfsroot-lower
61 29 0:40 /ostree/deploy/default/deploy/abc.0/etc /etc rw,relatime shared:5 - btrfs /dev/nvme1n1p3 rw,seclabel,ssd,discard=async,space_cache=v2,subvolid=5,subvol=/
62 29 0:40 / /sysroot ro,relatime shared:6 - btrfs /dev/nvme1n1p3 rw,seclabel,ssd,discard=async,space_cache=v2,subvolid=5,subvol=/
63 62 0:40 /ostree/deploy/default/var /sysroot/ostree/deploy/default/var rw,relatime shared:7 - btrfs /dev/nvme1n1p3 rw,seclabel,ssd,discard=async,space_cache=v2,subvolid=5,subvol=/
64 29 0:40 /boot /boot ro,relatime shared:8 master:3 - btrfs /dev/nvme1n1p3 rw,seclabel,ssd,discard=async,space_cache=v2,subvolid=5,subvol=/
65 29 0:40 /ostree/deploy/default/var /var rw,relatime shared:9 - btrfs /dev/nvme1n1p3 rw,seclabel,ssd,discard=async,space_cache=v2,subvolid=5,subvol=/
70 65 259:6 / /var/sync rw,relatime shared:10 - btrfs /dev/nvme0n1p6 rw,seclabel,ssd,discard,space_cache=v2,subvolid=5,subvol=/
71 65 259:7 / /var/none rw,relatime shared:11 - btrfs /dev/nvme0n1p7 rw,seclabel,ssd,space_cache=v2,subvolid=5,subvol=/
72 65 259:8 / /var/ext rw,relatime shared:12 - ext4 /dev/nvme0n1p8 rw,seclabel,discard
73 65 259:9 / /srv/btrfs-discard=async rw,relatime shared:13 - xfs /dev/nvme0n1p9 rw,seclabel,discard
74 65 259:10 / /run/media/a\040b rw,relatime shared:14 - btrfs /dev/sda1 rw,ssd,discard=async,space_cache=v2,subvolid=5,subvol=/
MI
MI_DEFAULT="$T/mi.plain"

# run CASE FSTAB-CONTENT|- PLAN-LINES...: run the wrapper, leave rc/out/calls behind
run_case() {
    local name="$1" fstab="$2"; shift 2
    rm -f "$T/calls" "$T/plan" "$T/fstab" "$T/listed"; : > "$T/calls"
    rm -rf "$T/tmp"; mkdir -p "$T/tmp"
    [ "$fstab" = "-" ] || printf '%b' "$fstab" > "$T/fstab"
    for l in "$@"; do printf '%s\n' "$l" >> "$T/plan"; done
    out="$(RIME_FSTRIM_BIN="$T/fstrim" RIME_FSTRIM_FSTAB="$T/fstab" RIME_FSTRIM_DELAY=0 \
           RIME_FSTRIM_MOUNTINFO="${MI:-$MI_DEFAULT}" TMPDIR="$T/tmp" \
           RIME_FSTRIM_TRIES=3 LC_ALL=de_DE.UTF-8 bash "${WRAP_UNDER_TEST:-$WRAP}" 2>&1)"
    rc=$?
    calls="$(cat "$T/calls")"
    ncalls=$(wc -l < "$T/calls")
    CASE="$name"
}
expect_rc()    { [ "$rc" -eq "$1" ] && ok "$CASE: exit $1" || bad "$CASE: exit $1" "got $rc; out: $out"; }
expect_calls() { [ "$ncalls" -eq "$1" ] && ok "$CASE: $1 fstrim call(s)" || bad "$CASE: $1 fstrim call(s)" "got $ncalls: $calls"; }
expect_call()  { # N exact-argv
    local got; got="$(printf '%s\n' "$calls" | sed -n "${1}p")"
    [ "$got" = "LC_ALL=C $2" ] && ok "$CASE: call $1 is '$2'" || bad "$CASE: call $1 is '$2'" "got '$got'"
}

# Every case reads a fixture, never this machine's mountinfo (which may hold a
# discard=async btrfs); in production the default is /proc/self/mountinfo.
ALL="--listed-in $T/mi.plain --verbose --quiet-unsupported"

# ── what gets listed ─────────────────────────────────────────────────────────
run_case "no fstab (plain install)" - "0|/etc: 50.3 GiB (54015447040 bytes) trimmed on /dev/nvme0n1p3"
expect_rc 0; expect_calls 1; expect_call 1 "$ALL"
case "$out" in *"50.3 GiB"*) ok "$CASE: fstrim's report is passed through" ;; *) bad "$CASE: report passed through" "$out" ;; esac

run_case "fstab with only /boot ro (LUKS install)" 'UUID=abc /boot auto ro 0 0\n' "0|"
expect_rc 0; expect_call 1 "$ALL"

run_case "fstab with /boot/efi (beside Windows)" \
    'UUID=abc /boot auto ro 0 0\nPARTUUID=d /boot/efi vfat umask=0077,nofail 0 2\n' "0|"
expect_call 1 "$ALL"

run_case "fstab with X-fstrim.notrim keeps the stock order" \
    'UUID=abc /data btrfs defaults,X-fstrim.notrim 0 0\n' "0|"
expect_call 1 "--listed-in $T/fstab:$T/mi.plain --verbose --quiet-unsupported"

run_case "a commented-out X-fstrim.notrim does not count" \
    '# UUID=abc /data btrfs defaults,X-fstrim.notrim 0 0\n' "0|"
expect_call 1 "$ALL"

# ── btrfs with discard=async is not trimmed again ────────────────────────────
grep -Fx 'MOUNTINFO="${RIME_FSTRIM_MOUNTINFO:-/proc/self/mountinfo}"' "$WRAP" >/dev/null \
    && ok "the wrapper reads /proc/self/mountinfo unless told otherwise" \
    || bad "the wrapper reads /proc/self/mountinfo unless told otherwise" "default moved"

# discard_judge: one line per verdict, so the same checks judge the real
# wrapper and each mutant. Runs the ASYNC fixture.
discard_judge() {
    local w=$1 want_kept skips
    MI="$T/mi.async" WRAP_UNDER_TEST="$w" run_case "discard=async" - "0|"
    # What fstrim must get: every line but the six discard=async btrfs mounts, byte for byte.
    want_kept="$(awk '{for(i=7;i<=NF;i++) if($i=="-"){ if(!($(i+1)=="btrfs" && $(i+3) ~ /(^|,)discard=async(,|$)/)) print; next }}' "$T/mi.async")"
    [ "$rc" -eq 0 ] && echo "ok exit0" || echo "bad exit0 rc=$rc"
    [ "$ncalls" -eq 1 ] && echo "ok one-call" || echo "bad one-call $ncalls"
    if [ -f "$T/listed" ] && [ "$(cat "$T/listed")" = "$want_kept" ]; then echo "ok kept-verbatim"; else echo "bad kept-verbatim $(paste -sd'|' "$T/listed" 2>/dev/null)"; fi
    for m in /var/sync /var/none /var/ext /srv/btrfs-discard=async /proc; do
        if grep -F " $m " "$T/listed" >/dev/null 2>&1; then echo "ok still-trimmed:$m"; else echo "bad still-trimmed:$m"; fi
    done
    for m in /etc /sysroot /sysroot/ostree/deploy/default/var /boot /var '/run/media/a\040b'; do
        if grep -F " $m " "$T/listed" >/dev/null 2>&1; then echo "bad left-out:$m"; else echo "ok left-out:$m"; fi
    done
    skips="$(printf '%s\n' "$out" | grep -c '^rime-fstrim: .*: skipped, btrfs with discard=async')"
    [ "$skips" -eq 6 ] && echo "ok six-log-lines" || echo "bad six-log-lines $skips"
    printf '%s\n' "$out" | grep -Fx 'rime-fstrim: /run/media/a b: skipped, btrfs with discard=async already discards freed space' >/dev/null \
        && echo "ok log-decodes-path" || echo "bad log-decodes-path"
    [ -z "$(ls -A "$T/tmp")" ] && echo "ok no-temp-left" || echo "bad no-temp-left $(ls -A "$T/tmp")"
}
while read -r verdict name why; do
    if [ "$verdict" = ok ]; then ok "discard=async: $name"; else bad "discard=async: $name" "$why"; fi
done < <(discard_judge "$WRAP")

MI="$T/mi.async" run_case "discard=async with an fstab X-fstrim.notrim: the list is unchanged" \
    'UUID=abc /data btrfs defaults,X-fstrim.notrim 0 0\n' "0|"
expect_call 1 "--listed-in $T/fstab:$T/mi.async --verbose --quiet-unsupported"
case "$out" in *skipped*) bad "$CASE: nothing is said skipped" "$out" ;; *) ok "$CASE: nothing is said skipped" ;; esac

run_case "no discard=async mount: mountinfo itself is the list, nothing said" - "0|"
expect_call 1 "$ALL"
case "$out" in *skipped*) bad "$CASE: nothing is said skipped" "$out" ;; *) ok "$CASE: nothing is said skipped" ;; esac
[ -z "$(ls -A "$T/tmp")" ] && ok "$CASE: no temporary file left" || bad "$CASE: no temporary file left" "$(ls -A "$T/tmp")"

# Mutants of the filter, each must fail a check above.
dmutant() {  # $1 label, $2 a check that must now fail, $3 sed expression
    local m="$T/wrap.$1"
    sed -e "$3" "$WRAP" > "$m"
    if cmp -s "$m" "$WRAP"; then bad "mutant '$1' is caught" "the sed did not change the wrapper"; return; fi
    if discard_judge "$m" | grep -E "^bad $2( |$)" >/dev/null; then
        ok "mutant '$1' is caught ($2)"
    else
        bad "mutant '$1' is caught" "every check still passed"
    fi
}
FILTER_LINE='if (sep \&\& $(sep + 1) == "btrfs" \&\& ("," $(sep + 3) ",") ~ \/,discard=async,\/) print $5'
dmutant skips-everything 'still-trimmed:/var/ext' "s/$FILTER_LINE/if (1) print \$5/"
dmutant skips-nothing 'left-out:/etc' "s/$FILTER_LINE/if (0) print \$5/"
dmutant skips-btrfs-without-async 'still-trimmed:/var/none' "s/$FILTER_LINE/if (sep \\&\\& \$(sep + 1) == \"btrfs\") print \$5/"
dmutant skips-plain-discard 'still-trimmed:/var/sync' "s/$FILTER_LINE/if (sep \\&\\& \$(sep + 1) == \"btrfs\" \\&\\& \$(sep + 3) ~ \\/discard\\/) print \$5/"
dmutant fixed-column-fstype 'left-out:/boot' "s/$FILTER_LINE/if (\$9 == \"btrfs\" \\&\\& (\",\" \$11 \",\") ~ \\/,discard=async,\\/) print \$5/"

# ── interrupted by system sleep ──────────────────────────────────────────────
run_case "512 once, then the retry trims" - \
    "32|fstrim: /etc: FITRIM ioctl failed: Unknown error 512" \
    "0|/etc: 1 GiB (1073741824 bytes) trimmed on /dev/nvme0n1p3"
expect_rc 0; expect_calls 2; expect_call 2 "--verbose --quiet-unsupported /etc"

run_case "EINTR once, then the retry trims" - \
    "32|fstrim: /etc: FITRIM ioctl failed: Interrupted system call" "0|"
expect_rc 0; expect_calls 2

run_case "a mount point with spaces is retried whole" - \
    "64|/etc: 1 GiB trimmed\nfstrim: /run/media/a b: FITRIM ioctl failed: Unknown error 512" "0|"
expect_rc 0; expect_call 2 "--verbose --quiet-unsupported /run/media/a b"

run_case "512 every time fails the run after 3 tries" - \
    "32|fstrim: /etc: FITRIM ioctl failed: Unknown error 512" \
    "32|fstrim: /etc: FITRIM ioctl failed: Unknown error 512" \
    "32|fstrim: /etc: FITRIM ioctl failed: Unknown error 512" "0|"
expect_rc 32; expect_calls 3
case "$out" in *"not trimmed: /etc"*) ok "$CASE: says what was not trimmed" ;; *) bad "$CASE: says what was not trimmed" "$out" ;; esac

run_case "a retry that fails differently is not retried again" - \
    "32|fstrim: /etc: FITRIM ioctl failed: Unknown error 512" \
    "32|fstrim: /etc: FITRIM ioctl failed: Input/output error" "0|"
expect_rc 32; expect_calls 2

# ── real errors stay errors ──────────────────────────────────────────────────
run_case "an I/O error is not retried" - "32|fstrim: /etc: FITRIM ioctl failed: Input/output error"
expect_rc 32; expect_calls 1

run_case "I/O error next to a fixed interruption keeps 64" - \
    "64|fstrim: /etc: FITRIM ioctl failed: Unknown error 512\nfstrim: /data: FITRIM ioctl failed: Input/output error" "0|"
expect_rc 64; expect_calls 2; expect_call 2 "--verbose --quiet-unsupported /etc"

run_case "a non-trim failure passes through" - "1|fstrim: failed to parse /proc/self/mountinfo"
expect_rc 1; expect_calls 1

# ── the unit and the image ───────────────────────────────────────────────────
mapfile -t execs < <(grep -E '^ExecStart=' "$DROPIN")
if [ "${#execs[@]}" -eq 2 ] && [ "${execs[0]}" = "ExecStart=" ] && [ "${execs[1]}" = "ExecStart=/usr/libexec/rime-fstrim" ]; then
    ok "drop-in resets ExecStart and runs the wrapper"
else
    bad "drop-in resets ExecStart and runs the wrapper" "${execs[*]}"
fi
grep -E '^\[Service\]$' "$DROPIN" >/dev/null && ok "drop-in is a [Service] section" || bad "drop-in is a [Service] section" ""
CF=../Containerfile.base
if grep -A1 -F 'files/system/libexec/rime-fstrim' "$CF" | grep -F '/usr/libexec/rime-fstrim' >/dev/null \
   && grep -A1 -F 'files/system/units/10-rime-fstrim.conf' "$CF" \
      | grep -F '/usr/lib/systemd/system/fstrim.service.d/10-rime-fstrim.conf' >/dev/null \
   && grep -B1 -F 'files/system/libexec/rime-fstrim' "$CF" | grep -F -- '--chmod=0755' >/dev/null; then
    ok "Containerfile.base installs the wrapper (0755) and the drop-in"
else
    bad "Containerfile.base installs the wrapper (0755) and the drop-in" ""
fi

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
