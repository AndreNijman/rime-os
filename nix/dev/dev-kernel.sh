# dev-kernel: from an edit in one kernel C file to a booted VM, in seconds (docs/nixos/dev-kernel.md).
#
# Builds Rime's kernel source with Rime's config in a normal build tree that stays, so make rebuilds only what an edit
# touches, and boots the result in QEMU with a small initramfs. The tools are the ones the kernel's own Nix derivation
# uses. This kernel is for QEMU only: nothing here signs, installs, or writes to the Nix store or to a cache.
#
# Different from the shipped kernel: no debug information, module signatures or module compression, only the modules a
# VM test needs, and QEMU starts vmlinux itself (PVH), so no bzImage. No debug information means no BTF, and sched_ext
# and BPF CO-RE need that: use --btf for them. All other options stay as shipped; `dev-kernel diff` prints the list.

ROOT=${RIME_DEVKERNEL_ROOT:-${XDG_CACHE_HOME:-$HOME/.cache}/rime-dev-kernel}
NAME=${RIME_DEVKERNEL_NAME:-default}
FLAKE=${RIME_DEVKERNEL_FLAKE:-$PWD}
MIN_AVAIL_MB=${RIME_DEVKERNEL_MIN_AVAIL_MB:-4096}
JOBS=${RIME_DEVKERNEL_JOBS:-$(nproc)}
MODULES=${DEVKERNEL_MODULES:?set by nix/dev/default.nix}
QUICK=${DEVKERNEL_QUICK:?set by nix/dev/default.nix}
INIT=${DEVKERNEL_INIT:?set by nix/dev/default.nix}
BUSYBOX=${DEVKERNEL_BUSYBOX:?set by nix/dev/default.nix}

die() { echo "dev-kernel: $*" >&2; exit 1; }
usage_error() { echo "dev-kernel: $*" >&2; echo "dev-kernel help: the commands and options" >&2; exit 2; }
ms() { echo $(($(date +%s%N) / 1000000)); }
took() { printf 'dev-kernel: %-8s %d.%03d s\n' "$1" $((($(ms) - $2) / 1000)) $((($(ms) - $2) % 1000)); }

usage() {
  cat <<'EOF'
dev-kernel: build Rime's kernel incrementally and boot it in QEMU (docs/nixos/dev-kernel.md)

  dev-kernel setup [--btf] [--keep DIR]...   unpack and patch the source, make the config; later: the config alone
  dev-kernel build                           build what changed
  dev-kernel boot [--test SCRIPT]            boot the last build; SCRIPT runs in the guest under busybox sh
  dev-kernel run [--test SCRIPT]             build, then boot
  dev-kernel diff                            every option that differs from the shipped config
  dev-kernel path                            the source tree to edit

  --btf        keep debug information and BTF, for sched_ext and BPF. Slower: every build repeats the BTF step
  --keep DIR   also build the modules under DIR, for example --keep drivers/hid
  --name NAME  a separate tree (default: default), in $RIME_DEVKERNEL_ROOT/NAME
  --flake DIR  the rime-os checkout whose kernel to use (default: the current directory)
EOF
}

# In uname -r, in the banner and in every module: this is not a release kernel. build and boot refuse a tree without it.
SUFFIX=-qemu-only
BTF='' TEST='' KEEP=() ARGS=()
while [ $# -gt 0 ]; do
  case $1 in
    --btf) BTF=1; shift ;;
    --keep | --test | --name | --flake)
      [ $# -ge 2 ] || usage_error "$1 needs a value"
      case $1 in --keep) KEEP+=("$2") ;; --test) TEST=$2 ;; --name) NAME=$2 ;; --flake) FLAKE=$2 ;; esac
      shift 2 ;;
    -h | --help) usage; exit 0 ;;
    -*) usage_error "unknown option $1" ;;
    *) ARGS+=("$1"); shift ;;
  esac
done
[ ${#ARGS[@]} -eq 1 ] || usage_error "one command, please"
[[ $NAME =~ ^[a-z0-9][a-z0-9-]*$ ]] || usage_error "a name is lower-case letters, digits and dashes: '$NAME'"
D=$ROOT/$NAME TREE=$ROOT/$NAME/source BUILD=$ROOT/$NAME/build

# The kernel derivation's own environment and make flags.
enter() {
  [ -s "$D/env.sh" ] || die "no kernel tree in $D: run dev-kernel setup first"
  local own=$PATH
  set +eu
  # shellcheck disable=SC1091
  source "$D/env.sh" > /dev/null 2>&1
  set -eu
  PATH=$PATH:$own
  mkdir -p "$D/tmp"
  export buildRoot=$BUILD TMPDIR=$D/tmp TMP=$D/tmp TEMP=$D/tmp TEMPDIR=$D/tmp SOURCE_DATE_EPOCH=315532800
  # shellcheck disable=SC2154 # makeFlags comes from the environment above
  MAKE=(make -s -C "$TREE" "${makeFlags[@]}" "-j$JOBS")
  # Straight to the last of the kernel's three nested makes: -o does not reach it through the others. prepare and . are
  # the walk through the directories, which the caller knows to be up to date.
  LINK=(make -s --no-print-directory -C "$BUILD" -f "$(realpath "$TREE")/Makefile" "${makeFlags[@]}" "-j$JOBS" -o prepare -o .)
}

setup() {
  local t=; t=$(ms)
  mkdir -p "$D"
  nix print-dev-env "$(realpath "$FLAKE")#rime-kernel" > "$D/env.sh.new"
  mv "$D/env.sh.new" "$D/env.sh"
  enter
  # shellcheck disable=SC2154,SC2124 # src and patches come from the environment
  local from="$src ${patches[@]}"
  if [ -e "$TREE" ]; then
    [ "$(cat "$D/source.from" 2>/dev/null)" = "$from" ] \
      || die "$TREE was made from another kernel version or other patches, and may hold your edits: use another --name"
    echo "dev-kernel: $TREE exists: kept as it is, only the config is made again"
    cp "$FLAKE/nix/pkgs/kernel/config" "$BUILD/.config"
    configure
    return
  fi
  mkdir -p "$TREE.new" "$BUILD"
  # shellcheck disable=SC2154 # src, patches and postPatch come from the environment
  if [ -d "$src" ]; then cp -r --no-preserve=ownership "$src/." "$TREE.new"; else tar xf "$src" -C "$TREE.new" --strip-components=1; fi
  chmod -R u+w "$TREE.new"
  # shellcheck disable=SC2154,SC2068 # patches is an array or, without structured attributes, one string
  (cd "$TREE.new" && for p in ${patches[@]}; do patch -p1 -s < "$p"; done && set +eu && eval "$postPatch" && patchShebangs scripts > /dev/null)
  mv "$TREE.new" "$TREE"
  echo "$from" > "$D/source.from"
  cp "$FLAKE/nix/pkgs/kernel/config" "$BUILD/.config"
  configure
  took setup "$t"
}

configure() {
  local v; v=$(sed -n 's/^CONFIG_LOCALVERSION="\(.*\)"$/\1/p' "$BUILD/.config")
  # MODULE_SIG itself stays, the lockdown LSM needs it; nothing is signed.
  local x=(-d MODULE_SIG_ALL -d MODULE_COMPRESS -d LOCALVERSION_AUTO --set-str LOCALVERSION "${v%"$SUFFIX"}$SUFFIX")
  # shellcheck disable=SC2154
  if [ -z "$BTF" ]; then x+=(-d DEBUG_INFO_BTF -d DEBUG_INFO_DWARF5 -e DEBUG_INFO_NONE); fi
  "$TREE/scripts/config" --file "$BUILD/.config" "${x[@]}"
  # localmodconfig keeps the modules named in an lsmod listing, what they need, and the directories in LMC_KEEP.
  { echo "Module Size Used by"; sed 's/#.*//; /^ *$/d; s/ *$/ 1 0/' "$MODULES"; } > "$D/lsmod"
  local keep; keep=$(IFS=:; echo "${KEEP[*]}")
  "${MAKE[@]}" "LSMOD=$D/lsmod" "LMC_KEEP=$keep" localmodconfig < /dev/null > "$D/config.log" 2>&1 \
    || { tail -20 "$D/config.log" >&2; die "localmodconfig failed"; }
  echo "dev-kernel: $(grep -c '=m$' "$BUILD/.config") modules, $(grep -c '=y$' "$BUILD/.config") built-in options"
}

build() {
  local t='' what='' rc=0; t=$(ms)
  grep -q "^CONFIG_LOCALVERSION=\".*$SUFFIX\"$" "$BUILD/.config" || die "the config has no $SUFFIX in CONFIG_LOCALVERSION"
  what=$(python3 "$QUICK" check "$TREE" "$BUILD" "$D/built.json" "$JOBS") || rc=$?
  case $rc:$what in
    0:nothing) echo "dev-kernel: nothing changed" ;;
    0:link) "${LINK[@]}" vmlinux modules || die "the link failed" ;;
    3:*) "${MAKE[@]}" vmlinux modules || die "the build failed" ;;
    *) die "the build failed" ;;
  esac
  [ "$what" = nothing ] || python3 "$QUICK" "done" "$TREE" "$BUILD" "$D/built.json" "$JOBS"
  took build "$t"
}

boot() {
  local t='' have='' rc=0 rel='' log=$D/serial.log
  [ -s "$BUILD/vmlinux" ] || die "nothing built yet: dev-kernel build"
  rel=$(cat "$BUILD/include/config/kernel.release")
  [[ $rel == *"$SUFFIX" ]] || die "$rel is not a dev-kernel build: no $SUFFIX in its version"
  have=$(awk '/^MemAvailable/{print int($2/1024)}' /proc/meminfo)
  [ "$have" -ge "$MIN_AVAIL_MB" ] || die "only $have MB of memory available, $MIN_AVAIL_MB wanted for a VM"
  [ -w /dev/kvm ] || die "/dev/kvm is not usable"
  t=$(ms)
  local r=$D/initramfs
  rm -rf "$r"
  mkdir -p "$r"/{bin,proc,sys,dev,tmp} "$r/lib/modules/$rel"
  cp "$BUSYBOX" "$r/bin/busybox"
  cp "$INIT" "$r/init"
  chmod 755 "$r/init" "$r/bin/busybox"
  [ -z "$TEST" ] || install -m 755 "$TEST" "$r/test"
  (cd "$BUILD" && sed 's/\.o$/.ko/' modules.order | xargs -r cp --parents -t "$r/lib/modules/$rel")
  cp "$BUILD"/modules.{order,builtin,builtin.modinfo} "$r/lib/modules/$rel/"
  depmod -b "$r" "$rel"
  (cd "$r" && find . -print0 | cpio -0 -o -H newc --quiet) > "$D/initramfs.cpio"
  took pack "$t"
  t=$(ms)
  timeout "${RIME_DEVKERNEL_TIMEOUT:-120}" qemu-system-x86_64 -accel kvm -cpu host -smp 4 -m 2048 -nodefaults -no-user-config \
    -display none -no-reboot -kernel "$BUILD/vmlinux" -initrd "$D/initramfs.cpio" \
    -append "console=ttyS0 panic=-1 quiet" -serial "file:$log" -device virtio-rng-pci || rc=$?
  grep -a '^guest:' "$log" || true
  grep -aq '^guest: PASS' "$log" || { tail -30 "$log" >&2; die "the guest did not pass (QEMU exit $rc, log $log)"; }
  took boot "$t"
}

case ${ARGS[0]} in
  help) usage ;;
  setup) setup ;;
  build) enter; build ;;
  boot) enter; boot ;;
  run) enter; build; boot ;;
  diff) enter; "$TREE/scripts/diffconfig" "$FLAKE/nix/pkgs/kernel/config" "$BUILD/.config" ;;
  path) echo "$TREE" ;;
  *) usage_error "unknown command ${ARGS[0]}" ;;
esac
