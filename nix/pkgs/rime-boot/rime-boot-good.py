#!/usr/bin/env python3
"""rime-boot-good: rime-boot-good.service's program. Runs `rime-boot mark-good` (this start went well: hide the boot
menu at the next one) and gives it the one thing the boot hook program must not be able to do: mount(2).

`rime-boot` is the boot.loader.external hook. It runs no program and cannot (no process module, no ctypes:
nix/tests/boot-loader-scan.py and the package's install check refuse them). mark-good still has to write the flag
on an ESP that is mounted nowhere (a machine moved from bootc: its ESP has no mount point), so this program, which
the activation path never runs, mounts it with mount(2) through ctypes. Before mounting it moves itself into a mount
namespace of its own (unshare(CLONE_NEWNS), then every mount made private), so the mount is never seen outside this
process and goes with it: under the unit (which also has PrivateMounts=yes) and under `rime anticheat boot-once`,
which runs it from a user's sudo in the host's namespace. The unmount's result is checked and a failure reported.

Usage: rime-boot-good --config HOOK.json [oneshot NAME|--clear]
"""
import ctypes
import errno
import importlib.machinery
import importlib.util
import os
import sys

MS_RDONLY, MS_NOSUID, MS_NODEV, MS_NOEXEC, MS_REMOUNT = 1, 2, 4, 8, 32
MS_REC, MS_PRIVATE = 16384, 1 << 18
CLONE_NEWNS = 0x00020000


def load_hook():
    """rime-boot (beside this file in bin/) as a module; its main() only runs under __main__."""
    path = os.path.join(os.path.dirname(os.path.realpath(__file__)), "rime-boot")
    loader = importlib.machinery.SourceFileLoader("rime_boot", path)
    spec = importlib.util.spec_from_loader("rime_boot", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def private_namespace(libc):
    """Move this process into a mount namespace of its own whose mounts propagate nowhere."""
    if libc.unshare(CLONE_NEWNS) != 0:
        e = ctypes.get_errno()
        raise OSError(e, f"unshare(CLONE_NEWNS): {os.strerror(e)}")
    if libc.mount(b"none", b"/", None, MS_REC | MS_PRIVATE, None) != 0:
        e = ctypes.get_errno()
        raise OSError(e, f"making the mounts private: {os.strerror(e)}")


def mount_fat(dev, where, write=False):
    """Mount `dev` (vfat) at `where` (nosuid, nodev, noexec, umask 0077), in a mount namespace of this process's own,
    and return the unmount (which raises OSError when umount2 fails). write=True: read-write at once (a write is
    certain). write=False: READ-ONLY, and its `.writable()` remounts it read-write, for the hook to call only before a
    write: a read-write vfat mount sets the filesystem's dirty bit even when nothing is written. The kernel refuses a
    read-only mount of a partition it already has mounted read-write elsewhere (EBUSY: the /efi automount, triggered);
    that is retried once read-write, sharing that filesystem, as a read-write mount always did. `.how` says which."""
    libc = ctypes.CDLL(None, use_errno=True)
    private_namespace(libc)
    os.makedirs(where, exist_ok=True)
    flags = MS_NOSUID | MS_NODEV | MS_NOEXEC
    state = {"rw": write}
    how = "read-write (a write follows)" if write else "read-only"
    if libc.mount(dev.encode(), where.encode(), b"vfat", flags | (0 if write else MS_RDONLY), b"umask=0077") != 0:
        e = ctypes.get_errno()
        if write or e != errno.EBUSY:
            raise OSError(e, os.strerror(e), dev)
        if libc.mount(dev.encode(), where.encode(), b"vfat", flags, b"umask=0077") != 0:
            e2 = ctypes.get_errno()
            raise OSError(e2, f"read-only: {os.strerror(e)}; read-write: {os.strerror(e2)}", dev)
        state["rw"] = True
        how = "read-write (read-only was refused, EBUSY: it is mounted read-write elsewhere)"

    def unmount():
        if libc.umount2(where.encode(), 0) != 0:
            e = ctypes.get_errno()
            raise OSError(e, os.strerror(e), where)

    def writable():
        if state["rw"]:
            return
        if libc.mount(dev.encode(), where.encode(), b"vfat", flags | MS_REMOUNT, b"umask=0077") != 0:
            e = ctypes.get_errno()
            raise OSError(e, f"remounting read-write: {os.strerror(e)}", where)
        state["rw"] = True

    unmount.writable = writable
    unmount.how = how
    return unmount


def main(argv):
    hook = load_hook()
    hook.MOUNT_FAT = mount_fat
    # `oneshot NAME|--clear` (rime anticheat boot-once) also writes EFI/rime/boot.env and may need the same mount.
    if "oneshot" in argv:
        return hook.main(argv)
    return hook.main([*argv, "mark-good"])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
