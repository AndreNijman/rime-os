# Android apps on the phone (`nix/mobile/android`)

`rime.android.enable` installs Waydroid, which runs Android in a container on the phone's own kernel. It is for apps
that have neither a Linux app nor a usable web client, games above all.

## Off until opened

Nothing starts at boot. Opening Waydroid asks D-Bus for `id.waydro.Container`, and D-Bus starts the container service.
The first time, Waydroid asks which Android image to download; choose GAPPS for Google Play. When Android goes idle
Waydroid freezes the container, so it uses memory but no CPU. **Stop Waydroid**, in the app icon's menu, ends it.

While the service runs, Rime's firewall answers address and name requests on Waydroid's own link (`waydroid0`) and on
no other. The rule is removed when the service stops.

## What will not work

Google does not certify Waydroid. An app can ask Google whether the device is certified and refuse to run, and banking,
government identity, payment and some streaming apps do. Rime ships nothing that falsifies the device's identity to get
past that. Google lets the owner of an uncertified device register it, which is what makes Google Play itself usable:
<https://docs.waydro.id/faq/google-play-certification>.

Tap to pay needs a certified device as well.

## State

The 7a kernel's configuration has binder, binderfs and the network options Waydroid needs. Android has not been started
on this system or on a phone.

`checks.aarch64-linux.mobile-android` proves that nothing starts it at boot, that D-Bus can, and that the unit's own
firewall commands open and close the link on Rime's real policy.
