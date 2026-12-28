//! What the app does with what it hears: from the screens, from the
//! computers, and from the clock.
//!
//! One thread owns an [`App`] and hands it one event at a time. It never
//! waits for anything: replies are matched to requests by order, which is the
//! protocol's rule, and what each is for is remembered in [`What`]. Everything
//! outside is behind [`World`], so the tests drive it with a made-up one.
//!
//! The screens send `{"do": …}` lines and get `{"ev": …}` lines. A line with
//! a `tag` is answered with `{"ev":"done","tag":…,"ok":…,"message":…}`.

use std::collections::{BTreeMap, HashMap, VecDeque};
use std::path::PathBuf;

use rime_remote_core::pairing::PairingOffer;
use rime_remote_core::wire::{Frame, MAX_PAYLOAD};
use serde_json::{json, Value};

use crate::net::{printable, NetError};
use crate::pad::{self, Button, Mod, Pad};
use crate::term::{key_bytes, paste_bytes, preview, text_bytes, Run, Terminal};
use crate::vault::{self, Computer, Vault, VaultError};

/// How often the computer on screen is asked for its sessions, and how often
/// the others are.
const LIST_NEAR: u64 = 4_000;
const LIST_FAR: u64 = 20_000;
const ASKS_NEAR: u64 = 5_000;
const PEEK: u64 = 1_500;
const STATUS: u64 = 30_000;
/// The terminal is drawn at most this often: 30 a second is smooth to read,
/// and a busy agent would otherwise keep the phone's screen working flat out.
const DRAW: u64 = 33;
/// Connections are dropped this long after the app leaves the screen. Going
/// to another app and back should not mean waiting; staying away should not
/// cost the battery.
pub const HIDDEN_DROP: u64 = 60_000;
/// And the keys are forgotten this long after it leaves the screen, or after
/// the last touch while it is on it.
pub const HIDDEN_LOCK: u64 = 300_000;
pub const IDLE_LOCK: u64 = 900_000;
const RETRIES: [u64; 6] = [500, 1_000, 2_000, 5_000, 10_000, 30_000];
/// A decision whose answer was lost with the connection is sent again on the
/// next one, under the same request id, for this long.
const RESEND_FOR: u64 = 60_000;
const REPLY_GAP: u64 = 100;
const MAX_REPLY: usize = 32 * 1024;
const MAX_ONE_SHOT: usize = 4 * 1024 * 1024;
const MAX_WAITING: usize = 200;

/// What the outside does for the app.
pub trait World {
    /// Milliseconds that only go up.
    fn now(&self) -> u64;
    /// Milliseconds since 1970.
    fn wall(&self) -> u64;
    fn emit(&mut self, v: Value);
    /// Start opening a session. The outcome comes back as [`App::dialled`].
    fn dial(&mut self, computer: &Computer, attempt: u64);
    fn send(&mut self, computer: &str, f: Frame);
    /// Close the session, or give up opening it.
    fn hang_up(&mut self, computer: &str);
    /// Start pairing. The outcome comes back as [`App::paired`].
    fn pair(&mut self, offer: PairingOffer, public_key: String, name: String);
    /// Ask this phone's own `rime-remoted` something. The outcome comes back
    /// as [`App::here`] with the same `asked`.
    fn ask_here(&mut self, line: Value, asked: u64);
    /// Whether the phone's own screen is locked.
    fn locked(&self) -> bool;
    /// A new keypair, secret first.
    fn keypair(&mut self) -> Option<([u8; 32], String)>;
    /// A name nobody has used before.
    fn unique(&mut self) -> String;
}

type Tag = Option<Value>;

/// `rime-remoted` starts its messages in lower case and ends them bare.
fn sentence(why: &str) -> String {
    let mut c = why.chars();
    let first = c.next().map(|c| c.to_uppercase().to_string()).unwrap_or_default();
    format!("{first}{}.", c.as_str().trim_end_matches('.'))
}

/// Pairing this phone with a computer as two Rime computers, which is what
/// moves earbuds, copies and files between them. It is this phone's own
/// `rime-remoted` that pairs; here is only the asking.
struct Joining {
    code: String,
    /// Addresses not tried yet.
    left: Vec<String>,
    tag: Tag,
}

/// Something done to a session that was picked on screen. It is done only
/// after a fresh list says the session is still the same one.
#[derive(Debug, Clone, PartialEq)]
enum Act {
    Reply(String),
    Signal(String),
    Rename(Option<String>),
    Attach,
}

/// What a control reply answers.
#[derive(Debug)]
enum What {
    RemoteHello,
    Hello,
    List,
    ListFor { id: u64, started: i64, act: Act, tag: Tag },
    Peek { id: u64, started: i64 },
    NexPending,
    Requests,
    Grants,
    SystemGrants,
    Decision(String),
    Done { say: &'static str, tag: Tag, then_ask: bool },
    Started(Tag),
    Projects,
    Profiles,
    Status,
    Lock(Tag),
    Attach,
    Pad,
    Large,
    Nothing,
}

#[derive(Debug, Clone, PartialEq)]
enum Phase {
    Off,
    Connecting,
    Up,
    /// Trying again at this time.
    Waiting(u64),
    /// The computer does not accept this phone. Only a person tries again.
    NotAccepted,
}

#[derive(Debug, Clone)]
struct Approval {
    fingerprint: Option<String>,
    view: Value,
}

/// An approval answered here whose outcome is not known yet.
#[derive(Debug, Clone)]
struct Decision {
    line: String,
    allow: bool,
    at: u64,
    tag: Tag,
    /// Whether the line is on its way on the present connection.
    sent: bool,
}

struct Link {
    phase: Phase,
    attempt: u64,
    tries: usize,
    detail: String,
    route: String,
    waiting: VecDeque<(Option<u32>, What)>,
    next_channel: u32,
    agentd: Vec<String>,
    remote: Vec<String>,
    greeted: bool,
    input_on: Option<bool>,
    sessions: Option<Vec<Value>>,
    approvals: BTreeMap<String, Approval>,
    requests: Vec<Value>,
    grants: Value,
    system: Vec<Value>,
    status: Value,
    projects: Value,
    profiles: Value,
    decisions: HashMap<String, Decision>,
    /// An answer too large for a control frame, arriving on its channel.
    large: Option<(u32, Vec<u8>)>,
    next_list: u64,
    next_asks: u64,
    next_status: u64,
    /// The Return that follows a reply on a computer that cannot do both.
    returns: Vec<(u64, u64)>,
}

impl Link {
    fn new() -> Link {
        Link {
            phase: Phase::Off,
            attempt: 0,
            tries: 0,
            detail: String::new(),
            route: String::new(),
            waiting: VecDeque::new(),
            next_channel: 1,
            agentd: Vec::new(),
            remote: Vec::new(),
            greeted: false,
            input_on: None,
            sessions: None,
            approvals: BTreeMap::new(),
            requests: Vec::new(),
            grants: json!({}),
            system: Vec::new(),
            status: Value::Null,
            projects: Value::Null,
            profiles: Value::Null,
            decisions: HashMap::new(),
            large: None,
            next_list: 0,
            next_asks: 0,
            next_status: 0,
            returns: Vec::new(),
        }
    }

    fn has(&self, feature: &str) -> bool {
        self.agentd.iter().chain(&self.remote).any(|f| f == feature)
    }

    fn expects(&self, f: impl Fn(&What) -> bool) -> bool {
        self.waiting.iter().any(|(_, w)| f(w))
    }
}

#[derive(Debug, Clone, PartialEq)]
enum TermPhase {
    Opening,
    Live,
    /// The connection went; it attaches again when it is back.
    Lost,
    Ended(String),
}

struct Term {
    computer: String,
    id: u64,
    started: i64,
    channel: Option<u32>,
    phase: TermPhase,
    screen: Terminal,
    back: usize,
    drawn: Vec<Vec<Run>>,
    next_draw: u64,
    dirty: bool,
}

#[derive(Debug, Clone, PartialEq)]
enum PadPhase {
    Connecting,
    Ready,
    Paused,
    Unsupported,
    /// Off for this phone, and the command that turns it on.
    GrantOff(String),
    Waiting { why: String, message: String, until: u64 },
    Ended(String),
    Lost,
}

struct PadOn {
    computer: String,
    channel: Option<u32>,
    phase: PadPhase,
    pad: Pad,
    lines: Vec<u8>,
}

pub struct App<W: World> {
    pub world: W,
    dir: PathBuf,
    phone: String,
    vault: Option<Vault>,
    links: HashMap<String, Link>,
    /// The computer whose page is open.
    near: Option<String>,
    /// The session whose recent output is shown.
    watch: Option<(String, u64, i64)>,
    next_peek: u64,
    term: Option<Term>,
    pad: Option<PadOn>,
    pad_speed: f64,
    pad_natural: bool,
    pairing: Option<(Computer, Tag)>,
    joining: Option<Joining>,
    /// Whether `rime-remoted` here is being asked for its computers, and the
    /// keys of the ones it has. `None` while it has not said.
    looking: bool,
    /// Counts what was asked of it, so that an answer to something given up
    /// (the phone locked meanwhile) is not taken for the answer to the next.
    asked: u64,
    joined: Option<Vec<String>>,
    visible: bool,
    /// When it left the screen, and when a person last touched it.
    hidden_at: u64,
    touched_at: u64,
    said: HashMap<String, String>,
}

fn text(v: &Value, k: &str) -> String {
    v[k].as_str().unwrap_or_default().to_string()
}

fn some_text(v: &Value, k: &str) -> Option<String> {
    v[k].as_str().filter(|s| !s.trim().is_empty()).map(str::to_string)
}

fn list(v: &Value) -> Vec<Value> {
    v.as_array().cloned().unwrap_or_default()
}

fn words(v: &Value) -> Vec<String> {
    list(v).iter().filter_map(|w| w.as_str()).map(printable).collect()
}

/// `name`, at most `max` characters, without what could disguise it.
fn shown(name: &str, max: usize) -> Option<String> {
    let s: String = printable(name).chars().take(max).collect();
    let s = s.trim().to_string();
    (!s.is_empty()).then_some(s)
}

fn agent_name(id: &str) -> String {
    match id {
        "claude" => "Claude".into(),
        "codex" => "Codex".into(),
        "opencode" => "OpenCode".into(),
        "gemini" => "Gemini".into(),
        "generic" => "Command".into(),
        _ => printable(id),
    }
}

/// The word, and the colour's name, for a session's state. Only what the
/// computer published is ever shown: nothing here guesses that an agent
/// wants something.
fn state_words(state: &str) -> (&'static str, &'static str) {
    match state {
        "starting" => ("starting", "info"),
        "working" => ("working", "info"),
        "waiting_for_user" => ("waiting for you", "warning"),
        "permission_request" => ("needs permission", "attention"),
        "complete" => ("complete", "success"),
        "failed" => ("failed", "danger"),
        "exited" => ("exited", "subtext"),
        _ => ("unknown", "subtext"),
    }
}

fn session_view(s: &Value) -> Value {
    let state = text(s, "state");
    let (label, tone) = state_words(&state);
    let place = some_text(s, "project_name").or_else(|| some_text(s, "project")).unwrap_or_else(|| text(s, "cwd"));
    let place = printable(place.trim_end_matches('/').rsplit('/').next().unwrap_or_default());
    let agent = agent_name(s["agent"].as_str().unwrap_or("generic"));
    let own = if place.is_empty() { agent.clone() } else { format!("{agent} · {place}") };
    let named = shown(&text(s, "name"), 64).or_else(|| shown(&text(s, "title"), 80));
    json!({
        "id": s["id"], "started": s["started"], "last": s["last_activity"],
        "name": named.clone().unwrap_or_else(|| own.clone()), "sub": if named.is_some() { own } else { String::new() },
        "own_name": shown(&text(s, "name"), 64),
        "agent": agent, "place": place, "state": state, "label": label, "tone": tone,
        "needs": matches!(state.as_str(), "waiting_for_user" | "permission_request"),
        "live": s["exit_code"].is_null() && s["exit_signal"].is_null(),
        "paused": s["paused"] == true,
        "detail": shown(&text(s, "detail"), 200),
        "model": shown(&text(&s["telemetry"], "model"), 40),
        "context": s["telemetry"]["context_pct"],
        "branch": shown(&text(&s["telemetry"], "branch"), 60),
        "sandbox": shown(&text(s, "sandbox"), 40),
    })
}

fn over(state: &str) -> bool {
    matches!(state, "complete" | "failed" | "exited")
}

/// What a root request would do, in words. It is shown and cannot be
/// answered here.
fn effect(r: &Value) -> String {
    let p = words(&r["packages"]).join(", ");
    match r["verb"].as_str().unwrap_or_default() {
        "install" => format!("Install {p}"),
        "remove" => format!("Remove {p}"),
        "pkg_upgrade" => "Bring every installed package up to date".into(),
        "pkg_rebuild" => "Rebuild the installed packages".into(),
        "pkg_rollback" => "Go back to the previous installed packages".into(),
        "pin" => "Keep the current version of the system".into(),
        "rollback" => "Start the previous version of the system next time".into(),
        "update" => "Update the system and firmware".into(),
        v => format!("Run {}", printable(&v.replace('_', "-"))),
    }
}

/// The command that turns the touchpad on, with the phone's name quoted for
/// a shell.
fn grant_command(name: &str) -> String {
    let plain = !name.is_empty() && name.chars().all(|c| c.is_ascii_alphanumeric() || "._-@+=:,/%".contains(c));
    let word = if plain { name.to_string() } else { format!("'{}'", name.replace('\'', r"'\''")) };
    format!("rime remote devices grant {word} input on")
}

fn error_of(v: &Value) -> Option<(String, String)> {
    (v["reply"] == "error").then(|| {
        let m = printable(v["message"].as_str().unwrap_or("The computer refused and did not say why."));
        (text(v, "kind"), m)
    })
}

impl<W: World> App<W> {
    pub fn new(world: W, dir: PathBuf, phone: String) -> App<W> {
        let now = world.now();
        App {
            world,
            dir,
            phone,
            vault: None,
            links: HashMap::new(),
            near: None,
            watch: None,
            next_peek: 0,
            term: None,
            pad: None,
            pad_speed: 1.0,
            pad_natural: true,
            pairing: None,
            joining: None,
            looking: false,
            asked: 0,
            joined: None,
            visible: true,
            hidden_at: now,
            touched_at: now,
            said: HashMap::new(),
        }
    }

    // ---- what the screens are told -------------------------------------

    /// Say `v` when it is not what was said last under this name.
    fn say(&mut self, name: String, v: Value) {
        let s = v.to_string();
        if self.said.get(&name) != Some(&s) {
            self.said.insert(name, s);
            self.world.emit(v);
        }
    }

    fn done(&mut self, tag: Tag, ok: bool, message: &str) {
        if let Some(tag) = tag {
            self.world.emit(json!({"ev": "done", "tag": tag, "ok": ok, "message": message}));
        }
    }

    pub fn show(&mut self) {
        let vault = match &self.vault {
            Some(_) => "open",
            None if vault::exists(&self.dir) => "locked",
            None => "none",
        };
        let computers: Vec<Computer> = self.vault.as_ref().map(|v| v.computers.clone()).unwrap_or_default();
        let mut rows = Vec::new();
        for c in &computers {
            let l = self.links.entry(c.id.clone()).or_insert_with(Link::new);
            let phase = match l.phase {
                Phase::Off => "off",
                Phase::Connecting => "connecting",
                Phase::Up => "up",
                Phase::Waiting(_) => "waiting",
                Phase::NotAccepted => "refused",
            };
            let live = |f: &str| l.sessions.iter().flatten().filter(|s| s[f] == true).count();
            rows.push(json!({
                "id": c.id, "name": c.name, "phase": phase, "detail": l.detail, "relay": l.route == "relay",
                "known": l.sessions.is_some(), "live": live("live"), "needs": live("needs") + l.approvals.len(),
                "can": {
                    "approve": l.has("nex"), "touchpad": l.has("phone_input"), "rename": l.has("rename"),
                    "tail": l.has("peek"), "lock": l.has("machine_lock"),
                },
                "status": l.status, "joined": self.joined.as_ref().map(|j| j.contains(&c.key)),
            }));
        }
        self.say("state".into(), json!({"ev": "state", "vault": vault, "computers": rows, "pairing": self.pairing.is_some(), "joining": self.joining.is_some()}));
        for c in &computers {
            let l = &self.links[&c.id];
            let sessions = json!({"ev": "sessions", "computer": c.id, "list": l.sessions});
            let approvals: Vec<Value> = l
                .approvals
                .iter()
                .map(|(id, a)| {
                    let mut v = a.view.clone();
                    v["deciding"] = l.decisions.get(id).map_or(Value::Null, |d| json!(if d.allow { "allow" } else { "deny" }));
                    v
                })
                .collect();
            let asks = json!({
                "ev": "asks", "computer": c.id, "approvals": approvals, "requests": l.requests,
                "grants": l.grants, "system": l.system,
            });
            let start = json!({"ev": "start", "computer": c.id, "projects": l.projects, "agents": l.profiles});
            self.say(format!("sessions {}", c.id), sessions);
            self.say(format!("asks {}", c.id), asks);
            self.say(format!("start {}", c.id), start);
        }
        if let Some(p) = &self.pad {
            let (phase, message, command) = match &p.phase {
                PadPhase::Connecting => ("connecting", String::new(), String::new()),
                PadPhase::Ready => ("ready", String::new(), String::new()),
                PadPhase::Paused => ("paused", String::new(), String::new()),
                PadPhase::Unsupported => ("unsupported", String::new(), String::new()),
                PadPhase::GrantOff(c) => ("off", String::new(), c.clone()),
                PadPhase::Waiting { why, message, .. } => (why.as_str(), message.clone(), String::new()),
                PadPhase::Ended(m) => ("ended", m.clone(), String::new()),
                PadPhase::Lost => ("lost", String::new(), String::new()),
            };
            let mods = |s: &std::collections::BTreeSet<Mod>| s.iter().map(|m| m.word()).collect::<Vec<_>>();
            let v = json!({
                "ev": "pad", "phase": phase, "message": message, "command": command,
                "armed": mods(&p.pad.armed), "locked": mods(&p.pad.locked), "dragging": p.pad.dragging(),
            });
            self.say("pad".into(), v);
        }
    }

    // ---- the clock -----------------------------------------------------

    /// When [`App::tick`] next has something to do.
    pub fn due(&self) -> Option<u64> {
        let now = self.world.now();
        let mut at: Vec<u64> = Vec::new();
        if self.vault.is_some() {
            at.push(if self.visible { self.touched_at + IDLE_LOCK } else { self.hidden_at + HIDDEN_LOCK });
            if !self.visible && self.links.values().any(|l| l.phase != Phase::Off) {
                at.push(self.hidden_at + HIDDEN_DROP);
            }
        }
        for l in self.links.values() {
            at.extend(l.returns.iter().map(|r| r.0));
            match l.phase {
                Phase::Waiting(t) if self.visible => at.push(t),
                Phase::Up if self.visible && l.greeted => {
                    at.extend([l.next_list, l.next_status]);
                    if l.next_asks != u64::MAX {
                        at.push(l.next_asks);
                    }
                }
                _ => {}
            }
        }
        if self.visible && self.watch.as_ref().is_some_and(|w| self.up(&w.0)) {
            at.push(self.next_peek);
        }
        if let Some(t) = self.term.as_ref().filter(|t| t.dirty) {
            at.push(t.next_draw);
        }
        if let Some(p) = &self.pad {
            match p.phase {
                PadPhase::Waiting { until, .. } => at.push(until),
                PadPhase::Ready => at.extend(p.pad.due(now)),
                _ => {}
            }
        }
        at.into_iter().min()
    }

    pub fn tick(&mut self) {
        let now = self.world.now();
        if self.vault.is_some() {
            let gone = !self.visible && now >= self.hidden_at + HIDDEN_LOCK;
            let idle = self.visible && now >= self.touched_at + IDLE_LOCK;
            if gone || idle || self.world.locked() {
                self.lock();
            } else if !self.visible && now >= self.hidden_at + HIDDEN_DROP {
                self.drop_links();
            }
        }
        for id in self.ids() {
            self.tick_link(&id, now);
        }
        if let Some((c, id, started)) = self.watch.clone() {
            if self.visible && now >= self.next_peek && self.up(&c) {
                let l = &self.links[&c];
                if l.has("peek") && !l.expects(|w| matches!(w, What::Peek { .. })) {
                    self.ask(&c, json!({"cmd": "peek", "id": id, "bytes": 8192}), What::Peek { id, started });
                }
                self.next_peek = now + PEEK;
            }
        }
        if self.term.as_ref().is_some_and(|t| t.dirty && now >= t.next_draw) {
            self.draw();
        }
        self.tick_pad(now);
        self.show();
    }

    fn tick_link(&mut self, id: &str, now: u64) {
        let near = self.near.as_deref() == Some(id);
        let visible = self.visible;
        let Some(l) = self.links.get_mut(id) else { return };
        if matches!(l.phase, Phase::Waiting(t) if visible && now >= t) {
            return self.dial(id);
        }
        if l.phase != Phase::Up {
            return;
        }
        let due: Vec<u64> = l.returns.iter().filter(|r| now >= r.0).map(|r| r.1).collect();
        l.returns.retain(|r| now < r.0);
        let mut asks: Vec<(Value, What)> = due
            .into_iter()
            .map(|session| (json!({"cmd": "input", "id": session, "data": "\r"}), What::Nothing))
            .collect();
        if visible && l.greeted {
            if now >= l.next_list {
                l.next_list = now + if near { LIST_NEAR } else { LIST_FAR };
                if !l.expects(|w| matches!(w, What::List | What::ListFor { .. })) {
                    asks.push((json!({"cmd": "list"}), What::List));
                }
            }
            if now >= l.next_asks {
                l.next_asks = now + if near { ASKS_NEAR } else { LIST_FAR };
                if l.has("nex") && !l.expects(|w| matches!(w, What::NexPending | What::Large)) && l.large.is_none() {
                    asks.push((nex("tools.pending", json!({})), What::NexPending));
                }
                if near && !l.expects(|w| matches!(w, What::Requests | What::Grants | What::SystemGrants)) {
                    asks.push((json!({"cmd": "requests"}), What::Requests));
                    asks.push((json!({"cmd": "grants"}), What::Grants));
                    asks.push((json!({"cmd": "system_grants"}), What::SystemGrants));
                }
            }
            if now >= l.next_status {
                l.next_status = now + STATUS;
                if l.has("machine_status") && !l.expects(|w| matches!(w, What::Status)) {
                    asks.push((json!({"cmd": "machine_status"}), What::Status));
                }
            }
        }
        for (line, what) in asks {
            self.ask(id, line, what);
        }
    }

    // ---- sending -------------------------------------------------------

    fn ids(&self) -> Vec<String> {
        self.vault.iter().flat_map(|v| &v.computers).map(|c| c.id.clone()).collect()
    }

    fn up(&self, computer: &str) -> bool {
        self.links.get(computer).is_some_and(|l| l.phase == Phase::Up)
    }

    /// Send a request. The caller has checked the connection is up.
    fn ask(&mut self, computer: &str, line: Value, what: What) {
        self.ask_line(computer, line.to_string(), what);
    }

    fn ask_line(&mut self, computer: &str, line: String, what: What) {
        debug_assert!(!line.contains("\"decide\""), "a phone may not decide a root request");
        let Some(l) = self.links.get_mut(computer) else { return };
        l.waiting.push_back((None, what));
        self.world.send(computer, Frame::Control(line.into_bytes()));
    }

    fn open(&mut self, computer: &str, line: String, what: What) -> u32 {
        let Some(l) = self.links.get_mut(computer) else { return 0 };
        let channel = l.next_channel;
        l.next_channel += 1;
        l.waiting.push_back((Some(channel), what));
        self.world.send(computer, Frame::Open { channel, request: line.into_bytes() });
        channel
    }

    fn close(&mut self, computer: &str, channel: u32) {
        self.world.send(computer, Frame::Close { channel, reason: String::new() });
    }

    // ---- connections ---------------------------------------------------

    fn dial(&mut self, id: &str) {
        let Some(c) = self.vault.as_ref().and_then(|v| v.computers.iter().find(|c| c.id == id)).cloned() else { return };
        let l = self.links.entry(id.into()).or_insert_with(Link::new);
        l.phase = Phase::Connecting;
        l.attempt += 1;
        let attempt = l.attempt;
        self.world.dial(&c, attempt);
    }

    fn dial_all(&mut self) {
        for id in self.ids() {
            let l = self.links.entry(id.clone()).or_insert_with(Link::new);
            if matches!(l.phase, Phase::Off | Phase::Waiting(_)) {
                l.tries = 0;
                self.dial(&id);
            }
        }
    }

    /// Whether a session being opened is still wanted: it is not when it was
    /// given up on, or replaced by a newer attempt, while it was on its way.
    pub fn wants(&self, id: &str, attempt: u64) -> bool {
        self.links.get(id).is_some_and(|l| l.attempt == attempt && l.phase == Phase::Connecting)
    }

    /// A session was opened (what the computer calls itself, and the way
    /// there), or was not.
    pub fn dialled(&mut self, id: &str, attempt: u64, r: Result<(String, String), NetError>) {
        let now = self.world.now();
        if !self.wants(id, attempt) {
            return;
        }
        let Some(l) = self.links.get_mut(id) else { return };
        match r {
            Ok((machine, route)) => {
                l.phase = Phase::Up;
                l.detail.clear();
                l.waiting.clear();
                l.next_channel = 1;
                l.greeted = false;
                (l.next_list, l.next_asks, l.next_status) = (now, now, now);
                l.route = if route == "relay" { "relay".into() } else { "lan".into() };
                self.remember(id, |c| {
                    c.last = Some(route);
                    if !machine.is_empty() {
                        c.name = machine;
                    }
                });
                self.ask(id, json!({"cmd": "remote_hello"}), What::RemoteHello);
                self.ask(id, json!({"cmd": "hello"}), What::Hello);
            }
            Err(NetError::NotAccepted) => {
                l.phase = Phase::NotAccepted;
                l.detail = NetError::NotAccepted.to_string();
                self.pad_lost(id);
            }
            Err(e) => {
                l.detail = e.to_string();
                l.phase = Phase::Waiting(now + RETRIES[l.tries.min(RETRIES.len() - 1)]);
                l.tries += 1;
                self.pad_lost(id);
            }
        }
        self.show();
    }

    /// Change what is kept about a computer, and save it if that changed
    /// anything. A failure to save costs a slower start next time.
    fn remember(&mut self, id: &str, f: impl FnOnce(&mut Computer)) {
        let Some(v) = &mut self.vault else { return };
        let Some(c) = v.computers.iter_mut().find(|c| c.id == id) else { return };
        let was = (c.last.clone(), c.name.clone(), c.lan.clone());
        f(c);
        if was != (c.last.clone(), c.name.clone(), c.lan.clone()) {
            if let Err(e) = v.save() {
                eprintln!("rime-computers-link: {e}");
            }
        }
    }

    pub fn lost(&mut self, id: &str, attempt: u64, why: &str) {
        let now = self.world.now();
        let Some(l) = self.links.get_mut(id).filter(|l| l.attempt == attempt && l.phase == Phase::Up) else { return };
        l.phase = Phase::Waiting(now + RETRIES[0]);
        // The first retry is quick only for a connection that had worked: one
        // that keeps dropping at once backs off.
        l.tries = if l.greeted { 1 } else { l.tries + 1 };
        if !l.greeted {
            l.phase = Phase::Waiting(now + RETRIES[l.tries.min(RETRIES.len() - 1)]);
        }
        l.detail = format!("The connection dropped ({}).", printable(why));
        self.forget_connection(id);
        self.show();
    }

    /// Everything that belonged to a connection that is gone. What was being
    /// done is answered: nothing is left looking as if it might still happen.
    fn forget_connection(&mut self, id: &str) {
        let Some(l) = self.links.get_mut(id) else { return };
        l.large = None;
        l.returns.clear();
        for d in l.decisions.values_mut() {
            d.sent = false;
        }
        let waiting = std::mem::take(&mut l.waiting);
        for (_, w) in waiting {
            match w {
                What::ListFor { tag, act: Act::Reply(_), .. } => {
                    self.done(tag, false, "The connection dropped before the reply was sent.")
                }
                What::ListFor { tag, .. } => self.done(tag, false, "The connection dropped before that was done."),
                What::Done { tag, .. } | What::Started(tag) | What::Lock(tag) => {
                    self.done(tag, false, "The connection dropped before the computer answered. Check there whether it was done.")
                }
                _ => {}
            }
        }
        if let Some(t) = self.term.as_mut().filter(|t| t.computer == id && !matches!(t.phase, TermPhase::Ended(_))) {
            t.channel = None;
            t.phase = TermPhase::Lost;
            t.dirty = true;
        }
        self.pad_lost(id);
    }

    fn pad_lost(&mut self, id: &str) {
        if let Some(p) = self.pad.as_mut().filter(|p| p.computer == id) {
            p.channel = None;
            p.phase = PadPhase::Lost;
            p.pad.dropped();
        }
    }

    fn drop_links(&mut self) {
        for id in self.ids() {
            if self.links.get(&id).is_some_and(|l| l.phase != Phase::Off) {
                if let Some(l) = self.links.get_mut(&id) {
                    l.phase = Phase::Off;
                    l.detail.clear();
                }
                self.let_go_of_pad(&id);
                self.forget_connection(&id);
                self.world.hang_up(&id);
            }
        }
    }

    /// Forget the keys and everything learned with them.
    fn lock(&mut self) {
        self.drop_links();
        self.vault = None;
        self.links.clear();
        self.near = None;
        self.watch = None;
        self.term = None;
        self.pad = None;
        self.pairing = None;
        self.joining = None;
        self.looking = false;
        self.asked += 1;
        self.joined = None;
        self.said.clear();
        self.world.emit(json!({"ev": "locked"}));
    }

    // ---- what a computer says ------------------------------------------

    pub fn frame(&mut self, id: &str, attempt: u64, f: Frame) {
        if !self.links.get(id).is_some_and(|l| l.attempt == attempt && l.phase == Phase::Up) {
            return;
        }
        match f {
            Frame::Control(line) => {
                let Some((channel, what)) = self.links.get_mut(id).and_then(|l| l.waiting.pop_front()) else { return };
                let v = serde_json::from_slice(&line).unwrap_or(Value::Null);
                self.reply(id, channel, what, v);
            }
            Frame::Data { channel, bytes } => self.data(id, channel, &bytes),
            Frame::Close { channel, reason } => {
                // One that answers an `Open` nobody has answered yet.
                let at = self.links.get(id).and_then(|l| l.waiting.iter().position(|(c, _)| *c == Some(channel)));
                if let Some(what) = at.and_then(|at| self.links.get_mut(id)?.waiting.remove(at)) {
                    let message = if reason.is_empty() { "The computer closed it without saying why.".into() } else { printable(&reason) };
                    self.reply(id, Some(channel), what.1, json!({"reply": "error", "kind": "", "message": message}));
                } else {
                    self.closed(id, channel, &reason);
                }
            }
            Frame::Open { .. } | Frame::Ping { .. } | Frame::Pong { .. } => {}
        }
        self.show();
    }

    fn reply(&mut self, id: &str, channel: Option<u32>, what: What, v: Value) {
        let now = self.world.now();
        let error = error_of(&v);
        let near = self.near.as_deref() == Some(id);
        let Some(l) = self.links.get_mut(id) else { return };
        match what {
            What::RemoteHello => {
                l.remote = words(&v["features"]);
                l.input_on = v["input"].as_str().map(|s| s == "on");
                let lan: Vec<String> = words(&v["lan"])
                    .into_iter()
                    .filter(|a| (1..=64).contains(&a.len()) && !a.contains(char::is_whitespace))
                    .take(8)
                    .collect();
                // The computer proved its key before saying this, so where
                // it says it lives now is believed.
                if !lan.is_empty() {
                    self.remember(id, |c| c.lan = lan);
                }
            }
            What::Hello => {
                l.agentd = words(&v["features"]);
                l.greeted = true;
                l.tries = 0;
                if near {
                    self.ask_start(id);
                }
                self.resume(id);
            }
            What::List => {
                if error.is_none() && v["sessions"].is_array() {
                    self.take_list(id, &v);
                }
            }
            What::ListFor { id: session, started, act, tag } => {
                if let Some((_, m)) = error {
                    if act == Act::Attach {
                        self.term_over(&m);
                    }
                    return self.done(tag, false, &m);
                }
                self.take_list(id, &v);
                self.act(id, session, started, act, tag);
            }
            What::Peek { id: session, started } => {
                if self.watch.as_ref() != Some(&(id.to_string(), session, started)) || error.is_some() {
                    return;
                }
                let Some(data) = base64(&text(&v, "data")) else { return };
                let size = |k: &str, d: u64| v[k].as_u64().unwrap_or(d).clamp(1, 500) as usize;
                let lines = preview(&data, size("cols", 80), size("rows", 24), data.len() >= 8192, 60);
                self.say("tail".into(), json!({"ev": "tail", "computer": id, "id": session, "lines": lines}));
            }
            What::NexPending => match error {
                Some((kind, _)) if kind == "too_large" => {
                    self.open(id, nex("tools.pending", json!({})).to_string(), What::Large);
                }
                Some(_) => {}
                None => self.take_approvals(id, &v["response"]),
            },
            What::Large => match channel {
                Some(c) if v["reply"] == "streaming" => l.large = Some((c, Vec::new())),
                _ => {}
            },
            What::Requests => {
                if error.is_none() {
                    l.requests = list(&v["requests"])
                        .iter()
                        .filter(|r| r["decision"] == "pending")
                        .map(|r| {
                            json!({
                                "id": r["id"], "effect": effect(r), "reason": shown(&text(r, "reason"), 200),
                                "agent": some_text(r, "agent").map(|a| agent_name(&a)),
                                "project": some_text(r, "project").map(|p| printable(p.rsplit('/').next().unwrap_or(&p))),
                            })
                        })
                        .collect();
                }
            }
            What::Grants => {
                if let (None, Some(p)) = (&error, v["projects"].as_object()) {
                    l.grants = p.iter().filter(|(_, k)| !list(k).is_empty()).map(|(p, k)| (p.clone(), json!(words(k)))).collect::<serde_json::Map<_, _>>().into();
                }
            }
            What::SystemGrants => {
                if error.is_none() {
                    l.system = list(&v["grants"])
                        .iter()
                        .filter(|g| g["closed"].is_null())
                        .map(|g| {
                            json!({
                                "id": g["id"], "everything": g["kind"] == "break_glass",
                                "agent": agent_name(&text(g, "agent")), "what": words(&g["capabilities"]),
                                "expires": g["expires_ms"],
                            })
                        })
                        .collect();
                }
            }
            What::Decision(approval) => self.decided(id, &approval, &v),
            What::Done { say, tag, then_ask } => {
                l.next_list = now;
                if then_ask {
                    l.next_asks = now;
                }
                match error {
                    Some((_, m)) => self.done(tag, false, &m),
                    None => self.done(tag, true, say),
                }
            }
            What::Started(tag) => {
                l.next_list = now;
                match error {
                    Some((_, m)) => self.done(tag, false, &m),
                    None => {
                        if let Some(tag) = tag {
                            self.world.emit(json!({
                                "ev": "done", "tag": tag, "ok": true, "message": "Started.",
                                "session": {"id": v["id"], "started": v["started"]},
                            }));
                        }
                    }
                }
            }
            What::Projects => {
                let mut p = list(&v["projects"]);
                p.sort_by_key(|p| std::cmp::Reverse(p["last_opened"].as_i64().unwrap_or(0)));
                l.projects = p
                    .iter()
                    .map(|p| json!({"root": text(p, "root"), "name": shown(&text(p, "name"), 60).unwrap_or_else(|| printable(&text(p, "root")))}))
                    .collect();
            }
            What::Profiles => {
                // One that needs its command typed is started at the computer.
                l.profiles = list(&v["profiles"])
                    .iter()
                    .filter(|p| p["command_required"] != true)
                    .map(|p| json!({"agent": text(p, "agent"), "name": printable(&text(p, "display")), "found": p["program_found"] == true}))
                    .collect();
            }
            What::Status => {
                if error.is_none() {
                    l.status = json!({
                        "battery": v["battery"]["percent"], "charging": v["battery"]["state"] == "charging",
                        "locked": v["locked"], "update": v["update"],
                    });
                }
            }
            What::Lock(tag) => {
                l.next_status = now;
                match error {
                    Some((_, m)) => self.done(tag, false, &m),
                    None if v["locked"] == true => self.done(tag, true, "Locked."),
                    None => self.done(tag, true, "Asked it to lock. It did not confirm that it did."),
                }
            }
            What::Attach => {
                let Some(t) = self.term.as_mut().filter(|t| t.computer == id && t.channel == channel) else {
                    // Closed on screen before the computer answered.
                    if let (Some(c), "attached") = (channel, text(&v, "reply").as_str()) {
                        self.close(id, c);
                    }
                    return;
                };
                if v["reply"] == "attached" {
                    t.phase = TermPhase::Live;
                    t.dirty = true;
                } else {
                    let m = error.map_or("The computer did not open the terminal.".into(), |e| e.1);
                    self.term_over(&m);
                }
            }
            What::Pad => self.pad_opened(id, channel, &v),
            What::Nothing => {}
        }
    }

    fn data(&mut self, id: &str, channel: u32, bytes: &[u8]) {
        let now = self.world.now();
        if let Some(t) = self.term.as_mut().filter(|t| t.computer == id && t.channel == Some(channel)) {
            t.screen.feed(bytes);
            let answers = t.screen.take_responses();
            // Fifteen milliseconds lets one repaint arrive whole; a stream
            // is still drawn at the limit.
            if !t.dirty {
                t.dirty = true;
                t.next_draw = t.next_draw.max(now + 15);
            }
            // Scrolled back, the view stays on what is being read.
            t.back = t.back.min(t.screen.history());
            self.type_bytes(&answers);
        } else if self.pad.as_ref().is_some_and(|p| p.computer == id && p.channel == Some(channel)) {
            self.pad_heard(bytes);
        } else if let Some(l) = self.links.get_mut(id) {
            if let Some((_, body)) = l.large.as_mut().filter(|(c, _)| *c == channel) {
                body.extend_from_slice(bytes);
                if body.len() > MAX_ONE_SHOT {
                    l.large = None;
                    self.close(id, channel);
                }
            }
        }
    }

    fn closed(&mut self, id: &str, channel: u32, reason: &str) {
        let now = self.world.now();
        if self.term.as_ref().is_some_and(|t| t.computer == id && t.channel == Some(channel)) {
            let m = if reason.is_empty() { "This session has ended.".into() } else { printable(reason) };
            self.term_over(&m);
            if let Some(l) = self.links.get_mut(id) {
                l.next_list = now;
            }
        } else if let Some(p) = self.pad.as_mut().filter(|p| p.computer == id && p.channel == Some(channel)) {
            p.channel = None;
            p.pad.dropped();
            if matches!(p.phase, PadPhase::Ready | PadPhase::Paused | PadPhase::Connecting) {
                p.phase = PadPhase::Waiting { why: "other".into(), message: String::new(), until: now + 4_000 };
            }
        } else if let Some(l) = self.links.get_mut(id) {
            if l.large.as_ref().is_some_and(|(c, _)| *c == channel) {
                let body = l.large.take().map(|b| b.1).unwrap_or_default();
                if let Ok(v) = serde_json::from_slice(&body) {
                    self.take_approvals(id, &v);
                }
            }
        }
    }

    fn take_list(&mut self, id: &str, v: &Value) {
        let Some(l) = self.links.get_mut(id) else { return };
        let mut s: Vec<Value> = list(&v["sessions"]).iter().map(session_view).collect();
        s.sort_by_key(|s| (s["needs"] != true, s["live"] != true, std::cmp::Reverse(s["last"].as_i64().unwrap_or(0))));
        l.sessions = Some(s);
    }

    /// A connection that is ready again: finish what the last one left.
    fn resume(&mut self, id: &str) {
        let now = self.world.now();
        if let Some(t) = self.term.as_ref().filter(|t| t.computer == id && t.phase == TermPhase::Lost) {
            let (session, started) = (t.id, t.started);
            self.guarded(id, session, started, Act::Attach, None);
        }
        if self.pad.as_ref().is_some_and(|p| p.computer == id && p.channel.is_none()) {
            self.open_pad();
        }
        let Some(l) = self.links.get_mut(id) else { return };
        let mut again = Vec::new();
        let mut late = Vec::new();
        l.decisions.retain(|approval, d| {
            if now.saturating_sub(d.at) > RESEND_FOR {
                late.push(d.tag.clone());
                return false;
            }
            if !d.sent {
                d.sent = true;
                again.push((approval.clone(), d.line.clone()));
            }
            true
        });
        for (approval, line) in again {
            self.ask_line(id, line, What::Decision(approval));
        }
        for tag in late {
            self.done(tag, false, "The computer never confirmed that. Check whether it still asks.");
        }
    }

    // ---- this phone as a Rime computer ---------------------------------

    fn look_here(&mut self) {
        if !self.looking && self.joining.is_none() {
            self.looking = true;
            self.asked += 1;
            self.world.ask_here(json!({"cmd": "computers"}), self.asked);
        }
    }

    fn join(&mut self, id: &str, code: &str, tag: Tag) {
        if self.joining.is_some() || self.looking {
            return self.done(tag, false, "Still busy with the last one. Try again in a moment.");
        }
        let Ok(code) = rime_remote_core::computer::normalize_code(code) else {
            return self.done(tag, false, "The code is six digits.");
        };
        let mut left = self.vault.iter().flat_map(|v| &v.computers).find(|c| c.id == id).map(|c| c.lan.clone()).unwrap_or_default();
        left.reverse();
        self.joining = Some(Joining { code, left, tag });
        self.join_next("This phone does not know where that computer is on your network.");
    }

    /// Try the next address, or give up saying `why`.
    fn join_next(&mut self, why: &str) {
        let Some(j) = &mut self.joining else { return };
        match j.left.pop() {
            Some(address) => {
                let line = json!({"cmd": "computer_add", "address": address, "code": j.code});
                self.asked += 1;
                self.world.ask_here(line, self.asked);
            }
            None => {
                let tag = self.joining.take().and_then(|j| j.tag);
                self.done(tag, false, why);
            }
        }
    }

    /// What `rime-remoted` on this phone answered, or why it did not.
    pub fn here(&mut self, asked: u64, r: Result<Value, String>) {
        if asked != self.asked {
            return;
        }
        if self.looking {
            self.looking = false;
            self.joined = r.ok().filter(|v| v["computers"].is_array()).map(|v| {
                list(&v["computers"]).iter().filter(|c| c["revoked_ms"].is_null()).map(|c| text(c, "public_key")).collect()
            });
            return self.show();
        }
        if self.joining.is_none() {
            return;
        }
        match r {
            Err(why) => {
                let tag = self.joining.take().and_then(|j| j.tag);
                self.done(tag, false, &why);
            }
            Ok(v) if v["reply"] == "computer_paired" => {
                let name = printable(&text(&v, "name"));
                let tag = self.joining.take().and_then(|j| j.tag);
                self.done(tag, true, &format!("This phone and {name} are paired as Rime computers."));
                self.look_here();
            }
            Ok(v) => {
                let why = error_of(&v).map_or("Rime Remote on this phone did not say what happened.".into(), |e| e.1);
                // A code is spent by the first computer that reads it. Only
                // an address where nothing answered leaves it unspent.
                if why.starts_with("could not reach ") {
                    self.join_next("Nothing answered on your network. Both have to be on the same one, and `sudo rime firewall allow rime-remote` lets this phone in.");
                } else {
                    let tag = self.joining.take().and_then(|j| j.tag);
                    self.done(tag, false, &sentence(&why));
                }
            }
        }
        self.show();
    }

    // ---- sessions ------------------------------------------------------

    /// Do `act` to the session that was on screen when it was chosen. A
    /// session's number is used again after it goes, so the list is asked for
    /// first and the start time has to match.
    fn guarded(&mut self, id: &str, session: u64, started: i64, act: Act, tag: Tag) {
        if !self.up(id) {
            return self.done(tag, false, "This computer is not connected.");
        }
        self.ask(id, json!({"cmd": "list"}), What::ListFor { id: session, started, act, tag });
    }

    fn act(&mut self, computer: &str, session: u64, started: i64, act: Act, tag: Tag) {
        let now = self.world.now();
        let Some(l) = self.links.get(computer) else { return };
        let found = l.sessions.iter().flatten().find(|s| s["id"].as_u64() == Some(session));
        let no = match found {
            None => Some("That session is no longer on the computer."),
            Some(s) if s["started"].as_i64() != Some(started) => {
                Some("That session has ended and its number belongs to another one now, so nothing was sent.")
            }
            Some(s) if over(&text(s, "state")) && !matches!(act, Act::Rename(_)) => Some("That agent has ended."),
            Some(s) if s["paused"] == true && matches!(act, Act::Reply(_)) => {
                Some("That agent is paused. Resume it first, or the reply waits unread.")
            }
            Some(_) => None,
        };
        if let Some(no) = no {
            if act == Act::Attach {
                self.term_over(no);
            }
            return self.done(tag, false, no);
        }
        match act {
            Act::Reply(t) => {
                let t = t.trim_end();
                let sent = What::Done { say: "Sent.", tag, then_ask: false };
                if t.is_empty() {
                    self.ask(computer, json!({"cmd": "input", "id": session, "data": "\r"}), sent);
                } else if l.has("input_submit") {
                    self.ask(computer, json!({"cmd": "input", "id": session, "data": t, "submit": true}), sent);
                } else {
                    // An older computer reads text and Return in one write as
                    // a paste, so Return follows by itself.
                    self.ask(computer, json!({"cmd": "input", "id": session, "data": t}), sent);
                    if let Some(l) = self.links.get_mut(computer) {
                        l.returns.push((now + REPLY_GAP, session));
                    }
                }
            }
            Act::Signal(s) => {
                let say = match s.as_str() {
                    "int" => "Interrupted.",
                    "stop" => "Paused.",
                    "cont" => "Resumed.",
                    _ => "Stopped.",
                };
                self.ask(computer, json!({"cmd": "signal", "id": session, "signal": s}), What::Done { say, tag, then_ask: false });
            }
            Act::Rename(n) => {
                self.ask(computer, json!({"cmd": "rename", "id": session, "name": n}), What::Done { say: "Renamed.", tag, then_ask: false });
            }
            Act::Attach => {
                let Some(t) = self.term.as_ref().filter(|t| t.computer == computer && t.id == session && t.started == started) else { return };
                let (cols, rows) = t.screen.size();
                let line = json!({"cmd": "attach", "id": session, "cols": cols, "rows": rows, "replay": 65536}).to_string();
                let channel = self.open(computer, line, What::Attach);
                if let Some(t) = &mut self.term {
                    // The scrollback comes again from the start.
                    t.screen = Terminal::new(cols, rows);
                    t.back = 0;
                    t.channel = Some(channel);
                }
            }
        }
    }

    // ---- approvals -----------------------------------------------------

    fn take_approvals(&mut self, id: &str, response: &Value) {
        let Some(l) = self.links.get_mut(id) else { return };
        let Some(rows) = response["result"].as_array() else { return };
        l.approvals = rows
            .iter()
            .take(MAX_WAITING)
            .filter_map(|a| {
                let approval = some_text(a, "approval_id")?;
                let tool = printable(a["tool"].as_str().unwrap_or("tool"));
                let fingerprint = some_text(a, "fingerprint");
                // The arguments as they are, not a summary the agent's side
                // could have worded kindly.
                let args = match a["args"].as_object() {
                    Some(o) => o
                        .iter()
                        .map(|(k, v)| format!("{}: {}", printable(k), show_arg(v)))
                        .collect::<Vec<_>>()
                        .join("\n"),
                    None => String::new(),
                };
                let view = json!({
                    "id": approval, "fingerprint": fingerprint, "tool": tool,
                    "summary": some_text(a, "summary").map(|s| show_arg(&json!(s))),
                    "args": args, "scopes": words(&a["scopes"]), "reasons": words(&a["reasons"]),
                    "expires": a["expires_at"], "session": a["session_id"], "native": a["native"] == true,
                });
                Some((approval, Approval { fingerprint, view }))
            })
            .collect();
    }

    /// Answer an approval. Only one that is on screen now, only as it was
    /// shown, and only once.
    fn decide(&mut self, id: &str, approval: &str, fingerprint: &str, allow: bool, tag: Tag) {
        let now = self.world.now();
        if !self.up(id) {
            return self.done(tag, false, "This computer is not connected.");
        }
        let request = self.world.unique();
        let Some(l) = self.links.get_mut(id) else { return };
        let Some(a) = l.approvals.get(approval) else {
            return self.done(tag, false, "That is no longer waiting for an answer.");
        };
        if a.fingerprint.as_deref() != Some(fingerprint) || fingerprint.is_empty() {
            return self.done(tag, false, "What the agent is asking for has changed. Read it again.");
        }
        if l.decisions.contains_key(approval) {
            return self.done(tag, false, "That has been answered already.");
        }
        let line = if allow {
            nex("tools.approve", json!({"approval_id": approval, "fingerprint": fingerprint, "request_id": request}))
        } else {
            nex("tools.deny", json!({"approval_id": approval, "request_id": request}))
        }
        .to_string();
        l.decisions.insert(approval.into(), Decision { line: line.clone(), allow, at: now, tag, sent: true });
        self.ask_line(id, line, What::Decision(approval.into()));
    }

    fn decided(&mut self, id: &str, approval: &str, v: &Value) {
        let now = self.world.now();
        let Some(l) = self.links.get_mut(id) else { return };
        let Some(d) = l.decisions.remove(approval) else { return };
        l.next_asks = now;
        let nexs = v["response"]["error"]["message"].as_str().map(printable);
        if let Some(m) = error_of(v).map(|e| e.1).or(nexs) {
            return self.done(d.tag, false, &m);
        }
        l.approvals.remove(approval);
        self.done(d.tag, true, if d.allow { "Allowed." } else { "Denied." });
    }

    // ---- the terminal --------------------------------------------------

    fn term_over(&mut self, why: &str) {
        if let Some(t) = &mut self.term {
            t.channel = None;
            t.phase = TermPhase::Ended(why.into());
            t.dirty = true;
        }
    }

    fn term_close(&mut self) {
        if let Some(Term { channel: Some(c), computer, .. }) = self.term.take() {
            self.close(&computer, c);
        }
    }

    fn type_bytes(&mut self, bytes: &[u8]) {
        let Some(t) = &self.term else { return };
        let Some(c) = t.channel.filter(|_| !bytes.is_empty()) else { return };
        let computer = t.computer.clone();
        for f in Frame::data_frames(c, bytes) {
            self.world.send(&computer, f);
        }
    }

    /// Something the person typed: the view goes back to the newest line.
    fn typed(&mut self, bytes: Vec<u8>) {
        if let Some(t) = &mut self.term {
            if t.back != 0 {
                t.back = 0;
                t.dirty = true;
            }
        }
        self.type_bytes(&bytes);
    }

    fn draw(&mut self) {
        let now = self.world.now();
        let Some(t) = &mut self.term else { return };
        t.dirty = false;
        t.next_draw = now + DRAW;
        let (cols, rows) = t.screen.size();
        let all: Vec<Vec<Run>> = (0..rows).map(|r| t.screen.runs(t.back, r)).collect();
        let whole = t.drawn.len() != rows;
        let hex = |c: Option<u32>| c.map_or(Value::from(""), |c| format!("#{c:06x}").into());
        let mut lines = serde_json::Map::new();
        for (r, runs) in all.iter().enumerate() {
            if whole || t.drawn[r] != *runs {
                let v = runs.iter().map(|x| json!([x.col, x.width, x.text, hex(x.fg), hex(x.bg), x.attrs])).collect();
                lines.insert(r.to_string(), Value::Array(v));
            }
        }
        t.drawn = all;
        let (phase, message) = match &t.phase {
            TermPhase::Opening => ("opening", ""),
            TermPhase::Live => ("live", ""),
            TermPhase::Lost => ("lost", ""),
            TermPhase::Ended(m) => ("ended", m.as_str()),
        };
        let (row, col) = t.screen.cursor();
        let cursor = t.screen.cursor_visible && t.back == 0 && phase == "live";
        let v = json!({
            "ev": "term", "cols": cols, "rows": rows, "whole": whole, "lines": lines,
            "row": row, "col": col, "cursor": cursor, "back": t.back, "history": t.screen.history(),
            "title": t.screen.title, "bell": t.screen.take_bell(), "phase": phase, "message": message,
        });
        self.world.emit(v);
    }

    // ---- the touchpad --------------------------------------------------

    fn open_pad(&mut self) {
        let Some(p) = &mut self.pad else { return };
        let computer = p.computer.clone();
        let Some(l) = self.links.get(&computer) else { return };
        if l.phase != Phase::Up {
            p.phase = PadPhase::Lost;
            return;
        }
        if !l.greeted {
            p.phase = PadPhase::Connecting;
            return;
        }
        if !l.has("phone_input") {
            p.phase = PadPhase::Unsupported;
            return;
        }
        p.phase = PadPhase::Connecting;
        p.lines.clear();
        p.pad.fresh();
        let channel = self.open(&computer, pad::OPEN.into(), What::Pad);
        if let Some(p) = &mut self.pad {
            p.channel = Some(channel);
        }
    }

    fn pad_opened(&mut self, id: &str, channel: Option<u32>, v: &Value) {
        let ready = v["reply"] == "input_ready";
        let Some(p) = self.pad.as_mut().filter(|p| p.computer == id && p.channel == channel) else {
            if let (true, Some(c)) = (ready, channel) {
                self.close(id, c);
            }
            return;
        };
        if ready {
            p.phase = PadPhase::Ready;
            return;
        }
        p.channel = None;
        let (kind, message) = error_of(v).unwrap_or_default();
        self.pad_refused(&kind, &message);
    }

    fn pad_refused(&mut self, why: &str, message: &str) {
        let now = self.world.now();
        let phone = self.phone.clone();
        let Some(p) = &mut self.pad else { return };
        // The message names the phone as the computer knows it.
        let named = message.split_once("grant ").and_then(|(_, m)| m.split_once(" input on")).map(|(n, _)| n.trim().to_string());
        let left = message.split_once("try again in ").and_then(|(_, m)| m.split(' ').next()?.parse::<u64>().ok());
        let wait = |ms| PadPhase::Waiting { why: why.into(), message: printable(message), until: now + ms };
        p.phase = match why {
            "not_allowed" => PadPhase::GrantOff(grant_command(named.as_deref().unwrap_or(&phone).trim_matches('\''))),
            "stopped" => wait(left.unwrap_or(30).min(600) * 1000),
            "locked" => wait(3_000),
            "busy" => wait(5_000),
            "unavailable" => wait(10_000),
            "stopping" => wait(4_000),
            _ => PadPhase::Ended(printable(message)),
        };
    }

    fn pad_heard(&mut self, bytes: &[u8]) {
        let Some(p) = &mut self.pad else { return };
        p.lines.extend_from_slice(bytes);
        let mut lines = Vec::new();
        while let Some(at) = p.lines.iter().position(|b| *b == b'\n') {
            lines.push(p.lines.drain(..=at).collect::<Vec<u8>>());
        }
        if p.lines.len() > 16 * 1024 {
            p.lines.clear();
        }
        for l in lines {
            let Ok(v) = serde_json::from_slice::<Value>(&l) else { continue };
            let Some(p) = &mut self.pad else { return };
            match v["event"].as_str() {
                Some("input_paused") => {
                    p.phase = PadPhase::Paused;
                    p.pad.dropped();
                }
                Some("input_resumed") if p.phase == PadPhase::Paused => p.phase = PadPhase::Ready,
                Some("input_released") => p.pad.dropped(),
                Some("input_closed") => {
                    p.channel = None;
                    p.pad.dropped();
                    self.pad_refused(&text(&v, "why"), &text(&v, "message"));
                }
                _ => {}
            }
        }
    }

    fn tick_pad(&mut self, now: u64) {
        let Some(p) = &mut self.pad else { return };
        match p.phase {
            PadPhase::Waiting { until, .. } if now >= until => self.open_pad(),
            PadPhase::Ready => {
                p.pad.tick(now);
                self.flush_pad(now);
            }
            _ => {}
        }
    }

    fn flush_pad(&mut self, now: u64) {
        let Some(p) = &mut self.pad else { return };
        let Some(channel) = p.channel.filter(|_| p.phase == PadPhase::Ready) else { return };
        if p.pad.due(now).is_some_and(|d| d <= now) {
            if let Some(f) = p.pad.next(now) {
                let computer = p.computer.clone();
                self.world.send(&computer, Frame::Data { channel, bytes: f.into_bytes() });
            }
        }
    }

    /// Say that everything is let go, before the channel or connection goes.
    fn let_go_of_pad(&mut self, id: &str) {
        let now = self.world.now();
        let Some(p) = self.pad.as_mut().filter(|p| p.computer == id) else { return };
        let last = p.pad.leave(now);
        if let Some(channel) = p.channel.take() {
            if let Some(f) = last {
                self.world.send(id, Frame::Data { channel, bytes: f.into_bytes() });
            }
            self.close(id, channel);
        }
    }

    // ---- what the person does ------------------------------------------

    fn ask_start(&mut self, id: &str) {
        self.ask(id, json!({"cmd": "projects"}), What::Projects);
        self.ask(id, json!({"cmd": "profiles"}), What::Profiles);
    }

    /// One line from the screens.
    pub fn command(&mut self, v: &Value) {
        let now = self.world.now();
        let verb = text(v, "do");
        if verb != "visible" {
            self.touched_at = now;
        }
        // The phone's lock screen comes before anything asked here.
        if self.vault.is_some() && self.world.locked() {
            self.lock();
        }
        let tag: Tag = v.get("tag").cloned();
        match verb.as_str() {
            "hello" => {
                self.said.clear();
                if let Some(t) = &mut self.term {
                    t.drawn.clear();
                    t.dirty = true;
                }
            }
            "visible" => {
                let on = v["on"] == true;
                if on != self.visible {
                    self.visible = on;
                    if on {
                        self.touched_at = now;
                        self.dial_all();
                    } else {
                        self.hidden_at = now;
                        // A held button must not outlive the screen.
                        if let Some(id) = self.pad.as_ref().map(|p| p.computer.clone()) {
                            self.let_go_of_pad(&id);
                            self.pad = None;
                        }
                    }
                }
            }
            "create" => match Vault::create(&self.dir, &text(v, "passcode")) {
                Ok(k) => {
                    self.vault = Some(k);
                    self.done(tag, true, "");
                }
                Err(e) => self.done(tag, false, &e.to_string()),
            },
            "unlock" if self.vault.is_none() => {
                if self.world.locked() {
                    return self.done(tag, false, "Unlock the phone first.");
                }
                match Vault::open(&self.dir, &text(v, "passcode"), self.world.wall()) {
                    Ok(k) => {
                        self.vault = Some(k);
                        self.dial_all();
                        self.done(tag, true, "");
                    }
                    Err(e) => self.done(tag, false, &e.to_string()),
                }
            }
            "erase" if self.vault.is_none() => {
                let r = vault::erase(&self.dir);
                self.done(tag, r.is_ok(), &r.err().map(|e| e.to_string()).unwrap_or_default());
            }
            _ if self.vault.is_none() => self.done(tag, false, "Unlock first."),
            _ => self.open_command(&verb, v, tag),
        }
        self.flush_pad(self.world.now());
        self.show();
    }

    /// The commands that need the keys.
    fn open_command(&mut self, verb: &str, v: &Value, tag: Tag) {
        let now = self.world.now();
        let id = text(v, "computer");
        let known = self.ids().contains(&id);
        let (session, started) = (v["id"].as_u64().unwrap_or(0), v["started"].as_i64().unwrap_or(-1));
        match verb {
            "lock" => self.lock(),
            "passcode" => {
                let r = match &mut self.vault {
                    Some(k) => k.change(&text(v, "old"), &text(v, "new")),
                    None => Err(VaultError::Wrong),
                };
                self.done(tag, r.is_ok(), &r.err().map_or("The passcode is changed.".into(), |e| e.to_string()));
            }
            "pair" => self.start_pairing(&text(v, "code"), tag),
            "join" if known => self.join(&id, &text(v, "code"), tag),
            "look_here" => self.look_here(),
            "forget" if known => {
                self.leave_computer(&id);
                self.world.hang_up(&id);
                self.links.remove(&id);
                let r = self.vault.as_mut().map(|k| {
                    k.computers.retain(|c| c.id != id);
                    k.save()
                });
                match r {
                    Some(Err(e)) => self.done(tag, false, &e.to_string()),
                    _ => self.done(tag, true, "Removed from this phone."),
                }
            }
            "retry" if known => {
                if !self.up(&id) && self.links.get(&id).map_or(true, |l| l.phase != Phase::Connecting) {
                    if let Some(l) = self.links.get_mut(&id) {
                        l.tries = 0;
                    }
                    self.dial(&id);
                }
            }
            "near" => {
                self.near = known.then(|| id.clone());
                if let Some(l) = self.links.get_mut(&id) {
                    (l.next_list, l.next_asks) = (now, now);
                    if l.greeted && l.phase == Phase::Up {
                        self.ask_start(&id);
                    }
                }
            }
            "watch" => {
                self.watch = known.then(|| (id.clone(), session, started)).filter(|_| v["id"].is_u64());
                self.next_peek = now;
                self.said.remove("tail");
            }
            "reply" if known => {
                let t = text(v, "text");
                if t.len() > MAX_REPLY {
                    return self.done(tag, false, "That reply is too long to send.");
                }
                self.guarded(&id, session, started, Act::Reply(t), tag);
            }
            "signal" if known => {
                let s = text(v, "signal");
                if ["int", "term", "stop", "cont"].contains(&s.as_str()) {
                    self.guarded(&id, session, started, Act::Signal(s), tag);
                } else {
                    self.done(tag, false, "Not something that can be done to an agent.");
                }
            }
            "rename" if known => {
                let name = text(v, "name").trim().to_string();
                if name.chars().count() > 64 || name.chars().any(char::is_control) {
                    return self.done(tag, false, "Use at most 64 characters, on one line.");
                }
                self.guarded(&id, session, started, Act::Rename((!name.is_empty()).then_some(name)), tag);
            }
            "start" if known => self.start_agent(&id, v, tag),
            "approve" | "deny" if known => {
                self.decide(&id, &text(v, "approval"), &text(v, "fingerprint"), verb == "approve", tag)
            }
            "revoke" if known && self.up(&id) => {
                let mut line = json!({"cmd": "revoke", "project": text(v, "project")});
                if let Some(k) = some_text(v, "key") {
                    line["key"] = k.into();
                }
                self.ask(&id, line, What::Done { say: "Taken back.", tag, then_ask: true });
            }
            "revoke_system" if known && self.up(&id) => {
                let line = json!({"cmd": "revoke_system_grant", "id": v["grant"].as_u64().unwrap_or(0)});
                self.ask(&id, line, What::Done { say: "Ended.", tag, then_ask: true });
            }
            "lock_computer" if known && self.up(&id) => self.ask(&id, json!({"cmd": "machine_lock"}), What::Lock(tag)),
            "term_open" if known => {
                self.term_close();
                let size = |k: &str, d: u64| v[k].as_u64().unwrap_or(d) as usize;
                self.term = Some(Term {
                    computer: id.clone(),
                    id: session,
                    started,
                    channel: None,
                    phase: if self.up(&id) { TermPhase::Opening } else { TermPhase::Lost },
                    screen: Terminal::new(size("cols", 48), size("rows", 24)),
                    back: 0,
                    drawn: Vec::new(),
                    next_draw: now,
                    dirty: true,
                });
                if self.up(&id) {
                    self.guarded(&id, session, started, Act::Attach, tag);
                }
            }
            "term_close" => self.term_close(),
            _ if verb.starts_with("term_") => self.term_command(verb, v),
            "pad_open" if known => {
                if let Some(old) = self.pad.as_ref().map(|p| p.computer.clone()) {
                    self.let_go_of_pad(&old);
                }
                let mut pad = Pad::default();
                pad.speed(self.pad_speed);
                pad.natural = self.pad_natural;
                self.pad = Some(PadOn { computer: id, channel: None, phase: PadPhase::Connecting, pad, lines: Vec::new() });
                self.open_pad();
            }
            "pad_close" => {
                if let Some(id) = self.pad.as_ref().map(|p| p.computer.clone()) {
                    self.let_go_of_pad(&id);
                    self.pad = None;
                    self.said.remove("pad");
                }
            }
            _ if verb.starts_with("pad_") => self.pad_command(verb, v),
            _ => self.done(tag, false, if known { "Not something this app can do." } else { "This computer is not connected." }),
        }
    }

    fn leave_computer(&mut self, id: &str) {
        self.let_go_of_pad(id);
        if self.pad.as_ref().is_some_and(|p| p.computer == id) {
            self.pad = None;
        }
        if self.term.as_ref().is_some_and(|t| t.computer == id) {
            self.term_close();
        }
        if self.watch.as_ref().is_some_and(|w| w.0 == id) {
            self.watch = None;
        }
        if self.near.as_deref() == Some(id) {
            self.near = None;
        }
        self.forget_connection(id);
    }

    fn start_pairing(&mut self, code: &str, tag: Tag) {
        if self.pairing.is_some() {
            return self.done(tag, false, "Still pairing with the last code.");
        }
        let offer = match PairingOffer::decode(code) {
            Ok(o) => o,
            Err(_) => return self.done(tag, false, "That is not a pairing code. Copy the whole line that starts with apex-remote:"),
        };
        if offer.v != rime_remote_core::REMOTE_PROTOCOL_VERSION {
            return self.done(tag, false, "That code is from a different version of Rime. Update both and try again.");
        }
        if !offer.is_live(self.world.wall()) {
            return self.done(tag, false, "That code has run out. They last three minutes: make a new one.");
        }
        let there = |c: &&Computer| c.key == offer.key;
        if let Some(c) = self.vault.as_ref().and_then(|v| v.computers.iter().find(there)) {
            let m = format!("{} is paired already. Remove it here first to pair it again.", c.name);
            return self.done(tag, false, &m);
        }
        let Some((secret, public)) = self.world.keypair() else {
            return self.done(tag, false, "This phone could not make a key.");
        };
        let c = Computer::new(
            self.world.unique(),
            shown(&offer.machine, 64).unwrap_or_else(|| "Computer".into()),
            offer.key.clone(),
            &secret,
            offer.lan.iter().take(8).cloned().collect(),
            offer.relay.clone(),
        );
        self.pairing = Some((c, tag));
        let name = self.phone.clone();
        self.world.pair(offer, public, name);
    }

    pub fn paired(&mut self, r: Result<(), NetError>) {
        let Some((c, tag)) = self.pairing.take() else { return };
        match (r, &mut self.vault) {
            (Ok(()), Some(k)) => {
                let (id, name) = (c.id.clone(), c.name.clone());
                k.computers.push(c);
                match k.save() {
                    Ok(()) => {
                        self.dial(&id);
                        if let Some(tag) = tag {
                            let m = format!("Paired with {name}.");
                            self.world.emit(json!({"ev": "done", "tag": tag, "ok": true, "message": m, "computer": id}));
                        }
                    }
                    Err(e) => {
                        k.computers.pop();
                        self.done(tag, false, &format!("{e} Remove this phone at the computer and pair again."));
                    }
                }
            }
            (Ok(()), None) => {}
            (Err(e), _) => self.done(tag, false, &e.to_string()),
        }
        self.show();
    }

    fn start_agent(&mut self, id: &str, v: &Value, tag: Tag) {
        if !self.up(id) {
            return self.done(tag, false, "This computer is not connected.");
        }
        let (cwd, agent, prompt) = (text(v, "project"), text(v, "agent"), text(v, "prompt"));
        let l = &self.links[id];
        let offered = |set: &Value, k: &str, want: &str| list(set).iter().any(|x| x[k] == *want);
        if !offered(&l.projects, "root", &cwd) || !offered(&l.profiles, "agent", &agent) {
            return self.done(tag, false, "Choose a project and an agent.");
        }
        if prompt.len() > MAX_REPLY {
            return self.done(tag, false, "That is too long to send.");
        }
        let mut line = json!({
            "cmd": "run", "cwd": cwd, "agent": agent, "cols": 80, "rows": 24,
            "checkpoint": v["checkpoint"] == true,
        });
        if !prompt.trim().is_empty() {
            line["prompt"] = prompt.trim().into();
        }
        self.ask(id, line, What::Started(tag));
    }

    fn term_command(&mut self, verb: &str, v: &Value) {
        let mods = v["mods"].as_u64().unwrap_or(0) as u8 & 7;
        let Some(t) = &mut self.term else { return };
        match verb {
            "term_text" => {
                let b = text_bytes(&text(v, "text"), mods);
                self.typed(b);
            }
            "term_key" => {
                if let Some(b) = key_bytes(&text(v, "key"), mods, t.screen.application_cursor) {
                    self.typed(b);
                }
            }
            "term_paste" => {
                let p = text(v, "text");
                if p.len() <= 4 * MAX_PAYLOAD {
                    let b = paste_bytes(&p, t.screen.bracketed_paste);
                    self.typed(b);
                }
            }
            "term_scroll" => {
                let n = v["lines"].as_i64().unwrap_or(0).clamp(-500, 500);
                if t.screen.on_alternate() {
                    // A full-screen program has no history here; it has its
                    // own, and the arrow keys move in it.
                    let key = if n > 0 { "up" } else { "down" };
                    let one = key_bytes(key, 0, t.screen.application_cursor).unwrap_or_default();
                    self.type_bytes(&one.repeat(n.unsigned_abs().min(20) as usize));
                } else {
                    let to = (t.back as i64 + n).clamp(0, t.screen.history() as i64) as usize;
                    if to != t.back {
                        t.back = to;
                        t.dirty = true;
                    }
                }
            }
            "term_size" => {
                let size = |k: &str| v[k].as_u64().filter(|n| (2..=500).contains(n)).map(|n| n as usize);
                let (Some(cols), Some(rows)) = (size("cols"), size("rows")) else { return };
                if (cols, rows) == t.screen.size() {
                    return;
                }
                t.screen.resize(cols, rows);
                t.back = t.back.min(t.screen.history());
                t.drawn.clear();
                t.dirty = true;
                let (computer, id, live) = (t.computer.clone(), t.id, t.channel.is_some());
                if live {
                    self.ask(&computer, json!({"cmd": "resize", "id": id, "cols": cols, "rows": rows}), What::Nothing);
                }
            }
            "term_copy" => {
                let s = t.screen.view_text(t.back);
                self.world.emit(json!({"ev": "copy", "text": s}));
            }
            _ => {}
        }
    }

    fn pad_command(&mut self, verb: &str, v: &Value) {
        let now = self.world.now();
        if verb == "pad_settings" {
            self.pad_speed = v["speed"].as_f64().unwrap_or(1.0);
            self.pad_natural = v["natural"] != false;
        }
        let Some(p) = &mut self.pad else { return };
        let n = |k: &str| v[k].as_f64().filter(|n| n.is_finite()).unwrap_or(0.0);
        let finger = v["finger"].as_i64().unwrap_or(0);
        match verb {
            "pad_settings" => {
                p.pad.speed(self.pad_speed);
                p.pad.natural = self.pad_natural;
            }
            "pad_retry" if p.channel.is_none() => self.open_pad(),
            // Nothing queues while nobody is listening: a touch made at a
            // closed pad must not move the pointer when it opens.
            _ if p.phase != PadPhase::Ready => {}
            "pad_down" => p.pad.down(finger, n("x"), n("y"), now),
            "pad_move" => p.pad.moved(finger, n("x"), n("y"), now),
            "pad_up" => p.pad.up(finger, now),
            "pad_button" => {
                if let Some(b) = Button::parse(&text(v, "button")) {
                    p.pad.button(b, v["down"] == true);
                }
            }
            "pad_mod" => {
                if let Some(m) = Mod::parse(&text(v, "mod")) {
                    p.pad.toggle(m);
                }
            }
            "pad_key" => {
                if let Some(k) = pad::key_code(&text(v, "key")) {
                    p.pad.tap(k);
                }
            }
            "pad_text" => p.pad.text(&text(v, "text")),
            _ => {}
        }
    }

    /// The screens are gone: let go of everything before the connections do.
    pub fn quit(&mut self) {
        self.drop_links();
    }
}

fn nex(method: &str, params: Value) -> Value {
    json!({"cmd": "nex", "request": {"method": method, "params": params}})
}

fn base64(s: &str) -> Option<Vec<u8>> {
    data_encoding::BASE64.decode(s.as_bytes()).ok()
}

/// An argument of a tool call as it will be shown: whole, up to a length
/// that is said, with what could hide or reorder it made visible.
fn show_arg(v: &Value) -> String {
    const MOST: usize = 4000;
    let s = match v {
        Value::String(s) => s.clone(),
        v => v.to_string(),
    };
    let mut out = String::new();
    for c in s.chars().take(MOST) {
        match c {
            '\n' | '\t' => out.push(c),
            c if c.is_control() || matches!(c as u32, 0x200B..=0x200F | 0x202A..=0x202E | 0x2060..=0x2069 | 0xFEFF) => {
                out.push_str(&format!("⟨U+{:04X}⟩", c as u32))
            }
            c => out.push(c),
        }
    }
    let more = s.chars().count().saturating_sub(MOST);
    if more > 0 {
        out.push_str(&format!("\n⟨{more} more characters, not shown⟩"));
    }
    out
}
