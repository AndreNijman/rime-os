//! The bootc side of the move to Rime OS on NixOS (PLAN.md D1, D2):
//! `rime migrate`, and the refusals that hold the old system still once
//! `rime migrate start` has run.
//!
//! ## `rime migrate`
//!
//! The bridge itself is one Python program, `/usr/libexec/rime-migrate`
//! (standard library only, Fedora's own python). This CLI execs it with the
//! arguments it was given. The bridge checks the payload itself, where it
//! reads it: `manifest.json.sig` (ed25519 over the manifest's exact bytes, as
//! the NixOS side's `payload-sign.sh` writes it) against the one key in the
//! image's `/usr/share/rime-os/trust/nixos-bridge-payload.pub`, and the sha256
//! of every file the manifest names. No key file, no payload
//! (`payload-key-missing`). tests/test-rime-migrate.sh pins that trust root.
//!
//! ## The refusals
//!
//! `rime migrate start` writes `/var/lib/rime/nixos-bridge/state.json` at its
//! first step and rewrites it at every step after that. From then on, every
//! verb that drives bootc or ostree on the old side is refused by name:
//! `update` (every form, `--check` included), `rollback`, `pin`, `channel set`,
//! `boot migrate`, and the live-update verbs that apply, swap or soft-reboot
//! into a staged deployment. The ostree entries are the way back to the old
//! system if the new one does not come up; an update, a rollback or a boot-path
//! migration on top of a finished move changes that way back, and an update to
//! the old side is never what the user wanted at that point.
//!
//! The record decides, read as follows (decided 2026-11-02, written here and in
//! docs/nixos-move.md):
//!
//! | `state.json` | answer |
//! |---|---|
//! | absent | allowed: the move never started |
//! | `"failed"` set AND the last step is `"rolled back"` | allowed: start removed what it made and unmasked the old side |
//! | `"done"` set | refused: the machine has moved |
//! | anything else that parses | refused: a start began and did not finish (a crash, a power cut, or one running now; a start that fails undoes itself and records `rolled back`) |
//! | unreadable or not JSON, as root | refused: nobody knows which of the above it is |
//!
//! Unreadable as an ordinary user is not a refusal: the directory is 0700
//! root, so a non-root read always fails, and every verb gated here is also
//! root-only, so the root gate that runs next refuses it anyway.
//!
//! The gate runs in `main` before the root gate and before any D-Bus connect
//! or subprocess, which is also what lets the fixture suite
//! (tests/test-rime-migrate.sh) drive the real binary without root.
//! `RIME_BRIDGE_ROOT` relocates the one file this module READS (the record);
//! no program path comes from the environment.

use std::io::ErrorKind;
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::Value;

/// The bridge program. A constant, like every engine path in `ops`.
pub const MIGRATE_ENGINE: &str = rime_paths::RIME_MIGRATE;

/// What `rime migrate start` writes at every step (`STATE` in rime-migrate).
pub const BRIDGE_STATE: &str = "/var/lib/rime/nixos-bridge/state.json";

/// The refusal name every gated verb prints.
pub const REFUSAL: &str = "nixos-migration-started";

/// Exit code of a refusal: the bridge's own `EXIT_REFUSED`.
pub const EXIT_REFUSED: i32 = 3;

/// What `state.json` says about the move.
#[derive(Debug, PartialEq, Eq)]
pub enum Marker {
    /// No record: `start` never ran here.
    Absent,
    /// `start` failed and removed what it made.
    RolledBack { started: String },
    /// `start` ran to the end.
    Done { started: String, done: String },
    /// `start` began and did not finish.
    Unfinished { started: String, last_step: String },
    /// The record exists and could not be read or understood.
    Unreadable { why: String },
    /// The record could not be read because this process is not root.
    NotRoot,
}

fn relocated(absolute: &str) -> PathBuf {
    match std::env::var_os("RIME_BRIDGE_ROOT") {
        // `absolute` starts with '/'; without the strip `join` would read the
        // real machine (see trust::Roots::path).
        Some(root) => PathBuf::from(root).join(absolute.trim_start_matches('/')),
        None => PathBuf::from(absolute),
    }
}

fn text_of(v: &Value, key: &str) -> String {
    match v.get(key) {
        Some(Value::String(s)) => s.clone(),
        Some(Value::Null) | None => "unknown".to_string(),
        Some(other) => other.to_string(),
    }
}

/// The record's text, classified. Pure: the table in the module doc.
pub fn classify(text: &str) -> Marker {
    let v: Value = match serde_json::from_str(text) {
        Ok(v @ Value::Object(_)) => v,
        Ok(_) => {
            return Marker::Unreadable {
                why: "the record is not a JSON object".to_string(),
            }
        }
        Err(e) => {
            return Marker::Unreadable {
                why: format!("the record is not JSON ({e})"),
            }
        }
    };
    let started = text_of(&v, "started");
    let last_step = v
        .get("steps")
        .and_then(Value::as_array)
        .and_then(|s| s.last())
        .and_then(Value::as_str)
        .unwrap_or("")
        .to_string();
    if v.get("done").is_some_and(|d| !d.is_null()) {
        return Marker::Done {
            started,
            done: text_of(&v, "done"),
        };
    }
    // Both, not either: "failed" is written just before the "rolled back"
    // step, and a rollback that died in between has not restored the old side.
    if v.get("failed").is_some() && last_step == "rolled back" {
        return Marker::RolledBack { started };
    }
    Marker::Unfinished {
        started,
        last_step: if last_step.is_empty() {
            "none recorded".to_string()
        } else {
            last_step
        },
    }
}

/// The record at `path`, or what stopped it being read.
pub fn read_marker(path: &Path, is_root: bool) -> Marker {
    match std::fs::read_to_string(path) {
        Ok(text) => classify(&text),
        Err(e) if e.kind() == ErrorKind::NotFound => Marker::Absent,
        Err(e) if e.kind() == ErrorKind::PermissionDenied && !is_root => Marker::NotRoot,
        Err(e) => Marker::Unreadable {
            why: format!("{}: {e}", path.display()),
        },
    }
}

/// The refusal for `verb`, or `None` when the record allows it.
pub fn refusal(verb: &str, marker: &Marker, record: &Path) -> Option<String> {
    let what = match marker {
        Marker::Absent | Marker::RolledBack { .. } | Marker::NotRoot => return None,
        Marker::Done { started, done } => format!(
            "this machine has moved to Rime OS on NixOS: `rime migrate start` began {started}\n\
             and finished {done}. The old system takes no more updates, rollbacks or boot\n\
             changes: its ostree entries are your way back if the new system does not start,\n\
             and they stay exactly as the move left them.\n\
             Reboot and pick \"Rime (generation …)\" in the boot menu (the default). Updates\n\
             there are `sudo rime update`."
        ),
        Marker::Unfinished { started, last_step } => format!(
            "a move to Rime OS on NixOS began {started} and has not finished (last step:\n\
             {last_step}). Nothing on the old system changes until that is settled. A start\n\
             that fails at any step removes what it made and records \"rolled back\", which\n\
             allows this again; one that is still running, or that was cut off (a crash or a\n\
             power cut), leaves the record as it is. The record below is the whole state of\n\
             the move: read it (as root) before changing anything."
        ),
        Marker::Unreadable { why } => format!(
            "this machine has a record of a move to Rime OS on NixOS that cannot be read\n\
             ({why}). Until it can, the old system is treated as moved. The record\n\
             below is the whole state of the move: look at it (as root) before changing anything."
        ),
    };
    let body: String = what.lines().map(|l| format!("rime: {l}\n")).collect();
    Some(format!(
        "rime: '{verb}' REFUSED [{REFUSAL}]\n{body}rime: record: {}",
        record.display()
    ))
}

/// The gate `main` runs for every verb `bridged_verb` names.
pub fn guard(verb: &str) -> Result<(), i32> {
    let record = relocated(BRIDGE_STATE);
    let is_root = crate::ops::effective_uid() == Some(0);
    match refusal(verb, &read_marker(&record, is_root), &record) {
        None => Ok(()),
        Some(text) => {
            eprintln!("{text}");
            Err(EXIT_REFUSED)
        }
    }
}

// ── rime migrate ─────────────────────────────────────────────────────────────

/// `rime migrate …`: the bridge itself, with every argument unchanged.
///
/// No gate of its own: the bridge verifies the payload's signature where it
/// reads the payload (`verify_payload`: `manifest.json.sig` over
/// `manifest.json`, by the key in the image's `nixos-bridge-payload.pub`), so
/// a second check here could only disagree with it (decided 2026-11-02,
/// docs/nixos-move.md).
pub fn migrate(args: &[String]) -> i32 {
    let err = Command::new(MIGRATE_ENGINE).args(args).exec();
    eprintln!("rime: cannot run the bridge ({MIGRATE_ENGINE}): {err}");
    eprintln!(
        "rime: no bridge on this system: it predates `rime migrate`.\n\
         \x20      run `sudo rime update` first."
    );
    1
}

/// The automatic move (the bootc sunset): `/usr/libexec/rime-nixos-move`, which `rime update` runs before the
/// bootc update. The program owns the one gate (the image's `/usr/share/rime-os/nixos-move.json`, shipped off),
/// the download, the checks and the messages; this side only decides whether the bootc update still runs.
pub const NIXOS_MOVE_ENGINE: &str = rime_paths::RIME_NIXOS_MOVE;

/// What `rime update` does after `rime-nixos-move run`.
#[derive(Debug, PartialEq, Eq)]
pub enum AutoMove {
    /// The move was installed: the start record now says done, so every bootc verb is refused from here on and
    /// the update stops (the program said "restart").
    Installed,
    /// The program did not exit 0, but the start record it leaves says a move began and was not rolled back (an
    /// exception after `start` succeeded, a kill mid-start): the bootc update must not run on top of it, as the
    /// verb guard refuses it for the same record.
    Started,
    /// Off, refused, deferred or failed (the program said why): the bootc update goes ahead as it always did.
    BootcUpdate,
}

/// Exit 0 stops the bootc update. Any other exit, including a program that could not be run or was killed by a
/// signal, is read together with the start record AFTER the program returned: a record the verb guard would refuse
/// `update` on (done, unfinished, unreadable) stops the bootc update too, because the exit code of a program that
/// failed after `start` succeeded says nothing about what is on the disk. Only a record that is absent or rolled
/// back lets the machine update on bootc: a move that did not happen must never also cost it its update.
pub fn auto_move_outcome(code: Option<i32>, after: &Marker) -> AutoMove {
    if code == Some(0) {
        return AutoMove::Installed;
    }
    match after {
        Marker::Absent | Marker::RolledBack { .. } => AutoMove::BootcUpdate,
        // `rime update` runs as root; NotRoot cannot happen there, and an answer nobody could read is not "absent".
        Marker::NotRoot | Marker::Done { .. } | Marker::Unfinished { .. } | Marker::Unreadable { .. } => {
            AutoMove::Started
        }
    }
}

/// Set by `rime request approve` on the verb it runs (`request::approved_command`).
pub const REQUEST_ENV: &str = "RIME_REQUEST_ID";
/// Set in every managed agent session (rime-agentd).
pub const AGENT_ENV: &str = "RIME_AGENT_SESSION";

/// Why `rime update` leaves the automatic move out of this run, or `None`. The move runs only from an update a person
/// typed: never from an agent's privilege request approved with `rime request approve` (locally or from the phone),
/// and never inside an agent session. What was approved there is "update the OS image and firmware", not a move to
/// another operating system. Decided 2026-12-16 (safety review LOW). The bootc update itself still runs.
pub fn move_excluded(request: bool, agent: bool) -> Option<&'static str> {
    if request {
        Some("this update runs on an approved request (`rime request approve`)")
    } else if agent {
        Some("this update runs inside an agent session")
    } else {
        None
    }
}

/// Run `rime-nixos-move run` (root; `rime update` already checked). A system without the program (an image from
/// before it) updates as before.
pub fn automatic_move() -> AutoMove {
    if !Path::new(NIXOS_MOVE_ENGINE).exists() {
        return AutoMove::BootcUpdate;
    }
    if let Some(why) = move_excluded(
        std::env::var_os(REQUEST_ENV).is_some(),
        std::env::var_os(AGENT_ENV).is_some(),
    ) {
        eprintln!(
            "rime: the move to Rime OS on NixOS is not run here: {why}. Run `sudo rime update` yourself to move;\n\
             rime: this update keeps the current system up to date."
        );
        return AutoMove::BootcUpdate;
    }
    let code = match Command::new(NIXOS_MOVE_ENGINE).arg("run").status() {
        Ok(s) => s.code(),
        Err(e) => {
            eprintln!("rime: could not run {NIXOS_MOVE_ENGINE} ({e}); updating this system as usual");
            None
        }
    };
    let record = relocated(BRIDGE_STATE);
    let outcome = auto_move_outcome(code, &read_marker(&record, true));
    if outcome == AutoMove::Started {
        if let Some(text) = refusal("update", &read_marker(&record, true), &record) {
            eprintln!("{text}");
        }
    }
    outcome
}

/// The line `rime update --check` prints about the move: the program's `status` line, except when it says the move
/// is off (EXIT_OFF, 10): while the gate is off a bootc machine is told nothing about a move that is not happening.
pub fn status_line(code: Option<i32>, stdout: &str) -> Option<String> {
    let line = stdout.trim();
    if code == Some(10) || code.is_none() || line.is_empty() {
        return None;
    }
    Some(format!("rime: {line}"))
}

/// `rime update --check`: the program's one-line answer about the move, when the program exists.
pub fn automatic_move_status() {
    if Path::new(NIXOS_MOVE_ENGINE).exists() {
        if let Ok(out) = Command::new(NIXOS_MOVE_ENGINE).arg("status").output() {
            if let Some(line) = status_line(out.status.code(), &String::from_utf8_lossy(&out.stdout)) {
                println!("{line}");
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_an_installed_move_stops_the_bootc_update() {
        assert_eq!(auto_move_outcome(Some(0), &Marker::Absent), AutoMove::Installed);
        let rb = Marker::RolledBack { started: "S".into() };
        for code in [Some(2), Some(3), Some(4), Some(10), Some(1), Some(-1), None] {
            assert_eq!(auto_move_outcome(code, &Marker::Absent), AutoMove::BootcUpdate, "{code:?}");
            assert_eq!(auto_move_outcome(code, &rb), AutoMove::BootcUpdate, "{code:?}");
        }
    }

    #[test]
    fn a_record_left_by_a_failed_run_stops_the_bootc_update_whatever_the_exit_code() {
        // rime-nixos-move raised after `start` succeeded (exit 1), or was killed mid-start (no code): the record
        // decides, not the exit code (M1, 2026-12-16).
        let done = classify(r#"{"started":"S","done":"D","steps":["done"]}"#);
        let half = classify(r#"{"started":"S","steps":["install closure"]}"#);
        let bad = Marker::Unreadable { why: "x".into() };
        for code in [Some(1), Some(3), Some(4), Some(10), None] {
            for m in [&done, &half, &bad] {
                assert_eq!(auto_move_outcome(code, m), AutoMove::Started, "{code:?} {m:?}");
            }
        }
    }

    #[test]
    fn an_approved_request_or_an_agent_session_never_runs_the_move() {
        assert!(move_excluded(true, false).is_some());
        assert!(move_excluded(false, true).is_some());
        assert!(move_excluded(true, true).is_some());
        assert_eq!(move_excluded(false, false), None);
    }

    #[test]
    fn update_check_is_silent_while_the_move_is_off() {
        let off = "/usr/share/rime-os/nixos-move.json: the automatic move is off in this release\n";
        assert_eq!(status_line(Some(10), off), None);
        assert_eq!(status_line(None, "anything"), None);
        assert_eq!(status_line(Some(0), "  \n"), None);
        assert_eq!(
            status_line(Some(0), "the next `sudo rime update` checks this computer\n").as_deref(),
            Some("rime: the next `sudo rime update` checks this computer")
        );
        assert!(status_line(Some(3), "the move cannot run: x").is_some());
    }

    fn rec() -> PathBuf {
        PathBuf::from(BRIDGE_STATE)
    }

    #[test]
    fn absent_and_rolled_back_allow_everything() {
        assert_eq!(refusal("update", &Marker::Absent, &rec()), None);
        let rb = classify(
            r#"{"started":"2026-11-02T01:00:00+00:00","failed":"x","steps":["backup","old side","rolled back"]}"#,
        );
        assert_eq!(
            rb,
            Marker::RolledBack {
                started: "2026-11-02T01:00:00+00:00".into()
            }
        );
        assert_eq!(refusal("update", &rb, &rec()), None);
        assert_eq!(refusal("update", &Marker::NotRoot, &rec()), None);
    }

    #[test]
    fn done_refuses_by_name_and_points_at_the_new_entry() {
        let m = classify(
            r#"{"started":"S","done":"D","steps":["backup","done"],"topology":{"topology":"A"}}"#,
        );
        assert_eq!(
            m,
            Marker::Done {
                started: "S".into(),
                done: "D".into()
            }
        );
        let t = refusal("boot migrate", &m, &rec()).expect("refused");
        assert!(
            t.starts_with("rime: 'boot migrate' REFUSED [nixos-migration-started]\n"),
            "{t}"
        );
        assert!(t.contains("Rime (generation"), "{t}");
        assert!(t.contains("began S"), "{t}");
        assert!(t.ends_with(BRIDGE_STATE), "{t}");
        assert!(t.lines().all(|l| l.starts_with("rime: ")), "{t}");
    }

    #[test]
    fn failed_without_the_rolled_back_step_still_refuses() {
        // "failed" lands before the "rolled back" step: a crash in between
        // has not unmasked the old side.
        let m = classify(r#"{"started":"S","failed":"boom","steps":["backup","old side"]}"#);
        assert!(matches!(m, Marker::Unfinished { .. }), "{m:?}");
        assert!(refusal("update", &m, &rec()).is_some());
    }

    #[test]
    fn rolled_back_step_without_failed_still_refuses() {
        let m = classify(r#"{"started":"S","steps":["backup","rolled back"]}"#);
        assert!(matches!(m, Marker::Unfinished { .. }), "{m:?}");
    }

    #[test]
    fn a_start_in_progress_refuses_and_names_the_step() {
        let m = classify(r#"{"started":"S","steps":["backup","old side","install closure"]}"#);
        assert_eq!(
            m,
            Marker::Unfinished {
                started: "S".into(),
                last_step: "install closure".into()
            }
        );
        let t = refusal("update", &m, &rec()).unwrap();
        assert!(t.contains("install closure"), "{t}");
        // It names the record and promises nothing the bridge does not do: a
        // start that was cut off (a crash, a power cut) leaves this record as it is.
        assert!(t.contains("was cut off (a crash or a"), "{t}");
        assert!(t.ends_with(BRIDGE_STATE), "{t}");
        assert!(!t.contains("check --explain"), "{t}");
    }

    #[test]
    fn an_unreadable_record_fails_closed() {
        for text in ["", "{\"started\": \"S\", \"steps\": [\"bac", "[]", "null"] {
            let m = classify(text);
            assert!(matches!(m, Marker::Unreadable { .. }), "{text:?} -> {m:?}");
            assert!(refusal("rollback", &m, &rec()).is_some(), "{text:?}");
        }
    }

    #[test]
    fn read_marker_absent_vs_denied() {
        let dir = std::env::temp_dir().join(format!("rime-bridge-test.{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        assert_eq!(read_marker(&dir.join("nope.json"), true), Marker::Absent);
        let p = dir.join("state.json");
        std::fs::write(&p, r#"{"started":"S","done":"D","steps":["done"]}"#).unwrap();
        assert!(matches!(read_marker(&p, false), Marker::Done { .. }));
        // A directory where the file should be: unreadable, and so refused.
        let d = dir.join("dir.json");
        std::fs::create_dir_all(&d).unwrap();
        assert!(matches!(read_marker(&d, true), Marker::Unreadable { .. }));
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
