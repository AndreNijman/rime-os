# Android apps on the phone (`nix/mobile/android`)

`rime.android.enable` installs Waydroid, which runs Android in a container on the phone's own kernel. It is for apps
that have neither a Linux app nor a usable web client, games above all.

It is a container, not an emulator. Android apps are compiled for ARM and the phone is ARM, so their code runs directly
on the processor and nothing is translated. What can make them slower than on Android is around the code: graphics,
video, and starting Android itself.

## Off until opened

Nothing starts at boot. Opening Waydroid asks D-Bus for `id.waydro.Container`, and D-Bus starts the container service.
The first time, Waydroid asks which Android image to download; choose GAPPS for Google Play. **Stop Waydroid**, in the app
icon's menu, ends it.

While the service runs, Rime's firewall answers address and name requests on Waydroid's own link (`waydroid0`) and on
no other. The rule is removed when the service stops.

## Paused when nobody uses it

`rime-android-rest` freezes Android 5 seconds after its last window closes, and 15 seconds after you go home or the screen
turns off with an app still open. A frozen Android keeps its memory and gets no CPU time, and going back to the app wakes
it.

An app that works in the background keeps Android awake if it shows a lasting notice, which Android requires for playing
music, recording a trip or a Play Store download. So does an APK that is being installed.

Waydroid's own pause is off. It waited 126 seconds after the last app closed on the 7a, never came while an app was open,
and does not ask what an app does in the background.

Rime's shell says which app is in front, in `$XDG_RUNTIME_DIR/rime-mobile/front`. With a shell that does not write that
file, an open Android window keeps Android awake.

## Memory while it is paused

A frozen program keeps all of its memory. On the 7a a paused Android takes about 1.8 GB from the phone, 1.2 GB of it its
programs' own memory (1.4 GB and 0.8 GB when the kernel gives out 2 MB pages only on request). So `rime_memory.py` gives it up in three steps:

- After a minute, three quarters of Android's own memory go into the phone's compressed swap, coldest first. That is done in
  small parts, and a tap comes through in between. What the app then needs comes back page by page. On the 7a that takes
  about 4 s of one core after a start and little later on, and the next app opens as fast as before. Of more than about 85 %,
  70 to 110 MB came back at every opening.
- When programs have to wait for memory and less than 1000 MB is to be had, the rest follows. If that leaves less than 750 MB,
  Android is stopped. An app of Rime's that is open never goes before it.
- Paused for an hour with no app open, Android is stopped, unless an app that receives messages is installed. The next app
  then starts it again.

An Android that is in use, or works in the background, is left alone.

Even squeezed, Android costs the phone about 1 GB: compressed memory, the kernel's part, and window pictures, which can't be
swapped. That is why nothing starts it before an app needs it.

## Messages while it is paused

`rime.android.messages` names the apps whose messages and calls have to arrive anyway; WhatsApp is in it. With one of them
installed:

- Android starts with the phone, without opening a window, and is paused like any other time.
- Google's push service holds one TCP connection to Android. The kernel keeps it open while Android is frozen, answers for
  it and stores what arrives. `rime_push.py` has the kernel watch for that data and thaws Android for 15 seconds, enough to
  fetch the message and show it. Nothing polls.
- Every 19 minutes Android wakes for 5 seconds, so that Google Play services can keep that connection open.
- The phone may not sleep while Android is awake for this, or while a call or a recorded trip runs (a logind `sleep`
  inhibitor).
- Waydroid passes Android's notifications to Rime. A tap on one wakes Android first.

Once one such app is there, other Android apps' messages wake it too: they share the connection. Without Google Play services
there is no such connection, and nothing arrives while Android is paused. Google also offers port 443 to networks that
block 5228 to 5230. That is not watched, because any app uses it.

## When Android loses its screen

On 29 December 2026 the 7a's Android stopped showing windows until it was stopped and started. The program that draws
Android's windows had asked Rime for a picture of an impossible size, and a compositor ends the connection for that. When
another app comes to the front, Waydroid copies the picture of the app behind it, through a pointer it has just freed.
`hwcomposer.rime.so` (`nix/mobile/android/hwc`) leaves that copy out: Rime keeps the last picture of every window anyway.

Should Android lose its screen for another reason, `rime-android-rest` starts Android again and opens the app that was in
front. It finds out when that app's window goes, or 3 seconds after a tap that brought no window, by whether Android's
drawing programs are newer than the rest of it. The app's opening card is up meanwhile. If you have gone on to something
else, nothing opens. While an app is at work in the background Android isn't started again, because that would end a trip
being recorded; it says so instead. A second time within 5 minutes, it only stops Android.

The first app you open also starts Android, and its opening card stays up until its window is there, for 45 seconds at most.
Android starts in the background for that. Otherwise Waydroid shows Android's whole screen as a window called "Waydroid",
which the shell would take for the app.

## Battery

Android shows the phone's own level, temperature and charging state. Waydroid's battery service is Android's ordinary one,
which reads `/sys/class/power_supply` and hears of each change from the kernel, except that it ends every reading by
writing the same values over it: 85 %, charging. Each time Android starts, `battery.py` lays a copy without that last step
over the image's own. It leaves an image alone that it does not recognise, and a machine without a battery keeps the 85 %.

Nothing polls, and a change of level does not wake a paused Android. When Android wakes for another reason,
`rime-android-rest` has the kernel announce the battery once more, because the gauge is silent while the phone sleeps.

## Installing apps

Each installed app gets its own entry in the launcher and its own window. Android's own calculator, clock, phone and the
like stay out of the list, because Rime has its own. **Android Settings** is there. With a GAPPS image, install from
Google Play.
Otherwise open an APK file: Rime asks before installing it, starts Android if it is off, and says whether the app
arrived.

`rime-android-pm` does the work for Rime's own screens and for scripts. It runs as the phone's user, starts or wakes
Android when it has to, and keeps it from pausing until it is done. The last line it prints is the answer, in JSON:
`{"ok": true, ...}`, or `{"ok": false, "code": ..., "detail": ...}` with exit code 1. Lines before that are progress
(`{"step": "starting"}`, `"copying"` with `percent`, `"installing"`).

| Command | Answer |
| --- | --- |
| `facts` | `state` (`not-set-up`, `off`, `paused`, `awake`), `sdk`, `abis`. Never wakes Android. The last two are `null` until the first `list` or install |
| `list` | `apps`: `package`, `name`, `versionCode`, `versionName`, `system`, and for installed apps `signers`, the SHA-256 of each signing certificate (empty for an app with only the old JAR signature). Wakes Android only when its apps have changed; with Android off it is the last known list |
| `install [--replace] FILE...` | `package`, and `launcher`: whether it has an icon. Several files are the parts of one app. Without `--replace` an app that is there already is refused |
| `remove PACKAGE` | `package`. Android's own apps are refused |
| `play-id` | `id`, the number that Google's page for uncertified devices asks for |

`code` is Android's own (`INSTALL_FAILED_...`, `INSTALL_PARSE_FAILED_...`, `DELETE_FAILED_...`), or one of `NOT_SET_UP`,
`START_FAILED`, `NO_ANSWER`, `NO_SPACE`, `BAD_FILE`, `NOT_ALLOWED`, `NOT_INSTALLED`, `NO_ID_YET` and `BAD_REQUEST`.

Only root can run Android's package manager, so root's half is a service that systemd starts for each request, on a socket
that only the phone's user can open. It is given the files' bytes, never a path.

## Speed

**Graphics.** Mesa's Mali driver keeps a table of GPU models and refuses one that is not in it. Neither nixpkgs' Mesa
nor the one inside Android's image lists the 7a's Mali-G710, so without a fix both would leave drawing to the CPU, or
fail. Mesa's main branch has since added the model, with the values of the Mali-G610, the same design with fewer cores.

- Rime's own Mesa gets that entry as a patch (`nix/mobile/graphics`), and is built with only the drivers a phone or its
  test VM can use.
- The kernel's `panthor` driver needs Arm's firmware for the GPU. The phone gets that one file from linux-firmware.
- Android's Mesa is compiled into the downloaded image. After Waydroid has checked the download, `mali_g710.py` turns
  the image's G610 entry into the G710's: a product number and a name, in four drivers, eight bytes in all. It does the
  same after an update, and leaves an image alone that already knows the GPU or that it does not recognise.
- Waydroid did not know that GPUs driven by `panthor` have a Vulkan driver, so Android would have had none.
  `waydroid.patch` adds it.

**Settings.** `/etc/rime/android.prop` holds the phone's settings for Android, applied each time it starts: a density
that matches Rime's scale, OpenGL ES 3.1, and Android as a phone rather than a desktop. `[properties]` in
`/var/lib/waydroid/waydroid.cfg` wins over it.

**Windows.** `persist.waydroid.multi_windows` stays `false`. `true` is Waydroid's desktop mode, where every app floats in a
small window with a title bar. With `false` each app still has its own window, but fills the screen. Android's status
and navigation bars are hidden, since Rime has a status bar and a swipe for back. `persist.waydroid.use_subsurface` hands an app's picture to
the compositor without first copying it into a picture of Android's whole screen.

**Video.** Android's image decodes video on the CPU only.

## What will not work

Google does not certify Waydroid. An app can ask Google whether the device is certified and refuse to run. Which ones
do varies, so a banking or government app has to be tried. Rime ships nothing that falsifies the device's identity to
get past that. Google lets the owner of an uncertified device register it, which is what makes Google Play itself
usable: <https://docs.waydro.id/faq/google-play-certification>.

Tap to pay needs a certified device.

## State

Measured on a Pixel 7a on 29 December 2026, with full-screen apps drawn by the GPU (Mali-G710, Panfrost):

- Android starts in 15 seconds.
- Android's calculator is drawn 693 ms after the tap, or 616 ms with Android frozen. Rime's own calculator takes 683 ms.
- Scrolling Android Settings runs at 86 frames a second on the 90 Hz screen, with 3 % of frames late.
- Android freezes 6 seconds after its last app closes, 17 seconds after going home, and never under an open app. It is awake
  again in 162 ms.

- With `hwcomposer.rime.so`, 40 app openings in a row came to the front, and Android's drawing programs ran on.

There is no battery figure yet. Starting Android behind the app's own card, bringing the app back after a lost screen, and
the phone's own battery level in Android have not run on a phone.

- Messages, calls, notifications, sound and the microphone through Android have not been tried on a phone.
- `checks.aarch64-linux.mobile-android`: nothing starts it at boot, D-Bus can, the unit's own firewall commands open
  and close the link on Rime's real policy, Rime's changes to Waydroid work, and Android is paused and woken when it
  should be. A stopped process with a real TCP connection gets its message through the real packet filter. Android itself is
  a stand-in.
- `checks.aarch64-linux.mobile-graphics`: Rime's OpenGL and Vulkan drivers accept the G710's id from a stand-in for the
  kernel driver. It does not show that they draw correctly on the real GPU.

To measure on the 7a: the renderer named by `eglinfo -B` and by Android (both must say Mali-G710), frame times while
scrolling against the same app on stock Android, the time from tap to window with Android stopped and frozen, CPU use
during a 1080p video, and battery drain overnight with Android stopped and frozen.
