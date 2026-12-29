# Rime Calendar (`nix/mobile/calendar`)

The phone's calendar. `rime-calendar` is a small service that reads and changes the calendars and gives the reminders.
The app is in rime-shell (`app-calendar.qml`), and the home screen can show the next event from the same service.

**No real account has been signed in to, and a reminder has not yet woken a real phone.** GNOME Calendar stays installed
until both have happened.

## Where the calendars are

In Evolution Data Server, which GNOME Calendar uses too, so both show the same events and removing one loses nothing.
It keeps a copy of every online calendar, syncs it once an hour and when the app is opened, and sends changes at once.
Passwords and Google's token are in the keyring.

| Added in the app | How |
| --- | --- |
| Google | Google's own page in the browser, and back through the address `com.googleusercontent.apps.…:/oauth2redirect`. The client is Evolution Data Server's |
| iCloud, Fastmail | CalDAV, with a password made for one app |
| Another server | CalDAV: Nextcloud, Radicale and others |
| A link | An `.ics` address, to read only |
| On this phone | Nowhere else |

An `.ics` file opened from another app is shown first and added with a tap. Invitations are answered on the server they
came to; there is no mail from here.

## Reminders

- One timer, `CLOCK_REALTIME_ALARM`, set for the next thing due, so a sleeping phone is woken only for a reminder, an
  end of a snooze, or the end of a day. systemd gives the service `CAP_WAKE_ALARM` for it. The service drops it for what it starts: the
  portal refuses an app that holds it.
- Sleep is held off from before the notification is shown until 3 seconds after, 30 at most.
- A reminder that was due while the phone was off comes when it is on again, unless the event is over.
- A hidden calendar gives none.
- `evolution-alarm-notify`, Evolution's own, is off: each reminder would come twice.

Nothing polls. The service starts 20 seconds after the session does, or when somebody asks it for something.

## The socket

`$XDG_RUNTIME_DIR/rime-calendar.sock`, one JSON object per line, any number of programs. Times are Unix milliseconds, and
an all-day event ends at the midnight after it. A request may carry a number `n`; its answer is
`{"t":"answer","n","ok","why",…}`.

| To the service | |
| --- | --- |
| `watch {start,end}` | `events` for that time, now and on every change |
| `between {start,end}`, `event {id}`, `search {text}` | Once |
| `save {id?,which,calendar,title,place,notes,start,end,allDay,repeat,until,reminders}` | `which` of a series: `this`, `later` or `all` |
| `remove {id,which}`, `answer {id,answer,which}` | |
| `open {id}` | Brings the app up on it |
| `offer {path}`, `take {path,calendar}` | A file: shown in the app, or added |
| `show {id,on}`, `prefer {id}`, `new_calendar {name}`, `link {address,name}`, `caldav {server,user,password}`, `google_start {user}`, `google_end {address}`, `remove_calendar {id}` | The calendars |
| `refresh`, `app` | Sync now; this program is the app |

By itself it sends `calendars`, and `soon`, the next eight days, when they change.

In a terminal: `rime-calendar` lists seven days, `rime-calendar open FILE`, `rime-calendar event ID`.

## What has been checked

The package's own tests run it against the real Evolution Data Server and a CalDAV server on the same machine: adding,
changing and removing, series and single days of them, invitations, a file, search, a link, a wrong password, time
zones, reminders, a snooze. Google's sign-in is checked up to Google's door only. `mobile-calendar`, in a virtual machine: a reminder with no
app open, a press on it, a restart, and on ARM waking from suspend.
Not checked: Google, iCloud and Fastmail themselves, and the 7a's clock chip.
