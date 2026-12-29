"""Reminders that arrive whether or not the phone is asleep or the app is open.

EReminderWatcher (libecal) knows what is due when, across repeats, changes and calendars. Its own timer stops while the
phone sleeps, so it is given one that wakes the phone: the only thing here that ever does, once for each reminder and
once after midnight, when the watcher looks up the new day.
"""
import ctypes
import errno
import json
import os
import re
import sys
import time

from gi.repository import Gio, GLib, GObject

from . import events
from .events import ECal

CLOCK_REALTIME_ALARM = 8      # linux/time.h; Python has no name for it
PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL = 47, 4      # linux/prctl.h
NOTES = ("org.freedesktop.Notifications", "/org/freedesktop/Notifications", "org.freedesktop.Notifications")
LOGIN = ("org.freedesktop.login1", "/org/freedesktop/login1", "org.freedesktop.login1.Manager")
AWAKE = 30      # seconds at most, however long the rest takes
SNOOZE = 10     # minutes


class Alarm:
    """One time of day at which `due` is called, also in a sleeping phone's life."""

    def __init__(self, due):
        self.due = due
        try:
            self.fd = os.timerfd_create(CLOCK_REALTIME_ALARM, flags=os.TFD_NONBLOCK | os.TFD_CLOEXEC)
            self.wakes = True
            # Only for this process: the portal turns away an app that has inherited it.
            ctypes.CDLL(None).prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL, 0, 0, 0)
        except OSError as e:
            # It needs CAP_WAKE_ALARM and a clock chip.
            print(f"rime-calendar: may not wake the phone ({e.strerror}), so reminders wait until it is awake", file=sys.stderr, flush=True)
            self.fd = os.timerfd_create(time.CLOCK_REALTIME, flags=os.TFD_NONBLOCK | os.TFD_CLOEXEC)
            self.wakes = False
        GLib.unix_fd_add_full(GLib.PRIORITY_HIGH, self.fd, GLib.IOCondition.IN, self._ready)

    def set(self, at):
        try:
            os.timerfd_settime(self.fd, flags=os.TFD_TIMER_ABSTIME | os.TFD_TIMER_CANCEL_ON_SET, initial=max(at, 1))
        except OSError as e:
            if e.errno != errno.ECANCELED:      # the clock was set since the last read; the timer is armed all the same
                raise

    def _ready(self, *_):
        try:
            os.read(self.fd, 8)
        except BlockingIOError:
            return True
        except OSError as e:
            if e.errno != errno.ECANCELED:
                raise
        self.due()
        return True


class Watcher(ECal.ReminderWatcher):
    __gtype_name__ = "RimeReminderWatcher"
    alarm = None

    def do_schedule_timer(self, at_time):
        if self.alarm:
            self.alarm.set(at_time)


class Reminders:
    def __init__(self, registry, calendars, opened, day_changed):
        self.calendars, self.opened, self.day_changed = calendars, opened, day_changed
        self.awake = None               # the lock that holds off sleep
        self.told = {}                  # notification id: what it is about
        self.putting = set()            # those shown whose putting away has not ended
        self.alarm = Alarm(self._due)
        self.watcher = GObject.new(Watcher, registry=registry, default_zone=events.zone())
        self.watcher.alarm = self.alarm
        self.watcher.connect("triggered", lambda *_: GLib.idle_add(self._tell))
        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        for signal, heard in (("ActionInvoked", self._pressed), ("NotificationClosed", self._closed)):
            bus.signal_subscribe(NOTES[0], NOTES[2], signal, NOTES[1], None, Gio.DBusSignalFlags.NONE, heard)
        self.bus = bus
        # One missed while this was not running.
        GLib.idle_add(self._tell)

    def rezone(self):
        self.watcher.set_default_zone(events.zone())
        self.watcher.timer_elapsed()

    def _due(self):
        self._hold()
        self.watcher.timer_elapsed()
        self.day_changed()
        GLib.timeout_add_seconds(3, self._let_go)

    def _hold(self):
        if self.awake is not None:
            return
        try:
            system = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            _, fds = system.call_with_unix_fd_list_sync(
                *LOGIN, "Inhibit", GLib.Variant("(ssss)", ("idle", "Rime Calendar", "A reminder", "block")), GLib.VariantType("(h)"),
                Gio.DBusCallFlags.NONE, 2000, None, None)
            self.awake = fds.steal_fds()[0]
            GLib.timeout_add_seconds(AWAKE, self._let_go)
        except GLib.Error as e:
            print(f"rime-calendar: nothing holds off sleep: {e.message}", file=sys.stderr, flush=True)

    def _let_go(self):
        if self.awake is not None:
            os.close(self.awake)
            self.awake = None
        return False

    def _tell(self):
        for reminder in self.watcher.dup_past():
            instance = reminder.get_instance()
            component = reminder.get_component().get_icalcomponent()
            start, end = instance.get_occur_start(), instance.get_occur_end()
            this = (component.get_uid(), start, instance.get_time())
            if this in self.putting:
                continue
            self.putting.add(this)
            now = time.time()
            all_day = component.get_dtstart().is_date()
            # One that is over is no news. A moment with no length is, for an hour.
            if max(end, start + 3600) > now and component.get_status() != events.I.PropertyStatus.CANCELLED:
                self._post(reminder, component, start, end, all_day)
            self.calendars.writes.submit(self._dismiss, reminder, this)
        return False

    def _dismiss(self, reminder, this):
        try:
            self.watcher.dismiss_sync(reminder, None)
        except GLib.Error as e:
            print(f"rime-calendar: a reminder was not put away: {e.message}", file=sys.stderr, flush=True)
        GLib.idle_add(self.putting.discard, this)

    def _post(self, reminder, component, start, end, all_day):
        about = events.make_id(reminder.get_source_uid(), component.get_uid(), events.rid_of(component), start)
        place = component.get_location() or ""
        words = ", ".join(w for w in (when(start, end, all_day), place) if w)
        hints = {
            "desktop-entry": GLib.Variant("s", "org.rimeos.Calendar"),
            "category": GLib.Variant("s", "x-rime.reminder"),
            "sound-name": GLib.Variant("s", "bell"),
            "x-rime-key": GLib.Variant("s", "rime-calendar:" + about),
        }
        body = GLib.Variant("(susssasa{sv}i)", ("Calendar", 0, "org.rimeos.Calendar", component.get_summary() or "Untitled",
                                                GLib.markup_escape_text(words), ["default", "Open", "snooze", f"In {SNOOZE} min"], hints, 0))

        def posted(bus, result):
            try:
                number = bus.call_finish(result).unpack()[0]
            except GLib.Error as e:
                print(f"rime-calendar: a reminder could not be shown: {e.message}", file=sys.stderr, flush=True)
                return
            self.told[number] = (reminder, about)
        self.bus.call(*NOTES, "Notify", body, GLib.VariantType("(u)"), Gio.DBusCallFlags.NONE, 5000, None, posted)

    def _pressed(self, _bus, _sender, _path, _interface, _signal, body):
        number, action = body.unpack()
        if number not in self.told:
            return
        reminder, about = self.told[number]
        if action == "snooze":
            self.watcher.snooze(reminder, int(time.time()) + SNOOZE * 60)
        else:
            self.opened(about)

    def _closed(self, _bus, _sender, _path, _interface, _signal, body):
        self.told.pop(body.unpack()[0], None)


def use24h():
    """As the shell writes the time (its setting, or else the locale's way)."""
    path = os.path.join(os.path.expanduser("~"), ".config/rime-shell/src/user_data/settings.json")
    try:
        with open(path, encoding="utf-8") as f:
            said = json.load(f).get("clockFormat")
    except (OSError, ValueError, AttributeError):
        said = None
    return said == "24" or said != "12" and not re.search("[ap]m", time.strftime("%X", time.gmtime(0)), re.I)


def when(start, end, all_day):
    today = time.localtime()
    day = time.localtime(start)
    ahead = round((time.mktime(day[:3] + (0,) * 5 + (-1,)) - time.mktime(today[:3] + (0,) * 5 + (-1,))) / events.DAY)
    named = {0: "Today", 1: "Tomorrow"}.get(ahead, time.strftime("%A %-d %B", day))
    if all_day:
        return named
    clock = lambda t: time.strftime("%H:%M", time.localtime(t)) if use24h() else time.strftime("%-I:%M %p", time.localtime(t))
    span = clock(start) + (f" to {clock(end)}" if end > start and end - start < events.DAY else "")
    return span if ahead == 0 else f"{named}, {span}"
