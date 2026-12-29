# Rime Watch (`nix/mobile/watch`, `android/watch`)

Joins a Wear OS watch to a phone running Rime. It was made for the first Galaxy Watch Ultra (Wear OS 5 or 6). Two
programs, one on each side: `rime-watch` on the phone and a small Android app on the watch.

**It has not run on a real watch or a real phone.** "What has been checked" below says what has.

## Why an app of our own

A Wear OS watch talks to its phone through Google Play services, and a Galaxy watch also through Samsung's phone app.
Neither exists for Linux, and the protocols are not public. Running them in Waydroid would need a certified Android,
Bluetooth handed to the container and an Android kept awake all day.

An app on the watch can use Bluetooth like any other, whatever phone the watch was set up with. **The watch is not
reset, and stays paired with its Android phone.** Several iPhone bridges work this way.

## What it does

| | |
| --- | --- |
| Notifications | Arrive with their buttons. Replies by voice, keyboard or a set answer. Gone on one side, gone on the other |
| Calls | Ring the watch with the caller's name; answer, decline, hang up. The sound stays on the phone or earbuds |
| Media | Title, play, pause, next, previous, volume, for any MPRIS player |
| Find | The watch rings the phone, the phone rings the watch |
| Do Not Disturb | One switch for both |
| Alarms and timers | One list on both. Each rings by itself, and stopping one stops both ([Rime Clock](clock.md)) |
| Battery | Each shows the other's |
| Health | Steps, heart rate, calories, distance, floors, and when the wearer slept and woke. Off until switched on in the app |
| Watch face | Rime Tall, Rime Line, Rime Stack or Rime Hands, chosen on either. Needs Wear OS 6 |
| The watch's settings | Always-on display, wake by wrist or tap, brightness, screen timeout, volume. Only those the watch lets an app change |

Notifications, calls and media can each be kept off the watch.

What it cannot do, because Samsung or Google keep it to their own apps: blood pressure and Samsung's ECG result,
setting up the watch's mobile plan, and installing other apps from the phone. Faces made by
others are chosen on the watch. The watch updates itself under Settings > Software update.

### Watch faces

Wear OS 6 lets an app put its own faces on the watch through
[Watch Face Push](https://developer.android.com/training/wearables/watch-face-push), one at a time. They are in
`android/watch/faces`, in Google's Watch Face Format: no code, only a description the watch draws. The build passes each
through Google's checker and packs it with the token that gives; the watch refuses a face without one.

An app may make its face the active one once. After that, or if the wearer said no when asked, the face is there but
has to be chosen: hold a finger on the watch face and pick it. Replacing a Rime face that is active needs no choosing.
Faces are signed with `~/.android/rime-faces.keystore`, made by the first build. From another machine, with another key,
the watch takes the old face off first, so choose it again.

**Rime Tall** is Rime's own drawn numerals across the whole screen, the day above and the day's steps below, one block
for each 2,000. At 20% battery and under, the battery takes the place of the number of steps. Always-on keeps the time
and the day, in the same place with a quarter of the stroke. There are no seconds and nothing moves, so the watch only
redraws it when the minute, the steps or the battery change. A tap on the day opens the calendar. The colour of the
blocks can be changed, and the steps switched off, by holding a finger on the face.

| Rime Tall | Measured | Google's limit |
| --- | --- | --- |
| Light from the always-on screen, average of all 1,440 minutes | 3.9% | |
| The brightest minute, 08:08 | 5.0% | 15% |
| Memory, always-on | 0.8 MB | 10 MB |
| Memory, awake | 0.03 MB | 100 MB |

The light is worked out from the fonts, as the average brightness of the round screen with white as 100%; the memory is
from Google's memory-footprint tool. What it takes from the battery has not been measured on a watch.

`faces/tall/make-fonts.py` makes its fonts from the same drawings as the phone's clock.

A face can also go on without the Rime app, on Wear OS 5 as well:

    cd android && ./gradlew :watch:standaloneFaces
    adb install watch/build/standalone/faces/tall.apk

Then hold a finger on the watch face and pick Rime Tall. It is a package of its own (`com.rimeos.watch.face.tall`), so
it stays when the app is removed. The one the app puts on is another package with the same name.

### Sleep stages, blood oxygen, exercise and weight

Samsung Health keeps these, and shares them only on the Android phone the watch is set up with. They reach Rime through
the [Rime app](../remote.md) there:

1. In Samsung Health on that phone: Settings > Health Connect, and allow it to write.
2. Pair the Rime app with this machine (`rime remote pair` shows the code).
3. In the Rime app: Display > Health on your computer. Choose the readings, then turn this machine on.

The last 30 days arrive within a minute or so and are brought up to date every half hour while the two are connected.
They are kept in `~/.local/share/rime/health/phone/`, one file a day
([contract](../remote-live-contract.md), section 2.17). Android asks for each kind of reading separately, and nothing is
written back.

### On your laptop

Health and Clock are apps on desktop Rime too. What the watch measured reaches a computer you
[paired](../remote.md) with the phone once you turn it on for that computer, on the phone:
`rime remote computers health <computer> on`, or the switch in Settings. It is off until then, and goes straight from
one to the other. Health on the laptop also shows how the watch is: its battery, and when it was last heard of.
Alarms are each machine's own: one set on the laptop rings on the laptop.

## Setting it up

1. Install the app on the watch with `adb` over the watch's wireless debugging:
   `cd android && ./gradlew :watch:installDebug`.
2. For Do Not Disturb: `adb shell cmd notification allow_dnd com.rimeos.watch`. A watch that is also paired with an
   Android phone may pass the change on to that phone.
3. For the watch's own settings: `adb shell pm grant com.rimeos.watch android.permission.WRITE_SECURE_SETTINGS` and
   `adb shell appops set com.rimeos.watch WRITE_SETTINGS allow`. Without them the phone offers the volume only. Android
   keeps both until the app is removed.
4. On the watch, open Rime and tap Pair. On the phone, start pairing in the shell or run `rime-watch pair`.
5. Compare the six digits on both screens.

If pairing again after "forget" is refused, remove the phone under the watch's Bluetooth settings: Android does not
let an app delete a bond.

## Tap to pay on the watch

Paying is between the watch's NFC, its own wallet app and its screen lock. Google says a card on the watch
[needs no phone nearby](https://support.google.com/wearos/answer/12059876), so being joined to Rime should not
matter. The Rime app uses no NFC, does not touch the wallet or the screen lock, and never adds or removes a pairing
with another phone. Paying with it installed has not been tried.

What would stop it:

- **Taking the watch's screen lock off.** Google Wallet then deletes its cards, and each must be added again.
- **Resetting the watch**, which moving it to another phone involves. Adding a card takes a step on the Android phone
  the watch is set up with, so keep that phone.
- **A developer version of Wear OS, root, or an unlocked bootloader.** Google refuses these. Installing Rime needs
  none of them. It does need wireless debugging, which Google does not list as a problem; switch it off afterwards.
- **An empty battery**, or the watch locked: it asks for its PIN again after being taken off.

## The link

The watch advertises one GATT service while the phone is away. BlueZ connects to it by itself, because the daemon
registers a `GattProfile1` for that service. A watch has classic Bluetooth as well, and BlueZ's default is to
reconnect over whichever was used last, so the daemon sets `PreferredBearer` to `le` (an experimental BlueZ property,
hence `Experimental` in the module). One characteristic, readable only on an encrypted link whose digits were
compared, holds the number of an L2CAP channel. Everything else is one JSON object per line on that channel;
`rime-watch/src/proto.rs` describes the messages, and both ends are tested against `rime-watch/vectors.json`.

The watch app accepts only the phone paired while its Pair screen was open. It has no internet permission. Health
readings go to `~/.local/share/rime/health/<UTC day>.jsonl` on the phone and are deleted from the watch once the
phone has them on disk.

## For the shell

`$XDG_RUNTIME_DIR/rime-watch.sock`, one JSON object per line. Any number of programs may connect; each gets the status
at once. `rime-watch status|pair|forget|find|quiet` does the same from a terminal.

| To the daemon | |
| --- | --- |
| `{"t":"notes","list":[…]}` | Every notification, after connecting |
| `{"t":"note","key","app","title","text","time","urgent","silent","actions":[{"id","label","reply"}]}` | A new or changed one |
| `{"t":"gone","key"}` | |
| `{"t":"dnd","on"}`, `{"t":"find","on"}`, `{"t":"quiet"}` | Do Not Disturb, ring the watch, stop the phone ringing |
| `{"t":"notify","on"}`, `{"t":"calls","on"}`, `{"t":"media","on"}` | What goes to the watch. Remembered |
| `{"t":"face","id"}`, `{"t":"set","name","value"}` | Wear this face; change one of `settings`. Only while connected |
| `{"t":"pair"}`, `{"t":"confirm","ok"}`, `{"t":"forget"}` | |

| From the daemon | |
| --- | --- |
| `{"t":"status","paired","connected","name","battery","charging","notify","calls","media","finding","ringing","faces":{"list":[{"id","name"}],"current","shown","failed"},"changing","settings":[{"name","value","min","max"}]}` | On every change. `faces` is null from a watch that takes none |
| `{"t":"dismiss","key"}`, `{"t":"act","key","action","text"}`, `{"t":"dnd","on"}` | Done on the watch |
| `{"t":"pairing","state":"searching\|confirm\|done\|failed","code","why"}` | |

## Battery

- Nothing polls. The daemon waits on D-Bus and the socket.
- The kernel keeps a connected LE device at a 30 to 50 ms interval for good. `rime-watch-radio` lets that stand for
  ten seconds and then asks for 400 to 480 ms with the watch free to skip two in three. News takes up to 1.5 s.
- `hci_suspend_sync()` drops every connection when the phone suspends. The watch then advertises about once a second,
  so LE is **not** allowed to wake the phone: it would wake a second after every suspend. The phone reconnects when
  it is next awake, and gets what was answered in the meantime.
- For a reply or "find my phone", the watch pages the phone's classic address instead, and the helper marks that
  address as one that may wake it. **On the Pixel 7a this does nothing yet**: its device tree describes no Bluetooth
  wake interrupt, so a sleeping phone does not hear the watch.

No figure here has been measured on hardware.

## What has been checked

- `mobile-watch`: `rime-watch`, BlueZ and the kernel against a stand-in watch over two simulated radios. Pairing and
  refusing a code, every kind of message, alarms set and stopped at either end, a face and a setting asked for,
  losing and finding the watch, the slower interval, the wake flags.
- The app compiles, lints, and its protocol, storage and alarm rules pass unit tests. Its Bluetooth, screens and notifications have
  never run.
- The faces pass Google's checker. Rime Tall was drawn by Google's Wear OS 6 emulator: awake, always-on, with a low
  battery, and with a made-up number of steps, installed by itself and not through Watch Face Push. The other faces
  have been drawn by nothing. No watch has drawn any of them, and no source says whether Samsung's Wear OS 6 has Watch
  Face Push. Which settings a Galaxy watch obeys is not known either; the phone shows what the watch reads back.
- Not checked at all: ARM, a real radio, suspend, calls through a real modem, ringing the phone's speaker.
