#!/usr/bin/env bash
# The NixOS installer's failure messages, each one printed once by the shipped code. A message is code too: a quote in
# the wrong place, or a variable that is only set on another path, is found by nobody until something goes wrong after
# the disk is erased, and then the person sees "command not found" instead of what to do next.
# Every program that touches a device is a stub here, so this needs no root and no disk and takes seconds. What the
# real programs do is measured by checks.installer-staged-copy and checks.installer-nixos (nix/tests/installer.nix).
#
#   1. rime-install-nixos.sh's failures before and after the erase, through rime-install's own die()
#   2. every message of the functions named in COVERED is reached: a new one needs a case here
#   3. what the window (rime-installer-gui) says about a copy that cannot be used, with GTK stubbed
# shellcheck disable=SC2034  # the shipped functions read these variables
# shellcheck disable=SC2329,SC2317  # and call these stubs
set -u
cd "$(dirname "$0")/.." || exit 1
ENGINE="$PWD/installer/rime-install"; NIXENGINE="$PWD/installer/rime-install-nixos.sh"
RIME_MESSAGES_GUI="$PWD/installer/rime-installer-gui"; export RIME_MESSAGES_GUI
pass=0; fail=0
ok()  { pass=$((pass + 1)); echo "PASS  $1"; }
bad() { fail=$((fail + 1)); echo "FAIL  $1"; shift; [ $# = 0 ] || printf '      %s\n' "$@"; }
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
SEEN="$T/seen"; : > "$SEEN"
COVERED="nixos_copy_wait nixos_medium_open nixos_mkroot nixos_medium_damaged nixos_release_check nixos_install nixos_reclaim_tail"

# rime-install starts working when it is sourced, so its functions are taken out of it one by one.
fn() { sed -n "/^$1() {/,/^}/p" "$ENGINE"; }
# shellcheck disable=SC2016  # the pattern names a literal $2
{ for f in refused write_result wrote_disk unmount_target clear_crashed_install die save_log_to_esp live_esp_readonly restore_console; do fn "$f"; done
  grep -E '^(log|have|note)\(\) *\{.*\}$' "$ENGINE"
  echo 'check_only_from() {'; sed -n '/^CHECK_ONLY=0$/,/^case/p' "$ENGINE"; echo '}; check_only_from'
  echo 'check_copy_arm() { case "$1" in'; sed -n '/^  --check-copy)$/,/^    ;;$/p' "$ENGINE"; echo 'esac; }'
} > "$T/engine-functions.sh"
for f in refused write_result wrote_disk unmount_target clear_crashed_install die save_log_to_esp live_esp_readonly restore_console log have note nixos_check_copy; do
  grep -q "$f" "$T/engine-functions.sh" || bad "rime-install has no $f this test can take"
done

# ── the stubs ───────────────────────────────────────────────────────────────
# FAIL is a regex: the program whose command line it matches fails, after SKIP such calls went well.
stub() {
  [ -n "${FAIL:-}" ] && [[ "$*" =~ $FAIL ]] || return 0
  local n; n=$(cat "$W/calls" 2>/dev/null || echo 0); echo $((n + 1)) > "$W/calls"
  [ "$n" -lt "${SKIP:-0}" ]
}
world() {
  W="$(mktemp -d "$T/w.XXXXXX")"
  mkdir -p "$W"/{stamps/nixos-release,live/rimeinst,mounted,efi,grub/configs.d,root,uefi}
  printf 'the copy\n' > "$W/copy"
  SUM=$(sha256sum < "$W/copy" | cut -d' ' -f1); LEN=9
  echo "$SUM $LEN" > "$W/stamps/nixos-cache-image"
  touch "$W"/efi/{shimx64.efi,grubx64.efi,mmx64.efi,BOOTX64.CSV} "$W"/grub/{grub-static-efi.cfg,grub-static-pre.cfg,configs.d/a.cfg}
  LOG="$W/log"; : > "$LOG"
  export RIME_NIXOS_STAMPS="$W/stamps" RIME_LIVE_MEDIUM="$W/live" RIME_COPY_LOCK="$W/lock" RIME_INSTALL_LOCK="$W/engine.lock" RIME_EFI_SYSFS="$W/uefi"
  RESULT_ON=1; RESULT_FILE="$W/result"; REFUSED_FILE="$W/refused"; WRITING_FILE="$W/writing"; RESULT_RECOVERY_KEY=""
  PRINTK_SAVED=""; WROTE_DISK=0; INSTALLED_OK=0; ESP_IS_LIVE=0; TROOT="$W/root"; DISK=/dev/fake; ENCRYPT=no
  USERNAME=person; HOSTNAME=rime; P1=secret; LUKS_MAPPER=""; SIZE=60000000000
  # shellcheck source=/dev/null
  . "$T/engine-functions.sh"
  touch "$W/stamps/nixos-system"
  # shellcheck source=/dev/null
  . "$NIXENGINE"
  NIXOS_WORK="$W/work"; mkdir -p "$NIXOS_WORK/release"; echo '{}' > "$NIXOS_WORK/release/manifest.json"; echo x > "$NIXOS_WORK/release/rime.paths"
  NIXOS_SYSTEM=/nix/store/00000000000000000000000000000000-rime; NIXOS_CACHE=https://rime.invalid; NIXOS_UP_CACHE=""
  NIXOS_PUBKEY=rime-1:AA; NIXOS_UP_PUBKEY=up-1:AA; NIXOS_VARIANT=plain; NIXOS_INSTALL_VARIANT=plain; NIXOS_CHECKER=checker
  NIXOS_RELEASE_DIR="$W/stamps/nixos-release"; NIXOS_RELEASE=2026.1.1; NIXOS_DIGEST=sha256:0; NIXOS_KARGS=(); NIXOS_SWITCHES=()
  NIXOS_TZ=UTC; NIXOS_LANG=en_US.UTF-8; NIXOS_OFFLINE=1; NIXOS_EFI_SRC="$W/efi"; NIXOS_GRUB_STATIC="$W/grub"
  INSTALL_MODE=disk; TARGET=/dev/fake5; ESP_DEV=/dev/fake4
  # Which messages were reached: the functions and lines die() and note() were called from.
  log() {
    printf '%s\n' "$*" >> "$LOG"
    local i; for i in "${!BASH_LINENO[@]}"; do echo "${FUNCNAME[i+1]:-} ${BASH_LINENO[i]}"; done >> "$SEEN"
  }
  # Devices exist by name only.
  # shellcheck disable=SC1009,SC1073
  function [ { if test "$1" = -b; then case "$2" in /dev/fake*) return 0 ;; esac; fi; builtin [ "$@"; }
  realpath() { stub realpath "$@" || return 1; case "$2" in /dev/disk/by-partuuid/*) echo /dev/fake5 ;; *) echo "$2" ;; esac; }
  lsblk() { case "$*" in *PKNAME*) echo fake ;; *) echo "$SIZE" ;; esac; }
  losetup() {
    stub losetup "$@" || { case "$1" in --associated) echo "/dev/loop9: other"; return 0 ;; esac; return 1; }
    case "$1" in --find) echo "$W/copy" ;; esac
  }
  mount() {
    stub mount "$@" || return 1
    local at="${!#}"; mkdir -p "$at"; touch "$W/mounted/${at//\//_}"
    case "$*" in *overlay*) touch "$at/nix-cache-info" ;; esac
  }
  umount() { stub umount "$@" || return 1; local at="${!#}"; rm -f "$W/mounted/${at//\//_}"; }
  mountpoint() { test -e "$W/mounted/${2//\//_}"; }
  python3() {
    case "$*" in
      *O_EXCL*) test ! -e "$W/mounted/${TROOT//\//_}" && stub O_EXCL ;;
      *" check "*) echo "${CHECKER_SAYS:-}"
        if test "${CHECKER_RC:-0}" = 0; then
          mkdir -p "$NIXOS_WORK/release"
          printf '{"release":"2026.1.1","boot_bytes":1,"toplevel":"%s"}' "${TOP-$NIXOS_SYSTEM}" > "$NIXOS_WORK/release/summary.json"
          echo '{}' > "$NIXOS_WORK/release/manifest.json"; echo sha256:0 > "$NIXOS_WORK/release/digest"
          echo x > "$NIXOS_WORK/release/rime.paths"; echo x > "$NIXOS_WORK/release/upstream.paths"
        fi
        return "${CHECKER_RC:-0}" ;;
      *) command python3 "$@" ;;
    esac
  }
  nixos_verify() { echo "${VERIFY_SAYS:-}" > "$3.log"; stub nixos_verify "$@"; }
  flock() { if test "$*" = "-w 5 9"; then test -z "${ENGINE_RUNS:-}"; else stub flock "$@"; fi; }
  sleep() { :; }
  sync() { :; }
  blkid() { stub blkid "$@" || return 1; case "$*" in *-L*) : ;; *LABEL*) echo RIME-ESP ;; *) echo ABCD-0123 ;; esac; }
  local p
  for p in blockdev dd wipefs udevadm sgdisk partprobe mkfs.vfat mkfs.btrfs btrfs chattr fatlabel; do
    eval "$p() { stub $p \"\$@\"; }"
  done
  lsattr() { :; }; findmnt() { :; }; add_windows_entry() { :; }; copy_network_to() { :; }; disk_is_loopback() { return 0; }
  part_dev() { stub part_dev "$@" && echo "$1$2"; }
  nixos_nix() { stub nixos_nix "$@"; }
  nixos_in_target() {
    stub in_target "$@" || return 1
    case "$*" in
      nixos-install*) mkdir -p "$TROOT/etc" "$TROOT/nix/var/nix/profiles" "$TROOT/boot/loader/entries"
        stub etc-NIXOS && touch "$TROOT/etc/NIXOS"
        ln -sfn system-1-link "$TROOT/nix/var/nix/profiles/system"
        if stub profile; then ln -sfn "$NIXOS_SYSTEM" "$TROOT/nix/var/nix/profiles/system-1-link"; fi
        if stub boot-entry; then touch "$TROOT/boot/loader/entries/a.conf"; fi ;;
      *useradd*) if stub shadow; then echo "$USERNAME:\$y\$x" > "$TROOT/etc/shadow"; else touch "$TROOT/etc/shadow"; fi
        echo "$USERNAME:x:1000:1000::/var/home/$USERNAME:/bin/sh" > "$TROOT/etc/passwd" ;;
      *chpasswd*) command cat > /dev/null ;;
    esac
  }
}
handoff() {  # OFFSET BYTES — a copy the Windows app staged in the target
  ESP_IS_LIVE=1; INSTALL_MODE=partition
  printf 'version=1\nroot_partuuid=00000000-0000-0000-0000-000000000005\ncache_offset=%s\ncache_bytes=%s\n' "$1" "$2" > "$W/live/rimeinst/handoff.cfg"
}
STAGED=30001856512
staged() { handoff "$STAGED" 9; }
stick() { cp "$W/copy" "$W/live/nix-cache.img"; }
# As nixos_medium_open leaves things when the preflight is through.
opened() { NIXOS_STAGED=1 NIXOS_TAIL_OFFSET=$STAGED NIXOS_TAIL_LEN=$LEN NIXOS_TAIL_SUM=$SUM; }

broken='command not found|unbound variable|syntax error|bad substitution|unexpected|No such file|ambiguous redirect|invalid option|integer expression'
# refuses NAME before|after|staged MESSAGE COMMAND...: it ends with that message, once on each stream and in the result
# file, and with the paragraph that is true for what happened to the disk.
refuses() {
  local name="$1" state="$2" want="$3" rc=0 out err why=(); shift 3
  ( world; "$@" ) > "$T/out" 2> "$T/err" || rc=$?
  out=$(cat "$T/out"); err=$(cat "$T/err")
  [ "$rc" = 1 ] || why+=("exit code $rc")
  [ "$(grep -c '^RIME-INSTALL-FAILED: .' "$T/out")" = 1 ] || why+=("not one failure line on stdout")
  [ "$(grep -c '^RIME-INSTALL-FAILED: .' "$T/err")" = 1 ] || why+=("not one failure line on stderr")
  case "$out" in *"RIME-INSTALL-FAILED: "*"$want"*) : ;; *) why+=("does not say: $want") ;; esac
  grep -qE "$broken" "$T/out" "$T/err" && why+=("the shell complained: $(grep -hEm1 "$broken" "$T/out" "$T/err")")
  case "$state" in
    before) [[ $out == *"Nothing has been erased"* && $err == *"Nothing was written."* ]] || why+=("does not say that nothing was erased") ;;
    after) [[ $out != *"Nothing has been erased"* && $err == *"may already have been erased"* && $err != *Windows* ]] || why+=("wrong words about the disk") ;;
    staged) [[ $out != *"Nothing has been erased"* && $err == *"Windows was not changed"*"restart it."*"'Remove the prepared setup'"* && $err != *"will not boot"* ]] || why+=("does not say what is left and what to do in Windows") ;;
  esac
  if [ ${#why[@]} = 0 ]; then ok "$name"; else bad "$name" "${why[@]}" "$(tail -n 25 "$T/out" "$T/err")"; fi
}
# works NAME TEXT COMMAND...: exit 0, that text, no failure line.
works() {
  local name="$1" want="$2" rc=0; shift 2
  ( world; "$@" ) > "$T/out" 2>&1 || rc=$?
  if [ "$rc" = 0 ] && grep -qF -- "$want" "$T/out" && ! grep -qE "RIME-INSTALL-FAILED|$broken" "$T/out"; then ok "$name"
  else bad "$name" "exit code $rc, wanted: $want" "$(tail -n 25 "$T/out")"; fi
}
WINDOWS="Restart into Windows and run the Rime OS installer again."
STICK="Check the downloaded ISO against its SHA-256"

# ── 1a. the copy, before anything is erased ─────────────────────────────────
c() { stick; nixos_medium_open; echo opened; };                       works   "a stick's copy opens" opened c
c() { staged; nixos_medium_open; echo opened; };                      works   "a staged copy opens, closes and opens again" opened c
c() { staged; FAIL='^flock'; nixos_medium_open; };                    refuses "the copy is still being checked" before "still being checked by another program" c
c() { staged; mkdir -p "$NIXOS_WORK/cache"; mount "$NIXOS_WORK/cache"; FAIL='^umount'; nixos_medium_open; }
                                                                      refuses "an earlier attempt holds the copy" before "Restart the computer from the installer" c
c() { stick; echo nonsense > "$W/stamps/nixos-cache-image"; nixos_medium_open; }; refuses "the ISO has no stamp for its copy" before "does not say which copy" c
c() { stick; echo more >> "$W/live/nix-cache.img"; nixos_medium_open; };          refuses "a stick's copy of the wrong size" before "bytes instead of 9" c
c() { nixos_medium_open; };                                           refuses "a stick without its copy" before "$STICK" c
c() { stick; FAIL='^losetup --find'; nixos_medium_open; };            refuses "a stick's copy that does not open" before "it could not be opened" c
c() { stick; echo "THE COPY" > "$W/copy"; nixos_medium_open; };       refuses "a stick's copy with changed bytes" before "it is damaged" c
c() { staged; echo "THE COPY" > "$W/copy"; nixos_medium_open; };      refuses "a staged copy with changed bytes" before "$WINDOWS" c
c() { handoff "$STAGED" 8; nixos_medium_open; };                      refuses "a hand-off with another size" before "8 bytes instead of 9" c
c() { staged; FAIL='^realpath'; nixos_medium_open; };                 refuses "the prepared partition is gone" before "is gone" c
c() { handoff 59999518720 9; nixos_medium_open; };                    refuses "a copy in the partition's last MiB" before "outside /dev/fake5" c
c() { handoff 1048576 9; nixos_medium_open; };                        refuses "a copy that leaves no room" before "leaves only 0 GB" c
c() { staged; INSTALL_MODE=disk; nixos_medium_open; };                refuses "the whole disk that holds the copy" before "Choose the partition the Windows app prepared" c
c() { staged; FAIL='^losetup --associated'; nixos_medium_open; };     refuses "a staged copy another program has open" before "another program holds /dev/fake5 open" c
c() { staged; FAIL='^O_EXCL'; nixos_medium_open; };                   refuses "a staged partition another program claims" before "another program holds /dev/fake5 open" c
c() { staged; FAIL='^losetup --find' SKIP=1; nixos_medium_open; };    refuses "a staged copy that opens only once" before "could not be opened a second time" c
c() { staged; FAIL='^blockdev'; nixos_medium_open; };                 refuses "a partition whose cache cannot be dropped" before "could not be opened a second time" c

# rime-install --check-copy, as the window calls it
c() { staged; NIXOS=1; check_copy_arm --check-copy /dev/fake5; };     works   "--check-copy: a good copy" RIME-COPY-OK c
c() { staged; NIXOS=1; echo X > "$W/copy"; check_copy_arm --check-copy /dev/fake5; }; refuses "--check-copy: a damaged copy" before "$WINDOWS" c
# While an install runs, both programs see the same mounts: the check may not touch the install's, whatever stops it.
beside() {  # ARGUMENT... — a check that meets a running install; prints what it left mounted
  check_only_from "$1"; trap 'ls "$W/mounted" >&2' EXIT
  mount "$TROOT"; mount "$TROOT/boot"; mount "$NIXOS_WORK/medium"; mount overlay "$NIXOS_WORK/cache"
  FAIL='^flock' ENGINE_RUNS=1
  unmount_target                     # rime-install's own start
  staged; [ "$1" != --check-copy ] || check_copy_arm "$@"
}
for a in --check-copy --check-passphrase; do
  ( world; beside "$a" /dev/fake5 ) > "$T/out" 2> "$T/err"
  if [ "$(grep -cE '_root$|_root_boot$|_medium$|_cache$' "$T/err")" = 4 ]; then ok "$a beside a running install leaves its mounts alone"
  else bad "$a beside a running install leaves its mounts alone" "$(cat "$T/out" "$T/err")"; fi
done
c() { beside --check-copy /dev/fake5; };                              refuses "--check-copy: an install has the copy" before "still being checked by another program" c
# The copy's lock is free, the install's is not.
( world; check_only_from --check-copy; trap 'ls "$W/mounted" >&2' EXIT; mount "$TROOT"; mount "$TROOT/boot"; ENGINE_RUNS=1; staged; check_copy_arm --check-copy /dev/fake5 ) > "$T/out" 2> "$T/err"
if [ "$(grep -cE '_root$|_root_boot$' "$T/err")" = 2 ]; then ok "--check-copy never unmounts the target while an install runs"
else bad "--check-copy never unmounts the target while an install runs" "$(cat "$T/out" "$T/err")"; fi
c() { check_only_from --check-copy; trap 'echo "left: $(ls "$W/mounted" | wc -l), check only: $CHECK_ONLY"' EXIT
      mount "$TROOT"; mount "$NIXOS_WORK/grow"; mount "$NIXOS_WORK/medium"; mount overlay "$NIXOS_WORK/cache"; staged
      check_copy_arm --check-copy /dev/fake5; }
works "--check-copy after a crashed install: clears it and reads the copy" RIME-COPY-OK c
works "--check-copy after a crashed install: nothing stays mounted" "left: 0, check only: 1" c
( world; beside --headless ) > "$T/out" 2> "$T/err"
if grep -qE '_medium$' "$T/err" && ! grep -qE '_root$' "$T/err"; then ok "an install clears an earlier one's target, not a copy that is being read"
else bad "an install clears an earlier one's target, not a copy that is being read" "$(cat "$T/out" "$T/err")"; fi
( world; staged; FAIL='^losetup --find' SKIP=1; check_only_from --check-copy; trap 'ls "$W/mounted" >&2' EXIT; check_copy_arm --check-copy /dev/fake5 ) > "$T/out" 2> "$T/err"
if ! grep -qE '_(medium|cache)$' "$T/err" && grep -q "a second time" "$T/out"; then ok "--check-copy lets go of what it opened itself"
else bad "--check-copy lets go of what it opened itself" "$(cat "$T/out" "$T/err")"; fi
c() { NIXOS=1; check_copy_arm --check-copy; }
( world; c ) > "$T/out" 2> "$T/err"; rc=$?
if [ "$rc" = 1 ] && grep -q "RIME-INSTALL-FAILED: --check-copy needs" "$T/out" && ! grep -qE "$broken" "$T/err"; then ok "--check-copy: no partition named"
else bad "--check-copy: no partition named" "rc $rc" "$(cat "$T/out" "$T/err")"; fi

# ── 1b. the release check and a computer without UEFI ───────────────────────
c() { rmdir "$W/uefi"; nixos_preflight; };                            refuses "a computer in legacy BIOS mode" before "legacy BIOS mode" c
c() { nixos_release_check; echo checked; };                           works   "a good release" checked c
c() { CHECKER_RC=2 CHECKER_SAYS="unreachable: a file is missing"; nixos_release_check; }; refuses "offline: a narinfo that cannot be read" before "$STICK" c
c() { CHECKER_RC=2 CHECKER_SAYS="unreachable: no answer" NIXOS_OFFLINE=0; nixos_release_check; }; refuses "network: the cache is silent" before "Check the network connection" c
c() { CHECKER_RC=1 CHECKER_SAYS="refused: bad signature"; nixos_release_check; };         refuses "offline: a refused release" before "This ISO is damaged or is not a Rime OS release" c
c() { CHECKER_RC=1 CHECKER_SAYS="refused: bad signature" NIXOS_OFFLINE=0; nixos_release_check; }; refuses "network: a refused release" before "The ISO or its package cache is not" c
c() { TOP=""; nixos_release_check; };                                 refuses "a release that names no system" before "named no system" c
c() { FAIL=nixos_verify VERIFY_SAYS="path '/nix/store/abc-x' was modified! expected"; nixos_release_check; }; refuses "offline: a changed path" before "/nix/store/abc-x was changed or damaged" c
c() { FAIL=nixos_verify VERIFY_SAYS="path 'x' is untrusted"; nixos_release_check; };      refuses "offline: a wrong signer" before "not signed by rime-1 (https://rime.invalid) and up-1" c
c() { FAIL=nixos_verify; nixos_release_check; };                      refuses "offline: an unreadable path" before "could not be read completely" c
c() { FAIL=nixos_verify NIXOS_OFFLINE=0; nixos_release_check; };      refuses "network: a wrong signer" before "is not signed by rime-1" c

# ── 1c. after the erase: every step of the install fails once ───────────────
c() { staged; opened; nixos_install; echo "installed"; };             works   "a staged install, to its end" installed c
c() { INSTALL_MODE=disk; NIXOS_STAGED=0; nixos_install; echo "installed"; }; works "a whole-disk install, to its end" installed c
c() { staged; opened; FAIL='^btrfs filesystem resize'; nixos_install; echo installed; }; works "the space cannot be taken back" "tries again at its first start" c
while IFS=';' read -r at skip want; do
  [ -n "$at" ] || continue
  c() { staged; opened; FAIL="$at" SKIP="$skip"; nixos_install; };    refuses "staged install, $at fails${skip:+ (after $skip)}" staged "$want" c
  # Only a staged install lets go of a copy and opens it again.
  case "$want" in *copy*) continue ;; esac
  c() { FAIL="$at" SKIP="$skip"; INSTALL_MODE=partition; nixos_install; }; refuses "install into a partition, $at fails${skip:+ (after $skip)}" after "$want" c
done <<'E'
^wipefs;;Could not clear /dev/fake5
^O_EXCL;;Another program holds this installer's copy of Rime OS on /dev/fake5 open
^mkfs.btrfs;;mkfs.btrfs failed on /dev/fake5
^losetup --find;;copy of Rime OS on /dev/fake5 could not be opened again
^mount.*subvolid=5;;Could not mount the new root filesystem
^btrfs subvolume;;Could not create the subvolume @nixos
^umount /.*root$;;Could not unmount the new root filesystem
^mount.*@nixos;;Could not mount @nixos
^chattr;;Could not make /var/log/journal No_COW
^mount.*@nix,;;Could not mount @nix
^mount.*@home;;Could not mount @home
^mount.*(--bind|umask);;Could not mount the EFI partition
^blkid.*UUID;;The EFI partition has no UUID
^nixos_nix copy;;Copying the system from https://rime.invalid failed
^nixos_nix path-info;;The copied system is incomplete
^in_target nixos-install;;nixos-install failed
^etc-NIXOS;;nixos-install left no /etc/NIXOS
^profile;;The system profile does not point at
^boot-entry;;The boot hook wrote no boot entry
E
c() { staged; opened; mkfs.btrfs() { echo X > "$W/copy"; }; nixos_install; }; refuses "the copy changed under mkfs" staged "changed while the partition was being prepared" c
c() { staged; opened; FAIL='remount,rw'; nixos_install; };            refuses "staged: the EFI partition stays read-only" staged "writable" c
c() { staged; opened; cp() { return 1; }; nixos_install; };           refuses "staged: the boot loader cannot be written" staged "Could not write the boot loader" c
c() { staged; opened; nixos_host_toml() { return 1; }; nixos_install; };      refuses "staged: host.toml cannot be written" staged "Could not write host.toml" c
c() { staged; opened; NIXOS_UP_CACHE=https://up.invalid; echo x > "$NIXOS_WORK/release/upstream.paths"; FAIL='^nixos_nix copy'; nixos_install; }
                                                                      refuses "staged: the first copy fails" staged "from https://up.invalid failed" c
c() { staged; opened; nixos_release_state() { return 1; }; nixos_install; };  refuses "staged: the release cannot be recorded" staged "Could not record" c
c() { staged; opened; nixos_switches() { return 1; }; nixos_install; };       refuses "staged: a feature cannot be switched on" staged "Could not switch on" c
for at in sgdisk\ --zap 'sgdisk -n' part_dev mkfs.vfat 'wipefs -a /dev/fake$'; do
  c() { FAIL="$at"; nixos_install; };                                 refuses "whole disk, $at fails" after "/dev/fake" c
done
# The system is on the disk already; only a computer with a stick has a boot menu entry to start the installer again.
late() {
  local name="$1" want="$2"; shift 2
  refuses "staged: $name" staged "$want" "$@"
  # shellcheck disable=SC2317
  staged() { INSTALL_MODE=partition; }; opened() { :; }
  ( world; "$@" ) > "$T/out" 2> "$T/err"; local rc=$?
  if [ "$rc" = 1 ] && grep -qF -- "RIME-INSTALL-FAILED: $want" "$T/out" && grep -q "Rime OS IS installed there" "$T/err" && ! grep -qE "$broken" "$T/out" "$T/err"; then ok "from a stick: $name"
  else bad "from a stick: $name" "rc $rc, wanted: $want" "$(cat "$T/out" "$T/err")"; fi
  eval "$STAGED_FNS"
}
STAGED_FNS=$(declare -f staged opened)
c() { staged; opened; FAIL=useradd; nixos_install; };                 late "the account cannot be made" "Could not create the account person" c
c() { staged; opened; FAIL=chpasswd; nixos_install; };                late "the password cannot be set" "Could not set the password of person" c
c() { staged; opened; FAIL='^shadow'; nixos_install; };               late "the account has no password" "The account person has no password" c
c() { staged; opened; FAIL='^fatlabel'; nixos_install; };             late "the EFI partition cannot be named" "Could not name the EFI partition" c
c() { staged; opened; install() { case "$*" in *grow-root*) return 1 ;; esac; command install "$@"; }; nixos_install; }
                                                                      refuses "staged: the note for the first start cannot be written" staged "Could not write to the new system" c
# The bootc edition beside Windows: its firmware entry may exist when a later step fails, so it says nothing about that.
c() { NIXOS=0; ESP_IS_LIVE=1; INSTALL_MODE=partition; WROTE_DISK=1; INSTALLED_OK=1; die "Could not create the account person."; }
( world; c ) > "$T/out" 2> "$T/err"; rc=$?
if [ "$rc" = 1 ] && grep -q "Rime OS IS installed there" "$T/err" && ! grep -qE "Windows|NOT completely|$broken" "$T/out" "$T/err"; then ok "bootc, staged: the account cannot be made"
else bad "bootc, staged: the account cannot be made" "rc $rc" "$(cat "$T/out" "$T/err")"; fi
# "This computer still starts Windows" holds because the firmware entry comes after the last step that can fail.
c() { staged; opened; disk_is_loopback() { echo "firmware entry"; return 0; }; FAIL='^fatlabel'; nixos_install; }
( world; c ) > "$T/out" 2>&1
if grep -q "RIME-INSTALL-FAILED" "$T/out" && ! grep -q "firmware entry" "$T/out"; then ok "a failed install leaves no firmware entry"; else bad "a failed install leaves no firmware entry" "$(cat "$T/out")"; fi

# ── 2. nothing was left out ─────────────────────────────────────────────────
# The encrypted volume is made only on a whole disk; checks.installer-nixos installs one.
missed=$(python3 -I - "$NIXENGINE" "$SEEN" "$COVERED" <<'PY'
import re, sys
seen = {(a, int(b)) for a, b in (l.split() for l in open(sys.argv[2]) if len(l.split()) == 2)}
cover, fn, crypt = sys.argv[3].split(), "", False
lines = open(sys.argv[1]).read().split("\n")
for n, line in enumerate(lines, 1):
    m = re.match(r"([a-z_]+)\(\) \{", line)
    if m:
        fn = m[1]
    if fn == "nixos_install" and 'if [ "$ENCRYPT" = yes ]' in line and "rootname" not in line:
        crypt = True
    elif line == "  fi":
        crypt = False
    if fn in cover and not crypt and re.search(r'(^|[ (])(die|nixos_fail|nixos_medium_damaged) "|else note "', line):
        # bash counts a command that spans lines from its first or its last one
        if not any((fn, k) in seen for k in range(n - 3, n + 8)):
            print(f"{fn} line {n}: {line.strip()[:110]}")
PY
)
if [ -z "$missed" ]; then ok "every message of $COVERED was printed"; else bad "messages no case here prints" "$missed"; fi

# ── 3. the window ───────────────────────────────────────────────────────────
if T="$T" python3 -I - > "$T/out" 2>&1 <<'PY'
import fcntl, importlib.machinery, importlib.util, os, subprocess, sys, types

class W:
    """Any GTK object: it remembers its text, state and children."""
    def __init__(self, *a, **kw):
        self.__dict__.update(text=kw.get("label", "") or "", kids=[], on={}, shown=True, sensitive=True)
    def append(self, w): self.kids.append(w)
    set_child = append
    def set_text(self, t): self.text = t
    def get_text(self): return self.text
    def set_visible(self, v): self.shown = v
    def set_sensitive(self, v): self.sensitive = bool(v)
    def connect(self, name, cb): self.on[name] = cb
    def __iter__(self): return iter(self.kids)
    def __getattr__(self, name): return lambda *a, **k: W()

class Any(type):   # and what is called on a class itself
    def __getattr__(cls, name): return lambda *a, **k: W()
class Lib(types.ModuleType):
    def __getattr__(self, name): return Any(name, (W,), {"__getattr__": W.__getattr__})
class Enum:
    def __getattr__(self, name): return Enum()

gi, repo = types.ModuleType("gi"), types.ModuleType("gi.repository")
gi.require_version = lambda *a: None
for n in ("Gtk", "Adw", "Gdk", "GLib", "Gio", "Pango"):
    lib = Lib(n)
    for e in ("Orientation", "Align", "PolicyType", "WrapMode", "AccessibleRole", "ApplicationFlags", "AccessibleProperty"):
        setattr(lib, e, Enum())
    setattr(repo, n, lib); sys.modules["gi.repository." + n] = lib
repo.GLib.idle_add = lambda f, *a: f(*a)
sys.modules.update({"gi": gi, "gi.repository": repo})
path = os.environ["RIME_MESSAGES_GUI"]
loader = importlib.machinery.SourceFileLoader("gui", path)
sys.dont_write_bytecode = True
gui = importlib.util.module_from_spec(importlib.util.spec_from_loader("gui", loader)); loader.exec_module(gui)

class Now:   # a thread that has already run
    def __init__(self, target, daemon=False): self.target = target
    def start(self): self.target()
gui.threading = types.SimpleNamespace(Thread=Now)
gui.device_fingerprint = lambda dev: "id " + dev
gui.list_partitions = lambda disk: [{"dev": "/dev/fake5", "size": "60G", "fstype": "", "label": ""}]
failed = 0
def check(name, ok, got=""):
    global failed
    print(("PASS  " if ok else "FAIL  ") + "the window: " + name + ("" if ok else f"\n      {got}"))
    failed += not ok
def words(w):
    return " | ".join(([w.text] if w.text and w.shown else []) + [t for t in map(words, w.kids) if t]) if w.shown else ""
def button(w, label):
    if w.text == label and "clicked" in w.on: return w
    return next((b for b in (button(k, label) for k in w.kids) if b), None)

def app(staged=True):
    a = gui.Installer()
    a.disk, a.target, a.esp = "/dev/fake", "/dev/fake5", "/dev/fake4"
    a.answers.update(mode="partition", username="person", hostname="rime", encrypt="no")
    a.staged = {"disk": a.disk, "target": a.target, "esp": a.esp, "size": 1, "copy": True} if staged else None
    a.is_compact = lambda: False
    a.went = []; a.go = a.went.append
    return a

NO = "RIME-INSTALL-FAILED: This installer's own copy of Rime OS cannot be used: it is damaged.\n\nNothing has been erased\n"
ERASE = "Erase and install"
for name, answer, says in (
        ("a good copy can be confirmed", (0, "Reading\nRIME-COPY-OK\n"), None),
        ("a damaged copy cannot, and it says why", (1, NO), "it is damaged. Nothing has been erased. Restart into Windows"),
        ("an engine that says nothing is no yes", (1, ""), "could not be checked. Nothing has been erased. Restart into Windows"),
        ("exit code 0 without the word is no yes", (0, ""), "could not be checked.")):
    a = app(); calls = []
    gui.run = lambda cmd, timeout=15, answer=answer: calls.append(cmd) or answer
    a.check_copy(); page = a.p_confirm(); go = button(page, ERASE)
    a.e_erase.set_text("ERASE"); a.e_erase.on["changed"](a.e_erase); a.e_erase.on["activate"](a.e_erase)
    text = words(page)
    good = (go.sensitive and a.went == ["run"] and "copy of Rime OS" not in text) if says is None else \
           (not go.sensitive and a.went == [] and says in text)
    check(name, good and calls == [[gui.ENGINE, "--check-copy", "/dev/fake5"]], f"{go.sensitive} {a.went} {calls} {text}")

a = app(); later = []
gui.threading = types.SimpleNamespace(Thread=lambda target, daemon=False: types.SimpleNamespace(start=lambda: later.append(target)))
gui.run = lambda cmd, timeout=15: (0, "RIME-COPY-OK\n")
a.check_copy(); page = a.p_confirm(); a.e_erase.set_text("ERASE"); a.e_erase.on["changed"](a.e_erase)
go = button(page, ERASE); waiting = words(page)
check("while the copy is read, nothing can be confirmed", not go.sensitive and "Checking this installer's copy of Rime OS. You can erase when it is done." in waiting, waiting)
later[0]()
check("and when it is through, it can", go.sensitive and "Checking" not in words(page), words(page))

real_run, gui.run = gui.run, lambda cmd, timeout=15: calls.append(cmd) or (0, "RIME-COPY-OK\n")
gui.threading = types.SimpleNamespace(Thread=Now)
gui.ENGINE_LOCK, gui.RESULT_FILE, gui.REFUSED_FILE = (os.environ["T"] + n for n in ("/engine.lock", "/result", "/refused"))
real_handoff, gui.read_handoff = gui.read_handoff, lambda: ({"disk": "/dev/fake", "target": "/dev/fake5", "esp": "/dev/fake4", "size": 1, "copy": True}, "")
CHECK = [gui.ENGINE, "--check-copy", "/dev/fake5"]
def opened(running, result=""):
    """The window as it opens, with a real engine lock held or not; which programs it ran for the copy, and its page."""
    calls.clear(); a = gui.Installer(); went = []; a.go = went.append
    open(gui.ENGINE_LOCK, "w").close()
    if result: open(gui.RESULT_FILE, "w").write(result)
    def run(cmd, timeout=15):
        if cmd[0] != "flock": return gui_run(cmd, timeout)
        p = subprocess.run(cmd, capture_output=True, text=True); return p.returncode, p.stdout
    gui_run, gui.run = gui.run, run
    lock = open(gui.ENGINE_LOCK, "a")
    if running: fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        a.startup(None); first = list(calls)
        if went == ["done"]: calls.clear(); a.clear_result_and_restart()
    finally:
        lock.close(); gui.run = gui_run
        if os.path.exists(gui.RESULT_FILE): os.unlink(gui.RESULT_FILE)
    return went, first, list(calls)
got = opened(False); check("it opens: the staged copy is checked", got[0] == ["welcome"] and got[1] == [CHECK], got)
got = opened(True); check("it opens again while an install runs: the copy is left to that install", got[0] == ["run"] and got[1] == [], got)
got = opened(False, "status=failed\nmessage=x\n")
check("it opens on a failed install: the copy is checked when that is tried again", got[0] == ["done", "welcome"] and got[1] == [] and got[2] == [CHECK], got)
# A finished install, then a second attempt that changed no disk, and a window that crashed meanwhile.
def lsblk(cmd, timeout=15):
    if "MOUNTPOINT" in cmd[2]: return 0, "sda \nsda1 /run/initramfs/live\nsdb \nvda \n"
    if "PKNAME" in cmd: return 0, "sda\n"
    return 0, "".join('NAME="%s" TYPE="disk" RM="%s" TRAN="%s" SIZE="8G" MODEL="Stick"\n' % d for d in (("sda", 1, "usb"), ("sdb", 1, "usb"), ("sdc", 1, "usb"), ("nvme0n1", 0, "nvme")))
before_run, gui.run = gui.run, lsblk
got = [d for d, _ in gui.key_sticks("/dev/sdc")]; gui.run = before_run
check("a copy of the key is not offered to the installer's own stick, nor to the installed or a fixed disk", got == ["/dev/sdb"], got)
gui.key_sticks = lambda disk: []
def record(refused):
    open(gui.RESULT_FILE, "w").write("status=ok\nmessage=\nmode=disk\ndisk=/dev/fakeA\nusername=first\nhostname=h\nrecovery_key=abcd-efgh\n")
    if refused: open(gui.REFUSED_FILE, "w").write("status=failed\nmessage=Too small. The Rime OS that was installed before is still there.\n")
def opens():
    a = gui.Installer(); a.went = []; a.go = a.went.append; a._log_tail = lambda: ""; a.startup(None); return a
SHOW, STAY = "Show the finished installation", "Stay in the installer"
real_flock, gui.engine_running = gui.engine_running, lambda: False
record(True); a = opens(); page = a.p_done(); text = words(page)
check("it opens after a refused second attempt: says so, not that it is installed", a.went == ["done"] and "Installation failed" in text and "Too small. The Rime OS that was installed before is still there." in text
      and "Rime OS is installed." not in text and "abcd-efgh" not in text and button(page, SHOW), text)
button(page, SHOW).on["clicked"](None); page = a.p_done(); text = words(page)
check("and the finished install's page, with its key, is one button away", a.went == ["done", "done"] and "Rime OS is installed." in text and "abcd-efgh" in text and not os.path.exists(gui.REFUSED_FILE), text)
def find(w, text): return w if w.text == text else next((f for f in (find(k, text) for k in w.kids) if f), None)
ack, both = find(page, "I have written down the recovery key"), [button(page, STAY), button(page, "Reboot now")]
before = [b.sensitive for b in both]; ack.on["toggled"](ack)
check("it is left only when the key is written down", before == [False, False] and [b.sensitive for b in both] == [True, True], before)
record(True); a = opens(); a.clear_result_and_restart()
check("'Try again' keeps the finished install's record", not os.path.exists(gui.REFUSED_FILE) and gui.read_result()["recovery_key"] == "abcd-efgh", os.listdir(os.environ["T"]))
os.unlink(gui.RESULT_FILE); a = opens(); a.ok, a.err = False, "x"
check("without an earlier install there is no such button", a.went == ["welcome"] and not button(a.p_done(), SHOW), a.went)
gui.engine_running = real_flock
# The engine was killed and the copy it started goes on, with the engine's lock: "Try again" waits for it.
def held(cmd, timeout=15):
    if cmd[0] == "flock": p = subprocess.run(cmd, capture_output=True, text=True); return p.returncode, p.stdout
    calls.append(cmd); return 0, "RIME-COPY-OK\n"
plain, gui.run = gui.run, held; calls.clear(); later = []
gui.threading = types.SimpleNamespace(Thread=lambda target, daemon=False: types.SimpleNamespace(start=lambda: later.append(target)))
with open(gui.ENGINE_LOCK, "a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    a = app(); a.clear_result_and_restart(); page = a.p_confirm(); go = button(page, ERASE)
    a.went.clear(); a.e_erase.set_text("ERASE"); a.e_erase.on["changed"](a.e_erase); a.e_erase.on["activate"](a.e_erase)
    check("tried again while a killed install still copies: it waits and says so", len(later) == 1 and not go.sensitive and a.went == []
          and "Waiting for the stopped installation to finish, then checking" in words(page), (len(later), go.sensitive, a.went, words(page)))
for t in later: t()
check("and when that is over and the copy is good, it can be confirmed", go.sensitive and calls == [CHECK] and "Waiting" not in words(page), (go.sensitive, calls, words(page)))
gui.run, gui.threading = plain, types.SimpleNamespace(Thread=Now)

seen = iter([(None, "/dev/fake5 is mounted"), gui.read_handoff()]); gui.read_handoff = lambda: next(seen); calls.clear()
a = gui.Installer(); a.go = lambda name: None; a.take_handoff(); before = a.staged; a.clear_result_and_restart()
check("tried again after an install it could not read the hand-off in: it reads it now", before is None and a.staged and a.target == "/dev/fake5"
      and a.answers["mode"] == "partition" and [c for c in calls if c[0] != "flock"] == [CHECK], (before, a.staged, calls))
gui.run = real_run

ids = {k: f"0000000{i}-0000-0000-0000-000000000000" for i, k in enumerate(("esp_partuuid", "root_partuuid", "disk_guid"))}
gui.HANDOFF = os.environ["T"] + "/handoff"; open(gui.HANDOFF, "w").write("version=1\ncache_offset=1\n" + "".join(f"{k}={v}\n" for k, v in ids.items()))
exists, realpath = os.path.exists, os.path.realpath
os.path.exists = lambda p: p.startswith("/dev/disk/by-partuuid/") or exists(p)
os.path.realpath = lambda p, **k: ("/dev/fake4" if ids["esp_partuuid"] in p else "/dev/fake5") if p.startswith("/dev/disk/") else realpath(p, **k)
for where, good in (("", True), ("/run/rime-target\n/run/rime-target/nix\n", True), ("/run/rime-installer/nixos/grow\n", True),
                    ("/mnt\n", False), ("/run/rime-target\n/mnt\n", False), ("/run/rime-targets\n", False)):
    def said(cmd, timeout=15):
        if cmd[0] == "lsblk":
            esp = cmd[-1] == "/dev/fake4"
            return 0, f'NAME="x" PKNAME="fake" TYPE="part" PARTTYPE="{gui.GPT_ESP_TYPE if esp else gui.GPT_LINUX}" PTUUID="{ids["disk_guid"]}" FSTYPE="{"vfat" if esp else "btrfs"}" LABEL="{"RIME-EFI" if esp else "rime-root"}" SIZE="1"'
        return 0, ("/dev/fake4" if cmd[-1] == gui.LIVE_MOUNT else where)
    gui.run = said; got = real_handoff()
    check(f"a hand-off whose partition is mounted at {where.split() or 'nothing'} is {'used' if good else 'refused'}",
          (got[0] or {}).get("target") == "/dev/fake5" if good else got == (None, "/dev/fake5 is mounted"), got)
os.path.exists, os.path.realpath, gui.run = exists, realpath, real_run

for staged, edition in ((True, "nixos"), (True, "bootc"), (False, "nixos")):
    gui.stamp = lambda name: "/nix/store/x" if (name, edition) == ("nixos-system", "nixos") else ""
    a = app(staged); a.ok = False; a.err = "mkfs.btrfs failed on /dev/fake5"; a._log_tail = lambda: ""
    text = words(a.p_done())
    check(f"a failed install, {'staged' if staged else 'from a stick'}, {edition}", a.err in text and "Installation failed." in text
          and ("this computer still starts Windows" in text and '"Remove the prepared setup"' in text) == (staged and edition == "nixos"), text)

os.environ["RIME_EFI_SYSFS"] = "/nowhere"
gui.stamp = lambda name: {"nixos-system": "/nix/store/x", "nixos-cache": "iso"}.get(name, "")
text = words(app(False).p_welcome())
check("a computer in legacy BIOS mode", "legacy BIOS mode" in text and "Nothing on any disk has been changed." in text, text)
os.environ["RIME_EFI_SYSFS"] = "/"
text = words(app(False).p_welcome())
check("an offline installer asks for no network", "no internet connection is used" in text and "ownload" not in text, text)
gui.list_partitions = lambda disk: [{"dev": "/dev/fake1", "size": "100M", "fstype": "vfat", "label": "", "parttype": gui.GPT_ESP_TYPE}]
for name, probe, says in (("only Windows' EFI partition", (True, 1 << 40), "belongs to Windows"), ("a full EFI partition", (False, 1), "too full or too small"),
                          ("an EFI partition that cannot be read", None, "could not be read")):
    gui.probe_esp = lambda dev, probe=probe: probe
    text = words(app(False).p_part())
    check(name, says in text and "needs an EFI partition of its own" in text, text)
sys.exit(failed != 0)
PY
then :
elif ! grep -q '^FAIL' "$T/out"; then bad "the window's messages could not be run" "$(tail -n 20 "$T/out")"; fi
cat "$T/out"
pass=$((pass + $(grep -c '^PASS' "$T/out"))); fail=$((fail + $(grep -c '^FAIL' "$T/out")))

echo; echo "$pass passed, $fail failed"
[ "$fail" = 0 ]
