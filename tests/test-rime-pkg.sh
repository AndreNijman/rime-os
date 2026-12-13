#!/usr/bin/env bash
# ─────────────────────────────────────────────────────────────────────────────
#  test-rime-pkg.sh — assertions against the SHIPPED package engine,
#  files/system/libexec/rime-pkg. Nothing here re-implements it: every case
#  either runs the script as a process or sources it and calls the very function
#  the image runs.
#
#  ── Why this file exists ────────────────────────────────────────────────────
#  `rime install /path/to/some.rpm` added a second kind of argument to a command
#  that previously took only package names, and the classifier that tells them
#  apart is a policy decision with two sharp edges:
#
#    1. The Flatpak rule matches `org.foo.Bar.rpm`. If the file test does not run
#       FIRST, a file the user pointed at is silently sent to Flathub, which then
#       fails with a message about an application id the user never typed.
#    2. The package NAME read out of an untrusted RPM header is used to build a
#       path under /var/lib/rime/pkg/local, by a script running as root. A name
#       like `../../…` must be refused, not concatenated.
#
#  On top of that sits the signature policy. Rime refuses any RPM it cannot
#  verify; the ONLY way past that is `--allow-unsigned` for a named file, and the
#  refusal has to tell the user exactly that. A regression there is not a crash —
#  it is a machine that installs unverified software quietly, or one that refuses
#  a legitimate vendor RPM with no way forward. Both are silent until someone
#  reads the source, so they are pinned here instead.
#
#  ── What it deliberately does NOT do ────────────────────────────────────────
#  No root, no network, no writes outside a temp directory, no extension is ever
#  built or merged. Every case below is reached BEFORE the engine's root gate or
#  is a pure function. Cases that need `rpm` to read a header are skipped, out
#  loud, where rpm is absent, so the suite is meaningful on a plain CI runner and
#  more thorough on a Fedora one.
#
#  PASS = every case prints the exact refusal it should, with a non-zero exit
#         where one is expected, and no case reports an unexpected shell error.
#
#  Run from anywhere: ./tests/test-rime-pkg.sh
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail
# `set +e`, for the same reason as every other suite here: this one COUNTS
# failures instead of aborting, and many assertions run commands that exit
# non-zero on purpose. GitHub Actions invokes a script as `bash -e {0}`, and
# under `-e` the first such command ends the script — silently truncating the
# run rather than reporting anything, which is worse than a failure.
set +e
cd "$(dirname "$0")" || exit 2

ENGINE=../files/system/libexec/rime-pkg
[ -f "$ENGINE" ] || { echo "cannot find $ENGINE"; exit 2; }
# The engine keeps verified rpms under /var/lib/rime/pkg/rpm-cache. No test
# here may write there, even when run as root: the cache tests name their own.
export RIME_PKG_RPM_CACHE=''

WORK=$(mktemp -d /tmp/rime-pkg-test.XXXXXX)
trap 'rm -rf "$WORK"' EXIT

pass=0; fail=0; skip=0

ok()      { printf 'PASS  %-42s\n' "$1"; pass=$((pass+1)); }
bad()     { printf 'FAIL  %-42s %s\n' "$1" "$2"; fail=$((fail+1)); }
skipped() { printf 'SKIP  %-42s %s\n' "$1" "$2"; skip=$((skip+1)); }

# Run the shipped engine as a process. $1 = case name, $2 = expected substring
# anywhere in its output, rest = argv. A refusal must also exit non-zero: a
# message with exit 0 would let `rime update` carry on as if nothing was wrong.
refuses() {
    local name=$1 want=$2; shift 2
    local out rc
    out=$(bash "$ENGINE" "$@" 2>&1 </dev/null); rc=$?
    if [ "$rc" = 0 ]; then
        bad "$name" "exited 0; expected a refusal"
        return
    fi
    if grep -qF -- "$want" <<<"$out"; then ok "$name"
    else bad "$name" "expected $(printf '%q' "$want"), got: $(head -1 <<<"$out")"; fi
}

# Same, but the expected text must NOT appear. Used where the danger is the
# engine taking a different route rather than failing.
not_refuses_with() {
    local name=$1 unwanted=$2; shift 2
    local out
    out=$(bash "$ENGINE" "$@" 2>&1 </dev/null)
    if grep -qF -- "$unwanted" <<<"$out"; then
        bad "$name" "took the wrong route: $(head -1 <<<"$out")"
    else ok "$name"; fi
}

# Source the shipped engine and call one of its functions. Sourcing runs its
# main() with NO arguments on purpose — that prints usage and returns 0, leaving
# every function and constant defined exactly as the image has them.
call() {
    # WORK is forwarded because it is the engine's own scratch directory, set
    # inside main() and therefore unset when a function is called directly.
    WORK="${WORK:-}" bash -c '
        e=$1; f=$2; shift 2; a=("$@"); set --
        source "$e" >/dev/null 2>&1
        set +e
        "$f" "${a[@]}"
    ' _ "$ENGINE" "$@"
}
predicate() {  # prints true/false for a shipped predicate
    bash -c '
        e=$1; f=$2; shift 2; a=("$@"); set --
        source "$e" >/dev/null 2>&1
        set +e
        if "$f" "${a[@]}"; then echo true; else echo false; fi
    ' _ "$ENGINE" "$@"
}
is() {
    local name=$1 want=$2 got=$3
    if [ "$got" = "$want" ]; then ok "$name"
    else bad "$name" "expected $(printf '%q' "$want"), got $(printf '%q' "$got")"; fi
}

# ── fixtures ────────────────────────────────────────────────────────────────
printf 'PK\003\004 this is a zip, not an rpm' > "$WORK/notanrpm.rpm"
mkdir -p "$WORK/adirectory.rpm"
: > "$WORK/empty.rpm"
printf '\355\253\356\333garbage after a valid lead' > "$WORK/badheader.rpm"
printf 'PK\003\004' > "$WORK/a file with spaces.rpm"
printf 'PK\003\004' > "$WORK/unreadable.rpm"; chmod 000 "$WORK/unreadable.rpm"

echo "── argument routing: a file must beat the Flatpak rule ────────────────"
# is_flatpak_id matches org.foo.Bar.rpm. Testing it before the file rule would
# send a file the user pointed at to Flathub.
is "org.foo.Bar.rpm is a file"      true  "$(predicate is_local_rpm_arg org.foo.Bar.rpm)"
is "…and also matches the flatpak rule" true "$(predicate is_flatpak_id org.foo.Bar.rpm)"
refuses "so the engine treats it as a file" "no such file: org.foo.Bar.rpm" \
        install org.foo.Bar.rpm
is "a bare reverse-DNS id is not a file" false "$(predicate is_local_rpm_arg org.gimp.GIMP)"
if [ "$(id -u)" = 0 ]; then
    # Running this as root would reach flatpak_install and could really install
    # something, which a test must never do.
    skipped "org.gimp.GIMP stays a Flatpak" "(would install as root)"
else
    not_refuses_with "org.gimp.GIMP stays a Flatpak" "no such file" \
            install org.gimp.GIMP
    refuses "…and stops at the root gate instead" "this needs root" \
            install org.gimp.GIMP
fi

# A bare package name must not become a file just because something with that
# name happens to sit in the working directory.
is "plain name is not a file"       false "$(predicate is_local_rpm_arg htop)"
is "python3.12 is not a file"       false "$(predicate is_local_rpm_arg python3.12)"
is "python3.12 is not a Flatpak"    false "$(predicate is_flatpak_id python3.12)"
is "a path is always a file"        true  "$(predicate is_local_rpm_arg /media/usb/x)"
is "a relative path is a file"      true  "$(predicate is_local_rpm_arg ./x.rpm)"
is "a requested-list id is neither" false "$(predicate is_local_rpm_arg local:chrome)"
is "…and not a Flatpak either"      false "$(predicate is_flatpak_id local:chrome)"

echo "── file validation: every refusal names the file and the reason ───────"
refuses "missing file"          "no such file: /nonexistent/rime-test.rpm" \
        install /nonexistent/rime-test.rpm
refuses "directory named *.rpm" "not a regular file: ${WORK}/adirectory.rpm" \
        install "${WORK}/adirectory.rpm"
refuses "not an RPM at all"     "is not an RPM package" \
        install "${WORK}/notanrpm.rpm"
refuses "empty file"            "is not an RPM package" \
        install "${WORK}/empty.rpm"
# The path is echoed back verbatim, which is what proves it survived word
# splitting on its way through the engine.
refuses "a path containing spaces" "${WORK}/a file with spaces.rpm is not an RPM package" \
        install "${WORK}/a file with spaces.rpm"

if [ "$(id -u)" = 0 ]; then
    skipped "unreadable file" "(root can read anything)"
else
    refuses "unreadable file" "permission denied" install "${WORK}/unreadable.rpm"
fi

if command -v rpm >/dev/null 2>&1; then
    # Correct lead magic, nothing behind it: the magic check passes and rpm's own
    # header read is what must reject it.
    refuses "RPM magic but no header" "cannot read the RPM header" \
            install "${WORK}/badheader.rpm"
else
    skipped "RPM magic but no header" "(no rpm on this machine)"
fi

echo "── package names out of an untrusted header build root-owned paths ────"
is "ordinary name"          true  "$(predicate valid_pkg_name google-chrome-stable)"
is "name with . + _ and +"  true  "$(predicate valid_pkg_name ok_1.2+x)"
is "traversal"              false "$(predicate valid_pkg_name ../../etc/passwd)"
is "embedded slash"         false "$(predicate valid_pkg_name a/b)"
is "leading dash"           false "$(predicate valid_pkg_name -rf)"
is "empty"                  false "$(predicate valid_pkg_name '')"
is "newline"                false "$(predicate valid_pkg_name 'a
b')"

echo "── cache identifiers must round-trip ──────────────────────────────────"
# The requested list is the only thing that survives a reboot, an OS upgrade and
# an `rime update`. If `local:<NAME>` does not map back to exactly one cached
# file, a rebuild either loses the package or reads the wrong one.
is "local_id"              "local:chrome" "$(call local_id chrome)"
is "local_name inverts it" "chrome"       "$(call local_name local:chrome)"
is "id survives two trips" "local:chrome" "$(call local_id "$(call local_name local:chrome)")"
is "is_local_id on an id"  true           "$(predicate is_local_id local:chrome)"
is "is_local_id on a name" false          "$(predicate is_local_id chrome)"
is "is_local_id on 'local:'" false        "$(predicate is_local_id 'local:')"
is "cache path"  "/var/lib/rime/pkg/local/chrome.rpm"   "$(call local_cache local:chrome)"
is "marker path" "/var/lib/rime/pkg/local/chrome.trust" "$(call local_marker local:chrome)"
# The cache path must be derivable from the bare name too — that is the form
# `rime remove chrome` and the state file carry.
is "cache path from a bare name" "/var/lib/rime/pkg/local/chrome.rpm" \
   "$(call local_cache chrome)"

echo "── remove matches by package name, not by the path used to install ────"
is "name matches its local: entry" true  "$(predicate requested_matches local:chrome chrome)"
is "id matches itself"             true  "$(predicate requested_matches local:chrome local:chrome)"
is "repo entry matches its name"   true  "$(predicate requested_matches htop htop)"
is "no cross-matching"             false "$(predicate requested_matches htop chrome)"
is "a prefix is not a match"       false "$(predicate requested_matches local:chromium chrome)"
is "the path is not the entry"     false "$(predicate requested_matches local:chrome ./chrome.rpm)"

# Round-trip through a file shaped exactly like the requested list, including a
# comment and a blank line, which load_requested has to drop.
{ printf '# rime requested packages\n\n'; printf 'htop\nlocal:chrome\n'; } > "$WORK/requested"
mapfile -t entries < <(grep -vE '^\s*(#|$)' "$WORK/requested")
matched=""
for e in "${entries[@]}"; do
    [ "$(predicate requested_matches "$e" chrome)" = true ] && matched="$e"
done
is "list round-trip finds the entry" "local:chrome" "$matched"

echo "── signature policy: refusal is closed, and it tells the user what to do"
is "no marker means not trusted" false \
   "$(predicate trusted_unsigned chrome "$WORK/notanrpm.rpm")"

unsigned_msg=$(bash -c '
    e=$1; set --
    source "$e" >/dev/null 2>&1
    RPM_SIGSTATUS="foo.rpm: DIGESTS SIGNATURES NOT OK"
    refuse_unsigned "/media/usb/foo.rpm"
' _ "$ENGINE" 2>&1); unsigned_rc=$?
is "refusal exits non-zero" 1 "$unsigned_rc"
for want in 'cannot verify /media/usb/foo.rpm' \
            'DIGESTS SIGNATURES NOT OK' \
            'sudo rime install --allow-unsigned /media/usb/foo.rpm' \
            'rime repo enable-copr'; do
    if grep -qF -- "$want" <<<"$unsigned_msg"; then ok "refusal mentions: $want"
    else bad "refusal mentions: $want" "not in the message"; fi
done

# The opt-in must be off on every run. It is a per-file decision recorded under
# LOCAL_DIR, never a mode the engine remembers.
is "--allow-unsigned defaults to off" 0 \
   "$(bash -c 'e=$1; set --; source "$e" >/dev/null 2>&1; echo "$ALLOW_UNSIGNED"' _ "$ENGINE")"
# …and it must be consumed as a flag, not mistaken for a package to install.
refuses "the flag is not a package" "no such file: /nonexistent/rime-test.rpm" \
        install --allow-unsigned /nonexistent/rime-test.rpm

echo "── the engine advertises the local-file form ──────────────────────────"
help=$(bash "$ENGINE" --help 2>&1)
for want in 'file.rpm' '--allow-unsigned' '/var/lib/rime/pkg/local'; do
    if grep -qF -- "$want" <<<"$help"; then ok "--help mentions: $want"
    else bad "--help mentions: $want" "absent"; fi
done

echo "── state we may not read is not state that is absent ──────────────────"
# `[ -f "$STATE" ]` is false for a missing file, a directory we may not search,
# a symlink cycle and a non-directory parent alike. /var/lib/rime/pkg is 0700
# root:root and `list`, `info`, `status` and `verify` all run unprivileged, so
# every one of them told users with packages installed that they had none — and
# `verify` exited 0 while doing it, which reads as "checked, and fine".
#
# The matrix below is the reason the fix reads the file rather than testing the
# permissions that might have let it: three of these cases have a readable
# parent and still cannot be read.
SK=$WORK/statekind
mkdir -p "$SK"

mkdir -p "$SK/present" && echo '{}' > "$SK/present/state.json"
is "a readable state file is ok" ok "$(call state_kind "$SK/present/state.json")"

mkdir -p "$SK/empty"
is "a missing file under a readable dir is absent" absent "$(call state_kind "$SK/empty/state.json")"

is "a missing parent is absent" absent "$(call state_kind "$SK/nothing/here/state.json")"

# ENOTDIR: the parent is a regular file, so the read fails with a readable path.
echo not-a-dir > "$SK/afile"
is "a non-directory parent is unreadable" unreadable "$(call state_kind "$SK/afile/state.json")"

# ELOOP: the name exists, the read cannot complete.
ln -s "$SK/loop" "$SK/loop" 2>/dev/null
is "a symlink cycle is unreadable" unreadable "$(call state_kind "$SK/loop")"

# A dangling symlink is a damaged pointer, not an empty machine.
ln -s "$SK/nowhere" "$SK/dangling"
is "a dangling symlink is unreadable" unreadable "$(call state_kind "$SK/dangling")"

# EACCES, the case that shipped. Root walks through 0000, so the assertion is
# skipped rather than silently passing where the mode bit proves nothing.
mkdir -p "$SK/sealed" && echo '{}' > "$SK/sealed/state.json"
chmod 000 "$SK/sealed"
if cat "$SK/sealed/state.json" >/dev/null 2>&1; then
    skipped "an unsearchable parent is unreadable" "this user overrides the mode bit"
else
    is "an unsearchable parent is unreadable" unreadable "$(call state_kind "$SK/sealed/state.json")"
fi
chmod 755 "$SK/sealed"

# EACCES on the file itself, with a searchable parent.
mkdir -p "$SK/filesealed" && echo '{}' > "$SK/filesealed/state.json"
chmod 000 "$SK/filesealed/state.json"
if cat "$SK/filesealed/state.json" >/dev/null 2>&1; then
    skipped "an unreadable file is unreadable" "this user overrides the mode bit"
else
    is "an unreadable file is unreadable" unreadable "$(call state_kind "$SK/filesealed/state.json")"
fi
chmod 644 "$SK/filesealed/state.json"

echo "── 32-bit: Steam could not be installed through the documented path ───"
# Four separate defects each made `rime install steam` fail, and none of them
# had a test. Steam is a multilib application: RPM Fusion's package declares
# 32-bit libraries as requires, and the client cannot load its own UI modules
# without them ("Could not load module 'vgui2_s.so'").

# 1. Resolution never asked for the 32-bit closure, so dnf fetched none of it.
DNFARGS=$WORK/dnf-args
mkdir -p "$WORK/stub"
cat > "$WORK/stub/dnf5" <<STUB
#!/bin/sh
printf '%s\n' "\$@" > "$DNFARGS"
exit 1
STUB
chmod +x "$WORK/stub/dnf5"
PATH="$WORK/stub:$PATH" call download_rpms "$WORK/dl" steam >/dev/null 2>&1
if [ "$(uname -m)" = x86_64 ]; then
    if grep -qx -- '--arch=i686' "$DNFARGS" 2>/dev/null; then
        ok "resolution asks for the 32-bit closure"
    else
        bad "resolution asks for the 32-bit closure" "no --arch=i686 in: $(tr '\n' ' ' < "$DNFARGS" 2>/dev/null)"
    fi
    grep -qx -- '--arch=x86_64' "$DNFARGS" 2>/dev/null \
        && ok "and still asks for the host architecture" \
        || bad "and still asks for the host architecture" "missing --arch=x86_64"
else
    skipped "resolution asks for the 32-bit closure" "only meaningful on x86_64"
    skipped "and still asks for the host architecture" "only meaningful on x86_64"
fi

# 2. rpm ships 32-bit libraries at /lib even on merged-usr Fedora
#    (libgcc.i686 carries /lib/libgcc_s.so.1). A sysext merges /usr and /opt
#    only, so anything left at the tree root never reaches the running system
#    and the library is missing at runtime with no error at install time.
LP=$WORK/legacy
mkdir -p "$LP/root/lib" "$LP/root/lib64" "$LP/root/bin" "$LP/root/sbin" "$LP/root/usr/lib"
echo lib32 > "$LP/root/lib/libgcc_s.so.1"
echo lib64 > "$LP/root/lib64/libfoo.so"
echo abin  > "$LP/root/bin/thing"
echo asbin > "$LP/root/sbin/daemon"
echo kept  > "$LP/root/usr/lib/already-there"
# $WORK is the engine's own scratch dir, set inside main(); exported here so the
# function under test can write its refused-paths list.
mkdir -p "$LP/work"
WORK="$LP/work" call split_out_of_image "$LP/root" "$LP/etc" >/dev/null 2>&1
is "a 32-bit library at /lib is folded into /usr/lib" "lib32" "$(cat "$LP/root/usr/lib/libgcc_s.so.1" 2>/dev/null)"
is "/lib64 is folded into /usr/lib64"                "lib64" "$(cat "$LP/root/usr/lib64/libfoo.so" 2>/dev/null)"
is "/bin is folded into /usr/bin"                    "abin"  "$(cat "$LP/root/usr/bin/thing" 2>/dev/null)"
is "/sbin is folded into /usr/bin"                   "asbin" "$(cat "$LP/root/usr/bin/daemon" 2>/dev/null)"
is "folding does not clobber what was already there" "kept"  "$(cat "$LP/root/usr/lib/already-there" 2>/dev/null)"
[ -d "$LP/root/lib" ] && bad "the legacy directory is removed after folding" "/lib survived" \
                      || ok  "the legacy directory is removed after folding"

# 3. rpm ships /etc symlinks pointing back into /usr by relative path
#    (fontconfig's conf.d entries). split_out_of_image has already moved the
#    tree, so the link dangles where it now sits; `install` dereferences and
#    dies on it, taking the whole install down. `cp -a` copies the link itself.
ET=$WORK/etcsym
mkdir -p "$ET/etcroot/fonts/conf.d"
ln -s ../../../usr/share/fontconfig/conf.avail/10-x.conf "$ET/etcroot/fonts/conf.d/10-x.conf"
if [ -L "$ET/etcroot/fonts/conf.d/10-x.conf" ] && [ ! -e "$ET/etcroot/fonts/conf.d/10-x.conf" ]; then
    ok "the fixture reproduces a dangling relative symlink"
else
    bad "the fixture reproduces a dangling relative symlink" "fixture is wrong"
fi
if grep -q 'cp -a -- "${etcroot}/${rel}" "${target}.rimenew"' "$ENGINE"; then
    ok "install_etc copies a symlink rather than dereferencing it"
else
    bad "install_etc copies a symlink rather than dereferencing it" "still uses install(1), which dies on a dangling link"
fi

# 4. The guard asked `rpm -q <name>` with no architecture. On multilib that
#    answers with the x86_64 build, so every i686 library was deleted as
#    "already provided by Rime OS" and the application failed to launch.
if grep -q 'rpm -q --qf .%{EVR}. -- "${name}.${arch}"' "$ENGINE"; then
    ok "the installed-check is architecture-qualified"
else
    bad "the installed-check is architecture-qualified" "rpm -q by bare name answers for the host arch only"
fi
if grep -q 'multilib sibling of a core package' "$ENGINE"; then
    ok "a 32-bit sibling of a protected package is allowed"
else
    bad "a 32-bit sibling of a protected package is allowed" "REFUSE_RE still rejects i686 siblings the image never ships"
fi

# 5. A 32-bit package is not a 32-bit application; it is the libraries one
#    needs. fontconfig.i686 carries /usr/bin/fc-list at the same path as the
#    x86_64 build, so a single --replacefiles pass over both arches let i686
#    win: /usr/bin/fc-list became an ELF 32-bit i386 binary shadowing the
#    image's, fc-list returned zero fonts, and Steam drew no text at all.
#
#    The fix was a second pass with a hand-written --excludepath list, and the
#    list was wrong in BOTH directions on katana on 2026-09-19 — it let i686
#    helpers under /usr/libexec shadow 14 image binaries (§3), and it threw away
#    every *_icd.i686.json so 32-bit Vulkan had no driver at all (§6.5). Two of
#    the assertions that used to live here PINNED that list, which is why the
#    second defect could not be seen from this suite: they demanded
#    `--excludepath /usr/share`, the very flag that broke Steam.
#
#    So the argv no longer decides what is carried — merge_multilib does, file
#    by file, and what it may see is what this block asserts. Which files
#    actually cross is measured against real packages in
#    tests/test-rime-multilib-extract.sh; that needs a container and a
#    repository, and this suite needs neither.
XR=$WORK/extract
mkdir -p "$XR/rpms" "$XR/stub" "$XR/blind"
: > "$XR/rpms/native.rpm"; : > "$XR/rpms/lib32.rpm"; : > "$XR/rpms/any.rpm"
cat > "$XR/stub/rpm" <<STUB
#!/bin/sh
# Answer %{ARCH} by file name so extract_rpms can sort the set, answer -qal
# with a path so the image-ownership index is non-empty, and record the argv of
# every install pass so the assertions can read it back.
case "\$*" in
  *--qf*ARCH*)
     case "\$*" in
       *native.rpm*) echo "$(uname -m)" ;;
       *lib32.rpm*)  echo i686 ;;
       *)            echo noarch ;;
     esac
     exit 0 ;;
  *-qal*)     echo /usr/bin/true; exit 0 ;;
  *--initdb*) exit 0 ;;
esac
echo "\$@" >> "$XR/passes"
exit 0
STUB
# The same stub with the rpmdb struck dumb: -qal answers nothing at all.
sed '/-qal/d' "$XR/stub/rpm" > "$XR/blind/rpm"
chmod +x "$XR/stub/rpm" "$XR/blind/rpm"
rm -f "$XR/passes"
PATH="$XR/stub:$PATH" call extract_rpms "$XR/rpms" "$XR/root" >/dev/null 2>&1

native_pass="$(grep -F 'native.rpm' "$XR/passes" 2>/dev/null | head -1)"
lib32_pass="$(grep -F 'lib32.rpm' "$XR/passes" 2>/dev/null | head -1)"

# Read the flags back out of the recorded argv rather than matching substrings,
# so "no exclusions but /boot" can be stated as the whole set and not as the
# absence of the two anyone happened to think of.
opt_values() {  # opt_values <argv line> <flag> -> sorted, space-separated
    awk -v want="$2" '{for (i=1;i<NF;i++) if ($i==want) print $(i+1)}' <<<"$1" \
        | LC_ALL=C sort -u | tr '\n' ' '
}

if [ -n "$native_pass" ] && [ -n "$lib32_pass" ] && [ "$native_pass" != "$lib32_pass" ]; then
    ok "multilib is extracted in a pass of its own"
else
    bad "multilib is extracted in a pass of its own" "one pass carried both arches"
fi

native_root="$(opt_values "$native_pass" --root)"
lib32_root="$(opt_values "$lib32_pass" --root)"
if [ -n "$lib32_root" ] && [ "$lib32_root" != "$native_root" ]; then
    ok "the 32-bit pass unpacks into a root of its own"
else
    bad "the 32-bit pass unpacks into a root of its own" \
        "both passes used --root ${native_root:-<none>}, so rpm decides what shadows what again"
fi

lib32_ex="$(opt_values "$lib32_pass" --excludepath)"
if [ "$lib32_ex" = "/boot " ]; then
    ok "the 32-bit pass hand-excludes nothing but /boot"
else
    bad "the 32-bit pass hand-excludes nothing but /boot" \
        "it excludes: ${lib32_ex:-<nothing>} — a directory list is what broke Steam twice; the merge decides"
fi

native_ex="$(opt_values "$native_pass" --excludepath)"
case " $native_ex " in
    *" /usr/bin "*) bad "the native pass still installs binaries" "excluded /usr/bin from the native set too" ;;
    *) ok "the native pass still installs binaries" ;;
esac

# Fail CLOSED, and in the opposite direction to image_owns(). An empty answer
# from the rpmdb reads as "the image owns nothing", which would carry every
# 32-bit copy of every image path into the extension — the §3 disaster, for
# every directory at once. It must stop the run, not proceed.
blind_out="$(PATH="$XR/blind:$PATH" call extract_rpms "$XR/rpms" "$XR/root-blind" 2>&1)"
if [[ "$blind_out" == *"refusing to merge the 32-bit set blind"* ]]; then
    ok "an rpmdb that answers nothing stops the merge"
else
    bad "an rpmdb that answers nothing stops the merge" \
        "it carried on: $(printf '%s' "$blind_out" | tr '\n' ' ' | cut -c1-120)"
fi

# 6. `--` IS NOT A UNIVERSAL END-OF-OPTIONS SEPARATOR. dnf5 rejects it on every
#    subcommand, writes the complaint to stderr and prints NOTHING to stdout:
#
#      $ dnf5 repoquery --quiet --queryformat '%{name}\n' -- chromium; echo $?
#      Unknown argument "--" for command "repoquery". …      (stderr)
#      2                                                      (and no stdout)
#
#    Two invocations in this engine carried one and both were silently dead.
#    probe_rpm's meant `rime resolve` returned no repository candidate for ANY
#    package, so it told a user to install the Chromium flatpak while `rime
#    install chromium` installed the Fedora rpm (evidence §11.1). The other was
#    in newer_satisfied_by_image, below.
#
#    Asserted as a CLASS, over the whole engine, because the defect is a
#    property of dnf5 rather than of the two places anyone has noticed. Comment
#    lines are stripped first: the comments explaining this quote the broken
#    invocation verbatim, and a checker that trips over its own explanation is
#    one somebody deletes.
# ── a flatpak-only name must not enter the dnf transaction ──────────────────
#
# Found 2026-09-22 on katana by `rime install obs-studio discord code
# libreoffice blender wine chromium`. `code` has no rpm anywhere; the routing
# kept every non-curated name for dnf, dnf answered `No package "code"
# available`, and the WHOLE transaction died — obs-studio, libreoffice,
# blender, wine and chromium did not install either. One unavailable name took
# five good ones with it.
#
# It is the same disagreement the section below records in the other direction:
# resolve said one thing and install did another. Asserted on the routing
# function both now share, so they cannot drift apart again.
ROUTE_STUB="$WORK/routestub"; mkdir -p "$ROUTE_STUB"
cat > "$ROUTE_STUB/dnf5" <<'STUB'
#!/usr/bin/env bash
# An rpm exists for everything EXCEPT the name the real defect was about.
for a in "$@"; do
    case "$a" in
        code) exit 0 ;;                       # no output = no candidate
        obs-studio|chromium) printf '%s|1-1|fedora|a real package
' "$a"; exit 0 ;;
    esac
done
exit 0
STUB
cat > "$ROUTE_STUB/flatpak" <<'STUB'
#!/usr/bin/env bash
case "$*" in
    *search*code*)     printf 'com.visualstudio.code	Visual Studio Code	flathub
' ;;
    *search*chromium*) printf 'org.chromium.Chromium	Chromium	flathub
' ;;
    *remotes*)         printf 'flathub
' ;;
esac
exit 0
STUB
chmod +x "$ROUTE_STUB/dnf5" "$ROUTE_STUB/flatpak"

got="$(PATH="$ROUTE_STUB:$PATH" call bare_name_route code 2>/dev/null)"
case "$got" in
    "flatpak com.visualstudio.code")
        ok "a name with no RPM anywhere routes to its Flatpak" ;;
    *)  bad "a name with no RPM anywhere routes to its Flatpak"             "got '${got:-<nothing>}' — it would enter the dnf set and fail the whole transaction" ;;
esac

got="$(PATH="$ROUTE_STUB:$PATH" call bare_name_route obs-studio 2>/dev/null)"
[ "$got" = rpm ]     && ok "a name with an RPM stays on the repository route"     || bad "a name with an RPM stays on the repository route" "got '${got:-<nothing>}'"

# The both-ways half: a name Flatpak also carries must STILL take the rpm when
# one exists, or this fix would quietly move every dual-published package off
# the repositories.
got="$(PATH="$ROUTE_STUB:$PATH" call bare_name_route chromium 2>/dev/null)"
[ "$got" = rpm ]     && ok "an RPM wins over a Flatpak when both exist"     || bad "an RPM wins over a Flatpak when both exist" "got '${got:-<nothing>}' — the rpm route was abandoned"

# And a name neither source has stays on the rpm route, so dnf produces the
# error that names it rather than this function inventing one.
got="$(PATH="$ROUTE_STUB:$PATH" call bare_name_route nosuchpkg 2>/dev/null)"
[ "$got" = rpm ]     && ok "a name nothing carries stays on the rpm route, so dnf names it"     || bad "a name nothing carries stays on the rpm route, so dnf names it" "got '${got:-<nothing>}'"

dd_hits=$(grep -vE '^[[:space:]]*#' "$ENGINE" | grep -cE '\bdnf5\b[^|]* -- ' || true)
if [ "${dd_hits:-1}" = 0 ]; then
    ok "no dnf5 invocation passes '--', which dnf5 refuses"
else
    bad "no dnf5 invocation passes '--', which dnf5 refuses" \
        "$dd_hits invocation(s) still do, and each returns nothing for every input"
fi

# 7. newer_satisfied_by_image is the function that decides whether a package the
#    repositories ship NEWER than the image's build is OMITTED (keep the image's
#    copy, install proceeds) or REFUSED (that needs an OS update). It asked
#    libdnf5 with a `--`, so it answered "nothing provides this" for every
#    versioned requirement it was ever asked about, returned 1 every time, and
#    guard_rpms refused packages it was written to omit.
#
#    Driven directly here with both tools stubbed, because the container suite
#    that runs guard_rpms against a real repository cannot construct a
#    newer-than-installed set on demand. BOTH directions are asserted, so the
#    fix cannot be "always return 0", and the stub dnf5 refuses `--` exactly as
#    the real one does, so the separator coming back fails this case too.
NS=$WORK/newer
mkdir -p "$NS/rpms" "$NS/yes" "$NS/no"
: > "$NS/rpms/other.rpm"
cat > "$NS/yes/rpm" <<'STUB'
#!/bin/sh
case "$*" in
  *--requires*) echo "libfoo >= 2.0"; exit 0 ;;
esac
exit 0
STUB
cat > "$NS/yes/dnf5" <<'STUB'
#!/bin/sh
for a in "$@"; do
    if [ "$a" = "--" ]; then
        echo "Unknown argument \"--\" for command \"$1\"." >&2
        exit 2
    fi
done
echo libfoo
exit 0
STUB
cp "$NS/yes/rpm" "$NS/no/rpm"
sed 's/^echo libfoo$/exit 1/' "$NS/yes/dnf5" > "$NS/no/dnf5"
chmod +x "$NS/yes/rpm" "$NS/yes/dnf5" "$NS/no/rpm" "$NS/no/dnf5"

is "a newer build the image already satisfies is omitted" true \
   "$(PATH="$NS/yes:$PATH" predicate newer_satisfied_by_image "$NS/rpms" libfoo)"
is "a newer build nothing satisfies is not" false \
   "$(PATH="$NS/no:$PATH" predicate newer_satisfied_by_image "$NS/rpms" libfoo)"

# 8. Dependencies resolve to builds that fit the IMAGE, not to the newest build.
#    On Fedora 45 (2026-10-07) blender's chain reached git, the newest git
#    required git-core = 2.56.0-1, the image shipped 2.55.0-2, and guard_rpms
#    refused the whole rebuild after the OS upgrade: Steam and every other user
#    package stayed unmerged, although git-2.55.0-2 was in the repositories.
#    download_rpms now excludes every build that would replace an image package
#    (and its 32-bit twin) and falls back to the newest builds only when nothing
#    fits, so the guard can still name what needs an OS update.
#
#    The stub plays dnf5: `repoquery --upgrades` answers from $PIN_UPGRADES, and
#    `download` writes the set the real solver chose in that measured case —
#    the image's git when git-core's upgrade is excluded, the newer pair when it
#    is not. PIN_MODE=fail makes the pinned pass find nothing.
PN=$WORK/pin
mkdir -p "$PN/bin"
cat > "$PN/bin/dnf5" <<'STUB'
#!/bin/sh
printf '%s\n' "$*" >> "$PIN_LOG"
case " $* " in
  *" repoquery "*)
    # Only the query the pin is built from gets the fixture: anything else is
    # not what image_pin_excludes is supposed to ask.
    case " $* " in *" --upgrades "*) ;; *) echo "stub: repoquery without --upgrades" >&2; exit 2 ;; esac
    [ "${PIN_RQ:-}" = fail ] && { echo "Failed to download metadata" >&2; exit 1; }
    [ -n "${PIN_UPGRADES:-}" ] && printf '%s\n' $PIN_UPGRADES; exit 0 ;;
  *" download --resolve "*" blender ") ;;
  *) echo "stub: not a resolving download of the requested spec: $*" >&2; exit 3 ;;
esac
dest=; pinned=0; prev=
for a in "$@"; do
    case "$prev" in --destdir) dest=$a ;; esac
    case "$a" in --exclude=*git-core-2.56.0-1.fc45.x86_64*) pinned=1 ;; esac
    prev=$a
done
[ -d "$dest" ] || { echo "stub: no --destdir" >&2; exit 3; }
if [ "$pinned" = 1 ]; then
    [ "${PIN_MODE:-}" = fail ] && { echo "Problem: conflicting requests" >&2; exit 1; }
    : > "$dest/git-2.55.0-2.fc45.x86_64.rpm"
else
    : > "$dest/git-2.56.0-1.fc45.x86_64.rpm"
    : > "$dest/git-core-2.56.0-1.fc45.x86_64.rpm"
fi
exit 0
STUB
cat > "$PN/bin/uname" <<'STUB'
#!/bin/sh
[ "$1" = -m ] && { echo x86_64; exit 0; }
exec /usr/bin/uname "$@"
STUB
chmod +x "$PN/bin/dnf5" "$PN/bin/uname"
export PIN_LOG="$PN/argv"

: > "$PIN_LOG"
got=$(PATH="$PN/bin:$PATH" PIN_UPGRADES='git-core-2.56.0-1.fc45.x86_64 xorg-x11-drv-nvidia-libs-3:615.71.09-3.fc45.x86_64 tzdata-2026e-1.fc45.noarch' \
      call image_pin_excludes | tr ',' '\n' | LC_ALL=C sort | paste -sd, -)
is "the pin excludes every upgrade and its 32-bit twin" \
   "git-core-2.56.0-1.fc45.i686,git-core-2.56.0-1.fc45.x86_64,tzdata-2026e-1.fc45.noarch,xorg-x11-drv-nvidia-libs-3:615.71.09-3.fc45.i686,xorg-x11-drv-nvidia-libs-3:615.71.09-3.fc45.x86_64" \
   "$got"

mkdir -p "$PN/a"; : > "$PIN_LOG"
out=$(PATH="$PN/bin:$PATH" PIN_UPGRADES='git-core-2.56.0-1.fc45.x86_64' call download_rpms "$PN/a" blender 2>&1); rc=$?
is "a dependency resolves to the image's build" "0 git-2.55.0-2.fc45.x86_64.rpm" \
   "$rc $(ls "$PN/a" | paste -sd' ' -)"

mkdir -p "$PN/b"; : > "$PIN_LOG"
out=$(PATH="$PN/bin:$PATH" PIN_UPGRADES='git-core-2.56.0-1.fc45.x86_64' PIN_MODE=fail call download_rpms "$PN/b" blender 2>&1); rc=$?
is "nothing fits: the newest builds go to the guard" "0 git-2.56.0-1.fc45.x86_64.rpm git-core-2.56.0-1.fc45.x86_64.rpm" \
   "$rc $(ls "$PN/b" | paste -sd' ' -)"
if grep -qF "resolving against the newest builds to find what needs an OS update" <<<"$out"; then
    ok "…and says why it fell back"
else bad "…and says why it fell back" "got: $(tail -1 <<<"$out")"; fi

mkdir -p "$PN/c"; : > "$PIN_LOG"
out=$(PATH="$PN/bin:$PATH" PIN_UPGRADES='' call download_rpms "$PN/c" blender 2>&1); rc=$?
is "no upgrades: one plain pass, no exclude" "0 1 0 git-2.56.0-1.fc45.x86_64.rpm git-core-2.56.0-1.fc45.x86_64.rpm" \
   "$rc $(grep -c ' download ' "$PIN_LOG") $(grep -c -- '--exclude' "$PIN_LOG") $(ls "$PN/c" | paste -sd' ' -)"

# A failed query (no metadata, a mirror down) must not end the install under
# the engine's `set -e`: it resolves without the pin, as Rime did before it.
# Called with the engine's own shell options, not through `call`, which turns
# errexit off — and errexit is the whole failure being guarded against.
mkdir -p "$PN/d"; : > "$PIN_LOG"
out=$(PATH="$PN/bin:$PATH" PIN_UPGRADES='git-core-2.56.0-1.fc45.x86_64' PIN_RQ=fail bash -c '
        e=$1; shift; a=("$@"); set --
        source "$e" >/dev/null 2>&1
        set -euo pipefail
        download_rpms "${a[@]}"
      ' _ "$ENGINE" "$PN/d" blender 2>&1); rc=$?
is "a failed query falls back to one plain pass" "0 1 0 git-2.56.0-1.fc45.x86_64.rpm git-core-2.56.0-1.fc45.x86_64.rpm" \
   "$rc $(grep -c ' download ' "$PIN_LOG") $(grep -c -- '--exclude' "$PIN_LOG") $(ls "$PN/d" | paste -sd' ' -)"
if grep -qF "resolving without pinning to the image" <<<"$out"; then
    ok "…and says so"
else bad "…and says so" "got: $(tail -1 <<<"$out")"; fi

# 8b. A rebuild downloads only what changed. Every build used to download into
#    a fresh temp directory that was then deleted, and keepcache does nothing
#    for `dnf5 download`, so an image update or a `rime update` with nothing
#    new fetched the user's whole package set again. download_rpms now asks
#    dnf5 for the set with --url, copies what the cache holds under each exact
#    name into the build, and lets dnf5 fetch the rest; rpm_cache_keep then
#    makes the cache hold exactly the set the guard verified.
#
#    The stub plays dnf5: --url prints $CS_SET as mirror URLs, a download
#    writes each file of $CS_SET (plus $CS_SURPRISE) unless --destdir already
#    holds it with the right content (what the real dnf5 calls "Already
#    downloaded"), and logs a WROTE line per file it had to fetch.
CS=$WORK/cache-stub
mkdir -p "$CS/bin"
cat > "$CS/bin/dnf5" <<'STUB'
#!/bin/sh
printf '%s\n' "$*" >> "$CS_LOG"
case " $* " in *" repoquery "*) [ -z "${CS_PIN:-}" ] || echo "$CS_PIN"; exit 0 ;; esac
url=0; dest=; prev=
for a in "$@"; do
    case "$prev" in --destdir) dest=$a ;; esac
    [ "$a" = --url ] && url=1
    prev=$a
done
if [ "$url" = 1 ]; then
    for n in $CS_SET; do echo "https://mirror.example/fedora/Packages/$n"; done
    exit 0
fi
[ -d "$dest" ] || { echo "stub: no --destdir" >&2; exit 3; }
# CS_SURPRISE_ONCE: a file only the FIRST download writes, as if a mirror moved
# between the listing and that download once and then held still.
once=""
if [ -n "${CS_SURPRISE_ONCE:-}" ] && [ ! -e "$CS_LOG.once" ]; then once=$CS_SURPRISE_ONCE; : > "$CS_LOG.once"; fi
for n in $CS_SET ${CS_SURPRISE:-} $once; do
    if [ -f "$dest/$n" ] && [ "$(cat "$dest/$n")" = "content-of-$n" ]; then
        echo " $n >>> Already downloaded" >&2; continue
    fi
    printf 'content-of-%s' "$n" > "$dest/$n"
    echo "WROTE $n" >> "$CS_LOG"
done
STUB
chmod +x "$CS/bin/dnf5"
export CS_LOG="$CS/log"
# $1 = shell run after sourcing the engine, with the cache at $CS/cache.
# The disk is played by CS_SPACE ("<size> <available>" in bytes, as
# rpm_cache_fs_space prints it): roomy unless a case says otherwise, so no
# case depends on how full the machine running the suite happens to be.
cachecall() {
    PATH="$CS/bin:$PATH" RIME_PKG_RPM_CACHE="$CS/cache" bash -c '
        e=$1; c=$2; set --
        source "$e" >/dev/null 2>&1
        set +e
        rpm_cache_fs_space() { printf "%s\n" "${CS_SPACE-1000000000000 500000000000}"; }
        eval "$c"
    ' _ "$ENGINE" "$1" 2>&1
}
wrote() { grep -c '^WROTE ' "$CS_LOG"; }
lsd()   { ls -A "$1" 2>/dev/null | paste -sd' ' -; }

: > "$CS_LOG"; rm -rf "$CS/cache"; mkdir -p "$CS/d1"
out=$(CS_SET='foo-1.0-1.x86_64.rpm libbar-2.0-1.x86_64.rpm' \
      cachecall "download_rpms '$CS/d1' foo && rpm_cache_keep '$CS/d1'"); rc=$?
is "cache: a first build fetches the set and keeps it" \
   "0 2 foo-1.0-1.x86_64.rpm libbar-2.0-1.x86_64.rpm|foo-1.0-1.x86_64.rpm libbar-2.0-1.x86_64.rpm" \
   "$rc $(wrote) $(lsd "$CS/d1")|$(lsd "$CS/cache")"
is "…in a private directory" 700 "$(stat -c %a "$CS/cache")"

: > "$CS_LOG"; mkdir -p "$CS/d2"
out=$(CS_SET='foo-1.0-1.x86_64.rpm libbar-2.0-1.x86_64.rpm' \
      cachecall "download_rpms '$CS/d2' foo && stat -c %i '$CS/d2/foo-1.0-1.x86_64.rpm' '$CS/cache/foo-1.0-1.x86_64.rpm' > '$CS/ino' && rpm_cache_keep '$CS/d2'"); rc=$?
is "cache: an unchanged set downloads nothing" \
   "0 0 foo-1.0-1.x86_64.rpm libbar-2.0-1.x86_64.rpm" "$rc $(wrote) $(lsd "$CS/d2")"
if grep -qF "reusing 2 of 2 package(s) from the last build" <<<"$out"; then ok "…and says so"
else bad "…and says so" "got: $(tail -1 <<<"$out")"; fi
# The build gets a COPY: dnf5 rewrites a stale file in place, and a hard link
# would carry that write into the cache.
if [ "$(sort -u "$CS/ino" | wc -l)" = 2 ]; then
    ok "…and the build's copy is not the cache's inode"
else bad "…and the build's copy is not the cache's inode" "inodes: $(paste -sd' ' "$CS/ino" 2>/dev/null)"; fi

: > "$CS_LOG"; mkdir -p "$CS/d3"
out=$(CS_SET='foo-1.1-1.x86_64.rpm libbar-2.0-1.x86_64.rpm' \
      cachecall "download_rpms '$CS/d3' foo && rpm_cache_keep '$CS/d3'"); rc=$?
is "cache: an update fetches only the package that changed" \
   "0 1 foo-1.1-1.x86_64.rpm" "$rc $(wrote) $(grep '^WROTE' "$CS_LOG" | cut -d' ' -f2)"
is "…and the cache drops the build it replaced" \
   "foo-1.1-1.x86_64.rpm libbar-2.0-1.x86_64.rpm" "$(lsd "$CS/cache")"

# A stale copy (the real dnf5 checks the repository checksum) is fetched again
# and the cache ends up holding the right bytes.
printf 'tampered' > "$CS/cache/libbar-2.0-1.x86_64.rpm"
: > "$CS_LOG"; mkdir -p "$CS/d4"
out=$(CS_SET='foo-1.1-1.x86_64.rpm libbar-2.0-1.x86_64.rpm' \
      cachecall "download_rpms '$CS/d4' foo && rpm_cache_keep '$CS/d4'"); rc=$?
is "cache: a stale copy is fetched again and the cache healed" \
   "0 1 content-of-libbar-2.0-1.x86_64.rpm" "$rc $(wrote) $(cat "$CS/cache/libbar-2.0-1.x86_64.rpm")"

# A file dnf5 wrote that its own listing did not name means the repositories
# moved between the two passes: never built from a set nobody resolved. The
# set is listed and downloaded again from scratch, three times in all, and a
# set that keeps changing is refused with nothing of it left in the build.
: > "$CS_LOG"; mkdir -p "$CS/d5"
out=$(CS_SET='foo-1.1-1.x86_64.rpm' CS_SURPRISE='evil-1-1.x86_64.rpm' \
      cachecall "download_rpms '$CS/d5' foo"); rc=$?
if [ "$rc" != 0 ] && grep -qF "the repositories changed during the download 3 times in a row (evil-1-1.x86_64.rpm was not in the resolved set)" <<<"$out" \
   && [ "$(grep -c ' download ' "$CS_LOG")" = 6 ] && [ -z "$(lsd "$CS/d5")" ]; then
    ok "cache: a file outside the resolved set is refused after three tries, the build left empty"
else bad "cache: a file outside the resolved set is refused after three tries, the build left empty" \
         "rc=$rc downloads=$(grep -c ' download ' "$CS_LOG") left: $(lsd "$CS/d5") $(tail -2 <<<"$out" | tr '\n' ' ')"; fi
# Moved once, then still: the second try lists and downloads the set that
# holds, and the stray file of the first try is gone.
: > "$CS_LOG"; rm -f "$CS_LOG.once"; rm -rf "$CS/d5b"; mkdir -p "$CS/d5b"
out=$(CS_SET='foo-1.1-1.x86_64.rpm' CS_SURPRISE_ONCE='evil-1-1.x86_64.rpm' \
      cachecall "download_rpms '$CS/d5b' foo && echo \"FETCHED \${RPM_FETCHED[*]}\""); rc=$?
if [ "$rc" = 0 ] && [ "$(lsd "$CS/d5b")" = foo-1.1-1.x86_64.rpm ] \
   && grep -qx 'FETCHED foo-1.1-1.x86_64.rpm' <<<"$out" && [ "$(grep -c ' download ' "$CS_LOG")" = 4 ] \
   && grep -qF "the repositories changed during the download (evil-1-1.x86_64.rpm was not in the resolved set); resolving again" <<<"$out"; then
    ok "cache: a set that moved once is resolved again and built from the set that holds"
else bad "cache: a set that moved once is resolved again and built from the set that holds" \
         "rc=$rc downloads=$(grep -c ' download ' "$CS_LOG") got: $(lsd "$CS/d5b") $(tail -2 <<<"$out" | tr '\n' ' ')"; fi
# The download reads the metadata the listing read: no refresh in between.
if grep ' download ' "$CS_LOG" | grep -v -- '--url' | grep -qv -- '--setopt=cacheonly=metadata'; then
    bad "cache: the download never refreshes the metadata the listing read" "$(grep ' download ' "$CS_LOG" | grep -v -- '--url' | head -1)"
else ok "cache: the download never refreshes the metadata the listing read"; fi

# The same refusal when the image pin is in play. download_rpms used to read
# ANY failure of the pinned pass as "no build of that set fits the image" and
# resolve again without the pin; a mirror that moved, or a file name Rime will
# not use, then ended in an unpinned set (newer builds of image packages) that
# the guard refused as needing an OS update. Now it stops there: every listing
# and download is pinned, and there is no unpinned retry.
# Fields: label | resolved set | surprise file | dnf5 download runs (listing +
# fetch, three times for a set that keeps changing; a refused name stops after
# the listing) | the refusal.
for bad_case in "surprise|foo-1.1-1.x86_64.rpm|evil-1-1.x86_64.rpm|6|the repositories changed during the download 3 times in a row (evil-1-1.x86_64.rpm" \
                "file name|foo-1.1-1.x86_64.rpm .evil.rpm||1|dnf5 resolved a file name Rime will not use: '.evil.rpm'"; do
    IFS='|' read -r label set surprise runs want <<<"$bad_case"
    : > "$CS_LOG"; rm -rf "$CS/dp"; mkdir -p "$CS/dp"
    out=$(CS_PIN='git-core-2.56.0-1.fc45.x86_64' CS_SET="$set" CS_SURPRISE="$surprise" \
          cachecall "download_rpms '$CS/dp' foo"); rc=$?
    dls=$(grep -c ' download ' "$CS_LOG"); pinned=$(grep ' download ' "$CS_LOG" | grep -c -- '--exclude=')
    if [ "$rc" != 0 ] && grep -qF "error: $want" <<<"$out" \
       && [ "$dls" = "$runs" ] && [ "$pinned" = "$runs" ] && ! grep -qF "no build of that set fits" <<<"$out"; then
        ok "pinned: a refused set ($label) stops, no unpinned retry"
    else bad "pinned: a refused set ($label) stops, no unpinned retry" \
             "rc=$rc downloads=$dls pinned=$pinned $(tail -2 <<<"$out" | tr '\n' ' ')"; fi
done

# rpm_cache_keep alone: only what the GUARD kept (still in the build), only
# names dnf5 resolved (never a staged local file), nothing else survives.
rm -rf "$CS/cache" "$CS/k"; mkdir -p "$CS/cache/junkdir" "$CS/k"
for n in a-1-1.noarch.rpm b-1-1.noarch.rpm c-1-1.noarch.rpm; do printf old > "$CS/cache/$n"; done
printf x > "$CS/cache/.a-1-1.noarch.rpm.new"
printf new > "$CS/k/a-1-1.noarch.rpm"          # verified, resolved
printf loc > "$CS/k/mylocal.rpm"               # a staged local file
# c was resolved but the guard deleted it from the build (the image ships it
# now): its old cached copy goes too.
out=$(cachecall "RPM_FETCHED=(a-1-1.noarch.rpm c-1-1.noarch.rpm); rpm_cache_keep '$CS/k'; echo rc=\$?")
is "prune: the cache becomes the verified, resolved set" "rc=0|a-1-1.noarch.rpm|new" \
   "$(tail -1 <<<"$out")|$(lsd "$CS/cache")|$(cat "$CS/cache/a-1-1.noarch.rpm")"
out=$(cachecall "RPM_FETCHED=(); rpm_cache_keep '$CS/k'; echo rc=\$?")
is "prune: a build with nothing from the repositories empties it" "rc=0|" "$(tail -1 <<<"$out")|$(lsd "$CS/cache")"

is "a resolved file name is a plain .rpm name" true  "$(predicate rpm_file_name_ok foo-1.0-1.fc45.x86_64.rpm)"
is "…not a hidden one"                          false "$(predicate rpm_file_name_ok .foo.rpm)"
is "…not a path"                                false "$(predicate rpm_file_name_ok ../foo.rpm)"
is "…not something else"                        false "$(predicate rpm_file_name_ok foo.sh)"

# The cache must never be what stops an OS update. `rime update` runs bootc
# BEFORE the package rebuild, with the last build's cache on disk, and bootc
# refuses an update that does not fit. So the cache is kept only while the
# filesystem keeps RPM_CACHE_HEADROOM (6 GiB) plus ostree's 3% free with it on.
# A 100 GB filesystem therefore needs 9.44 GB available.
rm -rf "$CS/cache" "$CS/k"; mkdir -p "$CS/k"
printf new > "$CS/k/a-1-1.noarch.rpm"
out=$(CS_SPACE='100000000000 9000000000' \
      cachecall "install -d -m0700 '$CS/cache'; RPM_FETCHED=(a-1-1.noarch.rpm); rpm_cache_keep '$CS/k'; echo rc=\$?")
if [ "$(tail -1 <<<"$out")" = rc=0 ] && [ ! -e "$CS/cache" ] \
   && grep -qF "not keeping the package cache: 9.0 GB free, and 9.4 GB stays free for OS updates" <<<"$out"; then
    ok "space: a disk short of OS-update room keeps no cache"
else bad "space: a disk short of OS-update room keeps no cache" "cache: $(lsd "$CS/cache") $(tail -2 <<<"$out" | tr '\n' ' ')"; fi
out=$(CS_SPACE='100000000000 9500000000' \
      cachecall "install -d -m0700 '$CS/cache'; RPM_FETCHED=(a-1-1.noarch.rpm); rpm_cache_keep '$CS/k'; echo rc=\$?")
is "space: …and one with room keeps it" "rc=0|a-1-1.noarch.rpm" "$(tail -1 <<<"$out")|$(lsd "$CS/cache")"
# An earlier build's cache on a disk that has filled up since: the next build
# drops it before downloading, and downloads the old way (no listing).
: > "$CS_LOG"; rm -rf "$CS/d7"; mkdir -p "$CS/d7"
out=$(CS_SPACE='100000000000 9000000000' CS_SET='foo-1.1-1.x86_64.rpm' \
      cachecall "download_rpms '$CS/d7' foo"); rc=$?
if [ "$rc" = 0 ] && [ ! -e "$CS/cache" ] && [ "$(grep -c -- '--url' "$CS_LOG")" = 0 ] \
   && grep -qF "dropping the package cache $CS/cache: 9.0 GB free" <<<"$out"; then
    ok "space: a build on a full disk drops the old cache first"
else bad "space: a build on a full disk drops the old cache first" "rc=$rc cache: $(lsd "$CS/cache") $(tail -2 <<<"$out" | tr '\n' ' ')"; fi
# Free space that cannot be measured is no room.
out=$(CS_SPACE='' cachecall "rpm_cache_room; echo rc=\$? \"\$RPM_CACHE_SHORT\"")
is "space: unmeasurable is no room" "rc=1 the free space on its filesystem could not be measured" "$(tail -1 <<<"$out")"
# The real measurement: two byte counts, also for a cache not created yet.
out=$(bash -c 'e=$1; w=$2; set --; source "$e" >/dev/null 2>&1; set +e; rpm_cache_fs_space "$w/not/yet/there"' _ "$ENGINE" "$WORK")
if [[ "$out" =~ ^[0-9]+\ [0-9]+$ ]]; then ok "space: rpm_cache_fs_space prints size and free bytes ($out)"
else bad "space: rpm_cache_fs_space prints size and free bytes" "got '$out'"; fi

# An empty RIME_PKG_RPM_CACHE is the old engine exactly: no --url pass.
: > "$CS_LOG"; mkdir -p "$CS/d6"
out=$(PATH="$CS/bin:$PATH" RIME_PKG_RPM_CACHE='' CS_SET='foo-1.1-1.x86_64.rpm' \
      call download_rpms "$CS/d6" foo 2>&1); rc=$?
is "no cache: one download, no listing" "0 1 0" \
   "$rc $(grep -c ' download ' "$CS_LOG") $(grep -c -- '--url' "$CS_LOG")"

# 8c. The cache as rebuild_extension really drives it. Every case above calls
#    download_rpms and rpm_cache_keep directly, so deleting the ONE call in
#    rebuild_extension, or moving it in front of guard_rpms, left the suite
#    green while no real install, update or rime-sysext-rebuild ever filled or
#    pruned a cache. Here the real rebuild_extension runs in a user+mount
#    namespace with a temp directory over /var/lib (PKG_ROOT is a readonly
#    constant), with the engine's DEFAULT cache path, the stub dnf5 above, and
#    a guard that can drop a file the way guard_rpms omits one. The build
#    stops at the up-to-date check (stubbed "yes"): nothing is extracted or
#    merged, and systemd-sysext is a stub that only answers.
if unshare -Urm true 2>/dev/null; then
    RB=$WORK/rebuild; RV=$RB/varlib; mkdir -p "$RB/bin" "$RV/rime/pkg"
    ln -sf "$CS/bin/dnf5" "$RB/bin/dnf5"
    printf '#!/bin/sh\nexit 0\n' > "$RB/bin/systemd-sysext"; chmod +x "$RB/bin/systemd-sysext"
    RCACHE=$RV/rime/pkg/rpm-cache
    # $1 = shell run in the namespace after sourcing the engine.
    rbx() {
        PATH="$RB/bin:$PATH" unshare -Urm bash -c '
            mount --bind "$1" /var/lib || { echo "MOUNT FAILED"; exit 97; }
            e=$2; c=$3; set --
            unset RIME_PKG_RPM_CACHE
            source "$e" >/dev/null 2>&1
            set +e
            rpm_cache_fs_space() { printf "%s\n" "${CS_SPACE-1000000000000 500000000000}"; }
            guard_rpms() { [ -z "${GUARD_DROP:-}" ] || rm -f -- "$1/$GUARD_DROP"; }
            warn_twin_mismatch() { :; }
            resolved_set() { ls "$1"; }
            ext_up_to_date() { return 0; }
            write_state() { :; }; save_requested() { :; }; gc_local_cache() { :; }
            remove_payloads_in() { :; }; install_etc() { :; }; install_var_dirs() { :; }; post_merge() { :; }
            eval "$c"
        ' _ "$RV" "$ENGINE" "$1" 2>&1
    }
    : > "$CS_LOG"
    out=$(CS_SET='foo-1.0-1.x86_64.rpm libbar-2.0-1.x86_64.rpm' rbx "rebuild_extension rimecachefoo"); rc=$?
    is "rebuild: a build fills the default cache with its set" \
       "0 2 foo-1.0-1.x86_64.rpm libbar-2.0-1.x86_64.rpm" "$rc $(wrote) $(lsd "$RCACHE")"
    is "…and leaves no build directory" "" "$(find "$RV/rime/pkg" -maxdepth 1 -name 'work.*' | paste -sd' ' -)"
    : > "$CS_LOG"
    out=$(CS_SET='foo-1.0-1.x86_64.rpm libbar-2.0-1.x86_64.rpm' rbx "rebuild_extension rimecachefoo"); rc=$?
    if [ "$rc" = 0 ] && [ "$(wrote)" = 0 ] && grep -qF "already up to date" <<<"$out"; then
        ok "rebuild: a second rebuild downloads nothing"
    else bad "rebuild: a second rebuild downloads nothing" "rc=$rc wrote=$(wrote) $(tail -2 <<<"$out" | tr '\n' ' ')"; fi
    # The guard drops libbar (as guard_rpms drops what it omits): it was in the
    # cache and seeded into this build, and must not stay cached. A keep made
    # BEFORE the guard would still see it in the build and keep it.
    : > "$CS_LOG"
    out=$(CS_SET='foo-1.0-1.x86_64.rpm libbar-2.0-1.x86_64.rpm' GUARD_DROP=libbar-2.0-1.x86_64.rpm \
          rbx "rebuild_extension rimecachefoo"); rc=$?
    is "rebuild: what the guard drops is not cached" "0 foo-1.0-1.x86_64.rpm" "$rc $(lsd "$RCACHE")"
    # Removing every package removes the extension and the cache with it.
    out=$(rbx "rebuild_extension"); rc=$?
    if [ "$rc" = 0 ] && [ ! -e "$RCACHE" ] && grep -qF "no packages requested" <<<"$out"; then
        ok "rebuild: removing every package removes the cache"
    else bad "rebuild: removing every package removes the cache" "rc=$rc cache: $(lsd "$RCACHE") $(tail -2 <<<"$out" | tr '\n' ' ')"; fi
elif [ -n "${GITHUB_ACTIONS:-}" ]; then
    # CI clears the AppArmor knob before this suite; a namespace refused there
    # means these cases silently stopped running, which is not a pass.
    bad "rebuild: the cache wiring cases run" "unshare -Urm is refused on this runner"
else
    skipped "rebuild: the cache wiring cases" "unshare -Urm is not available here"
fi

# 9. The launcher's doorbell. systemd-sysext mounts a new /usr over the old
#    one, so a running Shell's watch on /usr/share/applications never fires and
#    an app merged mid-session stayed out of the launcher (Steam on katana,
#    2026-10-07). post_merge rings /usr/local/share/applications instead (it
#    lives on /var): one file created and removed, which makes Quickshell
#    rescan every applications directory by path.
DB=$WORK/doorbell
out=$(call ring_launcher "$DB/applications" 2>&1); rc=$?
is "the doorbell creates its directory when missing" "0 yes" \
   "$rc $([ -d "$DB/applications" ] && echo yes || echo no)"
before=$(stat -c %.9Y "$DB/applications")
sleep 0.05
call ring_launcher "$DB/applications" >/dev/null 2>&1
after=$(stat -c %.9Y "$DB/applications")
if [ "$before" != "$after" ] && [ -z "$(ls -A "$DB/applications")" ]; then
    ok "ringing changes the directory and leaves nothing in it"
else bad "ringing changes the directory and leaves nothing in it" "mtime $before -> $after, left: $(ls -A "$DB/applications" | paste -sd' ' -)"; fi
# Never fatal: an install must not fail because a launcher could not be told.
out=$(call ring_launcher /proc/rime-no-such-dir/applications 2>&1); rc=$?
is "an unusable doorbell is not an error" 0 "$rc"

# …and every merge rings it. post_merge's system commands are stubbed (a real
# daemon-reload from a test could raise a polkit prompt on a desktop), and the
# shipped ring_launcher is swapped for a recorder after the engine is sourced.
PM=$WORK/post-merge-stubs; mkdir -p "$PM"
for c in ldconfig systemd-sysusers systemd-tmpfiles systemctl udevadm; do
    printf '#!/bin/sh\nexit 0\n' > "$PM/$c"; chmod +x "$PM/$c"
done
got=$(PATH="$PM:$PATH" bash -c '
        e=$1; set --
        source "$e" >/dev/null 2>&1
        set +e
        ring_launcher() { echo RANG; }
        post_merge
      ' _ "$ENGINE" 2>/dev/null)
is "every merge rings the launcher's doorbell" RANG "$got"

echo
echo "── apps that left the image: vendor routes, per-user tools, Flathub ───"
# ChatGPT, Claude Desktop, Claude Code and Zed shipped in the image until
# 2026-10-04 and install on demand since. Each name has exactly one route, and
# these hold the routing table, the per-user tool, and the verification that
# makes a vendor download "verified" rather than "accepted".
is "chatgpt is a vendor rpm"         rpm   "$(call vendor_app chatgpt)"
is "claude-desktop is a vendor deb"  deb   "$(call vendor_app claude-desktop)"
is "htop is not a vendor app"        false "$(predicate vendor_app htop)"
is "claude-code is a per-user tool"  true  "$(predicate user_tool claude-code)"
is "a bare 'claude' is neither"      false "$(predicate user_tool claude)"
is "zed is routed to Flathub"        flatpak "$(call curated_source zed | cut -d'|' -f1)"
is "zen is routed to Flathub"        flatpak "$(call curated_source zen | cut -d'|' -f1)"
# The repository locations are seams for this suite; the fingerprints must not
# be, or a seam could install anything as verified.
is "the ChatGPT fingerprint is not a seam" 3BFA0E4AE8B8CC16A2D9BA684A3B4A566C4660E4 \
   "$(bash -c 'e=$1; set --; export CHATGPT_KEY_FPR=0000 RIME_PKG_CHATGPT_KEY_FPR=0000; source "$e" >/dev/null 2>&1; echo "$CHATGPT_KEY_FPR"' _ "$ENGINE")"
is "the Claude fingerprint is not a seam"  31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE \
   "$(bash -c 'e=$1; set --; export CLAUDE_KEY_FPR=0000 RIME_PKG_CLAUDE_KEY_FPR=0000; source "$e" >/dev/null 2>&1; echo "$CLAUDE_KEY_FPR"' _ "$ENGINE")"

# Claude Code: npm as the user it is for, no root. npm is stubbed and records
# what it was asked; a real npm would reach the network.
VS="$WORK/vendor-stubs"; mkdir -p "$VS/bin" "$VS/root"
cat > "$VS/bin/npm" <<STUB
#!/bin/sh
printf '%s\n' "\$*" >> "$VS/npm.argv"
exit 0
STUB
chmod +x "$VS/bin/npm"
if [ "$(id -u)" != 0 ]; then
    : > "$VS/npm.argv"
    out=$(PATH="$VS/bin:$PATH" bash "$ENGINE" install claude-code 2>&1 </dev/null); rc=$?
    is "claude-code installs without root" 0 "$rc"
    is "…as npm install -g @anthropic-ai/claude-code" "install -g @anthropic-ai/claude-code" "$(tail -1 "$VS/npm.argv")"
    out=$(PATH="$VS/bin:$PATH" bash "$ENGINE" remove claude-code 2>&1 </dev/null); rc=$?
    is "claude-code removes without root" 0 "$rc"
    is "…as npm uninstall -g @anthropic-ai/claude-code" "uninstall -g @anthropic-ai/claude-code" "$(tail -1 "$VS/npm.argv")"
    refuses "a vendor app still needs root" "this needs root" install chatgpt
else
    skipped "claude-code installs without root" "(running as root)"
fi
# Root with nobody behind sudo: an install into /root is not what anyone typing
# this wants, so it is refused. `id` is stubbed to answer uid 0.
cat > "$VS/root/id" <<'STUB'
#!/bin/sh
[ "$1" = -u ] && { echo 0; exit 0; }
exec /usr/bin/id "$@"
STUB
chmod +x "$VS/root/id"
out=$(PATH="$VS/root:$VS/bin:$PATH" SUDO_USER='' call user_tool_run install 2>&1)
if grep -qF "installs for one user" <<<"$out"; then ok "root with no user behind sudo is refused"
else bad "root with no user behind sudo is refused" "got: $(head -1 <<<"$out")"; fi

# ── the vendor checks refuse what they must ──────────────────────────────────
# Fixtures signed with a THROWAWAY key, served from file:// repositories. The
# real vendors' keys cannot sign a fixture, which is exactly the point: a
# package whose key is not the pinned one must be refused, however well-formed.
if command -v gpg >/dev/null && command -v ar >/dev/null; then
    G="$WORK/vendor-gpg"; mkdir -p "$G"; chmod 700 "$G"
    gpg --homedir "$G" --batch --pinentry-mode loopback --passphrase '' \
        --quick-gen-key 'Rime Test <rime-test@example.invalid>' ed25519 sign never >/dev/null 2>&1
    gpg --homedir "$G" --armor --export > "$WORK/vendor-test.asc" 2>/dev/null
    TFPR=$(gpg --homedir "$G" --show-keys --with-colons --with-fingerprint "$WORK/vendor-test.asc" 2>/dev/null | awk -F: '/^fpr:/{print $10; exit}')

    # Claude Desktop: a .deb carrying the throwaway key in its postinst.
    CR="$WORK/claude-repo"; mkdir -p "$CR/dists/stable/main/binary-amd64" "$CR/pool" "$WORK/cd/ctl" "$WORK/cd/data"
    { echo '#!/bin/sh'; cat "$WORK/vendor-test.asc"; } > "$WORK/cd/ctl/postinst"
    printf 'Package: claude-desktop\nVersion: 9.9.9\nArchitecture: amd64\n' > "$WORK/cd/ctl/control"
    ( cd "$WORK/cd/ctl" && tar -czf ../control.tar.gz ./control ./postinst )
    ( cd "$WORK/cd/data" && tar -cJf ../data.tar.xz . )
    printf '2.0\n' > "$WORK/cd/debian-binary"
    ( cd "$WORK/cd" && ar rc "$CR/pool/claude-desktop_9.9.9_amd64.deb" debian-binary control.tar.gz data.tar.xz )
    debsum=$(sha256sum "$CR/pool/claude-desktop_9.9.9_amd64.deb" | cut -d' ' -f1)
    mkcrepo() {  # $1 = Filename  $2 = SHA256
        printf 'Package: claude-desktop\nVersion: 9.9.9\nFilename: %s\nSHA256: %s\n\n' "$1" "$2" \
            > "$CR/dists/stable/main/binary-amd64/Packages"
        printf 'SHA256:\n %s Packages\n' "$(sha256sum "$CR/dists/stable/main/binary-amd64/Packages" | cut -d' ' -f1)" \
            > "$CR/dists/stable/InRelease"
    }
    vfetch() {  # $1 = app, rest = env
        local app=$1; shift
        local d; d=$(mktemp -d "$WORK/vf.XXXXXX")
        env "$@" bash -c 'e=$1; a=$2; d=$3; set --; source "$e" >/dev/null 2>&1; set +e; vendor_fetch "$a" "$d"' _ "$ENGINE" "$app" "$d" 2>&1
    }
    mkcrepo pool/claude-desktop_9.9.9_amd64.deb "$debsum"
    out=$(vfetch claude-desktop RIME_PKG_CLAUDE_REPO="file://$CR")
    if grep -qF "its archive key is ${TFPR}, not the 31DDDE24DDFAB679F42D7BD2BAA929FF1A7ECACE Rime pins" <<<"$out"; then
        ok "claude-desktop with another key is refused"
    else bad "claude-desktop with another key is refused" "got: $(tail -1 <<<"$out")"; fi
    mkcrepo pool/claude-desktop_9.9.9_amd64.deb "$(printf '0%.0s' $(seq 64))"
    out=$(vfetch claude-desktop RIME_PKG_CLAUDE_REPO="file://$CR")
    if grep -qF "does not match the sha256 its index publishes" <<<"$out"; then ok "claude-desktop with the wrong sha256 is refused"
    else bad "claude-desktop with the wrong sha256 is refused" "got: $(tail -1 <<<"$out")"; fi
    mkcrepo ../../etc/passwd "$debsum"
    out=$(vfetch claude-desktop RIME_PKG_CLAUDE_REPO="file://$CR")
    if grep -qF "climbs out of the repository" <<<"$out"; then ok "a package path with .. is refused"
    else bad "a package path with .. is refused" "got: $(tail -1 <<<"$out")"; fi

    # ChatGPT: an rpm carrying the throwaway key under the PINNED key's file
    # name. The name proves nothing; the fingerprint inside is what is checked.
    if command -v rpmbuild >/dev/null; then
        GR="$WORK/chatgpt-repo"; mkdir -p "$GR/repodata" "$WORK/cg/SOURCES"
        cp "$WORK/vendor-test.asc" "$WORK/cg/SOURCES/key.asc"
        cat > "$WORK/cg/chatgpt.spec" <<SPEC
Name: chatgpt
Version: 1.0
Release: 1
Summary: rime-pkg test fixture
License: MIT
BuildArch: noarch
%description
fixture
%install
install -Dm644 %{_sourcedir}/key.asc %{buildroot}/etc/pki/rpm-gpg/RPM-GPG-KEY-chatgpt-3BFA0E4AE8B8CC16A2D9BA684A3B4A566C4660E4.asc
%files
/etc/pki/rpm-gpg/RPM-GPG-KEY-chatgpt-3BFA0E4AE8B8CC16A2D9BA684A3B4A566C4660E4.asc
SPEC
        if rpmbuild -bb --define "_topdir $WORK/cg" --define "_sourcedir $WORK/cg/SOURCES" \
               --define "_rpmdir $GR" --define '_build_name_fmt %%{NAME}-%%{VERSION}.rpm' \
               "$WORK/cg/chatgpt.spec" >/dev/null 2>&1; then
            printf '<metadata><package><location href="chatgpt-1.0.rpm"/></package></metadata>\n' \
                | gzip > "$GR/repodata/0123abcd-primary.xml.gz"
            printf '<repomd><data type="primary"><location href="repodata/0123abcd-primary.xml.gz"/></data></repomd>\n' \
                > "$GR/repodata/repomd.xml"
            out=$(vfetch chatgpt RIME_PKG_CHATGPT_REPO="file://$GR")
            if grep -qF "its signing key is ${TFPR}, not the 3BFA0E4AE8B8CC16A2D9BA684A3B4A566C4660E4 Rime pins" <<<"$out"; then
                ok "chatgpt with another key is refused"
            else bad "chatgpt with another key is refused" "got: $(tail -1 <<<"$out")"; fi
        else
            skipped "chatgpt with another key is refused" "(rpmbuild could not build the fixture)"
        fi
    else
        skipped "chatgpt with another key is refused" "(no rpmbuild)"
    fi
else
    skipped "the vendor checks refuse what they must" "(no gpg or ar)"
fi

echo "── GitHub releases: an accepted repository, followed by rime update ───"
# github:OWNER/REPO installs the .rpm attached to a repository's latest release
# and `rime update` follows it. Nothing about it is verified, so the cases
# below hold the three things that keep that honest: the flag is required
# before anything is downloaded, the download is checked against what the
# release publishes, and a refresh never replaces the installed build with
# something that did not check out.
is "github:a/b is a GitHub argument"      true  "$(predicate is_github_arg github:a/b)"
is "a plain name is not"                  false "$(predicate is_github_arg wordcraft)"
is "OWNER/REPO is a valid repository"     true  "$(predicate valid_github_repo storytold/word.craft_2)"
for badrepo in '../etc' 'a/..' 'a/.' 'a/b/c' '-a/b' 'a b/c' 'a/' '/b' "a/b\$(id)" 'a/b;id'; do
    is "repository '${badrepo}' is refused" false "$(predicate valid_github_repo "$badrepo")"
done
refuses "github: needs --allow-unsigned, before root" "cannot verify releases of storytold/wordcraft" \
        install github:storytold/wordcraft
refuses "…and says it accepts the repository" "every time 'rime update' takes a" \
        install github:storytold/wordcraft
refuses "a malformed github: is refused" "does not name a GitHub repository" \
        install --allow-unsigned github:../../etc
refuses "github: is not routed as a local file" "does not name a GitHub repository" \
        install --allow-unsigned github:a/b/c
refuses "--source flatpak contradicts github:" "contradicts the GitHub repository" \
        install --source flatpak --allow-unsigned github:a/b
out=$(bash "$ENGINE" resolve github:storytold/wordcraft 2>&1); rc=$?
if [ "$rc" = 0 ] && grep -qF -- "--allow-unsigned github:storytold/wordcraft" <<<"$out"; then
    ok "resolve answers github: without ranking"
else bad "resolve answers github: without ranking" "rc=$rc: $(head -1 <<<"$out")"; fi

# Release fixtures served from file://. API = $GA/repos/O/R/releases/latest,
# downloads = $GW/O/R/releases/download/TAG/NAME, as on github.com.
GA="$WORK/gh-api"; GW="$WORK/gh-web"
ARCH=$(uname -m)
# mkrel REPO TAG [prerelease] -- then one "NAME|FILE|DIGEST" per asset, where
# DIGEST is `auto` (the file's sha256), `none`, or a literal value, and a NAME
# of SHA256SUMS takes FILE as its contents verbatim.
mkrel() {
    local repo=$1 tag=$2 pre=${3:-false}; shift 3
    local spec name file dig assets='[]' url
    mkdir -p "$GA/repos/$repo/releases" "$GW/$repo/releases/download/$tag"
    for spec in "$@"; do
        IFS='|' read -r name file dig <<<"$spec"
        url="file://$GW/$repo/releases/download/$tag/$name"
        case "$file" in
            http*|file:*) url=$file ;;
            *) [ -f "$file" ] && cp "$file" "$GW/$repo/releases/download/$tag/$name" ;;
        esac
        [ "$dig" = auto ] && dig="sha256:$(sha256sum "$GW/$repo/releases/download/$tag/$name" | cut -d' ' -f1)"
        [ "$dig" = none ] && dig=""
        assets=$(jq -c --arg n "$name" --arg u "$url" --arg d "$dig" \
                 '. + [{name:$n, browser_download_url:$u} + (if $d == "" then {} else {digest:$d} end)]' <<<"$assets")
    done
    jq -n --arg t "$tag" --argjson p "$pre" --argjson a "$assets" \
       '{tag_name:$t, draft:false, prerelease:$p, assets:$a}' > "$GA/repos/$repo/releases/latest"
}
ghfetch() {  # $1 = repo, $2 = cached sha (optional)
    local d; d=$(mktemp -d "$WORK/gf.XXXXXX")
    RIME_PKG_GITHUB_API="file://$GA" RIME_PKG_GITHUB_WEB="file://$GW" \
        bash -c 'e=$1; r=$2; d=$3; h=$4; set --; source "$e" >/dev/null 2>&1; set +e; github_fetch "$r" "$d" "$h"' \
        _ "$ENGINE" "$1" "$d" "${2:-}" 2>&1
}
printf 'payload one\n' > "$WORK/one.rpm"; printf 'payload two\n' > "$WORK/two.rpm"
s1=$(sha256sum "$WORK/one.rpm" | cut -d' ' -f1)

mkrel t/ok v1 false "app-1-linux-${ARCH}.rpm|$WORK/one.rpm|auto" "app-1-linux-${ARCH}.AppImage|$WORK/two.rpm|auto"
printf '%s  app-1-linux-%s.rpm\n' "$s1" "$ARCH" > "$WORK/sums"; mkrel t/ok v1 false \
    "app-1-linux-${ARCH}.rpm|$WORK/one.rpm|auto" "SHA256SUMS.txt|$WORK/sums|auto"
out=$(ghfetch t/ok)
if [ -f "$(tail -1 <<<"$out")" ] && [ "$(sha256sum "$(tail -1 <<<"$out")" | cut -d' ' -f1)" = "$s1" ]; then
    ok "the release's rpm is downloaded and checked"
else bad "the release's rpm is downloaded and checked" "got: $(tail -1 <<<"$out")"; fi
rm -f "$GW/t/ok/releases/download/v1/app-1-linux-${ARCH}.rpm"
is "an unchanged digest downloads nothing" unchanged "$(ghfetch t/ok "$s1" | tail -1)"

mkrel t/dig v1 false "app-1-linux-${ARCH}.rpm|$WORK/one.rpm|sha256:$(printf '0%.0s' $(seq 64))"
out=$(ghfetch t/dig)
if grep -qF "does not match the sha256 GitHub publishes" <<<"$out"; then ok "a digest mismatch is refused"
else bad "a digest mismatch is refused" "got: $(tail -1 <<<"$out")"; fi

printf '%s  app-1-linux-%s.rpm\n' "$(printf 'f%.0s' $(seq 64))" "$ARCH" > "$WORK/badsums"
mkrel t/sums v1 false "app-1-linux-${ARCH}.rpm|$WORK/one.rpm|none" "SHA256SUMS.txt|$WORK/badsums|none"
out=$(ghfetch t/sums)
if grep -qF "does not match the release's SHA256SUMS" <<<"$out"; then ok "a SHA256SUMS mismatch is refused"
else bad "a SHA256SUMS mismatch is refused" "got: $(tail -1 <<<"$out")"; fi
printf '%s  something-else.rpm\n' "$s1" > "$WORK/othersums"
mkrel t/sums v1 false "app-1-linux-${ARCH}.rpm|$WORK/one.rpm|none" "SHA256SUMS.txt|$WORK/othersums|none"
out=$(ghfetch t/sums)
if grep -qF "SHA256SUMS does not list it" <<<"$out"; then ok "an asset SHA256SUMS omits is refused"
else bad "an asset SHA256SUMS omits is refused" "got: $(tail -1 <<<"$out")"; fi

mkrel t/none v1 false "app-1-linux-riscv64.rpm|$WORK/one.rpm|auto" "app-1.src.rpm|$WORK/one.rpm|auto"
out=$(ghfetch t/none)
if grep -qF "has no .rpm for ${ARCH}" <<<"$out"; then ok "no rpm for this machine is refused"
else bad "no rpm for this machine is refused" "got: $(tail -1 <<<"$out")"; fi
mkrel t/two v1 false "a-1-${ARCH}.rpm|$WORK/one.rpm|auto" "b-1-${ARCH}.rpm|$WORK/two.rpm|auto"
out=$(ghfetch t/two)
if grep -qF "has more than one .rpm for ${ARCH}" <<<"$out"; then ok "two candidate rpms are refused, not guessed"
else bad "two candidate rpms are refused, not guessed" "got: $(tail -1 <<<"$out")"; fi
mkrel t/elsewhere v1 false "app-1-${ARCH}.rpm|file://$GW/evil/repo/releases/download/v1/app-1-${ARCH}.rpm|none"
out=$(ghfetch t/elsewhere)
if grep -qF "is not a download from that repository's releases" <<<"$out"; then ok "an asset from another repository is refused"
else bad "an asset from another repository is refused" "got: $(tail -1 <<<"$out")"; fi
mkrel t/pre v1 true "app-1-${ARCH}.rpm|$WORK/one.rpm|auto"
out=$(ghfetch t/pre)
if grep -qF "no published, non-prerelease release" <<<"$out"; then ok "a prerelease is never followed"
else bad "a prerelease is never followed" "got: $(tail -1 <<<"$out")"; fi
out=$(ghfetch t/absent)
if grep -qF "could not read the latest release of t/absent" <<<"$out"; then ok "an unreachable release is a refusal"
else bad "an unreachable release is a refusal" "got: $(tail -1 <<<"$out")"; fi

# github_refresh against the real state layout, in a user+mount namespace with
# a temp directory over /var/lib, so PKG_ROOT (a readonly constant) is ours.
# Needs rpmbuild for real headers: the refresh reads the NAME out of the new
# rpm and keeps the installed build if it changed.
if command -v rpmbuild >/dev/null && unshare -Urm true 2>/dev/null; then
    mkfix() {  # $1 = name  $2 = version  -> prints the rpm path
        local top="$WORK/rb-$1-$2"; mkdir -p "$top"
        cat > "$top/f.spec" <<SPEC
Name: $1
Version: $2
Release: 1
Summary: rime-pkg github fixture
License: MIT
BuildArch: noarch
%description
fixture
%install
install -Dm644 /dev/null %{buildroot}/usr/share/$1/v$2
%files
/usr/share/$1/v$2
SPEC
        rpmbuild -bb --define "_topdir $top" --define "_rpmdir $top/out" \
            --define '_build_name_fmt %%{NAME}-%%{VERSION}.rpm' "$top/f.spec" >/dev/null 2>&1 \
            && printf '%s' "$top/out/$1-$2.rpm"
    }
    r1=$(mkfix rimeghfixture 1.0); r2=$(mkfix rimeghfixture 2.0); rx=$(mkfix rimeghother 3.0)
    if [ -f "$r1" ] && [ -f "$r2" ] && [ -f "$rx" ]; then
        VL="$WORK/varlib"; mkdir -p "$VL/rime/pkg/local"
        cp "$r1" "$VL/rime/pkg/local/rimeghfixture.rpm"
        sha256sum "$r1" | cut -d' ' -f1 > "$VL/rime/pkg/local/rimeghfixture.trust"
        echo t/app > "$VL/rime/pkg/local/rimeghfixture.github"
        echo local:rimeghfixture > "$VL/rime/pkg/requested"
        ghrefresh() {
            unshare -Urm bash -c 'mount --bind "$1" /var/lib && e=$2; set --;
                RIME_PKG_GITHUB_API="file://'"$GA"'" RIME_PKG_GITHUB_WEB="file://'"$GW"'"
                source "$e" >/dev/null 2>&1; set +e; github_refresh' _ "$VL" "$ENGINE" 2>&1
        }
        cached() { sha256sum "$VL/rime/pkg/local/rimeghfixture.rpm" | cut -d' ' -f1; }
        mkrel t/app v1 false "rimeghfixture-1.0-${ARCH}.rpm|$r1|auto"
        out=$(ghrefresh)
        is "refresh: the same release changes nothing" "$(sha256sum "$r1" | cut -d' ' -f1)" "$(cached)"
        if grep -qF "is the installed build" <<<"$out"; then ok "…and says so"
        else bad "…and says so" "got: $(tail -1 <<<"$out")"; fi
        mkrel t/app v2 false "rimeghfixture-2.0-${ARCH}.rpm|$r2|auto"
        out=$(ghrefresh)
        is "refresh: a newer release replaces the cache" "$(sha256sum "$r2" | cut -d' ' -f1)" "$(cached)"
        is "…with a trust marker for the new bytes" "$(sha256sum "$r2" | cut -d' ' -f1)" \
           "$(cat "$VL/rime/pkg/local/rimeghfixture.trust")"
        is "…and the repository is still followed" t/app "$(cat "$VL/rime/pkg/local/rimeghfixture.github")"
        mkrel t/app v3 false "rimeghother-3.0-${ARCH}.rpm|$rx|auto"
        out=$(ghrefresh)
        is "refresh: a release of another package is kept out" "$(sha256sum "$r2" | cut -d' ' -f1)" "$(cached)"
        if grep -qF "now ships 'rimeghother'" <<<"$out"; then ok "…and named"
        else bad "…and named" "got: $(tail -1 <<<"$out")"; fi
        rm -f "$GA/repos/t/app/releases/latest"
        out=$(ghrefresh); rc=$?
        is "refresh: offline keeps the build and does not fail" "0 $(sha256sum "$r2" | cut -d' ' -f1)" "$rc $(cached)"
        # Same namespace, any engine function: $1 is bash run after sourcing it.
        ghrun() {
            unshare -Urm bash -c 'mount --bind "$1" /var/lib && e=$2; c=$3; set --;
                source "$e" >/dev/null 2>&1; set +e; eval "$c"' _ "$VL" "$ENGINE" "$1" 2>&1
        }
        D="$WORK/resolved"; mkdir -p "$D"; cp "$r2" "$rx" "$D/"
        out=$(ghrun "resolved_set '$D'")
        is "resolved set: a cached local rpm carries its digest" \
           "rimeghfixture-2.0-1.noarch+$(sha256sum "$r2" | cut -c1-12)" "$(grep '^rimeghfixture' <<<"$out")"
        is "…and an rpm with no local cache is its NEVRA alone" "rimeghother-3.0-1.noarch" "$(grep '^rimeghother' <<<"$out")"
        cp "$r1" "$D/rimeghfixture-2.0.rpm"
        if [ "$(ghrun "resolved_set '$D'" | grep '^rimeghfixture')" != "$(grep '^rimeghfixture' <<<"$out")" ]; then
            ok "…so new bytes under an unchanged name are a different set"
        else bad "…so new bytes under an unchanged name are a different set" "same line"; fi
        jq -n '{requested:["local:chatgpt"], resolved:[], vendor_verified:["chatgpt"],
                unsigned_accepted:["chatgpt"], github_sources:{chatgpt:"t/app"}}' > "$VL/rime/pkg/state.json"
        out=$(ghrun "cmd_list")
        if grep -qF "chatgpt  [GitHub releases of t/app" <<<"$out" && ! grep -qF "verified against the key" <<<"$out"; then
            ok "list: a GitHub build named like a vendor app is not called verified"
        else bad "list: a GitHub build named like a vendor app is not called verified" "got: $out"; fi
        cp "$r1" "$VL/rime/pkg/local/chatgpt.rpm"; echo t/app > "$VL/rime/pkg/local/chatgpt.github"
        printf 'local:chatgpt\n' > "$VL/rime/pkg/requested"
        before=$(sha256sum "$VL/rime/pkg/local/chatgpt.rpm")
        out=$(ghrun "vendor_refresh")
        is "vendor refresh leaves a GitHub-followed package alone" "$before" "$(sha256sum "$VL/rime/pkg/local/chatgpt.rpm")"
        is "…without even trying to fetch it" "" "$out"
        rm -f "$VL/rime/pkg/local/chatgpt."* "$VL/rime/pkg/state.json"
        echo local:rimeghfixture > "$VL/rime/pkg/requested"
    else
        skipped "github_refresh" "(rpmbuild could not build the fixtures)"
    fi
else
    skipped "github_refresh" "(no rpmbuild, or no user namespaces)"
fi

# 8c. A 32-bit twin no repository carries comes from Fedora's build system.
#    Fedora's `updates` keeps only the newest build of a package, so an image a
#    few weeks old ships x86_64 builds whose i686 twin is in no repository: on
#    the 2026-10-04 Fedora 43 image, libheif-1.23.5-3 against 1.20.2-6 and
#    1.23.7-1 in the repositories, and `rime install steam` failed. The engine
#    now takes the image's exact build from Koji, verified against the Fedora
#    release key the image ships and nothing else, or names what it could not
#    get.
#
#    Fixtures are real rpms signed by throwaway keys: `release` stands in for
#    the Fedora release key of this OS, `other` for another release's key in
#    the same directory. The package is libtwin, built from source twinsrc, so
#    Koji's path must name the source. A stub curl serves a Koji tree from disk
#    (404 for what is not there, a connection failure with KOJI_STUB=down) and
#    refuses any call without https-only; a stub rpm answers `-qa` with the
#    image's rpmdb and passes everything else to the real rpm; a stub dnf5
#    plays the repositories (KOJI_FLOW).
kt_tools=1
for t in rpm rpmbuild rpmsign rpmkeys gpg python3 gzip; do
    command -v "$t" >/dev/null 2>&1 || { kt_tools=0; kt_missing=$t; }
done
if [ "$kt_tools" = 0 ]; then
    if [ -n "${GITHUB_ACTIONS:-}" ]; then
        bad "koji twins: fixtures" "$kt_missing is not on this runner; the Koji twin cases did not run"
    else
        skipped "koji twins" "($kt_missing is not installed)"
    fi
else
KT=$WORK/koji
mkdir -p "$KT/bin" "$KT/keys" "$KT/gpg" "$KT/build" "$KT/rpms" "$KT/root/check"
REAL_RPM=$(command -v rpm)
ktkey() {  # $1 = name -> armored public key at $KT/gpg/$1.asc
    mkdir -p "$KT/gpg/$1"; chmod 700 "$KT/gpg/$1"
    gpg --homedir "$KT/gpg/$1" --batch --pinentry-mode loopback --passphrase '' \
        --quick-gen-key "Rime test $1 <$1@example.invalid>" ed25519 sign never >/dev/null 2>&1
    gpg --homedir "$KT/gpg/$1" --armor --export > "$KT/gpg/$1.asc" 2>/dev/null
}
ktkey release; ktkey other
KT_KID=$(gpg --homedir "$KT/gpg/release" --with-colons --fingerprint 2>/dev/null \
         | awk -F: '/^fpr:/ { print tolower(substr($10, length($10) - 7)); exit }')
# This OS is "43" (os_version is overridden below): its key, and another
# release's key in the same directory, which must not be trusted for it.
cp "$KT/gpg/release.asc" "$KT/keys/RPM-GPG-KEY-fedora-43-primary"
cp "$KT/gpg/other.asc" "$KT/keys/RPM-GPG-KEY-fedora-44-primary"
cat > "$KT/build/t.spec" <<'SPEC'
Name: twinsrc
Version: 1.0
Release: %{rel}
%{?ep:Epoch: %{ep}}
Summary: rime-pkg koji twin fixture
License: MIT
%description
fixture
%package -n libtwin
Summary: rime-pkg koji twin fixture
%description -n libtwin
fixture
%install
mkdir -p %{buildroot}/usr/share/libtwin
echo %{rel} > %{buildroot}/usr/share/libtwin/marker
%files -n libtwin
/usr/share/libtwin/marker
SPEC
ktbuild() {  # $1 = release, $2 = epoch or "" -> $KT/rpms/<tag>/libtwin-1.0-$1.i686.rpm
    local tag="$1${2:+-e$2}"
    rpmbuild -bb --target i686 --define "_topdir $KT/build/$tag" --define "_rpmdir $KT/rpms/$tag" \
        --define "rel $1" ${2:+--define "ep $2"} --define 'debug_package %{nil}' \
        --define '_build_id_links none' \
        --define '_build_name_fmt %%{NAME}-%%{VERSION}-%%{RELEASE}.%%{ARCH}.rpm' \
        "$KT/build/t.spec" >/dev/null 2>&1
}
ktsign() {  # $1 = key, $2 = rpm
    # %__gpg names gpg2 on Debian's rpm, which ships no gpg2.
    rpmsign --addsign --define "__gpg $(command -v gpg)" \
        --define "_gpg_path $KT/gpg/$1" --define "_gpg_name $1@example.invalid" \
        --define '_gpg_sign_cmd_extra_args --batch --pinentry-mode loopback --passphrase ""' \
        "$2" >/dev/null 2>&1
}
ktbuild 3.fc43 ""; ktbuild 2.fc43 ""; ktbuild 3.fc43 1
F=libtwin-1.0-3.fc43.i686.rpm
U="$KT/rpms/3.fc43/$F"                 # unsigned, as Koji's plain copy
S="$KT/rpms/signed-$F"; O="$KT/rpms/other-$F"; E="$KT/rpms/epoch-$F"
cp "$U" "$S"; cp "$U" "$O"; cp "$KT/rpms/3.fc43-e1/$F" "$E"
if [ -n "$KT_KID" ] && [ -f "$U" ] && [ -f "$KT/rpms/2.fc43/libtwin-1.0-2.fc43.i686.rpm" ] \
   && ktsign release "$S" && ktsign other "$O" && ktsign release "$E" \
   && rpmkeys --dbpath "$KT/root/check" --import "$KT/gpg/release.asc" >/dev/null 2>&1 \
   && rpmkeys --dbpath "$KT/root/check" --checksig "$S" 2>&1 | grep -F "digests signatures OK" >/dev/null \
   && ! rpmkeys --dbpath "$KT/root/check" --checksig "$U" 2>&1 | grep -F "signatures OK" >/dev/null; then
    ok "koji twins: signed and unsigned fixtures"
    # The signature header of the signed fixture, as Koji's sigcache keeps it:
    # the bytes after the 96-byte lead, up to the main header (8-aligned).
    python3 -I - "$S" "$KT/rpms/$F.sig" <<'PY'
import struct, sys
b = open(sys.argv[1], 'rb').read()
il, dl = struct.unpack('>II', b[104:112])
n = 16 + 16 * il + dl
n = (n + 7) // 8 * 8
open(sys.argv[2], 'wb').write(b[96:96 + n])
PY

    # A Koji tree: $1 = layout. signed = the signed copy; splice = only the
    # plain copy and the sigcache header; unsigned = the plain copy served as
    # the signed one; other = signed with another release's key; epoch = the
    # right name and version at another epoch; none = nothing.
    ktree() {
        local base="$KT/tree/twinsrc/1.0/3.fc43"
        rm -rf "$KT/tree"; mkdir -p "$base/data/signed/$KT_KID/i686" "$base/i686" "$base/data/sigcache/$KT_KID/i686"
        case "$1" in
            signed)   cp "$S" "$base/data/signed/$KT_KID/i686/$F" ;;
            splice)   cp "$U" "$base/i686/$F"; cp "$KT/rpms/$F.sig" "$base/data/sigcache/$KT_KID/i686/$F.sig" ;;
            unsigned) cp "$U" "$base/data/signed/$KT_KID/i686/$F"; cp "$U" "$base/i686/$F" ;;
            other)    cp "$O" "$base/data/signed/$KT_KID/i686/$F" ;;
            epoch)    cp "$E" "$base/data/signed/$KT_KID/i686/$F" ;;
            none)     ;;
        esac
    }
    cat > "$KT/bin/curl" <<'STUB'
#!/bin/bash
out=""; url=""; prev=""; proto=0; redir=0
for a in "$@"; do
    [ "$prev" = -o ] && out=$a
    [ "$prev" = --proto ] && [ "$a" = '=https' ] && proto=1
    [ "$prev" = --proto-redir ] && [ "$a" = '=https' ] && redir=1
    prev=$a; url=$a
done
printf '%s\n' "$url" >> "$KOJI_LOG"
[ "$proto$redir" = 11 ] || { echo "curl: (1) stub: not restricted to https" >&2; exit 1; }
[ "${KOJI_STUB:-}" = down ] && { echo "curl: (7) Failed to connect to kojipkgs.fedoraproject.org port 443" >&2; exit 7; }
case "$url" in
    https://kojipkgs.fedoraproject.org/packages/*) f="$KOJI_TREE/${url#https://kojipkgs.fedoraproject.org/packages/}" ;;
    *) echo "curl: (6) stub: not Koji: $url" >&2; exit 6 ;;
esac
[ -f "$f" ] || { echo "curl: (22) The requested URL returned error: 404" >&2; exit 22; }
cp -- "$f" "$out"
STUB
    cat > "$KT/bin/rpm" <<STUB
#!/bin/bash
if [ "\$1" = -qa ]; then
    printf 'libtwin\tx86_64\t1.0-3.fc43\t1.0\t3.fc43\ttwinsrc-1.0-3.fc43.src.rpm\tFedora Project\n'
    printf 'bash\tx86_64\t5.3-1.fc43\t5.3\t1.fc43\tbash-5.3-1.fc43.src.rpm\tFedora Project\n'
    exit 0
fi
exec "$REAL_RPM" "\$@"
STUB
    # The repositories: libtwin 1.0-1 (the release's GA build) and 1.0-4
    # (newer than the image) in both arches,
    # and NO i686 build at the image's 1.0-3 unless KOJI_REPO_HAS_TWIN=1.
    cat > "$KT/bin/dnf5" <<'STUB'
#!/bin/bash
printf '%s\n' "$*" >> "$KOJI_DNF_LOG"
has() { local x=$1; shift; case " $* " in *" $x "*) return 0 ;; esac; return 1; }
argv=" $* "; tw=""; dest=""; prev=""
for a in "$@"; do
    case "$a" in --repofrompath=rime-image-twins,*) tw=${a#*,} ;; esac
    [ "$prev" = --destdir ] && dest=$a
    prev=$a
done
m=https://mirror.example/fedora/Packages
case "$argv" in
    *" repoquery "*)
        case "$argv" in
            *" --upgrades "*) echo libtwin-1.0-4.fc43.x86_64 ;;
            *" --arch=i686 "*)
                echo libtwin-1.0-4.fc43.i686
                [ "${KOJI_REPO_HAS_TWIN:-0}" = 1 ] && echo libtwin-1.0-3.fc43.i686 ;;
            *) printf 'libtwin %s %s\n' 1.0-1.fc43 i686 1.0-1.fc43 x86_64 1.0-4.fc43 i686 1.0-4.fc43 x86_64 ;;
        esac
        exit 0 ;;
esac
if [ -n "$tw" ]; then
    if [ "${KOJI_SOLVE:-ok}" != ok ]; then echo "Problem: conflicting requests" >&2; exit 1; fi
    # Like the real dnf5 (5.4.6, measured): --url prints NO line for a package
    # that resolves from a local repository, so the twins are not listed.
    if has --url "$@"; then
        echo "$m/s/steam-1.0-1.x86_64.rpm"
        exit 0
    fi
    : > "$dest/steam-1.0-1.x86_64.rpm"; cp "$tw"/*.rpm "$dest/"
    # KOJI_TAMPER=1: what lands in the build is not the twin's bytes.
    if [ "${KOJI_TAMPER:-0}" = 1 ]; then for f in "$dest"/libtwin-*; do printf x >> "$f"; done; fi
    exit 0
fi
if has --url "$@"; then
    has --alldeps "$@" || { echo "stub: an unexpected listing" >&2; exit 3; }
    echo "$m/s/steam-1.0-1.x86_64.rpm"; echo "$m/l/libtwin-1.0-4.fc43.i686.rpm"; exit 0
fi
[ -d "$dest" ] || { echo "stub: no --destdir" >&2; exit 3; }
case "${KOJI_FLOW:-}" in
    plain) : > "$dest/steam-1.0-1.x86_64.rpm" ;;
    repo-twin) : > "$dest/steam-1.0-1.x86_64.rpm"; cp "$KOJI_I686_2" "$dest/" ;;
    *) echo "Problem: cannot install both libtwin-1.0-4.fc43.i686 and libtwin-1.0-3.fc43.x86_64" >&2; exit 1 ;;
esac
STUB
    cp "$PN/bin/uname" "$KT/bin/uname"
    chmod +x "$KT/bin/curl" "$KT/bin/rpm" "$KT/bin/dnf5" "$KT/bin/uname"
    export KOJI_LOG="$KT/curl.log" KOJI_DNF_LOG="$KT/dnf.log" KOJI_TREE="$KT/tree"
    export KOJI_I686_2="$KT/rpms/2.fc43/libtwin-1.0-2.fc43.i686.rpm"
    TWIN_LINE=$'libtwin\t1.0-3.fc43\t1.0\t3.fc43\ttwinsrc-1.0-3.fc43.src.rpm\tFedora Project'
    # $1 = shell run after sourcing the engine, with this OS's keys being
    # $KT/keys and its version 43. Prints its output, then "rc=N".
    ktcall() {
        : > "$KOJI_LOG"; : > "$KOJI_DNF_LOG"
        PATH="$KT/bin:$PATH" bash -c 'e=$1; k=$2; c=$3; set --
            source "$e" >/dev/null 2>&1; set +e
            RELEASE_KEY_DIRS=("$k"); os_version() { printf 43; }
            eval "$c"; echo "rc=$?"' _ "$ENGINE" "$KT/keys" "$1" 2>&1
    }
    # twin_fetch into a fresh directory; $1 = tree layout.
    ktfetch() {
        ktree "$1"; rm -rf "$KT/out"; mkdir -p "$KT/out"
        ktcall "twin_fetch '$KT/out' '' <<<\"\$TWIN_LINE\"; r=\$?; printf 'MISSING %s\n' \"\${TWIN_MISSING[@]}\"; (exit \$r)"
    }
    export TWIN_LINE

    out=$(ktfetch signed)
    if grep -qx 'rc=0' <<<"$out" && cmp -s "$S" "$KT/out/$F"; then
        ok "koji twin: the signed copy is fetched as is"
    else bad "koji twin: the signed copy is fetched as is" "got: $(tr '\n' ' ' <<<"$out" | cut -c1-300)"; fi
    if [ "$(head -1 "$KOJI_LOG")" = "https://kojipkgs.fedoraproject.org/packages/twinsrc/1.0/3.fc43/data/signed/$KT_KID/i686/$F" ]; then
        ok "…from the SOURCE's directory, over https, under the release key's id"
    else bad "…from the SOURCE's directory, over https, under the release key's id" "asked for: $(head -1 "$KOJI_LOG")"; fi

    out=$(ktfetch splice)
    if grep -qx 'rc=0' <<<"$out" && rpmkeys --dbpath "$KT/root/check" --checksig "$KT/out/$F" 2>&1 | grep -F "digests signatures OK" >/dev/null \
       && cmp -s "$S" "$KT/out/$F"; then
        ok "koji twin: no signed copy: the plain copy + the sigcache header verify"
    else bad "koji twin: no signed copy: the plain copy + the sigcache header verify" "got: $(tr '\n' ' ' <<<"$out" | cut -c1-300)"; fi

    out=$(ktfetch unsigned)
    if grep -qx 'rc=1' <<<"$out" && [ ! -e "$KT/out/$F" ] && grep -F "MISSING libtwin.i686 1.0-3.fc43 (rpmkeys says:" <<<"$out" >/dev/null; then
        ok "koji twin: an unsigned rpm is refused (digests OK is not enough)"
    else bad "koji twin: an unsigned rpm is refused (digests OK is not enough)" "got: $(tr '\n' ' ' <<<"$out" | cut -c1-300)"; fi

    out=$(ktfetch other)
    if grep -qx 'rc=1' <<<"$out" && [ ! -e "$KT/out/$F" ] && grep -F "MISSING libtwin.i686 1.0-3.fc43 (rpmkeys says:" <<<"$out" >/dev/null; then
        ok "koji twin: signed by another release's key is refused"
    else bad "koji twin: signed by another release's key is refused" "got: $(tr '\n' ' ' <<<"$out" | cut -c1-300)"; fi

    out=$(ktfetch epoch)
    if grep -qx 'rc=1' <<<"$out" && [ ! -e "$KT/out/$F" ] && grep -F "served a different package" <<<"$out" >/dev/null; then
        ok "koji twin: the image's exact EVR, epoch included"
    else bad "koji twin: the image's exact EVR, epoch included" "got: $(tr '\n' ' ' <<<"$out" | cut -c1-300)"; fi

    out=$(ktfetch none)
    if grep -qx 'rc=1' <<<"$out" && grep -F "MISSING libtwin.i686 1.0-3.fc43 (Fedora's build system does not have $F)" <<<"$out" >/dev/null; then
        ok "koji twin: a build Koji does not have is named as such"
    else bad "koji twin: a build Koji does not have is named as such" "got: $(tr '\n' ' ' <<<"$out" | cut -c1-300)"; fi

    # Two twins while Koji is down: one connection attempt, both named.
    ktree signed; rm -rf "$KT/out"; mkdir -p "$KT/out"
    out=$(KOJI_STUB=down ktcall "twin_fetch '$KT/out' '' <<<\"\$TWIN_LINE\"\$'\n'\"\${TWIN_LINE//libtwin/libtwin2}\"; r=\$?; printf 'MISSING %s\n' \"\${TWIN_MISSING[@]}\"; (exit \$r)")
    if grep -qx 'rc=1' <<<"$out" && [ "$(wc -l < "$KOJI_LOG")" = 1 ] \
       && [ "$(grep -c "^MISSING libtwin2\{0,1\}\.i686 1.0-3.fc43 (Fedora's build system could not be reached (curl: (7)" <<<"$out")" = 2 ]; then
        ok "koji twin: an outage costs one attempt and names every twin"
    else bad "koji twin: an outage costs one attempt and names every twin" "$(wc -l < "$KOJI_LOG") call(s): $(tr '\n' ' ' <<<"$out" | cut -c1-300)"; fi

    # The whole download: the pinned pass finds nothing (the repositories have
    # no libtwin.i686 at the image's build), the twin comes from Koji, and the
    # set is resolved again with it.
    ktree signed; rm -rf "$KT/dl"; mkdir -p "$KT/dl"
    out=$(ktcall "( download_rpms '$KT/dl' steam )")
    if grep -qx 'rc=0' <<<"$out" && cmp -s "$S" "$KT/dl/$F" && [ -e "$KT/dl/steam-1.0-1.x86_64.rpm" ] \
       && [ "$(ls "$KT/dl" | wc -l)" = 2 ] && grep -F "resolved with the image's own build of 1 32-bit package(s)" <<<"$out" >/dev/null; then
        ok "download: a twin no repository has comes from Koji into the set"
    else bad "download: a twin no repository has comes from Koji into the set" "got: $(ls "$KT/dl" | tr '\n' ' ') $(tr '\n' ' ' <<<"$out" | tail -c 300)"; fi
    if grep -E -- "--repofrompath=rime-image-twins,.* --exclude=[^ ]*libtwin-1\.0-1\.fc43\.i686[^ ]*libtwin-1\.0-4\.fc43\.i686" "$KOJI_DNF_LOG" | grep -- ' download ' | grep -v -- ' --url' >/dev/null; then
        ok "…resolved with the twin in reach and the repositories' other builds out"
    else bad "…resolved with the twin in reach and the repositories' other builds out" "dnf5 was asked: $(tail -1 "$KOJI_DNF_LOG")"; fi

    # The same with the rpm cache on, which is every machine with room for it.
    # The cache makes download_set list the set (--url) and refuse a file the
    # listing did not name, and the listing never names a twin: every boot
    # rebuild that needed one failed with "the repositories changed during the
    # download (<twin> was not in the resolved set)" (2026-12-12, atk.i686).
    ktcachedl() {  # KOJI_TAMPER from the caller reaches the stub
        ktree signed; rm -rf "$KT/dl" "$KT/cache"; mkdir -p "$KT/dl"
        RIME_PKG_RPM_CACHE="$KT/cache" ktcall \
            "rpm_cache_fs_space() { echo '1000000000000 500000000000'; }; ( download_rpms '$KT/dl' steam && rpm_cache_keep '$KT/dl' )"
    }
    out=$(ktcachedl)
    if grep -qx 'rc=0' <<<"$out" && cmp -s "$S" "$KT/dl/$F" && [ -e "$KT/dl/steam-1.0-1.x86_64.rpm" ] \
       && [ "$(ls "$KT/dl" | wc -l)" = 2 ] && grep -F "resolved with the image's own build of 1 32-bit package(s)" <<<"$out" >/dev/null; then
        ok "download (cache on): the twin from Koji is part of the set"
    else bad "download (cache on): the twin from Koji is part of the set" "got: $(ls "$KT/dl" | tr '\n' ' ') $(grep -F error: <<<"$out" | tail -1)"; fi
    if cmp -s "$S" "$KT/cache/$F" && [ -f "$KT/cache/steam-1.0-1.x86_64.rpm" ]; then
        ok "…and the cache keeps it for twin_fetch to reuse next time"
    else bad "…and the cache keeps it for twin_fetch to reuse next time" "cache: $(ls -A "$KT/cache" 2>/dev/null | tr '\n' ' ')"; fi
    # Still closed: a file in the build under the twin's name that is not the
    # twin's bytes was resolved by nobody.
    out=$(KOJI_TAMPER=1 ktcachedl)
    if grep -qx 'rc=1' <<<"$out" && [ ! -e "$KT/dl/$F" ] \
       && grep -F "error: the repositories changed during the download 3 times in a row ($F was not in the resolved set)" <<<"$out" >/dev/null; then
        ok "download (cache on): a file that only bears the twin's name is refused"
    else bad "download (cache on): a file that only bears the twin's name is refused" "got: $(ls "$KT/dl" | tr '\n' ' ') $(grep -F error: <<<"$out" | tail -1)"; fi

    ktree none; rm -rf "$KT/dl"; mkdir -p "$KT/dl"
    out=$(ktcall "( download_rpms '$KT/dl' steam )")
    if grep -qx 'rc=1' <<<"$out" \
       && grep -F "error: this needs the image's own build of 32-bit package(s) that no enabled repository carries any more and that could not be taken from Fedora's build system: libtwin.i686 1.0-3.fc43 (Fedora's build system does not have $F)" <<<"$out" >/dev/null; then
        ok "download: Koji does not have it either: a named error"
    else bad "download: Koji does not have it either: a named error" "got: $(grep -F error: <<<"$out" | tail -1)"; fi

    ktree unsigned; rm -rf "$KT/dl"; mkdir -p "$KT/dl"
    out=$(ktcall "( download_rpms '$KT/dl' steam )")
    if grep -qx 'rc=1' <<<"$out" && [ ! -e "$KT/dl/$F" ] \
       && grep -F "error: this needs the image's own build" <<<"$out" | grep -F "libtwin.i686 1.0-3.fc43 (rpmkeys says:" >/dev/null; then
        ok "download: an unsigned twin from Koji ends in the named error"
    else bad "download: an unsigned twin from Koji ends in the named error" "got: $(grep -F error: <<<"$out" | tail -1)"; fi

    # The normal paths: nothing is asked of Koji and the set is the solver's.
    ktree signed; rm -rf "$KT/dl"; mkdir -p "$KT/dl"
    out=$(KOJI_FLOW=plain ktcall "( download_rpms '$KT/dl' steam )")
    if grep -qx 'rc=0' <<<"$out" && [ ! -s "$KOJI_LOG" ] && ! grep -F -- --repofrompath "$KOJI_DNF_LOG" >/dev/null \
       && [ "$(ls "$KT/dl")" = steam-1.0-1.x86_64.rpm ]; then
        ok "normal path: a set that fits is left alone, Koji untouched"
    else bad "normal path: a set that fits is left alone, Koji untouched" "curl: $(wc -l < "$KOJI_LOG"), got: $(ls "$KT/dl" | tr '\n' ' ')"; fi

    rm -rf "$KT/dl"; mkdir -p "$KT/dl"
    out=$(KOJI_FLOW=repo-twin KOJI_REPO_HAS_TWIN=1 ktcall "( download_rpms '$KT/dl' steam )")
    if grep -qx 'rc=0' <<<"$out" && [ ! -s "$KOJI_LOG" ] \
       && [ "$(ls "$KT/dl" | paste -sd' ' -)" = "libtwin-1.0-2.fc43.i686.rpm steam-1.0-1.x86_64.rpm" ]; then
        ok "normal path: a twin the repositories carry is never fetched from Koji"
    else bad "normal path: a twin the repositories carry is never fetched from Koji" "curl: $(wc -l < "$KOJI_LOG"), got: $(ls "$KT/dl" | tr '\n' ' ')"; fi

    # Static: Koji's address is fixed, https, and not taken from the
    # environment (the stub curl above refuses any fetch not limited to https).
    if grep -E '^readonly KOJI_PACKAGES=https://kojipkgs\.fedoraproject\.org/packages$' "$ENGINE" >/dev/null; then
        ok "koji: a fixed https address"
    else bad "koji: a fixed https address" "see KOJI_PACKAGES in the engine"; fi
else
    bad "koji twins: fixtures" "could not build or sign the fixtures (rpmbuild/rpmsign/rpmkeys)"
fi
fi

echo
printf 'rime-pkg: %d passed, %d failed, %d skipped\n' "$pass" "$fail" "$skip"
[ "$fail" = 0 ]
