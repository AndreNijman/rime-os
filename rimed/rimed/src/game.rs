//! Game-mode orchestration on top of [`Ctx`]: enter/exit, prior-state capture,
//! and the D-Bus status payload.
//!
//! Symmetry rules, in order of importance:
//!
//! * Prior state is captured **only on the 0 -> 1 transition**. A second
//!   `SetActive(true)` attaches PIDs and nothing else, so it can never
//!   overwrite the values exit has to restore.
//! * Auto-switch is *disabled* for the duration of a session. Otherwise an
//!   AC/battery transition mid-game would re-apply the profile default, clobber
//!   the game tier, and leave the recorded "prior tier" pointing at a tier that
//!   is no longer meaningful.
//! * The exit plan is computed at enter time from values read before anything
//!   was written (see [`rimed_core::game::plan`]).
//!
//! ── Where "what actually landed" lives ──────────────────────────────────────
//!
//! In [`GameSession`], in memory, and nowhere else. This is generated state —
//! a measurement of one session, not anything a user typed — so §10's rule
//! about keeping generated state out of user-owned files is satisfied without
//! a file at all: the fact is scoped to a session, the session dies with the
//! daemon, and a file would add ownership, labelling and staleness questions
//! to answer a question nobody can ask once the session is over.
//!
//! `rime game status` reads it over the `org.rimeos.Rimed1.GameMode` `Status`
//! property, which is a plain property read: no polkit action, no root, no
//! recomputation of a plan. That is what keeps status read-only while still
//! reporting a fact only the privileged applier could have observed.

use std::collections::HashMap;
use std::path::Path;
use std::sync::atomic::Ordering;
use std::sync::Arc;

use anyhow::{bail, Result};
use rimed_core::fan::FanMode;
use rimed_core::game::{
    self, owner_for_pid, owner_state, GameInputs, OwnerState, PidPlacement, SessionOwner,
    CGROUP_ROOT,
};
use rimed_core::irq;
use rimed_core::kernelbtf::{scx_btf_support, ScxBtf};
use rimed_core::syswriter::{scx_reason_names, scx_refusal_is_settle_timeout, Outcome, ScxState};
use rimed_core::tier::{Action, Tier};
use rimed_core::topology::CoreTopology;
use zvariant::{OwnedValue, Value};

use crate::state::Ctx;

/// What applying the enter plan's [`Action::IrqAffinity`] writes actually did.
///
/// Kept separate from the plan's own count because they are different facts and
/// conflating them is the bug this type exists to close: `rime game status`
/// used to report `plan.irqs_attempted` under the name `irqs_steered`, so a
/// machine whose kernel refused every affinity write was told "N IRQs steered".
///
/// `IrqAffinity` is the one action that is exactly one write (see
/// [`rimed_core::syswriter::Outcome`]), which is what makes counting these a
/// measurement rather than an estimate.
#[derive(Debug, Clone, Default)]
pub struct IrqReport {
    /// Affinity writes the plan contained.
    pub attempted: usize,
    /// Affinity writes the kernel accepted.
    pub landed: usize,
    /// The first refusal's reason, so status can say *why* rather than only
    /// that a number is lower than expected. Refusals are overwhelmingly the
    /// same reason repeated (a kernel-managed interrupt returns -EIO), so one
    /// example beats a list as long as the count is next to it.
    pub first_refusal: Option<String>,
}

impl IrqReport {
    pub fn refused(&self) -> usize {
        self.attempted.saturating_sub(self.landed)
    }
}

/// What actually happened to the sched-ext scheduler the profile asked for.
///
/// The IRQ report above closed this defect for affinity writes; sched-ext had
/// the same one and kept it for three shipped images. `rime game status`'s
/// `notes` said "sched-ext: scx_lavd for the session" — which was a sentence
/// copied out of the PLAN — while the journal line directly above it recorded
/// `scxctl` refusing the call. Nobody could have noticed, because the only
/// surface that reported it reported the intention.
///
/// So three fields, and they answer three different questions:
/// what was asked for, what the command said, and what the kernel says. The
/// last one is authoritative: a command's exit code is a fact about the
/// command.
#[derive(Debug, Clone, Default)]
pub struct ScxReport {
    /// The scheduler the profile asked for. `None` = it asked for none, which
    /// is the default for every profile that is not a gaming one.
    pub requested: Option<String>,
    /// What applying [`Action::ScxSwitch`] returned, in the writer's words.
    /// `None` only when nothing was asked for.
    pub applied: Option<Outcome>,
    /// What the kernel reported afterwards, read by the daemon rather than
    /// inferred from `applied`.
    pub observed: Option<ScxState>,
    /// Whether this kernel's BTF can accept a sched-ext scheduler AT ALL,
    /// read straight out of `/sys/kernel/btf/vmlinux`.
    ///
    /// The round before this one made `not loaded` honest. This makes it
    /// *useful*: on every Rime image to date the answer is `not loaded`
    /// permanently, because 22 sched-ext kfuncs in the shipped kernel's BTF
    /// still carry the verifier's implicit `struct bpf_prog_aux *` argument
    /// and `libbpf` rejects every `scx_*` scheduler as
    /// `func_proto incompatible with vmlinux`. "Nothing attached this time"
    /// and "nothing can ever attach on this kernel" are different facts and a
    /// user acts on them differently.
    ///
    /// `None` only when the probe was not run.
    pub btf: Option<ScxBtf>,
    /// What the daemon did when the scheduler failed to load, or was ejected
    /// later in the session. `None` = no failure has been seen. Set at most
    /// once per session: there is no retry loop.
    pub fallback: Option<ScxFallback>,
    /// Why this session never tried the switch at all: the same scheduler
    /// already failed earlier in this rimed run, in practice this boot (see
    /// [`ScxGaveUp`]).
    pub held_back: Option<String>,
    /// The kernel log's newest record when the switch was applied, so a
    /// failure reports a disable that happened in THIS session and not an
    /// earlier one's ordinary stop.
    pub kmsg_mark: Option<u64>,
    /// The kernel's sched-ext enable count when the scheduler was last read
    /// healthy. A later healthy reading with a higher count means it was
    /// ejected and something (scx_loader's restart) loaded it again.
    pub enable_seq: Option<u64>,
    /// Whether the requested scheduler has been read attached at least once
    /// this session. Until it has, a `disabled` (or other-scheduler) reading
    /// may be a scheduler still loading, not one that failed.
    pub attached: bool,
    /// Until when a scheduler that has not attached yet is given the benefit
    /// of the doubt (entry + [`SCX_ATTACH_GRACE`]). `None` = no switch issued.
    pub attach_deadline: Option<std::time::Instant>,
}

/// How long after game entry a requested scheduler may take to attach before
/// the session watch calls it "never came up" and falls back.
///
/// REASONED, like rimed-core's `SCX_SETTLE`, not measured on hardware: the
/// QEMU selftest (an idle 8-vCPU KVM guest, no game starting) timed attach at
/// 0.1-1.2 s for most schedulers and up to 2.8 s for scx_layered, which
/// already outlasts the 2 s settle the switch waits; with the host busy
/// compiling, scx_eevdf took 6.5 s. A cold `scx_loader` D-Bus activation and a
/// game loading at the same time only add to that. Waiting is cheap: while
/// the state reads `disabled` the kernel's own scheduler is running the game,
/// so a long grace delays only the report and the `scxctl stop`, never the
/// game. Twenty seconds is ten watch ticks, three times the slowest attach
/// measured. A scheduler that FAILED leaves no reading
/// that says so by itself (a verifier refusal logs nothing in the kernel and
/// leaves the state `disabled`), so time is what separates the two; a kernel
/// disable record naming the scheduler, or scxctl refusing outright, ends the
/// wait early.
pub const SCX_ATTACH_GRACE: std::time::Duration = std::time::Duration::from_secs(20);

/// What the daemon did about a sched-ext scheduler that failed.
///
/// A scheduler that does not load, or that the kernel ejects mid-game (the
/// watchdog ejected unpatched scx_lavd five times in one session on katana,
/// 2026-09-26), leaves the machine on the kernel's own class by itself. What it
/// does NOT do by itself is tell anyone, or put `scx_loader` back in step:
/// the loader still believes its scheduler runs. So the daemon stops it once,
/// reads the kernel back, and records what it saw.
#[derive(Debug, Clone)]
pub struct ScxFallback {
    /// `at entry` or `mid-session`.
    pub when: &'static str,
    /// What was read that made this a failure.
    pub trigger: String,
    /// The kernel log's own reason, when one was logged after the switch.
    pub kernel_reason: Option<String>,
    /// What the fallback stop returned, in the writer's words.
    pub stop: Outcome,
    /// What the kernel reported after the stop. Authoritative.
    pub after: ScxState,
}

impl ScxFallback {
    /// Verified means the kernel READ `disabled` after the stop: the kernel's
    /// own class is in charge. Nothing else counts, not even a `Landed` stop.
    pub fn verified(&self) -> bool {
        matches!(self.after, ScxState::Disabled)
    }

    /// `verified` or `unverified`.
    pub fn word(&self) -> &'static str {
        if self.verified() {
            "verified"
        } else {
            "unverified"
        }
    }

    /// One sentence for the journal and `scx_fallback_detail`.
    pub fn describe(&self) -> String {
        let kernel = self
            .kernel_reason
            .as_deref()
            .map(|r| format!("; kernel log: {r}"))
            .unwrap_or_else(|| "; the kernel log gave no reason".into());
        let result = if self.verified() {
            "fell back to the kernel's own scheduler (verified: sched_ext/state reads disabled)"
                .to_string()
        } else {
            let said = match &self.stop {
                Outcome::Landed => "scxctl stop reported success".to_string(),
                Outcome::Refused(w) | Outcome::Unknown(w) => w.clone(),
            };
            format!(
                "fallback UNVERIFIED: {said}; {} — not retried",
                self.after.describe()
            )
        };
        format!("failed {}: {}{kernel}; {result}", self.when, self.trigger)
    }
}

/// A scheduler that failed while this rimed has been running, so the next
/// session asking for the same one does not try again.
///
/// One attempt per rimed run is the rule (in practice per boot: rimed runs
/// from boot to shutdown). A scheduler the kernel ejects is one it will eject
/// again, and retrying it every time Gaming Mode starts is a loop with a game
/// in the middle of it. Profiles are read when rimed starts, so a changed
/// profile or `scx` setting arrives with a rimed restart, which starts with
/// nothing held back and gets one new try. The profile and setting are kept
/// here only to say, in the message, which configuration failed.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ScxGaveUp {
    pub profile: String,
    pub setting: String,
    pub sched: String,
    pub why: String,
}

/// What makes a definite reading a failure for `want`. `None` for a healthy
/// reading AND for one that answers nothing (mid-transition, unreadable, no
/// sched_ext at all): the daemon acts only on what the kernel definitely said.
pub fn scx_failure(state: &ScxState, want: &str) -> Option<String> {
    match state {
        ScxState::Disabled => Some(format!(
            "{want} is not attached ({})",
            state.describe()
        )),
        ScxState::Enabled { ops: Some(o) } if !rimed_core::syswriter::scx_ops_matches(o, want) => {
            Some(format!("root/ops reads '{o}', which is not {want}"))
        }
        _ => None,
    }
}

/// The scheduler actually in charge, by a kernel reading: the scheduler's
/// name, `kernel` for the kernel's own class, or `unknown`.
pub fn scx_effective(state: &ScxState, requested: Option<&str>) -> String {
    match state {
        ScxState::Disabled | ScxState::Unsupported => "kernel".into(),
        ScxState::Enabled { ops: Some(o) } => match requested {
            Some(want) if rimed_core::syswriter::scx_ops_matches(o, want) => want.to_string(),
            _ => o.clone(),
        },
        // Something is attached but its name cannot be read: naming the one
        // asked for would claim a match nobody checked.
        ScxState::Enabled { ops: None } => "unknown".into(),
        ScxState::InFlux(_) | ScxState::Unreadable(_) => "unknown".into(),
    }
}

impl ScxReport {
    /// One word: `not requested`, `loaded`, `not loaded` or `unknown`.
    ///
    /// **`loaded` requires a kernel reading.** A command that exited 0 with no
    /// confirmable state is `unknown`, not `loaded` — that collapse is the
    /// whole defect. And an `Unsupported` kernel is `not loaded` rather than
    /// `unknown`, because "no scheduler can attach here" is a definite answer.
    pub fn verdict(&self) -> &'static str {
        if self.requested.is_none() {
            return "not requested";
        }
        match &self.observed {
            Some(st) => st.verdict(),
            // No reading at all. The command's own word is the most that can
            // be said, and it is never enough to say "loaded".
            None => match &self.applied {
                Some(Outcome::Refused(_)) => "not loaded",
                _ => "unknown",
            },
        }
    }

    /// The sentence `rime game status` prints, naming both halves so a reader
    /// can see which one disagreed.
    pub fn detail(&self) -> String {
        let Some(want) = &self.requested else {
            return "this profile asks for no sched-ext scheduler".to_string();
        };
        let said = match (&self.applied, &self.held_back) {
            (_, Some(why)) => format!("not tried this session: {why}"),
            (Some(Outcome::Landed), _) => "scxctl reported success".to_string(),
            (Some(Outcome::Refused(why)), _) => format!("scxctl refused: {why}"),
            (Some(Outcome::Unknown(why)), _) => format!("scxctl could not be confirmed: {why}"),
            (None, None) => "the switch was never applied".to_string(),
        };
        let seen = match &self.observed {
            Some(st) => st.describe(),
            None => "and the kernel was not read back".to_string(),
        };
        // The mismatch is worth its own clause: "attached, but not the one
        // asked for" is a different problem from "not attached", and the
        // kernel's struct_ops name drops the `scx_` prefix, so the comparison
        // has to be the forgiving one or it invents a failure.
        let mismatch = match &self.observed {
            Some(ScxState::Enabled { ops: Some(o) })
                if !rimed_core::syswriter::scx_ops_matches(o, want) =>
            {
                format!(" — NOTE: '{o}' is not the scheduler that was asked for")
            }
            _ => String::new(),
        };
        // The kernel-build clause, and ONLY when the kernel did not end up
        // with a scheduler attached. When one IS attached the BTF is evidently
        // fine and the clause would be noise on the one line a user reads.
        //
        // It goes last because it is the thing that changes what a person does
        // next: `not loaded` on a kernel that CAN load one is a bug report
        // about Rime; `not loaded` on a kernel whose BTF rejects every
        // scheduler is a kernel to wait for, and no amount of retrying,
        // reconfiguring or reinstalling will move it.
        let kernel = match &self.btf {
            Some(b) if b.blocks_loading() && self.verdict() != "loaded" => {
                format!(" — {}", b.describe())
            }
            _ => String::new(),
        };
        let fallback = match &self.fallback {
            Some(f) => format!(" — {}", f.describe()),
            None if self.waiting_to_attach() => format!(
                " — still waiting for it to attach; the kernel's own scheduler is used if it \
                 has not within {}s of entry",
                SCX_ATTACH_GRACE.as_secs()
            ),
            None => String::new(),
        };
        format!("asked for {want}; {said}; {seen}{mismatch}{fallback}{kernel}")
    }

    /// A switch was issued, nothing has failed definitely, and the scheduler
    /// has not been read attached yet: it may still be loading.
    pub fn waiting_to_attach(&self) -> bool {
        self.requested.is_some()
            && self.fallback.is_none()
            && self.held_back.is_none()
            && !self.attached
            && self.attach_deadline.is_some()
    }

    /// `none`, `verified`, `unverified` or `held-back`: the status key
    /// `scx_fallback`.
    pub fn fallback_word(&self) -> &'static str {
        match (&self.fallback, &self.held_back) {
            (Some(f), _) => f.word(),
            (None, Some(_)) => "held-back",
            (None, None) => "none",
        }
    }

    /// The single note the session carries, or `None` when nothing was asked.
    pub fn note(&self) -> Option<String> {
        self.requested.as_ref()?;
        Some(format!("sched-ext: {} — {}", self.verdict(), self.detail()))
    }
}

/// What applying the NVIDIA clock-lock actions did.
///
/// The same shape as [`IrqReport`], and it is here for the same reason found
/// the same way: `gpus_locked` in `rime game status` was
/// `plan.gpus_locked.clone()` — the list of GPUs the plan MEANT to lock — and
/// `run_nvidia_smi` has been returning a perfectly good `Outcome::Refused`
/// that nothing read. A GPU whose clock lock `nvidia-smi` rejected was still
/// listed as locked.
#[derive(Debug, Clone, Default)]
pub struct GpuLockReport {
    /// GPUs the plan asked to lock.
    pub attempted: Vec<u32>,
    /// GPUs every one of whose lock writes landed.
    pub landed: Vec<u32>,
    /// The first refusal, so status can say why.
    pub first_refusal: Option<String>,
}

impl GpuLockReport {
    /// GPUs asked for whose locks did not all land.
    pub fn refused(&self) -> Vec<u32> {
        self.attempted
            .iter()
            .copied()
            .filter(|g| !self.landed.contains(g))
            .collect()
    }
}

/// Everything needed to undo a session.
pub struct GameSession {
    /// The exit plan, built at enter time.
    pub exit_actions: Vec<Action>,
    /// The tier to return to, chosen while the machine was on AC
    /// ([`GameSession::prior_on_ac`]) or on battery.
    pub prior_tier: Tier,
    pub prior_on_ac: bool,
    pub prior_auto_switch: bool,
    /// The fan mode in force before the session (only restored when the session
    /// actually changed it).
    pub prior_fan_mode: Option<FanMode>,
    pub tier: Tier,
    pub cpus: Vec<u32>,
    pub cpu_list: String,
    pub core_source: String,
    pub pids: Vec<u32>,
    /// Measured at enter time from the writer's own outcomes, NOT copied from
    /// the plan. See [`GpuLockReport`].
    pub gpus: GpuLockReport,
    /// Measured at enter time from the writer's own outcomes.
    pub irqs: IrqReport,
    /// What the sched-ext switch actually did. See [`ScxReport`].
    pub scx: ScxReport,
    /// What sched-ext looked like BEFORE this session, so the exit path can
    /// say whether it is stopping something game mode started or something
    /// that was already running.
    pub prior_scx: ScxState,
    pub notes: Vec<String>,
    /// The process whose death ends this session, when the caller named one.
    ///
    /// `None` is a session nothing is watching — `rime game start` typed by
    /// hand, or the shell's power menu — and it behaves exactly as it always
    /// has: it stays on until something asks for it to stop.
    pub owner: Option<SessionOwner>,
}

impl Ctx {
    /// True while a session is active.
    pub async fn game_active(&self) -> bool {
        self.game.lock().await.is_some()
    }

    /// Whether the active profile permits game mode at all.
    pub fn game_supported(&self) -> bool {
        self.profile().game_config().enabled
    }

    /// Enter game mode (idempotent). When a session is already running, extra
    /// PIDs are attached to the existing cpuset and nothing else changes.
    pub async fn game_enter(self: &Arc<Self>, pids: &[u32]) -> Result<()> {
        self.game_enter_owned(pids, None).await
    }

    /// Enter game mode and, when `owner_pid` is given, record the process whose
    /// death ends the session (see [`rimed_core::game::SessionOwner`]).
    ///
    /// **Ownership and cpuset placement are different questions and this does
    /// not conflate them.** `owner_pid` is watched, not pinned: pinning the
    /// Gaming Mode session script would put every Steam process on the p-core
    /// cpuset, which is a behaviour change the katana run did not measure.
    /// `StartForPid`/`AttachPid` remain the way to pin.
    ///
    /// **Adoption rule, stated because undefined is worse than either
    /// choice:** a session that already has an owner keeps its first one. Two
    /// callers claiming the same session is a bug in the callers; the first
    /// claim is the one that entered game mode, so it wins.
    pub async fn game_enter_owned(
        self: &Arc<Self>,
        pids: &[u32],
        owner_pid: Option<u32>,
    ) -> Result<()> {
        let cfg = self.profile().game_config();
        if !cfg.enabled {
            bail!("game mode is disabled for profile '{}'", self.selection.active);
        }
        let _transition = self.game_transition.lock().await;

        {
            let mut existing = self.game.lock().await;
            if let Some(session) = existing.as_mut() {
                // A session the user is holding on (`hold.rs`) is nobody's
                // to end: adopting Gaming Mode's pid here would hand it to the
                // owner watch, which releases it when Gaming Mode exits.
                let held = self.held_keeps_game().await;
                if session.owner.is_none() && !held {
                    if let Some(pid) = owner_pid {
                        session.owner = owner_for_pid(&self.proc_root, pid);
                    }
                }
                drop(existing);
                for pid in pids {
                    self.game_attach(*pid).await?;
                }
                return Ok(());
            }
        }

        // ── read the machine as it is right now ──────────────────────────────
        let topo = CoreTopology::detect_from(&self.sys_root);
        let irqs = irq::enumerate(&self.proc_irq_root);
        let nvidia = self.nvidia.query();
        let mems = cfg
            .cpuset_mems
            .clone()
            .unwrap_or_else(|| game::read_cgroup_mems(Path::new(CGROUP_ROOT)));
        let placements: Vec<PidPlacement> = pids
            .iter()
            .map(|pid| PidPlacement {
                pid: *pid,
                prior_cgroup: game::read_pid_cgroup(Path::new("/proc"), CGROUP_ROOT, *pid),
            })
            .collect();

        // Every DRM card, with what its controls read RIGHT NOW: the exit plan
        // restores these exact values, so they have to be captured before the
        // enter plan is applied and not re-read afterwards.
        let gpus: Vec<(rimed_core::gpu::GpuDevice, rimed_core::gpu::SysfsGpuPrior)> =
            rimed_core::gpu::discover(&self.sys_root)
                .into_iter()
                .map(|d| {
                    let prior = rimed_core::gpu::read_prior(&d);
                    (d, prior)
                })
                .collect();

        let power_saving = game::read_power_saving(&self.sys_root);
        let mut plan = game::plan(&GameInputs {
            cfg: &cfg,
            topo: &topo,
            nvidia: &nvidia,
            gpus: &gpus,
            irqs: &irqs,
            pids: &placements,
            mems,
            irqbalance: irq::irqbalance_running(Path::new("/proc")),
            power_saving: &power_saving,
        });

        // ── prior state (0 -> 1 only) ────────────────────────────────────────
        let (mut prior_tier, prior_on_ac, prior_auto_switch, settling) = {
            let mut st = self.state.lock().await;
            let settling = self.unplug_settling.load(Ordering::Relaxed);
            let prior = (st.tier, st.on_ac, st.auto_switch, settling);
            // A tier change from the AC loop mid-session would desynchronise the
            // recorded prior tier; hold auto-switch off until exit.
            st.auto_switch = false;
            prior
        };

        // ── apply ────────────────────────────────────────────────────────────
        // A power-saver hold that stands already beats game mode's tier, as
        // it beats every performance hold (ppd.rs). No game lock is held here:
        // the power-profiles lock is always taken before it.
        let held = self.ppd.lock().await.effective();
        // A game started within the settle time of an unplug (`AcSettle`) finds
        // the machine still on the AC tier. The tier to return to is the one
        // auto-switch was about to apply; with holds, it is where they return.
        // Only then: at any other time the tier in force is the right one, and
        // may be a pick made during the last game, which is recorded nowhere.
        if prior_auto_switch && settling {
            let target = self.auto_target().await;
            if !self.ppd_absorb(target).await {
                prior_tier = target;
            }
        }
        let live = crate::ppd::live_in_game(cfg.tier, held);
        if let Err(e) = self.apply_tier(live).await {
            eprintln!("rimed: game: tier {live} failed: {e:#}");
        }

        let prior_fan_mode = match &cfg.fan_mode {
            Some(want) if self.fan.supported() => {
                let prior = self.fan.mode().await;
                match FanMode::parse(want, self.fan.default_manual_pwm()) {
                    Ok(m) => match self.fan.set_mode(m).await {
                        Ok(()) => Some(prior),
                        Err(e) => {
                            eprintln!("rimed: game: fan mode '{want}' failed: {e:#}");
                            None
                        }
                    },
                    Err(e) => {
                        eprintln!("rimed: game: profile fan_mode invalid: {e}");
                        None
                    }
                }
            }
            _ => None,
        };

        // The applier is also the only place that can observe what the machine
        // did with the plan, so it counts as it goes. An `Err` here is a hard
        // failure; an `Outcome::Refused` is the ordinary case this counting
        // exists for — a kernel-managed interrupt refusing an affinity write.
        // Read BEFORE the enter plan runs. If something was already attached,
        // the exit plan's `scxctl stop` removes a scheduler this session did
        // not start, and the exit log should say so rather than call it a
        // restore. (The plan cannot know: it is built without touching the
        // machine, which is what makes it testable.)
        let prior_scx = self.writer.scx_state();

        let mut irqs = IrqReport::default();
        let mut gpus = GpuLockReport {
            attempted: plan.gpus_locked.clone(),
            ..Default::default()
        };
        // GPUs whose every clock-lock write landed. Tracked as "did any write
        // for this GPU fail" rather than "did any succeed", because a card
        // whose graphics clock locked and whose memory clock did not is not a
        // locked card, and reporting it as one is the defect in miniature.
        let mut gpu_failed: Vec<u32> = Vec::new();
        let mut scx = ScxReport {
            requested: plan.enter.iter().find_map(|a| match a {
                Action::ScxSwitch { sched } => Some(sched.clone()),
                _ => None,
            }),
            ..Default::default()
        };
        // One attempt per boot per profile. A scheduler that already failed
        // under this same profile is not switched to again: the session keeps
        // the kernel's own scheduler and says why. Its stop goes too, so a
        // session that started nothing stops nothing it did not start.
        if let Some(want) = &scx.requested {
            if let Some(why) = self.scx_held_back(want) {
                plan.enter
                    .retain(|a| !matches!(a, Action::ScxSwitch { .. }));
                plan.exit.retain(|a| !matches!(a, Action::ScxStop));
                eprintln!("rimed: game: not loading {want} this session — {why}");
                scx.held_back = Some(why);
            } else {
                scx.kmsg_mark = self.writer.kmsg_mark();
                scx.attach_deadline = Some(std::time::Instant::now() + SCX_ATTACH_GRACE);
            }
        }
        // From here on the machine changes; from here on a killed rimed is undone
        // by the record (rimed_core::leftover) and not by `game_exit`.
        self.writer.record_game_exit(&plan.exit);
        for a in &plan.enter {
            let is_irq = matches!(a, Action::IrqAffinity { .. });
            if is_irq {
                irqs.attempted += 1;
            }
            let gpu_of = match a {
                Action::NvidiaLockGraphics { gpu, .. } | Action::NvidiaLockMemory { gpu, .. } => {
                    Some(*gpu)
                }
                _ => None,
            };
            let outcome = self.writer.apply(a);
            if matches!(a, Action::ScxSwitch { .. }) {
                scx.applied = match &outcome {
                    Ok(o) => Some(o.clone()),
                    // A hard error is not a refusal and not an unknown: the
                    // action blew up. Record it in the same shape so the
                    // status surface has something to print.
                    Err(e) => Some(Outcome::Refused(format!("{e:#}"))),
                };
            }
            match outcome {
                Ok(Outcome::Landed) => {
                    if is_irq {
                        irqs.landed += 1;
                    }
                }
                Ok(Outcome::Refused(why)) | Ok(Outcome::Unknown(why)) => {
                    if is_irq && irqs.first_refusal.is_none() {
                        irqs.first_refusal = Some(why.clone());
                    }
                    if let Some(g) = gpu_of {
                        if !gpu_failed.contains(&g) {
                            gpu_failed.push(g);
                        }
                        if gpus.first_refusal.is_none() {
                            gpus.first_refusal = Some(why);
                        }
                    }
                }
                Err(e) => {
                    eprintln!("rimed: game action failed ({}): {e:#}", a.describe());
                    if let Some(g) = gpu_of {
                        if !gpu_failed.contains(&g) {
                            gpu_failed.push(g);
                        }
                        if gpus.first_refusal.is_none() {
                            gpus.first_refusal = Some(format!("{e:#}"));
                        }
                    }
                }
            }
        }
        gpus.landed = gpus
            .attempted
            .iter()
            .copied()
            .filter(|g| !gpu_failed.contains(g))
            .collect();

        // Ask the KERNEL what sched-ext looks like now, independently of what
        // `scxctl` said it did. This is a second party reading the same fact,
        // which is the only thing that catches a command that succeeds and
        // changes nothing — the exact shape of the defect on katana.
        if scx.requested.is_some() {
            scx.observed = Some(self.writer.scx_state());
            // The enable count is anchored to a HEALTHY reading only. Read
            // mid-attach it would be the count from before the attach, and
            // the first healthy reading would then look like a reload. With
            // no anchor, the session watch takes it on that first reading.
            if let (Some(want), Some(seen)) = (scx.requested.as_deref(), scx.observed.as_ref()) {
                if matches!(seen, ScxState::Enabled { .. }) && scx_failure(seen, want).is_none() {
                    scx.enable_seq = self.writer.scx_enable_seq();
                    scx.attached = true;
                }
            }
            // And the question `scx_state` cannot answer: whether a scheduler
            // could EVER have attached to this kernel. Read from the same
            // `sys_root` as everything else, so a fixture answers it too.
            //
            // Deliberately read even when the load succeeded: a `loaded`
            // session with a BTF the probe calls broken would mean the probe
            // is wrong, and the only way that is ever noticed is if the
            // reading is taken when it is not needed.
            let btf = scx_btf_support(&self.sys_root);
            if btf.blocks_loading() {
                eprintln!("rimed: game: {}", btf.describe());
            }
            scx.btf = Some(btf);
        }
        // A definite failure at entry falls back now, once. "Definite" needs
        // more than a `disabled` or other-scheduler reading: a scheduler still
        // loading reads `disabled` until struct_ops attach, and a `switch`
        // reads the OLD scheduler until the swap. So entry acts only when
        // scxctl refused outright (not the settle budget running out) or the
        // kernel logged a disable for this very scheduler since the switch.
        // Everything else is left to the session watch, which waits up to
        // SCX_ATTACH_GRACE from entry and acts on the first definite answer.
        if scx.held_back.is_none() {
            if let (Some(want), Some(seen)) = (scx.requested.clone(), scx.observed.clone()) {
                let refused_outright = matches!(
                    &scx.applied,
                    Some(Outcome::Refused(why)) if !scx_refusal_is_settle_timeout(why)
                );
                let kernel_said = scx_failure(&seen, &want).is_some()
                    && self
                        .writer
                        .scx_kernel_reason(scx.kmsg_mark)
                        .is_some_and(|r| scx_reason_names(&r, &want));
                if let Some(trigger) = scx_failure(&seen, &want)
                    .filter(|_| refused_outright || kernel_said)
                {
                    let trigger = match &scx.applied {
                        Some(Outcome::Refused(why)) | Some(Outcome::Unknown(why)) => {
                            format!("{trigger}; scxctl: {why}")
                        }
                        _ => trigger,
                    };
                    self.scx_fall_back(&mut scx, &cfg.scx, "at entry", trigger);
                }
            }
        }

        let mut notes = plan.notes.clone();
        if irqs.refused() > 0 {
            notes.push(format!(
                "IRQ steering: {} of {} affinity writes were refused — {}",
                irqs.refused(),
                irqs.attempted,
                irqs
                    .first_refusal
                    .as_deref()
                    .unwrap_or("no reason recorded")
            ));
        }
        if let Some(n) = scx.note() {
            // The plan's own sched-ext note is an INTENT — it says the profile
            // asks for a scheduler and points at `scx_state` for the answer.
            // Once there IS an answer, printing both leaves a user reading a
            // pointer to a line directly beneath it. The measurement replaces
            // the intent rather than joining it; `rime game profile`, which
            // renders a plan nobody applied, still shows the intent, because
            // there it is the only true thing available.
            notes.retain(|existing: &String| !existing.starts_with("sched-ext:"));
            notes.push(n);
        }
        if !gpus.refused().is_empty() {
            notes.push(format!(
                "GPU clock locks: {:?} of {:?} were refused — {}",
                gpus.refused(),
                gpus.attempted,
                gpus.first_refusal.as_deref().unwrap_or("no reason recorded")
            ));
        }

        let session = GameSession {
            exit_actions: plan.exit.clone(),
            prior_tier,
            prior_on_ac,
            prior_auto_switch,
            prior_fan_mode,
            tier: cfg.tier,
            cpu_list: plan.cpu_list(),
            cpus: plan.cpus.clone(),
            core_source: topo.source.as_str().to_string(),
            pids: pids.to_vec(),
            gpus,
            irqs,
            scx,
            prior_scx,
            notes,
            owner: owner_pid.and_then(|pid| owner_for_pid(&self.proc_root, pid)),
        };
        // Every number in this line is now a measurement. `GPU(s) locked` used
        // to be the plan's count and `sched-ext` was not reported at all; both
        // said more than anyone had checked.
        eprintln!(
            "rimed: game mode ON — cpus {} ({}), {}/{} IRQs steered, {}/{} GPU(s) locked, \
             sched-ext {}, tier {}",
            if session.cpu_list.is_empty() {
                "(unpinned)"
            } else {
                &session.cpu_list
            },
            session.core_source,
            session.irqs.landed,
            session.irqs.attempted,
            session.gpus.landed.len(),
            session.gpus.attempted.len(),
            session.scx.verdict(),
            session.tier
        );
        for n in &session.notes {
            eprintln!("rimed: game: {n}");
        }
        *self.game.lock().await = Some(session);
        Ok(())
    }

    /// Whether `want` already failed while this rimed has been running, and
    /// if so why.
    ///
    /// Keyed on the scheduler alone. The profile and its `scx` setting are
    /// read once, when rimed starts, so within one run they cannot change; a
    /// changed profile takes effect through a rimed restart, and that restart
    /// starts with nothing held back. Comparing them here would be a check
    /// that can never fail.
    fn scx_held_back(&self, want: &str) -> Option<String> {
        let gave_up = self.scx_gave_up.lock().unwrap_or_else(|e| e.into_inner());
        let g = gave_up.as_ref()?;
        (g.sched == want).then(|| {
            format!(
                "{want} already failed since rimed started (profile '{}', scx = \"{}\": {}); \
                 the kernel's own scheduler runs instead. Restart rimed or reboot to try it \
                 again (a changed profile takes effect the same way)",
                g.profile, g.setting, g.why
            )
        })
    }

    /// Fall back to the kernel's own scheduler: one `scxctl stop`, a kernel
    /// read-back, a journal line with the kernel's reason, and the failure
    /// remembered so no later session in this rimed run retries it.
    ///
    /// Synchronous and called with the session lock held (or before the
    /// session exists), so two callers can never both fall back.
    fn scx_fall_back(&self, scx: &mut ScxReport, setting: &str, when: &'static str, trigger: String) {
        let Some(want) = scx.requested.clone() else {
            return;
        };
        if scx.fallback.is_some() {
            return; // once per session, whatever happens next
        }
        // The reason is read BEFORE the stop: after an ejection the kernel's
        // record is already there, and the stop may add an ordinary
        // "unregistered from user space" on top of it.
        let kernel_reason = self.writer.scx_kernel_reason(scx.kmsg_mark);
        let stop = match self.writer.apply(&Action::ScxFallback) {
            Ok(o) => o,
            Err(e) => Outcome::Refused(format!("{e:#}")),
        };
        let after = self.writer.scx_state();
        let fb = ScxFallback {
            when,
            trigger,
            kernel_reason,
            stop,
            after: after.clone(),
        };
        eprintln!("rimed: game: sched-ext {want} {}", fb.describe());
        *self.scx_gave_up.lock().unwrap_or_else(|e| e.into_inner()) = Some(ScxGaveUp {
            profile: self.selection.active.clone(),
            setting: setting.trim().to_string(),
            sched: want,
            why: format!("failed {}: {}", fb.when, fb.trigger),
        });
        scx.observed = Some(after);
        scx.fallback = Some(fb);
    }

    /// One tick of the sched-ext watch: if the session's scheduler has been
    /// ejected (or never came up), fall back once.
    ///
    /// Acts only on a definite reading. `InFlux` and `Unreadable` are not
    /// failures, they are no answer, and are left for the next tick. Returns
    /// the fallback when this tick performed one.
    pub async fn game_scx_check(self: &Arc<Self>) -> Option<ScxFallback> {
        let setting = self.profile().game_config().scx;
        let mut guard = self.game.lock().await;
        let session = guard.as_mut()?;
        let want = session.scx.requested.clone()?;
        if session.scx.fallback.is_some() || session.scx.held_back.is_some() {
            return None;
        }
        let now = self.writer.scx_state();
        let (when, trigger) = match scx_failure(&now, &want) {
            // "Never loaded" and "ejected" are different events; a scheduler
            // read attached earlier this session and not now was ejected.
            Some(trigger) if session.scx.attached => ("mid-session (ejected)", trigger),
            // Never read attached. It may still be loading, so the watch waits
            // until the grace runs out, unless the kernel has already logged a
            // disable for this scheduler.
            Some(trigger) => {
                let kernel_said = self
                    .writer
                    .scx_kernel_reason(session.scx.kmsg_mark)
                    .is_some_and(|r| scx_reason_names(&r, &want));
                let waited = session
                    .scx
                    .attach_deadline
                    .map_or(true, |d| std::time::Instant::now() >= d);
                if !kernel_said && !waited {
                    session.scx.observed = Some(now);
                    return None;
                }
                let trigger = if kernel_said {
                    trigger
                } else {
                    format!(
                        "{trigger}, {}s after entry",
                        SCX_ATTACH_GRACE.as_secs()
                    )
                };
                ("mid-session (never came up)", trigger)
            }
            None if matches!(now, ScxState::Enabled { .. }) => {
                // Healthy now. But the kernel's enable count says whether it
                // stayed attached since the last healthy reading: scx_loader
                // reloads an ejected scheduler within seconds, so the
                // `disabled` state in between is easily never seen, and the
                // same stall comes back (five freezes in 16 minutes on
                // katana, 2026-09-26).
                let seq = self.writer.scx_enable_seq();
                match (session.scx.enable_seq, seq) {
                    (Some(old), Some(new)) if new != old => (
                        "mid-session (ejected and reloaded)",
                        format!(
                            "the kernel attached a scheduler again since it was last read \
                             healthy (enable_seq {old} -> {new})"
                        ),
                    ),
                    _ => {
                        if session.scx.enable_seq.is_none() {
                            session.scx.enable_seq = seq;
                        }
                        let first = !session.scx.attached;
                        session.scx.attached = true;
                        session.scx.observed = Some(now);
                        // The entry note may have said "not loaded" for a
                        // scheduler that was still loading; it follows the
                        // kernel from the first healthy reading.
                        if let (true, Some(n)) = (first, session.scx.note()) {
                            session.notes.retain(|e| !e.starts_with("sched-ext:"));
                            session.notes.push(n);
                        }
                        return None;
                    }
                }
            }
            // No answer (mid-transition, unreadable): leave the last definite one.
            None => return None,
        };
        self.scx_fall_back(&mut session.scx, &setting, when, trigger);
        if let Some(n) = session.scx.note() {
            session.notes.retain(|e| !e.starts_with("sched-ext:"));
            session.notes.push(n);
        }
        session.scx.fallback.clone()
    }

    /// Leave game mode (idempotent). Every recorded value is put back.
    pub async fn game_exit(self: &Arc<Self>) -> Result<()> {
        let _transition = self.game_transition.lock().await;
        let Some(session) = self.game.lock().await.take() else {
            return Ok(()); // not active: nothing to undo
        };

        // The exit plan's outcomes used to be discarded wholesale — only a hard
        // `Err` was logged, so a `Refused` restore was silent and the "game
        // mode OFF" line below asserted a restoration nobody had read. That is
        // the same defect as the enter path's, and it matters more here: this
        // is the plan that puts the machine back.
        let mut exit_refusals: Vec<String> = Vec::new();
        for a in &session.exit_actions {
            match self.writer.apply(a) {
                Ok(Outcome::Landed) => {}
                Ok(Outcome::Refused(why)) => {
                    eprintln!("rimed: game exit: {} refused — {why}", a.describe());
                    exit_refusals.push(format!("{}: {why}", a.describe()));
                }
                Ok(Outcome::Unknown(why)) => {
                    eprintln!("rimed: game exit: {} unconfirmed — {why}", a.describe());
                    exit_refusals.push(format!("{}: {why}", a.describe()));
                }
                Err(e) => {
                    eprintln!("rimed: game exit action failed ({}): {e:#}", a.describe());
                    exit_refusals.push(format!("{}: {e:#}", a.describe()));
                }
            }
        }
        self.writer.record_game_exit(&[]);
        if session.scx.requested.is_some() {
            // Now that the switch actually works, the stop actually does
            // something — and what it does depends on what was running BEFORE
            // the session. On a Rime image nothing loads a scheduler at boot,
            // so `stop` is the right verb and this is a restore. If something
            // WAS already attached, `stop` removed a scheduler game mode did
            // not start, which is a different event and is named as one rather
            // than logged as a successful restore.
            let after = self.writer.scx_state();
            match &session.prior_scx {
                ScxState::Enabled { ops } => eprintln!(
                    "rimed: game: sched-ext was already running before this session ({}) \
                     and exit STOPPED it rather than putting it back — scheduling is now: {}",
                    ops.clone().unwrap_or_else(|| "name not published".into()),
                    after.describe()
                ),
                _ => eprintln!("rimed: game: sched-ext after exit: {}", after.describe()),
            }
        }
        if !exit_refusals.is_empty() {
            eprintln!(
                "rimed: game: {} exit action(s) did not land — first: {}",
                exit_refusals.len(),
                exit_refusals[0]
            );
        }

        if let Some(prior) = session.prior_fan_mode {
            if let Err(e) = self.fan.set_mode(prior).await {
                eprintln!("rimed: game: restoring fan mode failed: {e:#} — forcing firmware control");
                self.fan.restore().await;
            }
        }

        // The power-profiles lock across the whole step, as every other move of
        // the base tier (ppd.rs): a hold taken or released now waits its turn.
        let mut holds = self.ppd.lock().await;
        let on_ac = {
            let mut st = self.state.lock().await;
            st.auto_switch = session.prior_auto_switch;
            if session.prior_auto_switch {
                // The tier below is the one for the power source in use, so an
                // unplug that is still settling has nothing left to do.
                self.unplug_settling.store(false, Ordering::Relaxed);
            }
            st.on_ac
        };
        let mut tier = session.prior_tier;
        if session.prior_auto_switch && on_ac != session.prior_on_ac {
            // Auto-switch was off for the session, so nothing has acted on the
            // plug since. The recorded tier is the other power source's.
            tier = self.auto_target().await;
            if let Some(held) = holds.effective() {
                holds.return_tier = Some(tier);
                tier = held;
            }
        }
        if let Err(e) = self.apply_tier(tier).await {
            eprintln!("rimed: game: restoring tier {tier} failed: {e:#}");
        }
        drop(holds);
        eprintln!(
            "rimed: game mode OFF — tier {tier}, on {}, auto-switch {}",
            if on_ac { "AC" } else { "battery" },
            if session.prior_auto_switch { "on" } else { "off" }
        );
        Ok(())
    }

    /// The live session's owner, if it has one.
    pub async fn game_owner(&self) -> Option<SessionOwner> {
        self.game.lock().await.as_ref().and_then(|s| s.owner)
    }

    /// One tick of the owner watch: release game mode if the process that
    /// asked for it has died.
    ///
    /// This is the whole fix for the katana 2026-09-19 defect (evidence §3.4).
    /// The session script's EXIT trap cannot release game mode once logind has
    /// deactivated the session, because `rime game stop` is a polkit
    /// `allow_active=yes` action. The daemon is root and asks polkit nothing
    /// about itself, so it can — and it is the only party that still exists
    /// after a `systemctl restart greetd` has taken the session away.
    ///
    /// Returns what it did, so the caller can log it and emit the same signals
    /// a D-Bus-driven exit emits. `Ok(None)` is "nothing to do"; an
    /// unanswerable reading is `Err` and NEVER a release.
    pub async fn game_release_if_owner_gone(self: &Arc<Self>) -> Result<Option<String>> {
        let Some(owner) = self.game_owner().await else {
            return Ok(None);
        };
        match owner_state(&self.proc_root, &owner) {
            OwnerState::Alive => Ok(None),
            OwnerState::Unknown(why) => bail!("{why}"),
            OwnerState::Gone(why) => {
                eprintln!(
                    "rimed: game: the session owner is gone ({why}) — releasing game mode. \
                     Nothing else could: `rime game stop` from a deactivated session is \
                     refused by polkit."
                );
                self.game_exit().await?;
                Ok(Some(why))
            }
        }
    }

    /// Attach one more PID to a running session's cpuset.
    pub async fn game_attach(self: &Arc<Self>, pid: u32) -> Result<()> {
        let cfg = self.profile().game_config();
        let mut guard = self.game.lock().await;
        let Some(session) = guard.as_mut() else {
            bail!("game mode is not active");
        };
        if session.cpus.is_empty() {
            bail!("this session has no cpuset to attach to");
        }
        if session.pids.contains(&pid) {
            return Ok(());
        }
        let prior = game::read_pid_cgroup(Path::new("/proc"), CGROUP_ROOT, pid);
        // Restore this PID before the cgroup is torn down: its way back must land
        // ahead of the evacuation and the CgroupRemove at the end of the plan.
        let mut exit = session.exit_actions.clone();
        if let Some(prior) = prior {
            let at = exit
                .iter()
                .position(|a| matches!(a, Action::CgroupEvacuate { .. } | Action::CgroupRemove { .. }))
                .unwrap_or(exit.len());
            // The first process of a session also says where its children go.
            if !matches!(exit.get(at), Some(Action::CgroupEvacuate { .. })) {
                exit.insert(at, Action::CgroupEvacuate { path: cfg.cgroup.clone(), to: prior.clone() });
            }
            exit.insert(at, Action::CgroupAttach { path: prior, pid });
        }
        self.writer.record_game_exit(&exit);
        // Only a write the kernel ACCEPTED confines the process. A refused or
        // unconfirmed one leaves it outside the cpuset, so it is not recorded
        // (a retry must still try) and nothing below acts as if it were in.
        let refused = match self.writer.apply(&Action::CgroupAttach {
            path: cfg.cgroup.clone(),
            pid,
        }) {
            Ok(Outcome::Landed) => None,
            Ok(Outcome::Refused(why)) | Ok(Outcome::Unknown(why)) => Some(why),
            Err(e) => Some(format!("{e:#}")),
        };
        if let Some(why) = refused {
            self.writer.record_game_exit(&session.exit_actions);
            bail!("attaching pid {pid}: {why}");
        }
        session.exit_actions = exit;
        // The first game into a session that started with an empty cpuset
        // (Gaming Mode always does) is when its interrupts move: the plan held
        // them back because, until now, the game ran on every CPU.
        if session.pids.is_empty() {
            let waited = session.notes.len();
            session
                .notes
                .retain(|n| !n.starts_with("IRQ steering waits for a game"));
            let waited = session.notes.len() < waited;
            let topo = CoreTopology::detect_from(&self.sys_root);
            let entries = irq::enumerate(&self.proc_irq_root);
            let (steer, restore) = game::steer_on_attach(&cfg, &topo, &entries, &session.cpus);
            if steer.is_empty() && waited {
                session.notes.push(format!(
                    "IRQ steering: no interrupt needed moving when pid {pid} was attached"
                ));
            }
            if !steer.is_empty() {
                // Undone with the rest of the cpuset, as the plan orders it:
                // interrupts back first, then the processes, then the cgroup.
                let at = session
                    .exit_actions
                    .iter()
                    .position(|a| {
                        matches!(a, Action::CgroupAttach { .. } | Action::CgroupRemove { .. })
                    })
                    .unwrap_or(session.exit_actions.len());
                session.exit_actions.splice(at..at, restore);
                self.writer.record_game_exit(&session.exit_actions);
                for a in &steer {
                    session.irqs.attempted += 1;
                    match self.writer.apply(a) {
                        Ok(Outcome::Landed) => session.irqs.landed += 1,
                        Ok(Outcome::Refused(why)) | Ok(Outcome::Unknown(why)) => {
                            session.irqs.first_refusal.get_or_insert(why);
                        }
                        Err(e) => {
                            session.irqs.first_refusal.get_or_insert(format!("{e:#}"));
                        }
                    }
                }
                session.notes.push(format!(
                    "IRQ steering: {} of {} interrupts moved off CPUs {} when pid {pid} was attached",
                    session.irqs.landed,
                    session.irqs.attempted,
                    session.cpu_list
                ));
                if let Some(why) = &session.irqs.first_refusal {
                    session.notes.push(format!("IRQ steering: first refusal — {why}"));
                }
                // The same warning the enter plan gives, for the same reason.
                if irq::irqbalance_running(&self.proc_root) {
                    session.notes.push(
                        "irqbalance is running and will re-scatter these interrupts — mask it, or ban the game CPUs in its config".into(),
                    );
                }
            }
        }
        session.pids.push(pid);
        Ok(())
    }

    /// The `GameMode.Status` payload.
    pub async fn game_status(self: &Arc<Self>) -> HashMap<String, OwnedValue> {
        let mut m: HashMap<String, OwnedValue> = HashMap::new();
        let cfg = self.profile().game_config();
        let guard = self.game.lock().await;
        insert(&mut m, "active", Value::from(guard.is_some()));
        insert(&mut m, "supported", Value::from(cfg.enabled));
        insert(&mut m, "cgroup", Value::from(cfg.cgroup.clone()));
        insert(&mut m, "cpuset_policy", Value::from(cfg.cpuset.clone()));
        insert(&mut m, "irq_policy", Value::from(cfg.irq.clone()));
        insert(&mut m, "tier", Value::from(cfg.tier.as_str()));
        match guard.as_ref() {
            Some(s) => {
                insert(&mut m, "cpus", Value::from(s.cpu_list.clone()));
                insert(&mut m, "core_source", Value::from(s.core_source.clone()));
                insert(&mut m, "prior_tier", Value::from(s.prior_tier.as_str()));
                // `irqs_steered` keeps its name and changes its meaning, on
                // purpose. It is the key the CLI and the shell already render,
                // and it used to hold the number of writes the plan INTENDED.
                // It now holds the number the kernel accepted. Renaming it
                // would leave the old name reading as a measurement somewhere;
                // reporting both under one name would be the same lie with
                // more words. The two flanking keys are what makes a partial
                // result legible — some interrupts are unmovable on some
                // hardware, and that is normal rather than a failure.
                insert(&mut m, "irqs_steered", Value::from(s.irqs.landed as u32));
                insert(&mut m, "irqs_attempted", Value::from(s.irqs.attempted as u32));
                insert(&mut m, "irqs_refused", Value::from(s.irqs.refused() as u32));
                // Same correction as `irqs_steered`, one action family over:
                // this used to be the plan's list. It is now the GPUs whose
                // clock locks nvidia-smi actually accepted, with the asked-for
                // list beside it so a partial result is legible instead of
                // invisible.
                insert(&mut m, "gpus_locked", Value::from(s.gpus.landed.clone()));
                insert(
                    &mut m,
                    "gpus_lock_attempted",
                    Value::from(s.gpus.attempted.clone()),
                );
                // ── sched-ext, as three answers rather than one claim ───────
                //
                // `scx_state` is `loaded`, `not loaded`, `unknown` or `not
                // requested`, and `loaded` requires a reading of
                // /sys/kernel/sched_ext — never an exit code. Before this,
                // Gaming Mode's only sched-ext surface was a `notes` line
                // copied out of the plan, which said the scheduler was in
                // force on three images where it had never once loaded.
                insert(
                    &mut m,
                    "scx_requested",
                    Value::from(s.scx.requested.clone().unwrap_or_default()),
                );
                insert(&mut m, "scx_state", Value::from(s.scx.verdict().to_string()));
                insert(&mut m, "scx_detail", Value::from(s.scx.detail()));
                // The fourth sched-ext key, and the one that says whether
                // `scx_state` is ever going to read anything else on this
                // machine. `ok`, `implicit-args`, `no-sched-ext`, `absent` or
                // `unreadable`; `not probed` when nothing asked for a
                // scheduler, which is the same shape as `scx_requested`.
                insert(
                    &mut m,
                    "scx_btf",
                    Value::from(
                        s.scx
                            .btf
                            .as_ref()
                            .map(|b| b.verdict())
                            .unwrap_or("not probed")
                            .to_string(),
                    ),
                );
                // ── the fallback, and who is actually scheduling ─────────
                //
                // `scx_fallback` is `none`, `verified` (the kernel READ
                // disabled after the daemon stopped a failed scheduler),
                // `unverified` (it did not, and the daemon did not retry), or
                // `held-back` (this scheduler failed earlier in this rimed
                // run, so this session never tried it). `scx_effective` is the
                // scheduler in charge by the latest kernel reading: a name,
                // `kernel`, or `unknown`.
                insert(&mut m, "scx_fallback", Value::from(s.scx.fallback_word().to_string()));
                insert(
                    &mut m,
                    "scx_fallback_detail",
                    Value::from(match (&s.scx.fallback, &s.scx.held_back) {
                        (Some(f), _) => f.describe(),
                        (None, Some(why)) => why.clone(),
                        (None, None) => String::new(),
                    }),
                );
                insert(
                    &mut m,
                    "scx_effective",
                    Value::from(match &s.scx.observed {
                        Some(st) => scx_effective(st, s.scx.requested.as_deref()),
                        None => scx_effective(&self.writer.scx_state(), s.scx.requested.as_deref()),
                    }),
                );
                insert(&mut m, "pids", Value::from(s.pids.clone()));
                insert(&mut m, "notes", Value::from(s.notes.clone()));
                // `owner_pid` is 0 when nothing is watching this session. It is
                // reported because "can this session release itself if its
                // login is destroyed" is the question the katana run could not
                // answer from the outside, and it should be one property read
                // away from now on.
                insert(
                    &mut m,
                    "owner_pid",
                    Value::from(s.owner.map(|o| o.pid).unwrap_or(0)),
                );
            }
            None => {
                // Not active: report what a session *would* look like.
                let topo = CoreTopology::detect_from(&self.sys_root);
                insert(&mut m, "cpus", Value::from(String::new()));
                insert(&mut m, "core_source", Value::from(topo.source.as_str()));
                insert(&mut m, "pcores", Value::from(topo.pcore_list()));
                insert(&mut m, "ecores", Value::from(topo.ecore_list()));
                insert(
                    &mut m,
                    "nvidia_smi",
                    Value::from(rimed_core::gpu::nvidia_smi_available()),
                );
                // What sched-ext looks like with no session running, so
                // "disabled here, disabled during the session" is visible as
                // the non-answer it is rather than read as a passing row. The
                // katana qualification quoted sched_ext/state as a release
                // discriminator when it had read `disabled` throughout.
                let live = rimed_core::syswriter::read_scx_state(&self.sys_root);
                // And whether this kernel could accept one if it were asked.
                // This is the reading a person takes BEFORE ever starting
                // Gaming Mode, and on every Rime image to date it is the one
                // that decides the answer — so the idle surface carries it
                // too, rather than making somebody start a session to find out
                // that no session can work.
                let btf = scx_btf_support(&self.sys_root);
                // What the profile would load on THIS CPU (`auto` resolves
                // against the topology), so the idle answer matches what a
                // session started now would ask for.
                let topo = CoreTopology::detect_from(&self.sys_root);
                insert(
                    &mut m,
                    "scx_requested",
                    Value::from(cfg.scx_for(&topo).unwrap_or_default()),
                );
                insert(&mut m, "scx_state", Value::from(live.verdict().to_string()));
                let detail = if btf.blocks_loading() {
                    format!("{} — {}", live.describe(), btf.describe())
                } else {
                    live.describe()
                };
                insert(&mut m, "scx_detail", Value::from(detail));
                insert(&mut m, "scx_btf", Value::from(btf.verdict().to_string()));
                // A failure earlier this boot decides what the NEXT session
                // does, so the idle surface says so before anyone starts one.
                let held = cfg
                    .scx_for(&topo)
                    .and_then(|want| self.scx_held_back(&want));
                insert(
                    &mut m,
                    "scx_fallback",
                    Value::from(if held.is_some() { "held-back" } else { "none" }),
                );
                insert(&mut m, "scx_fallback_detail", Value::from(held.unwrap_or_default()));
                insert(&mut m, "scx_effective", Value::from(scx_effective(&live, None)));
            }
        }
        m
    }
}

fn insert(m: &mut HashMap<String, OwnedValue>, key: &str, v: Value<'_>) {
    if let Ok(owned) = v.try_to_owned() {
        m.insert(key.to_string(), owned);
    }
}

#[cfg(test)]
mod tests {
    //! The half of "enter/exit is symmetric" that lives in the daemon rather
    //! than in sysfs: the tier and the auto-switch flag.
    //!
    //! `rimed-core`'s fixture tests prove the filesystem is restored;
    //! these prove the daemon state is, including the rule that prior state is
    //! captured only on the 0 -> 1 transition. Everything runs against a
    //! `MockWriter` and a temp-dir sysfs root, so nothing real is touched.
    //!
    //! The second group proves what `rime game status` reports about IRQ
    //! steering, because status used to report the PLAN: on a machine that
    //! refuses every affinity write it said "N IRQs steered" having steered
    //! none. Those run against a fixture procfs and a writer that refuses, so
    //! the refusal is produced rather than hoped for, and no interrupt on the
    //! machine running the suite is enumerated, let alone moved.

    use std::path::{Path, PathBuf};
    use std::sync::{Arc, Mutex};

    use rimed_core::gpu::MockNvidiaSmi;
    use rimed_core::syswriter::{MockWriter, Outcome, SysWriter};
    use rimed_core::{ProfileSet, Selection};

    use super::*;
    use crate::state::{Ctx, State};
    use rimed_core::tier::Tier;
    use rimed_core::mode::ModeId;

    /// A profile whose game mode changes nothing outside the daemon: no
    /// cpuset, no IRQ steering, no NVIDIA. What is left is exactly the tier
    /// and auto-switch behaviour under test.
    const PROFILE: &str = r#"
        id = "test-game"
        kind = "device"
        [defaults]
        ac = "balanced"
        battery = "power-saver"
        [tiers.performance]
        governor = "performance"
        [tiers.balanced]
        governor = "powersave"
        [tiers.power-saver]
        governor = "powersave"
        [gamemode]
        tier = "performance"
        cpuset = "off"
        irq = "off"
        # Named, not `auto`: this fixture has no CPUs to read, and `auto` keeps
        # the kernel's scheduler on a topology it cannot read. These tests are
        # about what a session installs and releases, so they ask for lavd.
        scx = "scx_lavd"
        [gamemode.nvidia]
        enabled = false
    "#;

    fn scratch(tag: &str) -> PathBuf {
        let root = std::env::temp_dir().join(format!(
            "rimed-game-ctx-{tag}-{}-{:?}",
            std::process::id(),
            std::thread::current().id()
        ));
        std::fs::remove_dir_all(&root).ok();
        root
    }

    fn ctx(tag: &str) -> Arc<Ctx> {
        let root = scratch(tag);
        // An empty sysfs root and an empty procfs IRQ root: no fans, no CPUs,
        // no interrupts, nothing to discover.
        build_ctx(&root, PROFILE, &root.join("no-irqs"), Arc::new(MockWriter::new()))
    }

    fn build_ctx(
        root: &Path,
        profile: &str,
        proc_irq_root: &Path,
        writer: Arc<dyn SysWriter>,
    ) -> Arc<Ctx> {
        std::fs::create_dir_all(root.join("profiles")).unwrap();
        std::fs::write(root.join("profiles/test-game.toml"), profile).unwrap();

        let set = ProfileSet::load(Some(&root.join("profiles"))).unwrap();
        let selection = Selection {
            generic: "test-game".into(),
            class: None,
            device: Some("test-game".into()),
            active: "test-game".into(),
        };
        let fingerprint = rimed_core::Fingerprint::detect_from(root, root);
        Ctx::new(
            set,
            selection,
            fingerprint,
            writer,
            false,
            State {
                tier: Tier::Balanced,
                auto_switch: true,
                on_ac: true,
                travel_mode: false,
                charge_start: 0,
                charge_stop: 100,
            },
            root,
            proc_irq_root,
            root.join("proc"),
            Arc::new(MockNvidiaSmi::default()),
            root.join("state/mode"),
        )
    }

    /// [`build_ctx`] with an explicit `nvidia-smi`, for the tests that need a
    /// GPU to exist before there is anything to lock.
    fn build_ctx_smi(
        root: &Path,
        profile: &str,
        proc_irq_root: &Path,
        writer: Arc<dyn SysWriter>,
        smi: Arc<dyn rimed_core::gpu::NvidiaSmi>,
    ) -> Arc<Ctx> {
        std::fs::create_dir_all(root.join("profiles")).unwrap();
        std::fs::write(root.join("profiles/test-game.toml"), profile).unwrap();
        let set = ProfileSet::load(Some(&root.join("profiles"))).unwrap();
        let selection = Selection {
            generic: "test-game".into(),
            class: None,
            device: Some("test-game".into()),
            active: "test-game".into(),
        };
        let fingerprint = rimed_core::Fingerprint::detect_from(root, root);
        Ctx::new(
            set,
            selection,
            fingerprint,
            writer,
            false,
            State {
                tier: Tier::Balanced,
                auto_switch: true,
                on_ac: true,
                travel_mode: false,
                charge_start: 0,
                charge_stop: 100,
            },
            root,
            proc_irq_root,
            root.join("proc"),
            smi,
            root.join("state/mode"),
        )
    }

    #[test]
    fn the_effective_scheduler_never_claims_a_match_it_did_not_read() {
        use rimed_core::syswriter::ScxState;
        let req = Some("scx_lavd");
        assert_eq!(scx_effective(&ScxState::Disabled, req), "kernel");
        assert_eq!(scx_effective(&ScxState::Unsupported, req), "kernel");
        let lavd = ScxState::Enabled { ops: Some("lavd_1.1.3_x86_64_unknown_linux_gnu".into()) };
        assert_eq!(scx_effective(&lavd, req), "scx_lavd");
        let rusty = ScxState::Enabled { ops: Some("rusty".into()) };
        assert_eq!(scx_effective(&rusty, req), "rusty");
        assert_eq!(scx_effective(&ScxState::Enabled { ops: None }, req), "unknown");
    }

    #[tokio::test]
    async fn enter_holds_the_game_tier_and_exit_puts_everything_back() {
        let ctx = ctx("roundtrip");
        assert!(!ctx.game_active().await);

        ctx.game_enter(&[]).await.unwrap();
        {
            let st = ctx.state.lock().await;
            assert_eq!(
                st.tier,
                Tier::Performance,
                "the session holds the profile's game tier"
            );
            assert!(
                !st.auto_switch,
                "auto-switch must be off, or an AC transition would clobber the game tier"
            );
        }
        assert!(ctx.game_active().await);

        ctx.game_exit().await.unwrap();
        let st = ctx.state.lock().await;
        assert_eq!(st.tier, Tier::Balanced, "the tier the session interrupted comes back");
        assert!(st.auto_switch, "and so does auto-switch");
        drop(st);
        assert!(!ctx.game_active().await);
    }

    #[tokio::test]
    async fn a_second_enter_cannot_overwrite_the_recorded_prior_state() {
        let ctx = ctx("double-enter");
        ctx.game_enter(&[]).await.unwrap();
        // At this point tier == performance and auto_switch == false. A second
        // enter must NOT record those as the values to restore.
        ctx.game_enter(&[]).await.unwrap();
        ctx.game_enter(&[]).await.unwrap();

        ctx.game_exit().await.unwrap();
        let st = ctx.state.lock().await;
        assert_eq!(st.tier, Tier::Balanced);
        assert!(st.auto_switch);
    }

    #[tokio::test]
    async fn exit_without_a_session_is_a_no_op() {
        let ctx = ctx("exit-idle");
        {
            let mut st = ctx.state.lock().await;
            st.tier = Tier::Performance;
            st.auto_switch = false;
        }
        ctx.game_exit().await.unwrap();
        ctx.game_exit().await.unwrap();
        let st = ctx.state.lock().await;
        assert_eq!(st.tier, Tier::Performance, "an idle exit changes nothing");
        assert!(!st.auto_switch);
    }

    #[tokio::test]
    async fn exit_is_idempotent_after_a_real_session() {
        let ctx = ctx("exit-twice");
        ctx.game_enter(&[]).await.unwrap();
        ctx.game_exit().await.unwrap();
        {
            let mut st = ctx.state.lock().await;
            st.tier = Tier::PowerSaver; // something else moves the tier afterwards
        }
        ctx.game_exit().await.unwrap();
        let st = ctx.state.lock().await;
        assert_eq!(
            st.tier,
            Tier::PowerSaver,
            "a second exit must not re-apply the restored tier"
        );
    }

    #[tokio::test]
    async fn attach_requires_an_active_session() {
        let ctx = ctx("attach");
        assert!(ctx.game_attach(4242).await.is_err());
        ctx.game_enter(&[]).await.unwrap();
        // cpuset = "off": there is no cgroup to attach to, and saying so beats
        // pretending the PID was pinned.
        assert!(ctx.game_attach(4242).await.is_err());
        ctx.game_exit().await.unwrap();
    }

    // ── what status says about IRQ steering ─────────────────────────────────
    //
    // `rime game status` reported `plan.irqs_attempted` under the name
    // `irqs_steered`: the number of affinity writes the plan CONTAINED, printed
    // as though it had been measured. Every write is tolerated — a
    // kernel-managed MSI-X queue returns -EIO — and the applier threw the
    // outcome away, so on a machine that refused every one of them status still
    // said "N IRQs steered".

    /// A profile that really does steer interrupts: P-core cpuset, IRQ steering
    /// on, nothing else. `scx = ""` keeps a host command out of the plan and
    /// `cpuset_mems` keeps the daemon from reading the real cgroup root.
    const PROFILE_STEER: &str = r#"
        id = "test-game"
        kind = "device"
        [defaults]
        ac = "balanced"
        battery = "power-saver"
        [tiers.performance]
        governor = "performance"
        [tiers.balanced]
        governor = "powersave"
        [tiers.power-saver]
        governor = "powersave"
        [gamemode]
        tier = "performance"
        cpuset = "p-cores"
        cpuset_mems = "0"
        irq = "away-from-game"
        scx = ""
        [gamemode.nvidia]
        enabled = false
    "#;

    /// A hybrid machine with three interrupts, as sysfs and procfs present it.
    ///
    /// Two of the three are steerable: IRQ 0 is the timer, which the planner
    /// never touches. So a correct run attempts exactly 2 affinity writes, and
    /// that number being fixed by the fixture rather than by the host is what
    /// makes "landed" and "refused" comparable to it.
    fn hybrid_machine(root: &Path) -> PathBuf {
        std::fs::create_dir_all(root.join("devices/system/cpu")).unwrap();
        std::fs::write(root.join("devices/system/cpu/online"), "0-19\n").unwrap();
        std::fs::create_dir_all(root.join("devices/cpu_core")).unwrap();
        std::fs::write(root.join("devices/cpu_core/cpus"), "0-11\n").unwrap();
        std::fs::create_dir_all(root.join("devices/cpu_atom")).unwrap();
        std::fs::write(root.join("devices/cpu_atom/cpus"), "12-19\n").unwrap();

        let irq_root = root.join("proc-irq");
        for (n, handler) in [(0u32, "timer"), (16, "nvidia"), (24, "xhci_hcd")] {
            std::fs::create_dir_all(irq_root.join(n.to_string()).join(handler)).unwrap();
            std::fs::write(
                irq_root.join(n.to_string()).join("smp_affinity_list"),
                "0-19\n",
            )
            .unwrap();
        }
        irq_root
    }

    /// The machine the bug was invisible on: every affinity write comes back
    /// `-EIO`, everything else succeeds.
    ///
    /// Deliberately not a `MockWriter` option. The mock's contract is that it
    /// records the plan exactly as issued and reports success, which is what
    /// every other test in this file leans on; a mock that could also refuse
    /// would make those assertions ambiguous about which behaviour they were
    /// pinning.
    #[derive(Default)]
    struct RefusesEveryIrqWrite {
        applied: Mutex<Vec<Action>>,
    }

    impl SysWriter for RefusesEveryIrqWrite {
        fn apply(&self, action: &Action) -> anyhow::Result<Outcome> {
            self.applied.lock().unwrap().push(action.clone());
            Ok(match action {
                Action::IrqAffinity { .. } => Outcome::Refused(
                    "irq affinity: Input/output error (os error 5)".to_string(),
                ),
                _ => Outcome::Landed,
            })
        }
    }

    /// rimed killed in the middle of a game: no code of that process undoes anything. The next one (`rimed --release`
    /// from ExecStopPost=, or its next start) does, from what was recorded.
    #[tokio::test]
    async fn a_game_session_a_killed_rimed_left_behind_is_undone_by_the_next_process() {
        use rimed_core::RealWriter;
        for attached_later in [false, true] {
            let root = scratch(if attached_later { "killed-attach" } else { "killed" });
            let irq_root = hybrid_machine(&root);
            let cgroup = root.join("rime-game");
            let profile = PROFILE_STEER.replace("[gamemode]", &format!("[gamemode]\ncgroup = \"{}\"", cgroup.display()));
            let writer = || RealWriter::for_fixture(&root, root.join("run"), "/bin/false");
            let ctx = build_ctx(&root, &profile, &irq_root, Arc::new(writer()));
            let irq = |n: u32| {
                let s = std::fs::read_to_string(irq_root.join(n.to_string()).join("smp_affinity_list")).unwrap();
                s.trim().to_string()
            };
            let pid = std::process::id();
            if attached_later {
                ctx.game_enter(&[]).await.unwrap();
                assert_eq!(irq(16), "0-19", "no game yet: the interrupts have not moved");
                ctx.game_attach(pid).await.unwrap();
            } else {
                ctx.game_enter(&[pid]).await.unwrap();
            }
            assert_eq!((irq(16), irq(24)), ("12-19".into(), "12-19".into()));
            assert!(cgroup.is_dir());
            std::mem::forget(ctx);

            writer().release_leftovers();
            assert_eq!((irq(16), irq(24)), ("0-19".into(), "0-19".into()), "attached later: {attached_later}");
            assert!(!cgroup.exists());
            assert!(!root.join("run/rimed/game.json").exists());

            // Once only: a value set since is not overwritten by the next start.
            std::fs::write(irq_root.join("16/smp_affinity_list"), "3\n").unwrap();
            writer().release_leftovers();
            assert_eq!(irq(16), "3");
            std::fs::remove_dir_all(&root).ok();
        }
    }

    /// A game started while the last session is still being undone waits for that to finish. Otherwise the old exit
    /// removes the new session's cgroup and the record of how to undo it.
    #[tokio::test(flavor = "multi_thread", worker_threads = 4)]
    async fn a_game_started_during_an_exit_waits_for_it() {
        use rimed_core::RealWriter;
        use std::time::Duration;
        /// Reports the first removal of the cgroup and stays in it for a while.
        struct SlowExit(RealWriter, tokio::sync::mpsc::UnboundedSender<()>);
        impl SysWriter for SlowExit {
            fn apply(&self, a: &Action) -> anyhow::Result<Outcome> {
                if matches!(a, Action::CgroupRemove { .. }) {
                    let _ = self.1.send(());
                    std::thread::sleep(Duration::from_millis(500));
                }
                self.0.apply(a)
            }
            fn record_game_exit(&self, exit: &[Action]) {
                self.0.record_game_exit(exit)
            }
        }
        let root = scratch("overlap");
        let irq_root = hybrid_machine(&root);
        let cgroup = root.join("rime-game");
        let profile = PROFILE_STEER.replace("[gamemode]", &format!("[gamemode]\ncgroup = \"{}\"", cgroup.display()));
        let (tx, mut leaving) = tokio::sync::mpsc::unbounded_channel();
        let writer = SlowExit(RealWriter::for_fixture(&root, root.join("run"), "/bin/false"), tx);
        let ctx = build_ctx(&root, &profile, &irq_root, Arc::new(writer));

        ctx.game_enter(&[]).await.unwrap();
        let exit = tokio::spawn({
            let ctx = ctx.clone();
            async move { ctx.game_exit().await }
        });
        leaving.recv().await.unwrap();
        ctx.game_enter(&[]).await.unwrap();
        exit.await.unwrap().unwrap();

        assert!(ctx.game_active().await);
        assert_eq!(ctx.state.lock().await.tier, Tier::Performance, "the new session's tier");
        assert!(cgroup.is_dir(), "the new session's cgroup");
        assert!(root.join("run/rimed/game.json").exists(), "the new session's record");
        ctx.game_exit().await.unwrap();
        std::fs::remove_dir_all(&root).ok();
    }

    #[tokio::test]
    async fn a_session_that_ended_leaves_nothing_to_undo() {
        use rimed_core::RealWriter;
        let root = scratch("ended");
        let irq_root = hybrid_machine(&root);
        let profile =
            PROFILE_STEER.replace("[gamemode]", &format!("[gamemode]\ncgroup = \"{}\"", root.join("rime-game").display()));
        let ctx = build_ctx(
            &root,
            &profile,
            &irq_root,
            Arc::new(RealWriter::for_fixture(&root, root.join("run"), "/bin/false")),
        );
        ctx.game_enter(&[]).await.unwrap();
        assert!(root.join("run/rimed/game.json").exists());
        ctx.game_exit().await.unwrap();
        assert!(!root.join("run/rimed/game.json").exists());
        std::fs::remove_dir_all(&root).ok();
    }

    fn u32_of(m: &HashMap<String, OwnedValue>, key: &str) -> u32 {
        let v = m
            .get(key)
            .unwrap_or_else(|| panic!("status has no '{key}' key: {:?}", m.keys()));
        u32::try_from(v).unwrap_or_else(|e| panic!("'{key}' is not a u32: {e}"))
    }

    /// The `notes` array, unwrapped the way `rime game status`'s own renderer
    /// unwraps it — so the assertions below are over the lines a user reads.
    fn notes_of(m: &HashMap<String, OwnedValue>) -> Vec<String> {
        let Value::Array(a) = &**m.get("notes").expect("status has a notes key") else {
            panic!("notes is not an array");
        };
        a.iter()
            .map(|v| match v {
                Value::Str(s) => s.to_string(),
                other => format!("{other:?}"),
            })
            .collect()
    }

    #[tokio::test]
    async fn status_reports_zero_steered_when_the_machine_refuses_every_write() {
        let root = scratch("irq-refused");
        let irq_root = hybrid_machine(&root);
        let writer = Arc::new(RefusesEveryIrqWrite::default());
        let ctx = build_ctx(&root, PROFILE_STEER, &irq_root, writer.clone());

        // A game in the cpuset from the start: interrupts move at enter.
        ctx.game_enter(&[std::process::id()]).await.unwrap();
        let status = ctx.game_status().await;

        // The negative control: the plan really did contain the writes, so a
        // zero below is a refusal and not an empty plan.
        let attempted = u32_of(&status, "irqs_attempted");
        assert_eq!(
            attempted, 2,
            "the fixture's two steerable interrupts must both be attempted"
        );
        assert_eq!(
            writer
                .applied
                .lock()
                .unwrap()
                .iter()
                .filter(|a| matches!(a, Action::IrqAffinity { .. }))
                .count(),
            2,
            "and the writer must actually have been asked to perform them"
        );

        assert_eq!(
            u32_of(&status, "irqs_steered"),
            0,
            "not one write landed, so status must not claim any interrupt was steered"
        );
        assert_eq!(u32_of(&status, "irqs_refused"), 2);

        let notes = notes_of(&status);
        assert!(
            notes.iter().any(|n| n.contains("2 of 2") && n.contains("refused")),
            "status must say how many were refused: {notes:?}"
        );
        assert!(
            notes.iter().any(|n| n.contains("Input/output error")),
            "and why, when the writer knows: {notes:?}"
        );

        ctx.game_exit().await.unwrap();
        std::fs::remove_dir_all(&root).ok();
    }

    #[tokio::test]
    async fn status_reports_what_landed_when_the_machine_accepts_the_writes() {
        // The other half: the report is not hardwired to zero. Same fixture,
        // same plan, a writer that accepts — and now the count is the count.
        let root = scratch("irq-landed");
        let irq_root = hybrid_machine(&root);
        let ctx = build_ctx(&root, PROFILE_STEER, &irq_root, Arc::new(MockWriter::new()));

        // A game in the cpuset from the start: interrupts move at enter.
        ctx.game_enter(&[std::process::id()]).await.unwrap();
        let status = ctx.game_status().await;
        assert_eq!(u32_of(&status, "irqs_attempted"), 2);
        assert_eq!(u32_of(&status, "irqs_steered"), 2);
        assert_eq!(u32_of(&status, "irqs_refused"), 0);
        assert!(
            !notes_of(&status).iter().any(|n| n.contains("refused")),
            "nothing was refused, so nothing must say so"
        );

        ctx.game_exit().await.unwrap();
        std::fs::remove_dir_all(&root).ok();
    }

    #[tokio::test]
    async fn a_partial_refusal_is_reported_as_a_partial_result() {
        // The normal case on real hardware: some interrupts move, some are
        // kernel-managed and do not. Reporting either extreme would be a lie.
        #[derive(Default)]
        struct RefusesOneIrqWrite {
            seen: Mutex<usize>,
        }
        impl SysWriter for RefusesOneIrqWrite {
            fn apply(&self, action: &Action) -> anyhow::Result<Outcome> {
                if !matches!(action, Action::IrqAffinity { .. }) {
                    return Ok(Outcome::Landed);
                }
                let mut seen = self.seen.lock().unwrap();
                *seen += 1;
                Ok(if *seen == 1 {
                    Outcome::Refused("irq affinity: Input/output error (os error 5)".into())
                } else {
                    Outcome::Landed
                })
            }
        }

        let root = scratch("irq-partial");
        let irq_root = hybrid_machine(&root);
        let ctx = build_ctx(
            &root,
            PROFILE_STEER,
            &irq_root,
            Arc::new(RefusesOneIrqWrite::default()),
        );

        // A game in the cpuset from the start: interrupts move at enter.
        ctx.game_enter(&[std::process::id()]).await.unwrap();
        let status = ctx.game_status().await;
        assert_eq!(u32_of(&status, "irqs_attempted"), 2);
        assert_eq!(u32_of(&status, "irqs_steered"), 1);
        assert_eq!(u32_of(&status, "irqs_refused"), 1);
        assert!(
            notes_of(&status)
                .iter()
                .any(|n| n.contains("1 of 2") && n.contains("refused")),
            "a partial result must read as a partial result"
        );

        ctx.game_exit().await.unwrap();
        std::fs::remove_dir_all(&root).ok();
    }

    #[tokio::test]
    async fn gaming_mode_moves_interrupts_only_once_a_game_is_attached() {
        // Gaming Mode's own shape: enter with no game (`--owner-pid` only).
        // On katana that moved interrupts onto the E-cores while the game ran
        // on all 20 CPUs. Now nothing moves until a game is in the cpuset, and
        // then they move once, and come back at exit.
        let root = scratch("irq-deferred");
        let irq_root = hybrid_machine(&root);
        let writer = Arc::new(MockWriter::new());
        let ctx = build_ctx(&root, PROFILE_STEER, &irq_root, writer.clone());
        let irq_writes = |w: &MockWriter| {
            w.recorded()
                .into_iter()
                .filter(|a| matches!(a, Action::IrqAffinity { .. }))
                .count()
        };

        ctx.game_enter(&[]).await.unwrap();
        let status = ctx.game_status().await;
        assert_eq!(u32_of(&status, "irqs_attempted"), 0);
        assert_eq!(irq_writes(&writer), 0, "no game, no interrupt moved");
        assert!(
            notes_of(&status).iter().any(|n| n.starts_with("IRQ steering waits for a game")),
            "status must say why nothing moved: {:?}",
            notes_of(&status)
        );

        let pid = std::process::id();
        ctx.game_attach(pid).await.unwrap();
        let status = ctx.game_status().await;
        assert_eq!(u32_of(&status, "irqs_attempted"), 2);
        assert_eq!(u32_of(&status, "irqs_steered"), 2);
        assert_eq!(irq_writes(&writer), 2);
        let notes = notes_of(&status);
        assert!(
            !notes.iter().any(|n| n.starts_with("IRQ steering waits for a game")),
            "the waiting note is stale once they moved: {notes:?}"
        );
        assert!(
            notes.iter().any(|n| n.contains("2 of 2") && n.contains(&pid.to_string())),
            "{notes:?}"
        );

        // A second attach moves nothing again.
        ctx.game_attach(1).await.unwrap();
        assert_eq!(irq_writes(&writer), 2);

        // The VALUES, not just the count: both interrupts went to the E-cores.
        let affinity = |a: &Action| match a {
            Action::IrqAffinity { path, cpus } => Some((
                Path::new(path).parent().unwrap().to_path_buf(),
                cpus.clone(),
            )),
            _ => None,
        };
        let mut moved: Vec<_> = writer.recorded().iter().filter_map(affinity).collect();
        moved.sort();
        assert_eq!(
            moved,
            vec![
                (irq_root.join("16"), "12-19".to_string()),
                (irq_root.join("24"), "12-19".to_string()),
            ]
        );

        // Exit puts both back where they were, before the cgroup goes.
        writer.clear();
        ctx.game_exit().await.unwrap();
        let exit = writer.recorded();
        let mut restored: Vec<_> = exit.iter().filter_map(affinity).collect();
        restored.sort();
        assert_eq!(
            restored,
            vec![
                (irq_root.join("16"), "0-19".to_string()),
                (irq_root.join("24"), "0-19".to_string()),
            ],
            "exit must restore what the attach moved: {exit:?}"
        );
        let last_irq = exit.iter().rposition(|a| matches!(a, Action::IrqAffinity { .. }));
        let remove = exit.iter().position(|a| matches!(a, Action::CgroupRemove { .. }));
        assert!(last_irq < remove, "interrupts come back before the cgroup goes: {exit:?}");
        // And between the two, the attached process and everything it started since.
        let home = exit.iter().position(|a| matches!(a, Action::CgroupAttach { .. }));
        let rest = exit.iter().position(|a| matches!(a, Action::CgroupEvacuate { .. }));
        assert!(last_irq < home && home < rest && rest < remove, "{exit:?}");
        std::fs::remove_dir_all(&root).ok();
    }

    #[tokio::test]
    async fn a_refused_attach_confines_nothing_and_moves_nothing() {
        // The cgroup.procs write can be refused (the process exited, a
        // permission). The process is then NOT in the cpuset, so it must not
        // be recorded as if it were, and interrupts must not move for it.
        #[derive(Default)]
        struct RefusesAttach {
            applied: Mutex<Vec<Action>>,
        }
        impl SysWriter for RefusesAttach {
            fn apply(&self, action: &Action) -> anyhow::Result<Outcome> {
                self.applied.lock().unwrap().push(action.clone());
                Ok(match action {
                    Action::CgroupAttach { .. } => {
                        Outcome::Refused("cgroup.procs: No such process (os error 3)".into())
                    }
                    _ => Outcome::Landed,
                })
            }
        }
        let root = scratch("irq-refused-attach");
        let irq_root = hybrid_machine(&root);
        let writer = Arc::new(RefusesAttach::default());
        let ctx = build_ctx(&root, PROFILE_STEER, &irq_root, writer.clone());

        ctx.game_enter(&[]).await.unwrap();
        let err = ctx.game_attach(std::process::id()).await.unwrap_err();
        assert!(format!("{err:#}").contains("No such process"), "{err:#}");
        let status = ctx.game_status().await;
        assert_eq!(u32_of(&status, "irqs_attempted"), 0);
        assert!(
            !writer
                .applied
                .lock()
                .unwrap()
                .iter()
                .any(|a| matches!(a, Action::IrqAffinity { .. })),
            "no interrupt may move for a process that is not in the cpuset"
        );
        assert!(
            notes_of(&status).iter().any(|n| n.starts_with("IRQ steering waits for a game")),
            "still waiting: nothing entered the cpuset"
        );
        ctx.game_exit().await.unwrap();
        std::fs::remove_dir_all(&root).ok();
    }

    #[tokio::test]
    async fn the_first_attach_clears_the_waiting_note_even_with_nothing_to_move() {
        // Interrupts already on the E-cores: the attach has nothing to write,
        // and status must stop saying it is waiting.
        let root = scratch("irq-nothing-to-move");
        let irq_root = hybrid_machine(&root);
        for n in ["16", "24"] {
            std::fs::write(irq_root.join(n).join("smp_affinity_list"), "12-19\n").unwrap();
        }
        let ctx = build_ctx(&root, PROFILE_STEER, &irq_root, Arc::new(MockWriter::new()));
        ctx.game_enter(&[]).await.unwrap();
        ctx.game_attach(std::process::id()).await.unwrap();
        let notes = notes_of(&ctx.game_status().await);
        assert!(
            !notes.iter().any(|n| n.starts_with("IRQ steering waits for a game")),
            "{notes:?}"
        );
        assert!(notes.iter().any(|n| n.contains("no interrupt needed moving")), "{notes:?}");
        ctx.game_exit().await.unwrap();
        std::fs::remove_dir_all(&root).ok();
    }

    #[tokio::test]
    async fn an_attach_that_moves_interrupts_warns_about_a_running_irqbalance() {
        let root = scratch("irq-attach-irqbalance");
        let irq_root = hybrid_machine(&root);
        std::fs::create_dir_all(root.join("proc/812")).unwrap();
        std::fs::write(root.join("proc/812/comm"), "irqbalance\n").unwrap();
        let ctx = build_ctx(&root, PROFILE_STEER, &irq_root, Arc::new(MockWriter::new()));
        ctx.game_enter(&[]).await.unwrap();
        ctx.game_attach(std::process::id()).await.unwrap();
        let notes = notes_of(&ctx.game_status().await);
        assert!(notes.iter().any(|n| n.contains("irqbalance")), "{notes:?}");
        ctx.game_exit().await.unwrap();
        std::fs::remove_dir_all(&root).ok();
    }

    #[tokio::test]
    async fn status_needs_no_session_and_writes_nothing() {
        // `rime game status` must stay read-only and root-free. It reads a
        // recorded fact rather than recomputing a plan, so with no session
        // there is no IRQ number to report at all — reporting a plan's count
        // here is exactly the thing that was wrong.
        let root = scratch("irq-idle");
        let irq_root = hybrid_machine(&root);
        let ctx = build_ctx(&root, PROFILE_STEER, &irq_root, Arc::new(MockWriter::new()));

        let status = ctx.game_status().await;
        for key in ["irqs_steered", "irqs_attempted", "irqs_refused"] {
            assert!(
                !status.contains_key(key),
                "an idle machine has steered nothing; '{key}' must not be reported"
            );
        }
        assert_eq!(
            std::fs::read_to_string(irq_root.join("24/smp_affinity_list")).unwrap(),
            "0-19\n",
            "status must not have touched an interrupt"
        );
        std::fs::remove_dir_all(&root).ok();
    }

    // ── the owner watch: releasing a session nobody can stop ────────────────
    //
    // The property these hold is the one the katana 2026-09-19 run could not
    // get back (evidence §3.4): **the machine returns to its normal tier,
    // scheduler and auto-switch after its Gaming Mode session is destroyed
    // WITHOUT COOPERATION** — no trap ran, no `rime game stop`, nothing asked.
    // Not "a function was called": every one below asserts the restore
    // actually landed in the writer and in the daemon's own state.

    /// A `/proc/<pid>/stat` line in the kernel's shape (field 2 is `(comm)`).
    fn stat_line(pid: u32, starttime: u64, state: char) -> String {
        let filler: Vec<String> = (4..=21).map(|n| n.to_string()).collect();
        format!("{pid} (rime-gaming-ses) {state} {} {starttime} 0 0 0", filler.join(" "))
    }

    fn spawn_fake_owner(ctx: &Arc<Ctx>, pid: u32, starttime: u64) {
        let dir = ctx.proc_root.join(pid.to_string());
        std::fs::create_dir_all(&dir).unwrap();
        std::fs::write(dir.join("stat"), stat_line(pid, starttime, 'S')).unwrap();
    }

    fn kill_fake_owner(ctx: &Arc<Ctx>, pid: u32) {
        std::fs::remove_dir_all(ctx.proc_root.join(pid.to_string())).unwrap();
    }

    /// `ctx()` plus a handle on the writer, so the restore can be read back.
    fn ctx_with_writer(tag: &str) -> (Arc<Ctx>, Arc<MockWriter>) {
        let root = scratch(tag);
        let writer = Arc::new(MockWriter::new());
        let ctx = build_ctx(&root, PROFILE, &root.join("no-irqs"), writer.clone());
        (ctx, writer)
    }

    #[tokio::test]
    async fn an_owner_that_dies_releases_the_machine_with_nothing_cooperating() {
        let (ctx, writer) = ctx_with_writer("owner-release");
        spawn_fake_owner(&ctx, 4242, 900_100);

        ctx.game_enter_owned(&[], Some(4242)).await.unwrap();
        assert!(ctx.game_active().await);
        assert_eq!(
            u32_of(&ctx.game_status().await, "owner_pid"),
            4242,
            "status must say who is being watched"
        );
        {
            let st = ctx.state.lock().await;
            assert_eq!(st.tier, Tier::Performance);
            assert!(!st.auto_switch);
        }
        assert!(
            writer.recorded().contains(&Action::ScxSwitch { sched: "scx_lavd".into() }),
            "the session really did install the gaming scheduler"
        );
        writer.clear();

        // The session is destroyed the way a `systemctl restart greetd`
        // destroys it: the process is simply gone. No trap, no `game stop`.
        kill_fake_owner(&ctx, 4242);

        let why = ctx
            .game_release_if_owner_gone()
            .await
            .expect("a vanished owner is an answerable reading")
            .expect("and it must release");
        assert!(why.contains("/proc/4242"), "why was {why:?}");

        assert!(!ctx.game_active().await, "the session is over");
        let st = ctx.state.lock().await;
        assert_eq!(st.tier, Tier::Balanced, "the tier the session interrupted came back");
        assert!(st.auto_switch, "and so did auto-switch");
        drop(st);
        assert!(
            writer.recorded().contains(&Action::ScxStop),
            "the gaming scheduler was actually stopped, not merely planned to be"
        );
        let idle = ctx.game_status().await;
        assert!(
            !bool::try_from(idle.get("active").expect("status always reports active")).unwrap(),
            "and the status a user reads agrees with the hardware"
        );
        assert!(
            !idle.contains_key("owner_pid"),
            "an idle machine has no session, so nothing to watch and nothing to report"
        );
    }

    #[tokio::test]
    async fn a_live_owner_is_never_released() {
        // The other direction. Without this the test above passes just as well
        // for a watch that releases on every tick.
        let (ctx, writer) = ctx_with_writer("owner-alive");
        spawn_fake_owner(&ctx, 4243, 900_200);
        ctx.game_enter_owned(&[], Some(4243)).await.unwrap();
        writer.clear();

        for _ in 0..3 {
            assert_eq!(
                ctx.game_release_if_owner_gone().await.unwrap(),
                None,
                "a live owner must never be read as gone"
            );
        }
        assert!(ctx.game_active().await);
        assert!(writer.recorded().is_empty(), "a no-op tick must write nothing");
        let st = ctx.state.lock().await;
        assert_eq!(st.tier, Tier::Performance);
    }

    #[tokio::test]
    async fn a_session_with_no_owner_is_left_exactly_as_it_was() {
        // `rime game start` typed by hand, or the shell's power menu: nothing
        // is watching, and the watch must not invent a reason to stop it.
        let (ctx, _writer) = ctx_with_writer("owner-none");
        ctx.game_enter(&[]).await.unwrap();
        assert_eq!(ctx.game_owner().await, None);
        assert_eq!(ctx.game_release_if_owner_gone().await.unwrap(), None);
        assert!(ctx.game_active().await);
        assert_eq!(
            u32_of(&ctx.game_status().await, "owner_pid"),
            0,
            "an unwatched session reports owner_pid 0"
        );
    }

    #[tokio::test]
    async fn a_reused_owner_pid_is_a_release_and_not_a_reprieve() {
        let (ctx, _writer) = ctx_with_writer("owner-reused");
        spawn_fake_owner(&ctx, 4244, 900_300);
        ctx.game_enter_owned(&[], Some(4244)).await.unwrap();

        // Same number, different process.
        std::fs::write(
            ctx.proc_root.join("4244").join("stat"),
            stat_line(4244, 999_999, 'S'),
        )
        .unwrap();

        let why = ctx.game_release_if_owner_gone().await.unwrap().unwrap();
        assert!(why.contains("reused"), "why was {why:?}");
        assert!(!ctx.game_active().await);
    }

    #[tokio::test]
    async fn an_unreadable_proc_leaves_the_session_alone_and_says_so() {
        // Fail closed: an I/O error must not be able to change the machine's
        // power state.
        let (ctx, writer) = ctx_with_writer("owner-unreadable");
        spawn_fake_owner(&ctx, 4245, 900_400);
        ctx.game_enter_owned(&[], Some(4245)).await.unwrap();
        writer.clear();

        std::fs::remove_dir_all(&ctx.proc_root).unwrap();
        let err = ctx
            .game_release_if_owner_gone()
            .await
            .expect_err("an unreadable /proc is an error, not a release");
        assert!(format!("{err:#}").contains("nothing was measured"), "err was {err:#}");
        assert!(ctx.game_active().await, "the session survives an unanswerable reading");
        assert!(writer.recorded().is_empty());
    }

    #[tokio::test]
    async fn the_first_owner_of_a_session_keeps_it() {
        // The adoption rule, asserted rather than assumed. A second enter with
        // a different owner must not move the watch onto a process that did
        // not start the session.
        let (ctx, _writer) = ctx_with_writer("owner-adopt");
        spawn_fake_owner(&ctx, 4246, 900_500);
        spawn_fake_owner(&ctx, 4247, 900_600);
        ctx.game_enter_owned(&[], Some(4246)).await.unwrap();
        ctx.game_enter_owned(&[], Some(4247)).await.unwrap();
        assert_eq!(ctx.game_owner().await.unwrap().pid, 4246);

        // And a session that started WITHOUT an owner can be adopted by one,
        // which is what lets a caller add the watch after the fact.
        let (ctx2, _w2) = ctx_with_writer("owner-adopt-late");
        spawn_fake_owner(&ctx2, 4248, 900_700);
        ctx2.game_enter(&[]).await.unwrap();
        assert_eq!(ctx2.game_owner().await, None);
        ctx2.game_enter_owned(&[], Some(4248)).await.unwrap();
        assert_eq!(ctx2.game_owner().await.unwrap().pid, 4248);
    }

    // ── sched-ext, as `rime game status` now answers it ─────────────────────
    //
    // Three states, three different words, and `loaded` is reachable ONLY from
    // a kernel reading. The shipped behaviour was one word — a `notes` line
    // copied out of the plan — which said the scheduler was in force on three
    // images where `scxctl switch` had refused every call because nothing was
    // running for it to switch. The engine defect is pinned in
    // `rimed-core/src/syswriter.rs`'s `scx_tests`; these pin what the user is
    // told, which is the half nobody could see.

    /// Same as [`PROFILE_STEER`] but asking for a scheduler.
    const PROFILE_SCX: &str = r#"
        id = "test-game"
        kind = "device"
        [defaults]
        ac = "balanced"
        battery = "power-saver"
        [tiers.performance]
        governor = "performance"
        [tiers.balanced]
        governor = "powersave"
        [tiers.power-saver]
        governor = "powersave"
        [gamemode]
        tier = "performance"
        cpuset = "p-cores"
        cpuset_mems = "0"
        irq = "off"
        scx = "scx_lavd"
        [gamemode.nvidia]
        enabled = false
    "#;

    /// A writer whose `scxctl` returns `outcome` and whose kernel reads
    /// `state`. The two are set INDEPENDENTLY on purpose: that is what lets a
    /// test present a command that succeeded over a machine that did not move.
    ///
    /// The fallback is set apart from the switch for the same reason: its
    /// outcome (`fallback`) and the state it leaves the kernel in
    /// (`after_fallback`, `None` = the kernel does not move) are independent
    /// of what it said, and the state can be moved mid-session to stage an
    /// ejection. Every action is recorded so a test can count retries.
    struct ScxWriter {
        outcome: Outcome,
        fallback: Outcome,
        state: std::sync::Mutex<ScxState>,
        after_fallback: Option<ScxState>,
        reason: Option<String>,
        log: std::sync::Mutex<Vec<Action>>,
        seq: std::sync::Mutex<Option<u64>>,
    }

    impl ScxWriter {
        /// A fallback that works: it lands and the kernel reads disabled.
        fn new(outcome: Outcome, state: ScxState) -> ScxWriter {
            ScxWriter {
                outcome,
                fallback: Outcome::Landed,
                state: std::sync::Mutex::new(state),
                after_fallback: Some(ScxState::Disabled),
                reason: None,
                log: std::sync::Mutex::new(Vec::new()),
                seq: std::sync::Mutex::new(None),
            }
        }
        fn set_seq(&self, n: u64) {
            *self.seq.lock().unwrap() = Some(n);
        }
        fn count(&self, pred: fn(&Action) -> bool) -> usize {
            self.log.lock().unwrap().iter().filter(|a| pred(a)).count()
        }
        fn set_state(&self, st: ScxState) {
            *self.state.lock().unwrap() = st;
        }
    }

    /// The kernel log mark the mock hands out; `scx_kernel_reason` refuses to
    /// answer for any other, so a test proves the mark is threaded through.
    const MARK: u64 = 4242;

    impl SysWriter for ScxWriter {
        fn apply(&self, action: &Action) -> anyhow::Result<Outcome> {
            self.log.lock().unwrap().push(action.clone());
            Ok(match action {
                Action::ScxSwitch { .. } | Action::ScxStop => self.outcome.clone(),
                Action::ScxFallback => {
                    if let Some(st) = &self.after_fallback {
                        self.set_state(st.clone());
                    }
                    self.fallback.clone()
                }
                _ => Outcome::Landed,
            })
        }
        fn scx_state(&self) -> ScxState {
            self.state.lock().unwrap().clone()
        }
        fn kmsg_mark(&self) -> Option<u64> {
            Some(MARK)
        }
        fn scx_kernel_reason(&self, since: Option<u64>) -> Option<String> {
            (since == Some(MARK)).then(|| self.reason.clone()).flatten()
        }
        fn scx_enable_seq(&self) -> Option<u64> {
            *self.seq.lock().unwrap()
        }
    }

    fn is_fallback(a: &Action) -> bool {
        matches!(a, Action::ScxFallback)
    }
    fn is_switch(a: &Action) -> bool {
        matches!(a, Action::ScxSwitch { .. })
    }

    /// End the attach grace now, as SCX_ATTACH_GRACE passing would.
    async fn expire_attach_grace(ctx: &Arc<Ctx>) {
        let mut g = ctx.game.lock().await;
        let s = g.as_mut().expect("a session");
        assert!(s.scx.attach_deadline.is_some(), "a switch sets the deadline");
        s.scx.attach_deadline = Some(std::time::Instant::now());
    }

    /// What `scx_load` returns when scxctl said yes and the kernel still read
    /// `disabled` when the settle budget ran out.
    fn settle_timeout() -> Outcome {
        Outcome::Refused(format!(
            "scxctl start -s scx_lavd reported success, but sched_ext/state is still disabled \
             after 2s — {}",
            rimed_core::syswriter::SCX_NOT_ATTACHED_YET
        ))
    }

    fn lavd_1_1_4() -> ScxState {
        ScxState::Enabled {
            ops: Some("lavd_1.1.4_x86_64_unknown_linux_gnu".into()),
        }
    }

    // ── a scheduler still loading is not a failure ───────────────────────────

    #[tokio::test]
    async fn a_scheduler_slower_than_the_settle_budget_is_waited_for_and_not_stopped() {
        // The state reads `disabled` until struct_ops attach, after start-up
        // and the BPF verifier. The QEMU selftest timed scx_layered at 2.8 s:
        // longer than the 2 s settle. Entry must not stop it.
        let w = Arc::new(ScxWriter::new(settle_timeout(), ScxState::Disabled));
        w.set_seq(3);
        let ctx = scx_session("scx-slow", w.clone()).await;
        let st = ctx.game_status().await;
        assert_eq!(str_of(&st, "scx_fallback"), "none");
        assert!(
            str_of(&st, "scx_detail").contains("still waiting for it to attach"),
            "{}",
            str_of(&st, "scx_detail")
        );
        assert_eq!(w.count(is_fallback), 0, "a slow attach is not a failure");
        // It attaches before the next tick.
        w.set_state(lavd_1_1_4());
        w.set_seq(4);
        assert!(ctx.game_scx_check().await.is_none());
        assert_eq!(w.count(is_fallback), 0);
        let st = ctx.game_status().await;
        assert_eq!(str_of(&st, "scx_state"), "loaded");
        assert_eq!(str_of(&st, "scx_fallback"), "none");
        assert_eq!(str_of(&st, "scx_effective"), "scx_lavd");
        assert!(
            notes_of(&st).iter().any(|n| n.starts_with("sched-ext: loaded")),
            "the note follows the kernel: {:?}",
            notes_of(&st)
        );
        // Its first healthy count is the anchor, not a reload; a later move is.
        assert!(ctx.game_scx_check().await.is_none());
        // And nothing is held back for the next session.
        ctx.game_exit().await.unwrap();
        ctx.game_enter(&[]).await.unwrap();
        assert_eq!(str_of(&ctx.game_status().await, "scx_fallback"), "none");
        assert_eq!(w.count(is_switch), 2, "the next session tries it again");
    }

    #[tokio::test]
    async fn a_scheduler_that_attached_late_and_is_then_ejected_falls_back_at_once() {
        // Once the watch has read it attached, a `disabled` reading is an
        // ejection, and the attach grace no longer applies.
        let w = Arc::new(ScxWriter::new(settle_timeout(), ScxState::Disabled));
        let ctx = scx_session("scx-late-eject", w.clone()).await;
        w.set_state(lavd_1_1_4());
        assert!(ctx.game_scx_check().await.is_none());
        w.set_state(ScxState::Disabled);
        let fb = ctx.game_scx_check().await.expect("an ejection, inside the grace or not");
        assert_eq!(fb.when, "mid-session (ejected)");
        assert_eq!(w.count(is_fallback), 1);
    }

    #[tokio::test]
    async fn a_scheduler_that_never_attaches_falls_back_when_the_grace_runs_out() {
        // A verifier refusal logs nothing in the kernel and leaves the state
        // `disabled`: only time tells it from a slow attach.
        let w = Arc::new(ScxWriter::new(settle_timeout(), ScxState::Disabled));
        let ctx = scx_session("scx-never", w.clone()).await;
        for _ in 0..3 {
            assert!(ctx.game_scx_check().await.is_none(), "inside the grace");
        }
        assert_eq!(w.count(is_fallback), 0);
        expire_attach_grace(&ctx).await;
        let fb = ctx.game_scx_check().await.expect("the grace ran out");
        assert_eq!(fb.when, "mid-session (never came up)");
        assert!(
            fb.trigger.contains(&format!("{}s after entry", SCX_ATTACH_GRACE.as_secs())),
            "{}",
            fb.trigger
        );
        assert!(fb.verified());
        assert_eq!(w.count(is_fallback), 1);
        assert!(ctx.game_scx_check().await.is_none(), "once");
        assert_eq!(w.count(is_fallback), 1);
        // And it is held back from the next session.
        ctx.game_exit().await.unwrap();
        ctx.game_enter(&[]).await.unwrap();
        assert_eq!(str_of(&ctx.game_status().await, "scx_fallback"), "held-back");
        assert_eq!(w.count(is_switch), 1);
    }

    #[tokio::test]
    async fn a_kernel_disable_for_the_requested_scheduler_ends_the_wait_at_entry() {
        let mut w = ScxWriter::new(settle_timeout(), ScxState::Disabled);
        w.reason = Some(
            "sched_ext: BPF scheduler \"lavd_1.1.4_x86_64_unknown_linux_gnu\" disabled \
             (scx_bpf_error)"
                .into(),
        );
        let w = Arc::new(w);
        let ctx = scx_session("scx-kernel-said", w.clone()).await;
        let st = ctx.game_status().await;
        assert_eq!(str_of(&st, "scx_fallback"), "verified");
        assert!(str_of(&st, "scx_fallback_detail").contains("failed at entry"));
        assert_eq!(w.count(is_fallback), 1);
    }

    #[tokio::test]
    async fn a_switch_still_showing_the_old_scheduler_is_not_stopped() {
        // `switch` from rusty: the OLD scheduler logs an ordinary stop after
        // the mark, and root/ops reads rusty until the swap lands. Neither is
        // this scheduler failing.
        let mut w = ScxWriter::new(
            Outcome::Landed,
            ScxState::Enabled {
                ops: Some("rusty_1.1.4_x86_64_unknown_linux_gnu".into()),
            },
        );
        w.reason = Some(
            "sched_ext: BPF scheduler \"rusty_1.1.4_x86_64_unknown_linux_gnu\" disabled \
             (unregistered from user space)"
                .into(),
        );
        let w = Arc::new(w);
        let ctx = scx_session("scx-switching", w.clone()).await;
        assert_eq!(w.count(is_fallback), 0, "not at entry");
        assert!(ctx.game_scx_check().await.is_none(), "nor on the next tick");
        w.set_state(lavd_1_1_4());
        assert!(ctx.game_scx_check().await.is_none());
        assert_eq!(w.count(is_fallback), 0);
        assert_eq!(str_of(&ctx.game_status().await, "scx_effective"), "scx_lavd");
    }

    /// A session under PROFILE_SCX over `w`, entered.
    async fn scx_session(tag: &str, w: Arc<ScxWriter>) -> Arc<Ctx> {
        let root = scratch(tag);
        let irq_root = hybrid_machine(&root);
        let ctx = build_ctx(&root, PROFILE_SCX, &irq_root, w);
        ctx.game_enter(&[]).await.unwrap();
        ctx
    }

    // ── the fallback: a failed scheduler is stopped once, read back, and
    //    never retried ─────────────────────────────────────────────────────

    #[tokio::test]
    async fn a_scheduler_that_fails_to_start_falls_back_and_the_kernel_confirms_it() {
        let mut w = ScxWriter::new(
            Outcome::Refused(
                "scxctl start -s scx_lavd: Error: failed to load BPF program".into(),
            ),
            ScxState::Disabled,
        );
        w.reason = Some(
            "sched_ext: BPF scheduler \"lavd_1.1.3\" disabled (scx_bpf_error)".into(),
        );
        let w = Arc::new(w);
        let ctx = scx_session("scx-fb-start", w.clone()).await;
        let st = ctx.game_status().await;
        assert_eq!(str_of(&st, "scx_fallback"), "verified");
        assert_eq!(str_of(&st, "scx_effective"), "kernel");
        assert_eq!(str_of(&st, "scx_state"), "not loaded");
        let detail = str_of(&st, "scx_fallback_detail");
        assert!(detail.contains("failed at entry"), "{detail}");
        assert!(detail.contains("failed to load BPF program"), "{detail}");
        assert!(detail.contains("disabled (scx_bpf_error)"), "the kernel's reason: {detail}");
        assert!(detail.contains("verified"), "{detail}");
        assert_eq!(w.count(is_fallback), 1, "one stop at entry");
        // The watch must not stop it again, however often it looks.
        for _ in 0..5 {
            assert!(ctx.game_scx_check().await.is_none());
        }
        assert_eq!(w.count(is_fallback), 1, "no retry loop");
        assert_eq!(w.count(is_switch), 1, "and no second start");
    }

    #[tokio::test]
    async fn a_scheduler_ejected_and_reloaded_between_two_readings_still_falls_back() {
        let lavd = ScxState::Enabled {
            ops: Some("lavd_1.1.3_x86_64_unknown_linux_gnu".into()),
        };
        let w = ScxWriter::new(Outcome::Landed, lavd);
        w.set_seq(3);
        let w = Arc::new(w);
        let ctx = scx_session("scx-fb-reload", w.clone()).await;
        assert!(ctx.game_scx_check().await.is_none(), "same count: still the one we loaded");
        assert_eq!(w.count(is_fallback), 0);

        // The watchdog ejects it and scx_loader loads it again before the
        // next reading: the state never reads disabled, only the count moves.
        w.set_seq(4);
        let fb = ctx.game_scx_check().await.expect("a reload is an ejection");
        assert_eq!(fb.when, "mid-session (ejected and reloaded)");
        assert!(fb.trigger.contains("enable_seq 3 -> 4"), "{}", fb.trigger);
        assert!(fb.verified());
        assert_eq!(w.count(is_fallback), 1);
        assert_eq!(str_of(&ctx.game_status().await, "scx_effective"), "kernel");
        // Once per session: no second fallback, whatever the count does.
        w.set_seq(9);
        assert!(ctx.game_scx_check().await.is_none());
        assert_eq!(w.count(is_fallback), 1);
    }

    #[tokio::test]
    async fn a_scheduler_still_attaching_at_entry_is_not_taken_for_a_reload() {
        // Entry reads mid-transition, with the count from BEFORE the attach
        // completed. The first healthy reading then has count+1: that is the
        // attach finishing, not an ejection, and must not be stopped.
        let w = ScxWriter::new(Outcome::Landed, ScxState::InFlux("enabling".into()));
        w.set_seq(3);
        let w = Arc::new(w);
        let ctx = scx_session("scx-fb-attaching", w.clone()).await;
        w.set_state(ScxState::Enabled {
            ops: Some("lavd_1.1.3_x86_64_unknown_linux_gnu".into()),
        });
        w.set_seq(4);
        assert!(ctx.game_scx_check().await.is_none(), "finishing the attach is not a reload");
        assert_eq!(w.count(is_fallback), 0);
        // From that healthy reading on, a moved count IS a reload.
        w.set_seq(5);
        let fb = ctx.game_scx_check().await.expect("a later reload is an ejection");
        assert_eq!(fb.when, "mid-session (ejected and reloaded)");
        assert_eq!(w.count(is_fallback), 1);
    }

    #[tokio::test]
    async fn a_scheduler_ejected_mid_session_falls_back_once_and_the_next_session_keeps_the_kernel() {
        let mut w = ScxWriter::new(
            Outcome::Landed,
            ScxState::Enabled {
                ops: Some("lavd_1.1.3_x86_64_unknown_linux_gnu".into()),
            },
        );
        w.reason = Some(
            "sched_ext: BPF scheduler \"lavd_1.1.3_x86_64_unknown_linux_gnu\" disabled \
             (runnable task stall)"
                .into(),
        );
        let w = Arc::new(w);
        let ctx = scx_session("scx-fb-eject", w.clone()).await;
        let st = ctx.game_status().await;
        assert_eq!(str_of(&st, "scx_state"), "loaded");
        assert_eq!(str_of(&st, "scx_fallback"), "none");
        assert_eq!(str_of(&st, "scx_effective"), "scx_lavd");
        assert!(ctx.game_scx_check().await.is_none(), "a healthy scheduler is left alone");
        assert_eq!(w.count(is_fallback), 0);

        // The watchdog ejects it.
        w.set_state(ScxState::Disabled);
        let fb = ctx.game_scx_check().await.expect("an ejection must be acted on");
        assert!(fb.verified());
        assert_eq!(fb.when, "mid-session (ejected)");
        let st = ctx.game_status().await;
        assert_eq!(str_of(&st, "scx_fallback"), "verified");
        assert_eq!(str_of(&st, "scx_effective"), "kernel");
        assert_eq!(str_of(&st, "scx_state"), "not loaded");
        let detail = str_of(&st, "scx_fallback_detail");
        assert!(detail.contains("runnable task stall"), "{detail}");
        assert!(
            notes_of(&st).iter().any(|n| n.starts_with("sched-ext: not loaded")),
            "the session's note follows the kernel: {:?}",
            notes_of(&st)
        );
        assert!(ctx.game_scx_check().await.is_none());
        assert_eq!(w.count(is_fallback), 1);

        // The next session under the same profile does not try again.
        ctx.game_exit().await.unwrap();
        let idle = ctx.game_status().await;
        assert_eq!(str_of(&idle, "scx_fallback"), "held-back");
        ctx.game_enter(&[]).await.unwrap();
        let st = ctx.game_status().await;
        assert_eq!(str_of(&st, "scx_fallback"), "held-back");
        assert_eq!(str_of(&st, "scx_effective"), "kernel");
        assert!(
            str_of(&st, "scx_detail").contains("not tried this session"),
            "{}",
            str_of(&st, "scx_detail")
        );
        assert_eq!(w.count(is_switch), 1, "one attempt per boot per profile");
        assert_eq!(w.count(is_fallback), 1);
        assert!(ctx.game_scx_check().await.is_none());
    }

    #[tokio::test]
    async fn a_fallback_whose_stop_does_not_take_is_reported_unverified_and_not_retried() {
        // A scheduler that is not the one asked for, and a stop polkit refuses.
        let mut w = ScxWriter::new(
            Outcome::Landed,
            ScxState::Enabled {
                ops: Some("rusty".into()),
            },
        );
        w.fallback = Outcome::Refused("scxctl stop: Error: not authorized".into());
        w.after_fallback = None;
        let w = Arc::new(w);
        let ctx = scx_session("scx-fb-unverified", w.clone()).await;
        // Another scheduler at entry may be a switch still in flight; the
        // watch acts once the grace has run out.
        assert_eq!(w.count(is_fallback), 0, "a mismatch at entry is waited out");
        expire_attach_grace(&ctx).await;
        let fb = ctx.game_scx_check().await.expect("the grace ran out");
        assert_eq!(fb.when, "mid-session (never came up)");
        let st = ctx.game_status().await;
        assert_eq!(str_of(&st, "scx_fallback"), "unverified");
        assert_eq!(str_of(&st, "scx_effective"), "rusty");
        let detail = str_of(&st, "scx_fallback_detail");
        assert!(detail.contains("UNVERIFIED"), "{detail}");
        assert!(detail.contains("not authorized"), "{detail}");
        assert!(detail.contains("not retried"), "{detail}");
        for _ in 0..5 {
            assert!(ctx.game_scx_check().await.is_none());
        }
        assert_eq!(w.count(is_fallback), 1, "unverified is reported, not looped on");
    }

    #[tokio::test]
    async fn no_answer_from_the_kernel_is_not_a_failure_to_act_on() {
        let w = Arc::new(ScxWriter::new(
            Outcome::Landed,
            ScxState::Enabled {
                ops: Some("lavd".into()),
            },
        ));
        let ctx = scx_session("scx-fb-influx", w.clone()).await;
        w.set_state(ScxState::InFlux("disabling".into()));
        assert!(ctx.game_scx_check().await.is_none());
        w.set_state(ScxState::Unreadable("EACCES".into()));
        assert!(ctx.game_scx_check().await.is_none());
        assert_eq!(w.count(is_fallback), 0);
        // And the last definite reading stands.
        assert_eq!(str_of(&ctx.game_status().await, "scx_state"), "loaded");
    }

    fn str_of(m: &HashMap<String, OwnedValue>, key: &str) -> String {
        let v = m
            .get(key)
            .unwrap_or_else(|| panic!("status has no '{key}' key: {:?}", m.keys()));
        match &**v {
            Value::Str(s) => s.to_string(),
            other => panic!("'{key}' is not a string: {other:?}"),
        }
    }

    async fn scx_status(
        tag: &str,
        outcome: Outcome,
        state: ScxState,
    ) -> HashMap<String, OwnedValue> {
        let root = scratch(tag);
        let irq_root = hybrid_machine(&root);
        let ctx = build_ctx(
            &root,
            PROFILE_SCX,
            &irq_root,
            Arc::new(ScxWriter::new(outcome, state)),
        );
        ctx.game_enter(&[]).await.unwrap();
        ctx.game_status().await
    }

    #[tokio::test]
    async fn status_says_loaded_only_when_the_kernel_says_a_scheduler_is_attached() {
        let st = scx_status(
            "scx-loaded",
            Outcome::Landed,
            ScxState::Enabled {
                ops: Some("lavd".into()),
            },
        )
        .await;
        assert_eq!(str_of(&st, "scx_state"), "loaded");
        assert_eq!(str_of(&st, "scx_requested"), "scx_lavd");
        let detail = str_of(&st, "scx_detail");
        assert!(
            detail.contains("root/ops reads 'lavd'"),
            "the detail must quote what was read, not what was asked: {detail}"
        );
        assert!(
            !detail.contains("not the scheduler that was asked for"),
            "`lavd` IS scx_lavd — the struct_ops name drops the prefix: {detail}"
        );
        assert!(
            notes_of(&st).iter().any(|n| n.starts_with("sched-ext: loaded")),
            "{:?}",
            notes_of(&st)
        );
    }

    #[tokio::test]
    async fn a_live_session_shows_the_measurement_and_not_the_intent_beside_it() {
        // The plan's sched-ext note points at `scx_state` for the answer. Once
        // there IS an answer, keeping both leaves a user reading a pointer to
        // the line directly beneath it — and, worse, reading a sentence about
        // what was ASKED for next to one about what happened, which is exactly
        // the pair this unit spent its time separating.
        let st = scx_status(
            "scx-one-note",
            Outcome::Landed,
            ScxState::Enabled {
                ops: Some("lavd".into()),
            },
        )
        .await;
        let sched: Vec<String> = notes_of(&st)
            .into_iter()
            .filter(|n| n.starts_with("sched-ext:"))
            .collect();
        assert_eq!(
            sched.len(),
            1,
            "exactly one sched-ext line in a live session: {sched:?}"
        );
        assert!(
            sched[0].starts_with("sched-ext: loaded"),
            "and it is the measured one, not the plan's: {}",
            sched[0]
        );
        assert!(
            !sched[0].contains("ASKS"),
            "the intent must not survive into a session that has an answer: {}",
            sched[0]
        );
    }

    #[tokio::test]
    async fn status_says_not_loaded_when_scxctl_refused() {
        // The katana case, in the shape the journal recorded it.
        let st = scx_status(
            "scx-refused",
            Outcome::Refused(
                "scxctl start -s scx_lavd: error: no scx scheduler running".into(),
            ),
            ScxState::Disabled,
        )
        .await;
        assert_eq!(str_of(&st, "scx_state"), "not loaded");
        let detail = str_of(&st, "scx_detail");
        assert!(detail.contains("scxctl refused"), "{detail}");
        assert!(
            detail.contains("disabled"),
            "and it must carry the kernel's own reading too: {detail}"
        );
        let notes = notes_of(&st);
        assert!(
            !notes.iter().any(|n| n.contains("sched-ext: loaded")),
            "nothing may report a refused switch as loaded: {notes:?}"
        );
    }

    #[tokio::test]
    async fn a_command_that_said_yes_over_a_kernel_that_says_disabled_is_not_loaded() {
        // The collapse itself, at the status layer: `scxctl` exited 0 and
        // nothing attached. If this ever reads `loaded` again, the defect is
        // back regardless of which verb the engine sends.
        let st = scx_status("scx-lied", Outcome::Landed, ScxState::Disabled).await;
        assert_eq!(
            str_of(&st, "scx_state"),
            "not loaded",
            "a command's exit code is a fact about the command, not about the kernel"
        );
    }

    #[tokio::test]
    async fn status_says_unknown_when_the_machine_could_not_be_read() {
        // The third answer. Neither a pass nor a failure — and it must not be
        // rounded to either, which is what the whole program calls
        // "permission denied is not absence".
        let st = scx_status(
            "scx-unknown",
            Outcome::Unknown("could not be confirmed".into()),
            ScxState::Unreadable("/sys/kernel/sched_ext/state: EACCES".into()),
        )
        .await;
        assert_eq!(str_of(&st, "scx_state"), "unknown");
        let detail = str_of(&st, "scx_detail");
        assert!(detail.contains("EACCES"), "{detail}");
    }

    #[tokio::test]
    async fn a_kernel_without_sched_ext_is_not_loaded_rather_than_unknown() {
        // "No scheduler can attach here" is a definite answer and reads as
        // one. Only an unreadable machine is unknown.
        let st = scx_status(
            "scx-unsupported",
            Outcome::Refused("scxctl: this kernel has no sched_ext support".into()),
            ScxState::Unsupported,
        )
        .await;
        assert_eq!(str_of(&st, "scx_state"), "not loaded");
        assert!(str_of(&st, "scx_detail").contains("CONFIG_SCHED_CLASS_EXT"));
    }

    #[tokio::test]
    async fn a_scheduler_that_is_not_the_one_asked_for_is_stopped_and_says_so() {
        // Before the fallback this was reported and left running. A scheduler
        // the profile did not ask for is not the one this session was for, so
        // it is now treated like any other failure: stopped once, read back.
        // Not at entry, though: a `switch` reads the old scheduler until the
        // swap lands, so entry leaves it to the watch and its grace.
        let w = Arc::new(ScxWriter::new(
            Outcome::Landed,
            ScxState::Enabled {
                ops: Some("rusty".into()),
            },
        ));
        let ctx = scx_session("scx-wrong", w.clone()).await;
        assert!(ctx.game_scx_check().await.is_none(), "still inside the grace");
        assert_eq!(w.count(is_fallback), 0);
        expire_attach_grace(&ctx).await;
        assert!(ctx.game_scx_check().await.is_some());
        let st = ctx.game_status().await;
        assert_eq!(str_of(&st, "scx_state"), "not loaded");
        assert_eq!(str_of(&st, "scx_fallback"), "verified");
        assert!(
            str_of(&st, "scx_detail").contains("root/ops reads 'rusty'"),
            "the disagreement has to stay visible: {}",
            str_of(&st, "scx_detail")
        );
    }

    #[tokio::test]
    async fn a_profile_that_asks_for_no_scheduler_claims_nothing() {
        // `scx = ""` must produce neither a claim nor a complaint.
        let root = scratch("scx-none");
        let irq_root = hybrid_machine(&root);
        let ctx = build_ctx(&root, PROFILE_STEER, &irq_root, Arc::new(MockWriter::new()));
        ctx.game_enter(&[]).await.unwrap();
        let st = ctx.game_status().await;
        assert_eq!(str_of(&st, "scx_state"), "not requested");
        assert_eq!(str_of(&st, "scx_requested"), "");
        assert!(
            !notes_of(&st).iter().any(|n| n.contains("sched-ext")),
            "a profile that asks for nothing must not mention it: {:?}",
            notes_of(&st)
        );
    }

    // ── P1-043: whether this KERNEL can take a scheduler at all ─────────────
    //
    // `scx_state : not loaded` was the round-before's fix and it is honest.
    // It is also, on every Rime image to date, permanent — 22 sched-ext kfuncs
    // in the shipped kernel's BTF carry the verifier's implicit
    // `struct bpf_prog_aux *` argument and libbpf rejects every scheduler with
    // `func_proto incompatible with vmlinux`. These rows are about the
    // difference between "nothing attached this time" and "nothing can ever
    // attach here", which is the difference between a bug report and a wait.

    /// A hand-rolled BTF blob carrying one `scx_bpf_*` kfunc, with or without
    /// the verifier's implicit trailing `struct bpf_prog_aux *`.
    ///
    /// Written out by hand rather than reusing `rimed-core`'s test builder
    /// (which is `#[cfg(test)]` and so invisible from here) and rather than
    /// checking in a 6.6 MB real `vmlinux` BTF. It is the file the probe
    /// reads, so these rows exercise the parser and the plumbing together.
    fn btf_blob(kfunc: &str, with_aux: bool) -> Vec<u8> {
        let mut strings: Vec<u8> = vec![0];
        let intern = |s: &str, strings: &mut Vec<u8>| -> u32 {
            let off = strings.len() as u32;
            strings.extend_from_slice(s.as_bytes());
            strings.push(0);
            off
        };
        let n_u64 = intern("u64", &mut strings);
        let n_aux = intern("bpf_prog_aux", &mut strings);
        let n_arg = intern("dsq_id", &mut strings);
        let n_impl = intern("aux", &mut strings);
        let n_fn = intern(kfunc, &mut strings);

        let mut types: Vec<u8> = Vec::new();
        let mut rec = |name_off: u32, kind: u32, vlen: u32, sot: u32, tail: &[u8]| {
            let info = (kind << 24) | (vlen & 0xffff);
            types.extend_from_slice(&name_off.to_le_bytes());
            types.extend_from_slice(&info.to_le_bytes());
            types.extend_from_slice(&sot.to_le_bytes());
            types.extend_from_slice(tail);
        };
        rec(n_u64, 1, 0, 8, &0u32.to_le_bytes()); // 1: INT u64
        rec(n_aux, 4, 0, 0, &[]); // 2: STRUCT bpf_prog_aux
        rec(0, 2, 0, 2, &[]); // 3: PTR -> 2
        let mut params: Vec<u8> = Vec::new();
        params.extend_from_slice(&n_arg.to_le_bytes());
        params.extend_from_slice(&1u32.to_le_bytes());
        let mut vlen = 1;
        if with_aux {
            params.extend_from_slice(&n_impl.to_le_bytes());
            params.extend_from_slice(&3u32.to_le_bytes());
            vlen = 2;
        }
        rec(0, 13, vlen, 1, &params); // 4: FUNC_PROTO
        rec(n_fn, 12, 1, 4, &[]); // 5: FUNC

        let hdr_len: u32 = 24;
        let type_len = types.len() as u32;
        let str_len = strings.len() as u32;
        let mut out = Vec::new();
        out.extend_from_slice(&0xeb9fu16.to_le_bytes());
        out.push(1);
        out.push(0);
        out.extend_from_slice(&hdr_len.to_le_bytes());
        out.extend_from_slice(&0u32.to_le_bytes()); // type_off
        out.extend_from_slice(&type_len.to_le_bytes());
        out.extend_from_slice(&type_len.to_le_bytes()); // str_off
        out.extend_from_slice(&str_len.to_le_bytes());
        out.extend_from_slice(&types);
        out.extend_from_slice(&strings);
        out
    }

    /// [`scx_status`], with a `/sys/kernel/btf/vmlinux` under the same root.
    async fn scx_status_with_btf(
        tag: &str,
        outcome: Outcome,
        state: ScxState,
        btf: Option<Vec<u8>>,
    ) -> HashMap<String, OwnedValue> {
        let root = scratch(tag);
        if let Some(bytes) = btf {
            let d = root.join("kernel/btf");
            std::fs::create_dir_all(&d).unwrap();
            std::fs::write(d.join("vmlinux"), bytes).unwrap();
        }
        let irq_root = hybrid_machine(&root);
        let ctx = build_ctx(
            &root,
            PROFILE_SCX,
            &irq_root,
            Arc::new(ScxWriter::new(outcome, state)),
        );
        ctx.game_enter(&[]).await.unwrap();
        ctx.game_status().await
    }

    #[tokio::test]
    async fn a_kernel_whose_btf_refuses_every_scheduler_says_which_kind_of_not_loaded() {
        let st = scx_status_with_btf(
            "scx-btf-broken",
            Outcome::Refused(
                "scxctl start -s scx_lavd reported success, but sched_ext/state is still \
                 disabled after 2s — no scheduler attached"
                    .into(),
            ),
            ScxState::Disabled,
            Some(btf_blob("scx_bpf_create_dsq", true)),
        )
        .await;
        assert_eq!(str_of(&st, "scx_state"), "not loaded");
        assert_eq!(str_of(&st, "scx_btf"), "implicit-args");
        let detail = str_of(&st, "scx_detail");
        assert!(
            detail.contains("scx_bpf_create_dsq"),
            "the kfunc has to be named — it is the string a reader matches \
             against scx_loader's own journal line: {detail}"
        );
        assert!(
            detail.contains("bpf_prog_aux"),
            "and the argument that should not be there: {detail}"
        );
        assert!(
            detail.contains("NO sched-ext scheduler can load"),
            "a user has to be able to tell this apart from a transient failure: {detail}"
        );
        // Both halves survive: the kernel clause is added, never substituted.
        assert!(
            detail.contains("sched_ext/state is disabled"),
            "the sysfs reading must still be there: {detail}"
        );
    }

    #[tokio::test]
    async fn a_kernel_whose_btf_is_fine_gets_no_kernel_clause() {
        // The other direction, and the one that makes the row above mean
        // something: the SAME refusal over a good BTF must not acquire a
        // sentence blaming the kernel.
        let st = scx_status_with_btf(
            "scx-btf-ok",
            Outcome::Refused("scxctl start -s scx_lavd: no such scheduler".into()),
            ScxState::Disabled,
            Some(btf_blob("scx_bpf_create_dsq", false)),
        )
        .await;
        assert_eq!(str_of(&st, "scx_state"), "not loaded");
        assert_eq!(str_of(&st, "scx_btf"), "ok");
        let detail = str_of(&st, "scx_detail");
        assert!(
            !detail.contains("bpf_prog_aux"),
            "nothing is wrong with this kernel's BTF: {detail}"
        );
        assert!(
            !detail.contains("NO sched-ext scheduler can load"),
            "and saying so here would be the defect this probe exists to avoid: {detail}"
        );
        // The clause must be ABSENT, not merely harmless. Asserting only on
        // the alarming words let a mutation that appends the BTF sentence
        // unconditionally pass the whole suite, because the `Usable` sentence
        // contains none of them — a gate that runs and inspects nothing, in
        // this unit's own work.
        assert!(
            !detail.contains("kernel BTF"),
            "a kernel with nothing wrong with it earns no clause at all: {detail}"
        );
    }

    #[tokio::test]
    async fn a_btf_that_could_not_be_read_blames_nothing() {
        // A probe that cannot see is not a probe that saw a broken kernel.
        // `absent` is reported, and no reason is attached to `scx_detail`.
        let st = scx_status_with_btf(
            "scx-btf-absent",
            Outcome::Refused("scxctl start -s scx_lavd: refused".into()),
            ScxState::Disabled,
            None,
        )
        .await;
        assert_eq!(str_of(&st, "scx_btf"), "absent");
        let detail = str_of(&st, "scx_detail");
        assert!(!detail.contains("bpf_prog_aux"), "{detail}");
        assert!(
            !detail.contains("kernel BTF"),
            "a probe that could not look has nothing to add to the sentence: {detail}"
        );
    }

    #[tokio::test]
    async fn a_loaded_scheduler_is_not_argued_with() {
        // If the kernel says a scheduler IS attached, the BTF is evidently
        // adequate whatever the probe thinks, and the clause would be noise on
        // the one line a user reads. `scx_btf` still reports the reading, so
        // the disagreement is visible rather than swallowed.
        let st = scx_status_with_btf(
            "scx-btf-loaded",
            Outcome::Landed,
            ScxState::Enabled {
                ops: Some("lavd".into()),
            },
            Some(btf_blob("scx_bpf_create_dsq", true)),
        )
        .await;
        assert_eq!(str_of(&st, "scx_state"), "loaded");
        assert_eq!(str_of(&st, "scx_btf"), "implicit-args");
        assert!(
            !str_of(&st, "scx_detail").contains("NO sched-ext scheduler can load"),
            "{}",
            str_of(&st, "scx_detail")
        );
    }

    #[tokio::test]
    async fn the_idle_surface_answers_before_anybody_starts_a_session() {
        // The reading a person takes first, and the one §6.8 of the run-book
        // opens with. Making somebody start Gaming Mode to discover that no
        // Gaming Mode session can work is the wrong order.
        let root = scratch("scx-btf-idle");
        let d = root.join("kernel/btf");
        std::fs::create_dir_all(&d).unwrap();
        std::fs::write(d.join("vmlinux"), btf_blob("scx_bpf_create_dsq", true)).unwrap();
        let irq_root = hybrid_machine(&root);
        let ctx = build_ctx(&root, PROFILE_SCX, &irq_root, Arc::new(MockWriter::new()));
        // No `game_enter`: this is the idle branch of `game_status`.
        let st = ctx.game_status().await;
        assert_eq!(str_of(&st, "scx_requested"), "scx_lavd");
        assert_eq!(str_of(&st, "scx_btf"), "implicit-args");
        let detail = str_of(&st, "scx_detail");
        assert!(
            detail.contains("scx_bpf_create_dsq") && detail.contains("NO sched-ext scheduler"),
            "the idle surface has to carry the reason too: {detail}"
        );
    }

    #[tokio::test]
    async fn the_idle_surface_does_not_invent_a_reason_on_a_good_kernel() {
        // Same row with the argument stripped. Without this pair the one above
        // would pass against a status line that said this on every machine.
        let root = scratch("scx-btf-idle-ok");
        let d = root.join("kernel/btf");
        std::fs::create_dir_all(&d).unwrap();
        std::fs::write(d.join("vmlinux"), btf_blob("scx_bpf_create_dsq", false)).unwrap();
        let irq_root = hybrid_machine(&root);
        let ctx = build_ctx(&root, PROFILE_SCX, &irq_root, Arc::new(MockWriter::new()));
        let st = ctx.game_status().await;
        assert_eq!(str_of(&st, "scx_btf"), "ok");
        let detail = str_of(&st, "scx_detail");
        assert!(!detail.contains("NO sched-ext scheduler"), "{detail}");
        assert!(
            !detail.contains("kernel BTF"),
            "the idle surface earns no clause on a kernel with nothing wrong: {detail}"
        );
    }

    #[tokio::test]
    async fn a_plan_applied_through_the_recording_mock_is_unknown_and_never_loaded() {
        // The mock records intentions and touches nothing, so it cannot say a
        // scheduler is attached. This is the guard against the whole class
        // coming back through a convenience default: if `MockWriter` ever
        // starts answering `Disabled` or `Enabled`, every test in the suite
        // would silently start asserting against a fiction.
        let root = scratch("scx-mock");
        let irq_root = hybrid_machine(&root);
        let ctx = build_ctx(&root, PROFILE_SCX, &irq_root, Arc::new(MockWriter::new()));
        ctx.game_enter(&[]).await.unwrap();
        let st = ctx.game_status().await;
        assert_eq!(
            str_of(&st, "scx_state"),
            "unknown",
            "a recorded intention is not a scheduler"
        );
    }

    #[tokio::test]
    async fn gpus_locked_reports_what_nvidia_smi_accepted_and_not_what_was_planned() {
        // The sibling defect, found by looking for the same shape: this key
        // was `plan.gpus_locked.clone()`, so a GPU whose clock lock nvidia-smi
        // rejected was still listed as locked.
        let root = scratch("gpu-refused");
        let irq_root = hybrid_machine(&root);

        struct RefusesEveryGpuLock;
        impl SysWriter for RefusesEveryGpuLock {
            fn apply(&self, action: &Action) -> anyhow::Result<Outcome> {
                Ok(match action {
                    Action::NvidiaLockGraphics { .. } | Action::NvidiaLockMemory { .. } => {
                        Outcome::Refused("nvidia-smi: exit status: 3 — Not Supported".into())
                    }
                    _ => Outcome::Landed,
                })
            }
        }

        let profile = PROFILE_SCX
            .replace("scx = \"scx_lavd\"", "scx = \"\"")
            .replace(
                "[gamemode.nvidia]\n        enabled = false",
                "[gamemode.nvidia]\n        enabled = true\n        \
                 graphics_clock = [1200, 1620]\n        memory_clock = [6000, 7000]",
            );
        // One GPU that nvidia-smi reports and whose maxima let both clock
        // locks resolve, so the plan really does contain two lock actions for
        // the writer to refuse.
        let smi = MockNvidiaSmi {
            available: true,
            gpus: vec![rimed_core::gpu::NvidiaGpu {
                index: 0,
                name: "NVIDIA GeForce RTX 3070 Laptop GPU".into(),
                max_graphics_mhz: Some(1620),
                max_memory_mhz: Some(7001),
                persistence: Some(false),
            }],
            ..Default::default()
        };
        let ctx = build_ctx_smi(
            &root,
            &profile,
            &irq_root,
            Arc::new(RefusesEveryGpuLock),
            Arc::new(smi),
        );
        ctx.game_enter(&[]).await.unwrap();
        let st = ctx.game_status().await;

        let attempted = u32_list_of(&st, "gpus_lock_attempted");
        let locked = u32_list_of(&st, "gpus_locked");
        assert!(
            !attempted.is_empty(),
            "the fixture must actually plan a lock, or this asserts nothing: {st:?}"
        );
        assert!(
            locked.is_empty(),
            "every lock was refused, so no GPU is locked — got {locked:?}"
        );
        assert!(
            notes_of(&st).iter().any(|n| n.contains("Not Supported")),
            "and status must say why: {:?}",
            notes_of(&st)
        );
    }

    fn u32_list_of(m: &HashMap<String, OwnedValue>, key: &str) -> Vec<u32> {
        let v = m
            .get(key)
            .unwrap_or_else(|| panic!("status has no '{key}' key: {:?}", m.keys()));
        let Value::Array(a) = &**v else {
            panic!("'{key}' is not an array");
        };
        a.iter()
            .map(|x| u32::try_from(x.try_clone().unwrap()).unwrap())
            .collect()
    }

    // ── a held mode: the daily/gaming switch survives restarts ─────────────
    //
    // katana, 2026-10-10: "Gaming" in Settings went back to Daily at every
    // boot, because rimed kept nothing. These pin the three halves of the fix:
    // the start-up restore, the refusal a stray `rime game stop` now meets, and
    // the owner a held session must never adopt.

    #[tokio::test]
    async fn a_held_gaming_mode_is_back_after_a_restart() {
        let (ctx, writer) = ctx_with_writer("held-restore");
        std::fs::create_dir_all(ctx.mode_file.parent().unwrap()).unwrap();
        std::fs::write(&ctx.mode_file, "gaming\n").unwrap();

        // What main.rs does at start-up, after the profile defaults.
        assert_eq!(ctx.restore_held().await, Some(ModeId::Gaming));
        assert!(ctx.game_active().await, "game mode is on again");
        {
            let st = ctx.state.lock().await;
            assert_eq!(st.tier, Tier::Performance, "the tier is pinned again");
            assert!(!st.auto_switch, "auto-switch stays off, as Gaming wants it");
        }
        assert!(writer.recorded().contains(&Action::ScxSwitch { sched: "scx_lavd".into() }));
        let game_active = ctx.game_active().await;
        let (tier, auto_switch) = {
            let st = ctx.state.lock().await;
            (st.tier, st.auto_switch)
        };
        let state = rimed_core::mode::ModeState { tier, auto_switch, game_active };
        assert!(
            rimed_core::mode::identify(&state).exact.contains(&ModeId::Gaming),
            "`rime mode status` must read Gaming, not custom"
        );
    }

    #[tokio::test]
    async fn nothing_held_starts_exactly_as_before() {
        let (ctx, writer) = ctx_with_writer("held-none");
        assert_eq!(ctx.restore_held().await, None);
        assert!(!ctx.game_active().await);
        assert!(writer.recorded().is_empty(), "no file, no write: {:?}", writer.recorded());
        // A file that names no mode is the same as none.
        std::fs::create_dir_all(ctx.mode_file.parent().unwrap()).unwrap();
        std::fs::write(&ctx.mode_file, "turbo").unwrap();
        assert_eq!(ctx.restore_held().await, None);
        assert!(!ctx.game_active().await);
    }

    #[tokio::test]
    async fn a_stray_game_stop_cannot_end_a_held_gaming_mode() {
        let (ctx, _w) = ctx_with_writer("held-refuse");
        ctx.set_held(Some(ModeId::Gaming)).await.unwrap();
        ctx.game_enter(&[]).await.unwrap();
        let why = ctx
            .game_stop_refusal()
            .await
            .expect("gamemode.ini's end= hook must be refused while Gaming is held");
        assert!(why.contains("rime mode set daily"), "the refusal names the way out: {why}");

        // Choosing Everyday releases the hold first; then the stop goes ahead.
        ctx.set_held(Some(ModeId::Daily)).await.unwrap();
        assert!(!ctx.mode_file.exists(), "Everyday leaves nothing on disk");
        assert_eq!(ctx.game_stop_refusal().await, None);
        ctx.game_exit().await.unwrap();
        assert!(!ctx.game_active().await);

        // A mode that does not keep game mode on refuses nothing.
        ctx.set_held(Some(ModeId::Development)).await.unwrap();
        ctx.game_enter(&[]).await.unwrap();
        assert_eq!(ctx.game_stop_refusal().await, None);
        assert_eq!(
            std::fs::read_to_string(&ctx.mode_file).unwrap(),
            "development\n"
        );
    }

    #[tokio::test]
    async fn gaming_mode_ending_does_not_release_a_held_session() {
        let (ctx, _w) = ctx_with_writer("held-owner");
        std::fs::create_dir_all(ctx.mode_file.parent().unwrap()).unwrap();
        std::fs::write(&ctx.mode_file, "gaming\n").unwrap();
        ctx.restore_held().await;

        // Gaming Mode starts on top: `rime game start --owner-pid $$`.
        spawn_fake_owner(&ctx, 4250, 900_500);
        ctx.game_enter_owned(&[], Some(4250)).await.unwrap();
        assert_eq!(
            u32_of(&ctx.game_status().await, "owner_pid"),
            0,
            "a held session is nobody's to end"
        );
        kill_fake_owner(&ctx, 4250);
        assert_eq!(ctx.game_release_if_owner_gone().await.unwrap(), None);
        assert!(ctx.game_active().await, "Gaming Mode exiting left Gaming on");
    }
}
