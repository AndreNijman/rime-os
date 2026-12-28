"""The calendars, through Evolution Data Server: it keeps them, syncs them and writes to them, on a line or without."""
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import events
from .events import ECal, EDataServer, I, Wrong


from gi.repository import GLib, GObject

NOTHING = ECal.OperationFlags.NONE
MODS = {"this": ECal.ObjModType.THIS, "later": ECal.ObjModType.THIS_AND_FUTURE, "all": ECal.ObjModType.ALL}
KINDS = {"local": "phone", "contacts": "birthdays", "webcal": "link", "caldav": "online"}


def log(text):
    print(text, file=sys.stderr, flush=True)


class Calendars:
    """`changed(what)` is called in the main loop with "calendars" or "events"."""

    def __init__(self, registry, changed):
        self.registry = registry
        self.changed = changed
        self.lock = threading.Lock()
        self.clients = {}           # source uid: ECalClient
        self.addresses = {}         # source uid: whose calendar it is, as an address
        self.views = {}             # source uid: what tells of changes in it
        self.window = (0, 0)        # the seconds the views look at
        self.troubles = {}          # source uid: what went wrong, in words
        self.refreshed = 0.0
        # Reading never waits for a server that takes its time over a change.
        self.reads = ThreadPoolExecutor(1, "read")
        self.writes = ThreadPoolExecutor(1, "write")
        for signal in ("source-added", "source-removed", "source-changed", "source-enabled", "source-disabled"):
            registry.connect(signal, self._sources)

    # ── Which there are ─────────────────────────────────────────────────────
    def sources(self):
        out = [s for s in self.registry.list_sources(EDataServer.SOURCE_EXTENSION_CALENDAR) if self.registry.check_enabled(s)]
        return sorted(out, key=lambda s: (s.get_uid() != "system-calendar", self.account(s)[1].lower(), s.get_display_name().lower()))

    def account(self, source):
        """The account a calendar belongs to: (its uid, its name), or ("", "") for one that stands alone."""
        parent = source.get_parent() and self.registry.ref_source(source.get_parent())
        if parent and parent.has_extension(EDataServer.SOURCE_EXTENSION_COLLECTION):
            return parent.get_uid(), parent.get_display_name()
        return "", ""

    def shown(self):
        return [s for s in self.sources() if s.get_extension(EDataServer.SOURCE_EXTENSION_CALENDAR).get_selected()]

    def listed(self):
        out = []
        for s in self.sources():
            extension = s.get_extension(EDataServer.SOURCE_EXTENSION_CALENDAR)
            client = self.clients.get(s.get_uid())
            backend = extension.get_backend_name()
            if backend == "weather":
                continue
            account, name = self.account(s)
            out.append({
                "id": s.get_uid(), "name": s.get_display_name(), "shown": extension.get_selected(), "kind": KINDS.get(backend, "online"),
                "account": account, "accountName": name, "trouble": self.troubles.get(s.get_uid(), ""),
                "writable": client is not None and not client.is_readonly(), "removable": s.get_removable() and not account,
            })
        accounts = [
            {"id": s.get_uid(), "name": s.get_display_name(), "trouble": self.troubles.get(s.get_uid(), "")}
            for s in self.registry.list_sources(EDataServer.SOURCE_EXTENSION_COLLECTION)
            if s.get_extension(EDataServer.SOURCE_EXTENSION_COLLECTION).get_calendar_enabled()
        ]
        first = self.registry.ref_default_calendar()
        return {"calendars": out, "accounts": accounts, "default": first.get_uid() if first else "system-calendar"}

    def _sources(self, _registry, source):
        if source.has_extension(EDataServer.SOURCE_EXTENSION_CALENDAR) or source.has_extension(EDataServer.SOURCE_EXTENSION_COLLECTION):
            self.changed("calendars")

    def show(self, uid, on):
        source = self.registry.ref_source(uid)
        source.get_extension(EDataServer.SOURCE_EXTENSION_CALENDAR).set_selected(on)
        # One that is hidden keeps quiet too.
        source.get_extension(EDataServer.SOURCE_EXTENSION_ALARMS).set_include_me(on)
        source.write_sync(None)

    def prefer(self, uid):
        self.registry.set_default_calendar(self.registry.ref_source(uid))

    # ── Opening (in either thread) ──────────────────────────────────────────
    def client(self, source):
        uid = source.get_uid()
        with self.lock:
            if uid in self.clients:
                return self.clients[uid]
            client = ECal.Client.connect_sync(source, ECal.ClientSourceType.EVENTS, 0xFFFFFFFF, None)
            client.set_default_timezone(events.zone())
            # ECal.Client has a connect of its own.
            GObject.Object.connect(client, "backend-died", self._died, uid)
            GObject.Object.connect(client, "backend-error", self._error, uid)
            GObject.Object.connect(client, "notify::online", lambda *_: self.changed("calendars"))
            GObject.Object.connect(client, "notify::readonly", lambda *_: self.changed("calendars"))
            self.clients[uid] = client
            try:
                self.addresses[uid] = client.get_backend_property_sync(ECal.BACKEND_PROPERTY_CAL_EMAIL_ADDRESS, None)[1] or ""
            except GLib.Error:
                self.addresses[uid] = ""
        self.troubles.pop(uid, None)
        self.changed("calendars")
        return client

    def _died(self, _client, uid):
        log(f"rime-calendar: the backend of {uid} died")
        with self.lock:
            self.clients.pop(uid, None)
            self.views.pop(uid, None)
        self.changed("events")

    def _error(self, _client, message, uid):
        self.troubles[uid] = message
        self.changed("calendars")

    def rezone(self):
        for client in self.clients.values():
            client.set_default_timezone(events.zone())

    def watch(self, start, end):
        """Hear of changes between these two times, and of no others. In the read thread."""
        shown = {s.get_uid(): s for s in self.shown()}
        for uid in [u for u in self.views if u not in shown or self.window != (start, end)]:
            view = self.views.pop(uid)
            try:
                view.stop()
            except GLib.Error:
                pass
        self.window = (start, end)
        stamp = lambda t: time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(t))
        for uid, source in shown.items():
            if uid in self.views:
                continue
            try:
                client = self.client(source)
                view = client.get_view_sync(f'(occur-in-time-range? (make-time "{stamp(start)}") (make-time "{stamp(end)}"))', None)[1]
                view.set_flags(ECal.ClientViewFlags.NONE)      # not what is there already
                for signal in ("objects-added", "objects-modified", "objects-removed"):
                    view.connect(signal, lambda *_: self.changed("events"))
                view.start()
                self.views[uid] = view
            except GLib.Error as e:
                self._trouble(uid, e)

    def _trouble(self, uid, error):
        if self.troubles.get(uid) != error.message:
            log(f"rime-calendar: {uid}: {error.message}")
            self.troubles[uid] = error.message
            self.changed("calendars")

    # ── Reading (in the read thread) ────────────────────────────────────────
    def between(self, start, end):
        out = []
        for source in self.shown():
            uid = source.get_uid()
            try:
                client = self.client(source)

                def one(component, a, b, *_):
                    item = events.brief(uid, component, a, b, self.addresses.get(uid))
                    # Something that ends as this begins is not in it.
                    if item["start"] < end * 1000 and (item["end"] > start * 1000 or item["start"] >= start * 1000):
                        out.append(item)
                    return True
                client.generate_instances_sync(start, end, None, one, None)
            except GLib.Error as e:
                self._trouble(uid, e)
        return sorted(out, key=lambda e: (e["start"], not e["allDay"], -e["end"], e["title"], e["id"]))

    def search(self, text):
        """What has these words, from a year ago to a year ahead: what comes next first, then what was, newest first."""
        now = int(time.time())
        clause = " ".join(f'(contains? "any" "{w}")' for w in re.sub(r'["\\\\]', " ", text).split())
        found = []
        for source in self.shown():
            uid = source.get_uid()
            try:
                client = self.client(source)
                for component in client.get_object_list_sync(f"(and {clause})", None)[1]:
                    def one(c, a, b, *_, uid=uid):
                        found.append(events.brief(uid, c, a, b, self.addresses.get(uid)))
                        return True
                    client.generate_instances_for_object_sync(component, now - 366 * events.DAY, now + 366 * events.DAY, None, one, None)
            except GLib.Error as e:
                self._trouble(uid, e)
        unique = {e["id"]: e for e in found}.values()
        ahead = sorted((e for e in unique if e["end"] >= now * 1000), key=lambda e: e["start"])
        seen, first = set(), []
        for e in ahead:     # a series once
            series = tuple(events.json.loads(e["id"])[:2])
            if series not in seen:
                seen.add(series)
                first.append(e)
        past = []
        for e in sorted((e for e in unique if e["end"] < now * 1000), key=lambda e: -e["start"]):
            series = tuple(events.json.loads(e["id"])[:2])
            if series not in seen:
                seen.add(series)
                past.append(e)
        return (first + past)[:60]

    def find(self, id_):
        """(client, the component of that one time, its start, its end)"""
        try:
            source, uid, rid, start = events.json.loads(id_)
        except (ValueError, TypeError):
            raise Wrong("That event isn't there any more") from None
        found = []

        def one(component, a, b, *_):
            if events.seconds(a) == start or rid and events.rid_of(component) == rid:
                found.append((component.clone(), a, b))
            return True
        try:
            client = self.client(self.registry.ref_source(source))
            client.generate_instances_for_uid_sync(uid, start - 2 * events.DAY, start + 2 * events.DAY, None, one, None)
        except (GLib.Error, TypeError):
            pass
        if not found:
            raise Wrong("That event isn't there any more")
        exact = [f for f in found if events.rid_of(f[0]) == rid] or found
        return client, *exact[0]

    def details(self, id_):
        client, component, start, end = self.find(id_)
        source = events.json.loads(id_)[0]
        return events.details(source, component, start, end, self.addresses.get(source), not client.is_readonly())

    # ── Writing (in the write thread) ───────────────────────────────────────
    def save(self, m):
        title, all_day = m["title"].strip() or "Untitled", bool(m["allDay"])
        start, end = int(m["start"]), int(m["end"])

        def fill(component, a, b):
            events.put_text(component, title, m.get("place", "").strip(), m.get("notes", "").strip())
            events.put_times(component, a, b, all_day)
            if "reminders" in m:
                events.put_reminders(component, m["reminders"])

        if m.get("id"):
            old, component, was_start, _was_end = self.find(m["id"])
            source, uid, rid, _ = events.json.loads(m["id"])
            series = m.get("which", "all") if rid else "all"
            if m["calendar"] == source:
                if series == "all":
                    # The change of one day is made to the first one, so that the rest follow.
                    component = old.get_object_sync(uid, None, None)[1]
                    first = component.get_dtstart()
                    first_ms = events.seconds(first) * 1000
                    moved = shift(first_ms, events.seconds(was_start) * 1000, start)
                    fill(component, moved, shift(moved, start, end))
                    events.put_repeat(component, m.get("repeat", "custom"), m.get("until", ""))
                else:
                    if series == "this":
                        for p in list(events.properties(component, I.PropertyKind.RRULE_PROPERTY)):
                            component.remove_property(p)
                    fill(component, start, end)
                    if series == "later":
                        events.put_repeat(component, m.get("repeat", "custom"), m.get("until", ""))
                events.touch(component)
                self._zone(old, component)
                self._modify(old, component, MODS[series])
                return events.make_id(source, component.get_uid(), rid if series == "this" else "", start // 1000)
            # Into another calendar: a new one there, and only then the old one goes.
            component = old.get_object_sync(uid, None, None)[1] if series == "all" else component
            if series != "all":
                for p in list(events.properties(component, I.PropertyKind.RRULE_PROPERTY)) + list(events.properties(component, I.PropertyKind.RECURRENCEID_PROPERTY)):
                    component.remove_property(p)
                component.set_uid(EDataServer.util_generate_uid())
            first_ms = events.seconds(component.get_dtstart()) * 1000 if series == "all" else start
            moved = shift(first_ms, events.seconds(was_start) * 1000, start) if series == "all" else start
            fill(component, moved, shift(moved, start, end))
            events.put_repeat(component, m.get("repeat", "custom") if series != "this" else "", m.get("until", ""))
            uid = self._create(m["calendar"], component)
            old.remove_object_sync(events.json.loads(m["id"])[1], rid if series != "all" else None, MODS[series], NOTHING, None)
        else:
            component = events.new()
            fill(component, start, end)
            events.put_repeat(component, m.get("repeat", ""), m.get("until", ""))
            uid = self._create(m["calendar"], component)
        return events.make_id(m["calendar"], uid, "", start // 1000)

    def _create(self, source, component):
        client = self.client(self.registry.ref_source(source))
        if client.is_readonly():
            raise Wrong("That calendar can't be written to")
        events.touch(component)
        self._zone(client, component)
        return client.create_object_sync(component, NOTHING, None)[1] or component.get_uid()

    def _modify(self, client, component, mod):
        backend = client.get_source().get_extension(EDataServer.SOURCE_EXTENSION_CALENDAR).get_backend_name()
        if mod != ECal.ObjModType.THIS or backend != "local":
            client.modify_object_sync(component, mod, NOTHING, None)
            return
        # The local backend forgets to index one changed day of a series, and then neither a list nor a reminder finds
        # it until the next start. The way an invitation comes in does index it.
        whole = I.Component.new_vcalendar()
        whole.set_method(I.PropertyMethod.PUBLISH)
        whole.add_component(component.clone())
        client.receive_objects_sync(whole, NOTHING, None)

    def _zone(self, client, component):
        z = component.get_dtstart().get_timezone() or events.zone()
        if z.get_tzid() != "UTC":
            client.add_timezone_sync(z, None)

    def remove(self, id_, which):
        client, *_ = self.find(id_)
        _source, uid, rid, _start = events.json.loads(id_)
        if not rid or which == "all":
            client.remove_object_sync(uid, None, ECal.ObjModType.ALL, NOTHING, None)
        else:
            client.remove_object_sync(uid, rid, MODS[which], NOTHING, None)

    def answer(self, id_, answer, which):
        client, component, *_ = self.find(id_)
        source, uid, rid, _ = events.json.loads(id_)
        everything = not rid or which == "all"
        if everything:
            component = client.get_object_sync(uid, None, None)[1]
        guest = events.me_among(component, self.addresses.get(source))
        if guest is None:
            raise Wrong("Nobody asked you to this one")
        status = guest.get_first_parameter(I.ParameterKind.PARTSTAT_PARAMETER)
        if status:
            status.set_partstat(events.ANSWERS[answer])
        else:
            guest.add_parameter(I.Parameter.new_partstat(events.ANSWERS[answer]))
        component.set_dtstamp(I.Time.new_current_with_zone(I.Timezone.get_utc_timezone()))
        self._modify(client, component, ECal.ObjModType.ALL if everything else ECal.ObjModType.THIS)

    def take(self, text, calendar):
        """The events of an .ics file into a calendar. How many there were."""
        client = self.client(self.registry.ref_source(calendar))
        parts, zones = parse(text)
        for z in zones:
            made = I.Timezone.new()
            if made.set_component(z.clone()):
                client.add_timezone_sync(made, None)
        for part in parts:
            part = part.clone()
            if not part.get_uid():
                part.set_uid(EDataServer.util_generate_uid())
            rid = events.rid_of(part)
            try:
                client.create_object_sync(part, NOTHING, None)
            except GLib.Error as e:
                if not e.matches(GLib.quark_from_string("e-cal-client-error-quark"), ECal.ClientError.OBJECT_ID_ALREADY_EXISTS):
                    raise
                self._modify(client, part, ECal.ObjModType.THIS if rid else ECal.ObjModType.ALL)
        return len(parts)

    def refresh(self, older_than=0):
        """Ask the servers for what is new, if that was longer ago than this many seconds."""
        if time.monotonic() - self.refreshed < older_than and self.refreshed:
            return
        self.refreshed = time.monotonic()
        for source in self.shown():
            try:
                client = self.client(source)
                if client.check_refresh_supported():
                    client.refresh_sync(None)
            except GLib.Error as e:
                self._trouble(source.get_uid(), e)


def components(whole, kind):
    c = whole.get_first_component(kind)
    while c:
        yield c
        c = whole.get_next_component(kind)


def parse(text):
    """The events in an .ics file, and the zones it brings."""
    try:
        whole = I.Component.new_from_string(text)
    except TypeError:       # it gave nothing
        raise Wrong("That file isn't a calendar") from None
    if whole.isa() == I.ComponentKind.VEVENT_COMPONENT:
        return [whole], []
    found = list(components(whole, I.ComponentKind.VEVENT_COMPONENT))
    if not found:
        raise Wrong("There are no events in that file")
    return found, list(components(whole, I.ComponentKind.VTIMEZONE_COMPONENT))


def shift(at, was, now):
    """`at` moved by as many days and as much on the clock as `was` was moved to `now`: across a change of the clocks, a
    meeting at nine stays at nine."""
    from datetime import datetime
    local = datetime.fromtimestamp
    return int((local(at / 1000) + (local(now / 1000) - local(was / 1000))).timestamp() * 1000)
