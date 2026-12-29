//! One pair of earbuds shared by the owner's paired computers (contract
//! §2.15, `peer_earbuds`).
//!
//! `rime-buds` (nix/earbuds) follows the earbuds on this computer and is the
//! only thing that talks to them. This module lets it be asked from another
//! paired computer, for three things: where the earbuds are, to stop using
//! them ("sound"), and to let go of Sony's control channel, which the earbuds
//! give to one device at a time ("controls").
//!
//! ## Taking the earbuds
//!
//! `rime remote earbuds here` tells the other computers first and connects
//! second: a computer that plays to the earbuds pauses before they leave, so
//! its music does not come out of its speakers. It does not wait for a
//! computer that is off: after [`HEAD_START`] it connects anyway, and the
//! earbuds themselves drop one of their two devices to make room. Only when
//! they will not connect are the computers that hold them asked to disconnect,
//! and the connection is tried once more. Without any paired computer it is a
//! plain Bluetooth connection.
//!
//! ## What a paired computer may do with it
//!
//! It has to name the earbuds by the address this computer follows, so a
//! computer that was never paired with them learns nothing. It can then pause
//! this computer's players (never start one), and disconnect these earbuds,
//! nothing else Bluetooth. No line of a peer's reaches `rime-buds`: the
//! request sent there is built here. On for a trusted computer, off with
//! `rime remote computers earbuds <computer> off`.

use std::collections::{HashMap, VecDeque};
use std::io::{BufRead, BufReader, Read, Write};
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, Instant};

use rime_remote_core::device::Device;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::control::Reply;
use crate::state::State;

/// The peer verb that asks about these earbuds.
pub const PEER_VERB: &str = "peer_earbuds";

/// How long `here` waits for the other computers to pause before it connects.
pub const HEAD_START: Duration = Duration::from_millis(1500);
/// How long `where` and `controls` wait for the other computers.
const ASK: Duration = Duration::from_secs(6);
/// How long `rime-buds` may take to connect: it gives BlueZ 20 seconds.
const CONNECT: Duration = Duration::from_secs(25);
/// How long `rime-buds` may take for anything else.
const LOCAL: Duration = Duration::from_secs(5);
/// The longest state line taken from `rime-buds`.
const MAX_LINE: u64 = 64 * 1024;

/// At most this many requests a [`RATE_WINDOW`] from one computer.
const RATE: usize = 30;
const RATE_WINDOW: Duration = Duration::from_secs(60);

/// What a person here asks for.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Action {
    /// Say which computers have the earbuds.
    Where,
    /// Bring the earbuds to this computer.
    Here,
    /// Have the other computers let go of the control channel.
    Controls,
}

/// What one computer asks of another.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Ask {
    Where,
    Controls,
    /// Pause what plays to the earbuds, and let go of the controls.
    Sound,
    /// [`Ask::Sound`], then disconnect the earbuds.
    Disconnect,
}

impl Ask {
    const ALL: [Ask; 4] = [Ask::Where, Ask::Controls, Ask::Sound, Ask::Disconnect];

    fn word(self) -> &'static str {
        match self {
            Ask::Where => "where",
            Ask::Controls => "controls",
            Ask::Sound => "sound",
            Ask::Disconnect => "disconnect",
        }
    }

    fn parse(word: &str) -> Option<Ask> {
        Ask::ALL.into_iter().find(|a| a.word() == word)
    }
}

/// The battery levels of the earbuds, in percent.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Battery {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub left: Option<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub right: Option<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub case: Option<u8>,
}

/// What another computer said about the earbuds.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct At {
    pub id: String,
    pub name: String,
    pub connected: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub battery: Option<Battery>,
    /// Why it said nothing: `off`, `unknown` (not its earbuds), `busy`,
    /// `offline` or `unsupported`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub why: Option<String>,
}

/// Memory only: when each computer asked, oldest first.
#[derive(Default)]
pub struct Earbuds {
    asked: Mutex<HashMap<String, VecDeque<Instant>>>,
}

impl Earbuds {
    fn admit(&self, id: &str, now: Instant) -> bool {
        let mut g = self.asked.lock().unwrap_or_else(|p| p.into_inner());
        let times = g.entry(id.to_string()).or_default();
        while times.front().is_some_and(|t| now.saturating_duration_since(*t) >= RATE_WINDOW) {
            times.pop_front();
        }
        if times.len() >= RATE {
            return false;
        }
        times.push_back(now);
        true
    }

    /// A removed computer: what was kept about it goes.
    pub fn forget(&self, id: &str) {
        self.asked.lock().unwrap_or_else(|p| p.into_inner()).remove(id);
    }
}

// ── rime-buds ───────────────────────────────────────────────────────────────

/// `rime-buds` on this computer.
struct Buds {
    socket: PathBuf,
}

/// The earbuds this computer follows.
#[derive(Debug, Clone, PartialEq, Eq)]
struct Here {
    address: String,
    name: String,
    connected: bool,
    battery: Option<Battery>,
}

impl Buds {
    fn own() -> Buds {
        Buds { socket: rime_agent_core::paths::runtime_dir().join("rime-buds.sock") }
    }

    /// One request, one line back.
    fn ask(&self, cmd: &str, wait: Duration) -> Result<Value, String> {
        let said = |e: std::io::Error| format!("rime-buds did not answer: {e}");
        let mut s = UnixStream::connect(&self.socket)
            .map_err(|_| "earbud controls are not running on this computer".to_string())?;
        s.set_read_timeout(Some(wait)).map_err(said)?;
        s.set_write_timeout(Some(LOCAL)).map_err(said)?;
        s.write_all(format!("{}\n", json!({"cmd": cmd})).as_bytes()).map_err(said)?;
        let mut line = String::new();
        BufReader::new(s.take(MAX_LINE)).read_line(&mut line).map_err(said)?;
        serde_json::from_str(&line).map_err(|_| "rime-buds gave no readable answer".to_string())
    }

    /// The earbuds followed here; `None` when none are paired.
    fn here(&self) -> Result<Option<Here>, String> {
        Ok(here_from(&self.ask("status", LOCAL)?))
    }

    fn tell(&self, cmd: &str, wait: Duration) -> Result<(), String> {
        let v = self.ask(cmd, wait)?;
        if v["ok"] == true {
            return Ok(());
        }
        Err(crate::dialer::printable(v["error"].as_str().unwrap_or("rime-buds refused")))
    }
}

fn percent(v: &Value) -> Option<u8> {
    v.as_u64().filter(|p| *p <= 100).map(|p| p as u8)
}

fn battery_of(levels: [&Value; 3]) -> Option<Battery> {
    let [left, right, case] = levels.map(percent);
    let b = Battery { left, right, case };
    (b != Battery::default()).then_some(b)
}

fn here_from(state: &Value) -> Option<Here> {
    let d = &state["device"];
    let b = &state["battery"];
    Some(Here {
        address: d["address"].as_str()?.to_string(),
        name: crate::dialer::printable(d["name"].as_str().unwrap_or("Earbuds")),
        connected: d["connected"] == true,
        battery: battery_of([&b["left"]["level"], &b["right"]["level"], &b["case"]["level"]]),
    })
}

// ── Asked by another computer ───────────────────────────────────────────────

fn refused(kind: &str, message: &str) -> Vec<u8> {
    json!({"reply": "error", "kind": kind, "message": message}).to_string().into_bytes()
}

fn nothing(why: &str) -> Vec<u8> {
    json!({"reply": PEER_VERB, "connected": false, "why": why}).to_string().into_bytes()
}

/// The answer to a `peer_earbuds` from paired computer `sender`.
pub fn answer(state: &State, sender: &str, line: &[u8]) -> Vec<u8> {
    let machine = crate::machine::backend();
    answer_with(state, sender, line, Instant::now(), &Buds::own(), |address| {
        machine.pause_output(address, Instant::now() + crate::machine::BUDGET)
    })
}

fn answer_with(
    state: &State,
    sender: &str,
    line: &[u8],
    now: Instant,
    buds: &Buds,
    pause: impl FnOnce(&str) -> Result<(), String>,
) -> Vec<u8> {
    let allowed = match state.devices() {
        Ok(store) => store.computers.get(sender).is_some_and(Device::takes_earbuds),
        Err(e) => {
            eprintln!("rime-remoted: an earbuds request could not be checked: {e}");
            return refused("unavailable", "this computer could not read its paired computers");
        }
    };
    // Checked first, so a computer that is switched off here learns nothing.
    if !allowed {
        return nothing("off");
    }
    let Ok(v) = serde_json::from_slice::<Value>(line) else {
        return refused("bad_request", "not a JSON object");
    };
    let (Some(address), Some(ask)) = (v["address"].as_str(), v["do"].as_str().and_then(Ask::parse)) else {
        return refused("bad_request", "address and do (where, controls, sound or disconnect) are needed");
    };
    if !state.earbuds.admit(sender, now) {
        return nothing("busy");
    }
    let here = match buds.here() {
        Ok(Some(h)) if h.address.eq_ignore_ascii_case(address) => h,
        _ => return nothing("unknown"),
    };
    if here.connected {
        // Paused before anything is let go: the players must stop while they
        // still play into the earbuds.
        if matches!(ask, Ask::Sound | Ask::Disconnect) {
            if let Err(e) = pause(&here.address) {
                eprintln!("rime-remoted: playback was not paused before the earbuds left: {e}");
            }
        }
        let told = match ask {
            Ask::Where => Ok(()),
            Ask::Controls | Ask::Sound => buds.tell("let-go", LOCAL),
            Ask::Disconnect => buds.tell("disconnect", LOCAL),
        };
        if let Err(e) = told {
            eprintln!("rime-remoted: the earbuds were not let go: {e}");
        }
    }
    // Whether they were connected when asked: what the other computer shows,
    // and how it knows whom to ask to disconnect.
    let mut reply = json!({"reply": PEER_VERB, "connected": here.connected});
    if let Some(b) = here.battery {
        reply["battery"] = json!(b);
    }
    reply.to_string().into_bytes()
}

// ── Asked by a person here ──────────────────────────────────────────────────

/// `rime remote earbuds`.
pub fn run(state: &Arc<State>, action: Action) -> Reply {
    let buds = Buds::own();
    let here = match buds.here() {
        Ok(Some(h)) => h,
        Ok(None) => return Reply::error("no earbuds Rime can control are paired with this computer"),
        Err(message) => return Reply::Error { message },
    };
    let computers: Vec<Device> = match state.devices() {
        Ok(store) => store.computers.values().filter(|c| c.takes_earbuds()).cloned().collect(),
        Err(e) => return Reply::Error { message: e.to_string() },
    };
    let peers = {
        let (state, address) = (Arc::clone(state), here.address.clone());
        move |c: &Device, ask: Ask| ask_computer(&state, c, &address, ask)
    };
    let (connected, error, at) = match action {
        Action::Where => (here.connected, None, ask_all(&computers, Ask::Where, ASK, peers)),
        Action::Controls => (here.connected, None, ask_all(&computers, Ask::Controls, ASK, peers)),
        Action::Here => {
            let (result, at) = bring_here(&computers, HEAD_START, peers, || buds.tell("connect", CONNECT));
            (result.is_ok(), result.err(), at)
        }
    };
    Reply::Earbuds { address: here.address, name: here.name, connected, error, computers: at }
}

/// Tell the other computers, then connect; see the module note.
fn bring_here(
    computers: &[Device],
    head_start: Duration,
    peers: impl Fn(&Device, Ask) -> At + Clone + Send + 'static,
    mut connect: impl FnMut() -> Result<(), String>,
) -> (Result<(), String>, Vec<At>) {
    let at = ask_all(computers, Ask::Sound, head_start, peers.clone());
    let first = connect();
    if first.is_ok() {
        return (first, at);
    }
    // A computer that did not answer in time may be the one that has them.
    let holders: Vec<Device> = computers
        .iter()
        .filter(|c| at.iter().find(|a| a.id == c.id).map_or(true, |a| a.connected || a.why.as_deref() == Some("offline")))
        .cloned()
        .collect();
    let left = ask_all(&holders, Ask::Disconnect, ASK, peers);
    if !left.iter().any(|a| a.connected) {
        return (first, at);
    }
    (connect(), at)
}

/// Ask every computer at once and wait at most `wait` for all of them. One
/// that has not answered by then counts as offline; its thread ends by itself
/// at the dialler's own deadlines, and what it was asked still happens.
fn ask_all(
    computers: &[Device],
    ask: Ask,
    wait: Duration,
    peers: impl Fn(&Device, Ask) -> At + Clone + Send + 'static,
) -> Vec<At> {
    let deadline = Instant::now() + wait;
    let (tell, hear) = mpsc::channel();
    for (i, c) in computers.iter().cloned().enumerate() {
        let (tell, peers) = (tell.clone(), peers.clone());
        std::thread::spawn(move || {
            let _ = tell.send((i, peers(&c, ask)));
        });
    }
    drop(tell);
    let mut heard: Vec<Option<At>> = vec![None; computers.len()];
    while let Ok((i, at)) = hear.recv_timeout(deadline.saturating_duration_since(Instant::now())) {
        heard[i] = Some(at);
    }
    heard.into_iter().zip(computers).map(|(at, c)| at.unwrap_or_else(|| silent(c, "offline"))).collect()
}

fn silent(c: &Device, why: &str) -> At {
    At {
        id: c.id.clone(),
        name: crate::dialer::printable(&c.name),
        connected: false,
        battery: None,
        why: Some(why.to_string()),
    }
}

fn ask_computer(state: &State, c: &Device, address: &str, ask: Ask) -> At {
    let asked = || -> Result<At, String> {
        let mut link = crate::dialer::open(state, c, crate::dialer::Via::Any)?;
        let hello = link.call(br#"{"cmd":"remote_hello"}"#)?;
        if !crate::share::offers(&hello, PEER_VERB) {
            return Ok(silent(c, "unsupported"));
        }
        let line = json!({"cmd": PEER_VERB, "address": address, "do": ask.word()});
        Ok(at_from(c, &link.call(line.to_string().as_bytes())?))
    };
    asked().unwrap_or_else(|e| {
        eprintln!("rime-remoted: '{}' was not asked about the earbuds: {e}", crate::dialer::printable(&c.name));
        silent(c, "offline")
    })
}

/// Another computer's answer, reduced to what is shown: its own words never
/// pass.
fn at_from(c: &Device, v: &Value) -> At {
    if v["reply"] != PEER_VERB {
        return silent(c, "unknown");
    }
    if let Some(why) = v["why"].as_str() {
        return silent(c, ["off", "busy"].into_iter().find(|w| *w == why).unwrap_or("unknown"));
    }
    let b = &v["battery"];
    At {
        connected: v["connected"] == true,
        battery: battery_of([&b["left"], &b["right"], &b["case"]]),
        why: None,
        ..silent(c, "")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::net::UnixListener;

    const BUDS: &str = "80:99:E7:00:00:01";

    /// A `rime-buds` that writes down each request.
    fn fake(tag: &str, connected: bool) -> (Buds, Arc<Mutex<Vec<String>>>) {
        let dir = std::env::temp_dir().join(format!("rime-remoted-earbuds-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).expect("dir");
        let socket = dir.join("rime-buds.sock");
        let listener = UnixListener::bind(&socket).expect("bind");
        let seen = Arc::new(Mutex::new(Vec::new()));
        let log = Arc::clone(&seen);
        std::thread::spawn(move || {
            for s in listener.incoming() {
                let mut s = s.expect("client");
                let mut line = String::new();
                BufReader::new(s.try_clone().expect("clone")).read_line(&mut line).expect("line");
                let v: Value = serde_json::from_str(&line).expect("json");
                let cmd = v["cmd"].as_str().expect("cmd").to_string();
                let reply = if cmd == "status" {
                    json!({"device": {"address": BUDS, "name": "WF-1000XM6", "connected": connected},
                           "battery": {"left": {"level": 85, "charging": false}, "right": null, "case": {"level": 48}}})
                } else {
                    json!({"ok": true})
                };
                log.lock().unwrap().push(cmd);
                let _ = writeln!(s, "{reply}");
            }
        });
        (Buds { socket }, seen)
    }

    fn a_state(tag: &str) -> (Arc<State>, Device, PathBuf) {
        let (state, dir) = crate::serve::tests::a_state(tag);
        let peer = {
            let mut store = state.devices().expect("store");
            let c = store.pair_computer(&[61; 32], &state.identity.public_bytes(), "desk", vec![], None, 1).expect("pair");
            state.save_devices(&store).expect("save");
            c
        };
        (state, peer, dir)
    }

    fn line(ask: &str) -> Vec<u8> {
        json!({"cmd": PEER_VERB, "address": BUDS, "do": ask}).to_string().into_bytes()
    }

    #[test]
    fn a_peer_gets_the_sound_paused_before_the_earbuds_are_let_go() {
        let (state, peer, dir) = a_state("buds-order");
        for (ask, paused, then) in [
            ("where", false, None),
            ("controls", false, Some("let-go")),
            ("sound", true, Some("let-go")),
            ("disconnect", true, Some("disconnect")),
        ] {
            let (buds, seen) = fake(&format!("order-{ask}"), true);
            let log = Arc::clone(&seen);
            let r = answer_with(&state, &peer.id, &line(ask), Instant::now(), &buds, |a| {
                assert_eq!(a, BUDS);
                log.lock().unwrap().push("pause".into());
                Ok(())
            });
            let v: Value = serde_json::from_slice(&r).expect("json");
            assert_eq!(v, json!({"reply": PEER_VERB, "connected": true, "battery": {"left": 85, "case": 48}}), "{ask}");
            let mut want = vec!["status"];
            want.extend(paused.then_some("pause"));
            want.extend(then);
            assert_eq!(*seen.lock().unwrap(), want, "{ask}");
        }
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn a_peer_reaches_nothing_when_off_removed_wrong_or_too_often() {
        let (state, peer, dir) = a_state("buds-refused");
        let (buds, seen) = fake("refused", true);
        let ask = |who: &str, l: &[u8], now: Instant| -> Value {
            let r = answer_with(&state, who, l, now, &buds, |_| panic!("paused"));
            serde_json::from_slice(&r).expect("json")
        };
        let t = Instant::now();
        assert_eq!(ask("nobody", &line("sound"), t)["why"], "off");
        let set = |on: bool| {
            let mut store = state.devices().expect("store");
            store.set_computer_earbuds(&peer.id, on).expect("switch");
            state.save_devices(&store).expect("save");
        };
        set(false);
        assert_eq!(ask(&peer.id, &line("sound"), t), json!({"reply": PEER_VERB, "connected": false, "why": "off"}));
        set(true);
        for bad in [&b"x"[..], br#"{"cmd":"peer_earbuds"}"#, br#"{"address":"80:99:E7:00:00:01","do":"power-off"}"#] {
            assert_eq!(ask(&peer.id, bad, t)["kind"], "bad_request");
        }
        assert!(seen.lock().unwrap().is_empty(), "a refused request reached rime-buds");
        // Another pair's address: nothing is said about these, and nothing done.
        let other = json!({"address": "80:99:E7:00:00:02", "do": "disconnect"}).to_string();
        assert_eq!(ask(&peer.id, other.as_bytes(), t), json!({"reply": PEER_VERB, "connected": false, "why": "unknown"}));
        assert_eq!(*seen.lock().unwrap(), ["status"]);
        for _ in 1..RATE {
            assert_eq!(ask(&peer.id, &line("where"), t)["connected"], true);
        }
        assert_eq!(ask(&peer.id, &line("where"), t)["why"], "busy");
        assert_eq!(ask(&peer.id, &line("where"), t + RATE_WINDOW)["connected"], true);
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn earbuds_that_are_not_connected_here_pause_nothing() {
        let (state, peer, dir) = a_state("buds-away");
        let (buds, seen) = fake("away", false);
        let r = answer_with(&state, &peer.id, &line("disconnect"), Instant::now(), &buds, |_| panic!("paused"));
        assert_eq!(serde_json::from_slice::<Value>(&r).expect("json")["connected"], false);
        assert_eq!(*seen.lock().unwrap(), ["status"]);
        let _ = std::fs::remove_dir_all(dir);
    }

    /// Computers "a" (has the earbuds), "b" (does not) and "slow" (answers late).
    fn three() -> (Vec<Device>, PathBuf) {
        let (state, _, dir) = a_state("buds-three");
        let mut store = state.devices().expect("store");
        let own = state.identity.public_bytes();
        let all = [("a", 1u8), ("b", 2), ("slow", 3)]
            .map(|(n, k)| store.pair_computer(&[k; 32], &own, n, vec![], None, 1).expect("pair"));
        (all.to_vec(), dir)
    }

    type Log = Arc<Mutex<Vec<String>>>;

    fn peers(log: &Log) -> impl Fn(&Device, Ask) -> At + Clone + Send + 'static {
        let log = Arc::clone(log);
        move |c, ask| {
            if c.name == "slow" {
                std::thread::sleep(Duration::from_millis(700));
            }
            log.lock().unwrap().push(format!("{} {}", c.name, ask.word()));
            At { connected: c.name == "a", why: None, ..silent(c, "") }
        }
    }

    #[test]
    fn the_others_pause_before_this_computer_connects_and_a_slow_one_does_not_hold_it_up() {
        let (computers, dir) = three();
        let log = Log::default();
        let start = Instant::now();
        let (r, at) = bring_here(&computers, Duration::from_millis(250), peers(&log), || {
            log.lock().unwrap().push("connect".into());
            Ok(())
        });
        assert_eq!(r, Ok(()));
        assert!(start.elapsed() < Duration::from_millis(600), "waited for the slow computer: {:?}", start.elapsed());
        let seen = log.lock().unwrap().clone();
        assert_eq!(seen.len(), 3, "{seen:?}");
        assert_eq!(seen[2], "connect", "{seen:?}");
        assert_eq!(at.iter().map(|a| a.why.as_deref()).collect::<Vec<_>>(), [None, None, Some("offline")]);
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn earbuds_that_will_not_connect_are_freed_by_their_holder_and_tried_once_more() {
        let (computers, dir) = three();
        let log = Log::default();
        let mut tries = 0;
        let (r, _) = bring_here(&computers[..2], Duration::from_secs(2), peers(&log), || {
            tries += 1;
            if tries == 1 { Err("page timeout".into()) } else { Ok(()) }
        });
        assert_eq!((r, tries), (Ok(()), 2));
        let seen = log.lock().unwrap().clone();
        assert_eq!(seen[2..], ["a disconnect"], "only the holder is asked to disconnect: {seen:?}");
        // Nobody has them: the first error stands, with no second try.
        let mut tries = 0;
        let (r, _) = bring_here(&computers[1..2], Duration::from_secs(2), peers(&log), || {
            tries += 1;
            Err("page timeout".into())
        });
        assert_eq!((r, tries), (Err("page timeout".to_string()), 1));
        let _ = std::fs::remove_dir_all(dir);
    }

    #[test]
    fn another_computers_answer_is_reduced_to_known_values() {
        let (computers, dir) = three();
        let c = &computers[0];
        let at = at_from(c, &json!({"reply": PEER_VERB, "connected": true, "battery": {"left": 250, "right": 7}}));
        assert_eq!((at.connected, at.battery), (true, Some(Battery { right: Some(7), ..Battery::default() })));
        for hostile in [json!({"reply": PEER_VERB, "why": "<b>rm -rf</b>"}), json!({"reply": "error", "message": "x"}), json!(5)] {
            assert_eq!(at_from(c, &hostile), silent(c, "unknown"));
        }
        let _ = std::fs::remove_dir_all(dir);
    }
}
