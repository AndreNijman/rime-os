#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-rime-ld-cache.sh — ldconfig is skipped at boot only when nothing it
#  reads has changed, and runs in every other case.
#
#  Drives the real files/system/libexec/rime-ld-cache against a fake machine:
#  a root with /usr, /etc/ld.so.conf(.d), /etc/ld.so.cache and merged system
#  extensions (/usr/.systemd-sysext/{extensions,origin}, laid out as systemd
#  262 writes them), a /sysroot with ostree deployments, a kernel command
#  line and a mountinfo. A boot is `record` (what ldconfig.service's
#  ExecStartPost does after ldconfig exited 0) followed, on the next boot, by
#  `check`; "skip" means check created the flag that the drop-in turns into
#  ConditionPathExists=! on ldconfig.service.
#
#  A stale /etc/ld.so.cache makes applications fail to start, which is far
#  worse than the 0.3-0.6 s ldconfig costs, so every case that is not "nothing
#  changed" must RUN. The second half breaks the script on purpose, once per
#  rule, and requires this suite to notice each break.
#
#  No root, no real ldconfig, nothing outside a temp directory.
#  Run from anywhere: ./tests/test-rime-ld-cache.sh
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TOOL="$REPO/files/system/libexec/rime-ld-cache"
UNIT="$REPO/files/system/units/rime-ld-cache-check.service"
DROPIN="$REPO/files/system/units/50-rime-ld-cache.conf"
BASE="$REPO/Containerfile.base"
for f in "$TOOL" "$UNIT" "$DROPIN" "$BASE"; do
    [[ -f "$f" ]] || { echo "FATAL: missing $f" >&2; exit 1; }
done

pass=0; fail=0
ok()  { printf 'PASS  %s\n' "$1"; pass=$((pass+1)); }
bad() { printf 'FAIL  %s %s\n' "$1" "${2:-}"; fail=$((fail+1)); }
sec() { printf '\n── %s ──\n' "$1"; }

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

C1=1111111111111111111111111111111111111111111111111111111111111111
C2=2222222222222222222222222222222222222222222222222222222222222222

# ── the fake machine ─────────────────────────────────────────────────────────
fixture() {
    R="$WORK/root"; S="$WORK/sysroot"; rm -rf "$R" "$S" "${WORK:?}/run" "${WORK:?}/var"
    mkdir -p "$R/usr/lib64" "$R/usr/lib" "$R/etc/ld.so.conf.d" "$R/var/lib/extensions" \
             "$R/var/usrlocal/lib" "$R/opt"
    ln -s usr/lib64 "$R/lib64"; ln -s usr/lib "$R/lib"
    ln -s ../var/usrlocal "$R/usr/local"
    printf 'libc.so.6\n' > "$R/usr/lib64/libc.so.6"
    printf 'include ld.so.conf.d/*.conf\n' > "$R/etc/ld.so.conf"
    printf '/usr/lib64/pipewire-0.3/jack/\n' > "$R/etc/ld.so.conf.d/pipewire.conf"
    printf 'CACHE-A' > "$R/etc/ld.so.cache"
    for c in "$C1" "$C2"; do
        mkdir -p "$S/ostree/deploy/default/deploy/$c.0" "$S/ostree/boot.1/default/b$c"
        printf '[origin]\ncontainer-image-reference=ostree-image-signed:docker://example/rime\n' \
            > "$S/ostree/deploy/default/deploy/$c.0.origin"
        ln -s "../../../deploy/default/deploy/$c.0" "$S/ostree/boot.1/default/b$c/0"
    done
    boot_into "$C1"
    printf '0\n' > "$WORK/softreboots"
    cat > "$WORK/mountinfo" <<'EOF'
22 1 0:20 / / ro,relatime shared:1 - overlay composefs ro,seclabel,lowerdir+=/run/ostree/.private/cfsroot-lower,datadir+=/sysroot/ostree/repo/objects,redirect_dir=on,metacopy=on
60 22 0:52 / /usr ro,nodev,relatime shared:30 - overlay sysext ro,seclabel,lowerdir=/run/systemd/sysext/meta/usr:/run/systemd/sysext/extensions/rime-user/usr:/usr,redirect_dir=on
61 22 0:53 / /var rw,relatime shared:31 - btrfs /dev/mapper/root rw,seclabel,compress=zstd:1,subvol=/var
EOF
    ext_add rime-user
}
boot_into() { printf 'BOOT_IMAGE=/vmlinuz rw ostree=/ostree/boot.1/default/b%s/0 quiet\n' "$1" > "$WORK/cmdline"; }

# Merge the named extensions (as systemd-sysext does at boot: the extensions
# file, and origin with path, onMountId, fileHandle, crtime and mtime).
merge() {
    local hier meta n first
    for hier in usr opt; do
        meta="$R/$hier/.systemd-sysext"
        rm -rf "$meta"
        [[ $# -gt 0 ]] || continue
        mkdir -p "$meta"
        printf '%s\n' "$@" > "$meta/extensions"
        {
            printf '{\n\t"mutable" : {\n\t\t"mode" : "%s"\n\t},\n\t"extensions" : {\n' "${MUTABLE:-no}"
            first=1
            for n in "$@"; do
                [[ $first -eq 1 ]] || printf ',\n'
                first=0
                printf '\t\t"%s" : {\n\t\t\t"path" : "/var/lib/extensions/%s",\n' "$n" "$(basename "$(ext_path "$n")")"
                printf '\t\t\t"onMountId" : %d,\n' "${MOUNTID:-2147484026}"
                printf '\t\t\t"fileHandle" : { "type" : 77, "handle" : "%s" },\n' "$(stat -c %i "$(ext_path "$n")")"
                printf '\t\t\t"crtime" : 1791980692098246,\n\t\t\t"mtime" : %d\n\t\t}' "$(stat -c %Y "$(ext_path "$n")")"
            done
            printf '\n\t}\n}\n'
        } > "$meta/origin"
    done
}
ext_path() { if [[ -d "$R/var/lib/extensions/$1" ]]; then echo "$R/var/lib/extensions/$1"; else echo "$R/var/lib/extensions/$1.raw"; fi; }
MERGED=()
ext_add() { head -c 4096 /dev/urandom > "$R/var/lib/extensions/$1.raw"; MERGED+=("$1"); merge "${MERGED[@]}"; }

# systemd's answer to `systemctl show -P SoftRebootsCount`, from a file.
cat > "$WORK/systemctl" <<'STUB'
#!/usr/bin/env bash
[[ "$*" == "show -P SoftRebootsCount" ]] || exit 1
f="$(dirname "$0")/softreboots"
[[ -s "$f" ]] || exit 1
cat "$f"
STUB
chmod +x "$WORK/systemctl"
LDC() {
    RIME_LDC_SYSTEMCTL="$WORK/systemctl" RIME_LDC_ROOT="$R" RIME_LDC_SYSROOT="$S" RIME_LDC_CMDLINE="$WORK/cmdline" \
    RIME_LDC_MOUNTINFO="$WORK/mountinfo" RIME_LDC_STAMP="$WORK/var/lib/rime/ld-cache.stamp" \
    RIME_LDC_FLAG="$WORK/run/rime-ld-cache/unchanged" RIME_LDC_PENDING="$WORK/run/rime-ld-cache.pending" \
    python3 -I "${TOOL_UNDER_TEST:-$TOOL}" "$@"
}
# "ldconfig ran": the ExecStartPre, a new cache, then the ExecStartPost.
ldconfig_boot() {
    mkdir -p "$WORK/run"
    LDC prepare >/dev/null
    printf 'CACHE-%s' "$RANDOM$RANDOM" > "$R/etc/ld.so.cache"
    LDC record >/dev/null
}
decide() {
    LAST_OUT="$(LDC check 2>&1)"
    if [[ -e "$WORK/run/rime-ld-cache/unchanged" ]]; then DECISION=skip; else DECISION=run; fi
}
expect() {  # expect NAME skip|run
    local got; decide; got="$DECISION"
    if [[ "$got" == "$2" ]]; then ok "$1 -> $2"; else bad "$1" "expected $2, got $got: $LAST_OUT"; fi
}

cases() {
    # Everything a case may change is set here, so a run never inherits state
    # from the run before it (the mutants run this again).
    MERGED=(); unset MUTABLE MOUNTID
    sec "baseline"
    fixture; expect "first boot (no stamp has ever been written)" run
    ldconfig_boot; expect "next boot, nothing changed" skip
    expect "and the boot after that, still nothing changed" skip
    MOUNTID=2147489999 merge "${MERGED[@]}"
    expect "extensions re-merged with a new mount id (changes every boot)" skip

    sec "the deployment"
    boot_into "$C2"; expect "new deployment (update)" run
    ldconfig_boot; expect "new deployment, second boot" skip
    boot_into "$C1"; expect "rollback to the previous deployment" run
    ldconfig_boot; boot_into "$C2"; expect "roll forward again" run
    ldconfig_boot
    printf 'unlocked=hotfix\n' >> "$S/ostree/deploy/default/deploy/$C2.0.origin"
    expect "deployment unlocked (ostree admin unlock --hotfix)" run
    sed -i '/^unlocked=/d' "$S/ostree/deploy/default/deploy/$C2.0.origin"
    expect "unlock removed again" skip
    printf 'BOOT_IMAGE=/vmlinuz rw quiet\n' > "$WORK/cmdline"; expect "no ostree= or composefs= on the command line" run
    printf 'composefs=%s rw\n' "$C1" > "$WORK/cmdline"; expect "composefs backend, digest not yet recorded" run
    ldconfig_boot; expect "composefs backend, same digest" skip
    printf 'composefs=%s rw\n' "$C2" > "$WORK/cmdline"; expect "composefs backend, new digest" run
    boot_into "$C2"; ldconfig_boot

    sec "soft reboot (rime live soft-reboot: same kernel, same /run, new root)"
    # The staged deployment's /etc carries the old cache forward and the
    # command line still names the first deployment: only the soft-reboot
    # count tells them apart.
    expect "first userspace, nothing changed" skip
    printf '1\n' > "$WORK/softreboots"
    mkdir -p "$WORK/run/rime-ld-cache"; : > "$WORK/run/rime-ld-cache/unchanged"
    expect "soft-rebooted userspace, stale flag from the first one" run
    LDC record >/dev/null
    if [[ -e "$WORK/var/lib/rime/ld-cache.stamp" ]]; then bad "record in a soft-rebooted userspace writes no stamp"
    else ok "record in a soft-rebooted userspace writes no stamp"; fi
    printf '0\n' > "$WORK/softreboots"; expect "next full boot, no stamp" run
    ldconfig_boot
    : > "$WORK/softreboots"; expect "systemd cannot say whether it soft-rebooted" run
    printf '0\n' > "$WORK/softreboots"; ldconfig_boot

    sec "system extensions"
    ext_add easyanticheat_eos; expect "extension added (rime install)" run
    ldconfig_boot; expect "extension added, second boot" skip
    MERGED=(rime-user); merge "${MERGED[@]}"; expect "extension removed (rime remove)" run
    ldconfig_boot; expect "extension removed, second boot" skip
    head -c 4096 /dev/urandom | dd of="$(ext_path rime-user)" conv=notrunc status=none
    merge "${MERGED[@]}"; expect "extension rewritten in place (same inode, same size)" run
    ldconfig_boot
    cp "$(ext_path rime-user)" "$WORK/x.raw"; mv -f "$WORK/x.raw" "$(ext_path rime-user)"
    merge "${MERGED[@]}"; expect "extension replaced by a new file (rime-pkg rebuild)" run
    ldconfig_boot
    MERGED=(); merge; expect "every extension removed" run
    ldconfig_boot; expect "no extensions, second boot" skip
    MERGED=(rime-user); merge "${MERGED[@]}"; ldconfig_boot
    mkdir -p "$R/var/lib/extensions/rime-tree/usr/lib64"
    MERGED=(rime-user rime-tree); merge "${MERGED[@]}"; ldconfig_boot
    expect "a directory extension (contents can change unseen)" run
    MERGED=(rime-user); merge "${MERGED[@]}"; rm -rf "$R/var/lib/extensions/rime-tree"; ldconfig_boot
    MUTABLE=auto merge "${MERGED[@]}"; ldconfig_boot; expect "extensions merged in mutable mode" run
    merge "${MERGED[@]}"; ldconfig_boot
    printf 'rime-user\nghost\n' > "$R/usr/.systemd-sysext/extensions"
    expect "extension list and origin disagree" run
    merge "${MERGED[@]}"; ldconfig_boot
    printf '63 60 0:54 / /usr ro - overlay overlay ro,lowerdir=/usr,upperdir=/var/tmp/u,workdir=/var/tmp/w\n' >> "$WORK/mountinfo"
    expect "a writable overlay on /usr (usr-overlay)" run
    sed -i '$d' "$WORK/mountinfo"; expect "writable overlay gone" skip
    printf '64 60 0:53 /lib /usr/lib64/vendor rw,relatime - btrfs /dev/mapper/root rw\n' >> "$WORK/mountinfo"
    expect "a read-write bind mount under /usr" run
    sed -i '$d' "$WORK/mountinfo"
    sed -i '1s| / / ro,relatime | / / rw,relatime |' "$WORK/mountinfo"
    expect "a read-write root (the /usr under the sysext overlay)" run
    sed -i '1s| / / rw,relatime | / / ro,relatime |' "$WORK/mountinfo"; expect "read-only again" skip
    # /var not mounted yet (measured in a lab boot: an ordering cycle broke
    # local-fs.target and the check ran before var.mount). Nothing is stamped
    # then either.
    sed -i '/ \/var rw,/d' "$WORK/mountinfo"
    expect "/var not mounted yet" run
    rm -f "$WORK/var/lib/rime/ld-cache.stamp"; ldconfig_boot
    if [[ -e "$WORK/var/lib/rime/ld-cache.stamp" ]]; then bad "no stamp is written before /var is mounted"
    else ok "no stamp is written before /var is mounted"; fi
    printf '61 22 0:53 / /var rw,relatime shared:31 - btrfs /dev/mapper/root rw,seclabel,compress=zstd:1,subvol=/var\n' >> "$WORK/mountinfo"
    ldconfig_boot; expect "/var mounted again" skip

    sec "ld.so.conf and the cache"
    printf '/opt/vendor/lib\n' > "$R/etc/ld.so.conf.d/vendor.conf"; expect "a new ld.so.conf.d file" run
    ldconfig_boot; expect "new ld.so.conf.d file, second boot" skip
    printf '/opt/vendor/lib64\n' > "$R/etc/ld.so.conf.d/vendor.conf"; expect "an ld.so.conf.d file edited" run
    ldconfig_boot
    mkdir -p "$R/opt/vendor/lib64"; expect "a named directory outside /usr appears" run
    ldconfig_boot; expect "that directory, unchanged" skip
    printf 'x' > "$R/opt/vendor/lib64/libvendor.so.1"; expect "a library added outside /usr" run
    ldconfig_boot
    printf '/usr/local/lib\n' > "$R/etc/ld.so.conf.d/local.conf"; ldconfig_boot
    printf 'x' > "$R/var/usrlocal/lib/libfoo.so.2"; expect "a library added in /usr/local (a symlink into /var)" run
    ldconfig_boot; expect "/usr/local unchanged" skip
    # glibc takes `include` followed by any blank; a tab hid the include.
    printf 'include\tld.so.conf.d/*.conf\n' > "$R/etc/ld.so.conf"; ldconfig_boot
    expect "a tab-separated include, unchanged" skip
    printf '/opt/vendor/lib\n' > "$R/etc/ld.so.conf.d/vendor.conf"
    expect "a file behind a tab-separated include changed" run
    printf '/opt/vendor/lib64\n' > "$R/etc/ld.so.conf.d/vendor.conf"
    printf 'include ld.so.conf.d/*.conf\n' > "$R/etc/ld.so.conf"; ldconfig_boot
    printf 'opt/relative\n' > "$R/etc/ld.so.conf.d/rel.conf"; ldconfig_boot
    expect "a relative directory in ld.so.conf.d" run
    rm -f "$R/etc/ld.so.conf.d/rel.conf"; ldconfig_boot
    # ldconfig reads the file a symlink points at, wherever that is.
    mkdir -p "$R/opt/elsewhere"; printf 'v1' > "$R/opt/elsewhere/libx.so.1.0"
    ln -s ../../elsewhere/libx.so.1.0 "$R/opt/vendor/lib64/libx.so.1"; ldconfig_boot
    expect "a symlink to a library outside the listed directories, unchanged" skip
    printf 'v2-other-soname' > "$R/opt/elsewhere/libx.so.1.0"
    expect "the symlink's target changed (the symlink did not)" run
    ldconfig_boot; rm -f "$R/opt/elsewhere/libx.so.1.0"
    expect "the symlink's target removed" run
    ldconfig_boot
    # A symlink inside the read-only /usr that leads out of it (alternatives).
    mkdir -p "$R/etc/alternatives" "$R/opt/alt1" "$R/opt/alt2"
    printf 'a1' > "$R/opt/alt1/libalt.so.1"; printf 'a2' > "$R/opt/alt2/libalt.so.1"
    ln -s ../../opt/alt1/libalt.so.1 "$R/etc/alternatives/libalt.so.1"
    ln -s ../../etc/alternatives/libalt.so.1 "$R/usr/lib64/libalt.so.1"; ldconfig_boot
    expect "a /usr symlink into /etc/alternatives, unchanged" skip
    ln -sfn ../../opt/alt2/libalt.so.1 "$R/etc/alternatives/libalt.so.1"
    expect "the alternative switched (/usr unchanged)" run
    ldconfig_boot
    # A bare-name link (not resolved, for speed) onto that same /usr link: the
    # chain still leaves /usr through the link it names, which is judged.
    ln -s libalt.so.1 "$R/usr/lib64/libalt.so"; ldconfig_boot
    expect "a bare-name /usr link onto an alternatives link, unchanged" skip
    ln -sfn ../../opt/alt1/libalt.so.1 "$R/etc/alternatives/libalt.so.1"
    expect "the alternative behind a bare-name link switched" run
    ldconfig_boot
    # A glibc-hwcaps subdirectory of /usr/lib64 that leads out of /usr: its
    # content is described by nothing, so it is never proven unchanged.
    mkdir -p "$R/opt/hwcaps-v3" "$R/usr/lib64/glibc-hwcaps"
    ln -s ../../../opt/hwcaps-v3 "$R/usr/lib64/glibc-hwcaps/x86-64-v3"; ldconfig_boot
    expect "a glibc-hwcaps directory that leads out of /usr" run
    rm "$R/usr/lib64/glibc-hwcaps/x86-64-v3"; rmdir "$R/usr/lib64/glibc-hwcaps"; ldconfig_boot
    expect "no glibc-hwcaps directory out of /usr again" skip
    # An input that changes while ldconfig runs must not be stamped with the
    # cache that ldconfig wrote before it changed.
    mkdir -p "$WORK/run"; LDC prepare >/dev/null
    printf 'late' > "$R/opt/vendor/lib64/liblate.so.1"
    printf 'CACHE-%s' "$RANDOM" > "$R/etc/ld.so.cache"; LDC record >/dev/null
    if [[ -e "$WORK/var/lib/rime/ld-cache.stamp" ]]; then bad "an input that changed while ldconfig ran is not stamped"
    else ok "an input that changed while ldconfig ran is not stamped"; fi
    expect "after an input changed while ldconfig ran" run
    ldconfig_boot
    rm -f "$WORK/run/rime-ld-cache.pending"; printf 'CACHE-%s' "$RANDOM" > "$R/etc/ld.so.cache"; LDC record >/dev/null
    if [[ -e "$WORK/var/lib/rime/ld-cache.stamp" ]]; then bad "no prepare before ldconfig: no stamp"
    else ok "no prepare before ldconfig: no stamp"; fi
    ldconfig_boot
    printf 'CACHE-OTHER' > "$R/etc/ld.so.cache"; expect "the cache is not the one ldconfig wrote" run
    ldconfig_boot; : > "$R/etc/ld.so.cache"; expect "the cache is empty" run
    ldconfig_boot; rm -f "$R/etc/ld.so.cache"; expect "the cache is missing" run
    printf 'CACHE-B' > "$R/etc/ld.so.cache"; ldconfig_boot; expect "cache rebuilt" skip

    sec "the stamp"
    rm -f "$WORK/var/lib/rime/ld-cache.stamp"; expect "stamp deleted" run
    ldconfig_boot
    printf 'garbage\n' > "$WORK/var/lib/rime/ld-cache.stamp"; expect "stamp corrupt (garbage)" run
    ldconfig_boot
    sed -i '$d' "$WORK/var/lib/rime/ld-cache.stamp"; expect "stamp truncated (no end line)" run
    ldconfig_boot
    : > "$WORK/var/lib/rime/ld-cache.stamp"; expect "stamp empty" run
    ldconfig_boot
    sed -i 's/^cache .*/cache nothex/' "$WORK/var/lib/rime/ld-cache.stamp"; expect "stamp with a malformed cache line" run
    ldconfig_boot
    sed -i '1s/.*/rime-ld-cache-stamp 0/' "$WORK/var/lib/rime/ld-cache.stamp"; expect "stamp from another format version" run
    ldconfig_boot; expect "a good stamp again" skip
    # record with an unknown state must leave NO stamp, not the previous one.
    printf 'BOOT_IMAGE=/vmlinuz\n' > "$WORK/cmdline"; LDC record >/dev/null
    if [[ -e "$WORK/var/lib/rime/ld-cache.stamp" ]]; then bad "record with an unknown deployment removes the old stamp"
    else ok "record with an unknown deployment removes the old stamp"; fi
    boot_into "$C2"; expect "after a record that could not describe the state" run
    ldconfig_boot
    # A skip must never survive into a boot that should run: the flag is
    # removed first, so a check that then crashes leaves it absent.
    expect "flag set" skip
    printf 'BOOT_IMAGE=/vmlinuz\n' > "$WORK/cmdline"; expect "flag from an earlier check is cleared" run
}

sec "static: the drop-in and the unit"
grep -qx 'ConditionPathExists=!/run/rime-ld-cache/unchanged' "$DROPIN" \
    && ok "drop-in gates ldconfig.service on the flag the script writes" || bad "drop-in condition"
grep -q 'RIME_LDC_FLAG", "/run/rime-ld-cache/unchanged"' "$TOOL" \
    && ok "script and drop-in name the same flag" || bad "flag path differs between script and drop-in"
grep -qx 'ExecStartPost=-/usr/libexec/rime-ld-cache record' "$DROPIN" \
    && ok "the stamp is recorded only after ExecStart (ldconfig) succeeded" || bad "ExecStartPost record"
# Every directive, exactly: anything more (a reset, another condition that is
# false on a normal boot, another Exec) changes when ldconfig runs.
want_dropin=$'[Unit]\nWants=rime-ld-cache-check.service\nAfter=rime-ld-cache-check.service\nConditionPathExists=!/run/rime-ld-cache/unchanged\n[Service]\nExecStartPre=-/usr/libexec/rime-ld-cache prepare\nExecStartPost=-/usr/libexec/rime-ld-cache record'
got_dropin="$(grep -Ev '^[[:space:]]*(#|;|$)' "$DROPIN")"
if [[ "$got_dropin" == "$want_dropin" ]]; then
    ok "the drop-in holds exactly its seven lines: stock ExecStart and conditions kept, one condition added"
else bad "the drop-in holds other directives than the intended ones" "$(diff <(printf '%s\n' "$want_dropin") <(printf '%s\n' "$got_dropin") | tr '\n' ' ')"; fi
grep -qx 'ExecStartPre=-/usr/libexec/rime-ld-cache prepare' "$DROPIN" \
    && ok "the inputs are described before ldconfig runs (ExecStartPre)" || bad "ExecStartPre prepare"
grep -qx 'Wants=rime-ld-cache-check.service' "$DROPIN" && grep -qx 'After=rime-ld-cache-check.service' "$DROPIN" \
    && ok "ldconfig.service pulls in and waits for the check" || bad "Wants/After on the check unit"
grep -Eq '^After=.*systemd-sysext\.service' "$UNIT" \
    && ok "the check runs after the extensions are merged" || bad "check not ordered after systemd-sysext"
grep -qx 'ExecStart=/usr/libexec/rime-ld-cache check' "$UNIT" && ok "check unit runs check" || bad "check ExecStart"
grep -qx 'RuntimeDirectory=rime-ld-cache' "$UNIT" && ! grep -q '^RuntimeDirectoryPreserve=' "$UNIT" \
    && ok "the flag's directory goes with the check unit (a failed check or a soft reboot removes it)" \
    || bad "the flag's directory is not tied to the check unit"
grep -Eq '^TimeoutStartSec=[0-9]+s$' "$UNIT" && ok "the check cannot hang the boot (TimeoutStartSec)" \
    || bad "the check unit has no start timeout"
if grep -q '^\[Install\]' "$UNIT"; then bad "check unit has an [Install] section (it is pulled in by ldconfig.service only)"
else ok "check unit is not enabled on its own"; fi
for want in "files/system/libexec/rime-ld-cache /usr/libexec/rime-ld-cache" \
            "files/system/units/rime-ld-cache-check.service /usr/lib/systemd/system/rime-ld-cache-check.service" \
            "files/system/units/50-rime-ld-cache.conf /usr/lib/systemd/system/ldconfig.service.d/50-rime-ld-cache.conf"; do
    src="${want% *}"; dst="${want#* }"
    if tr -d '\\\n' < "$BASE" | grep -Eq "COPY[^C]*$src +$dst"; then ok "Containerfile.base installs $dst"
    else bad "Containerfile.base does not install $src as $dst"; fi
done
if command -v systemd-analyze >/dev/null 2>&1; then
    V="$WORK/verify"; mkdir -p "$V/ldconfig.service.d" "$V/bin"
    cp "$UNIT" "$V/"; cp "$DROPIN" "$V/ldconfig.service.d/"
    printf '[Unit]\nDescription=stand-in\n[Service]\nType=oneshot\nExecStart=/bin/true\n' > "$V/ldconfig.service"
    sed -i "s|/usr/libexec/rime-ld-cache|$TOOL|" "$V/rime-ld-cache-check.service" "$V/ldconfig.service.d/50-rime-ld-cache.conf"
    vout="$(cd "$V" && SYSTEMD_UNIT_PATH="$V:" systemd-analyze verify --man=no rime-ld-cache-check.service 2>&1)"
    if grep -v 'stand-in' <<<"$vout" | grep -qiE 'unknown|invalid|failed|error'; then
        bad "systemd-analyze verify" "$vout"
    else ok "systemd-analyze verify: the check unit and drop-in parse"; fi
else
    echo "SKIP  systemd-analyze not installed"
fi

cases

# ── mutants: break one rule at a time; the cases above must notice ───────────
sec "mutants (each must make at least one case fail)"
mutant() {  # mutant NAME TARGET-CASE PYTHON-SOURCE-FIND PYTHON-SOURCE-REPLACE
    # Killed only when the case that exercises the rule fails (TARGET-CASE is
    # the start of its line after "FAIL  "); any other failure is reported and
    # does not count.
    local name="$1" target="$2" m="$WORK/mutant"; shift 2
    python3 -I - "$TOOL" "$m" "$1" "$2" <<'PY' || { bad "mutant $name did not apply"; return; }
import sys
src, dst, find, repl = sys.argv[1:]
text = open(src).read()
if text.count(find) != 1:
    sys.exit("pattern found %d times" % text.count(find))
open(dst, "w").write(text.replace(find, repl))
PY
    local out
    # A subshell: the cases' own PASS/FAIL counts stay out of this suite's.
    out="$(TOOL_UNDER_TEST="$m" cases 2>&1)"
    if grep -qF -- "FAIL  $target" <<<"$out"; then
        ok "mutant caught: $name, by \"$target\" ($(grep -c '^FAIL' <<<"$out") cases fail)"
    else
        bad "mutant NOT caught by its case: $name" "(wanted \"$target\"; failures: $(grep '^FAIL' <<<"$out" | cut -c7-60 | tr '\n' ';'))"
    fi
}
# Two edits at once: the include parser AND the relative-directory guard, the
# two layers that each keep a tab-separated include from hiding a change.
mutant2() {  # mutant2 NAME TARGET-CASE FIND1 REPL1 FIND2 REPL2
    local name="$1" target="$2" m="$WORK/mutant" out
    python3 -I - "$TOOL" "$m" "$3" "$4" "$5" "$6" <<'PY' || { bad "mutant $name did not apply"; return; }
import sys
src, dst, f1, r1, f2, r2 = sys.argv[1:]
text = open(src).read()
for f, r in ((f1, r1), (f2, r2)):
    if text.count(f) != 1:
        sys.exit("pattern found %d times" % text.count(f))
    text = text.replace(f, r)
open(dst, "w").write(text)
PY
    out="$(TOOL_UNDER_TEST="$m" cases 2>&1)"
    if grep -qF -- "FAIL  $target" <<<"$out"; then ok "mutant caught: $name, by \"$target\""
    else bad "mutant NOT caught by its case: $name" "(failures: $(grep '^FAIL' <<<"$out" | cut -c7-60 | tr '\n' ';'))"; fi
}
run_mutants() {
    # The control: an unchanged copy must not count as caught, or a failure
    # unrelated to the mutation would pass as a kill.
    cp "$TOOL" "$WORK/control"
    if grep -q '^FAIL' <<<"$(TOOL_UNDER_TEST="$WORK/control" cases 2>&1)"; then
        bad "control: an unchanged copy fails a case, so a failure proves nothing about a mutant"
    else ok "control: an unchanged copy fails no case (fixture state does not leak between runs)"; fi
    mutant "soft reboots not considered" "soft-rebooted userspace, stale flag" '    first_userspace()
    usr_read_only()' '    usr_read_only()'
    mutant "deployment left out of the state" "new deployment (update)" 'lines = ["deployment " + deployment()]' 'lines = []'
    mutant "extensions left out of the state" "extension added (rime install)" '    lines += extensions()' '    pass'
    mutant "extension mtime/ctime not compared" "extension rewritten in place" 'st.st_ino, st.st_size, st.st_mtime_ns,
                          st.st_ctime_ns,' 'st.st_ino, st.st_size, 0,
                          0,'
    mutant "onMountId compared (changes every boot)" "extensions re-merged with a new mount id" 'handle = (e.get("fileHandle") or {}).get("handle", "")' 'handle = str(e.get("onMountId"))'
    mutant "directory extensions accepted" "a directory extension" 'if not stat.S_ISREG(st.st_mode):' 'if False:'
    mutant "mutable mode accepted" "extensions merged in mutable mode" 'if mode != "no":' 'if False:'
    mutant "unlocked deployment accepted" "deployment unlocked" 'if re.search(r"^\s*unlocked\s*=", origin, re.M):' 'if False:'
    mutant "writable /usr overlay accepted" "a writable overlay on /usr" 'if "upperdir=" in post:' 'if False:'
    mutant "/var not required" "/var not mounted yet" '        raise Unknown("/var is not mounted yet")' '        pass'
    mutant "read-write mounts accepted" "a read-write bind mount under /usr" 'if "ro" not in f[5].split(","):' 'if False:'
    mutant "included ld.so.conf.d files not followed" "a new ld.so.conf.d file" '                        read(inc[len(ROOT):] if ROOT else inc)' '                        pass'
    mutant "include split on a space only" "a tab-separated include, unchanged" '            parts = line.split(None, 1)' '            parts = line.split(" ", 1)'
    mutant2 "include split on a space only, relative directories accepted" "a file behind a tab-separated include changed" \
        '            parts = line.split(None, 1)' '            parts = line.split(" ", 1)' \
        '                        if not d.startswith("/"):' '                        if False:'
    mutant "relative directories accepted" "a relative directory in ld.so.conf.d" '                        if not d.startswith("/"):' '                        if False:'
    mutant "directories outside /usr not listed" "a library added outside /usr" 'out.append("dir %s list=%s" % (d, listing(real)))' 'out.append("dir %s" % d)'
    mutant "symlink targets not described" "the symlink's target changed" '            link = (os.readlink(f) + " => " + target(f)) if stat.S_ISLNK(st.st_mode) else ""' '            link = os.readlink(f) if stat.S_ISLNK(st.st_mode) else ""'
    mutant "glibc-hwcaps directories out of /usr accepted" "a glibc-hwcaps directory that leads out of /usr" '            raise Unknown("%s leads out of /usr" % d)' '            pass'
    mutant "every /usr symlink taken for a bare name" "the alternative switched" '            if "/" not in dest and dest not in (".", ".."):' '            if True:'
    mutant "/usr symlinks out of /usr not described" "the alternative switched" '                    out += links_out_of(real, usr)' '                    pass'
    mutant "record does not compare with prepare" "an input that changed while ldconfig ran is not stamped" '        if lines != before:' '        if False:'
    mutant "record without a prepare" "no prepare before ldconfig: no stamp" '            raise Unknown("no description of the inputs from before ldconfig ran")' '            before = state()'
    mutant "cache hash not compared" "the cache is not the one ldconfig wrote" 'if cache_hash() != old_cache:' 'if False:'
    mutant "stamp header not checked" "stamp from another format version" 'if (len(lines) < 4 or lines[0] != STAMP_MAGIC or' 'if (len(lines) < 4 or'
    mutant "old stamp kept when record cannot describe the state" "record with an unknown deployment removes the old stamp" '        os.unlink(STAMP)
    except FileNotFoundError:
        pass
    try:
        try:' '        pass
    except FileNotFoundError:
        pass
    try:
        try:'
    mutant "flag not cleared before deciding" "flag from an earlier check is cleared" 'def check():
    remove_flag()' 'def check():
    pass'
    mutant "no stamp treated as unchanged" "first boot (no stamp has ever been written)" 'raise Unknown("no stamp yet (first boot, or the last ldconfig did not finish)")' 'return [l for l in state()], cache_hash()'
}
run_mutants

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[[ $fail -eq 0 ]]
