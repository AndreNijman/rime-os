//! What the phone knows, and what each piece of news means for the other end. No input or output here.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::proto::*;

/// What Rime's shell (or Settings, or `rime-watch`) sends on the daemon's socket.
#[derive(Debug, Clone, PartialEq, Deserialize)]
#[serde(tag = "t", rename_all = "snake_case")]
pub enum FromShell {
    /// Every notification on the phone, sent first and after each reconnect.
    Notes { list: Vec<Note> },
    Note(Note),
    Gone { key: String },
    Dnd { on: bool },
    /// Ring the watch.
    Find { on: bool },
    /// Whether notifications go to the watch.
    Notify { on: bool },
    /// Whether calls, and what is playing, go to the watch.
    Calls { on: bool },
    Media { on: bool },
    /// Put this face on the watch.
    Face { id: String },
    /// Change one of the watch's settings.
    Set { name: String, value: i32 },
    /// Stop the phone ringing.
    Quiet,
    Pair,
    Confirm { ok: bool },
    Forget,
    #[serde(other)]
    Unknown,
}

/// What the daemon sends to everybody on its socket.
#[derive(Debug, Clone, PartialEq, Serialize)]
#[serde(tag = "t", rename_all = "snake_case")]
pub enum ToShell {
    Status(Status),
    Dismiss { key: String },
    Act { key: String, action: String, #[serde(skip_serializing_if = "Option::is_none")] text: Option<String> },
    Dnd { on: bool },
    Pairing(Pairing),
}

#[derive(Debug, Clone, PartialEq, Serialize)]
#[serde(tag = "state", rename_all = "snake_case")]
pub enum Pairing {
    Searching,
    /// Both screens show `code`; the person says whether they match.
    Confirm { code: String },
    Done,
    Failed { why: String },
}

/// What goes to the watch, kept in `~/.config/rime/watch.json`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(default)]
pub struct Share {
    pub notify: bool,
    pub calls: bool,
    pub media: bool,
}

impl Default for Share {
    fn default() -> Share {
        Share { notify: true, calls: true, media: true }
    }
}

#[derive(Debug, Clone, Default, PartialEq, Serialize)]
pub struct Status {
    pub paired: bool,
    pub connected: bool,
    pub name: String,
    pub battery: Option<u8>,
    pub charging: bool,
    #[serde(flatten)]
    pub share: Share,
    /// The watch is ringing.
    pub finding: bool,
    /// The phone is ringing.
    pub ringing: bool,
    /// As the watch last said, or as it was last asked for. `None` from a watch that takes no faces.
    pub faces: Option<Faces>,
    /// A face is on its way.
    pub changing: bool,
    pub settings: Vec<Setting>,
}

#[derive(Debug)]
pub enum Event {
    Shell(FromShell),
    /// A client joined: it wants the status.
    Joined,
    Paired(Option<String>),
    Pairing(Pairing),
    Up,
    Down,
    Watch(FromWatch),
    Media(Option<Media>),
    Calls(Vec<Call>),
    Battery { pct: u8, charging: bool },
    /// Every alarm and timer on the phone.
    Clock(Vec<Value>),
    RingEnded,
}

#[derive(Debug, PartialEq)]
pub enum Do {
    Watch(ToWatch),
    Shell(ToShell),
    Media(MediaCmd),
    Call(String, CallCmd),
    RingPhone(bool),
    /// Write the samples down, then acknowledge `seq`.
    Health(u64, Vec<Sample>),
    /// The watch's alarms and timers, for rime-clock.
    Clock(Vec<Value>),
    Remember(Share),
    Pair,
    Confirm(bool),
    Forget,
}

/// Notifications kept for a watch that is out of reach; the oldest go first.
const KEPT: usize = 50;

pub struct Hub {
    phone: String,
    status: Status,
    notes: BTreeMap<String, Note>,
    media: Option<Media>,
    calls: Vec<Call>,
    dnd: bool,
    battery: Option<(u8, bool)>,
    clock: Option<Vec<Value>>,
}

impl Hub {
    pub fn new(phone: String, share: Share) -> Hub {
        Hub {
            phone,
            status: Status { share, ..Status::default() },
            notes: BTreeMap::new(),
            media: None,
            calls: Vec::new(),
            dnd: false,
            battery: None,
            clock: None,
        }
    }

    pub fn handle(&mut self, event: Event) -> Vec<Do> {
        let before = self.status.clone();
        let joined = matches!(event, Event::Joined);
        let mut out = self.react(event);
        if !self.status.connected {
            out.retain(|d| !matches!(d, Do::Watch(_)));
        }
        if joined || self.status != before {
            out.push(Do::Shell(ToShell::Status(self.status.clone())));
        }
        out
    }

    fn react(&mut self, event: Event) -> Vec<Do> {
        use ToWatch as W;
        match event {
            Event::Joined => vec![],
            Event::Shell(m) => self.shell(m),
            Event::Watch(m) => self.watch(m),
            Event::Paired(name) => {
                self.status.paired = name.is_some();
                if let Some(n) = name {
                    self.status.name = n;
                } else {
                    self.status = Status { share: self.status.share, ringing: self.status.ringing, ..Status::default() };
                }
                vec![]
            }
            Event::Pairing(p) => vec![Do::Shell(ToShell::Pairing(p))],
            Event::Up => {
                self.status.connected = true;
                let mut out = vec![Do::Watch(W::Hello { v: VERSION, name: self.phone.clone() })];
                out.extend(self.battery.map(|(pct, charging)| Do::Watch(W::Battery { pct, charging })));
                out.push(Do::Watch(W::Dnd { on: self.dnd }));
                out.extend(self.all_notes());
                out.extend(self.clock.clone().map(|items| Do::Watch(W::Clock { items })));
                if self.status.share.calls {
                    out.extend(self.calls.iter().cloned().map(|c| Do::Watch(W::Call(c))));
                }
                out.push(self.playing());
                out
            }
            Event::Down => {
                self.status.connected = false;
                self.status.finding = false;
                self.status.changing = false;
                vec![]
            }
            Event::Media(m) => {
                if m == self.media {
                    return vec![];
                }
                self.media = m;
                if self.status.share.media { vec![self.playing()] } else { vec![] }
            }
            Event::Calls(now) => {
                let mut out = Vec::new();
                for old in &self.calls {
                    if !now.iter().any(|c| c.id == old.id) {
                        out.push(Do::Watch(W::CallGone { id: old.id.clone() }));
                    }
                }
                out.extend(now.iter().filter(|c| !self.calls.contains(c)).cloned().map(|c| Do::Watch(W::Call(c))));
                self.calls = now;
                if self.status.share.calls { out } else { vec![] }
            }
            Event::Clock(items) => {
                self.clock = Some(items.clone());
                vec![Do::Watch(W::Clock { items })]
            }
            Event::Battery { pct, charging } => {
                if self.battery.replace((pct, charging)) == Some((pct, charging)) {
                    return vec![];
                }
                vec![Do::Watch(W::Battery { pct, charging })]
            }
            Event::RingEnded => {
                self.status.ringing = false;
                vec![]
            }
        }
    }

    fn playing(&self) -> Do {
        let m = self.media.clone().filter(|_| self.status.share.media);
        Do::Watch(m.map_or(ToWatch::MediaGone, ToWatch::Media))
    }

    fn all_notes(&self) -> Vec<Do> {
        let shown: Vec<&Note> = if self.status.share.notify { self.notes.values().collect() } else { vec![] };
        let mut out = vec![Do::Watch(ToWatch::Sync { keys: shown.iter().map(|n| n.key.clone()).collect() })];
        out.extend(shown.into_iter().cloned().map(|n| Do::Watch(ToWatch::Note(n))));
        out
    }

    /// Kept, trimmed for a small screen. `false` when nothing about it changed.
    fn keep(&mut self, mut n: Note) -> bool {
        n.app = plain(&n.app, 40);
        n.title = plain(&n.title, 120);
        n.text = plain(&n.text, 1000);
        n.actions.truncate(4);
        for a in &mut n.actions {
            a.label = plain(&a.label, 30);
        }
        if self.notes.get(&n.key) == Some(&n) {
            return false;
        }
        self.notes.insert(n.key.clone(), n);
        while self.notes.len() > KEPT {
            let oldest = self.notes.values().min_by_key(|n| n.time).map(|n| n.key.clone()).unwrap();
            self.notes.remove(&oldest);
        }
        true
    }

    fn shell(&mut self, m: FromShell) -> Vec<Do> {
        match m {
            FromShell::Notes { list } => {
                self.notes.clear();
                for n in list {
                    self.keep(n);
                }
                self.all_notes()
            }
            FromShell::Note(n) => {
                let key = n.key.clone();
                if !self.keep(n) || !self.status.share.notify {
                    return vec![];
                }
                self.notes.get(&key).cloned().map(|n| Do::Watch(ToWatch::Note(n))).into_iter().collect()
            }
            FromShell::Gone { key } => match self.notes.remove(&key) {
                Some(_) if self.status.share.notify => vec![Do::Watch(ToWatch::Gone { key })],
                _ => vec![],
            },
            FromShell::Dnd { on } => {
                if self.dnd == on {
                    return vec![];
                }
                self.dnd = on;
                vec![Do::Watch(ToWatch::Dnd { on })]
            }
            FromShell::Find { on } => {
                self.status.finding = on && self.status.connected;
                vec![Do::Watch(ToWatch::Ring { on })]
            }
            FromShell::Notify { on } => {
                if self.status.share.notify == on {
                    return vec![];
                }
                self.status.share.notify = on;
                let mut out = vec![Do::Remember(self.status.share)];
                out.extend(self.all_notes());
                out
            }
            FromShell::Calls { on } => {
                if self.status.share.calls == on {
                    return vec![];
                }
                self.status.share.calls = on;
                let mut out = vec![Do::Remember(self.status.share)];
                out.extend(self.calls.iter().cloned().map(|c| {
                    Do::Watch(if on { ToWatch::Call(c) } else { ToWatch::CallGone { id: c.id } })
                }));
                out
            }
            FromShell::Media { on } => {
                if self.status.share.media == on {
                    return vec![];
                }
                self.status.share.media = on;
                vec![Do::Remember(self.status.share), self.playing()]
            }
            FromShell::Face { id } => match &mut self.status.faces {
                Some(f) if self.status.connected && f.list.iter().any(|x| x.id == id) => {
                    f.current = Some(id.clone());
                    f.failed = false;
                    self.status.changing = true;
                    vec![Do::Watch(ToWatch::Face { id })]
                }
                _ => vec![],
            },
            // Shown as asked until the watch says what it did.
            FromShell::Set { name, value } => match self.status.settings.iter_mut().find(|s| s.name == name) {
                Some(s) if self.status.connected => {
                    s.value = value.max(s.min).min(s.max);
                    vec![Do::Watch(ToWatch::Set { name, value: s.value })]
                }
                _ => vec![],
            },
            FromShell::Quiet => self.ring_phone(false),
            FromShell::Pair => vec![Do::Pair],
            FromShell::Confirm { ok } => vec![Do::Confirm(ok)],
            FromShell::Forget => vec![Do::Watch(ToWatch::Unpair), Do::Forget],
            FromShell::Unknown => vec![],
        }
    }

    fn ring_phone(&mut self, on: bool) -> Vec<Do> {
        if self.status.ringing == on {
            return vec![];
        }
        self.status.ringing = on;
        vec![Do::RingPhone(on)]
    }

    fn watch(&mut self, m: FromWatch) -> Vec<Do> {
        match m {
            FromWatch::Hello { name, .. } => {
                self.status.name = plain(&name, 40);
                vec![]
            }
            // The shell answers with `gone` when the notification has closed.
            FromWatch::Dismiss { key } if self.notes.contains_key(&key) => vec![Do::Shell(ToShell::Dismiss { key })],
            FromWatch::Act { key, action, text } => {
                let known = self.notes.get(&key).and_then(|n| n.actions.iter().find(|a| a.id == action));
                match (known, &text) {
                    (Some(a), Some(t)) if a.reply && !t.trim().is_empty() => {}
                    (Some(a), None) if !a.reply => {}
                    (None, None) if action == "default" && self.notes.contains_key(&key) => {}
                    // Gone since, or not something this notification offers: the watch is out of date.
                    _ if self.notes.contains_key(&key) => return vec![],
                    _ => return vec![Do::Watch(ToWatch::Gone { key })],
                }
                vec![Do::Shell(ToShell::Act { key, action, text })]
            }
            FromWatch::Dismiss { .. } | FromWatch::Unknown => vec![],
            FromWatch::Media { cmd } => vec![Do::Media(cmd)],
            FromWatch::Call { id, cmd } if self.calls.iter().any(|c| c.id == id) => vec![Do::Call(id, cmd)],
            FromWatch::Call { id, .. } => vec![Do::Watch(ToWatch::CallGone { id })],
            FromWatch::Dnd { on } => {
                if self.dnd == on {
                    return vec![];
                }
                self.dnd = on;
                vec![Do::Shell(ToShell::Dnd { on })]
            }
            FromWatch::Battery { pct, charging } => {
                self.status.battery = Some(pct.min(100));
                self.status.charging = charging;
                vec![]
            }
            FromWatch::Ring { on } => {
                // `off` also says the person found the watch and silenced it.
                if !on {
                    self.status.finding = false;
                }
                self.ring_phone(on)
            }
            FromWatch::Health { seq, samples } => vec![Do::Health(seq, samples)],
            FromWatch::Clock { items } => vec![Do::Clock(items)],
            FromWatch::Faces(f) => {
                self.status.faces = Some(f);
                self.status.changing = false;
                vec![]
            }
            FromWatch::Settings { list } => {
                self.status.settings = list;
                vec![]
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn note(key: &str, time: u64) -> Note {
        Note {
            key: key.into(), app: "Signal".into(), title: "Mia".into(), text: "<b>hi</b>".into(), time,
            urgent: false, silent: false,
            actions: vec![
                Action { id: "inline-reply".into(), label: "Reply".into(), reply: true },
                Action { id: "read".into(), label: "Read".into(), reply: false },
            ],
        }
    }
    fn up() -> Hub {
        let mut h = Hub::new("Pixel".into(), Share::default());
        h.handle(Event::Paired(Some("Watch".into())));
        h.handle(Event::Up);
        h
    }
    fn sent(out: &[Do]) -> Vec<String> {
        out.iter().filter_map(|d| match d {
            Do::Watch(m) => Some(serde_json::to_value(m).unwrap()["t"].as_str().unwrap().to_string()),
            _ => None,
        }).collect()
    }

    #[test]
    fn a_watch_that_was_away_gets_what_is_still_true() {
        let mut h = Hub::new("Pixel".into(), Share::default());
        assert!(sent(&h.handle(Event::Shell(FromShell::Note(note("a", 1))))).is_empty());
        h.handle(Event::Shell(FromShell::Note(note("b", 2))));
        h.handle(Event::Shell(FromShell::Gone { key: "a".into() }));
        h.handle(Event::Shell(FromShell::Dnd { on: true }));
        let out = h.handle(Event::Up);
        assert_eq!(sent(&out), ["hello", "dnd", "sync", "note", "media_gone"]);
        assert!(out.contains(&Do::Watch(ToWatch::Sync { keys: vec!["b".into()] })));
        assert!(out.contains(&Do::Watch(ToWatch::Dnd { on: true })));
    }

    #[test]
    fn the_same_news_twice_is_sent_once() {
        let mut h = up();
        assert_eq!(sent(&h.handle(Event::Shell(FromShell::Note(note("a", 1))))), ["note"]);
        assert!(h.handle(Event::Shell(FromShell::Note(note("a", 1)))).is_empty());
        assert_eq!(sent(&h.handle(Event::Battery { pct: 5, charging: false })), ["battery"]);
        assert!(h.handle(Event::Battery { pct: 5, charging: false }).is_empty());
    }

    #[test]
    fn do_not_disturb_does_not_echo() {
        let mut h = up();
        assert_eq!(h.handle(Event::Watch(FromWatch::Dnd { on: true })), [Do::Shell(ToShell::Dnd { on: true })]);
        // The shell reports the change it was just told to make.
        assert!(h.handle(Event::Shell(FromShell::Dnd { on: true })).is_empty());
    }

    #[test]
    fn an_answer_only_reaches_a_notification_that_asked_for_one() {
        let mut h = up();
        h.handle(Event::Shell(FromShell::Note(note("a", 1))));
        let mut act = |key: &str, action: &str, text: Option<&str>| {
            h.handle(Event::Watch(FromWatch::Act { key: key.into(), action: action.into(), text: text.map(String::from) }))
        };
        assert!(matches!(act("a", "inline-reply", Some("ok"))[..], [Do::Shell(ToShell::Act { .. })]));
        assert!(matches!(act("a", "read", None)[..], [Do::Shell(ToShell::Act { .. })]));
        assert!(matches!(act("a", "default", None)[..], [Do::Shell(ToShell::Act { .. })]));
        assert!(act("a", "inline-reply", Some("  ")).is_empty());
        assert!(act("a", "read", Some("text")).is_empty());
        assert!(act("a", "rm", None).is_empty());
        assert_eq!(act("z", "read", None), [Do::Watch(ToWatch::Gone { key: "z".into() })]);
    }

    #[test]
    fn switching_notifications_off_clears_the_watch_and_on_brings_them_back() {
        let mut h = up();
        h.handle(Event::Shell(FromShell::Note(note("a", 1))));
        let off = h.handle(Event::Shell(FromShell::Notify { on: false }));
        assert_eq!(off[0], Do::Remember(Share { notify: false, ..Share::default() }));
        assert!(off.contains(&Do::Watch(ToWatch::Sync { keys: vec![] })));
        assert!(h.handle(Event::Shell(FromShell::Note(note("b", 2)))).is_empty());
        assert_eq!(sent(&h.handle(Event::Shell(FromShell::Notify { on: true }))), ["sync", "note", "note"]);
    }

    #[test]
    fn calls_come_and_go_and_a_stale_one_cannot_be_answered() {
        let mut h = up();
        let c = Call { id: "7".into(), who: "Mia".into(), state: CallState::Incoming };
        assert_eq!(sent(&h.handle(Event::Calls(vec![c.clone()]))), ["call"]);
        assert!(h.handle(Event::Calls(vec![c])).is_empty());
        let answer = || Event::Watch(FromWatch::Call { id: "7".into(), cmd: CallCmd::Answer });
        assert_eq!(h.handle(answer()), [Do::Call("7".into(), CallCmd::Answer)]);
        assert_eq!(sent(&h.handle(Event::Calls(vec![]))), ["call_gone"]);
        assert_eq!(sent(&h.handle(answer())), ["call_gone"]);
    }

    #[test]
    fn calls_and_media_have_switches_of_their_own() {
        let mut h = up();
        let c = Call { id: "7".into(), who: "Mia".into(), state: CallState::Active };
        let m = Media { title: "Song".into(), artist: String::new(), app: String::new(), playing: true, position: 0, length: 0 };
        h.handle(Event::Calls(vec![c.clone()]));
        h.handle(Event::Media(Some(m.clone())));
        assert_eq!(sent(&h.handle(Event::Shell(FromShell::Calls { on: false }))), ["call_gone"]);
        assert_eq!(sent(&h.handle(Event::Shell(FromShell::Media { on: false }))), ["media_gone"]);
        assert!(sent(&h.handle(Event::Calls(vec![]))).is_empty());
        assert!(sent(&h.handle(Event::Calls(vec![c]))).is_empty());
        assert!(sent(&h.handle(Event::Media(Some(Media { playing: false, ..m })))).is_empty());
        assert_eq!(sent(&h.handle(Event::Up)), ["hello", "dnd", "sync", "media_gone"]);
        assert_eq!(sent(&h.handle(Event::Shell(FromShell::Calls { on: true }))), ["call"]);
        assert_eq!(sent(&h.handle(Event::Shell(FromShell::Media { on: true }))), ["media"]);
    }

    #[test]
    fn the_watch_gets_the_alarms_when_it_comes_back() {
        let mut h = Hub::new("Pixel".into(), Share::default());
        assert!(h.handle(Event::Clock(vec![Value::from(1)])).is_empty());
        assert!(h.handle(Event::Up).contains(&Do::Watch(ToWatch::Clock { items: vec![Value::from(1)] })));
        let theirs = vec![Value::from(2)];
        assert_eq!(h.handle(Event::Watch(FromWatch::Clock { items: theirs.clone() })), [Do::Clock(theirs)]);
    }

    #[test]
    fn the_status_says_what_a_settings_page_needs() {
        let mut h = up();
        let out = h.handle(Event::Watch(FromWatch::Battery { pct: 64, charging: true }));
        let [Do::Shell(ToShell::Status(s))] = &out[..] else { panic!("{out:?}") };
        assert_eq!((s.battery, s.charging, s.connected, s.paired), (Some(64), true, true, true));
        h.handle(Event::Shell(FromShell::Find { on: true }));
        h.handle(Event::Down);
        let out = h.handle(Event::Joined);
        let [Do::Shell(ToShell::Status(s))] = &out[..] else { panic!("{out:?}") };
        assert!(!s.connected && !s.finding && s.paired);
        h.handle(Event::Paired(None));
        assert!(!h.status.paired && h.status.share.notify && h.status.name.is_empty());
    }

    #[test]
    fn a_face_is_asked_for_only_from_a_watch_that_offers_it() {
        let mut h = up();
        let ask = |id: &str| Event::Shell(FromShell::Face { id: id.into() });
        assert!(h.handle(ask("line")).is_empty());
        let has = |current: Option<&str>, shown| Event::Watch(FromWatch::Faces(Faces {
            list: vec![Face { id: "line".into(), name: "Rime Line".into() }], current: current.map(String::from), shown, failed: false,
        }));
        h.handle(has(None, false));
        assert!(h.handle(ask("other")).is_empty());
        assert_eq!(sent(&h.handle(ask("line"))), ["face"]);
        assert!(h.status.changing && !h.status.faces.as_ref().unwrap().shown);
        h.handle(has(Some("line"), true));
        assert!(!h.status.changing && h.status.faces.as_ref().unwrap().shown);
        h.handle(ask("line"));
        h.handle(Event::Down);
        assert!(!h.status.changing);
        assert!(h.handle(ask("line")).is_empty());
    }

    #[test]
    fn a_setting_shows_what_the_watch_did_with_it() {
        let mut h = up();
        let set = |name: &str, value| Event::Shell(FromShell::Set { name: name.into(), value });
        let says = |value| Event::Watch(FromWatch::Settings { list: vec![Setting { name: "brightness".into(), value, min: 1, max: 255 }] });
        assert!(h.handle(set("brightness", 5)).is_empty());
        h.handle(says(100));
        assert!(h.handle(set("reset", 1)).is_empty());
        let out = h.handle(set("brightness", 900));
        assert_eq!(out[0], Do::Watch(ToWatch::Set { name: "brightness".into(), value: 255 }));
        assert!(matches!(&out[1], Do::Shell(ToShell::Status(s)) if s.settings[0].value == 255));
        // It put it back: everybody hears.
        assert!(matches!(&h.handle(says(100))[..], [Do::Shell(ToShell::Status(s))] if s.settings[0].value == 100));
    }

    #[test]
    fn old_notifications_make_room() {
        let mut h = up();
        for i in 0..60 {
            h.handle(Event::Shell(FromShell::Note(note(&format!("n{i}"), i))));
        }
        assert_eq!(h.notes.len(), KEPT);
        assert!(!h.notes.contains_key("n9") && h.notes.contains_key("n10"));
    }
}
