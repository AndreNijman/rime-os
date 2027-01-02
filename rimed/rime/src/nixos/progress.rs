//! How far `rime update` has got, for a screen: `/run/rime-live/progress.json`, schema 1 (docs/live-update.md).
//!
//! `status.json` says what an update did to this machine; this says what the update running now is doing, so Rime
//! Shell can show it without a terminal. It is a file of its own because the two end differently: a download that
//! fails leaves `status.json`, and the restart it may still ask for, as they were.
//!
//! One update runs at a time (the live engine's lock), so there is one record per process. [`begin`] starts it and a
//! thread that writes the file: at most twice a second when something moved, and every [`BEAT`] when nothing did, so
//! a reader can tell a long step from an updater that is gone. Until `begin` runs every other call does nothing:
//! `rime install`, which shares the download code, reports nothing here.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};
use std::thread::JoinHandle;
use std::time::{Duration, Instant};

use serde_json::{json, Value};

use super::{now, write_json};

pub const PROGRESS: &str = "/run/rime-live/progress.json";
const TICK: Duration = Duration::from_millis(500);
const BEAT: Duration = Duration::from_secs(5);
/// The speed is the bytes of the last this-many seconds.
const SPEED_OVER: Duration = Duration::from_secs(10);

/// The steps, in the order they run.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Step {
    Checking,
    Downloading,
    Installing,
    Activating,
    Apps,
    Firmware,
}

impl Step {
    fn slug(self) -> &'static str {
        match self {
            Step::Checking => "checking",
            Step::Downloading => "downloading",
            Step::Installing => "installing",
            Step::Activating => "activating",
            Step::Apps => "apps",
            Step::Firmware => "firmware",
        }
    }
}

struct Record {
    started: u64,
    step: Step,
    from: String,
    release: String,
    /// Bytes to download: what the plan said, plus a path fetched whole after its delta was refused.
    total: u64,
    /// Bytes received per download (a URL or a delta file). A download tried again starts over, and counts once.
    got: BTreeMap<String, u64>,
    /// Delta files `curl` is writing now: their size on disk is how far they are.
    growing: BTreeMap<PathBuf, String>,
    speed: Vec<(Instant, u64)>,
    /// The first failure, or what there was to say when nothing was installed.
    failed: Option<String>,
    note: String,
}

impl Record {
    fn new() -> Record {
        Record {
            started: now(),
            step: Step::Checking,
            from: String::new(),
            release: String::new(),
            total: 0,
            got: BTreeMap::new(),
            growing: BTreeMap::new(),
            speed: Vec::new(),
            failed: None,
            note: String::new(),
        }
    }

    fn bytes(&self) -> u64 {
        self.got.values().sum::<u64>().min(self.total)
    }

    /// Read the growing files, and note the speed.
    fn measure(&mut self, at: Instant) {
        let sizes: Vec<(String, u64)> =
            self.growing.iter().filter_map(|(p, k)| std::fs::metadata(p).ok().map(|m| (k.clone(), m.len()))).collect();
        for (k, n) in sizes {
            self.receive(&k, n);
        }
        let bytes = self.bytes();
        self.speed.push((at, bytes));
        self.speed.retain(|(t, _)| at.duration_since(*t) <= SPEED_OVER);
    }

    fn receive(&mut self, what: &str, bytes: u64) {
        let n = self.got.entry(what.to_string()).or_insert(0);
        *n = (*n).max(bytes);
    }

    /// Bytes per second over the last seconds, 0 until there is enough to say.
    fn rate(&self) -> u64 {
        let (Some((t0, b0)), Some((t1, b1))) = (self.speed.first(), self.speed.last()) else { return 0 };
        let secs = t1.duration_since(*t0).as_secs_f64();
        if secs < 1.0 {
            0
        } else {
            (b1.saturating_sub(*b0) as f64 / secs) as u64
        }
    }

    fn json(&self, state: &str) -> Value {
        json!({
            "schema": 1,
            "state": state,
            "step": self.step.slug(),
            "from": self.from,
            "release": self.release,
            "bytes": self.bytes(),
            "total": self.total,
            "rate": if self.step == Step::Downloading { self.rate() } else { 0 },
            "message": self.failed.as_ref().unwrap_or(&self.note),
            "started": self.started,
        })
    }
}

static RECORD: Mutex<Option<Record>> = Mutex::new(None);

fn record() -> MutexGuard<'static, Option<Record>> {
    RECORD.lock().unwrap_or_else(|e| e.into_inner())
}

fn with(f: impl FnOnce(&mut Record)) {
    if let Some(r) = record().as_mut() {
        f(r);
    }
}

/// `v` with the time it was written: the heartbeat.
fn put(path: &Path, v: &Value) {
    let mut v = v.clone();
    v["updated"] = json!(now());
    // A screen that cannot be told is no reason to stop an update.
    let _ = write_json(path, &v, 0o644);
}

/// The running report. [`Report::end`] writes how it ended; dropped without it (a panic), the report says it failed.
pub struct Report {
    path: PathBuf,
    stop: Arc<AtomicBool>,
    writer: Option<JoinHandle<()>>,
    ended: bool,
}

/// Start reporting. Called once the update holds the lock, so a second `rime update` never touches the first's file.
pub fn begin() -> Report {
    begin_at(Path::new(PROGRESS))
}

fn begin_at(path: &Path) -> Report {
    *record() = Some(Record::new());
    let stop = Arc::new(AtomicBool::new(false));
    let (p, s) = (path.to_path_buf(), stop.clone());
    with(|r| put(path, &r.json("running")));
    let writer = std::thread::Builder::new()
        .name("rime-progress".into())
        .spawn(move || {
            let (mut last, mut at) = (Value::Null, Instant::now());
            while !s.load(Ordering::SeqCst) {
                let mut v = Value::Null;
                with(|r| {
                    r.measure(Instant::now());
                    v = r.json("running");
                });
                if v != last || at.elapsed() >= BEAT {
                    put(&p, &v);
                    (last, at) = (v, Instant::now());
                }
                std::thread::park_timeout(TICK);
            }
        })
        .ok();
    Report { path: path.to_path_buf(), stop, writer, ended: false }
}

impl Report {
    /// The update is over. `code`: what `rime update` exits with.
    pub fn end(mut self, code: i32) {
        self.finish(code);
    }

    fn finish(&mut self, code: i32) {
        self.ended = true;
        self.stop.store(true, Ordering::SeqCst);
        if let Some(w) = self.writer.take() {
            w.thread().unpark();
            let _ = w.join();
        }
        if let Some(r) = record().take() {
            let mut v = r.json(if r.failed.is_some() { "failed" } else { "done" });
            // The system is as it should be; some apps or device firmware are not.
            v["partial"] = json!(code != 0 && r.failed.is_none());
            put(&self.path, &v);
        }
    }
}

impl Drop for Report {
    fn drop(&mut self) {
        if !self.ended {
            fail("rime: the update stopped before it finished");
            self.finish(1);
        }
    }
}

pub fn step(s: Step) {
    with(|r| r.step = s);
}

/// The plan: from which release to which, and the bytes to download.
pub fn plan(from: &str, release: &str, total: u64) {
    with(|r| {
        r.from = from.to_string();
        r.release = release.to_string();
        r.total = total;
    });
}

/// More to download than the plan said.
pub fn more(bytes: u64) {
    with(|r| r.total += bytes);
}

/// `bytes` of the download `what` are here.
pub fn received(what: &str, bytes: u64) {
    with(|r| r.receive(what, bytes));
}

/// `file` is being downloaded as `what`; false: it is finished with.
pub fn growing(file: &Path, what: &str, on: bool) {
    with(|r| {
        if on {
            r.growing.insert(file.to_path_buf(), what.to_string());
        } else {
            r.growing.remove(file);
        }
    });
}

/// Every byte of the plan is here (or was never needed).
pub fn downloaded() {
    with(|r| {
        r.got.clear();
        r.growing.clear();
        r.got.insert(String::new(), r.total);
    });
}

/// The program's own words, as a screen shows them: no `rime: ` in front, a capital first.
fn sentence(m: &str) -> String {
    let m = m.trim();
    let m = m.strip_prefix("rime: ").unwrap_or(m);
    let mut c = m.chars();
    c.next().map(|f| f.to_uppercase().chain(c).collect()).unwrap_or_default()
}

/// Why nothing was installed, though nothing went wrong.
pub fn note(m: &str) {
    with(|r| r.note = sentence(m));
}

/// The operating system was not updated. The first reason stays.
pub fn fail(m: &str) {
    with(|r| {
        r.failed.get_or_insert_with(|| sentence(m));
    });
}

// ── `nix copy`'s own account ─────────────────────────────────────────────────

/// One line of `nix --log-format internal-json`.
#[derive(Debug, PartialEq, Eq)]
pub enum Said {
    /// What Nix would have printed without the option.
    Text(String),
    /// `bytes` of `url` have arrived.
    Bytes { url: String, bytes: u64 },
    Nothing,
}

/// Nix's activity numbers (src/libutil/include/nix/util/logging.hh): a file transfer, and a progress result.
const FILE_TRANSFER: u64 = 101;
const PROGRESS_RESULT: u64 = 105;
/// lvlInfo: what `nix` prints when nobody asked for more or less.
const INFO: u64 = 3;

/// Reads the lines in order, remembering which activity downloads which NAR.
#[derive(Default)]
pub struct NixLog {
    nars: BTreeMap<u64, String>,
}

impl NixLog {
    pub fn line(&mut self, line: &str) -> Said {
        let Some(v) = line.strip_prefix("@nix ").and_then(|j| serde_json::from_str::<Value>(j).ok()) else {
            return Said::Text(line.to_string());
        };
        let id = v["id"].as_u64().unwrap_or(0);
        let level = v["level"].as_u64().unwrap_or(0);
        match v["action"].as_str().unwrap_or("") {
            "msg" if level <= INFO => Said::Text(plain(v["msg"].as_str().unwrap_or(""))),
            "start" => {
                if v["type"].as_u64() == Some(FILE_TRANSFER) {
                    if let Some(url) = v["fields"][0].as_str().filter(|u| is_nar(u)) {
                        self.nars.insert(id, url.to_string());
                    }
                }
                match v["text"].as_str() {
                    Some(t) if level <= INFO && !t.is_empty() => Said::Text(format!("{}...", plain(t))),
                    _ => Said::Nothing,
                }
            }
            "stop" => {
                self.nars.remove(&id);
                Said::Nothing
            }
            "result" if v["type"].as_u64() == Some(PROGRESS_RESULT) => match (self.nars.get(&id), v["fields"][0].as_u64()) {
                (Some(url), Some(bytes)) => Said::Bytes { url: url.clone(), bytes },
                _ => Said::Nothing,
            },
            _ => Said::Nothing,
        }
    }
}

/// A NAR, and not the narinfo that describes one.
fn is_nar(url: &str) -> bool {
    let name = url.rsplit('/').next().unwrap_or("");
    name.contains(".nar") && !name.contains(".narinfo")
}

/// Without the colours Nix puts in its messages: as it prints them when stderr is no terminal, which is what
/// store.rs reads.
fn plain(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    let mut c = s.chars();
    while let Some(ch) = c.next() {
        if ch != '\u{1b}' {
            out.push(ch);
        } else if c.next() == Some('[') {
            for x in c.by_ref() {
                if ('@'..='~').contains(&x) {
                    break;
                }
            }
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The record is the process's own, so the tests that start one take turns.
    static TURN: Mutex<()> = Mutex::new(());

    fn file(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("rime-progress-{}-{name}", std::process::id()));
        let _ = std::fs::remove_dir_all(&d);
        std::fs::create_dir_all(&d).unwrap();
        d.join("progress.json")
    }

    fn read(p: &Path) -> Value {
        serde_json::from_str(&std::fs::read_to_string(p).unwrap()).unwrap()
    }

    fn wait(p: &Path, what: impl Fn(&Value) -> bool) -> Value {
        for _ in 0..100 {
            let v = read(p);
            if what(&v) {
                return v;
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        panic!("never written: {}", read(p));
    }

    #[test]
    fn a_download_is_followed_to_its_end() {
        let _t = TURN.lock().unwrap_or_else(|e| e.into_inner());
        let p = file("followed");
        let r = begin_at(&p);
        let v = read(&p);
        assert_eq!((v["schema"].as_u64(), v["state"].as_str(), v["step"].as_str()), (Some(1), Some("running"), Some("checking")));
        plan("2027.01.01", "2027.01.02", 1000);
        step(Step::Downloading);
        received("https://c/a.nar.xz", 300);
        // Tried again: it starts over, and is not counted twice.
        received("https://c/a.nar.xz", 10);
        let delta = p.with_file_name("delta");
        std::fs::write(&delta, vec![0u8; 200]).unwrap();
        growing(&delta, "x/y.delta", true);
        let v = wait(&p, |v| v["bytes"] == 500);
        assert_eq!((v["total"].as_u64(), v["step"].as_str()), (Some(1000), Some("downloading")));
        assert_eq!((v["from"].as_str(), v["release"].as_str()), (Some("2027.01.01"), Some("2027.01.02")));
        assert!(v["updated"].as_u64().unwrap() >= v["started"].as_u64().unwrap());
        // The file is removed once the delta is used; what it brought stays counted.
        growing(&delta, "x/y.delta", false);
        std::fs::remove_file(&delta).unwrap();
        received("https://c/b.nar.xz", 9000);
        wait(&p, |v| v["bytes"] == 1000);
        more(500);
        downloaded();
        step(Step::Installing);
        wait(&p, |v| v["bytes"] == 1500 && v["step"] == "installing" && v["rate"] == 0);
        r.end(0);
        let v = read(&p);
        assert_eq!((v["state"].as_str(), v["message"].as_str()), (Some("done"), Some("")));
        assert!(record().is_none());
        let _ = std::fs::remove_dir_all(p.parent().unwrap());
    }

    #[test]
    fn how_it_ended_is_said_in_words() {
        let _t = TURN.lock().unwrap_or_else(|e| e.into_inner());
        let p = file("ended");
        let r = begin_at(&p);
        fail("rime: the disk filled up during the download.");
        fail("a later reason");
        r.end(1);
        let v = read(&p);
        assert_eq!((v["state"].as_str(), v["message"].as_str()), (Some("failed"), Some("The disk filled up during the download.")));
        let r = begin_at(&p);
        note("rime: the OS is up to date (2027.01.02)");
        r.end(0);
        let v = read(&p);
        assert_eq!((v["state"].as_str(), v["message"].as_str()), (Some("done"), Some("The OS is up to date (2027.01.02)")));
        assert_eq!(v["partial"], false);
        // The system went in; an app did not.
        begin_at(&p).end(1);
        let v = read(&p);
        assert_eq!((v["state"].as_str(), v["partial"].as_bool()), (Some("done"), Some(true)));
        // A panic.
        drop(begin_at(&p));
        assert_eq!(read(&p)["state"], "failed");
        // Nobody is reporting: nothing is written, nothing panics.
        step(Step::Apps);
        received("x", 1);
        assert_eq!(read(&p)["state"], "failed");
        let _ = std::fs::remove_dir_all(p.parent().unwrap());
    }

    #[test]
    fn the_speed_is_the_last_seconds() {
        let mut r = Record::new();
        r.total = 1_000_000;
        let t = Instant::now();
        assert_eq!(r.rate(), 0);
        for s in 0..=30u64 {
            // 100 B/s for 20 s, then 1000 B/s.
            r.receive("a", if s <= 20 { s * 100 } else { 2000 + (s - 20) * 1000 });
            r.measure(t + Duration::from_secs(s));
        }
        assert_eq!(r.rate(), 1000);
    }

    #[test]
    fn nix_says_what_it_would_have_printed_and_how_many_bytes_came() {
        // Nix 2.35.4's own lines, from `nix copy --log-format internal-json` against a local cache.
        let mut l = NixLog::default();
        let nar = "http://127.0.0.1:8765/nar/1dikbm0p80imkqq7pn8ppp5mwypj81b6i0yy6z60m8hd592bvdwy.nar.xz";
        assert_eq!(l.line(r#"@nix {"action":"start","fields":["http://127.0.0.1:8765/kys.narinfo"],"id":1,"level":4,"parent":0,"text":"downloading 'http://127.0.0.1:8765/kys.narinfo'","type":101}"#), Said::Nothing);
        assert_eq!(l.line(r#"@nix {"action":"result","fields":[0,434,0,0],"id":1,"type":105}"#), Said::Nothing, "a narinfo is not in the plan's bytes");
        assert_eq!(l.line(&format!(r#"@nix {{"action":"start","fields":["{nar}"],"id":2,"level":4,"parent":0,"text":"downloading '{nar}'","type":101}}"#)), Said::Nothing);
        assert_eq!(l.line(r#"@nix {"action":"result","fields":[8912896,9332000,0,0],"id":2,"type":105}"#), Said::Bytes { url: nar.into(), bytes: 8912896 });
        assert_eq!(l.line(r#"@nix {"action":"stop","id":2}"#), Said::Nothing);
        assert_eq!(l.line(r#"@nix {"action":"result","fields":[5,9,0,0],"id":2,"type":105}"#), Said::Nothing, "a finished activity");
        assert_eq!(
            l.line(r#"@nix {"action":"start","fields":["/nix/store/a","http://c","local"],"id":3,"level":3,"parent":0,"text":"copying path '/nix/store/a' from 'http://c'","type":100}"#),
            Said::Text("copying path '/nix/store/a' from 'http://c'...".into())
        );
        assert_eq!(
            l.line("@nix {\"action\":\"msg\",\"level\":0,\"msg\":\"\\u001b[31;1merror:\\u001b[0m path '\\u001b[35;1m/nix/store/a-x\\u001b[0m' is required\"}"),
            Said::Text("error: path '/nix/store/a-x' is required".into()),
            "store.rs reads lines that start with `error:`"
        );
        assert_eq!(l.line(r#"@nix {"action":"msg","level":5,"msg":"chatter"}"#), Said::Nothing);
        assert_eq!(l.line("not a log line"), Said::Text("not a log line".into()));
        assert_eq!(l.line("@nix {broken"), Said::Text("@nix {broken".into()));
    }
}
