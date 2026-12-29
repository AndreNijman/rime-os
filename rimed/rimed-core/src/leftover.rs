//! What rimed holds on the machine right now, written to `/run/rimed` before it is held, so that a process other than
//! the one that took it can give it back.
//!
//! rimed's memory dies with it. A SIGKILL or a crash used to leave thermald stopped, the CPU's power limits raised and
//! a game's clock locks, interrupt affinities and cpuset in place, with nothing knowing what they had been. Now the record outlives the process: `rimed --release`
//! (rimed.service's `ExecStopPost=`, which systemd runs however rimed ended) and the next start both read it and
//! put everything back. A reboot clears `/run` and the hardware state together.
//!
//! The rules every user of this module follows:
//! * write the record BEFORE changing the machine, so there is no moment when something is held and unrecorded;
//! * remove it AFTER everything is back, so an interrupted release is done again. Releasing twice writes the same
//!   values twice.

use std::path::{Path, PathBuf};

use serde::de::DeserializeOwned;
use serde::{Deserialize, Serialize};

/// rimed's directory under `/run` (`RuntimeDirectory=rimed`).
pub const RUN_SUBDIR: &str = "rimed";
/// [`HeldCpuLimits`], in [`RUN_SUBDIR`].
pub const CPU_LIMITS_FILE: &str = "cpu-limits.json";
/// Exists while thermald is paused. thermald.service carries `ConditionPathExists=!/run/rimed/cpu-limits-held`
/// (NixOS: nix/modules/desktop.nix; bootc: files/system/units/20-rime-cpu-limits.conf), so nothing starts it meanwhile.
pub const CPU_LIMITS_MARKER: &str = "cpu-limits-held";

/// Game mode's exit plan (`Vec<Action>`), in [`RUN_SUBDIR`], while a session is on.
pub const GAME_FILE: &str = "game.json";

/// The CPU package power limits rimed changed, and whether it stopped thermald to do it.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct HeldCpuLimits {
    /// thermald was running or due to run, and is owed a start.
    pub thermald_paused: bool,
    /// It was enabled then. Otherwise somebody had started it by hand.
    #[serde(default)]
    pub thermald_enabled: bool,
    /// (attribute, value before rimed's first write), in the order first written.
    pub before: Vec<(PathBuf, String)>,
}

impl HeldCpuLimits {
    pub fn is_empty(&self) -> bool {
        !self.thermald_paused && self.before.is_empty()
    }
}

/// Read a record. `None` when there is none, or (logged) when it cannot be understood.
pub fn read<T: DeserializeOwned>(path: &Path) -> Option<T> {
    let text = match std::fs::read_to_string(path) {
        Ok(t) => t,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return None,
        Err(e) => {
            eprintln!("rimed: cannot read {}: {e}", path.display());
            return None;
        }
    };
    match serde_json::from_str(&text) {
        Ok(v) => Some(v),
        Err(e) => {
            eprintln!("rimed: {} is damaged ({e}); ignoring it", path.display());
            None
        }
    }
}

/// Write a record (temporary file + rename: the old one or the new one, never half of either). Not synced: `/run`
/// does not survive the power cut a sync guards against.
pub fn write<T: Serialize + ?Sized>(path: &Path, value: &T) -> std::io::Result<()> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    let tmp = path.with_extension("tmp");
    std::fs::write(&tmp, serde_json::to_vec(value)?)?;
    std::fs::rename(&tmp, path)
}

/// Remove a record; one that is not there is already removed.
pub fn remove(path: &Path) {
    match std::fs::remove_file(path) {
        Err(e) if e.kind() != std::io::ErrorKind::NotFound => {
            eprintln!("rimed: cannot remove {}: {e}", path.display());
        }
        _ => {}
    }
}
