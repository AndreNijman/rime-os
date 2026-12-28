//! Alarms and timers, kept the same on every device that has them.
//!
//! Each device holds the whole list, rings by itself and may change anything while the others are away. An [`Item`]
//! says when it was last changed and the later change wins, so two lists merge to the same one in any order. Stopping
//! an alarm is a change like any other, which is how it stops everywhere. The watch app has the same rules in
//! Clock.kt; both ends are tested against `vectors.json`.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

pub const MINUTE: u64 = 60_000;
const DAY: u64 = 24 * 60 * MINUTE;
/// An alarm nobody answers falls silent after this long.
pub const RINGS_FOR: u64 = 5 * MINUTE;
pub const SNOOZE: u64 = 10 * MINUTE;
/// A removed item is remembered, so that a device that was away does not bring it back.
const REMEMBER: u64 = 30 * DAY;
const MOST: usize = 100;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Kind {
    Alarm,
    Timer,
}

/// Times are Unix milliseconds.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Item {
    pub id: String,
    pub kind: Kind,
    /// When a person, or its own end, last changed it.
    pub changed: u64,
    #[serde(default)]
    pub gone: bool,
    #[serde(default)]
    pub label: String,
    /// When it rings. 0 is an alarm that is off or a timer that is paused.
    #[serde(default)]
    pub next: u64,
    /// `next` is a snooze, not the alarm's own time.
    #[serde(default)]
    pub snoozed: bool,
    /// Alarms: local time, and the days it repeats on (bit 0 is Monday). No days: it rings once.
    #[serde(default)]
    pub hour: u8,
    #[serde(default)]
    pub minute: u8,
    #[serde(default)]
    pub days: u8,
    /// Timers: how long, and how much is left of a paused one.
    #[serde(default)]
    pub length: u64,
    #[serde(default)]
    pub left: u64,
}

impl Item {
    pub fn ringing(&self, now: u64) -> bool {
        !self.gone && self.next != 0 && self.next <= now && now < self.next + RINGS_FOR
    }

    fn sound(&self) -> bool {
        let id = (1..=40).contains(&self.id.len()) && self.id.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-');
        let what = match self.kind {
            Kind::Alarm => self.hour < 24 && self.minute < 60 && self.days < 128,
            Kind::Timer => (1..=100 * 60 * MINUTE).contains(&self.length) && self.left <= self.length,
        };
        id && what
    }

    fn beats(&self, other: &Item) -> bool {
        (self.changed, self.gone, self.next) > (other.changed, other.gone, other.next)
    }
}

/// The first time after `now` that a clock on the wall shows `hour:minute` on one of `days`.
pub fn next_ring(now: u64, hour: u8, minute: u8, days: u8) -> u64 {
    let secs = (now / 1000) as libc::time_t;
    // SAFETY: a zeroed `tm` is valid, and both calls are given pointers to locals. mktime() reads the time zone again
    // when it has changed; localtime_r() need not, so it goes second.
    unsafe {
        let mut tm: libc::tm = std::mem::zeroed();
        libc::mktime(&mut tm);
        libc::localtime_r(&secs, &mut tm);
        for ahead in 0..=8 {
            let mut at = libc::tm { tm_hour: hour.into(), tm_min: minute.into(), tm_sec: 0, tm_isdst: -1, ..tm };
            at.tm_mday += ahead;
            let ms = libc::mktime(&mut at) as u64 * 1000;
            let day = (at.tm_wday + 6) % 7;
            if ms > now && (days == 0 || days >> day & 1 == 1) {
                return ms;
            }
        }
    }
    0
}

/// What a person can do, on the phone's screen or in a terminal. The watch sends whole items instead.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "t", rename_all = "snake_case")]
pub enum Ask {
    /// A new alarm, or a changed one. It is on afterwards.
    Alarm { #[serde(default)] id: String, hour: u8, minute: u8, #[serde(default)] days: u8, #[serde(default)] label: String },
    /// A new timer, running.
    Timer { length: u64, #[serde(default)] label: String },
    /// Alarm on or off; timer running or paused.
    On { id: String, on: bool },
    Remove { id: String },
    /// Everything that is ringing.
    Stop,
    /// Alarms again in ten minutes, timers in one.
    Snooze,
    /// Another device's whole list.
    Clock { items: Vec<Item> },
    #[serde(other)]
    Unknown,
}

#[derive(Default)]
pub struct Clock {
    items: BTreeMap<String, Item>,
    made: u64,
}

impl Clock {
    pub fn new(items: Vec<Item>) -> Clock {
        Clock { items: items.into_iter().filter(Item::sound).map(|i| (i.id.clone(), i)).collect(), made: 0 }
    }

    pub fn items(&self) -> Vec<Item> {
        self.items.values().cloned().collect()
    }

    pub fn ringing(&self, now: u64) -> Vec<&Item> {
        self.items.values().filter(|i| i.ringing(now)).collect()
    }

    /// When something next starts or stops ringing.
    pub fn wake(&self, now: u64) -> Option<u64> {
        self.items.values().filter(|i| !i.gone && i.next != 0).map(|i| if i.next > now { i.next } else { i.next + RINGS_FOR }).min()
    }

    /// Items that rang to their end, which nobody answered. Every device that was awake comes to the same result.
    pub fn tick(&mut self, now: u64) -> Vec<Item> {
        let mut missed = Vec::new();
        for i in self.items.values_mut().filter(|i| !i.gone && i.next != 0 && now >= i.next + RINGS_FOR) {
            missed.push(i.clone());
            let end = i.next + RINGS_FOR;
            finish(i, now);
            i.changed = i.changed.max(end);
        }
        self.items.retain(|_, i| !i.gone || now < i.changed + REMEMBER);
        missed
    }

    /// The time zone or the clock has changed. Alarms stay at their time on the wall.
    pub fn retune(&mut self, now: u64) {
        for i in self.items.values_mut().filter(|i| i.kind == Kind::Alarm && !i.gone && !i.snoozed && i.next > now) {
            let next = next_ring(now, i.hour, i.minute, i.days);
            if next != i.next {
                i.next = next;
                touch(i, now);
            }
        }
    }

    pub fn ask(&mut self, now: u64, ask: Ask) -> Result<(), &'static str> {
        match ask {
            Ask::Alarm { id, hour, minute, days, label } => {
                let old = self.items.get(&id).filter(|i| !i.gone && i.kind == Kind::Alarm);
                let (id, changed) = match old.map(|i| i.changed) {
                    Some(changed) => (id, changed),
                    None => (self.name(now), 0),
                };
                let mut i = Item { id, kind: Kind::Alarm, changed, gone: false, label: tidy(&label), next: 0, snoozed: false, hour, minute, days, length: 0, left: 0 };
                if !i.sound() {
                    return Err("that is not a time of day");
                }
                i.next = next_ring(now, hour, minute, days);
                self.put(i, now)
            }
            Ask::Timer { length, label } => {
                let i = Item { id: self.name(now), kind: Kind::Timer, changed: 0, gone: false, label: tidy(&label), next: now + length.min(1 << 40), snoozed: false, hour: 0, minute: 0, days: 0, length, left: 0 };
                if !i.sound() {
                    return Err("a timer runs for up to 100 hours");
                }
                self.put(i, now)
            }
            Ask::On { id, on } => {
                let i = self.get(&id)?;
                match (i.kind, on) {
                    (Kind::Alarm, true) => i.next = next_ring(now, i.hour, i.minute, i.days),
                    (Kind::Timer, true) if i.next == 0 => i.next = now + i.left,
                    (Kind::Timer, false) if i.next > now => {
                        i.left = i.next - now;
                        i.next = 0;
                    }
                    (Kind::Alarm, false) => i.next = 0,
                    // Running already, paused already, or ringing.
                    _ => return Ok(()),
                }
                i.snoozed = false;
                touch(i, now);
                Ok(())
            }
            Ask::Remove { id } => {
                let i = self.get(&id)?;
                i.gone = true;
                touch(i, now);
                Ok(())
            }
            Ask::Stop => {
                for i in self.items.values_mut().filter(|i| i.ringing(now)) {
                    finish(i, now);
                    touch(i, now);
                }
                Ok(())
            }
            Ask::Snooze => {
                for i in self.items.values_mut().filter(|i| i.ringing(now)) {
                    i.next = now + if i.kind == Kind::Alarm { SNOOZE } else { MINUTE };
                    i.snoozed = i.kind == Kind::Alarm;
                    touch(i, now);
                }
                Ok(())
            }
            Ask::Clock { items } => {
                for mut i in items.into_iter().filter(Item::sound) {
                    i.label = tidy(&i.label);
                    // A device whose clock is ahead must not have the last word for ever.
                    i.changed = i.changed.min(now + 10 * MINUTE);
                    match self.items.get(&i.id) {
                        Some(mine) if !i.beats(mine) => {}
                        None if self.items.len() >= MOST => {}
                        _ => drop(self.items.insert(i.id.clone(), i)),
                    }
                }
                Ok(())
            }
            Ask::Unknown => Err("not something rime-clock does"),
        }
    }

    fn get(&mut self, id: &str) -> Result<&mut Item, &'static str> {
        self.items.get_mut(id).filter(|i| !i.gone).ok_or("there is no such alarm or timer")
    }

    fn put(&mut self, mut i: Item, now: u64) -> Result<(), &'static str> {
        if self.items.len() >= MOST && !self.items.contains_key(&i.id) {
            return Err("there are too many alarms and timers");
        }
        touch(&mut i, now);
        self.items.insert(i.id.clone(), i);
        Ok(())
    }

    /// The watch's start with `w`.
    fn name(&mut self, now: u64) -> String {
        self.made += 1;
        format!("p{now:x}-{}", self.made)
    }
}

fn touch(i: &mut Item, now: u64) {
    i.changed = now.max(i.changed + 1);
}

/// Done ringing: the next of its days, off, or for a timer, gone.
fn finish(i: &mut Item, now: u64) {
    i.snoozed = false;
    match i.kind {
        Kind::Alarm if i.days != 0 => i.next = next_ring(now, i.hour, i.minute, i.days),
        Kind::Alarm => i.next = 0,
        Kind::Timer => i.gone = true,
    }
}

fn tidy(label: &str) -> String {
    label.chars().filter(|c| !(c.is_control() || matches!(*c, '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}'))).take(60)
        .collect::<String>().trim().to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;

    /// The tests' own time zone, named without needing a zone database.
    fn zone() {
        static ONCE: std::sync::Once = std::sync::Once::new();
        // SAFETY: every test that reads the zone comes through here first.
        ONCE.call_once(|| unsafe {
            libc::setenv(c"TZ".as_ptr(), c"AEST-10AEDT,M10.1.0,M4.1.0/3".as_ptr(), 1);
        });
    }

    #[test]
    fn the_shared_vectors() {
        zone();
        let all: Value = serde_json::from_str(include_str!("../vectors.json")).unwrap();
        for v in all["next"].as_array().unwrap() {
            let n = |k: &str| v[k].as_u64().unwrap();
            assert_eq!(next_ring(n("now"), n("hour") as u8, n("minute") as u8, n("days") as u8), n("next"), "{v}");
        }
        for v in all["steps"].as_array().unwrap() {
            let mut c = Clock::new(serde_json::from_value(v["items"].clone()).unwrap());
            let now = v["now"].as_u64().unwrap();
            if v["ask"].is_null() {
                c.tick(now);
            } else {
                c.ask(now, serde_json::from_value(v["ask"].clone()).unwrap()).unwrap();
            }
            assert_eq!(serde_json::to_value(c.items()).unwrap(), v["then"], "{}", v["name"]);
        }
    }

    const NOW: u64 = 1_798_440_000_000;

    #[test]
    fn two_devices_agree_whatever_order_they_hear_things_in() {
        zone();
        let mut phone = Clock::default();
        phone.ask(NOW, Ask::Alarm { id: String::new(), hour: 7, minute: 30, days: 31, label: "Work".into() }).unwrap();
        phone.ask(NOW, Ask::Timer { length: 5 * MINUTE, label: String::new() }).unwrap();
        let mut watch = Clock::new(phone.items());
        let (timer, alarm) = (phone.items()[1].id.clone(), phone.items()[0].id.clone());
        // Apart: one end stops the timer it hears ringing, the other changes the alarm.
        let later = NOW + 5 * MINUTE + 3000;
        assert_eq!((phone.ringing(later).len(), watch.ringing(later).len()), (1, 1));
        watch.ask(later, Ask::Stop).unwrap();
        phone.ask(later, Ask::On { id: alarm.clone(), on: false }).unwrap();
        let (a, b) = (phone.items(), watch.items());
        phone.ask(later + 50, Ask::Clock { items: b.clone() }).unwrap();
        watch.ask(later + 50, Ask::Clock { items: a }).unwrap();
        assert_eq!(phone.items(), watch.items());
        assert!(phone.ringing(later + 50).is_empty());
        assert!(phone.items().iter().any(|i| i.id == timer && i.gone));
        assert!(phone.items().iter().any(|i| i.id == alarm && i.next == 0));
        // Old news changes nothing.
        phone.ask(later + 60, Ask::Clock { items: b }).unwrap();
        assert_eq!(phone.items(), watch.items());
    }

    #[test]
    fn an_unanswered_alarm_ends_the_same_way_on_both() {
        zone();
        let mut a = Clock::default();
        a.ask(NOW, Ask::Alarm { id: String::new(), hour: 7, minute: 30, days: 0, label: String::new() }).unwrap();
        let mut b = Clock::new(a.items());
        let at = a.wake(NOW).unwrap();
        assert!(a.tick(at).is_empty() && a.ringing(at).len() == 1);
        assert_eq!(a.wake(at), Some(at + RINGS_FOR));
        assert_eq!(a.tick(at + RINGS_FOR).len(), 1);
        // The other was switched off at the time.
        b.tick(at + 90 * MINUTE);
        assert_eq!(a.items(), b.items());
        assert_eq!(a.wake(at + RINGS_FOR), None);
    }

    #[test]
    fn a_paused_timer_keeps_what_was_left() {
        let mut c = Clock::default();
        c.ask(NOW, Ask::Timer { length: 10 * MINUTE, label: String::new() }).unwrap();
        let id = c.items()[0].id.clone();
        c.ask(NOW + 4 * MINUTE, Ask::On { id: id.clone(), on: false }).unwrap();
        assert_eq!((c.wake(NOW), c.items()[0].left), (None, 6 * MINUTE));
        c.ask(NOW + DAY, Ask::On { id, on: true }).unwrap();
        assert_eq!(c.wake(NOW + DAY), Some(NOW + DAY + 6 * MINUTE));
    }

    #[test]
    fn nonsense_is_refused() {
        let mut c = Clock::default();
        assert!(c.ask(NOW, Ask::Alarm { id: String::new(), hour: 24, minute: 0, days: 0, label: String::new() }).is_err());
        assert!(c.ask(NOW, Ask::Timer { length: u64::MAX, label: String::new() }).is_err());
        assert!(c.ask(NOW, Ask::Timer { length: 0, label: String::new() }).is_err());
        assert!(c.ask(NOW, Ask::On { id: "x".into(), on: true }).is_err());
        c.ask(NOW, Ask::Timer { length: 1, label: "a\u{202e}b\n".into() }).unwrap();
        let mut bad = c.items()[0].clone();
        assert_eq!(bad.label, "ab");
        bad.id = "../x".into();
        c.ask(NOW, Ask::Clock { items: vec![bad.clone()] }).unwrap();
        assert_eq!(c.items().len(), 1);
        // A clock a year ahead is only believed for ten minutes.
        bad.id = "w1".into();
        bad.changed = NOW + 365 * DAY;
        c.ask(NOW, Ask::Clock { items: vec![bad] }).unwrap();
        assert_eq!(c.items()[1].changed, NOW + 10 * MINUTE);
    }

    #[test]
    fn a_removed_item_is_forgotten_in_the_end() {
        let mut c = Clock::default();
        c.ask(NOW, Ask::Timer { length: MINUTE, label: String::new() }).unwrap();
        let id = c.items()[0].id.clone();
        c.ask(NOW, Ask::Remove { id }).unwrap();
        c.tick(NOW + REMEMBER - 1);
        assert_eq!(c.items().len(), 1);
        c.tick(NOW + REMEMBER + 1);
        assert!(c.items().is_empty());
    }
}
