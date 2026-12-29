//! What a watch measured, on the person's other computers (contract §2.18).
//!
//! A watch is joined to one machine, usually a phone running Rime, and `rime-watch` there writes its readings to
//! `rime/health/<UTC day>.jsonl`, a line each. When a person there turns this on for a paired computer, that computer
//! gets the same lines, under `rime/health/peer/<computer id>/`, whenever the two next speak.
//!
//! * Off until turned on, for one computer at a time, on the machine that has the readings.
//! * Its own watch's readings only: nothing that came from another computer or from an Android phone is passed on,
//!   so a reading travels one hop and cannot come back.
//! * The files only grow, so the receiver says how much of a day it has and gets the rest. Every line is checked, and
//!   nothing about a reading reaches a log or an error.

use std::collections::BTreeMap;
use std::io::{BufRead, Read, Seek, SeekFrom, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use rime_remote_core::device::Device;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

use crate::state::State;

/// The control line, and the feature it is listed as.
pub const PEER_VERB: &str = "peer_health";

/// How far back a computer that has nothing yet is brought up to date.
const DAYS: usize = 30;

/// What one line carries of a file: it and its quoting fit a frame.
const CHUNK: usize = 24 * 1024;

/// The most kept of one day. A watch measuring all day long writes about a megabyte.
const MAX_DAY: u64 = 16 * 1024 * 1024;

/// How often one computer's asking after this one makes it dial back. Two computers that each have something the other
/// will not take would otherwise call each other for ever.
const CALL_BACK: Duration = Duration::from_secs(30);

const DAY_MS: u64 = 86_400_000;

/// One line of a day, as rime-watch writes it.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reading {
    kind: String,
    start: u64,
    end: u64,
    value: f64,
}

/// The watch itself, as it was when last heard of.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
struct Watch {
    name: String,
    #[serde(default)]
    battery: Option<u8>,
    #[serde(default)]
    charging: bool,
}

#[derive(Default)]
pub struct Shared {
    /// `rime/health` in the account's data directory.
    root: Mutex<Option<PathBuf>>,
    /// How much of each day a computer is known to have, since this process started.
    sent: Mutex<BTreeMap<(String, String), u64>>,
    /// When each computer was last called back.
    called: Mutex<BTreeMap<String, Instant>>,
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|p| p.into_inner())
}

fn err(kind: &str, message: &str) -> Vec<u8> {
    json!({"reply": "error", "kind": kind, "message": message}).to_string().into_bytes()
}

fn is_reading(line: &str) -> bool {
    serde_json::from_str::<Reading>(line).is_ok_and(|r| {
        r.end >= r.start && r.value.is_finite() && crate::health::word(&r.kind)
    })
}

/// Days counted from 1970, or nothing for what is not a date.
fn day_number(day: &str) -> Option<u64> {
    if !crate::health::is_date(day) {
        return None;
    }
    let (y, m, d): (u64, u64, u64) = (day[..4].parse().ok()?, day[5..7].parse().ok()?, day[8..].parse().ok()?);
    // Howard Hinnant's days_from_civil, for years this can meet.
    let y = if m <= 2 { y.checked_sub(1)? } else { y };
    let (era, yoe) = (y / 400, y % 400);
    let doy = (153 * (if m > 2 { m - 3 } else { m + 9 }) + 2) / 5 + d - 1;
    (era * 146_097 + yoe * 365 + yoe / 4 - yoe / 100 + doy).checked_sub(719_468)
}

impl Shared {
    pub fn set_root(&self, root: PathBuf) {
        *lock(&self.root) = Some(root);
    }

    pub fn forget(&self, id: &str) {
        lock(&self.sent).retain(|(c, _), _| c != id);
        lock(&self.called).remove(id);
    }

    /// The last [`DAYS`] days this machine's own watch wrote, and how long each is.
    fn days(&self) -> Vec<(String, u64)> {
        let Some(root) = lock(&self.root).clone() else { return Vec::new() };
        let Ok(entries) = std::fs::read_dir(root) else { return Vec::new() };
        let mut out: Vec<(String, u64)> = entries
            .flatten()
            .filter_map(|e| {
                let name = e.file_name().into_string().ok()?;
                let day = name.strip_suffix(".jsonl").filter(|d| crate::health::is_date(d))?;
                Some((day.to_string(), e.metadata().ok().filter(|m| m.is_file())?.len()))
            })
            .collect();
        out.sort();
        out.split_off(out.len().saturating_sub(DAYS))
    }

    /// Whether computer `id` lacks something this machine has.
    fn behind(&self, id: &str) -> bool {
        let sent = lock(&self.sent);
        self.days().into_iter().any(|(day, len)| sent.get(&(id.to_string(), day)) != Some(&len))
    }

    /// Whole lines of `day` from byte `from`, at most [`CHUNK`]; empty at the end of what is written so far.
    fn part(&self, day: &str, from: u64) -> std::io::Result<String> {
        let root = lock(&self.root).clone().ok_or_else(|| std::io::Error::other("no directory"))?;
        let mut f = std::fs::File::open(root.join(format!("{day}.jsonl")))?;
        f.seek(SeekFrom::Start(from))?;
        let mut out = String::new();
        let mut lines = std::io::BufReader::new(f.take(CHUNK as u64));
        let mut line = String::new();
        while lines.read_line(&mut line)? > 0 && line.ends_with('\n') {
            out.push_str(&line);
            line.clear();
        }
        Ok(out)
    }

    /// Append `lines` to what `computer` has sent of `day`, or start it again from nothing. The new length.
    fn keep(&self, dir: &Path, day: &str, from: u64, lines: &str) -> std::io::Result<u64> {
        rime_agent_core::paths::ensure_private_dir(dir)?;
        let mut f = std::fs::OpenOptions::new()
            .create(true)
            .append(true)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW)
            .open(dir.join(format!("{day}.jsonl")))?;
        if from == 0 {
            f.set_len(0)?;
        }
        f.write_all(lines.as_bytes())?;
        f.sync_data()?;
        Ok(f.metadata()?.len())
    }
}

/// The watch joined to this machine, if there is one and it is here. rime-watch greets with its status.
fn joined() -> Option<Watch> {
    let path = PathBuf::from(std::env::var_os("XDG_RUNTIME_DIR")?).join("rime-watch.sock");
    let s = std::os::unix::net::UnixStream::connect(path).ok()?;
    s.set_read_timeout(Some(Duration::from_secs(1))).ok()?;
    let mut line = String::new();
    std::io::BufReader::new(s.take(64 * 1024)).read_line(&mut line).ok()?;
    let v: Value = serde_json::from_str(&line).ok()?;
    (v["connected"] == true).then(|| serde_json::from_value(v).ok())?
}

/// Bring computer `c` up to date over an open link, as the side that dialled. The person's switch is read again here.
pub fn share(state: &State, link: &mut dyn FnMut(&[u8]) -> Result<Value, String>, c: &Device) -> Result<(), String> {
    let on = |state: &State| state.devices().is_ok_and(|s| s.computers.get(&c.id).is_some_and(|c| c.gives_health()));
    if !on(state) {
        return Ok(());
    }
    let have = |v: Value| match v["have"].as_u64() {
        Some(n) if v["reply"] == PEER_VERB => Ok(n),
        _ => Err(format!("'{}' did not take the watch's readings", crate::dialer::printable(&c.name))),
    };
    if let Some(w) = joined() {
        link(json!({"cmd": PEER_VERB, "watch": w}).to_string().as_bytes())?;
    }
    for (day, len) in state.watch.days() {
        let key = (c.id.clone(), day.clone());
        if lock(&state.watch.sent).get(&key) == Some(&len) {
            continue;
        }
        let mut at = have(link(json!({"cmd": PEER_VERB, "day": day}).to_string().as_bytes())?)?;
        if at > len {
            at = 0; // This machine started the day again: its files were taken away.
        }
        while at < len {
            let part = state.watch.part(&day, at).map_err(|e| format!("a day of readings was not read: {}", e.kind()))?;
            if part.is_empty() {
                break;
            }
            if !on(state) {
                return Ok(());
            }
            let now = have(link(json!({"cmd": PEER_VERB, "day": day, "from": at, "lines": part}).to_string().as_bytes())?)?;
            if now != at + part.len() as u64 {
                return Err(format!("'{}' has another length of a day than was sent", crate::dialer::printable(&c.name)));
            }
            at = now;
        }
        lock(&state.watch.sent).insert(key, len);
    }
    Ok(())
}

/// Computer `id` was just here. If it lacks readings it was given, dial it now rather than at the next turn: this is how
/// opening the Health app on a laptop brings it up to date.
pub fn heard_from(state: &State, id: &str) {
    let gives = state.devices().is_ok_and(|s| s.computers.get(id).is_some_and(|c| c.gives_health()));
    if !gives || !state.watch.behind(id) {
        return;
    }
    let mut called = lock(&state.watch.called);
    if !called.get(id).is_some_and(|t| t.elapsed() < CALL_BACK) {
        called.insert(id.to_string(), Instant::now());
        drop(called);
        state.refresh.tell_now(id);
    }
}

/// `peer_health` from computer `sender`: how much there is of a day, more of it, or how the watch is.
pub fn answer(state: &State, sender: &str, line: &[u8]) -> Vec<u8> {
    if !state.devices().is_ok_and(|s| s.computers.get(sender).is_some_and(|c| c.is_active() && c.trusted())) {
        return err("not_shared", "this computer takes no readings from that one");
    }
    let Some(root) = lock(&state.watch.root).clone() else { return err("unavailable", "there is nowhere to keep them") };
    let dir = root.join("peer").join(crate::photos::dir_name(sender));
    let v: Value = serde_json::from_slice(line).unwrap_or(Value::Null);
    let now = rime_remote_core::now_ms();

    if let Ok(w) = serde_json::from_value::<Watch>(v["watch"].clone()) {
        let named = rime_remote_core::device::check_name(&w.name).is_ok();
        if !named || w.battery.is_some_and(|b| b > 100) {
            return err("bad_request", "that is not a watch");
        }
        let body = json!({"name": w.name, "battery": w.battery, "charging": w.charging, "at": now}).to_string();
        let saved = rime_agent_core::paths::ensure_private_dir(&dir).and_then(|()| {
            let new = dir.join("watch.new");
            let _ = std::fs::remove_file(&new);
            let mut f = std::fs::OpenOptions::new().write(true).create_new(true).mode(0o600).open(&new)?;
            f.write_all(body.as_bytes())?;
            std::fs::rename(new, dir.join("watch.json"))
        });
        return match saved {
            Ok(()) => json!({"reply": PEER_VERB}).to_string().into_bytes(),
            Err(e) => unsaved(&e),
        };
    }

    let day = v["day"].as_str().unwrap_or_default();
    let today = now / DAY_MS;
    if !day_number(day).is_some_and(|d| d + DAYS as u64 + 10 >= today && d <= today + 1) {
        return err("bad_request", "day must be a recent YYYY-MM-DD");
    }
    let have = std::fs::symlink_metadata(dir.join(format!("{day}.jsonl"))).ok().filter(|m| m.is_file()).map_or(0, |m| m.len());
    let said = |n: u64| json!({"reply": PEER_VERB, "have": n}).to_string().into_bytes();
    let (Some(from), Some(lines)) = (v["from"].as_u64(), v["lines"].as_str()) else { return said(have) };
    if from != 0 && from != have {
        return said(have);
    }
    if !lines.ends_with('\n') || !lines.lines().all(is_reading) {
        return err("bad_request", "those are not readings");
    }
    if from + lines.len() as u64 > MAX_DAY {
        return err("too_large", "that is too much for one day");
    }
    state.watch.keep(&dir, day, from, lines).map_or_else(|e| unsaved(&e), said)
}

fn unsaved(e: &std::io::Error) -> Vec<u8> {
    eprintln!("rime-remoted: readings from another computer were not saved: {}", e.kind());
    err("unavailable", "they could not be saved")
}
