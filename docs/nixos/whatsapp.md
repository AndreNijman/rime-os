# WhatsApp on the phone (`nix/mobile/whatsapp`)

`rime.whatsapp.enable` installs WhatsApp's own web client, run by Chromium in its own window and profile. Rime links
to an account that stays registered on another phone, as one of WhatsApp's four linked devices.

## Why this route

| Route | Decision |
| --- | --- |
| WhatsApp Web in Chromium | Used. It is WhatsApp's own client, so nothing imitates one. Calls need Chromium: WebKitGTK is commonly built without WebRTC, and the page offers calls with the window closed to Chromium browsers only |
| The Android app under Waydroid | To be tried first, linked as a second phone ("Link as companion device"). Several people with phones that Google has not certified report that WhatsApp refused the link, and Rime does nothing to pass for a certified one. Its messages arrive while Android is paused ([android-apps.md](android-apps.md#messages-while-it-is-paused)). If WhatsApp refuses it, the web client is the way |
| A native client on whatsmeow or Baileys | Not used. WhatsApp's help pages say linking to an unofficial client breaks its terms and can get the account banned |

Rime changes how the page is laid out and nothing else. It sends Chromium's real user agent, switches on none of
WhatsApp's hidden features, and does not read or automate messages. Keep it that way: each of those is what gets an
account flagged. A layout extension is still not something WhatsApp has approved.

## What a linked device cannot do

- The registered phone must come online now and then, or WhatsApp logs its linked devices out.
- WhatsApp lists live location and broadcast lists as missing on linked devices.
- Backups are made by the registered phone.
- WhatsApp switches features on per account, web calls and call alerts with the window closed among them.

## The parts

- `package.nix`: the launcher. `rime-whatsapp` opens the window. `rime-whatsapp --background` starts Chromium with no
  window, and does nothing on a phone where WhatsApp has no push subscription yet.
- `default.nix`: Chromium policy (background mode; notifications, microphone and camera for WhatsApp's address only)
  and the user service that runs `--background` in a graphical session.
- `inhibit-bridge.c`: while a call is connected or a page plays sound, Chromium asks
  `org.freedesktop.PowerManagement` to stay awake. The phone has no such service, so this one answers and holds a logind
  `idle` block inhibitor until Chromium lets go or leaves the bus.
- `extension/phone.css`: below 748 px, one pane at a time with the navigation along the bottom.
- `extension/back.js`: a back button in an open chat. It and the shell's back gesture (Alt+Left) press Escape, which is
  WhatsApp's shortcut for closing a chat.

`phone.css` selects WhatsApp's ids and `data-testid` values. If WhatsApp renames one, the page falls back towards its
wide layout until the rule is corrected.

## Notifications and power

With the window open or in the background, the page shows its own notifications. With it closed, Chromium holds one
push connection to Google and wakes WhatsApp's service worker when something arrives. Turn on background sync in
WhatsApp's notification settings for that. What WhatsApp shows from a closed window has not been seen with an account.

Measured on an x86 container at 1080 x 2400, not linked, 40 s after closing the window: 10 ms of CPU time in 20 s and
under one wake-up a second. The push connection could not be made there, so its cost is not in that figure.

A call rung while the window is closed is only a notification, so nothing holds the phone awake for it until the app is
opened and the call is answered.

A suspended phone gets nothing unless its modem or Wi-Fi may wake it for that connection.

## Checks

`checks.aarch64-linux.mobile-whatsapp` runs the launcher, reads the policy and drives the layout by touch at 432 x 888
on a stand-in page, then requires the same page to fail without the
extension. It also connects a call in Chromium against a stand-in for logind. It has no account and no network, so it
cannot notice WhatsApp changing its page.
