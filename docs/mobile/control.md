# Driving and testing a Rime phone over USB

`rime-phone` runs on the computer the phone is plugged in to. It takes pictures, touches the screen, presses keys,
restarts the phone, gets it out of trouble and checks it from end to end. It is for development.

```
nix run path:.#rime-phone -- state
nix run path:.#rime-phone -- shot screen.png
nix run path:.#rime-phone -- swipe 540 1300 540 600
nix run path:.#rime-phone -- check
```

It logs in over ssh on the cable and sends its other half (`nix/mobile/control/agent.py`) along each time. **No phone
image contains any of it**, so nothing here changes what a normal Rime phone allows. The computer needs an address in
`172.16.42.0/24` on the phone's network interface, and that interface is new after every restart of the phone. So
`rime-phone` looks before each login, and gives it `172.16.42.2` with `sudo -n` when it has none, taking that one
interface away from NetworkManager until the cable is next unplugged. `--host`, `--user` and `--identity`, or
`RIME_PHONE_HOST`, `RIME_PHONE_USER` and `RIME_PHONE_IDENTITY`, say which phone, account and key.

## What needs root, and how it gets it

Pictures, touch, the side keys, waking and `check` work as the phone's own user. Typing, unlocking, restarting and the
crash tools need root, set up once:

```
rime-phone pair --key ~/.ssh/KEY.pub     # standard input or a prompt, where sudo wants the PIN
rime-phone unpair
```

Rime's administrators use `sudo` without a password (`rime.security.passwordlessSudo`), so on a phone with the default
`pair` asks for nothing. Where that is off it hands the PIN to `sudo` and keeps it nowhere. It adds the key to root's `authorized_keys` for logins
from the cable's network only. A phone nobody paired has no such key. **A paired computer can open the lock screen and
read everything on the phone**, so unpair a phone before it holds anything private.

`unlock` never learns the PIN. For the moment of one key press it puts rules in place of `/etc/pam.d/system-auth` that
accept anything, asks the lock screen, and puts the real ones back. A timer on the phone does that after 20 s if the
program dies. Only root can do this, and root always could.

## Commands

| Command | What it does |
| --- | --- |
| `state` | what is on the cable: Rime, fastboot, or nothing; and what the shell shows |
| `shot FILE` | wakes the phone and takes a picture. `--driver` reads it from the display driver, for a hung compositor |
| `tap X Y`, `swipe X1 Y1 X2 Y2`, `pinch X Y FROM TO` | in screen pixels; `--ms`, `--hold`, and `--frames` to time the frames it causes |
| `gesture` | any number of fingers, as JSON on standard input: for each finger, its `[ms, x, y]` points |
| `key NAME`, `type TEXT` | the side keys, or a keyboard that exists while it types |
| `forget` | takes the phone's new login key after a new root image, which changes it |
| `wake`, `lock`, `unlock`, `stay-awake [SECONDS]` | |
| `run -- PROGRAM …` | a program in the phone's session; `--root` for root |
| `restart` | through fastboot, which gives slot B its three starts back |
| `fastboot` | stops there |
| `flash-boot SET` | writes slot B's five boot images from a set or a rescue set and starts them. Nothing else can be written, and only to a 7a |
| `arm` | until the next start, restarts by itself 10 s after a panic, or when the system hangs for 30 s |
| `guard SECONDS` | restarts the phone unless called again with 0. For a test that may cut the link |
| `crash panic`, `crash watchdog` | on purpose, to see that it comes back |
| `crashlog` | the kernel's last words, and the log of the start before |
| `check` | all of it, with a report |

Touch and the side keys are written to the phone's own input devices, so everything from the kernel up handles them as
a finger's: evdev, libinput, labwc and the app. The panel's own sensing is the one part left out.

Frame times come from the display driver: a compositor shows another buffer for each frame, and this notes when the
buffer changes. That is what reached the screen, whatever drew it.

## The check

`rime-phone check` writes `~/rime-phone/check-DATE/report.md`, its pictures and the phone's readings, in a folder only
you can open. It refuses a folder inside a git repository. Its words mean:

- **works**: it was tried, and the phone's own report of the result was right;
- **present**: a driver found the part, and nothing was tried;
- **missing**: this kernel or image has no driver or firmware for it;
- **even**: on the cable the battery neither fills nor empties by much;
- **slow**: it worked at the second try only;
- **BROKEN**: it was tried and failed. The command then ends with 1.

`--sleep` also puts the phone to sleep for 20 s, which drops the link for a while.

## When it goes wrong

| State | What gets it back |
| --- | --- |
| Shell or compositor hung | `shot --driver` shows it, `restart` ends it |
| Whole system hung, `arm` on | the hardware watchdog, after 30 s |
| Kernel panic, `arm` on | itself, after 10 s; then `crashlog` |
| Rime does not start | its ramdisk stops in a rescue shell on the USB serial port; `fastboot` gets out of there where the image has `reboot-to` |
| A hang before systemd, or with `arm` off | a person: hold Power and Volume Down |

`crash` and `state` give the bootloader's reason for the start. On the 7a that is `reboot` after a restart asked for, and
`reboot,uvlo,pmic,if` after a hang or a panic. The first real tests (2026-12-28) came back in 106 s and 85 s, but kept no
kernel log: the console record held the bootloader's log alone, and `crash` says so.

Each start by itself spends one of slot B's three. When none are left the bootloader starts slot A. `restart` renews
them.

## What a cable can't do

- **Hold Power on a phone that is hung or dead.** A cheap solenoid or servo over the Power and Volume Down keys can.
- **See the light, the colours or a dead strip of panel.** A picture is what the panel is sent. A webcam on the screen
  can.
- **Feel a finger.** Touch is tested from the kernel up. A person's one swipe, or a stylus on a servo, does the rest.
- **Hear sound quality.** Playing a tone and recording it with the phone's own microphone shows that both work, no more.
- **Pull the cable.** Battery use and a replug need it out. A USB hub whose ports can lose power does that
  (`uhubctl` lists which can).

## What has been verified

`checks.mobile-control` runs all of this against Rime's phone system in a virtual machine with a touchscreen, a display
and a watchdog, except fastboot, the rescue shell and sleep. `checks.mobile-control-refuses` holds the fastboot half to its limits
with a stand-in. Neither says how the 7a itself behaves.
