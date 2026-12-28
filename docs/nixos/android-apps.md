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

## Installing apps

Each installed app gets its own entry in the launcher and its own window. Android's own calculator, clock, phone and the
like stay out of the list, because Rime has its own. **Android Settings** is there. With a GAPPS image, install from
Google Play.
Otherwise open an APK file: Rime asks before installing it, starts Android if it is off, and says whether the app
arrived. Android does not report why it refuses a file. Apps handed out as several APKs in one archive (`.xapk`,
`.apkm`) are not supported.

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
small window with a title bar. With `false` each app still has its own window, but fills the screen. Android's status and navigation bars are
hidden, since Rime has a status bar and a swipe for back. `persist.waydroid.use_subsurface` hands an app's picture to
the compositor without first copying it into a picture of Android's whole screen.

**Video.** Android's image decodes video on the CPU only.

## What will not work

Google does not certify Waydroid. An app can ask Google whether the device is certified and refuse to run. Which ones
do varies, so a banking or government app has to be tried. Rime ships nothing that falsifies the device's identity to
get past that. Google lets the owner of an uncertified device register it, which is what makes Google Play itself
usable: <https://docs.waydro.id/faq/google-play-certification>.

Tap to pay needs a certified device.

## State

Android first ran on a Pixel 7a on 29 December 2026: started in 25 seconds, drawn by the GPU (Mali-G710, Panfrost), Settings
opening in 355 ms by Android's own count. That was in desktop mode. The phone mode and the pausing above have not run on a phone
yet, and there is no battery figure.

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
