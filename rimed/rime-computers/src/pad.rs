//! The touchpad: fingers on glass to the frames `rime-remoted` injects.
//!
//! The same rules and numbers as the Android app's `core/input`: what counts
//! as a tap, a drag or a two-finger scroll, how pointer speed grows with
//! finger speed, and how much may be sent. The wire is
//! `docs/remote-live-contract.md` §2.16. Distances are the app's units, which
//! are Android's dp.

use std::collections::{BTreeMap, BTreeSet, VecDeque};

use serde_json::{json, Value};

pub const OPEN: &str = r#"{"cmd":"input","v":1}"#;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Button {
    Left,
    Right,
    Middle,
}

impl Button {
    pub fn parse(s: &str) -> Option<Button> {
        Some(match s {
            "left" => Button::Left,
            "right" => Button::Right,
            "middle" => Button::Middle,
            _ => return None,
        })
    }
    fn word(self) -> &'static str {
        match self {
            Button::Left => "left",
            Button::Right => "right",
            Button::Middle => "middle",
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Mod {
    Ctrl,
    Shift,
    Alt,
    Super,
}

impl Mod {
    pub const ALL: [Mod; 4] = [Mod::Ctrl, Mod::Shift, Mod::Alt, Mod::Super];
    pub fn parse(s: &str) -> Option<Mod> {
        Mod::ALL.into_iter().find(|m| m.word() == s)
    }
    pub fn word(self) -> &'static str {
        match self {
            Mod::Ctrl => "ctrl",
            Mod::Shift => "shift",
            Mod::Alt => "alt",
            Mod::Super => "super",
        }
    }
    fn code(self) -> u16 {
        match self {
            Mod::Ctrl => 29,
            Mod::Shift => 42,
            Mod::Alt => 56,
            Mod::Super => 125,
        }
    }
}

/// A named key's evdev code.
pub fn key_code(name: &str) -> Option<u16> {
    Some(match name {
        "escape" => 1,
        "backspace" => 14,
        "tab" => 15,
        "enter" => 28,
        "space" => 57,
        "home" => 102,
        "up" => 103,
        "pageup" => 104,
        "left" => 105,
        "right" => 106,
        "end" => 107,
        "down" => 108,
        "pagedown" => 109,
        "insert" => 110,
        "delete" => 111,
        "super" => 125,
        "f11" => 87,
        "f12" => 88,
        _ => {
            let n: u16 = name.strip_prefix('f')?.parse().ok()?;
            return (1..=10).contains(&n).then(|| 58 + n);
        }
    })
}

/// The key that types `c` on a US layout, and whether with Shift: only for
/// a shortcut, where the key matters and not the character.
fn char_key(c: char) -> Option<(u16, bool)> {
    const ROWS: [(&str, &str, u16); 5] = [
        ("1234567890-=", "!@#$%^&*()_+", 2),
        ("qwertyuiop[]", "QWERTYUIOP{}", 16),
        ("asdfghjkl;'`", "ASDFGHJKL:\"~", 30),
        ("\\zxcvbnm,./", "|ZXCVBNM<>?", 43),
        (" ", "", 57),
    ];
    ROWS.iter().find_map(|(plain, shifted, first)| {
        let at = |s: &str| s.chars().position(|k| k == c).map(|i| first + i as u16);
        at(plain).map(|k| (k, false)).or_else(|| at(shifted).map(|k| (k, true)))
    })
}

#[derive(Debug, Clone, Copy, PartialEq)]
enum Gesture {
    Move { dx: f64, dy: f64, at: u64 },
    Click(Button),
    Press(Button),
    Release(Button),
    Scroll { dx: f64, dy: f64 },
    ScrollEnd,
}

const MOVE_START: f64 = 3.0;
const TAP_SLOP: f64 = 10.0;
const DOUBLE_TAP_SLOP: f64 = 48.0;
const SCROLL_START: f64 = 6.0;
const TAP_MS: u64 = 200;
const MULTI_TAP_MS: u64 = 260;
const DOUBLE_TAP_MS: u64 = 180;

type Point = (f64, f64);

#[derive(Debug, Clone)]
enum Touch {
    Idle,
    One { id: i64, start: Point, last: Point, down: u64, moving: bool, travel: f64, dragging: bool },
    /// A tap, held back until it cannot be the first half of a drag.
    TapPending { up: u64, at: Point },
    Multi { fingers: BTreeMap<i64, Point>, most: usize, down: u64, start: Point, last: Point, scrolling: bool },
    /// The gesture is over and these fingers have yet to leave.
    Drain(BTreeSet<i64>),
}

fn centre(f: &BTreeMap<i64, Point>) -> Point {
    let n = f.len() as f64;
    (f.values().map(|p| p.0).sum::<f64>() / n, f.values().map(|p| p.1).sum::<f64>() / n)
}

fn dist(a: Point, b: Point) -> f64 {
    (a.0 - b.0).hypot(a.1 - b.1)
}

struct Gestures {
    touch: Touch,
}

impl Gestures {
    pub fn new() -> Gestures {
        Gestures { touch: Touch::Idle }
    }

    pub fn dragging(&self) -> bool {
        matches!(self.touch, Touch::One { dragging: true, .. })
    }

    pub fn due(&self) -> Option<u64> {
        match self.touch {
            Touch::TapPending { up, .. } => Some(up + DOUBLE_TAP_MS),
            _ => None,
        }
    }

    pub fn down(&mut self, id: i64, p: Point, at: u64) -> Vec<Gesture> {
        let one = |dragging| Touch::One { id, start: p, last: p, down: at, moving: false, travel: 0.0, dragging };
        match &mut self.touch {
            Touch::Idle => {
                self.touch = one(false);
                vec![]
            }
            Touch::TapPending { up, at: was } => {
                let drag = at.saturating_sub(*up) <= DOUBLE_TAP_MS && dist(p, *was) <= DOUBLE_TAP_SLOP;
                self.touch = one(drag);
                vec![if drag { Gesture::Press(Button::Left) } else { Gesture::Click(Button::Left) }]
            }
            // A second finger while one is already pointing or dragging is
            // the other hand resting; it changes nothing.
            Touch::One { dragging, moving, .. } if *dragging || *moving => vec![],
            Touch::One { id: first, last, down, .. } => {
                let fingers = BTreeMap::from([(*first, *last), (id, p)]);
                let c = centre(&fingers);
                self.touch = Touch::Multi { fingers, most: 2, down: *down, start: c, last: c, scrolling: false };
                vec![]
            }
            Touch::Multi { scrolling: true, .. } => vec![],
            Touch::Multi { fingers, most, start, last, .. } => {
                fingers.insert(id, p);
                *most = (*most).max(fingers.len());
                *start = centre(fingers);
                *last = *start;
                vec![]
            }
            Touch::Drain(f) => {
                f.insert(id);
                vec![]
            }
        }
    }

    pub fn moved(&mut self, id: i64, p: Point, at: u64) -> Vec<Gesture> {
        match &mut self.touch {
            Touch::One { id: mine, start, last, moving, travel, .. } if *mine == id => {
                *travel = travel.max(dist(p, *start));
                if !*moving && *travel < MOVE_START {
                    return vec![];
                }
                let from = if *moving { *last } else { *start };
                *moving = true;
                *last = p;
                let (dx, dy) = (p.0 - from.0, p.1 - from.1);
                if (dx, dy) == (0.0, 0.0) {
                    vec![]
                } else {
                    vec![Gesture::Move { dx, dy, at }]
                }
            }
            Touch::Multi { fingers, start, last, scrolling, .. } if fingers.contains_key(&id) => {
                fingers.insert(id, p);
                let c = centre(fingers);
                let from = if *scrolling {
                    *last
                } else if fingers.len() == 2 && dist(c, *start) >= SCROLL_START {
                    *start
                } else {
                    return vec![];
                };
                *scrolling = true;
                *last = c;
                let (dx, dy) = (c.0 - from.0, c.1 - from.1);
                if (dx, dy) == (0.0, 0.0) {
                    vec![]
                } else {
                    vec![Gesture::Scroll { dx, dy }]
                }
            }
            _ => vec![],
        }
    }

    pub fn up(&mut self, id: i64, at: u64) -> Vec<Gesture> {
        let rest = |mut f: BTreeSet<i64>| {
            f.remove(&id);
            if f.is_empty() {
                Touch::Idle
            } else {
                Touch::Drain(f)
            }
        };
        match self.touch.clone() {
            Touch::One { id: mine, start, down, travel, dragging, .. } if mine == id => {
                let quick = at.saturating_sub(down) <= TAP_MS && travel <= TAP_SLOP;
                self.touch = if quick && !dragging { Touch::TapPending { up: at, at: start } } else { Touch::Idle };
                match (dragging, quick) {
                    (true, true) => vec![Gesture::Release(Button::Left), Gesture::Click(Button::Left)],
                    (true, false) => vec![Gesture::Release(Button::Left)],
                    _ => vec![],
                }
            }
            Touch::Multi { fingers, most, down, scrolling, .. } if fingers.contains_key(&id) => {
                self.touch = rest(fingers.into_keys().collect());
                let quick = at.saturating_sub(down) <= MULTI_TAP_MS;
                match most {
                    _ if scrolling => vec![Gesture::ScrollEnd],
                    2 if quick => vec![Gesture::Click(Button::Right)],
                    3 if quick => vec![Gesture::Click(Button::Middle)],
                    _ => vec![],
                }
            }
            Touch::Drain(f) => {
                self.touch = rest(f);
                vec![]
            }
            _ => vec![],
        }
    }

    pub fn tick(&mut self, at: u64) -> Vec<Gesture> {
        if self.due().is_some_and(|d| at >= d) {
            self.touch = Touch::Idle;
            return vec![Gesture::Click(Button::Left)];
        }
        vec![]
    }

    /// Forget the gesture; fingers still down do nothing until they leave.
    fn reset(&mut self, down: &BTreeSet<i64>) {
        self.touch = if down.is_empty() { Touch::Idle } else { Touch::Drain(down.clone()) };
    }
}

/// Pointer distance from finger distance: gentle when slow, far when fast.
struct Curve {
    scale: f64,
    smoothed: f64,
    last: Option<u64>,
}

impl Curve {
    pub fn new(scale: f64) -> Curve {
        Curve { scale: if scale.is_finite() { scale.clamp(0.2, 4.0) } else { 1.0 }, smoothed: 0.0, last: None }
    }

    fn gain(&self, speed: f64) -> f64 {
        const SLOW: (f64, f64) = (0.05, 1.1);
        const FAST: (f64, f64) = (1.0, 5.0);
        let t = ((speed - SLOW.0) / (FAST.0 - SLOW.0)).clamp(0.0, 1.0);
        (SLOW.1 + (FAST.1 - SLOW.1) * t * t * (3.0 - 2.0 * t)) * self.scale
    }

    pub fn apply(&mut self, dx: f64, dy: f64, at: u64) -> Point {
        let dt = self.last.map(|l| at.saturating_sub(l) as f64);
        let speed = dx.hypot(dy) / dt.unwrap_or(16.0).clamp(4.0, 50.0);
        self.smoothed = match dt {
            Some(d) if d <= 120.0 => self.smoothed + 0.5 * (speed - self.smoothed),
            _ => speed,
        };
        self.last = Some(at);
        let g = self.gain(self.smoothed);
        (dx * g, dy * g)
    }

    fn reset(&mut self) {
        self.last = None;
        self.smoothed = 0.0;
    }
}

const FRAMES_PER_SEC: usize = 120;
const TEXT_PER_SEC: usize = 2_000;
const KEYMAPS_PER_SEC: usize = 10;
const FRAME_BYTES: usize = 12 * 1024;
const MAX_EVENTS: usize = 64;
const MAX_TEXT: usize = 1_000;
const MAX_DELTA: f64 = 2_000.0;
/// The computer lets go of everything held after 750 ms of silence.
const HOLD_EVERY: u64 = 250;
/// Finger moves inside this many milliseconds go in one frame.
const FRAME_EVERY: u64 = 8;
const BLOCKED_FOR: u64 = 20;
/// How many different characters one of the computer's keymaps holds.
const KEYMAP_CHARS: usize = 200;

#[derive(Debug, Clone, PartialEq)]
enum Ev {
    Motion(f64, f64),
    Scroll { dx: f64, dy: f64, stop: bool },
    Button(Button, bool),
    Key(u16, bool),
    Tap(u16, BTreeSet<Mod>),
    Text(Vec<char>),
}

fn scroll_json(dx: f64, dy: f64, stop: bool) -> Value {
    json!({"t": "s", "dx": dx, "dy": dy, "src": "finger", "stop": stop})
}

fn allowed(code: u16) -> bool {
    // Power, sleep, wake and suspend stay the computer's own.
    (1..=255).contains(&code) && ![116, 142, 143, 205].contains(&code)
}

/// How many keymaps the computer builds to type `text`, starting from the
/// characters its present one holds (`have`, brought up to date). It adds
/// new characters to a keymap while there is room and starts a fresh one
/// when there is not; when the present one is not known, one more is counted.
fn keymaps(have: &mut Vec<char>, unknown: bool, text: &[char]) -> usize {
    let mut n = usize::from(unknown);
    let mut changed = false;
    for c in text {
        if have.contains(c) {
            continue;
        }
        if have.len() == KEYMAP_CHARS {
            have.clear();
            changed = false;
        }
        have.push(*c);
        n += usize::from(!changed);
        changed = true;
    }
    n
}

/// Queues what the fingers and keys did and packs it into frames inside the
/// computer's limits.
#[derive(Default)]
struct Batcher {
    queue: VecDeque<Ev>,
    held_buttons: BTreeSet<Button>,
    held_keys: BTreeSet<u16>,
    scrolling: bool,
    /// What the computer has been told is held.
    sent_buttons: BTreeSet<Button>,
    sent_keys: BTreeSet<u16>,
    sent_scrolling: bool,
    carry_motion: Point,
    carry_scroll: Point,
    seq: u64,
    last_sent: Option<u64>,
    frames: VecDeque<u64>,
    texts: VecDeque<(u64, usize)>,
    maps: VecDeque<(u64, usize)>,
    keymap: Vec<char>,
    keymap_unknown: bool,
    /// When to look again after a limit stopped a frame.
    blocked_until: u64,
}

impl Batcher {
    fn motion(&mut self, dx: f64, dy: f64) {
        if !dx.is_finite() || !dy.is_finite() || (dx, dy) == (0.0, 0.0) {
            return;
        }
        if let Some(Ev::Motion(x, y)) = self.queue.back_mut() {
            *x += dx;
            *y += dy;
        } else {
            self.queue.push_back(Ev::Motion(dx, dy));
        }
    }

    fn scroll(&mut self, ddx: f64, ddy: f64) {
        if !ddx.is_finite() || !ddy.is_finite() || (ddx, ddy) == (0.0, 0.0) {
            return;
        }
        self.scrolling = true;
        if let Some(Ev::Scroll { dx, dy, stop: false }) = self.queue.back_mut() {
            *dx += ddx;
            *dy += ddy;
        } else {
            self.queue.push_back(Ev::Scroll { dx: ddx, dy: ddy, stop: false });
        }
    }

    fn scroll_end(&mut self) {
        if !std::mem::take(&mut self.scrolling) {
            return;
        }
        if let Some(Ev::Scroll { stop, .. }) = self.queue.back_mut() {
            *stop = true;
        } else {
            self.queue.push_back(Ev::Scroll { dx: 0.0, dy: 0.0, stop: true });
        }
    }

    fn button(&mut self, b: Button, down: bool) {
        if if down { self.held_buttons.insert(b) } else { self.held_buttons.remove(&b) } {
            self.queue.push_back(Ev::Button(b, down));
        }
    }

    fn click(&mut self, b: Button) {
        if !self.held_buttons.contains(&b) {
            self.queue.extend([Ev::Button(b, true), Ev::Button(b, false)]);
        }
    }

    fn key(&mut self, code: u16, down: bool) {
        if allowed(code) && if down { self.held_keys.insert(code) } else { self.held_keys.remove(&code) } {
            self.queue.push_back(Ev::Key(code, down));
        }
    }

    fn tap(&mut self, code: u16, mods: &BTreeSet<Mod>) {
        if allowed(code) {
            self.queue.push_back(Ev::Tap(code, mods.clone()));
        }
    }

    fn text(&mut self, s: &str) {
        let s = s.replace("\r\n", "\n").replace('\r', "\n");
        let clean = s.chars().filter(|c| !c.is_control() || matches!(c, '\n' | '\t'));
        if let Some(Ev::Text(t)) = self.queue.back_mut() {
            t.extend(clean);
        } else {
            let t: Vec<char> = clean.collect();
            if !t.is_empty() {
                self.queue.push_back(Ev::Text(t));
            }
        }
    }

    fn holding(&self) -> bool {
        !self.held_buttons.is_empty() || !self.held_keys.is_empty()
    }

    fn forget(&mut self) {
        self.queue.clear();
        self.held_buttons.clear();
        self.held_keys.clear();
        self.scrolling = false;
        self.sent_buttons.clear();
        self.sent_keys.clear();
        self.sent_scrolling = false;
    }

    /// The frame that lets go of everything the computer thinks is held.
    fn let_go(&mut self, now: u64) -> Option<String> {
        let mut ev = Vec::new();
        if self.sent_scrolling {
            ev.push(scroll_json(0.0, 0.0, true));
        }
        ev.extend(self.sent_buttons.iter().map(|b| json!({"t": "b", "b": b.word(), "p": false})));
        ev.extend(self.sent_keys.iter().map(|k| json!({"t": "k", "code": k, "p": false})));
        self.forget();
        self.carry_scroll = (0.0, 0.0);
        (!ev.is_empty()).then(|| self.pack(ev, now))
    }

    fn pack(&mut self, ev: Vec<Value>, now: u64) -> String {
        self.seq += 1;
        self.last_sent = Some(now);
        self.frames.push_back(now);
        json!({"seq": self.seq, "ev": ev}).to_string()
    }

    fn due(&self, now: u64) -> Option<u64> {
        if !self.queue.is_empty() {
            return Some(self.last_sent.map_or(now, |t| t + FRAME_EVERY).max(self.blocked_until));
        }
        self.holding().then(|| self.last_sent.unwrap_or(now) + HOLD_EVERY)
    }

    fn next(&mut self, now: u64) -> Option<String> {
        let old = |t: u64| now.saturating_sub(t) >= 1000;
        while self.frames.front().is_some_and(|t| old(*t)) {
            self.frames.pop_front();
        }
        while self.texts.front().is_some_and(|t| old(t.0)) {
            self.texts.pop_front();
        }
        while self.maps.front().is_some_and(|t| old(t.0)) {
            self.maps.pop_front();
        }
        if self.frames.len() >= FRAMES_PER_SEC {
            self.blocked_until = now + BLOCKED_FOR;
            return None;
        }
        let mut out: Vec<Value> = Vec::new();
        let mut bytes = 40;
        let mut text_left = TEXT_PER_SEC.saturating_sub(self.texts.iter().map(|t| t.1).sum());
        let mut maps_left = KEYMAPS_PER_SEC.saturating_sub(self.maps.iter().map(|t| t.1).sum());
        while out.len() < MAX_EVENTS {
            let Some(e) = self.queue.pop_front() else { break };
            // What this event becomes on the wire, and what is left of it.
            let (wire, left) = match e {
                Ev::Motion(dx, dy) => {
                    let (sent, rest) = split(dx, dy, &mut self.carry_motion);
                    let w = (sent != (0.0, 0.0)).then(|| json!({"t": "m", "dx": sent.0, "dy": sent.1}));
                    (w, rest.map(|(x, y)| Ev::Motion(x, y)))
                }
                Ev::Scroll { dx, dy, stop } => {
                    let (sent, rest) = split(dx, dy, &mut self.carry_scroll);
                    let ends = stop && rest.is_none();
                    let w = (sent != (0.0, 0.0) || ends).then(|| scroll_json(sent.0, sent.1, ends));
                    if w.is_some() {
                        self.sent_scrolling = !ends;
                    }
                    if ends {
                        self.carry_scroll = (0.0, 0.0);
                    }
                    (w, rest.map(|(dx, dy)| Ev::Scroll { dx, dy, stop }))
                }
                Ev::Text(t) => {
                    let mut take = t.len().min(MAX_TEXT).min(text_left);
                    let mut map = self.keymap.clone();
                    let mut cost = keymaps(&mut map, self.keymap_unknown, &t[..take]);
                    while take > 0 && cost > maps_left {
                        take /= 2;
                        map.clone_from(&self.keymap);
                        cost = keymaps(&mut map, self.keymap_unknown, &t[..take]);
                    }
                    if take == 0 {
                        self.queue.push_front(Ev::Text(t));
                        break;
                    }
                    let s: String = t[..take].iter().collect();
                    self.keymap = map;
                    self.keymap_unknown = false;
                    text_left -= take;
                    maps_left = maps_left.saturating_sub(cost);
                    self.texts.push_back((now, take));
                    self.maps.push_back((now, cost));
                    (Some(json!({"t": "text", "s": s})), (take < t.len()).then(|| Ev::Text(t[take..].to_vec())))
                }
                Ev::Button(b, p) => {
                    if p {
                        self.sent_buttons.insert(b);
                    } else {
                        self.sent_buttons.remove(&b);
                    }
                    (Some(json!({"t": "b", "b": b.word(), "p": p})), None)
                }
                Ev::Key(k, p) => {
                    if p {
                        self.sent_keys.insert(k);
                    } else {
                        self.sent_keys.remove(&k);
                    }
                    (Some(json!({"t": "k", "code": k, "p": p})), None)
                }
                Ev::Tap(k, mods) => {
                    let mut o = json!({"t": "tap", "code": k});
                    if !mods.is_empty() {
                        o["mods"] = mods.iter().map(|m| m.word()).collect();
                    }
                    (Some(o), None)
                }
            };
            if let Some(l) = left {
                self.queue.push_front(l);
            }
            if let Some(w) = wire {
                bytes += w.to_string().len() + 1;
                out.push(w);
                // One text event is at most 6 KiB of JSON, so stopping past
                // half the frame's bytes keeps every frame inside them.
                if bytes > FRAME_BYTES / 2 {
                    break;
                }
            }
        }
        if out.is_empty() {
            let due = self.queue.is_empty()
                && self.holding()
                && self.last_sent.map_or(true, |t| now.saturating_sub(t) >= HOLD_EVERY);
            if !due {
                self.blocked_until = now + BLOCKED_FOR;
                return None;
            }
            out.push(json!({"t": "hold"}));
        }
        Some(self.pack(out, now))
    }
}

/// Split a distance into what one event may carry, in hundredths, and the
/// rest; what rounding left behind is carried to the next.
fn split(dx: f64, dy: f64, carry: &mut Point) -> (Point, Option<Point>) {
    let (tx, ty) = (dx + carry.0, dy + carry.1);
    let (px, py) = (tx.clamp(-MAX_DELTA, MAX_DELTA), ty.clamp(-MAX_DELTA, MAX_DELTA));
    let round = |d: f64| (d * 100.0).round() / 100.0 + 0.0;
    let sent = (round(px), round(py));
    *carry = (px - sent.0, py - sent.1);
    let rest = (tx - px, ty - py);
    (sent, (rest != (0.0, 0.0)).then_some(rest))
}

const SCROLL_GAIN: f64 = 1.2;

/// The whole pad: fingers, buttons and keys in, frames out.
pub struct Pad {
    gestures: Gestures,
    curve: Curve,
    batch: Batcher,
    pub natural: bool,
    pub armed: BTreeSet<Mod>,
    pub locked: BTreeSet<Mod>,
    pressed: BTreeSet<Mod>,
    downs: BTreeSet<i64>,
}

impl Default for Pad {
    fn default() -> Pad {
        Pad {
            gestures: Gestures::new(),
            curve: Curve::new(1.0),
            batch: Batcher::default(),
            natural: true,
            armed: BTreeSet::new(),
            locked: BTreeSet::new(),
            pressed: BTreeSet::new(),
            downs: BTreeSet::new(),
        }
    }
}

impl Pad {
    pub fn speed(&mut self, scale: f64) {
        self.curve = Curve::new(scale);
    }

    pub fn dragging(&self) -> bool {
        self.gestures.dragging()
    }

    pub fn due(&self, now: u64) -> Option<u64> {
        [self.gestures.due(), self.batch.due(now)].into_iter().flatten().min()
    }

    pub fn down(&mut self, id: i64, x: f64, y: f64, at: u64) {
        self.downs.insert(id);
        let g = self.gestures.down(id, (x, y), at);
        self.apply(g);
    }

    pub fn moved(&mut self, id: i64, x: f64, y: f64, at: u64) {
        let g = self.gestures.moved(id, (x, y), at);
        self.apply(g);
    }

    pub fn up(&mut self, id: i64, at: u64) {
        self.downs.remove(&id);
        let g = self.gestures.up(id, at);
        self.apply(g);
        if self.downs.is_empty() {
            self.curve.reset();
        }
    }

    pub fn tick(&mut self, at: u64) {
        let g = self.gestures.tick(at);
        self.apply(g);
    }

    pub fn button(&mut self, b: Button, down: bool) {
        if down {
            self.press_mods();
            self.batch.button(b, true);
        } else {
            self.batch.button(b, false);
            self.release_mods();
        }
    }

    /// Off, on for the next key, on until tapped again.
    pub fn toggle(&mut self, m: Mod) {
        if self.locked.remove(&m) {
            self.armed.remove(&m);
        } else if !self.armed.insert(m) {
            self.locked.insert(m);
        }
    }

    pub fn tap(&mut self, code: u16) {
        self.batch.tap(code, &self.armed);
        self.armed = self.locked.clone();
    }

    pub fn text(&mut self, s: &str) {
        for c in s.chars() {
            match c {
                '\n' | '\r' => self.tap(28),
                '\t' => self.tap(15),
                _ if self.armed.is_empty() => self.batch.text(c.encode_utf8(&mut [0; 4])),
                _ => match char_key(c) {
                    Some((code, shift)) => {
                        let mut mods = self.armed.clone();
                        if shift {
                            mods.insert(Mod::Shift);
                        }
                        self.batch.tap(code, &mods);
                        self.armed = self.locked.clone();
                    }
                    None => self.batch.text(c.encode_utf8(&mut [0; 4])),
                },
            }
        }
    }

    pub fn next(&mut self, now: u64) -> Option<String> {
        self.batch.next(now)
    }

    /// Leaving the pad: the frame that lets go of what is held.
    pub fn leave(&mut self, now: u64) -> Option<String> {
        self.gestures = Gestures::new();
        self.armed.clear();
        self.locked.clear();
        self.pressed.clear();
        self.downs.clear();
        self.curve.reset();
        self.batch.let_go(now)
    }

    /// A new channel: its sequence starts again and its keymap is empty.
    pub fn fresh(&mut self) {
        self.dropped();
        self.batch.seq = 0;
        self.batch.keymap.clear();
        self.batch.keymap_unknown = false;
    }

    /// The computer let go of everything. After a pause it is not known
    /// which characters its keymap still has.
    pub fn dropped(&mut self) {
        self.gestures.reset(&self.downs);
        self.batch.forget();
        self.batch.keymap_unknown = true;
        self.batch.keymap.clear();
        self.pressed.clear();
    }

    fn apply(&mut self, gs: Vec<Gesture>) {
        for g in gs {
            match g {
                Gesture::Move { dx, dy, at } => {
                    let (x, y) = self.curve.apply(dx, dy, at);
                    self.batch.motion(x, y);
                }
                Gesture::Scroll { dx, dy } => {
                    let s = SCROLL_GAIN * if self.natural { -1.0 } else { 1.0 };
                    self.batch.scroll(s * dx, s * dy);
                }
                Gesture::ScrollEnd => self.batch.scroll_end(),
                Gesture::Click(b) => {
                    self.press_mods();
                    self.batch.click(b);
                    self.release_mods();
                }
                Gesture::Press(b) => self.button(b, true),
                Gesture::Release(b) => self.button(b, false),
            }
        }
    }

    fn press_mods(&mut self) {
        if self.pressed.is_empty() {
            self.pressed = self.armed.clone();
            for m in self.pressed.clone() {
                self.batch.key(m.code(), true);
            }
        }
    }

    fn release_mods(&mut self) {
        if self.pressed.is_empty() {
            return;
        }
        for m in std::mem::take(&mut self.pressed) {
            self.batch.key(m.code(), false);
        }
        self.armed = self.locked.clone();
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn events(p: &mut Pad, now: u64) -> Vec<Value> {
        let mut out = Vec::new();
        while let Some(f) = p.next(now) {
            let v: Value = serde_json::from_str(&f).expect("a frame is JSON");
            out.extend(v["ev"].as_array().expect("events").clone());
        }
        out
    }

    #[test]
    fn a_tap_clicks_once_it_cannot_become_a_drag() {
        let mut p = Pad::default();
        p.down(1, 100.0, 100.0, 1000);
        p.up(1, 1050);
        assert_eq!(p.next(1050), None);
        p.tick(1229);
        assert_eq!(p.next(1229), None, "held back while a second tap could follow");
        p.tick(1230);
        let e = events(&mut p, 1230);
        assert_eq!(e, vec![json!({"t":"b","b":"left","p":true}), json!({"t":"b","b":"left","p":false})]);
    }

    #[test]
    fn a_tap_then_a_held_finger_drags_and_lets_go() {
        let mut p = Pad::default();
        p.down(1, 100.0, 100.0, 0);
        p.up(1, 50);
        p.down(2, 102.0, 101.0, 150);
        assert!(p.dragging());
        p.moved(2, 140.0, 101.0, 170);
        p.up(2, 600);
        let e = events(&mut p, 600);
        assert_eq!(e.first(), Some(&json!({"t":"b","b":"left","p":true})));
        assert_eq!(e[1]["t"], "m");
        assert_eq!(e.last(), Some(&json!({"t":"b","b":"left","p":false})));
        assert_eq!(e.len(), 3);
    }

    #[test]
    fn two_fingers_tap_for_right_three_for_middle_and_slide_to_scroll() {
        for (fingers, button) in [(2, "right"), (3, "middle")] {
            let mut p = Pad::default();
            for i in 0..fingers {
                p.down(i, 100.0 + 40.0 * i as f64, 100.0, 10 * i as u64);
            }
            for i in 0..fingers {
                p.up(i, 120);
            }
            let e = events(&mut p, 120);
            assert_eq!(e.len(), 2, "{e:?}");
            assert_eq!(e[0]["b"], button);
        }
        let mut p = Pad::default();
        p.down(1, 100.0, 300.0, 0);
        p.down(2, 160.0, 300.0, 5);
        p.moved(1, 100.0, 280.0, 20);
        p.moved(2, 160.0, 280.0, 22);
        p.up(1, 60);
        p.up(2, 61);
        let e = events(&mut p, 61);
        assert_eq!(e, vec![json!({"t":"s","dx":0.0,"dy":24.0,"src":"finger","stop":true})], "natural: the page follows");
    }

    #[test]
    fn a_small_tremble_does_not_move_the_pointer_and_nothing_is_lost_when_it_starts() {
        let mut p = Pad::default();
        p.down(1, 100.0, 100.0, 0);
        p.moved(1, 102.0, 100.0, 16);
        assert_eq!(p.next(16), None);
        p.moved(1, 104.0, 100.0, 32);
        let e = events(&mut p, 32);
        assert!(e[0]["dx"].as_f64().expect("dx") >= 4.0, "the first four units are in the first move: {e:?}");
    }

    #[test]
    fn the_curve_is_gentle_when_slow_and_far_when_fast() {
        let mut c = Curve::new(1.0);
        assert!((c.apply(0.4, 0.0, 0).0 - 0.44).abs() < 0.01);
        let mut c = Curve::new(1.0);
        assert!((c.apply(40.0, 0.0, 0).0 - 200.0).abs() < 0.01);
    }

    #[test]
    fn a_held_button_is_kept_alive_and_let_go_on_leaving() {
        let mut p = Pad::default();
        p.button(Button::Left, true);
        assert!(p.next(0).is_some());
        assert_eq!(p.next(100), None);
        assert_eq!(p.due(100), Some(250));
        assert_eq!(p.next(250).as_deref(), Some(r#"{"ev":[{"t":"hold"}],"seq":2}"#));
        let last = p.leave(300).expect("lets go");
        assert!(last.contains(r#""p":false"#), "{last}");
        assert_eq!(p.leave(301), None);
    }

    #[test]
    fn an_armed_key_goes_with_one_key_and_a_locked_one_stays() {
        let mut p = Pad::default();
        p.toggle(Mod::Ctrl);
        p.text("cv");
        let e = events(&mut p, 0);
        assert_eq!(e, vec![json!({"t":"tap","code":46,"mods":["ctrl"]}), json!({"t":"text","s":"v"})]);
        p.toggle(Mod::Ctrl);
        p.toggle(Mod::Ctrl);
        p.text("cv");
        assert_eq!(events(&mut p, 1).len(), 2);
        assert!(p.armed.contains(&Mod::Ctrl));
        p.toggle(Mod::Ctrl);
        assert!(p.armed.is_empty() && p.locked.is_empty());
    }

    #[test]
    fn the_keys_of_a_shortcut_are_the_us_ones() {
        for (c, k) in [('a', 30), ('z', 44), ('1', 2), ('0', 11), ('/', 53), ('\\', 43), ('`', 41), ('p', 25), ('\'', 40)] {
            assert_eq!(char_key(c), Some((k, false)), "{c}");
        }
        assert_eq!(char_key('?'), Some((53, true)));
        assert_eq!(char_key('é'), None);
    }

    #[test]
    fn the_power_keys_are_never_sent() {
        let mut p = Pad::default();
        for k in [116, 142, 143, 205, 0, 256] {
            p.tap(k);
        }
        assert_eq!(p.next(0), None);
    }

    #[test]
    fn frames_stay_inside_the_computers_limits() {
        let mut p = Pad::default();
        p.text(&"a quick brown fox jumps over 13 lazy dogs. ".repeat(400));
        let mut typed = 0;
        for now in 0..12_000u64 {
            let Some(f) = p.next(now) else { continue };
            assert!(f.len() <= 16 * 1024);
            let v: Value = serde_json::from_str(&f).expect("json");
            let ev = v["ev"].as_array().expect("ev").clone();
            assert!(ev.len() <= 64);
            for e in &ev {
                let n = e["s"].as_str().expect("text").chars().count();
                assert!(n <= 1000);
                typed += n;
            }
        }
        assert_eq!(typed, 43 * 400, "everything typed arrives");
        assert!(p.batch.texts.iter().map(|t| t.1).sum::<usize>() <= TEXT_PER_SEC);
    }

    #[test]
    fn a_long_fast_move_is_split_and_adds_up() {
        let mut p = Pad::default();
        p.batch.motion(5000.0, -0.004);
        p.batch.motion(0.0, -0.004);
        let e = events(&mut p, 0);
        assert_eq!(e.iter().map(|e| e["dx"].as_f64().expect("dx")).sum::<f64>(), 5000.0);
        assert!(e.iter().all(|e| e["dx"].as_f64().expect("dx") <= MAX_DELTA));
        assert_eq!(e.iter().map(|e| e["dy"].as_f64().expect("dy")).sum::<f64>(), -0.01, "hundredths are carried");
    }

    #[test]
    fn a_finger_that_was_down_when_the_channel_changed_does_nothing_until_it_leaves() {
        let mut p = Pad::default();
        p.down(1, 0.0, 0.0, 0);
        p.fresh();
        p.moved(1, 50.0, 0.0, 10);
        assert_eq!(p.next(10), None);
        p.up(1, 20);
        p.down(1, 0.0, 0.0, 30);
        p.moved(1, 50.0, 0.0, 40);
        assert!(p.next(40).is_some());
    }
}
