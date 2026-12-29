# Web apps on the phone (`nix/mobile/web-apps`)

`rime.webApps.enable` installs services that have no Linux app for a phone as their own web clients. Each has a menu
entry and an icon, and opens in its own window without browser controls. `apps.nix` is the list, with the words the
drawer's search finds each one by; `rime.webApps.apps` narrows it.

## How it works

- **One browser.** All of them share one Chromium process and one profile, so signing in to Google once covers Gmail,
  Drive, Maps and YouTube, and there is one push connection to keep alive.
- **Phone layouts.** The launcher sends Chromium's user agent with the word `Mobile` added, as a phone's browser does.
  Instagram, Spotify, TikTok and YouTube answer with their phone layout. It does not claim to be Android, and passes no
  check it would otherwise fail.
- **Back.** The shell's back gesture sends Alt+Left, which is Chromium's own Back.
- **Notifications.** Each site asks for permission. Once one has a push subscription, `rime-web-app --background` keeps
  the browser and its push connection with the windows closed. On a phone where none has, the browser ends with its last
  window: on a Pixel 7a it held about 170 MB in the background for nothing (`push.nix`, shared with WhatsApp).
- **Protected playback.** `rime.webApps.drm` adds Google's Widevine module to every Chromium on the phone. It is the
  software level (L3): the hardware level is refused, and video services lower the resolution for that. The licence does
  not allow redistribution, so a published phone release cannot carry it (`nix/redistributable.nix`).

## Icons

Every app shows its service's own icon. Papirus has most of them. The rest are listed in `icons.nix` and fetched when the
package is built, each held to a checksum: they are the services' trademarks, so the repository holds no copy. They come
from public collections pinned to one version, except NetBank's and myGov's (their own sites) and Kindle's (its App
Store picture). If one of those three is moved or changed the build stops with its address, and `icons.nix` needs the
new one. The shell draws its own tile behind them.

WhatsApp has a package of its own, with its own profile and Chromium's unchanged user agent.

## What was seen

Every address was opened signed out at 432 x 888, the 7a's screen at scale 2.5, on x86-64 on 2026-12-28.

- Amazon, AliExpress and Google News stay wider than the screen and scroll sideways. They send a phone layout only to a
  browser that says it is Android.
- Claude and NetBank's sign-in page showed a robot check or an error to the test machine, so their layout was not seen.
- No service was seen signed in.

With every window closed, the browser used 50 ms of CPU time in 20 s and 260 MiB of memory in an x86-64 container. The
push connection could not be made there, so its cost is not in that figure.

## Checks

`checks.aarch64-linux.mobile-web-apps` runs the launcher for every app, validates the entries and icons, reads the
policy, and starts Widevine in the shipped Chromium. It has no network, so it cannot notice a service changing its page.
