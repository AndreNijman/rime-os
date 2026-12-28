//! The shipped `rime-computers-link` against the real `rime-remoted` and
//! `rime-agentd`: paired, unlocked again, an approval, a reply, a terminal
//! and the touchpad, over loopback.
//!
//! Every daemon has its own runtime, state and data directories, and is
//! killed by the handle this file holds.

use std::io::{BufRead, BufReader, Write};
use std::os::unix::fs::{MetadataExt, PermissionsExt};
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, Instant};

use rime_remote_core::pairing::PairingOffer;
use serde_json::{json, Value};

const WAIT: Duration = Duration::from_secs(10);

/// A binary of the workspace beside this package's own.
fn bin(name: &str) -> PathBuf {
    let path = Path::new(env!("CARGO_BIN_EXE_rime-computers-link")).with_file_name(name);
    assert!(path.exists(), "{} is not built: run `cargo build --workspace` first", path.display());
    path
}

struct Desk {
    root: PathBuf,
    children: Vec<Child>,
    port: u16,
    /// What nexd was asked, and what it says is waiting.
    asked: Arc<Mutex<Vec<Value>>>,
}

impl Drop for Desk {
    fn drop(&mut self) {
        for c in &mut self.children {
            let _ = c.kill();
            let _ = c.wait();
        }
        let _ = std::fs::remove_dir_all(&self.root);
    }
}

/// nexd as far as this app needs it: one approval, gone once it is answered.
fn fake_nexd(socket: &Path) -> Arc<Mutex<Vec<Value>>> {
    let listener = UnixListener::bind(socket).expect("bind");
    let asked = Arc::new(Mutex::new(Vec::<Value>::new()));
    let seen = Arc::clone(&asked);
    std::thread::spawn(move || {
        for conn in listener.incoming().flatten() {
            let seen = Arc::clone(&seen);
            std::thread::spawn(move || {
                let mut w = conn.try_clone().expect("clone");
                for l in BufReader::new(conn).lines().map_while(Result::ok) {
                    let v: Value = serde_json::from_str(&l).expect("json");
                    let mut seen = seen.lock().expect("lock");
                    seen.push(v.clone());
                    let answered = seen.iter().any(|v| v["method"] == "tools.approve");
                    let result = match v["method"].as_str() {
                        Some("tools.pending") if answered => json!([]),
                        Some("tools.pending") => json!([{
                            "approval_id": "a1", "tool": "run_command", "args": {"command": "git push"},
                            "fingerprint": "f1", "scopes": ["process.exec"], "reasons": [], "session_id": "s",
                        }]),
                        _ => json!({}),
                    };
                    if writeln!(w, "{}", json!({"jsonrpc": "2.0", "id": v["id"], "result": result})).is_err() {
                        return;
                    }
                }
            });
        }
    });
    asked
}

fn one_line(socket: &Path, line: &Value) -> Value {
    let mut s = UnixStream::connect(socket).expect("connect");
    s.set_read_timeout(Some(WAIT)).expect("timeout");
    writeln!(s, "{line}").expect("write");
    let mut reply = String::new();
    BufReader::new(s).read_line(&mut reply).expect("read");
    serde_json::from_str(&reply).expect("json")
}

impl Desk {
    fn start(name: &str) -> Desk {
        let root = std::env::temp_dir().join(format!("rime-computers-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        for d in ["run/rime-remote", "state", "input", "home"] {
            std::fs::create_dir_all(root.join(d)).expect("mkdir");
        }
        // An unlocked desktop, said the way the Shell and logind say it.
        std::fs::write(root.join("input/sources.json"), r#"{"locked_hint":false}"#).expect("write");
        let lock = root.join("run/rime-remote/lock.json");
        std::fs::write(&lock, r#"{"locked":false}"#).expect("write");
        std::fs::set_permissions(&lock, std::fs::Permissions::from_mode(0o600)).expect("mode");

        let nexd = root.join("nexd.sock");
        let asked = fake_nexd(&nexd);
        let mut d = Desk { root, children: Vec::new(), port: 0, asked };
        let agentd = d.command("rime-agentd").stderr(Stdio::null()).spawn().expect("rime-agentd");
        d.children.push(agentd);
        let log = d.root.join("remoted.log");
        let remoted = d
            .command("rime-remoted")
            .args(["--port", "0", "--allow-foreground", "--nexd"])
            .arg(&nexd)
            .stderr(std::fs::File::create(&log).expect("log"))
            .spawn()
            .expect("rime-remoted");
        d.children.push(remoted);
        let said = || std::fs::read_to_string(&log).unwrap_or_default();
        let end = Instant::now() + WAIT;
        while d.port == 0 || UnixStream::connect(d.root.join("run/rime-agentd/control.sock")).is_err() {
            assert!(Instant::now() < end, "the daemons did not come up: {}", said());
            std::thread::sleep(Duration::from_millis(25));
            let port = said().lines().find_map(|l| {
                l.strip_prefix("rime-remoted: listening on ")?.split(',').next()?.trim().parse().ok()
            });
            d.port = port.unwrap_or(0);
        }
        d
    }

    fn command(&self, name: &str) -> Command {
        let at = |p: &str| self.root.join(p);
        let mut c = Command::new(bin(name));
        c.env("XDG_RUNTIME_DIR", at("run"))
            .env("XDG_STATE_HOME", at("state"))
            .env("HOME", at("home"))
            .env("RIME_AGENT_SCRATCH_ROOT", at("scratch"))
            .env("RIME_AGENTD_DESKTOP_STUB", at("desk"))
            .env("RIME_REMOTED_MACHINE_STUB", at("machine"))
            .env("RIME_REMOTED_NOTIFY_STUB", at("notify"))
            .env("RIME_REMOTED_MEDIA_STUB", at("media"))
            .env("RIME_REMOTED_INPUT_STUB", at("input"))
            .stdout(Stdio::null());
        c
    }

    fn remoted(&self, line: Value) -> Value {
        one_line(&self.root.join("run/rime-remoted/control.sock"), &line)
    }

    /// A pairing code, dialled over loopback. `None` when this process may
    /// not ask for one: pairing needs a login session, which a build sandbox
    /// has not got.
    fn code(&self) -> Option<String> {
        let r = self.remoted(json!({"cmd": "pair"}));
        if r["reply"] == "error" {
            let placement = rime_agent_core::origin::observe_pid(std::process::id() as i32);
            let why = r["message"].as_str().unwrap_or_default();
            let placed = match &placement {
                Ok(o) => why.contains(o.as_str()),
                Err(_) => why.contains("/proc/") || why.contains("cgroup"),
            };
            assert!(placed, "pairing was refused for another reason than where this runs ({placement:?}): {r}");
            assert!(
                std::env::var_os("RIME_REQUIRE_LOCAL_ORIGIN").is_none(),
                "RIME_REQUIRE_LOCAL_ORIGIN is set and this run holds no login session: {why}"
            );
            eprintln!("SKIP: this process may not pair ({why})");
            return None;
        }
        let mut o = PairingOffer::decode(r["qr"].as_str().expect("qr")).expect("offer");
        // Nothing listens on the first, as when a computer has moved.
        o.lan = vec!["127.0.0.1:1".into(), format!("127.0.0.1:{}", self.port)];
        o.relay = None;
        Some(o.encode())
    }
}

struct Phone {
    child: Child,
    stdin: Option<ChildStdin>,
    said: mpsc::Receiver<Value>,
    seen: Vec<Value>,
    tags: u64,
}

impl Drop for Phone {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Phone {
    /// The app's other half, with the data directory `root/phone`.
    fn start(root: &Path) -> Phone {
        std::fs::create_dir_all(root.join("phone-run")).expect("mkdir");
        Phone::beside(root, &root.join("phone-run"))
    }

    /// The same, with the runtime directory `run`.
    fn beside(root: &Path, run: &Path) -> Phone {
        let mut child = Command::new(env!("CARGO_BIN_EXE_rime-computers-link"))
            .args(["--name", "test phone"])
            .env("XDG_DATA_HOME", root.join("phone"))
            .env("XDG_RUNTIME_DIR", run)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .expect("rime-computers-link");
        let (tx, said) = mpsc::channel();
        let out = BufReader::new(child.stdout.take().expect("stdout"));
        std::thread::spawn(move || {
            for l in out.lines().map_while(Result::ok) {
                if tx.send(serde_json::from_str(&l).expect("json")).is_err() {
                    return;
                }
            }
        });
        let stdin = child.stdin.take();
        Phone { child, stdin, said, seen: Vec::new(), tags: 0 }
    }

    fn tell(&mut self, v: Value) {
        writeln!(self.stdin.as_mut().expect("stdin"), "{v}").expect("write");
    }

    /// Wait for something said since the last wait.
    fn until(&mut self, what: &str, ok: impl Fn(&Value) -> bool) -> Value {
        let end = Instant::now() + WAIT;
        loop {
            let left = end.saturating_duration_since(Instant::now());
            match self.said.recv_timeout(left) {
                Ok(v) => {
                    self.seen.push(v.clone());
                    if ok(&v) {
                        return v;
                    }
                }
                Err(e) => panic!("waited for {what} ({e}); heard {:#?}", self.seen),
            }
        }
    }

    /// Do something and get its answer.
    fn ask(&mut self, mut v: Value) -> Value {
        self.tags += 1;
        let tag = self.tags;
        v["tag"] = tag.into();
        self.tell(v.clone());
        self.until(&v.to_string(), |e| e["ev"] == "done" && e["tag"] == tag)
    }
}

#[test]
fn a_phone_pairs_answers_types_and_points_and_is_cut_off_by_revoke() {
    let desk = Desk::start("live");
    let Some(code) = desk.code() else { return };
    let agentd = desk.root.join("run/rime-agentd/control.sock");
    let run = |program: &str| {
        let r = one_line(&agentd, &json!({"cmd": "run", "agent": "generic", "cwd": "/tmp", "sandbox": "unrestricted",
                                          "cols": 80, "rows": 24, "args": [program]}));
        assert_eq!(r["reply"], "session", "{r}");
        (r["id"].clone(), r["started"].clone())
    };
    let (cat, started) = run("/bin/cat");

    let mut p = Phone::start(&desk.root);
    p.until("the first state", |v| v["ev"] == "state" && v["vault"] == "none");
    assert_eq!(p.ask(json!({"do": "create", "passcode": "correct horse"}))["ok"], true);
    let r = p.ask(json!({"do": "pair", "code": code}));
    assert_eq!(r["ok"], true, "{r}");
    let up = |v: &Value| v["ev"] == "state" && v["computers"][0]["phase"] == "up" && v["computers"][0]["can"]["touchpad"] == true;
    let id = p.until("the computer", up)["computers"][0]["id"].clone();
    let device = desk.remoted(json!({"cmd": "devices"}))["devices"][0].clone();
    assert_eq!((&device["name"], &device["requires_user_verification"]), (&json!("test phone"), &json!(true)));

    // Quit and come back: the pairing is on disk, sealed.
    drop(p.stdin.take());
    assert!(p.child.wait().expect("wait").success());
    let vault = desk.root.join("phone/rime-computers/vault.json");
    assert_eq!(std::fs::metadata(&vault).expect("vault").permissions().mode() & 0o777, 0o600);
    let kept = std::fs::read_to_string(&vault).expect("vault");
    assert!(!kept.contains("127.0.0.1") && !kept.contains(device["public_key"].as_str().expect("key")), "{kept}");
    let mut p = Phone::start(&desk.root);
    p.until("a locked vault", |v| v["ev"] == "state" && v["vault"] == "locked");
    assert_eq!(p.ask(json!({"do": "unlock", "passcode": "not this one"}))["ok"], false);
    assert_eq!(p.ask(json!({"do": "unlock", "passcode": "correct horse"}))["ok"], true);
    p.until("the computer again", up);
    p.tell(json!({"do": "near", "computer": id}));

    // The approval, once, with what was shown.
    p.until("the approval", |v| v["ev"] == "asks" && v["approvals"][0]["fingerprint"] == "f1");
    let r = p.ask(json!({"do": "approve", "computer": id, "approval": "a1", "fingerprint": "f1"}));
    assert_eq!(r["ok"], true, "{r}");
    p.until("it gone from the list", |v| v["ev"] == "asks" && v["approvals"] == json!([]));
    let sent: Vec<Value> = desk.asked.lock().expect("lock").iter().filter(|v| v["method"] == "tools.approve").cloned().collect();
    assert_eq!(sent.len(), 1, "{sent:?}");
    assert_eq!(sent[0]["params"]["fingerprint"], "f1");

    // A terminal on the running session, and typing in it.
    p.tell(json!({"do": "term_open", "computer": id, "id": cat, "started": started, "cols": 60, "rows": 12}));
    p.until("the terminal", |v| v["ev"] == "term" && v["phase"] == "live");
    p.tell(json!({"do": "term_text", "text": "typed here"}));
    p.until("the echo", |v| v["ev"] == "term" && v["lines"].to_string().contains("typed here"));
    p.tell(json!({"do": "term_close"}));

    // A reply, which the session gets with its return.
    let r = p.ask(json!({"do": "reply", "computer": id, "id": cat, "started": started, "text": " and replied"}));
    assert_eq!(r["ok"], true, "{r}");
    p.tell(json!({"do": "watch", "computer": id, "id": cat, "started": started}));
    p.until("cat's own copy of the line", |v| {
        v["ev"] == "tail" && v["lines"].to_string().matches("typed here and replied").count() == 2
    });
    let r = p.ask(json!({"do": "reply", "computer": id, "id": cat, "started": 1, "text": "not for you"}));
    assert_eq!(r["ok"], false, "{r}");

    // The touchpad: off until a person at the computer allows it.
    p.tell(json!({"do": "pad_open", "computer": id}));
    let off = p.until("the grant", |v| v["ev"] == "pad" && v["phase"] == "off");
    assert!(off["command"].as_str().expect("command").contains("rime remote devices grant"), "{off}");
    let r = desk.remoted(json!({"cmd": "device_grant", "device": device["id"], "input": "on"}));
    assert_eq!(r["reply"], "device_granted", "{r}");
    p.tell(json!({"do": "pad_retry"}));
    p.until("the touchpad", |v| v["ev"] == "pad" && v["phase"] == "ready");
    p.tell(json!({"do": "pad_down", "finger": 1, "x": 100, "y": 100}));
    for i in 1..=20 {
        p.tell(json!({"do": "pad_move", "finger": 1, "x": 100 + i * 5, "y": 100}));
        std::thread::sleep(Duration::from_millis(8));
    }
    p.tell(json!({"do": "pad_up", "finger": 1}));
    p.tell(json!({"do": "pad_text", "text": "hi"}));
    let actions = desk.root.join("input/actions.jsonl");
    let end = Instant::now() + WAIT;
    loop {
        let did = std::fs::read_to_string(&actions).unwrap_or_default();
        if did.contains(r#""motion""#) && did.matches(r#""text_key""#).count() >= 4 {
            break;
        }
        assert!(Instant::now() < end, "the desktop did: {did}");
        std::thread::sleep(Duration::from_millis(20));
    }

    // Revoked at the computer: cut off, and it does not keep knocking.
    let r = desk.remoted(json!({"cmd": "revoke", "device": device["id"]}));
    assert_ne!(r["reply"], "error", "{r}");
    p.until("being cut off", |v| v["ev"] == "state" && v["computers"][0]["phase"] == "refused");
}

/// The six digits, typed into the app, pair the phone's own `rime-remoted`
/// with the computer's: what earbuds, copies and files go over.
#[test]
fn six_digits_make_the_phone_one_of_the_computers() {
    let desk = Desk::start("desk");
    let Some(code) = desk.code() else { return };
    let own = Desk::start("own");
    let mut p = Phone::beside(&own.root, &own.root.join("run"));
    p.until("the first state", |v| v["ev"] == "state" && v["vault"] == "none");
    assert_eq!(p.ask(json!({"do": "create", "passcode": "correct horse"}))["ok"], true);
    let r = p.ask(json!({"do": "pair", "code": code}));
    assert_eq!(r["ok"], true, "{r}");
    let id = r["computer"].clone();
    p.tell(json!({"do": "look_here"}));
    p.until("that it is not one yet", |v| v["ev"] == "state" && v["computers"][0]["joined"] == false);

    // The computer shows a code for as long as this connection is open.
    let show = |desk: &Desk| {
        let mut s = UnixStream::connect(desk.root.join("run/rime-remoted/control.sock")).expect("connect");
        s.set_read_timeout(Some(WAIT)).expect("timeout");
        writeln!(s, "{}", json!({"cmd": "computer_show"})).expect("write");
        let mut lines = BufReader::new(s);
        let mut l = String::new();
        lines.read_line(&mut l).expect("read");
        let v: Value = serde_json::from_str(&l).expect("json");
        (v["code"].as_str().unwrap_or_else(|| panic!("{v}")).to_string(), lines)
    };
    let (right, screen) = show(&desk);
    let wrong = if right == "000000" { "111111" } else { "000000" };
    let r = p.ask(json!({"do": "join", "computer": id, "code": wrong}));
    assert!(r["ok"] == false && r["message"].as_str().expect("message").contains("used up"), "{r}");
    let r = p.ask(json!({"do": "join", "computer": id, "code": right}));
    assert_eq!(r["ok"], false, "a code worked after a wrong one was typed: {r}");
    drop(screen);

    let (right, _screen) = show(&desk);
    let r = p.ask(json!({"do": "join", "computer": id, "code": right}));
    assert_eq!(r["ok"], true, "{r}");
    p.until("that it is one", |v| v["ev"] == "state" && v["computers"][0]["joined"] == true);
    for d in [&desk, &own] {
        let r = d.remoted(json!({"cmd": "computers"}));
        assert_eq!(r["computers"].as_array().map(Vec::len), Some(1), "{r}");
    }
}

/// No other program of this user can look into the one that holds the keys.
#[test]
fn the_process_that_holds_the_keys_is_closed_to_others() {
    let root = std::env::temp_dir().join(format!("rime-computers-closed-{}", std::process::id()));
    let mut p = Phone::start(&root);
    p.until("the first state", |v| v["ev"] == "state");
    let limits = std::fs::read_to_string(format!("/proc/{}/limits", p.child.id()));
    if let Ok(l) = limits {
        let core = l.lines().find(|l| l.starts_with("Max core file size")).expect("a core limit");
        assert_eq!(core.split_whitespace().nth(4), Some("0"), "{core}");
    }
    // Such a process's files in /proc belong to root, not to its user.
    // SAFETY: geteuid cannot fail and touches no memory.
    let me = unsafe { libc::geteuid() };
    let owner = std::fs::metadata(format!("/proc/{}/mem", p.child.id())).expect("stat").uid();
    assert!(me == 0 || owner != me, "another program of this user can read its memory");
    drop(p);
    let _ = std::fs::remove_dir_all(&root);
}
