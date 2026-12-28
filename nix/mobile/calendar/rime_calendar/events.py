"""One event: what the app is told about it, and a component made from what the app says."""
import datetime
import json
import os
import re

import gi

gi.require_version("ECal", "2.0")
gi.require_version("EDataServer", "1.2")
gi.require_version("ICalGLib", "3.0")
from gi.repository import ECal, EDataServer, ICalGLib

I = ICalGLib
DAY = 86400
REPEATS = {
    "daily": "FREQ=DAILY",
    "weekdays": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR",
    "weekly": "FREQ=WEEKLY",
    "fortnightly": "FREQ=WEEKLY;INTERVAL=2",
    "monthly": "FREQ=MONTHLY",
    "yearly": "FREQ=YEARLY",
}
ANSWERS = {
    "yes": I.ParameterPartstat.ACCEPTED,
    "maybe": I.ParameterPartstat.TENTATIVE,
    "no": I.ParameterPartstat.DECLINED,
    "none": I.ParameterPartstat.NEEDSACTION,
}


class Wrong(Exception):
    """Something the person can be told."""


def zone():
    """Here. By its name, so that something that repeats keeps its time on the clock when the clocks change."""
    name = os.environ.get("TZ", "").lstrip(":") or os.path.realpath("/etc/localtime").partition("zoneinfo/")[2]
    return name and I.Timezone.get_builtin_timezone(name) or ECal.util_get_system_timezone() or I.Timezone.get_utc_timezone()


def seconds(t):
    """An ICalGLib.Time as Unix seconds. A date is its midnight here, and a time without a zone is one on the wall."""
    if t.is_date():
        return int(datetime.datetime(t.get_year(), t.get_month(), t.get_day()).timestamp())
    return t.as_timet_with_zone(t.get_timezone() or zone())


def make_id(source, uid, rid, start):
    return json.dumps([source, uid, rid, start], separators=(",", ":"))


def rid_of(component):
    rid = component.get_recurrenceid()
    return "" if rid is None or rid.is_null_time() else rid.as_ical_string()


def properties(component, kind):
    p = component.get_first_property(kind)
    while p:
        yield p
        p = component.get_next_property(kind)


def bare(address):
    return re.sub(r"^mailto:", "", address or "", flags=re.I).strip().lower()


def me_among(component, address):
    """The guest entry that is this calendar's owner, if somebody else asked them along."""
    if not address:
        return None
    organiser = next(properties(component, I.PropertyKind.ORGANIZER_PROPERTY), None)
    if organiser is None or bare(organiser.get_organizer()) == bare(address):
        return None
    return next((p for p in properties(component, I.PropertyKind.ATTENDEE_PROPERTY) if bare(p.get_attendee()) == bare(address)), None)


def answer_of(guest):
    status = guest.get_first_parameter(I.ParameterKind.PARTSTAT_PARAMETER)
    value = status.get_partstat() if status else I.ParameterPartstat.NEEDSACTION
    return next((k for k, v in ANSWERS.items() if v == value), "none")


def brief(source, component, start, end, address):
    """What a list or a grid of events needs. Times are Unix milliseconds; `end` is when it is over."""
    a, b = seconds(start), seconds(end)
    guest = me_among(component, address)
    return {
        "id": make_id(source, component.get_uid(), rid_of(component), a),
        "calendar": source,
        "title": component.get_summary() or "",
        "place": component.get_location() or "",
        "start": a * 1000,
        "end": max(a, b) * 1000,
        "allDay": start.is_date(),
        "answer": answer_of(guest) if guest else "",
        "cancelled": component.get_status() == I.PropertyStatus.CANCELLED,
    }


def repeat_of(component):
    """(which of REPEATS, "" or "custom"; the last day as YYYY-MM-DD or "")"""
    rules = list(properties(component, I.PropertyKind.RRULE_PROPERTY))
    if not rules:
        return "", ""
    rule = rules[0].get_rrule()
    until = rule.get_until()
    last = ""
    if until is not None and not until.is_null_time():
        last = datetime.date.fromtimestamp(seconds(until)).isoformat()
    parts = {p for p in rule.to_string().split(";") if not p.startswith(("UNTIL=", "WKST="))}
    if len(rules) == 1:
        for name, known in REPEATS.items():
            if parts == set(known.split(";")):
                return name, last
        # Other programs write down the day it falls on anyway.
        day = component.get_dtstart()
        also = {f"BYDAY={'SU MO TU WE TH FR SA'.split()[day.day_of_week() - 1]}", f"BYMONTHDAY={day.get_day()}", f"BYMONTH={day.get_month()}"}
        for name in ("weekly", "fortnightly", "monthly", "yearly"):
            known = set(REPEATS[name].split(";"))
            said = parts - known
            fits = {"weekly": 1, "fortnightly": 1, "monthly": 1, "yearly": 2}[name]
            if known <= parts and said <= also and len(said) <= fits and (name in ("weekly", "fortnightly")) == any(s.startswith("BYDAY") for s in said):
                return name, last
    return "custom", last


def reminders_of(component):
    """Minutes before the start, soonest last. One set any other way is counted in `other`."""
    minutes, other = set(), 0
    alarm = component.get_first_component(I.ComponentKind.VALARM_COMPONENT)
    while alarm:
        trigger = alarm.get_first_property(I.PropertyKind.TRIGGER_PROPERTY)
        value = trigger.get_trigger() if trigger else None
        related = trigger.get_first_parameter(I.ParameterKind.RELATED_PARAMETER) if trigger else None
        if value and value.get_time().is_null_time() and not (related and related.get_related() == I.ParameterRelated.END):
            minutes.add(-value.get_duration().as_int() // 60)
        else:
            other += 1
        alarm = component.get_next_component(I.ComponentKind.VALARM_COMPONENT)
    return sorted(minutes, reverse=True), other


def details(source, component, start, end, address, writable):
    """Everything the event's own page shows."""
    out = brief(source, component, start, end, address)
    repeat, until = repeat_of(component)
    minutes, other = reminders_of(component)
    organiser = next(properties(component, I.PropertyKind.ORGANIZER_PROPERTY), None)
    guests = []
    for p in properties(component, I.PropertyKind.ATTENDEE_PROPERTY):
        name = p.get_first_parameter(I.ParameterKind.CN_PARAMETER)
        guests.append({"name": (name.get_cn() if name else "") or bare(p.get_attendee()), "address": bare(p.get_attendee()), "answer": answer_of(p)})
    rule = next(properties(component, I.PropertyKind.RRULE_PROPERTY), None)
    said = ""
    if repeat == "custom" and rule:
        said = ECal.recur_describe_recurrence(component, GLIB_MONDAY, ECal.RecurDescribeRecurrenceFlag.NONE) or ""
    url = next(properties(component, I.PropertyKind.URL_PROPERTY), None)
    out.update(
        notes=plain(component.get_description() or ""), repeat=repeat, until=until, repeats=said, reminders=minutes, otherReminders=other,
        writable=writable, guests=guests, organiser=bare(organiser.get_organizer()) if organiser else "", link=url.get_url() or "" if url else "",
        series=repeat != "" or rid_of(component) != "")
    return out


GLIB_MONDAY = 1


def plain(text):
    """Google and Outlook put HTML in an event's notes."""
    if not re.search(r"<(br|p|a|div|span|b|i|ul|li|html)\b", text, re.I):
        return text.strip()
    from html import unescape
    text = re.sub(r"<(script|style)\b.*?</\1>", "", text, flags=re.I | re.S)
    text = re.sub(r"<br\s*/?>|</(p|div|li|tr|h\d)>", "\n", text, flags=re.I)
    return re.sub(r"\n{3,}", "\n\n", unescape(re.sub(r"<[^>]+>", "", text))).strip()


def as_time(ms, all_day):
    if not all_day:
        # Straight into a zone it comes out right on the clock but marked as UTC.
        return I.Time.new_from_timet_with_zone(ms // 1000, 0, I.Timezone.get_utc_timezone()).convert_to_zone(zone())
    day = datetime.datetime.fromtimestamp(ms / 1000)
    t = I.Time.new_null_time()
    t.set_date(day.year, day.month, day.day)
    t.set_is_date(True)
    return t


def put_times(component, start, end, all_day):
    """`start` and `end` in milliseconds. `end` of a day is the midnight after its last one."""
    if end < start:
        raise Wrong("It ends before it starts")
    for ms, kind, new in ((start, I.PropertyKind.DTSTART_PROPERTY, I.Property.new_dtstart),
                          (end, I.PropertyKind.DTEND_PROPERTY, I.Property.new_dtend)):
        for p in list(properties(component, kind)):
            component.remove_property(p)
        t = as_time(ms, all_day)
        p = new(t)
        if all_day:
            p.set_value_from_string(t.as_ical_string(), "DATE")
        elif t.get_timezone() and not t.is_utc():
            p.add_parameter(I.Parameter.new_tzid(t.get_timezone().get_tzid()))
        component.add_property(p)
    for p in list(properties(component, I.PropertyKind.DURATION_PROPERTY)):
        component.remove_property(p)


def put_repeat(component, repeat, until):
    if repeat == "custom":
        return      # what it was
    for kind in (I.PropertyKind.RRULE_PROPERTY, I.PropertyKind.RDATE_PROPERTY) + (() if repeat else (I.PropertyKind.EXDATE_PROPERTY,)):
        for p in list(properties(component, kind)):
            component.remove_property(p)
    if not repeat:
        return
    rule = REPEATS[repeat]
    if until:
        last = datetime.date.fromisoformat(until)
        start = component.get_dtstart()
        if last < datetime.date.fromtimestamp(seconds(start)):
            raise Wrong("It stops repeating before it starts")
        if start.is_date():
            rule += f";UNTIL={last:%Y%m%d}"
        else:
            end = datetime.datetime(last.year, last.month, last.day, 23, 59, 59).astimezone(datetime.timezone.utc)
            rule += f";UNTIL={end:%Y%m%dT%H%M%SZ}"
    component.add_property(I.Property.new_rrule(I.Recurrence.new_from_string(rule)))


def put_reminders(component, minutes):
    """Leaves the ones that were set another way, such as at a fixed time."""
    if sorted(minutes, reverse=True) == reminders_of(component)[0]:
        return
    alarm = component.get_first_component(I.ComponentKind.VALARM_COMPONENT)
    gone = []
    while alarm:
        trigger = alarm.get_first_property(I.PropertyKind.TRIGGER_PROPERTY)
        if not trigger or trigger.get_trigger().get_time().is_null_time():
            gone.append(alarm)
        alarm = component.get_next_component(I.ComponentKind.VALARM_COMPONENT)
    for a in gone:
        component.remove_component(a)
    for m in minutes:
        a = I.Component.new_valarm()
        a.add_property(I.Property.new_action(I.PropertyAction.DISPLAY))
        a.add_property(I.Property.new_description(component.get_summary() or "Reminder"))
        a.add_property(I.Property.new_trigger(I.Trigger.new_from_int(-int(m) * 60)))
        a.add_property(I.Property.new_from_string(f"X-EVOLUTION-ALARM-UID:{EDataServer.util_generate_uid()}"))
        component.add_component(a)


def put_text(component, title, place, notes):
    component.set_summary(title)
    for text, was, kind, put in ((place, component.get_location() or "", I.PropertyKind.LOCATION_PROPERTY, component.set_location),
                                 (notes, plain(component.get_description() or ""), I.PropertyKind.DESCRIPTION_PROPERTY, component.set_description)):
        if text == was:
            continue
        for p in list(properties(component, kind)):
            component.remove_property(p)
        if text:
            put(text)


def touch(component):
    """Says that it was changed, for whoever else has a copy."""
    component.set_dtstamp(I.Time.new_current_with_zone(I.Timezone.get_utc_timezone()))
    component.set_sequence(component.get_sequence() + 1)


def new():
    component = I.Component.new_vevent()
    component.set_uid(EDataServer.util_generate_uid())
    return component
