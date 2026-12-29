# Rime Clock (`nix/mobile/clock`)

Alarms and timers, on the phone and on every desktop. Each machine keeps its own list. `rime-clock` is a small service that keeps the list, rings, and wakes a sleeping phone.
The Clock app and the card with Snooze and Stop are in rime-shell (`app-clock.qml`, `src/mobile/AlarmCard.qml`); the
watch has its own copy ([Rime Watch](watch.md)).

**An alarm has not yet woken a real phone.** Until one has, don't rely on it to get you up.

## Why not GNOME Clocks

It rings only while it is open, does not wake the phone, and reads its settings once, so nothing else can add to them.

## How it rings

- One timer, `CLOCK_REALTIME_ALARM`, set for the next thing due. The kernel puts that into the clock chip when the
  phone sleeps. systemd gives the service `CAP_WAKE_ALARM` for it and nothing else.
- The sound is played by the service, so it rings with the shell gone. It starts quiet, gets louder, and starts again
  if it dies. The volume goes back to where it was.
- A critical notification that stays until it is dealt with, with Snooze and Stop. Throwing it away stops the alarm.
  The hint `x-rime-key: rime-clock` lets the shell show its own card instead, and keeps it off the watch.
- It holds off sleep while it rings. After 5 minutes with no answer it falls silent and leaves "Missed".
- Snooze is 10 minutes for an alarm and 1 minute for a timer.
- An alarm keeps its time on the wall when the time zone changes. A clock set past an alarm rings it.

On a desktop the same notification is all there is to press. A PC asleep is woken by its clock too, where its firmware
allows it; that has not been tried.

It does not ring when the phone is switched off. The 7a may be able to start itself for an alarm; nobody has looked.

## The same list on the watch

Each device holds the whole list and rings by itself, so an alarm rings on both, on either alone, and while they are
apart. Every item says when it was last changed and the later change wins. Stopping is a change, which is how it stops
on both. Removed items are remembered for 30 days, so a device that was away does not bring them back. The rules are
in `src/model.rs` and the watch's `Clock.kt`, and both are tested against `vectors.json`. They need clocks that agree:
a change dated more than ten minutes ahead counts as ten minutes ahead.

## The socket

`$XDG_RUNTIME_DIR/rime-clock.sock`, one JSON object per line, any number of programs. Times are Unix milliseconds.
The list is in `~/.local/share/rime/clock.json`.

| To the service | |
| --- | --- |
| `{"t":"alarm","id","hour","minute","days","label"}` | A new alarm, or with an `id` a changed one. `days`: bit 0 is Monday, 0 rings once |
| `{"t":"timer","length","label"}` | Starts it |
| `{"t":"on","id","on"}` | Alarm on or off, timer running or paused |
| `{"t":"remove","id"}`, `{"t":"stop"}`, `{"t":"snooze"}` | The last two are for everything ringing |
| `{"t":"clock","items":[…]}` | Another device's list, to merge |

It answers `{"t":"clock","items":[…],"ringing":[ids]}` at once and on every change, and `{"t":"refused","why"}` when
something could not be done.

In a terminal: `rime-clock` lists, `rime-clock alarm 7:30 mon-fri Work`, `rime-clock timer 10m Eggs`, `stop`,
`snooze`, `on|off|remove ID`.

## What has been checked

`mobile-clock`, in a virtual machine: ringing before there is a desktop, the buttons, the volume, dismissing, a zone
change, a restart, a clock set forward, nobody answering, and on ARM waking from suspend. QEMU's PC cannot wake that
way, so there it only checks the kind of timer. `mobile-watch` checks the list between phone and a stand-in watch.
Not checked: the 7a's clock chip, its speaker, and deep sleep.
