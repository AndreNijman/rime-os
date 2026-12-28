//! The rules the app keeps whatever the screens or a computer send it,
//! driven with a made-up outside so that every order of events can be had.

use std::cell::{Cell, RefCell};
use std::path::PathBuf;
use std::rc::Rc;

use rime_computers::app::{App, World, HIDDEN_DROP, HIDDEN_LOCK, IDLE_LOCK};
use rime_computers::net::NetError;
use rime_computers::vault::Computer;
use rime_remote_core::identity::Identity;
use rime_remote_core::pairing::PairingOffer;
use rime_remote_core::wire::Frame;
use serde_json::{json, Value};

#[derive(Default)]
struct Outside {
    now: Cell<u64>,
    locked: Cell<bool>,
    said: RefCell<Vec<Value>>,
    sent: RefCell<Vec<Frame>>,
    dials: RefCell<Vec<u64>>,
    hung_up: Cell<usize>,
    pairs: RefCell<Vec<PairingOffer>>,
    here: RefCell<Vec<Value>>,
    asked: Cell<u64>,
    names: Cell<u32>,
}

struct Fake(Rc<Outside>);

impl World for Fake {
    fn now(&self) -> u64 {
        self.0.now.get()
    }
    fn wall(&self) -> u64 {
        1_000_000 + self.0.now.get()
    }
    fn emit(&mut self, v: Value) {
        self.0.said.borrow_mut().push(v);
    }
    fn dial(&mut self, _: &Computer, attempt: u64) {
        self.0.dials.borrow_mut().push(attempt);
    }
    fn send(&mut self, _: &str, f: Frame) {
        self.0.sent.borrow_mut().push(f);
    }
    fn hang_up(&mut self, _: &str) {
        self.0.hung_up.set(self.0.hung_up.get() + 1);
    }
    fn pair(&mut self, offer: PairingOffer, _: String, _: String) {
        self.0.pairs.borrow_mut().push(offer);
    }
    fn ask_here(&mut self, line: Value, asked: u64) {
        self.0.asked.set(asked);
        self.0.here.borrow_mut().push(line);
    }
    fn locked(&self) -> bool {
        self.0.locked.get()
    }
    fn keypair(&mut self) -> Option<([u8; 32], String)> {
        let id = Identity::generate().ok()?;
        Some((id.secret_bytes_for_handshake(), id.public_key()))
    }
    fn unique(&mut self) -> String {
        self.0.names.set(self.0.names.get() + 1);
        format!("unique-{}", self.0.names.get())
    }
}

struct Rig {
    out: Rc<Outside>,
    app: App<Fake>,
    dir: PathBuf,
    id: String,
    attempt: u64,
}

impl Drop for Rig {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

fn offer() -> PairingOffer {
    PairingOffer {
        v: rime_remote_core::REMOTE_PROTOCOL_VERSION,
        machine: "desk".into(),
        key: Identity::generate().expect("key").public_key(),
        token: rime_remote_core::b64_encode(&[1; 32]),
        lan: vec!["10.0.0.2:7443".into(), "10.8.0.2:7443".into()],
        relay: None,
        expires_ms: 1_100_000,
    }
}

const FEATURES: [&str; 8] =
    ["input_submit", "rename", "peek", "nex", "phone_input", "machine_lock", "machine_status", "session_name"];

impl Rig {
    /// A phone paired with one computer and connected to it.
    fn new(name: &str) -> Rig {
        let mut r = Rig::empty(name);
        r.pair();
        r.connect(&FEATURES);
        r
    }

    fn empty(name: &str) -> Rig {
        let dir = std::env::temp_dir().join(format!("rime-computers-rules-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let out = Rc::new(Outside::default());
        let app = App::new(Fake(Rc::clone(&out)), dir.clone(), "it's a phone".into());
        let mut r = Rig { out, app, dir, id: String::new(), attempt: 0 };
        r.command(json!({"do": "create", "passcode": "correct horse", "tag": 1}));
        assert_eq!(r.done(1)["ok"], true);
        r
    }

    fn pair(&mut self) {
        self.command(json!({"do": "pair", "code": offer().encode(), "tag": 2}));
        self.app.paired(Ok(()));
        assert_eq!(self.done(2)["ok"], true);
        self.id = self.last("state")["computers"][0]["id"].as_str().expect("id").into();
    }

    fn connect(&mut self, features: &[&str]) {
        self.attempt = *self.out.dials.borrow().last().expect("dialled");
        self.app.dialled(&self.id.clone(), self.attempt, Ok(("desk".into(), "10.0.0.2:7443".into())));
        self.answer("remote_hello", json!({"reply": "remote_hello", "features": features, "input": "on"}));
        self.answer("hello", json!({"reply": "hello", "version": 1, "features": features}));
        self.go(0);
        self.settle();
    }

    /// The answer to what `rime-remoted` was last asked.
    fn here(&mut self, answer: Result<Value, String>) {
        self.app.here(self.out.asked.get(), answer);
    }

    fn command(&mut self, v: Value) {
        self.app.command(&v);
    }

    /// A command for the one computer.
    fn on(&mut self, mut v: Value) {
        v["computer"] = self.id.clone().into();
        self.app.command(&v);
    }

    fn say(&mut self, f: Frame) {
        self.app.frame(&self.id.clone(), self.attempt, f);
    }

    fn go(&mut self, ms: u64) {
        self.out.now.set(self.out.now.get() + ms);
        self.app.tick();
    }

    /// Take every request sent so far.
    fn sent(&mut self) -> Vec<Value> {
        self.out
            .sent
            .borrow_mut()
            .drain(..)
            .map(|f| match f {
                Frame::Control(l) => serde_json::from_slice(&l).expect("json"),
                Frame::Open { channel, request } => {
                    json!({"open": channel, "request": serde_json::from_slice::<Value>(&request).expect("json")})
                }
                Frame::Data { channel, bytes } => json!({"data": channel, "bytes": String::from_utf8_lossy(&bytes)}),
                Frame::Close { channel, .. } => json!({"close": channel}),
                f => panic!("{f:?}"),
            })
            .collect()
    }

    fn answer(&mut self, to: &str, v: Value) {
        let first = self.out.sent.borrow_mut().remove(0);
        let Frame::Control(l) = &first else { panic!("{first:?}") };
        let l: Value = serde_json::from_slice(l).expect("json");
        assert_eq!(l["cmd"], to, "{l}");
        self.say(Frame::Control(v.to_string().into_bytes()));
    }

    /// Answer the usual polling until nothing is waiting.
    fn settle(&mut self) {
        while !self.out.sent.borrow().is_empty() {
            let line = match self.out.sent.borrow_mut().remove(0) {
                Frame::Control(l) => serde_json::from_slice::<Value>(&l).expect("json"),
                f => panic!("{f:?}"),
            };
            let v = match line["cmd"].as_str().expect("cmd") {
                "list" => json!({"reply": "sessions", "sessions": [session(3, 100, "working")]}),
                "nex" => json!({"reply": "nex", "response": {"jsonrpc": "2.0", "id": 1, "result": [approval("f1")]}}),
                _ => json!({"reply": "error", "kind": "internal", "message": "not in this test"}),
            };
            self.say(Frame::Control(v.to_string().into_bytes()));
        }
    }

    fn last(&self, ev: &str) -> Value {
        let said = self.out.said.borrow();
        said.iter().rev().find(|v| v["ev"] == ev).unwrap_or_else(|| panic!("no {ev} in {said:#?}")).clone()
    }

    fn done(&self, tag: u64) -> Value {
        let said = self.out.said.borrow();
        said.iter().find(|v| v["ev"] == "done" && v["tag"] == tag).cloned().unwrap_or(Value::Null)
    }
}

fn session(id: u64, started: i64, state: &str) -> Value {
    json!({"id": id, "started": started, "state": state, "agent": "claude", "cwd": "/home/me/work", "last_activity": started})
}

fn approval(fingerprint: &str) -> Value {
    json!({"approval_id": "a1", "tool": "run_command", "args": {"command": "rm -rf \u{202e}build"}, "summary": "tidy up",
           "fingerprint": fingerprint, "scopes": ["process.exec"], "reasons": ["mode build default: Ask"], "session_id": "s"})
}

fn sessions(s: Vec<Value>) -> Value {
    json!({"reply": "sessions", "sessions": s})
}

#[test]
fn a_reply_goes_only_to_the_session_it_was_written_for() {
    // What the computer lists when it is asked, and what must happen.
    for (now, sent, why) in [
        (vec![session(3, 100, "working")], true, "Sent."),
        (vec![session(3, 101, "working")], false, "belongs to another one"),
        (vec![], false, "no longer on the computer"),
        (vec![session(3, 100, "exited")], false, "has ended"),
        (vec![{ let mut s = session(3, 100, "working"); s["paused"] = true.into(); s }], false, "paused"),
    ] {
        let mut r = Rig::new("reply");
        r.on(json!({"do": "reply", "id": 3, "started": 100, "text": "yes\n", "tag": 9}));
        r.answer("list", sessions(now));
        let after = r.sent();
        if sent {
            assert_eq!(after, [json!({"cmd": "input", "id": 3, "data": "yes", "submit": true})]);
            r.say(Frame::Control(br#"{"reply":"ok"}"#.to_vec()));
        } else {
            assert_eq!(after, [] as [Value; 0], "{why}");
        }
        assert_eq!(r.done(9)["ok"], sent);
        assert!(r.done(9)["message"].as_str().expect("message").contains(why), "{}", r.done(9));
    }
}

#[test]
fn an_older_computer_gets_the_return_by_itself_a_moment_later() {
    let mut r = Rig::empty("older");
    r.pair();
    r.connect(&["peek"]);
    r.on(json!({"do": "reply", "id": 3, "started": 100, "text": "yes", "tag": 9}));
    r.answer("list", sessions(vec![session(3, 100, "working")]));
    assert_eq!(r.sent(), [json!({"cmd": "input", "id": 3, "data": "yes"})]);
    r.go(99);
    assert_eq!(r.sent(), [] as [Value; 0]);
    r.go(1);
    assert_eq!(r.sent(), [json!({"cmd": "input", "id": 3, "data": "\r"})]);
}

#[test]
fn an_approval_is_answered_only_as_it_was_shown_and_only_once() {
    let mut r = Rig::new("approve");
    let a = r.last("asks")["approvals"][0].clone();
    assert_eq!(a["fingerprint"], "f1");
    assert_eq!(a["args"], "command: rm -rf ⟨U+202E⟩build", "what could hide the command is spelled out");

    // Not one that was never shown, nor one whose contents are not what is
    // on the computer now.
    r.on(json!({"do": "approve", "approval": "a2", "fingerprint": "f1", "tag": 1001}));
    r.on(json!({"do": "approve", "approval": "a1", "fingerprint": "f0", "tag": 1002}));
    r.on(json!({"do": "approve", "approval": "a1", "tag": 1003}));
    assert_eq!(r.sent(), [] as [Value; 0]);
    for t in 1001..=1003 {
        assert_eq!(r.done(t)["ok"], false);
    }

    r.on(json!({"do": "approve", "approval": "a1", "fingerprint": "f1", "tag": 1004}));
    r.on(json!({"do": "approve", "approval": "a1", "fingerprint": "f1", "tag": 1005}));
    r.on(json!({"do": "deny", "approval": "a1", "fingerprint": "f1", "tag": 1006}));
    let sent = r.sent();
    assert_eq!(sent.len(), 1, "{sent:?}");
    assert_eq!(sent[0]["request"]["method"], "tools.approve");
    assert_eq!(sent[0]["request"]["params"]["fingerprint"], "f1");
    assert!(sent[0]["request"]["params"]["request_id"].is_string());
    assert_eq!((r.done(1005)["ok"].clone(), r.done(1006)["ok"].clone()), (json!(false), json!(false)));
    r.say(Frame::Control(br#"{"reply":"nex","response":{"id":1,"error":{"code":-32002,"message":"not from a phone"}}}"#.to_vec()));
    assert_eq!(r.done(1004), json!({"ev": "done", "tag": 1004, "ok": false, "message": "not from a phone"}));
}

#[test]
fn an_approval_that_changed_after_it_was_shown_is_not_given() {
    let mut r = Rig::new("changed");
    r.go(20_000);
    while !r.out.sent.borrow().is_empty() {
        let Frame::Control(l) = r.out.sent.borrow_mut().remove(0) else { panic!() };
        let l: Value = serde_json::from_slice(&l).expect("json");
        let v = if l["cmd"] == "nex" {
            json!({"reply": "nex", "response": {"result": [approval("f2")]}})
        } else {
            json!({"reply": "error", "kind": "internal", "message": ""})
        };
        r.say(Frame::Control(v.to_string().into_bytes()));
    }
    r.on(json!({"do": "approve", "approval": "a1", "fingerprint": "f1", "tag": 1}));
    assert_eq!(r.sent(), [] as [Value; 0]);
    assert!(r.last("done")["message"].as_str().expect("m").contains("has changed"));
}

#[test]
fn an_answer_lost_with_the_connection_is_sent_again_as_the_same_answer() {
    let mut r = Rig::new("resend");
    r.on(json!({"do": "approve", "approval": "a1", "fingerprint": "f1", "tag": 7}));
    let first = r.sent();
    r.app.lost(&r.id.clone(), r.attempt, "reset");
    assert_eq!(r.done(7), Value::Null, "not known yet, so not answered yet");
    r.go(1_000);
    r.attempt = *r.out.dials.borrow().last().expect("dials again by itself");
    r.app.dialled(&r.id.clone(), r.attempt, Ok(("desk".into(), "relay".into())));
    r.answer("remote_hello", json!({"reply": "remote_hello", "features": FEATURES}));
    r.answer("hello", json!({"reply": "hello", "features": FEATURES}));
    assert_eq!(r.sent()[0], first[0], "the same request id, so it counts once");
    r.say(Frame::Control(br#"{"reply":"nex","response":{"id":1,"result":{}}}"#.to_vec()));
    assert_eq!(r.done(7)["message"], "Allowed.");

    // Too long ago: the person is told instead.
    let mut r = Rig::new("resend-late");
    r.on(json!({"do": "deny", "approval": "a1", "fingerprint": "f1", "tag": 7}));
    r.sent();
    r.app.lost(&r.id.clone(), r.attempt, "reset");
    r.go(61_000);
    r.attempt = *r.out.dials.borrow().last().expect("dial");
    r.app.dialled(&r.id.clone(), r.attempt, Ok(("desk".into(), "relay".into())));
    r.answer("remote_hello", json!({"features": FEATURES}));
    r.answer("hello", json!({"features": FEATURES}));
    assert!(r.sent().iter().all(|l| l["request"]["method"] != "tools.deny"));
    assert_eq!(r.done(7)["ok"], false);
}

/// Every command a screen could send, right or wrong. None of them may
/// become an answer to a request for root, which is the computer's alone.
#[test]
fn nothing_the_screens_say_can_decide_a_root_request() {
    let mut r = Rig::new("root");
    r.on(json!({"do": "near"}));
    r.go(5_000);
    while !r.out.sent.borrow().is_empty() {
        let Frame::Control(l) = r.out.sent.borrow_mut().remove(0) else { panic!() };
        let l: Value = serde_json::from_slice(&l).expect("json");
        let v = match l["cmd"].as_str().expect("cmd") {
            "requests" => json!({"reply": "requests", "requests": [
                {"id": 8, "verb": "install", "packages": ["htop"], "decision": "pending", "agent": "claude"},
                {"id": 7, "verb": "install", "packages": ["btop"], "decision": "denied"}]}),
            _ => json!({"reply": "error", "kind": "internal", "message": ""}),
        };
        r.say(Frame::Control(v.to_string().into_bytes()));
    }
    let seen = r.last("asks")["requests"].clone();
    assert_eq!(seen, json!([{"id": 8, "effect": "Install htop", "reason": null, "agent": "Claude", "project": null}]));
    for verb in ["decide", "approve", "deny", "signal", "input", "attach", "term_text", "elevate", "nex", "request"] {
        r.on(json!({"do": verb, "id": 8, "approval": 8, "fingerprint": "8", "decision": "allow_once", "cmd": "decide",
                    "signal": "decide", "text": "decide"}));
    }
    for l in r.sent() {
        assert_ne!(l["cmd"], "decide", "{l}");
        assert_ne!(l["cmd"], "nex", "{l}");
    }
}

#[test]
fn the_keys_are_forgotten_when_the_phone_locks_or_the_app_is_left() {
    let gone = |r: &Rig| r.last("state")["vault"] == "locked" && r.last("state")["computers"] == json!([]);

    let mut r = Rig::new("lock-phone");
    r.out.locked.set(true);
    r.on(json!({"do": "approve", "approval": "a1", "fingerprint": "f1", "tag": 5}));
    assert_eq!(r.sent(), [] as [Value; 0], "nothing leaves a locked phone");
    assert!(gone(&r) && r.out.hung_up.get() > 0);
    r.command(json!({"do": "unlock", "passcode": "correct horse", "tag": 6}));
    assert_eq!(r.done(6)["ok"], false);

    let mut r = Rig::new("lock-hidden");
    r.command(json!({"do": "visible", "on": false}));
    r.go(HIDDEN_DROP - 1);
    assert_eq!(r.out.hung_up.get(), 0, "a short look elsewhere costs nothing");
    assert_eq!(r.sent(), [] as [Value; 0], "and nothing is asked meanwhile");
    r.go(1);
    assert_eq!(r.out.hung_up.get(), 1);
    assert!(!gone(&r));
    r.go(HIDDEN_LOCK - HIDDEN_DROP);
    assert!(gone(&r));

    let mut r = Rig::new("lock-idle");
    r.go(IDLE_LOCK - 1);
    assert!(!gone(&r));
    r.go(1);
    assert!(gone(&r));
}

#[test]
fn nothing_can_be_asked_before_the_passcode() {
    let mut r = Rig::new("locked");
    r.command(json!({"do": "lock"}));
    r.sent();
    for verb in ["approve", "reply", "pair", "term_open", "pad_open", "forget", "start", "lock_computer", "passcode"] {
        r.on(json!({"do": verb, "id": 3, "started": 100, "approval": "a1", "fingerprint": "f1", "tag": 50}));
        assert_eq!(r.last("done")["message"], "Unlock first.", "{verb}");
    }
    assert_eq!(r.sent(), [] as [Value; 0]);
    r.command(json!({"do": "unlock", "passcode": "wrong horse", "tag": 60}));
    assert_eq!(r.done(60)["ok"], false);
    r.command(json!({"do": "unlock", "passcode": "correct horse", "tag": 61}));
    assert_eq!(r.done(61)["ok"], true);
    assert_eq!(r.last("state")["computers"][0]["name"], "desk");
}

#[test]
fn a_pairing_code_is_checked_before_anything_is_dialled() {
    let mut r = Rig::empty("codes");
    let mut old = offer();
    old.expires_ms = 999_999;
    let mut newer = offer();
    newer.v += 1;
    for (code, why) in [("hello".into(), "not a pairing code"), (old.encode(), "has run out"), (newer.encode(), "different version")] {
        r.command(json!({"do": "pair", "code": code, "tag": 3}));
        assert!(r.last("done")["message"].as_str().expect("m").contains(why), "{}", r.last("done"));
    }
    assert!(r.out.pairs.borrow().is_empty());
    let o = offer();
    r.command(json!({"do": "pair", "code": o.encode(), "tag": 4}));
    r.app.paired(Err(NetError::Refused("The computer refused: no".into())));
    assert_eq!(r.last("state")["computers"], json!([]), "a refused pairing leaves nothing behind");
    r.command(json!({"do": "pair", "code": o.encode(), "tag": 5}));
    r.app.paired(Ok(()));
    r.command(json!({"do": "pair", "code": o.encode(), "tag": 6}));
    assert!(r.done(6)["message"].as_str().expect("m").contains("paired already"));
}

#[test]
fn a_computer_that_does_not_know_this_phone_is_not_asked_again_and_again() {
    let mut r = Rig::empty("refused");
    r.pair();
    let n = r.out.dials.borrow().len();
    r.app.dialled(&r.id.clone(), 1, Err(NetError::NotAccepted));
    assert_eq!(r.last("state")["computers"][0]["phase"], "refused");
    r.go(120_000);
    assert_eq!(r.out.dials.borrow().len(), n);
    r.on(json!({"do": "retry"}));
    assert_eq!(r.out.dials.borrow().len(), n + 1);
}

#[test]
fn an_old_connections_words_are_not_taken_for_the_new_ones() {
    let mut r = Rig::new("stale");
    let before = r.last("sessions");
    let old = r.attempt;
    r.app.lost(&r.id.clone(), old, "reset");
    r.go(1_000);
    let id = r.id.clone();
    r.app.frame(&id, old, Frame::Control(sessions(vec![]).to_string().into_bytes()));
    assert_eq!(r.last("sessions"), before);
    assert!(!r.app.wants(&id, old));
}

#[test]
fn the_terminal_opens_only_on_its_own_session_and_comes_back_after_a_drop() {
    let mut r = Rig::new("term");
    r.on(json!({"do": "term_open", "id": 3, "started": 99, "cols": 40, "rows": 10}));
    r.answer("list", sessions(vec![session(3, 100, "working")]));
    assert_eq!(r.sent(), [] as [Value; 0], "the number is another session's now");
    r.go(40);
    assert_eq!(r.last("term")["phase"], "ended");

    r.on(json!({"do": "term_open", "id": 3, "started": 100, "cols": 40, "rows": 10}));
    r.answer("list", sessions(vec![session(3, 100, "working")]));
    let sent = r.sent();
    let c = sent[0]["open"].as_u64().expect("channel") as u32;
    assert_eq!(sent[0]["request"], json!({"cmd": "attach", "id": 3, "cols": 40, "rows": 10, "replay": 65536}));
    r.say(Frame::Control(br#"{"reply":"attached","id":3}"#.to_vec()));
    r.say(Frame::Data { channel: c, bytes: b"hello\x1b[6n".to_vec() });
    assert_eq!(r.sent(), [json!({"data": c, "bytes": "\x1b[1;6R"})], "its question is answered");
    r.go(40);
    assert_eq!(r.last("term")["lines"]["0"], json!([[0, 5, "hello", "", "", 0]]));
    r.command(json!({"do": "term_text", "text": "c", "mods": 4}));
    r.command(json!({"do": "term_key", "key": "up"}));
    assert_eq!(r.sent(), [json!({"data": c, "bytes": "\x03"}), json!({"data": c, "bytes": "\x1b[A"})]);

    r.app.lost(&r.id.clone(), r.attempt, "reset");
    r.command(json!({"do": "term_text", "text": "lost"}));
    assert_eq!(r.sent(), [] as [Value; 0], "typing into a gap goes nowhere, and does not arrive later");
    r.go(1_000);
    assert_eq!(r.last("term")["phase"], "lost");
    r.attempt = *r.out.dials.borrow().last().expect("dial");
    r.app.dialled(&r.id.clone(), r.attempt, Ok(("desk".into(), "relay".into())));
    r.answer("remote_hello", json!({"features": FEATURES}));
    r.answer("hello", json!({"features": FEATURES}));
    r.answer("list", sessions(vec![session(3, 100, "working")]));
    assert_eq!(r.sent()[0]["request"]["cmd"], "attach");
}

fn pad(r: &mut Rig) -> u32 {
    r.on(json!({"do": "pad_open"}));
    let c = r.sent()[0]["open"].as_u64().expect("channel") as u32;
    r.say(Frame::Control(br#"{"reply":"input_ready"}"#.to_vec()));
    assert_eq!(r.last("pad")["phase"], "ready");
    c
}

#[test]
fn leaving_the_touchpad_lets_go_of_what_it_holds() {
    let mut r = Rig::new("pad-leave");
    let c = pad(&mut r);
    r.command(json!({"do": "pad_button", "button": "left", "down": true}));
    assert_eq!(r.sent().len(), 1);
    r.command(json!({"do": "visible", "on": false}));
    let sent = r.sent();
    assert!(sent[0]["bytes"].as_str().expect("frame").contains(r#""p":false"#), "{sent:?}");
    assert_eq!(sent[1], json!({"close": c}));
}

#[test]
fn touches_made_while_the_computer_is_locked_do_not_arrive_later() {
    let mut r = Rig::new("pad-paused");
    let c = pad(&mut r);
    r.say(Frame::Data { channel: c, bytes: b"{\"event\":\"input_paused\",\"why\":\"locked\"}\n".to_vec() });
    r.command(json!({"do": "pad_text", "text": "secret"}));
    r.command(json!({"do": "pad_button", "button": "left", "down": true}));
    r.say(Frame::Data { channel: c, bytes: b"{\"event\":\"input_res".to_vec() });
    r.say(Frame::Data { channel: c, bytes: b"umed\"}\n".to_vec() });
    assert_eq!(r.last("pad")["phase"], "ready");
    r.go(20);
    assert_eq!(r.sent().iter().filter(|l| l["data"] == c).count(), 0);
}

#[test]
fn a_touchpad_that_is_off_says_the_command_that_turns_it_on() {
    let mut r = Rig::new("pad-off");
    r.on(json!({"do": "pad_open"}));
    r.sent();
    r.say(Frame::Control(
        br#"{"reply":"error","kind":"not_allowed","message":"run: rime remote devices grant my-phone input on"}"#.to_vec(),
    ));
    assert_eq!(r.last("pad")["command"], "rime remote devices grant my-phone input on");
    r.command(json!({"do": "pad_retry"}));
    r.sent();
    r.say(Frame::Control(br#"{"reply":"error","kind":"not_allowed","message":"no"}"#.to_vec()));
    assert_eq!(r.last("pad")["command"], r"rime remote devices grant 'it'\''s a phone' input on", "quoted for a shell");
    r.command(json!({"do": "pad_retry"}));
    r.sent();
    r.say(Frame::Control(br#"{"reply":"error","kind":"stopped","message":"stopped; try again in 12 s"}"#.to_vec()));
    assert_eq!(r.last("pad")["phase"], "stopped");
    r.go(11_999);
    assert!(r.sent().iter().all(|l| l["open"].is_null()));
    r.go(1);
    assert!(r.sent().iter().any(|l| l["open"].is_u64()), "it opens again by itself");
}

#[test]
fn a_list_too_large_for_one_frame_comes_on_a_channel() {
    let mut r = Rig::new("large");
    r.go(20_000);
    let mut channel = None;
    while !r.out.sent.borrow().is_empty() {
        let next = r.out.sent.borrow_mut().remove(0);
        match next {
            Frame::Open { channel: c, request } => {
                assert!(String::from_utf8_lossy(&request).contains("tools.pending"));
                channel = Some(c);
                continue;
            }
            Frame::Control(l) if String::from_utf8_lossy(&l).contains("tools.pending") => {
                r.app.frame(&r.id.clone(), r.attempt, Frame::Control(br#"{"reply":"error","kind":"too_large","message":""}"#.to_vec()))
            }
            _ => r.app.frame(&r.id.clone(), r.attempt, Frame::Control(br#"{"reply":"error","kind":"","message":""}"#.to_vec())),
        }
    }
    let c = channel.expect("asked again on a channel");
    r.say(Frame::Control(br#"{"reply":"streaming"}"#.to_vec()));
    let body = json!({"id": 1, "result": [approval("big")]}).to_string().into_bytes();
    for part in body.chunks(50) {
        r.say(Frame::Data { channel: c, bytes: part.to_vec() });
    }
    r.say(Frame::Close { channel: c, reason: String::new() });
    assert_eq!(r.last("asks")["approvals"][0]["fingerprint"], "big");
}

#[test]
fn an_agent_starts_only_where_the_computer_offered() {
    let mut r = Rig::new("start");
    r.on(json!({"do": "near"}));
    r.answer("projects", json!({"reply": "projects", "projects": [{"root": "/home/me/work", "name": "work"}]}));
    r.answer("profiles", json!({"reply": "profiles", "profiles": [
        {"agent": "claude", "display": "Claude Code", "program_found": true, "command_required": false},
        {"agent": "generic", "display": "Generic", "command_required": true}]}));
    for (project, agent) in [("/etc", "claude"), ("/home/me/work", "generic")] {
        r.on(json!({"do": "start", "project": project, "agent": agent, "prompt": "go", "tag": 30}));
        assert_eq!(r.last("done")["ok"], false);
    }
    r.on(json!({"do": "start", "project": "/home/me/work", "agent": "claude", "prompt": " go ", "tag": 31}));
    assert_eq!(r.sent(), [json!({"cmd": "run", "cwd": "/home/me/work", "agent": "claude", "prompt": "go", "cols": 80, "rows": 24, "checkpoint": false})]);
    r.say(Frame::Control({ let mut s = session(5, 200, "starting"); s["reply"] = "session".into(); s.to_string().into_bytes() }));
    assert_eq!(r.done(31)["session"], json!({"id": 5, "started": 200}));
}

/// The clock never asks for a turn it then does nothing with, which would
/// keep the processor awake.
#[test]
fn an_idle_connection_wakes_the_phone_only_for_its_polls() {
    let mut r = Rig::new("idle");
    r.on(json!({"do": "near"}));
    r.go(0);
    r.settle();
    let (mut turns, end) = (0, r.out.now.get() + 60_000);
    while r.out.now.get() < end {
        let due = r.app.due().expect("something is always due while it is open");
        assert!(due > r.out.now.get(), "due at {due}, and it is {}", r.out.now.get());
        r.out.now.set(due);
        r.app.tick();
        r.settle();
        turns += 1;
    }
    assert!(turns <= 32, "{turns} turns in a minute");
}

/// The code is spent by the first computer that reads it, so only an address
/// where nothing answered may be followed by another.
#[test]
fn a_code_goes_to_the_next_address_only_while_it_is_unspent() {
    let error = |m: &str| Ok(json!({"reply": "error", "message": m}));
    let mut r = Rig::new("join");
    let asked = |r: &Rig| r.out.here.borrow().iter().map(|v| v["address"].as_str().unwrap_or("").to_string()).collect::<Vec<_>>();

    r.on(json!({"do": "join", "code": "12 34", "tag": 20}));
    assert_eq!(r.done(20)["ok"], false);
    assert_eq!(asked(&r).len(), 0, "a code that cannot be one was sent");

    r.on(json!({"do": "join", "code": "123 456", "tag": 21}));
    assert_eq!(r.out.here.borrow()[0], json!({"cmd": "computer_add", "address": "10.0.0.2:7443", "code": "123456"}));
    r.on(json!({"do": "join", "code": "654321", "tag": 22}));
    assert_eq!(r.done(22)["ok"], false, "two at once");
    r.here(error("could not reach 10.0.0.2:7443: timed out"));
    assert_eq!(asked(&r), ["10.0.0.2:7443", "10.8.0.2:7443"]);
    assert_eq!(r.done(21), Value::Null);
    r.here(error("the code did not match"));
    assert_eq!(r.done(21)["ok"], false);
    assert_eq!(asked(&r).len(), 2, "a spent code was sent again");

    r.on(json!({"do": "join", "code": "123456", "tag": 23}));
    r.here(error("the code did not match"));
    assert_eq!(asked(&r).len(), 3, "a spent code was sent to the second address");

    r.on(json!({"do": "join", "code": "123456", "tag": 24}));
    r.here(error("could not reach 10.0.0.2:7443: timed out"));
    r.here(error("could not reach 10.8.0.2:7443: timed out"));
    assert!(r.done(24)["message"].as_str().expect("message").starts_with("Nothing answered"), "{}", r.done(24));

    // Nothing here repeats the code back to the screens.
    assert!(!json!(*r.out.said.borrow()).to_string().contains("123456"));
}

#[test]
fn the_screens_learn_which_computers_this_phone_is_paired_with_as_computers() {
    let mut r = Rig::new("joined");
    assert_eq!(r.last("state")["computers"][0]["joined"], Value::Null, "known before it was asked");
    let key = r.out.pairs.borrow()[0].key.clone();
    let list = |revoked: Value| Ok(json!({"reply": "computers", "computers": [{"public_key": key, "revoked_ms": revoked}]}));
    r.command(json!({"do": "look_here"}));
    r.here(list(Value::Null));
    assert_eq!(r.last("state")["computers"][0]["joined"], true);
    r.command(json!({"do": "look_here"}));
    r.here(list(json!(5)));
    assert_eq!(r.last("state")["computers"][0]["joined"], false, "a removed computer still counts");
    r.command(json!({"do": "look_here"}));
    r.here(Err("Rime Remote is not running on this phone.".into()));
    assert_eq!(r.last("state")["computers"][0]["joined"], Value::Null);
    // Locked while the answer was on its way: it is not kept.
    r.command(json!({"do": "look_here"}));
    r.command(json!({"do": "lock"}));
    r.here(list(Value::Null));
    assert_eq!(r.last("state")["computers"], json!([]));
    r.command(json!({"do": "unlock", "passcode": "correct horse", "tag": 30}));
    assert_eq!(r.last("state")["computers"][0]["joined"], Value::Null);
}
