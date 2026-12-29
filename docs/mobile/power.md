# Rime Mobile's battery (Pixel 7a, `lynx`)

`nix/mobile/power` holds the phone's sleep and power settings and the tools that measure them. Nothing here has run on
a 7a yet. Every current below was measured on a Pixel 7 or 7 Pro, which share the chip, and is only an estimate for
the 7a.

## The two kinds of sleep

| | What stops | Estimate |
| --- | --- | --- |
| `s2idle` | Programs and cores. The chip, its regulators and the memory stay up | 184 to 312 mA |
| `deep` | The firmware turns the chip off and keeps the memory in self-refresh | 32 to 50 mA |

The battery holds about 4400 mAh, so 200 mA empties it in 22 hours and 40 mA in 4 to 5 days. No other saving is that
large, so the rest of this page is about getting to `deep`.

`deep` needs the kernel's `gs201-sleep` driver. The driver refuses it until `gs201_sleep.deep_tries` allows a number
of tries, so nothing can start one by accident.

## Settings

Always on: `s2idle` as the only automatic sleep, no hibernation, the Power key left to the shell, Wi-Fi power saving,
and fewer periodic wake-ups for write-back, statistics, log rotation and the storage notice.

Wi-Fi power saving is off on Rime's PCs because of the laptop's MT7925, and on for the phone. Measured on the 7a, joined
to a network and idle with the screen off: being joined costs about 29 mA in place of about 100, or 0.25 to 0.3 W less.
A ping to the router takes 22 ms on average in place of 4, with none lost. Not measured after a sleep yet.

Off until the 7a has proven them:

- `rime.phone.sleep.enable`: sleep by itself while the screen is off. The shell tells logind that the session is idle
  (`SetIdleHint`), and logind sleeps `delay` seconds later, and again after each wake that wasn't a person.
  A phone without a screen session (booting, or after a shell crash) stays awake.
- `rime.phone.sleep.wakeForPush`: let messages through. The Wi-Fi chip wakes the phone for frames from TCP port 5228,
  Google's push service, and the phone wakes every `pushInterval` minutes so that the connection isn't dropped. Mobile
  data has no such path yet.

With `sleep.enable`, the phone also stays awake while

- it charges. Nothing watches the battery's temperature during sleep, and sleep would cut SSH over the cable. A cable
  that goes in during a sleep is noticed at the next wake
- sound plays or is recorded, over Bluetooth too. A program that keeps a silent stream open counts
- automatic sleep is switched off

A program that must run with the screen off for another reason (a call, navigation, an update) holds a block inhibitor
for `sleep`, as `systemd-inhibit --what=sleep` does. One for `idle` works too, but it also keeps a lit screen on.

`rime-power sleep` tells whether automatic sleep is on and why not; `rime-power sleep off` and `on` switch it, as root.
Off lasts over a restart. The phone switches it off itself

- when it died asleep: a mark written before each sleep is still there at the next start. A battery at 5% or less
  doesn't count
- until the next restart, after five sleeps in a row that failed

The watchdog doesn't run during sleep. A phone that doesn't wake needs its Power key held for about 30 seconds.

## Charging

`nix/mobile/power/charging.nix` tells the charger's driver to stay on, at 500 mA and only between 0 and 55 °C. Without
that, the driver turns charging off when it loads and the phone drains on the cable. 500 mA is what an
ordinary USB 2 port can give, so charging is slow while the screen is on. The driver takes at most 900 mA this way.

The chip also cuts the USB data lines when the cable leaves. `rime-usb-data` connects them again when power returns, so
that SSH over the cable survives a replug. Only the step from no power to power starts it: with the screen on, the phone
takes all 500 mA, and the charger's driver then sends several events a second.

## Measuring

`rime-power snapshot` prints the gauge and the sleep counters. `rime-power measure awake|s2idle|deep [minutes]` prints
the average current from the gauge's charge counter and adds it to `/var/lib/rime-power/log.tsv`. Take the cable out
and start it from the phone or over Wi-Fi. Use 30 minutes or more for a figure to keep: the charge counter moves in
steps. Compare two kernels or settings only from runs of the same length, with the same radios on.

## The first firmware sleeps

Each step starts only when the one before it passed. A phone that doesn't come back needs a person to hold Power for
about 30 seconds, which resets it through the main power chip. So have somebody beside it for steps 1 to 6.

Before starting: the radio partitions are backed up and the backup is verified, the battery is above 50%, and the
kernel holds `gs201-sleep`.

Slot B starts only three times after `fastboot --set-active=b`, because nothing marks it successful yet. Every restart
below uses one, so answer the script after each sleep, and set the slot active again in fastboot before the third. Don't use
`reboot` in the rescue shell: it hangs on this chip. To leave, hold Volume Down and Power.

1. Start the rescue ramdisk from RAM, and open its shell over USB. Nothing is mounted there, so a hang can't damage
   a file system. Check `grep '^/dev/' /proc/mounts` prints nothing.
2. Write `nix/mobile/power/rescue-sleep.sh` to `/run/rescue-sleep.sh`, and run `sh /run/rescue-sleep.sh s2idle 60`.
   The phone must wake after a minute. This proves the clock's alarm, which every later step relies on. Answer with
   `echo > /run/awake`. The script stops the display controller first, so the screen holds its last picture from here
   on. That is expected, and lasts until the next start.
3. Run `sh /run/rescue-sleep.sh deep 60`. Three outcomes:
   - The shell comes back, or the phone restarts by itself about three minutes after the start: it woke. Read
     `dmesg | grep sleep` where there is a shell.
   - `refused` in the log: the kernel turned it down before anything stopped. The line before it says why.
   - Nothing for five minutes: it didn't wake, or it woke and the restart hung. Hold Power. Keep what
     `/sys/fs/pstore` has after the restart, which can tell the two apart.
   If it never wakes, add `initcall_blacklist=max77759_i2c_driver_init,max77759_nvmem_driver_init` to the kernel
   command line and try once more. That leaves out the charging chip's driver, the one part that starts by itself in
   rescue and isn't needed there.
4. Read the counters. `sleeps` must have gone up by one; `turned_down` going up means that the firmware found a wake
   source pending and never slept. `mif_downs` going up means that the memory went to self-refresh. Without that
   the current stays high, and `mif_request` says which part of the chip still asks for it.
5. Repeat step 3 ten times, then once for 600 seconds.
6. Repeat step 3 with 600 seconds, and press Power after one minute. The phone must wake early.
7. Start the whole system with the display off and Wi-Fi unloaded, and run `rime-power measure deep 5`. Storage is
   mounted from here on. The storage controller, PCIe and the pins' power-down states each need kernel work first, so
   this step waits for those patches.
8. Check that an alarm still rings: set a two minute timer in Rime Clock and sleep. Do this once with `s2idle` on the
   first full start, and again here with `deep`.
9. Add Wi-Fi, then the display, then the modem, one at a time, with a 30 minute measurement after each.

`deep` becomes the automatic sleep only after 100 sleeps in a row with everything on, a clean file system check and
working Wi-Fi, touch, sound and calls after them.
