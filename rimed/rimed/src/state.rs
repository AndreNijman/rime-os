//! Daemon runtime state and the logic that turns tier changes into writer
//! actions.

use std::path::{Path, PathBuf};
use std::sync::Arc;

use anyhow::{bail, Result};
use rimed_core::battery::BatteryInventory;
use rimed_core::gpu::NvidiaSmi;
use rimed_core::mode::ModeId;
use rimed_core::profile::Profile;
use rimed_core::syswriter::SysWriter;
use rimed_core::tier::Tier;
use rimed_core::{ProfileSet, Selection};
use tokio::sync::Mutex;

use crate::boost::{BoostCell, Limits};
use crate::choice::Choice;
use crate::fan::FanController;
use crate::game::{GameSession, ScxGaveUp};
use crate::ppd::Holds;
use crate::session::CallerPolicy;

/// Mutable daemon state (behind an async mutex).
#[derive(Debug, Clone)]
pub struct State {
    pub tier: Tier,
    pub auto_switch: bool,
    pub on_ac: bool,
    pub travel_mode: bool,
    pub charge_start: u8,
    pub charge_stop: u8,
}

/// Everything the interfaces and loops share. Immutable config lives inline;
/// mutable bits live behind `state`.
pub struct Ctx {
    pub set: ProfileSet,
    pub selection: Selection,
    pub fingerprint: rimed_core::Fingerprint,
    pub writer: Arc<dyn SysWriter>,
    pub dry_run: bool,
    /// The batteries this machine actually has, discovered at start-up, with
    /// their charge-threshold capability probed. Empty on a desktop.
    pub batteries: BatteryInventory,
    /// The sysfs root everything reads from (parameterised for fixtures).
    pub sys_root: PathBuf,
    /// The procfs IRQ root game mode enumerates interrupts from.
    ///
    /// Parameterised for the same reason `sys_root` is, and the hazard is the
    /// same one: this was `rimed_core::irq::PROC_IRQ`, a hardcoded `/proc/irq`,
    /// in a daemon where every other read is rooted. A test that wanted to
    /// prove what game mode reports about IRQ steering had to either read the
    /// host's real interrupts — non-deterministic, and one careless writer away
    /// from steering the developer's machine — or not exist. It did not exist,
    /// which is how `rime game status` shipped reporting a plan as a
    /// measurement.
    pub proc_irq_root: PathBuf,
    /// The procfs root the session-owner watch reads `<pid>/stat` from.
    ///
    /// Rooted for exactly the reason `proc_irq_root` is, and the stake is
    /// higher: this is the reading that makes the daemon UNDO game mode. A
    /// hardcoded `/proc` would mean the only way to test "a torn-down session
    /// releases the machine" is to tear down a real session on real hardware,
    /// which is how that defect reached katana in the first place.
    pub proc_root: PathBuf,
    /// M6: fan discovery, mode state and the restore path.
    pub fan: Arc<FanController>,
    /// M6: read-side access to `nvidia-smi`.
    pub nvidia: Arc<dyn NvidiaSmi>,
    /// M6: the active game session, if any.
    pub game: Mutex<Option<GameSession>>,
    /// The sched-ext scheduler that failed this boot, if one did, so the next
    /// session under the same profile keeps the kernel's own scheduler
    /// instead of trying again (see [`ScxGaveUp`]). In memory only: a reboot,
    /// which may bring a new kernel or a new scheduler set, is a new try.
    pub scx_gave_up: std::sync::Mutex<Option<ScxGaveUp>>,
    pub state: Mutex<State>,
    /// The mode the user chose, kept across restarts (see `hold.rs`). In
    /// memory as well as on disk, so the guards read no file per call.
    pub held: Mutex<Option<ModeId>>,
    /// The power-profiles holds (`ppd.rs`). Its lock also orders every
    /// power-profiles change. Lock order: `ppd` BEFORE `game`, `ui_boost` and
    /// `state`, never the other way round.
    pub ppd: Mutex<Holds>,
    /// Where the held mode is written (`$STATE_DIRECTORY/mode`); a fixture
    /// path in tests, so no suite can write the host's choice.
    pub mode_file: PathBuf,
    /// The UI boost (`Ui.Boost`, see `boost.rs`). Lock order: `ui_boost`
    /// BEFORE `state`, never the other way round.
    pub ui_boost: Mutex<BoostCell>,
    /// Who may call the unprivileged per-session methods (`session.rs`).
    pub callers: CallerPolicy,
    /// Held over the whole of entering and of leaving game mode, so that a
    /// session never starts while the last one is still being undone. Lock
    /// order: BEFORE `ppd`, `game` and the rest. `game_attach` does not take it.
    pub game_transition: Mutex<()>,
    /// AC went off and the battery tier is not applied yet (`main.rs`
    /// `AcSettle`), so the tier in force is still the AC one. Read and written
    /// with `state` locked: it belongs to `state.on_ac`.
    pub unplug_settling: std::sync::atomic::AtomicBool,
    /// The tier the user picked per power source (`choice.rs`), which
    /// auto-switch follows before the profile's defaults.
    pub choice: Mutex<Choice>,
    /// Where it is kept: `tier` next to `mode_file`.
    pub choice_file: PathBuf,
}

impl Ctx {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        set: ProfileSet,
        selection: Selection,
        fingerprint: rimed_core::Fingerprint,
        writer: Arc<dyn SysWriter>,
        dry_run: bool,
        initial: State,
        sys_root: impl Into<PathBuf>,
        proc_irq_root: impl Into<PathBuf>,
        proc_root: impl Into<PathBuf>,
        nvidia: Arc<dyn NvidiaSmi>,
        mode_file: impl Into<PathBuf>,
    ) -> Arc<Ctx> {
        let sys_root = sys_root.into();
        let fan_cfg = set
            .get(&selection.active)
            .map(|p| p.fan_config())
            .unwrap_or_default();
        let fan = FanController::new(sys_root.clone(), fan_cfg, writer.clone());
        let batteries = BatteryInventory::discover(&sys_root);
        let mode_file: PathBuf = mode_file.into();
        let choice_file = mode_file.with_file_name(crate::choice::TIER_FILE);
        Arc::new(Ctx {
            set,
            selection,
            fingerprint,
            writer,
            dry_run,
            batteries,
            sys_root,
            proc_irq_root: proc_irq_root.into(),
            proc_root: proc_root.into(),
            fan,
            nvidia,
            game: Mutex::new(None),
            scx_gave_up: std::sync::Mutex::new(None),
            state: Mutex::new(initial),
            held: Mutex::new(None),
            ppd: Mutex::new(Holds::default()),
            game_transition: Mutex::new(()),
            unplug_settling: std::sync::atomic::AtomicBool::new(false),
            choice: Mutex::new(crate::choice::read(&choice_file)),
            choice_file,
            mode_file,
            ui_boost: Mutex::new(BoostCell::new(Limits::default())),
            callers: CallerPolicy::default(),
        })
    }

    /// The active profile.
    ///
    /// Selection can only ever name a profile the set contains — `ProfileSet`
    /// guarantees the generic layer exists even when an on-disk override
    /// directory supplies nothing usable — but fall back rather than panic if
    /// that invariant is ever broken: a mistuned daemon beats a dead one.
    pub fn profile(&self) -> &Profile {
        self.set
            .get(&self.selection.active)
            .or_else(|| self.set.get(&self.selection.generic))
            .expect("profile set always retains a generic layer")
    }

    /// Apply a tier: update state and push the plan through the writer.
    /// Returns the previous tier.
    ///
    /// A running UI boost is cancelled first and the boost lock is held until
    /// the tier's own plan has landed, so no boost write and no boost restore
    /// can interleave with the tier's writes: the tier always writes last.
    pub async fn apply_tier(self: &Arc<Self>, tier: Tier) -> Result<Option<Tier>> {
        let mut boost = self.ui_boost.lock().await;
        boost.cancel();
        let prev = {
            let mut st = self.state.lock().await;
            let prev = st.tier;
            st.tier = tier;
            Some(prev)
        };

        // `plan_transition` is the WHOLE tier (a pure state assertion), so it
        // also puts back the EPP of a boost cancelled above.
        for action in &self.profile().plan_transition(prev, tier) {
            self.writer.apply(action)?;
        }
        drop(boost);

        Ok(prev)
    }

    /// The tier auto-switch wants for the current power source: the user's
    /// choice for that source (`choice.rs`), else the profile's default.
    pub async fn auto_target(&self) -> Tier {
        let on_ac = self.state.lock().await.on_ac;
        if let Some(t) = self.choice.lock().await.for_source(on_ac) {
            return t;
        }
        let d = &self.profile().defaults;
        if on_ac {
            d.ac
        } else {
            d.battery
        }
    }

    /// An explicit `SetTier`: when auto-switch is on, `tier` becomes the
    /// user's tier for the power source the machine is on, kept on disk.
    /// With auto-switch off a mode is pinning a tier, and nothing is recorded.
    pub async fn record_choice(&self, tier: Tier) {
        let (auto, on_ac) = {
            let st = self.state.lock().await;
            (st.auto_switch, st.on_ac)
        };
        if !auto {
            return;
        }
        let snapshot = {
            let mut c = self.choice.lock().await;
            c.set(on_ac, tier);
            *c
        };
        if let Err(e) = crate::choice::write(&self.choice_file, &snapshot) {
            eprintln!("rimed: tier choice not saved: {e:#}");
        }
    }

    /// True when at least one discovered battery accepts a charge threshold.
    pub fn charge_thresholds_supported(&self) -> bool {
        self.batteries.supports_thresholds()
    }

    /// Apply the battery charge thresholds the active profile declares (if
    /// any), recording them in state.
    ///
    /// A machine with no battery, or with batteries whose driver exposes no
    /// threshold attribute, is a **silent** skip: the profile expressed an
    /// intent the hardware cannot honour, which is not an error at start-up.
    /// An *explicit* request goes through [`Ctx::set_charge_thresholds`], which
    /// does say so.
    pub async fn apply_charge_defaults(self: &Arc<Self>) -> Result<()> {
        let Some((start, stop)) = self.profile().charge_window() else {
            return Ok(());
        };
        let plan = self.batteries.plan_thresholds(start, stop);
        if plan.is_empty() {
            return Ok(());
        }
        {
            let mut st = self.state.lock().await;
            st.charge_start = start;
            st.charge_stop = stop;
        }
        for action in &plan {
            self.writer.apply(action)?;
        }
        Ok(())
    }

    /// Set explicit charge thresholds (from the D-Bus method), on every battery
    /// that supports them. Errors — rather than silently succeeding — when the
    /// machine has no threshold control at all, so a caller that asked for
    /// something specific is told it did not happen.
    pub async fn set_charge_thresholds(self: &Arc<Self>, start: u8, stop: u8) -> Result<()> {
        let plan = self.batteries.plan_thresholds(start, stop);
        if plan.is_empty() {
            bail!(
                "this machine exposes no battery charge-threshold control ({})",
                self.batteries.summary()
            );
        }
        for action in &plan {
            self.writer.apply(action)?;
        }
        let mut st = self.state.lock().await;
        st.charge_start = start;
        st.charge_stop = stop;
        Ok(())
    }
}

/// Whether the machine is running on wall power. Read-only.
///
/// The ladder matters because the power-supply class is not uniform:
///
/// 1. Any `Mains` supply reporting `online = 1` — the normal laptop answer.
/// 2. A `Mains` supply exists and none is online -> on battery.
/// 3. No `Mains`, but a `USB` supply is online (phones, USB-PD-only tablets,
///    some ARM laptops): on wall power. The battery can't tell there: on a
///    weak port it swings between `Charging` and `Discharging` with the load.
/// 4. No supply is online but a battery is present (also any machine whose AC
///    driver did not bind): believe the battery's own `status`, which reads
///    `Discharging` off the wall.
/// 5. Nothing readable at all (a desktop, a VM, a container): assume AC. A
///    desktop must never be treated as if it were running on a battery.
pub fn read_ac_online(sys_root: &Path) -> bool {
    let dir = sys_root.join("class/power_supply");
    // `1`, or `2` for a USB supply that adjusts its voltage.
    let online = |p: &Path| {
        std::fs::read_to_string(p.join("online")).is_ok_and(|s| matches!(s.trim(), "1" | "2"))
    };
    let Ok(entries) = std::fs::read_dir(&dir) else {
        return true; // assume AC if we cannot tell (desktop-safe default)
    };
    let mut saw_mains = false;
    let mut usb_online = false;
    let mut battery_discharging: Option<bool> = None;
    for e in entries.flatten() {
        let p = e.path();
        let ty = std::fs::read_to_string(p.join("type"))
            .unwrap_or_default()
            .trim()
            .to_string();
        match ty.as_str() {
            "Mains" => {
                saw_mains = true;
                if online(&p) {
                    return true;
                }
            }
            "USB" => usb_online |= online(&p),
            "Battery" => {
                if let Ok(s) = std::fs::read_to_string(p.join("status")) {
                    let s = s.trim().to_string();
                    // Any pack that is charging means wall power is present.
                    if s == "Charging" {
                        battery_discharging = Some(false);
                    } else if s == "Discharging" && battery_discharging.is_none() {
                        battery_discharging = Some(true);
                    }
                }
            }
            _ => {}
        }
    }
    if saw_mains {
        return false; // a Mains supply exists and none of them is online
    }
    if usb_online {
        return true;
    }
    // No supply to consult: let the battery speak, else assume wall power.
    !battery_discharging.unwrap_or(false)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Each supply is (name, type, attribute, value).
    fn ac(tag: &str, supplies: &[(&str, &str, &str, &str)]) -> bool {
        let sys = std::env::temp_dir().join(format!("rimed-ac-{}-{tag}", std::process::id()));
        for (name, kind, attr, value) in supplies {
            let d = sys.join("class/power_supply").join(name);
            std::fs::create_dir_all(&d).unwrap();
            std::fs::write(d.join("type"), format!("{kind}\n")).unwrap();
            std::fs::write(d.join(attr), format!("{value}\n")).unwrap();
        }
        let on = read_ac_online(&sys);
        std::fs::remove_dir_all(&sys).ok();
        on
    }

    #[test]
    fn a_weak_usb_port_is_ac_whichever_way_the_battery_swings() {
        for status in ["Charging", "Discharging", "Full", "Not charging"] {
            for online in ["1", "2"] {
                let supplies = [
                    ("chg", "USB", "online", online),
                    ("bat", "Battery", "status", status),
                ];
                assert!(ac("weak", &supplies), "{status}, online {online}");
            }
        }
    }

    #[test]
    fn an_empty_usb_port_leaves_it_to_the_battery() {
        assert!(!ac(
            "empty",
            &[
                ("chg", "USB", "online", "0"),
                ("bat", "Battery", "status", "Discharging")
            ]
        ));
        assert!(ac(
            "other",
            &[
                ("chg", "USB", "online", "0"),
                ("bat", "Battery", "status", "Charging")
            ]
        ));
    }

    #[test]
    fn a_mains_supply_still_decides() {
        assert!(!ac(
            "mains",
            &[
                ("AC", "Mains", "online", "0"),
                ("ucsi", "USB", "online", "1")
            ]
        ));
        assert!(ac(
            "both",
            &[
                ("AC", "Mains", "online", "1"),
                ("bat", "Battery", "status", "Discharging")
            ]
        ));
    }
}
