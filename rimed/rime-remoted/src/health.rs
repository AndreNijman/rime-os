//! A phone's health record, one day at a time (contract §2.17).
//!
//! The phone reads its own health store and sends a day whole, again when
//! something in it changes. A day replaces the one kept before it, so a
//! correction made on the phone is one here too and a day sent twice is kept
//! once. Days are files, readable by this account only; nothing is shown from
//! here and nothing about a reading reaches a log or an error.
//!
//! The phone is trusted with nothing: the day is parsed into the shape below
//! and written again from it, so an unknown field is dropped and the date that
//! names the file is digits and dashes.

use std::io::Write;
use std::os::unix::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

/// The control line a phone sends a day on.
pub const VERBS: [&str; 1] = ["phone_health"];

/// What `remote_hello` offers: this machine keeps the days a phone sends.
pub const FEATURES: [&str; 1] = ["phone_health"];

/// The most entries kept from any one list of a day.
const MAX_ENTRIES: usize = 2000;

/// The longest word kept: a sleep stage or a kind of exercise.
const MAX_WORD: usize = 40;

/// Times are unix milliseconds throughout.
#[derive(Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
struct Day {
    /// The phone's calendar day, `YYYY-MM-DD`.
    day: String,
    /// The day's sums and heart rate, absent where the phone has none.
    #[serde(skip_serializing_if = "Option::is_none")]
    steps: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    metres: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    kcal: Option<f64>,
    /// Lowest, average, highest.
    #[serde(skip_serializing_if = "Option::is_none")]
    heart: Option<(u32, u32, u32)>,
    /// The nights that ended on this day.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    sleep: Vec<Sleep>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    exercise: Vec<Exercise>,
    /// When, and the percentage.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    oxygen: Vec<(u64, f64)>,
    /// When, and kilograms.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    weight: Vec<(u64, f64)>,
    /// When, and the percentage.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    fat: Vec<(u64, f64)>,
}

#[derive(Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
struct Sleep {
    start: u64,
    end: u64,
    /// From, until, and `awake`, `light`, `deep`, `rem` or `asleep`.
    stages: Vec<(u64, u64, String)>,
}

#[derive(Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
struct Exercise {
    start: u64,
    end: u64,
    kind: String,
}

/// `YYYY-MM-DD` and nothing else: it becomes a file name.
pub fn is_date(s: &str) -> bool {
    s.len() == 10
        && s.bytes().enumerate().all(|(i, b)| if i == 4 || i == 7 { b == b'-' } else { b.is_ascii_digit() })
        && (1..=12).contains(&s[5..7].parse().unwrap_or(0))
        && (1..=31).contains(&s[8..10].parse().unwrap_or(0))
}

pub fn word(s: &str) -> bool {
    !s.is_empty() && s.len() <= MAX_WORD && s.bytes().all(|b| b.is_ascii_lowercase() || b == b'_')
}

impl Day {
    /// Why this day is not one to keep, or nothing.
    fn wrong(&self) -> Option<&'static str> {
        let lists = [self.oxygen.len(), self.weight.len(), self.fat.len(), self.sleep.len(), self.exercise.len()];
        let stages: usize = self.sleep.iter().map(|s| s.stages.len()).sum();
        let backwards = self.sleep.iter().any(|s| s.end < s.start || s.stages.iter().any(|x| x.1 < x.0))
            || self.exercise.iter().any(|e| e.end < e.start);
        if !is_date(&self.day) {
            Some("day must be YYYY-MM-DD")
        } else if lists.into_iter().chain([stages]).any(|n| n > MAX_ENTRIES) {
            Some("too many entries for one day")
        } else if backwards {
            Some("something ends before it starts")
        } else if self.sleep.iter().flat_map(|s| &s.stages).any(|x| !word(&x.2))
            || self.exercise.iter().any(|e| !word(&e.kind))
        {
            Some("a stage or a kind is one lower-case word")
        } else {
            None
        }
    }
}

/// Where the days are kept.
#[derive(Default)]
pub struct Store(Mutex<Option<PathBuf>>);

/// `rime/health/phone` in the account's data directory, one directory per phone.
pub fn dir_in(data_home: &Path) -> PathBuf {
    data_home.join("rime/health/phone")
}

impl Store {
    pub fn set_dir(&self, dir: PathBuf) {
        *self.0.lock().unwrap_or_else(|p| p.into_inner()) = Some(dir);
    }

    /// On storage before it returns, and never half a day under the day's name.
    fn keep(&self, device_id: &str, day: &Day) -> std::io::Result<()> {
        // Held throughout: two connections of one phone may send one day.
        let dir = self.0.lock().unwrap_or_else(|p| p.into_inner());
        let dir = dir.as_ref().ok_or_else(|| std::io::Error::other("no directory"))?;
        let dir = dir.join(crate::photos::dir_name(device_id));
        rime_agent_core::paths::ensure_private_dir(&dir)?;
        let path = dir.join(format!("{}.json", day.day));
        let body = serde_json::to_vec(day)?;
        if std::fs::read(&path).is_ok_and(|old| old == body) {
            return Ok(());
        }
        let new = dir.join("new");
        let _ = std::fs::remove_file(&new);
        let mut f = std::fs::OpenOptions::new().write(true).create_new(true).mode(0o600).open(&new)?;
        f.write_all(&body)?;
        f.sync_all()?;
        std::fs::rename(&new, &path)
    }

    /// Answer one [`VERBS`] line, or `None` when it is not one.
    pub fn control(&self, device_id: &str, line: &[u8]) -> Option<Vec<u8>> {
        let v: Value = serde_json::from_slice(line).ok()?;
        if !VERBS.contains(&v.get("cmd")?.as_str()?) {
            return None;
        }
        let wrong = match serde_json::from_value::<Day>(v) {
            Err(_) => Some("that is not a day of health readings"),
            Ok(day) => match day.wrong() {
                Some(why) => Some(why),
                None => self.keep(device_id, &day).err().map(|e| {
                    eprintln!("rime-remoted: a phone's health day was not saved: {}", e.kind());
                    "the day could not be saved"
                }),
            },
        };
        Some(match wrong {
            None => json!({"reply": "ok"}),
            Some(why) => json!({"reply": "error", "code": "bad_request", "message": why}),
        }
        .to_string()
        .into_bytes())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;

    /// The line `HealthDaysTest` in the phone app writes, byte for byte.
    const LINE: &str = r#"{"cmd":"phone_health","day":"2026-12-28","steps":8123,"metres":6010.5,"kcal":2210.0,"heart":[48,71,162],"sleep":[{"start":1798381800000,"end":1798410600000,"stages":[[1798381800000,1798385400000,"light"],[1798385400000,1798389000000,"deep"]]}],"exercise":[{"start":1798416400000,"end":1798420000000,"kind":"running"}],"oxygen":[[1798389000000,96.0]],"weight":[[1798412400000,70.4]],"fat":[[1798412400000,15.2]]}"#;

    fn store(tag: &str) -> (Store, PathBuf) {
        let root = std::env::temp_dir().join(format!("rime-health-{tag}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let s = Store::default();
        s.set_dir(root.join("phone"));
        (s, root)
    }

    fn reply(s: &Store, line: &str) -> Value {
        serde_json::from_slice(&s.control("pixel", line.as_bytes()).expect("not taken")).unwrap()
    }

    #[test]
    fn a_day_is_kept_whole_and_the_next_one_replaces_it() {
        let (s, root) = store("keep");
        assert_eq!(reply(&s, LINE)["reply"], "ok");
        let path = root.join("phone/pixel/2026-12-28.json");
        let mut sent: Value = serde_json::from_str(LINE).unwrap();
        sent.as_object_mut().unwrap().remove("cmd");
        assert_eq!(serde_json::from_slice::<Value>(&std::fs::read(&path).unwrap()).unwrap(), sent);
        assert_eq!(std::fs::metadata(&path).unwrap().permissions().mode() & 0o777, 0o600);
        assert_eq!(std::fs::metadata(path.parent().unwrap()).unwrap().permissions().mode() & 0o777, 0o700);

        // The run was deleted on the phone.
        assert_eq!(reply(&s, r#"{"cmd":"phone_health","day":"2026-12-28","steps":9000}"#)["reply"], "ok");
        assert_eq!(std::fs::read_to_string(&path).unwrap(), r#"{"day":"2026-12-28","steps":9000}"#);
        assert_eq!(std::fs::read_dir(path.parent().unwrap()).unwrap().count(), 1);
        let _ = std::fs::remove_dir_all(root);
    }

    #[test]
    fn what_is_not_a_day_is_refused_and_writes_nothing() {
        let (s, root) = store("refuse");
        let many = format!(r#"{{"cmd":"phone_health","day":"2026-12-28","oxygen":[{}[1,2]]}}"#, "[1,2],".repeat(MAX_ENTRIES));
        for line in [
            r#"{"cmd":"phone_health"}"#,
            r#"{"cmd":"phone_health","day":"../../../x"}"#,
            r#"{"cmd":"phone_health","day":"2026-13-01"}"#,
            r#"{"cmd":"phone_health","day":"2026-12-28","steps":-1}"#,
            r#"{"cmd":"phone_health","day":"2026-12-28","sleep":[{"start":2,"end":1}]}"#,
            r#"{"cmd":"phone_health","day":"2026-12-28","exercise":[{"start":1,"end":2,"kind":"A run"}]}"#,
            many.as_str(),
        ] {
            assert_eq!(reply(&s, line)["reply"], "error", "{}", &line[..line.len().min(120)]);
        }
        assert!(!root.exists());
        assert!(s.control("pixel", br#"{"cmd":"phone_report"}"#).is_none());
        assert_eq!(reply(&Store::default(), LINE)["reply"], "error", "nowhere to keep it, and it said ok");
    }
}
