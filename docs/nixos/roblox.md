# Roblox on the phone (`nix/mobile/roblox`)

`rime.roblox.enable` installs a launcher and a cut-down [Cordial](https://github.com/luohoa97/cordial)
(GPL-3.0-or-later), which loads Roblox's own Android app on Linux. The app is compiled for ARM and so is the phone:
its code runs directly on the processor, with Cordial standing in for the parts of Android it calls.

**Use a spare Roblox account.** Roblox doesn't support this way of playing and may ban an account for it. What Rime
leaves out makes that less likely. It rules nothing out.

## Setting it up

Rime ships no Roblox code and downloads none. The first launch asks for a copy of the Android app, from a phone that
has it from Google Play. Either of these works:

- One exported file (`.apks`, `.xapk`, or an APK that holds everything).
- `base.apk`, with `split_config.arm64_v8a.apk` in the same folder. `adb shell pm path com.roblox.client` lists them
  and `adb pull` copies them.

The launcher checks the signature against Roblox's certificate and refuses anything else. When Roblox asks for an
update, add the newer app with `rime-roblox import FILE`. `roblox://` links and the website's Play button open it too.

## What is left out, and why

Roblox staff have said a compatibility layer is within the terms if it doesn't hand out Roblox's code, change the
client or its assets, or enable things the terms forbid. So `cut-down.patch` and the package remove what Cordial offers
beyond running the app:

| Left out | In Cordial |
| --- | --- |
| FastFlags | Its own defaults, a user file and plugins can override Roblox's settings. Here none do, `FFlagUserLaunchedWithBloxstrap` included |
| Replaced assets | A folder or a plugin can stand in for Roblox's files |
| Plugins | None are started |
| Other device identities | It can call itself an Android tablet, a Windows PC or a Quest. Here it is always "Cordial" |
| Old versions | The launcher keeps the newest version added and no other |
| Several accounts at once | One profile, one client at a time |
| Downloads from a mirror | Its launcher, which has them, isn't built |
| Test variables | Every `CORDIAL_*` variable but four harmless ones is cleared at start |

Two things are not as on a phone, both Cordial's own. It tells Roblox its system is at Android 13's level, because the
app refuses Vulkan below that. And Roblox's reports through the Android side of the app (a session report and a Google
Analytics event) go nowhere, as there is no such side here. The engine's own reporting isn't touched.

## State

Roblox has not been started with this build, on a phone or anywhere else. `checks.aarch64-linux.mobile-roblox` covers
the launcher and the refusals with apps the check makes itself. Still to find out on the 7a: whether it opens, touch
and the on-screen keyboard, sound, frame rate, and battery use.
