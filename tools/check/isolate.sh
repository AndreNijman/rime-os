#!/usr/bin/env bash
# isolate.sh REPO SCRATCH COMMAND...: run a test suite so that it cannot touch this computer's session.
#
# It gets its own processes, /tmp, /run/user and home. The system bus, the user bus and systemd's sockets are not
# there, sudo cannot become root, and there is no display, graphics card, sound or input device, so a compositor that a
# suite starts cannot open a window or take a screen here. CI's computers have none of these either. The repository is
# an overlay: what the suite writes in it is thrown away. The network and the rest of /dev are the host's.
# CHECK_TARGET names a cargo target directory to show as rimed/target, where the suites look for the programs.
set -euo pipefail
repo=$1 scratch=$2
shift 2
mkdir -p "$scratch"/{tmp,run,home,upper,work,target,target-work}
chmod 700 "$scratch/run"
keep=()
for name in USER LOGNAME CARGO_HOME RUSTUP_HOME CARGO_TARGET_DIR NIX_CFLAGS_LINK_{x86_64,aarch64}_unknown_linux_gnu RIME_BIN AID_BIN RIMED_BIN; do
    [ -z "${!name:-}" ] || keep+=("$name=${!name}")
done
# shellcheck disable=SC2016  # expanded by the inner shell
exec env -i PATH="$PATH" LANG=C.UTF-8 TERM=dumb HOME="$scratch/home" RUNNER_TEMP=/tmp GITHUB_RUN_ID=1 "${keep[@]}" \
    unshare --user --map-root-user --mount --pid --fork --mount-proc --kill-child bash -c '
        set -e
        repo=$1 scratch=$2 uid=$3 gid=$4
        mount -t overlay overlay -o "lowerdir=$repo,upperdir=$scratch/upper,workdir=$scratch/work,userxattr" "$repo"
        if [ -n "$5" ] && [ "$5" != "$repo/rimed/target" ]; then
            mkdir -p "$repo/rimed/target"
            mount -t overlay overlay -o "lowerdir=$5,upperdir=$scratch/target,workdir=$scratch/target-work,userxattr" "$repo/rimed/target"
        fi
        shift 5
        [ ! -d /run/user ] || mount --bind "$scratch/run" /run/user
        case $repo in /tmp/*)      # a checkout there has to stay visible
            mkdir -p "$scratch/tmp/${repo#/tmp/}"
            mount --rbind "$repo" "$scratch/tmp/${repo#/tmp/}" ;;
        esac
        mount --rbind "$scratch/tmp" /tmp
        for dir in /run/dbus /run/systemd /dev/dri /dev/input /dev/snd; do [ ! -d "$dir" ] || mount -t tmpfs none "$dir"; done
        for node in /dev/uinput /dev/nvidia*; do [ ! -c "$node" ] || mount --bind /dev/null "$node"; done
        cd "$repo"
        exec unshare --user --map-user="$uid" --map-group="$gid" -- "$@"
    ' isolate "$repo" "$scratch" "$(id -u)" "$(id -g)" "${CHECK_TARGET:-}" "$@"
