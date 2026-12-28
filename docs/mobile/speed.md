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
