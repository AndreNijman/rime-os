# Android apps on the phone (`nix/mobile/android`)

`rime.android.enable` installs Waydroid, which runs Android in a container on the phone's own kernel. It is for apps
that have neither a Linux app nor a usable web client, games above all.

It is a container, not an emulator. Android apps are compiled for ARM and the phone is ARM, so their code runs directly
on the processor and nothing is translated. What can make them slower than on Android is around the code: graphics,
video, and starting Android itself.

## Off until opened

Nothing starts at boot. Opening Waydroid asks D-Bus for `id.waydro.Container`, and D-Bus starts the container service.
The first time, Waydroid asks which Android image to download; choose GAPPS for Google Play. When Android goes idle
Waydroid freezes the container: it keeps its memory and gets no CPU time, so an app reopens without starting Android
again. A frozen Android receives no messages either. **Stop Waydroid**, in the app icon's menu, ends it.

While the service runs, Rime's firewall answers address and name requests on Waydroid's own link (`waydroid0`) and on
no other. The rule is removed when the service stops.

## Installing apps

Each installed app gets its own entry in the launcher and its own window. With a GAPPS image, install from Google Play.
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
that matches Rime's scale, OpenGL ES 3.1 and a window for each app. `[properties]` in `/var/lib/waydroid/waydroid.cfg`
wins over it.

**Video.** Android's image decodes video on the CPU only.

## What will not work

Google does not certify Waydroid. An app can ask Google whether the device is certified and refuse to run. Which ones
do varies, so a banking or government app has to be tried. Rime ships nothing that falsifies the device's identity to
get past that. Google lets the owner of an uncertified device register it, which is what makes Google Play itself
usable: <https://docs.waydro.id/faq/google-play-certification>.

Tap to pay needs a certified device.

## State

Android has not been started on this system or on a phone, so there is no speed or battery figure yet. The 7a kernel's
configuration has binder, binderfs and the network options Waydroid needs.

- `checks.aarch64-linux.mobile-android`: nothing starts it at boot, D-Bus can, the unit's own firewall commands open
  and close the link on Rime's real policy, and Rime's changes to Waydroid work, with stand-ins for Android.
- `checks.aarch64-linux.mobile-graphics`: Rime's OpenGL and Vulkan drivers accept the G710's id from a stand-in for the
  kernel driver. It does not show that they draw correctly on the real GPU.

To measure on the 7a: the renderer named by `eglinfo -B` and by Android (both must say Mali-G710), frame times while
scrolling against the same app on stock Android, the time from tap to window with Android stopped and frozen, CPU use
during a 1080p video, and battery drain overnight with Android stopped and frozen.
