# How long the phone takes to start

What a Pixel 7a spends its start on, what Rime does about it, and how to measure it again.

## The baseline

A Pixel 7a on 2026-12-28, the version with Wi-Fi, restarted from Rime. Seconds after the kernel started:

| At | What |
| --- | --- |
| before 0 | about 22 s in the phone's own bootloader |
| 0.42 | the ramdisk (`nix/mobile/stage1`) |
| 0.89 | its storage guard is on |
| 1.11 | the root file system is mounted |
| 1.84 | Rime's init, which sets the system up |
| 3.63 | systemd |
| 5.69 | swap, and with it `/tmp` |
| 6.25 | `sysinit.target`: the services may start |
| 6.83 | the phone's session, which waited for the network manager |
| 8.30 | the shell's process |

## What Rime does about it

**The ramdisk asks about partitions without starting programs.** The phone has 55 and the guard asks about each several
times. With a program per question that was most of the ramdisk's 1.4 s. In an emulated phone with as many partitions the
ramdisk now takes 7.9 s instead of 15.8 s, 3 s of both being a wait only the emulator has. `nix/tests/mobile-stage1.py`
holds the guard to the same rules as before.

**The shell is compiled when its package is built.** Quickshell opens a shell through its own `qs:` addresses, and Qt keeps
no compiled copy of those, so 250 files were translated from source at every start. `nix/pkgs/rime-qml-cache` compiles them
once and a small Qt plugin hands them over. On a PC the phone shell loads in 0.25 s instead of 0.49 s, with about 30% less
processor time over its first seconds. The package's own check starts Quickshell and fails if one file is read from source.
A checkout run with `RIME_SHELL_DIR` is not affected: only the packaged entry files ask for the plugin.
`QML_DISABLE_DISK_CACHE=1` turns it off for a comparison, and `QT_LOGGING_RULES=rime.qmlcache.debug=true` lists what it gave.

**A system is set up once, not at every start.** NixOS writes its `/etc`, accounts and links again each time. That was
1.75 s, and it is still on the disk from the last start. `nix/mobile/start/activation.nix` skips it for a system that has
settled: one that was set up without an error, started fully and reached the disk. An update, a failed or interrupted
start, a switch on the running phone and a changed `host.toml` all bring the full setup back for one start.
`checks.aarch64-linux.mobile-settled` goes through those cases. `rm /var/lib/rime/settled` asks for a full one by hand.

**Swap comes after the session.** Its device waits for udev, and `/tmp` waited for swap, and every service for `/tmp`.
Nothing needs swap while the phone starts, so `nix/mobile/start/swap.nix` sets it up once the session has begun. It also
reads one page at a time instead of eight, because compressed memory has no disk head to save a trip for.

**The session doesn't wait for the network.** Only accounts that log in need `systemd-user-sessions.service`, which comes
after the network manager. The session waits for what it uses: the display driver, the GPU, and the screen being known to
udev, which now takes the screen first out of some 3,000 devices. Before that, the compositor failed until udev got there
and lost a second or more at each try. The touchscreen and the buttons may come later; the compositor takes them as they
appear.

**Fewer services at the start.** `nix/mobile/start/unneeded.nix` leaves out what only a PC needs: the lid watcher, the
NVIDIA check, a second look at a file that was checked when the system was built, and NFS network drives.

## The result on the phone

The same Pixel 7a on 2026-12-29, the second start of a version with these changes. Seconds after the kernel started:

| At | Before | What |
| --- | --- | --- |
| 2.55 | 3.63 | systemd |
| 4.13 | 6.25 | `sysinit.target` |
| 4.56 | 6.83 | the phone's session |
| 5.86 | 8.30 | the shell's process |

Almost nothing begins between 2.8 and 3.6 s. To see what a start does, `touch /var/lib/rime/trace-start`, restart, and read
`/run/rime-start-trace.txt`: who used the processors in each tenth of a second, and what systemd was doing.

## Opening an app

**The first opening is made like the second.** An app took 0.1 to 1.0 s longer to open while its files were still in
storage. `nix/mobile/start/preload` reads the starting apps' files once, 25 s after a start, when nothing else wants the
processor or the storage, and not at all when memory is short.

**A short boost, switched off for now.** With the processors at full speed Computers opened in 0.89 s instead of 1.21, and
Calendar in 0.78 s instead of 1.20. `config/sysprofiles/pixel-7a.toml` can raise the lowest clock for the length of a UI
boost (`docs/rimed-dbus.md`). It stays off until its energy has been measured on the phone.

## Before the kernel

Two parts of the bootloader's 22 s, from its own `androidboot.boottime`: 10 s is Google's warning that the bootloader is
unlocked, which has a fixed length, and 11 s is memory training.
