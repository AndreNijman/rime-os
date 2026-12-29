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

**Mounts don't wait for each other.** systemd stops starting mounts for the rest of a second once it has seen five, and a
phone has those in the first 50 ms. `/tmp` and `/run/wrappers` then waited 0.9 s, and every service for them, while systemd
did nothing. `nix/mobile/start/mounts.nix` raises the five to 100.

**A shorter look through the shell's files.** quickshell scans every QML file of an app before it shows anything. A small
patch (`nix/mobile/start/quickshell`) makes that scan quicker. On a PC the phone shell loads in 208 ms instead of 252 and
Computers in 148 ms instead of 196 (medians of 8 and 5). Not measured on a phone yet.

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

To see what a start does, `touch /var/lib/rime/trace-start`, restart, and read
`/run/rime-start-trace.txt`: who used the processors in each tenth of a second, and what systemd was doing.

## Opening an app

**The first opening is made like the second.** An app took 0.1 to 1.0 s longer to open while its files were still in
storage. `nix/mobile/start/preload` reads the starting apps' files once, 25 s after a start, when nothing else wants the
processor or the storage, and not at all when memory is short.

**The clocks go up when an app is opened.** The kernel raises them only as fast as the load shows. rimed's UI boost
(`docs/rimed-dbus.md`) puts every core at 80% of its highest clock or more for up to 1.2 s; the shell asks for it with
`rime ui boost 1200`. On a Pixel 7a, five openings each, with the phone's own power meters over the first 4 s:

| Lowest clock | Computers | Calendar | Energy |
| --- | --- | --- | --- |
| as it is | 1.05 s | 1.18 s | 7.81 and 7.85 J |
| big cores 80% | 0.90 s | 0.98 s | +0.6% and -0.8% |
| all cores 80% | 0.87 s | 0.85 s | +1.2% and +0.1% |
| all cores 100% | 0.82 s | 0.78 s | +3.1% and +3.2% |

**The same for the start.** `nix/mobile/start/clocks.nix` keeps the clocks at 80% or more until 10 s after the kernel
started, when the lock screen is up. It first loads `clk_acpm`, which every clock of the processors, the GPU and the
display comes from. On the 7a udev loaded it 3.77 s after the kernel started, 2 s into systemd's start, and the
processors, GPU, touch and display all came up within 0.2 s after it.

## Moving a list

An app that draws a light frame is left on a slow core at a low clock. It is then late whenever a frame takes more work,
most of all when a finger lands: a GTK app works out its styles again, 27 ms of work at that clock. So labwc asks the
scheduler (`uclamp`) to treat the touched app's threads as if they needed 60 % of the fastest core
(`nix/mobile/labwc/touch-speed.patch`, `LABWC_TOUCH_SPEED_PERCENT`). It starts when the finger lands and is over within
0.1 to 0.2 s of the last movement, and at the latest 3 s after the last touch. Programs the app starts meanwhile don't get it.

Files on a Pixel 7a, eight swipes through a long list, two runs each, while the list moves. These runs asked for the 60 %
all the time, not only while something moved:

| | Pictures a second, of 90 | Late | Power |
|---|---|---|---|
| Before | 84.6, 84.5 | 4.3 %, 3.5 % | 2.52 W, 2.56 W |
| 60 % | 89.1, 88.5 | 1.1 %, 1.4 % | 2.60 W, 2.65 W |

## Before the kernel

Two parts of the bootloader's 22 s, from its own `androidboot.boottime`: 10 s is Google's warning that the bootloader is
unlocked, which has a fixed length, and 11 s is memory training.
