# What the phone does with its memory

A Pixel 7a has 8 GB, of which Linux gets 7,466 MB. Measured on the phone with no app open: programs hold 1,275 MB, counted
so that shared pages count once, and 5,793 MB are available. With Files, Firefox and an empty web app open: 2,168 and 4,989.

## The largest parts, before

| MB | What | Now |
|---|---|---|
| 349 | the shell, 150 of it empty | 2 MB pages only where a program asks for them |
| 343 | two Chromiums with no window, for notifications | run only where a site has a push subscription |
| 448 | in 2 MB pages, over all programs (part of the figures above and below) | as for the shell |
| 48 | labwc | |

The graphics chip holds another 118 MB for the shell. 32 of them were Qt's store for small pictures, which it makes as large as
the screen, once for each window that shows one. `QSG_ATLAS_WIDTH` and `QSG_ATLAS_HEIGHT` make it 8 MB, for every Qt Quick
app. On a PC, where the processor's memory holds it, the shell takes 22 MB less.

On a PC the shell starts with 187 MB instead of 254 without the 2 MB pages, and GNOME's calculator opens in the same time
with and without. On the phone a paused Android holds
786 MB instead of 1,224 and starts and opens no slower (three openings each).

## When it runs out

1. Linux packs what was not used lately into compressed memory (`nix/mobile/start/swap.nix`). `vm.swappiness` is 100: that is
   quicker than reading a program's file from storage again.
2. A paused Android is squeezed, then stopped, by its own service.
3. With programs waiting for memory and less than 500 MB available, `rime-memory` closes the app that was left longest, if it is not at work. It asks
   first, and ends it after two seconds. The kernel wakes it, so it costs nothing while there is enough.
4. The kernel's own killer is the last resort. It goes by the same marks.

labwc makes the marks (`nix/mobile/labwc/last-used.patch`): `oom_score_adj` is 200 for the app in front, 400 for the one
before it, and 50 more for each older one. The shell has 0 and the user's services 100, so they stay until the apps are gone.
Android's windows get no mark, nor does a program with a bar, a home screen or a lock: that is the shell, and Settings is
one of its windows. A helper inherits a mark from the app that starts it; `rime-memory` counts it as part of that app.
labwc also lists the apps in `$XDG_RUNTIME_DIR/rime-mobile/last-used`, the one in front first.

## Apps at work

`rime-memory` leaves an app alone while it

- plays or records sound, or is in a call (`nix/mobile/memory/who.sh` asks PipeWire),
- holds off sleep, shutdown or the dark screen (a `block` inhibitor of logind),
- uses a quarter of a processor core or more, or has written 1 MB or more in the last 0.4 seconds.

An app that saves or exports something should hold a `sleep` inhibitor for that time: the last test can miss a slow part.

If only such apps are left, one of them goes, and only under 250 MB: first one that plays, then one that works, then one that
saves, then one that records. The app in front and the shell are never closed by it.

For each app it closes, `$XDG_RUNTIME_DIR/rime-mobile/closed-for-memory` gets a line with the app and what it was doing
(`idle`, `playing`, `working`, `saving` or `recording`). It is there for the shell, to keep the app's card and to say so when
the app was not idle.

`cat /proc/PID/oom_score_adj` shows a mark, `journalctl -u rime-memory` what was closed.
