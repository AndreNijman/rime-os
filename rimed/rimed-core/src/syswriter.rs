//! The one and only path from an [`Action`] to a real hardware effect.
//!
//! `rimed-core` never writes sysfs or spawns a process directly; it emits
//! [`Action`]s and hands them to a [`SysWriter`]. Production uses
//! [`RealWriter`] (which also honours dry-run); tests use [`MockWriter`], which
//! records intended actions and touches nothing. This is what lets every logic
//! path be unit-tested without writing real sysfs.

use std::path::{Path, PathBuf};
use std::sync::Mutex;

use anyhow::Result;

use crate::leftover::{self, HeldCpuLimits};
use crate::tier::{Action, MinFreq};

/// What applying one [`Action`] actually did to the machine.
///
/// This exists because `Ok(())` was not enough to tell the truth with. Most of
/// what this writer touches is *tolerated* — a kernel-managed interrupt refuses
/// an affinity write with `-EIO`, a driver refuses an EPP write while the
/// performance governor is selected — and tolerating a refusal is right: it
/// must never abort the rest of a plan, least of all a restore plan. But
/// tolerating it and *reporting success for it* are different things, and the
/// second is what let `rime game status` say "12 IRQs steered" on a machine
/// that had steered none.
///
/// ── The rule for actions that drive more than one write ─────────────────────
///
/// Only [`Action::IrqAffinity`] is one action to exactly one write. `Governor`
/// fans out across every cpufreq policy, `CgroupEnsure` writes `cpuset.mems`
/// and `cpuset.cpus`, `FanSafeRestore` walks a ladder until a rung sticks. For
/// all of those the outcome is **any-landed**: `Landed` means at least one
/// write reached the machine. That is the honest reading for a ladder (one
/// rung landing is the whole point) and the only defensible one for a fan-out
/// without inventing a per-write count no caller asked for.
///
/// So a count derived from these is only a measurement for the 1:1 action.
/// Anything wanting a per-write count of a fan-out action has to plan one
/// action per write first.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Outcome {
    /// The value reached the machine — or would have, under dry-run.
    Landed,
    /// Nothing reached the machine. Carries the reason, in the same words the
    /// skip was logged with, so a caller can report *why* rather than only
    /// that something did not happen.
    Refused(String),
    /// The action was issued and the machine could not be read back to say
    /// whether it took.
    ///
    /// The third answer, and it exists because two were not enough. A failed
    /// call, an absent feature and an unchecked assumption are three different
    /// facts, and this crate has now collapsed them into one cheerful one
    /// often enough to name the class: see the `Landed` docs below, and the
    /// sched-ext switch that reported a scheduler it had never loaded.
    ///
    /// `Unknown` is NOT a success: [`Outcome::landed`] is false for it, so
    /// nothing that counts landings counts one. It is also not a refusal —
    /// reporting it as one would assert the opposite falsehood.
    Unknown(String),
}

impl Outcome {
    /// True when the action had an effect. Named rather than matched inline
    /// because the fan restore ladder branches on it three times.
    ///
    /// False for [`Outcome::Unknown`], deliberately: "I could not tell" must
    /// never be counted as a landing.
    pub fn landed(&self) -> bool {
        matches!(self, Outcome::Landed)
    }

    /// The reason carried by a non-landing outcome, if any.
    pub fn reason(&self) -> Option<&str> {
        match self {
            Outcome::Landed => None,
            Outcome::Refused(why) | Outcome::Unknown(why) => Some(why),
        }
    }
}

/// What sched-ext looks like to the KERNEL right now — read from sysfs, never
/// inferred from what a command said it did.
///
/// This is the trichotomy `rime game status` was missing. `scxctl` exiting 0
/// is a statement about `scxctl`; whether a BPF scheduler is attached is a
/// statement about the kernel, and only the second one is the thing Gaming
/// Mode claims.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ScxState {
    /// A BPF scheduler is attached. `ops` is the `struct_ops` name the kernel
    /// publishes at `root/ops`, when it publishes one.
    ///
    /// **`ops` is not the scheduler's command name.** The kernel prints the
    /// struct_ops name, which drops the `scx_` prefix: `scx_lavd` attaches as
    /// `lavd`, `scx_rusty` as `rusty`. Anything comparing the two has to
    /// account for that or it will report a working scheduler as a failure.
    Enabled { ops: Option<String> },
    /// sched_ext exists in this kernel and nothing is attached.
    Disabled,
    /// Mid-transition (`enabling`, `disabling`) or a word this code does not
    /// know. Carries the string verbatim rather than rounding it to one of the
    /// two states it is not.
    InFlux(String),
    /// `CONFIG_SCHED_CLASS_EXT` is not in this kernel. A definite "no
    /// scheduler, and none is possible" — not an unknown.
    Unsupported,
    /// `/sys/kernel/sched_ext` is there and the read failed. NOT absence: a
    /// refused read is its own answer, and this program has mistaken one for
    /// the other about fourteen times.
    Unreadable(String),
}

impl ScxState {
    /// One word for a status surface: `loaded`, `not loaded` or `unknown`.
    pub fn verdict(&self) -> &'static str {
        match self {
            ScxState::Enabled { .. } => "loaded",
            ScxState::Disabled | ScxState::Unsupported => "not loaded",
            ScxState::InFlux(_) | ScxState::Unreadable(_) => "unknown",
        }
    }

    /// A sentence saying what was actually read, and from where.
    pub fn describe(&self) -> String {
        match self {
            ScxState::Enabled { ops: Some(o) } => {
                format!("sched_ext/state is enabled, root/ops reads '{o}'")
            }
            ScxState::Enabled { ops: None } => {
                "sched_ext/state is enabled; this kernel publishes no root/ops, \
                 so WHICH scheduler is attached cannot be read here"
                    .to_string()
            }
            ScxState::Disabled => "sched_ext/state is disabled — nothing is attached".to_string(),
            ScxState::InFlux(s) => {
                format!("sched_ext/state reads '{s}' — mid-transition, so this is not an answer yet")
            }
            ScxState::Unsupported => {
                "this kernel has no sched_ext (CONFIG_SCHED_CLASS_EXT) — no scheduler can attach"
                    .to_string()
            }
            ScxState::Unreadable(why) => {
                format!("sched_ext is present and could not be read: {why}")
            }
        }
    }
}

/// Read [`ScxState`] out of a sysfs root (`/sys`, or a fixture).
///
/// Rooted rather than hardcoded so all five answers are reachable headlessly.
/// The old code hardcoded `/sys/kernel/sched_ext` even on a writer built with
/// an explicit `sys_root`, which meant the only machine that could exercise
/// this path was the one running the tests.
pub fn read_scx_state(sys_root: &Path) -> ScxState {
    let base = sys_root.join("kernel/sched_ext");
    if !base.exists() {
        return ScxState::Unsupported;
    }
    let state_path = base.join("state");
    let raw = match std::fs::read_to_string(&state_path) {
        Ok(s) => s.trim().to_ascii_lowercase(),
        // `state` is 0444 on every kernel that ships sched_ext, so ENOENT here
        // is a genuinely odd shape — but it is still not the same fact as a
        // refused read, and it does not get to borrow its reason.
        Err(e) => {
            return ScxState::Unreadable(format!("{}: {e}", state_path.display()));
        }
    };
    match raw.as_str() {
        "enabled" => ScxState::Enabled {
            ops: std::fs::read_to_string(base.join("root/ops"))
                .ok()
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty()),
        },
        "disabled" => ScxState::Disabled,
        other => ScxState::InFlux(other.to_string()),
    }
}

/// Whether `ops` (the kernel's struct_ops name) plausibly names `sched` (the
/// scheduler's command name).
///
/// `scx_lavd` attaches as `lavd`. Comparing the two verbatim reports a working
/// scheduler as a failure, which is this unit's own defect inverted, so the
/// comparison strips the prefix from either side and is deliberately a SOFT
/// check: a mismatch is reported, never treated as "not loaded".
///
/// The Rust schedulers also append a build tag: katana's kernel reported
/// `lavd_1.1.3_x86_64_unknown_linux_gnu` for scx-scheds 1.1.3, and rimed
/// logged "not the scheduler that was asked for" on every entry. A suffix
/// counts only when it starts `_<digit>`, so `lavd` never matches some other
/// scheduler whose name merely begins with it.
pub fn scx_ops_matches(ops: &str, sched: &str) -> bool {
    let strip = |s: &str| s.trim().trim_start_matches("scx_").to_ascii_lowercase();
    let (ops, sched) = (strip(ops), strip(sched));
    if ops.is_empty() || sched.is_empty() {
        return false;
    }
    match ops.strip_prefix(&sched) {
        Some("") => true,
        Some(tag) => tag
            .strip_prefix('_')
            .and_then(|v| v.chars().next())
            .is_some_and(|c| c.is_ascii_digit()),
        None => false,
    }
}

/// Turns intended [`Action`]s into effects.
pub trait SysWriter: Send + Sync {
    /// Apply one action, reporting whether it actually landed.
    ///
    /// `Err` is reserved for a *hard* failure that should stop a plan. A knob
    /// the hardware refuses is `Ok(Outcome::Refused)`, not an error.
    fn apply(&self, action: &Action) -> Result<Outcome>;

    /// Apply a whole plan in order, stopping on the first hard error.
    ///
    /// Deliberately discards the per-action outcome: a caller that needs to
    /// know what landed has to look at each action, because "some of this plan
    /// landed" is not a fact anything can act on.
    fn apply_all(&self, actions: &[Action]) -> Result<()> {
        for a in actions {
            self.apply(a)?;
        }
        Ok(())
    }

    /// Keep `exit` where a rimed that dies cannot lose it: the actions that
    /// undo the game session. Called before the session's own actions, again
    /// whenever `exit` grows, and with nothing once it has been carried out.
    /// See [`crate::leftover`]. A writer with no `/run` keeps nothing.
    fn record_game_exit(&self, _exit: &[Action]) {}

    /// Whether this writer will actually mutate hardware. `false` for dry-run
    /// and for the mock.
    fn is_live(&self) -> bool {
        false
    }

    /// What the kernel says about sched-ext, read independently of whatever
    /// the last `scxctl` call claimed.
    ///
    /// On the trait rather than on the daemon so that (a) the daemon needs no
    /// sysfs knowledge of its own and (b) a test can present all five answers
    /// through [`MockWriter`]. The default is deliberately
    /// [`ScxState::Unreadable`] and NOT `Disabled`: a writer that touches no
    /// machine cannot answer, and answering "nothing is attached" would be
    /// precisely the guess this exists to delete.
    fn scx_state(&self) -> ScxState {
        ScxState::Unreadable("this writer cannot read sched-ext".into())
    }

    /// Where the kernel log stands now: the sequence number of its newest
    /// record. Taken before a scheduler is started, so that
    /// [`SysWriter::scx_kernel_reason`] reports only a disable that happened
    /// AFTER it and never an earlier session's ordinary stop.
    ///
    /// `None` = no kernel log readable by this writer (the default, and every
    /// fixture writer).
    fn kmsg_mark(&self) -> Option<u64> {
        None
    }

    /// The kernel's own words for why sched-ext last disabled a scheduler
    /// (`sched_ext: BPF scheduler "lavd_…" disabled (runnable task stall)` and
    /// the lines that follow it), when such a record exists after `since`.
    ///
    /// `None` when there is none, or no kernel log can be read. Never a guess.
    fn scx_kernel_reason(&self, since: Option<u64>) -> Option<String> {
        let _ = since;
        None
    }

    /// How many times the kernel has attached a sched-ext scheduler since boot
    /// (`/sys/kernel/sched_ext/enable_seq`). A scheduler that reads healthy
    /// with a HIGHER count than when it was last seen healthy was ejected and
    /// loaded again in between — `scx_loader` restarts one after a watchdog
    /// exit within seconds, faster than a poll sees the `disabled` state.
    ///
    /// `None` = not readable by this writer (the default, and old kernels).
    fn scx_enable_seq(&self) -> Option<u64> {
        None
    }
}

/// `/sys/kernel/sched_ext/enable_seq` under a sysfs root, when it is there and
/// is a number.
pub fn read_scx_enable_seq(sys_root: &Path) -> Option<u64> {
    std::fs::read_to_string(sys_root.join("kernel/sched_ext/enable_seq"))
        .ok()?
        .trim()
        .parse()
        .ok()
}

/// One `/dev/kmsg` record: its sequence number when the record carried one, and
/// its message text.
fn kmsg_records(raw: &str) -> Vec<(Option<u64>, String)> {
    let mut out = Vec::new();
    for line in raw.lines() {
        // Continuation lines (` SUBSYSTEM=…`, ` DEVICE=…`) are dictionary
        // metadata, not message text.
        if line.starts_with(' ') || line.trim().is_empty() {
            continue;
        }
        // `<prio>,<seq>,<usec>,<flags>[,…];<text>`. A line without that prefix
        // is taken whole, with no sequence number (a fixture, or `dmesg`).
        match line.split_once(';') {
            Some((head, text))
                if head
                    .chars()
                    .all(|c| c.is_ascii_digit() || c == ',' || c == '-' || c == 'c' || c == '+') =>
            {
                let seq = head.split(',').nth(1).and_then(|n| n.parse::<u64>().ok());
                out.push((seq, text.to_string()));
            }
            _ => out.push((None, line.to_string())),
        }
    }
    out
}

/// The newest sequence number in a kernel log.
pub fn kmsg_last_seq(raw: &str) -> Option<u64> {
    kmsg_records(raw).iter().filter_map(|(seq, _)| *seq).max()
}

/// The last sched-ext disable in a kernel log, newer than `since`, with up to
/// two `sched_ext:` lines that follow it (the kernel prints the scheduler's
/// own exit message there: the stalled task, the BPF error).
///
/// Pure, so the parse is tested on the kernel's real wording without a kernel.
pub fn scx_disable_reason(raw: &str, since: Option<u64>) -> Option<String> {
    let recs = kmsg_records(raw);
    let newer = |seq: &Option<u64>| match (since, seq) {
        (Some(mark), Some(n)) => *n > mark,
        // No mark, or a record with no number: nothing to compare, so it counts.
        _ => true,
    };
    let at = recs.iter().rposition(|(seq, text)| {
        newer(seq) && text.contains("sched_ext:") && text.contains(" disabled")
    })?;
    let mut parts = vec![recs[at].1.trim().to_string()];
    for (_, text) in recs.iter().skip(at + 1).take(2) {
        if text.contains("sched_ext:") && !text.contains(" enabled") {
            parts.push(text.trim().to_string());
        } else {
            break;
        }
    }
    Some(parts.join(" | "))
}

/// Whether a kernel disable record (from [`scx_disable_reason`]) is about
/// `sched`: the name in `BPF scheduler "<name>"` matches it by
/// [`scx_ops_matches`]. A `switch` makes the OLD scheduler log an ordinary
/// "disabled (unregistered from user space)" after the mark, and that record
/// says nothing about the scheduler being loaded.
pub fn scx_reason_names(reason: &str, sched: &str) -> bool {
    reason
        .split("BPF scheduler \"")
        .nth(1)
        .and_then(|rest| rest.split('"').next())
        .is_some_and(|name| scx_ops_matches(name, sched))
}

/// Read every record `/dev/kmsg` (or a fixture file) holds right now, without
/// blocking.
///
/// `/dev/kmsg` returns one record per `read` and never reaches end-of-file: a
/// reader at the end gets `EAGAIN` under `O_NONBLOCK` and blocks without it.
/// `EPIPE` means records were overwritten while reading; the next read carries
/// on from the oldest one left, so it is skipped rather than treated as the end.
fn read_kmsg(path: &Path) -> Option<String> {
    use std::io::Read;
    use std::os::unix::fs::OpenOptionsExt;
    // O_NONBLOCK on every Linux architecture Rime builds for (x86_64, aarch64).
    const O_NONBLOCK: i32 = 0o4000;
    let mut f = std::fs::OpenOptions::new()
        .read(true)
        .custom_flags(O_NONBLOCK)
        .open(path)
        .ok()?;
    let mut out = Vec::new();
    let mut buf = vec![0u8; 16 * 1024];
    // A bound on the loop, not on the log: the ring buffer is at most a few
    // MiB, and a record is at least a few bytes.
    for _ in 0..1_000_000 {
        match f.read(&mut buf) {
            Ok(0) => break,
            Ok(n) => {
                out.extend_from_slice(&buf[..n]);
                if out.last() != Some(&b'\n') {
                    out.push(b'\n');
                }
            }
            Err(e) if e.raw_os_error() == Some(32) => continue, // EPIPE
            Err(_) => break, // EAGAIN at the end, or anything else
        }
    }
    Some(String::from_utf8_lossy(&out).into_owned())
}

/// Writes real sysfs and runs `nvidia-smi`. When `dry_run` is set, it logs the
/// intended effect and does nothing — the same switch `RIMED_DRY_RUN=1` flips.
///
/// Every write is capability-checked first: absent attributes are skipped, and
/// values the running kernel does not advertise are substituted from a ladder
/// of near-equivalents (see [`governor_ladder`], [`epp_ladder`],
/// [`platform_profile_ladder`]) rather than pushed at a driver that will refuse
/// them.
pub struct RealWriter {
    dry_run: bool,
    sys_root: PathBuf,
    /// Whether actions that run a HOST COMMAND may actually run it.
    ///
    /// Off by default, and that default is the whole point. Most actions are
    /// sysfs writes, which `sys_root` redirects into a fixture — so a test can
    /// use a live writer safely. Two actions are not writes at all:
    /// `ScxSwitch`/`ScxStop` shell out to `scxctl`, and the NVIDIA clock locks
    /// shell out to `nvidia-smi`. No fixture root can redirect a process
    /// spawn, so a test applying those reaches the real machine.
    ///
    /// It did. `scxctl` is a D-Bus client for `scx_loader`, whose polkit action
    /// is not passwordless, so running the game-mode tests raised a burst of
    /// "Authentication is required to start, stop, or switch sched-ext
    /// schedulers" prompts on the developer's desktop — and, once
    /// authenticated, would have swapped the scheduler of the machine running
    /// the tests.
    ///
    /// So the daemon opts in explicitly ([`RealWriter::for_daemon`]) and
    /// everything else, tests included, gets a writer that logs and skips.
    host_commands: bool,
    /// An explicit `scxctl` to run instead of searching the standard
    /// locations. `None` in production; a test's recording stub otherwise.
    scxctl_bin: Option<PathBuf>,
    /// How long to wait for a started scheduler to actually attach before
    /// giving up and saying so.
    ///
    /// Attaching a BPF scheduler is asynchronous — `scx_loader` spawns the
    /// scheduler and returns, and `state` does not flip to `enabled` until the
    /// program has loaded — so reading `state` the instant `scxctl` exits
    /// would report a working scheduler as a failure. Injected rather than
    /// hardcoded so the tests for the refusal paths do not each burn this
    /// budget waiting for a state that is never coming.
    scx_settle: std::time::Duration,
    /// The kernel log [`SysWriter::scx_kernel_reason`] reads. `/dev/kmsg` for
    /// the daemon and the CLI; `None` for a fixture writer, which must never
    /// report the HOST's kernel log as the fixture's.
    kmsg_path: Option<PathBuf>,
    /// The `systemctl` to run. `None` = the one on PATH, and only when
    /// `host_commands` allows it; a fixture writer is handed its own.
    systemctl_bin: Option<PathBuf>,
    /// `/run` (or a fixture's), where what this writer holds is recorded (see
    /// [`crate::leftover`]). `None` = nothing is recorded: a writer that is
    /// not the daemon's.
    run_root: Option<PathBuf>,
    /// The CPU power limits this writer holds. `None` until first needed, when
    /// the record a previous process left is read.
    held_limits: Mutex<Option<HeldCpuLimits>>,
}

/// How long the daemon waits for a started sched-ext scheduler to attach.
///
/// Two seconds, and the number is REASONED rather than measured: BPF load plus
/// attach is expected to be in the hundreds of milliseconds, and nothing here
/// has ever loaded a scheduler on hardware to time it. Game entry is a rare,
/// user-initiated operation on a multi-thread tokio runtime, so a bounded
/// stall is cheaper than the alternative — which is reporting a scheduler as
/// loaded because nobody waited to look.
///
/// `docs/gaming-and-sessions.md` §6.8 says what to record if this turns out to
/// be too short (a status of `unknown` over a `state` of `enabling`), and says
/// to record the number rather than re-run until it passes. Writing "measured"
/// here would be this unit's own defect, one file over.
///
/// Later evidence, still not hardware: the QEMU selftest
/// (tests/kernel/scx-selftest, an idle 8-vCPU KVM guest, no game loading)
/// timed attach at 0.1-1.2 s for most schedulers and up to 2.8 s for
/// scx_layered; with the host busy compiling, up to 6.5 s (scx_eevdf, scx 1.1.4)
/// and 2.8 s for scx_lavd. So a healthy scheduler CAN outlast this budget, and the daemon
/// does not act on a timeout here alone: `rimed`'s game entry leaves a
/// `disabled` reading after this wait to the session watch, which allows a
/// longer grace before calling it a failure.
const SCX_SETTLE: std::time::Duration = std::time::Duration::from_secs(2);

/// The service whose limits [`RealWriter::apply_cpu_power_limit`] replaces.
const THERMALD: &str = "thermald.service";

/// The words [`RealWriter::scx_load`]'s refusal ends with when `scxctl` said
/// yes and the kernel had not attached a scheduler within [`SCX_SETTLE`]. That
/// is "not attached YET", not "failed", and the daemon must be able to tell.
pub const SCX_NOT_ATTACHED_YET: &str = "no scheduler attached yet";

/// Whether a refusal from the sched-ext switch is only the settle budget
/// running out (the scheduler may still be loading), as opposed to `scxctl`
/// or the machine refusing outright, which is final.
pub fn scx_refusal_is_settle_timeout(why: &str) -> bool {
    why.contains(SCX_NOT_ATTACHED_YET)
}

impl RealWriter {
    /// A writer rooted at real `/sys` that will NOT run host commands.
    ///
    /// This is the constructor for anything that is not the daemon.
    pub fn new(dry_run: bool) -> RealWriter {
        RealWriter {
            dry_run,
            sys_root: PathBuf::from("/sys"),
            host_commands: false,
            scxctl_bin: None,
            scx_settle: SCX_SETTLE,
            kmsg_path: Some(PathBuf::from("/dev/kmsg")),
            systemctl_bin: None,
            run_root: None,
            held_limits: Mutex::new(None),
        }
    }

    /// The daemon's writer: real `/sys`, and permitted to run `scxctl` and
    /// `nvidia-smi`.
    ///
    /// Separate from [`RealWriter::new`] so that opting into host commands is
    /// one visible call in one place, rather than the default that every
    /// caller silently inherits.
    pub fn for_daemon(dry_run: bool) -> RealWriter {
        RealWriter {
            dry_run,
            sys_root: PathBuf::from("/sys"),
            host_commands: true,
            scxctl_bin: None,
            scx_settle: SCX_SETTLE,
            kmsg_path: Some(PathBuf::from("/dev/kmsg")),
            systemctl_bin: None,
            run_root: Some(PathBuf::from("/run")),
            held_limits: Mutex::new(None),
        }
    }

    /// A writer rooted at an explicit sysfs path (for a sandbox/fixture). Still
    /// gated by `dry_run`, and never runs host commands.
    pub fn with_root(dry_run: bool, sys_root: impl Into<PathBuf>) -> RealWriter {
        RealWriter {
            dry_run,
            sys_root: sys_root.into(),
            host_commands: false,
            scxctl_bin: None,
            scx_settle: SCX_SETTLE,
            kmsg_path: None,
            systemctl_bin: None,
            run_root: None,
            held_limits: Mutex::new(None),
        }
    }

    /// A live writer on a fixture machine: its sysfs, its `/run`, and the one
    /// host command the CPU power limits need, a stand-in `systemctl`. It can
    /// run nothing else, so no test reaches the host's thermald through it.
    pub fn for_fixture(
        sys_root: impl Into<PathBuf>,
        run_root: impl Into<PathBuf>,
        systemctl_bin: impl Into<PathBuf>,
    ) -> RealWriter {
        RealWriter {
            systemctl_bin: Some(systemctl_bin.into()),
            run_root: Some(run_root.into()),
            ..RealWriter::with_root(false, sys_root)
        }
    }

    /// A fixture-rooted writer that MAY run host commands — but only the
    /// `scxctl` handed to it, and only against the sysfs tree handed to it.
    ///
    /// `#[cfg(test)]` on purpose. The whole guard above exists because a live
    /// writer in a test reached the developer's real scheduler through a
    /// process spawn no fixture root can redirect; a production constructor
    /// that re-opens that door would undo it. Tests for the sched-ext paths
    /// live in this module's own `mod tests` so they can reach this.
    #[cfg(test)]
    fn for_scx_test(
        sys_root: impl Into<PathBuf>,
        scxctl_bin: impl Into<PathBuf>,
        scx_settle: std::time::Duration,
    ) -> RealWriter {
        RealWriter {
            dry_run: false,
            sys_root: sys_root.into(),
            host_commands: true,
            scxctl_bin: Some(scxctl_bin.into()),
            scx_settle,
            kmsg_path: None,
            systemctl_bin: None,
            run_root: None,
            held_limits: Mutex::new(None),
        }
    }

    /// Read the kernel log from `path` instead (a fixture file).
    #[cfg(test)]
    fn with_kmsg(mut self, path: impl Into<PathBuf>) -> RealWriter {
        self.kmsg_path = Some(path.into());
        self
    }

    /// Whether this writer may run host commands.
    pub fn runs_host_commands(&self) -> bool {
        self.host_commands
    }

    pub fn is_dry_run(&self) -> bool {
        self.dry_run
    }

    /// The RAPL package zones CPU power limits are written to: the MMIO zone,
    /// which is what the firmware and thermald program on recent Intel laptops
    /// and the one that binds, and the MSR zone. `(dir, is_mmio)`.
    fn rapl_package_zones(&self) -> Vec<(PathBuf, bool)> {
        let base = self.sys_root.join("class/powercap");
        [("intel-rapl-mmio:0", true), ("intel-rapl:0", false)]
            .into_iter()
            .map(|(name, mmio)| (base.join(name), mmio))
            .filter(|(dir, _)| {
                std::fs::read_to_string(dir.join("name"))
                    .map(|n| n.trim() == "package-0")
                    .unwrap_or(false)
            })
            .collect()
    }

    /// Run `systemctl <args>` (host command), returning (success, stdout).
    /// `None` when this writer may not run host commands.
    fn systemctl(&self, args: &[&str]) -> Option<(bool, String)> {
        let bin = match &self.systemctl_bin {
            Some(b) => b.as_path(),
            None if self.host_commands => Path::new("systemctl"),
            None => {
                eprintln!("rimed: skip (host commands not enabled for this writer) systemctl {}", args.join(" "));
                return None;
            }
        };
        match std::process::Command::new(bin).args(args).output() {
            Ok(o) => Some((o.status.success(), String::from_utf8_lossy(&o.stdout).trim().to_string())),
            Err(e) => {
                eprintln!("rimed: cannot run systemctl {}: {e}", args.join(" "));
                Some((false, String::new()))
            }
        }
    }

    /// Hold the CPU package to `pl1_w`/`pl2_w` watts.
    ///
    /// thermald's adaptive mode re-applies the firmware's limits within
    /// seconds (measured on katana: a written PL1 of 55 W was back at 38 W in
    /// under 20 s, and stayed at 55 W with thermald stopped), so thermald is
    /// paused for as long as the limits are held (see
    /// [`RealWriter::pause_thermald`]). Either the limits are held or thermald
    /// runs: when nothing could be written, thermald is started again.
    ///
    /// The MMIO zone is set exactly. The MSR zone is only ever RAISED to the
    /// requested values (the lower of the two zones binds, so a lower MSR
    /// limit would silently cap the request), unless it is the only zone there
    /// is: then it is the one that binds and is set exactly too. The MMIO zone
    /// belongs to another driver and can register later; rimed calls this again
    /// when it does (rimed/src/powercap.rs), and the MSR zone goes back up.
    ///
    /// What each attribute held is recorded first, and read only once thermald
    /// has exited, because thermald puts back the PL1 it found when it started:
    /// on katana the MSR zone goes from thermald's 50 W to the firmware's 200 W
    /// at that moment. That 200 W is never this function's doing, and does not
    /// bind.
    fn apply_cpu_power_limit(&self, pl1_w: u32, pl2_w: u32) -> Outcome {
        let zones = self.rapl_package_zones();
        if zones.is_empty() {
            eprintln!("rimed: skip (no RAPL package zone) CPU power limits {pl1_w}/{pl2_w} W");
            return Outcome::Refused("CPU power limits: no RAPL package zone on this machine".into());
        }
        if self.dry_run {
            eprintln!("rimed: [dry-run] pause thermald; CPU power limits {pl1_w} W / {pl2_w} W");
            return Outcome::Landed;
        }
        let mut guard = self.held_limits.lock().unwrap_or_else(|e| e.into_inner());
        let held = guard.get_or_insert_with(|| self.recorded_limits());
        if let Err(why) = self.pause_thermald(held) {
            self.hand_back_limits(held);
            return Outcome::Refused(format!("CPU power limits: {why}"));
        }

        let has_mmio = zones.iter().any(|(_, mmio)| *mmio);
        // (attribute, what it holds, what it should hold, whether its zone binds)
        let mut wanted = Vec::new();
        for (dir, mmio) in zones {
            let binds = mmio || !has_mmio;
            for (attr, watts) in [("constraint_0_power_limit_uw", pl1_w), ("constraint_1_power_limit_uw", pl2_w)] {
                let path = dir.join(attr);
                let want = u64::from(watts) * 1_000_000;
                let Some(current) = read_u64(&path) else { continue };
                let before = held
                    .before
                    .iter()
                    .find(|(p, _)| *p == path)
                    .and_then(|(_, v)| v.parse().ok());
                let target = if binds { want } else { want.max(before.unwrap_or(current)) };
                if before.is_none() && target != current {
                    held.before.push((path.clone(), current.to_string()));
                }
                wanted.push((path, current, target, binds));
            }
        }
        if let Err(e) = self.record_limits(held) {
            self.hand_back_limits(held);
            return Outcome::Refused(format!("CPU power limits: cannot record what they were: {e}"));
        }
        let mut landed = false;
        let mut last = Outcome::Refused("CPU power limits: no zone that binds could be written".into());
        for (path, current, target, binds) in wanted {
            let out = if current == target {
                Outcome::Landed
            } else {
                self.write_tolerant(&path, &target.to_string(), "rapl")
            };
            landed |= binds && out.landed();
            if !out.landed() {
                last = out;
            }
        }
        if landed {
            eprintln!("rimed: CPU power limits {pl1_w} W sustained / {pl2_w} W burst");
            Outcome::Landed
        } else {
            self.hand_back_limits(held);
            last
        }
    }

    /// `systemctl is-enabled thermald.service`; empty when it cannot be asked.
    fn thermald_state(&self) -> String {
        self.systemctl(&["is-enabled", THERMALD]).map(|(_, s)| s).unwrap_or_default()
    }

    /// Stop thermald and keep it stopped, recording first that it is owed a
    /// start. A thermald that neither runs nor is enabled is somebody's choice:
    /// it is left alone and never started later. `linked` is not enabled: it is
    /// what a NixOS unit that nothing wants answers.
    ///
    /// "Kept stopped" is `ConditionPathExists=!` in thermald.service against
    /// [`leftover::CPU_LIMITS_MARKER`], not `systemctl mask --runtime`: a mask
    /// is a link in /run, and on NixOS the unit itself is in /etc, which
    /// outranks it, so the mask did nothing and thermald was never recognised
    /// as paused by rimed when the time came to start it again.
    fn pause_thermald(&self, held: &mut HeldCpuLimits) -> std::result::Result<(), String> {
        self.adopt_old_mask(held);
        // Running or enabled: at boot rimed can get here before thermald has
        // started, and the stop below also cancels a queued start.
        let running = matches!(
            self.systemctl(&["is-active", THERMALD]),
            Some((_, s)) if matches!(s.as_str(), "active" | "activating" | "reloading")
        );
        let first = !held.thermald_paused;
        if first {
            let enabled = is_enabled(&self.thermald_state());
            if !(running || enabled) {
                return Ok(());
            }
            held.thermald_paused = true;
            held.thermald_enabled = enabled;
            self.record_limits(held)
                .map_err(|e| format!("cannot record that thermald is paused: {e}"))?;
        }
        if let Some(dir) = self.run_dir() {
            std::fs::write(dir.join(leftover::CPU_LIMITS_MARKER), "")
                .map_err(|e| format!("cannot keep thermald from starting: {e}"))?;
        }
        if first || running {
            match self.systemctl(&["stop", THERMALD]) {
                Some((true, _)) => eprintln!("rimed: thermald paused while CPU power limits are held"),
                _ => return Err("thermald could not be paused, and it would undo them".into()),
            }
        }
        Ok(())
    }

    /// Hand the CPU package's power limits back to the firmware: put back
    /// every value [`RealWriter::apply_cpu_power_limit`] changed, and start
    /// thermald if it was paused (it re-applies the firmware's policy itself).
    /// Works from the record, so it also undoes what a process that no longer
    /// exists held. Nothing held is a no-op that landed.
    fn apply_cpu_power_firmware(&self) -> Outcome {
        if self.dry_run {
            eprintln!("rimed: [dry-run] CPU power limits back to the firmware");
            return Outcome::Landed;
        }
        let mut guard = self.held_limits.lock().unwrap_or_else(|e| e.into_inner());
        let held = guard.get_or_insert_with(|| self.recorded_limits());
        self.adopt_old_mask(held);
        self.hand_back_limits(held)
    }

    fn hand_back_limits(&self, held: &mut HeldCpuLimits) -> Outcome {
        if held.is_empty() {
            return Outcome::Landed;
        }
        let mut out = Outcome::Landed;
        // A value that is refused stays remembered: without it the next hold
        // would take rimed's own limit for the firmware's. One whose attribute
        // is gone (its driver was unloaded) has nothing left to put back.
        let mut kept = Vec::new();
        for (path, value) in std::mem::take(&mut held.before).into_iter().rev() {
            if !path.exists() || read_u64(&path) == value.parse().ok() {
                continue;
            }
            let wrote = self.write_tolerant(&path, &value, "rapl");
            if !wrote.landed() {
                out = wrote;
                kept.push((path, value));
            }
        }
        kept.reverse();
        held.before = kept;
        if held.thermald_paused {
            if let Some(dir) = self.run_dir() {
                leftover::remove(&dir.join(leftover::CPU_LIMITS_MARKER));
            }
            if self.thermald_turned_off(held) {
                held.thermald_paused = false;
                eprintln!("rimed: thermald was turned off while it was paused; leaving it off");
            } else {
                // Tier changes in quick succession must not use up thermald's
                // start limit (5 in 10 s by default): the start after that would
                // leave the machine with neither the limits nor thermald.
                self.systemctl(&["reset-failed", THERMALD]);
                // --no-block: this also runs while rimed itself is being started
                // or stopped, and a start that waits for another unit's job there
                // is how a boot hangs. systemd refuses the request outright when
                // it cannot be queued (the machine is shutting down).
                match self.systemctl(&["start", "--no-block", THERMALD]) {
                    Some((true, _)) => {
                        held.thermald_paused = false;
                        eprintln!("rimed: thermald resumed; the firmware's CPU power limits apply");
                    }
                    // Still owed: the record keeps saying so, and the next tier
                    // change, rimed's exit and its next start each try again.
                    _ => out = Outcome::Refused("CPU power limits: thermald could not be started again".into()),
                }
            }
        }
        if let Err(e) = self.record_limits(held) {
            eprintln!("rimed: cannot update the record of the held CPU power limits: {e}");
        }
        out
    }

    /// Whether somebody disabled, masked or removed thermald while it was
    /// paused. One that was started by hand was never enabled, so for that only
    /// a mask or a missing unit says so. No answer is not a no.
    fn thermald_turned_off(&self, held: &HeldCpuLimits) -> bool {
        match self.thermald_state().as_str() {
            "" => false,
            "masked" | "masked-runtime" | "not-found" => true,
            s => held.thermald_enabled && !is_enabled(s),
        }
    }

    /// Give back everything a rimed that is gone still held, from the records
    /// in `/run/rimed`. Runs at rimed's start and as `rimed --release` after
    /// it stopped for any reason. Nothing recorded, nothing done.
    pub fn release_leftovers(&self) {
        if self.dry_run {
            return;
        }
        let complain = |why: String| eprintln!("rimed: releasing what a previous rimed held: {why}");
        if let Some(path) = self.run_dir().map(|d| d.join(leftover::GAME_FILE)) {
            let exit: Vec<Action> = leftover::read(&path).unwrap_or_default();
            if !exit.is_empty() {
                eprintln!("rimed: a previous rimed ended during a game session; undoing it");
            }
            for a in exit.iter().filter(|a| self.still_due(a, &exit)) {
                match self.apply(a) {
                    Ok(Outcome::Landed) => {}
                    Ok(Outcome::Refused(why) | Outcome::Unknown(why)) => complain(format!("{}: {why}", a.describe())),
                    Err(e) => complain(format!("{}: {e:#}", a.describe())),
                }
            }
            leftover::remove(&path);
        }
        // Not apply_cpu_power_firmware: this runs on every machine, and a mask
        // on one whose profile sets no power limits is not rimed's to lift.
        let mut guard = self.held_limits.lock().unwrap_or_else(|e| e.into_inner());
        let held = guard.get_or_insert_with(|| self.recorded_limits());
        if let Outcome::Refused(why) | Outcome::Unknown(why) = self.hand_back_limits(held) {
            complain(why);
        }
    }

    /// Whether a recorded exit action still applies. Only a process's move back
    /// to its old cgroup can have lapsed: the game may have ended since and its
    /// PID may be another process's now, so only one that is still in the
    /// session's cgroup is moved.
    fn still_due(&self, a: &Action, exit: &[Action]) -> bool {
        let Action::CgroupAttach { pid, .. } = a else { return true };
        // /run's sibling: /proc, or a fixture's.
        let Some(proc) = self.run_root.as_ref().and_then(|r| r.parent()).map(|r| r.join("proc")) else { return false };
        let now = crate::game::read_pid_cgroup(&proc, crate::game::CGROUP_ROOT, *pid);
        exit.iter().any(|x| matches!(x, Action::CgroupRemove { path } if Some(path) == now.as_ref()))
    }

    /// `/run/rimed`, for a writer that records what it holds.
    fn run_dir(&self) -> Option<PathBuf> {
        self.run_root.as_ref().map(|r| r.join(leftover::RUN_SUBDIR))
    }

    /// The limits a previous process recorded as held. The marker alone (a
    /// damaged record) still says thermald is owed a start.
    fn recorded_limits(&self) -> HeldCpuLimits {
        let Some(dir) = self.run_dir() else { return HeldCpuLimits::default() };
        let mut held: HeldCpuLimits = leftover::read(&dir.join(leftover::CPU_LIMITS_FILE)).unwrap_or_default();
        held.thermald_paused |= dir.join(leftover::CPU_LIMITS_MARKER).exists();
        held
    }

    fn record_limits(&self, held: &HeldCpuLimits) -> std::io::Result<()> {
        let Some(dir) = self.run_dir() else { return Ok(()) };
        let path = dir.join(leftover::CPU_LIMITS_FILE);
        if held.is_empty() {
            leftover::remove(&path);
            return Ok(());
        }
        leftover::write(&path, held)
    }

    /// Take over from an earlier rimed that paused thermald with a runtime mask
    /// (an update restarts rimed, and on NixOS the old one never lifted it): the
    /// mask goes, and thermald is owed a start instead. Only reached with a
    /// profile that sets power limits, the only ones that rimed ever masked it
    /// for. A mask in /etc is an administrator's and is not looked at.
    fn adopt_old_mask(&self, held: &mut HeldCpuLimits) {
        let Some(run) = &self.run_root else { return };
        let mask = run.join("systemd/system").join(THERMALD);
        if !std::fs::read_link(mask).is_ok_and(|t| t == Path::new("/dev/null")) {
            return;
        }
        if !held.thermald_paused {
            held.thermald_paused = true;
            // Checked against the unit's real state before it is started: the
            // mask hides that on an image whose units are in /usr.
            held.thermald_enabled = true;
            if let Err(e) = self.record_limits(held) {
                eprintln!("rimed: cannot record that thermald is paused: {e}");
            }
        }
        self.systemctl(&["unmask", "--runtime", THERMALD]);
    }

    /// Write a value to an absolute path, treating both a missing attribute and
    /// a rejected write as a *skip* rather than an error. M6 touches knobs the
    /// kernel routinely refuses (kernel-managed IRQ affinity, cpuset attributes
    /// on a delegated cgroup); a refusal must never abort the rest of a plan —
    /// least of all a restore plan.
    ///
    /// Returns [`Outcome::Landed`] when the value was actually written, and
    /// [`Outcome::Refused`] carrying the reason when it was not.
    fn write_tolerant(&self, path: &Path, value: &str, what: &str) -> Outcome {
        if !path.exists() {
            eprintln!("rimed: skip (absent) {} <- {value}", path.display());
            return Outcome::Refused(format!("{what}: attribute absent"));
        }
        if self.dry_run {
            eprintln!("rimed: [dry-run] {what}: {} <- {value}", path.display());
            // Report success so callers that ladder down through fallbacks
            // (the fan restore) show what they *would* have done, not every
            // rung of a ladder no real write ever descended.
            return Outcome::Landed;
        }
        match std::fs::write(path, value) {
            Ok(()) => Outcome::Landed,
            Err(e) => {
                eprintln!("rimed: skip ({what} rejected) {} <- {value}: {e}", path.display());
                Outcome::Refused(format!("{what}: {e}"))
            }
        }
    }

    /// Like [`RealWriter::write_tolerant`] but without the existence check.
    ///
    /// cgroup-v2 attributes (`cpuset.cpus`, `cgroup.procs`, ...) are
    /// materialised by the kernel the moment the directory is created, so
    /// "absent" is not a meaningful state to test for there — and on a plain
    /// filesystem (a test fixture) the write simply creates the file, which is
    /// the behaviour the kernel presents anyway.
    fn write_forced(&self, path: &Path, value: &str, what: &str) -> Outcome {
        if self.dry_run {
            eprintln!("rimed: [dry-run] {what}: {} <- {value}", path.display());
            // Report success so callers that ladder down through fallbacks
            // (the fan restore) show what they *would* have done, not every
            // rung of a ladder no real write ever descended.
            return Outcome::Landed;
        }
        match std::fs::write(path, value) {
            Ok(()) => Outcome::Landed,
            Err(e) => {
                eprintln!("rimed: skip ({what} rejected) {} <- {value}: {e}", path.display());
                Outcome::Refused(format!("{what}: {e}"))
            }
        }
    }

    /// Write a value to a sysfs attribute if it exists. A missing attribute is
    /// not an error (the profile expresses full intent; hardware may not have
    /// every knob), and neither is a driver that rejects the write.
    ///
    /// A rejection used to be fatal, which made the whole tier plan abort
    /// part-applied on perfectly ordinary hardware — `intel_pstate` in active
    /// mode refuses an `energy_performance_preference` write while the
    /// `performance` governor is selected, for instance. Tolerating it is what
    /// lets one plan run everywhere.
    fn write_if_present(&self, path: &Path, value: &str) -> Outcome {
        self.write_tolerant(path, value, "sysfs")
    }

    /// CPU boost on or off. Per policy where the driver publishes `boost` there
    /// (amd-pstate since 6.11, which is what power-profiles-daemon wrote);
    /// otherwise the one global switch, `cpufreq/boost` (acpi-cpufreq,
    /// amd-pstate without per-policy control) or intel_pstate's `no_turbo`,
    /// whose sense is inverted.
    fn write_cpu_boost(&self, on: bool) -> Outcome {
        let v = if on { "1" } else { "0" };
        let mut landed = false;
        let mut last = None;
        for p in self.cpufreq_policies() {
            let attr = p.join("boost");
            if attr.exists() {
                match self.write_tolerant(&attr, v, "cpu boost") {
                    Outcome::Landed => landed = true,
                    Outcome::Refused(why) | Outcome::Unknown(why) => last = Some(why),
                }
            }
        }
        if landed {
            return Outcome::Landed;
        }
        if let Some(why) = last {
            return Outcome::Refused(why);
        }
        let global = self.sys_root.join("devices/system/cpu/cpufreq/boost");
        if global.exists() {
            return self.write_tolerant(&global, v, "cpu boost");
        }
        let no_turbo = self.sys_root.join("devices/system/cpu/intel_pstate/no_turbo");
        if no_turbo.exists() {
            return self.write_tolerant(&no_turbo, if on { "0" } else { "1" }, "cpu boost");
        }
        Outcome::Refused("cpu boost: this machine publishes no boost control".into())
    }

    /// Every policy's `scaling_min_freq` set to the value that policy publishes
    /// under `floor`'s attribute. A policy without that attribute (a driver
    /// other than amd-pstate, for `lowest_nonlinear`) is skipped: the floor is
    /// read from the hardware, never guessed.
    fn write_cpu_min_freq(&self, floor: MinFreq) -> Outcome {
        let src = floor.source_attr();
        let mut landed = false;
        let mut last = None;
        for p in self.cpufreq_policies() {
            let Some(khz) = std::fs::read_to_string(p.join(src))
                .ok()
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()))
            else {
                last = Some(format!("scaling_min_freq: {src} absent"));
                continue;
            };
            match self.write_tolerant(&p.join("scaling_min_freq"), &khz, "scaling_min_freq") {
                Outcome::Landed => landed = true,
                Outcome::Refused(why) | Outcome::Unknown(why) => last = Some(why),
            }
        }
        if landed {
            return Outcome::Landed;
        }
        Outcome::Refused(last.unwrap_or_else(|| "scaling_min_freq: no cpufreq policies".into()))
    }

    /// Every cpufreq policy directory under the sysfs root.
    ///
    /// Prefers the per-policy directories (`cpufreq/policy*`), which every
    /// modern driver registers, and falls back to the per-CPU `cpuN/cpufreq`
    /// links that older kernels and some ARM `cpufreq-dt` setups present
    /// instead. A machine with no cpufreq at all (a VM with no scaling driver)
    /// simply gets an empty list and a logged skip.
    fn cpufreq_policies(&self) -> Vec<PathBuf> {
        let base = self.sys_root.join("devices/system/cpu/cpufreq");
        let mut out = Vec::new();
        if let Ok(entries) = std::fs::read_dir(&base) {
            for e in entries.flatten() {
                let p = e.path();
                if p.file_name()
                    .and_then(|s| s.to_str())
                    .map(|s| s.starts_with("policy"))
                    .unwrap_or(false)
                {
                    out.push(p);
                }
            }
        }
        if out.is_empty() {
            for cpu in crate::topology::online_cpus(&self.sys_root) {
                let p = self
                    .sys_root
                    .join(format!("devices/system/cpu/cpu{cpu}/cpufreq"));
                if p.is_dir() {
                    out.push(p);
                }
            }
        }
        out.sort();
        out.dedup();
        out
    }

    /// Write a per-policy attribute, choosing the closest value the policy says
    /// it accepts.
    ///
    /// `choices_attr` names the sibling attribute that lists the legal values
    /// (`scaling_available_governors`,
    /// `energy_performance_available_preferences`). When it is absent the value
    /// is attempted as-is; when it is present the ladder is walked and the
    /// first advertised candidate wins. This is the whole reason a
    /// `performance`/`powersave` table works on `acpi-cpufreq`, `intel_pstate`,
    /// `amd-pstate` and ARM `cpufreq-dt` without per-driver special cases.
    ///
    /// Fans out across every policy, so the outcome is any-landed per
    /// [`Outcome`]'s documented rule: one policy accepting the value is an
    /// effect on the machine.
    fn write_policy_attr(
        &self,
        attr: &str,
        choices_attr: &str,
        value: &str,
        ladder: &[&str],
    ) -> Outcome {
        let policies = self.cpufreq_policies();
        if policies.is_empty() {
            eprintln!("rimed: no cpufreq policies found; skip {attr} <- {value}");
            return Outcome::Refused(format!("{attr}: no cpufreq policies on this machine"));
        }
        // Every policy is still visited even once one has landed: this loop is
        // what applies the value, and short-circuiting it would leave the other
        // policies untouched. Only the *report* is an aggregate.
        let mut landed = false;
        let mut last_refusal = None;
        for p in policies {
            let target = p.join(attr);
            if !target.exists() {
                eprintln!("rimed: skip (absent) {} <- {value}", target.display());
                last_refusal = Some(format!("{attr}: attribute absent"));
                continue;
            }
            let choices = read_tokens(&p.join(choices_attr));
            let chosen = match &choices {
                // No list published: the driver takes whatever it takes.
                None => Some(value.to_string()),
                Some(list) => pick_supported(value, ladder, list),
            };
            match chosen {
                Some(v) => {
                    if v != value {
                        eprintln!(
                            "rimed: {} does not offer '{value}'; using '{v}' instead",
                            target.display()
                        );
                    }
                    match self.write_tolerant(&target, &v, attr) {
                        Outcome::Landed => landed = true,
                        // A sysfs write never produces `Unknown` — it either
                        // returned an error or it did not. Matched explicitly
                        // rather than with `_` so that if some future writer
                        // path DOES start reading its work back, the compiler
                        // makes whoever added it decide what a fan-out of
                        // unconfirmed writes means instead of silently
                        // counting it as a refusal.
                        Outcome::Refused(why) | Outcome::Unknown(why) => last_refusal = Some(why),
                    }
                }
                None => {
                    eprintln!(
                        "rimed: skip ({attr} offers none of {value}/{}) {}",
                        ladder.join("/"),
                        target.display()
                    );
                    last_refusal = Some(format!(
                        "{attr}: offers none of {value}/{}",
                        ladder.join("/")
                    ));
                }
            }
        }
        if landed {
            return Outcome::Landed;
        }
        Outcome::Refused(last_refusal.unwrap_or_else(|| format!("{attr}: nothing accepted it")))
    }

    /// Write the ACPI platform profile, mapped onto what the firmware offers.
    /// `platform_profile_choices` is wildly vendor-specific — `low-power
    /// balanced performance` on one machine, `quiet balanced balanced-
    /// performance performance` on the next, `cool quiet performance` on an
    /// older ThinkPad — so the requested value is matched through a ladder of
    /// synonyms rather than written blind.
    ///
    /// Where there is no ACPI interface but the MSI EC driver is bound, its
    /// `shift_mode` stands in (see [`RealWriter::write_msi_shift_mode`]). The
    /// ACPI interface is always preferred when both exist.
    fn write_platform_profile(&self, value: &str) -> Outcome {
        let path = self.sys_root.join("firmware/acpi/platform_profile");
        if !path.exists() {
            let shift = self.sys_root.join(crate::fan::MSI_EC_REL).join("shift_mode");
            if shift.exists() {
                return self.write_msi_shift_mode(&shift, value);
            }
            eprintln!("rimed: skip (absent) {} <- {value}", path.display());
            return Outcome::Refused("platform_profile: attribute absent".into());
        }
        let choices = read_tokens(&self.sys_root.join("firmware/acpi/platform_profile_choices"));
        let chosen = match &choices {
            None => Some(value.to_string()),
            Some(list) => pick_supported(value, platform_profile_ladder(value), list),
        };
        match chosen {
            Some(v) => {
                if v != value {
                    eprintln!("rimed: platform_profile has no '{value}'; using '{v}' instead");
                }
                self.write_tolerant(&path, &v, "platform_profile")
            }
            None => {
                eprintln!(
                    "rimed: skip (platform_profile offers none of the '{value}' synonyms) {}",
                    path.display()
                );
                Outcome::Refused(format!(
                    "platform_profile: firmware offers no '{value}' synonym"
                ))
            }
        }
    }

    /// Write the MSI EC's `shift_mode`, the platform profile of an MSI laptop
    /// whose firmware registers no ACPI `platform_profile` (msi-ec does not).
    ///
    /// The EC's mode is what actually bounds the CPU there. On an MSI Katana
    /// GF76 (i7-12700H) the EC came up in `comfort`, which held the package
    /// near 43 W: a CPU-bound Cyberpunk 2077 benchmark ran 70-74 fps in it and
    /// 103-107 fps in `turbo` (~51 W). Only a mode the EC lists in
    /// `available_shift_modes` is written; a driver that publishes no list is
    /// trusted with `turbo`, `comfort` and `eco`, the three known modes.
    fn write_msi_shift_mode(&self, path: &Path, value: &str) -> Outcome {
        let mode = msi_shift_mode_for(value);
        let available = read_tokens(&path.with_file_name("available_shift_modes"))
            .unwrap_or_else(|| ["turbo", "comfort", "eco"].map(String::from).to_vec());
        match pick_supported(mode, &[], &available) {
            Some(m) => {
                eprintln!("rimed: platform_profile absent; msi-ec shift_mode '{m}' for '{value}'");
                self.write_tolerant(path, &m, "msi-ec shift_mode")
            }
            None => {
                eprintln!(
                    "rimed: skip (msi-ec offers no shift_mode '{mode}' for '{value}') {}",
                    path.display()
                );
                Outcome::Refused(format!(
                    "msi-ec shift_mode: EC offers no '{mode}' for '{value}'"
                ))
            }
        }
    }

    /// Run `nvidia-smi` with `args`. A missing binary or a non-zero exit is a
    /// logged skip, never an error: a machine with no NVIDIA GPU must still be
    /// able to enter game mode.
    /// The `scxctl` to run, or `None` when there is none to run.
    ///
    /// scx-tools installs into `/usr/sbin`, which is not always on PATH for a
    /// service; both are tried rather than depending on the unit's
    /// environment. A test hands in its own.
    fn scxctl_path(&self) -> Option<PathBuf> {
        if let Some(p) = &self.scxctl_bin {
            return p.exists().then(|| p.clone());
        }
        [rime_paths::SCXCTL, rime_paths::SCXCTL_ALT]
            .into_iter()
            .map(PathBuf::from)
            .find(|p| p.exists())
    }

    /// The guards every `scxctl` call shares. `Err` here is the refusal to
    /// report; `Ok` carries the binary to run.
    fn scx_preflight(&self, what: &str) -> std::result::Result<PathBuf, Outcome> {
        // Checked BEFORE anything else, because this is the guard that keeps a
        // test off the host's scheduler. `sys_root` cannot redirect a process
        // spawn, so `dry_run` is not enough on its own.
        if !self.host_commands {
            eprintln!("rimed: skip (host commands not enabled for this writer) scxctl {what}");
            return Err(Outcome::Refused(
                "scxctl: host commands not enabled for this writer".into(),
            ));
        }
        // sched_ext has to exist in the kernel. On a kernel without it scxctl
        // would fail confusingly, so say the useful thing instead.
        if matches!(read_scx_state(&self.sys_root), ScxState::Unsupported) {
            eprintln!("rimed: skip (kernel has no sched_ext support) scxctl {what}");
            return Err(Outcome::Refused(
                "scxctl: this kernel has no sched_ext support (CONFIG_SCHED_CLASS_EXT)".into(),
            ));
        }
        self.scxctl_path().ok_or_else(|| {
            eprintln!("rimed: skip (scxctl absent) scxctl {what}");
            Outcome::Refused("scxctl: not installed".into())
        })
    }

    /// Run `scxctl <args>` once, returning (success, stderr).
    fn scxctl_once(&self, bin: &Path, args: &[&str]) -> std::result::Result<(bool, String), String> {
        match std::process::Command::new(bin).args(args).output() {
            Ok(out) => {
                let stderr = String::from_utf8_lossy(&out.stderr).trim().to_string();
                if !out.status.success() {
                    eprintln!(
                        "rimed: scxctl {} failed ({}): {stderr}",
                        args.join(" "),
                        out.status
                    );
                }
                Ok((out.status.success(), stderr))
            }
            Err(e) => {
                eprintln!("rimed: cannot run scxctl {}: {e}", args.join(" "));
                Err(format!("scxctl: {e}"))
            }
        }
    }

    /// Poll `state` until it reaches `want`, or the settle budget runs out.
    /// Returns whatever it last read, so the caller reports an observation and
    /// never an assumption.
    fn scx_settle_until(&self, want: &dyn Fn(&ScxState) -> bool) -> ScxState {
        let deadline = std::time::Instant::now() + self.scx_settle;
        loop {
            let st = read_scx_state(&self.sys_root);
            if want(&st) || std::time::Instant::now() >= deadline {
                return st;
            }
            std::thread::sleep(std::time::Duration::from_millis(25));
        }
    }

    /// Load `sched` as the running sched-ext scheduler, and then READ THE
    /// KERNEL to find out whether that happened.
    ///
    /// ── The verb ────────────────────────────────────────────────────────────
    ///
    /// `scxctl` has two verbs for this and they are not interchangeable:
    /// `start` attaches a scheduler when none is running, `switch` replaces one
    /// that is. Each refuses in the other's state, in as many words:
    ///
    /// ```text
    /// error: no scx scheduler running, use 'start' instead of 'switch'
    /// error: scx scheduler already running, use 'switch' instead of 'start'
    /// ```
    ///
    /// Rime loads nothing at boot, so the first entry into Gaming Mode always
    /// finds none — and this code hardcoded `switch`, so Gaming Mode had NEVER
    /// once loaded a scheduler, on any boot, since the feature landed. It was
    /// found on hardware months later only because somebody read the journal.
    ///
    /// So the verb is chosen from the state the kernel reports, and a single
    /// retry on the other verb covers the race (and the case where the state
    /// could not be read at all) rather than guessing twice.
    ///
    /// ── The read-back ───────────────────────────────────────────────────────
    ///
    /// `scxctl` exiting 0 is a statement about `scxctl`. It is not the claim
    /// Gaming Mode makes, which is that a scheduler is attached — so after a
    /// successful call this waits, bounded, for `sched_ext/state` to say
    /// `enabled` and reports what it actually saw. A command that succeeds and
    /// changes nothing comes back [`Outcome::Refused`]; a machine that cannot
    /// be read back comes back [`Outcome::Unknown`], which is neither.
    ///
    /// Deliberately never fatal, and for the same reason as nvidia-smi: a
    /// scheduler swap is a performance nicety, and a machine without sched-ext
    /// support, without scxctl, or whose scheduler refuses to load must still
    /// enter game mode with its cpuset, IRQ and clock work applied.
    fn scx_load(&self, sched: &str) -> Outcome {
        if self.dry_run {
            eprintln!("rimed: [dry-run] scxctl start -s {sched}");
            return Outcome::Landed;
        }
        let bin = match self.scx_preflight(&format!("start -s {sched}")) {
            Ok(b) => b,
            Err(o) => return o,
        };

        let before = read_scx_state(&self.sys_root);
        let first = match &before {
            ScxState::Enabled { .. } => "switch",
            // `disabled`, mid-transition, or unreadable. `start` is the right
            // opening guess for all three: it is correct for the only state
            // Rime machines are ever in at this point, and the retry below
            // covers being wrong without a second guess.
            _ => "start",
        };
        let other = if first == "start" { "switch" } else { "start" };

        let (mut ok, mut stderr) = match self.scxctl_once(&bin, &[first, "-s", sched]) {
            Ok(r) => r,
            Err(e) => return Outcome::Refused(e),
        };
        let mut verb = first;
        // scx_loader's own error names the verb it wanted. Taking it at its
        // word is not a guess — and one retry is the cap, so a loader that
        // ping-pongs cannot spin here.
        if !ok && (stderr.contains("already running") || stderr.contains("no scx scheduler running"))
        {
            eprintln!("rimed: scxctl asked for '{other}' instead of '{first}' — retrying once");
            match self.scxctl_once(&bin, &[other, "-s", sched]) {
                Ok(r) => {
                    ok = r.0;
                    stderr = r.1;
                    verb = other;
                }
                Err(e) => return Outcome::Refused(e),
            }
        }
        if !ok {
            return Outcome::Refused(format!("scxctl {verb} -s {sched}: {stderr}"));
        }

        // It said yes. Now ask the kernel, and wait for THE REQUESTED scheduler:
        // a `switch` finds the old one still attached, so "any scheduler is
        // enabled" is true at once and would end the wait before the swap.
        // A scheduler that publishes no name cannot be told apart, so it ends
        // the wait too (and is reported as unconfirmed by the daemon).
        let attached = |s: &ScxState| match s {
            ScxState::Enabled { ops: Some(o) } => scx_ops_matches(o, sched),
            ScxState::Enabled { ops: None } => true,
            _ => false,
        };
        match self.scx_settle_until(&attached) {
            ScxState::Enabled { ops } => {
                match &ops {
                    Some(o) if !scx_ops_matches(o, sched) => eprintln!(
                        "rimed: scx: asked for {sched}, kernel reports root/ops '{o}' \
                         — attached, but not the scheduler that was asked for"
                    ),
                    _ => eprintln!("rimed: scx: {sched} attached (scxctl {verb})"),
                }
                Outcome::Landed
            }
            // The exact defect this function exists for, in its general form:
            // the command reported success and the machine did not move.
            //
            // It is also what a scheduler that is merely SLOW looks like: the
            // state reads `disabled` until struct_ops attach, after userspace
            // start-up and the BPF verifier. So the words carry
            // SCX_NOT_ATTACHED_YET, and the daemon does not treat this refusal
            // as final (see `scx_refusal_is_settle_timeout`).
            ScxState::Disabled => Outcome::Refused(format!(
                "scxctl {verb} -s {sched} reported success, but sched_ext/state is still \
                 disabled after {:?} — {SCX_NOT_ATTACHED_YET}",
                self.scx_settle
            )),
            // Neither a yes nor a no. Saying either would be the lie.
            other => Outcome::Unknown(format!(
                "scxctl {verb} -s {sched} reported success and the result could not be \
                 confirmed: {}",
                other.describe()
            )),
        }
    }

    /// Hand scheduling back to the kernel's own class, and read back that it
    /// happened.
    ///
    /// The mirror of [`RealWriter::scx_load`], and newly load-bearing: until
    /// the verb above was fixed, nothing was ever attached, so this never had
    /// anything to stop.
    fn scx_stop(&self) -> Outcome {
        if self.dry_run {
            eprintln!("rimed: [dry-run] scxctl stop");
            return Outcome::Landed;
        }
        let bin = match self.scx_preflight("stop") {
            Ok(b) => b,
            Err(o) => return o,
        };
        // Nothing attached is not a failure to stop it — it is the state the
        // stop was for. Saying "refused" here would make every ordinary exit
        // on a machine whose scheduler never loaded look like a fault.
        if matches!(read_scx_state(&self.sys_root), ScxState::Disabled) {
            return Outcome::Landed;
        }
        let (ok, stderr) = match self.scxctl_once(&bin, &["stop"]) {
            Ok(r) => r,
            Err(e) => return Outcome::Refused(e),
        };
        if !ok {
            return Outcome::Refused(format!("scxctl stop: {stderr}"));
        }
        match self.scx_settle_until(&|s| matches!(s, ScxState::Disabled)) {
            ScxState::Disabled => Outcome::Landed,
            ScxState::Enabled { ops } => Outcome::Refused(format!(
                "scxctl stop reported success, but a scheduler is still attached ({}) \
                 after {:?}",
                ops.unwrap_or_else(|| "name not published".into()),
                self.scx_settle
            )),
            other => Outcome::Unknown(format!(
                "scxctl stop reported success and the result could not be confirmed: {}",
                other.describe()
            )),
        }
    }

    /// Put the machine back on the kernel's own scheduler after a sched-ext
    /// scheduler failed to load or was ejected, and READ BACK that it is.
    ///
    /// Unlike [`RealWriter::scx_stop`] this always runs `scxctl stop`: after
    /// an ejection the kernel reads `disabled` while `scx_loader` still thinks
    /// its scheduler runs, and only a stop puts the two back in step. The
    /// loader's "no scx scheduler running" is therefore an answer, not a
    /// refusal. Called at most once per failure, by the daemon; it never
    /// retries and never starts anything.
    ///
    /// The kernel decides the outcome: `Landed` only when `state` reads
    /// `disabled` afterwards, whatever `scxctl` said.
    fn scx_fallback(&self) -> Outcome {
        if self.dry_run {
            eprintln!("rimed: [dry-run] scxctl stop (sched-ext fallback)");
            return Outcome::Landed;
        }
        let said = match self.scx_preflight("stop (fallback)") {
            Ok(bin) => match self.scxctl_once(&bin, &["stop"]) {
                Ok((true, _)) => None,
                Ok((false, stderr)) if stderr.contains("no scx scheduler running") => None,
                Ok((false, stderr)) => Some(format!("scxctl stop: {stderr}")),
                Err(e) => Some(e),
            },
            // No scxctl to run. The kernel may still be on its own class (an
            // ejection puts it there by itself), so read it before refusing.
            Err(Outcome::Refused(why)) | Err(Outcome::Unknown(why)) => Some(why),
            Err(Outcome::Landed) => None,
        };
        match self.scx_settle_until(&|s| matches!(s, ScxState::Disabled)) {
            ScxState::Disabled => {
                if let Some(why) = &said {
                    eprintln!(
                        "rimed: scx fallback: {why} — but the kernel reads disabled, so its \
                         own scheduler is in charge"
                    );
                }
                Outcome::Landed
            }
            ScxState::Enabled { ops } => Outcome::Refused(format!(
                "{}a scheduler is still attached ({}) after {:?}",
                said.map(|w| format!("{w}; ")).unwrap_or_default(),
                ops.unwrap_or_else(|| "name not published".into()),
                self.scx_settle
            )),
            other => Outcome::Unknown(format!(
                "{}the result could not be confirmed: {}",
                said.map(|w| format!("{w}; ")).unwrap_or_default(),
                other.describe()
            )),
        }
    }

    fn run_nvidia_smi(&self, args: &[String]) -> Result<Outcome> {
        if self.dry_run {
            eprintln!("rimed: [dry-run] nvidia-smi {}", args.join(" "));
            return Ok(Outcome::Landed);
        }
        // Same guard as scxctl: a process spawn is not redirected by
        // `sys_root`, so a test with a live writer would lock the clocks of the
        // GPU it is running on.
        if !self.host_commands {
            eprintln!(
                "rimed: skip (host commands not enabled for this writer) nvidia-smi {}",
                args.join(" ")
            );
            return Ok(Outcome::Refused(
                "nvidia-smi: host commands not enabled for this writer".into(),
            ));
        }
        if !crate::gpu::nvidia_smi_available() {
            eprintln!("rimed: skip (nvidia-smi absent) nvidia-smi {}", args.join(" "));
            return Ok(Outcome::Refused("nvidia-smi: not installed".into()));
        }
        match std::process::Command::new("nvidia-smi").args(args).output() {
            Ok(out) if out.status.success() => Ok(Outcome::Landed),
            Ok(out) => {
                let stderr = String::from_utf8_lossy(&out.stderr).trim().to_string();
                eprintln!(
                    "rimed: nvidia-smi {} failed ({}): {stderr}",
                    args.join(" "),
                    out.status,
                );
                Ok(Outcome::Refused(format!(
                    "nvidia-smi: {} — {stderr}",
                    out.status
                )))
            }
            Err(e) => {
                eprintln!("rimed: nvidia-smi {} could not run: {e}", args.join(" "));
                Ok(Outcome::Refused(format!("nvidia-smi: {e}")))
            }
        }
    }

    /// Hand a fan back to firmware control. The ladder is the safety guarantee:
    /// prior `pwm*_enable` -> `2` (firmware automatic) -> `0` (no control, which
    /// the hwmon ABI defines as *full speed*), and if a manual mode is all the
    /// hardware offers, the duty cycle is driven to 255 rather than left low.
    /// No path through this function can leave a fan stopped.
    ///
    /// The outcome is any-landed, per [`Outcome`]: whichever rung of the ladder
    /// sticks, control was handed back.
    fn fan_safe_restore(
        &self,
        enable_path: Option<&str>,
        pwm_path: Option<&str>,
        prior_enable: Option<u8>,
        prior_pwm: Option<u8>,
    ) -> Result<Outcome> {
        let Some(enable) = enable_path else {
            // No enable attribute: the only lever is the duty cycle. Restore the
            // recorded value, or go to full speed if we never recorded one.
            let Some(pwm) = pwm_path else {
                return Ok(Outcome::Refused(
                    "fan restore: this fan exposes neither pwm_enable nor pwm".into(),
                ));
            };
            let v = prior_pwm.unwrap_or(255);
            return Ok(self.write_tolerant(Path::new(pwm), &v.to_string(), "fan restore pwm"));
        };
        let enable = Path::new(enable);

        // 1. The value the fan had before we touched it (usually 2 = firmware).
        if let Some(prior) = prior_enable {
            if self
                .write_tolerant(enable, &prior.to_string(), "fan restore enable")
                .landed()
            {
                // Manual mode was the *prior* state; put its duty cycle back too,
                // and never below full speed if we do not know what it was.
                if prior == 1 {
                    if let Some(pwm) = pwm_path {
                        let v = prior_pwm.unwrap_or(255);
                        self.write_tolerant(Path::new(pwm), &v.to_string(), "fan restore pwm");
                    }
                }
                return Ok(Outcome::Landed);
            }
        }
        // 2. Firmware automatic.
        if self.write_tolerant(enable, "2", "fan restore auto").landed() {
            return Ok(Outcome::Landed);
        }
        // 3. Last resort: full speed. Push the duty cycle up *first* so that a
        //    driver treating `0` as "manual, keep current pwm" still ends up
        //    with the fan spinning flat out.
        let mut landed = false;
        if let Some(pwm) = pwm_path {
            landed |= self
                .write_tolerant(Path::new(pwm), "255", "fan restore full-speed pwm")
                .landed();
        }
        let last = self.write_tolerant(enable, "0", "fan restore full-speed");
        if landed || last.landed() {
            return Ok(Outcome::Landed);
        }
        Ok(last)
    }

    /// Create a cgroup-v2 directory (if needed) and apply a cpuset to it.
    /// Enabling the `cpuset` controller in the parent's `subtree_control` is
    /// best-effort: on a systemd host the root cgroup may already delegate it.
    ///
    /// Any-landed, per [`Outcome`]: the cpuset that confines the game is
    /// `cpuset.cpus`, so a run where `cpuset.mems` alone stuck still changed
    /// the machine. Callers wanting the two separately have to plan them
    /// separately.
    fn cgroup_ensure(&self, path: &str, cpus: &str, mems: &str) -> Result<Outcome> {
        let dir = Path::new(path);
        if self.dry_run {
            eprintln!("rimed: [dry-run] cgroup {path}: cpuset.cpus={cpus} cpuset.mems={mems}");
            return Ok(Outcome::Landed);
        }
        if let Some(parent) = dir.parent() {
            let sc = parent.join("cgroup.subtree_control");
            if sc.exists() {
                // Only meaningful if cpuset is not already enabled; a duplicate
                // write is harmless and a rejection is tolerated.
                self.write_tolerant(&sc, "+cpuset", "cgroup subtree_control");
            }
        }
        if !dir.exists() {
            if let Err(e) = std::fs::create_dir_all(dir) {
                eprintln!("rimed: cgroup {path}: create failed: {e}");
                return Ok(Outcome::Refused(format!("cgroup {path}: create failed: {e}")));
            }
        }
        let mems = self.write_forced(&dir.join("cpuset.mems"), mems, "cpuset.mems");
        let cpus = self.write_forced(&dir.join("cpuset.cpus"), cpus, "cpuset.cpus");
        if mems.landed() || cpus.landed() {
            return Ok(Outcome::Landed);
        }
        Ok(cpus)
    }

    /// Move every process in the cgroup at `path` to `to`, or to the parent of
    /// `path` when `to` does not take it: systemd removes a scope once its last
    /// process has left, and the game may have been that.
    ///
    /// A process can fork while its cgroup is being read, so the list is read
    /// again until it is empty or a pass changes nothing.
    fn cgroup_evacuate(&self, path: &str, to: &str) -> Outcome {
        const PASSES: usize = 16;
        if self.dry_run {
            eprintln!("rimed: [dry-run] cgroup {path}: move what is left to {to}");
            return Outcome::Landed;
        }
        let dir = Path::new(path);
        let left = || -> Vec<String> {
            let text = std::fs::read_to_string(dir.join("cgroup.procs")).unwrap_or_default();
            text.split_whitespace().map(str::to_string).collect()
        };
        // One PID per write is all cgroup.procs takes.
        let join = |cgroup: &Path, pid: &str| {
            use std::io::Write;
            let f = std::fs::OpenOptions::new().append(true).open(cgroup.join("cgroup.procs"));
            f.and_then(|mut f| f.write_all(format!("{pid}\n").as_bytes()))
        };
        let mut before = Vec::new();
        for _ in 0..PASSES {
            let pids = left();
            if pids.is_empty() || pids == before {
                break;
            }
            for pid in &pids {
                if join(Path::new(to), pid).is_err() {
                    if let Some(parent) = dir.parent() {
                        // An error is a process that has ended, or one that the
                        // next pass finds again and the removal then names.
                        let _ = join(parent, pid);
                    }
                }
            }
            before = pids;
        }
        match left().len() {
            0 => Outcome::Landed,
            n => Outcome::Refused(format!("cgroup {path}: {n} process(es) could not be moved out")),
        }
    }

    /// Remove a cgroup directory. `rmdir` is all the kernel needs (its
    /// auto-populated attribute files do not block it); the `remove_dir_all`
    /// fallback exists for plain filesystems — test fixtures — and is only
    /// attempted when the directory holds no sub-directories, so a cgroup with
    /// children is never blown away.
    fn cgroup_remove(&self, path: &str) -> Result<Outcome> {
        let dir = Path::new(path);
        if self.dry_run {
            eprintln!("rimed: [dry-run] cgroup {path}: remove");
            return Ok(Outcome::Landed);
        }
        if !dir.exists() {
            // Already gone is the state this action asks for, so it landed.
            // Exit is idempotent by design and must not report a refusal for
            // running twice.
            return Ok(Outcome::Landed);
        }
        match std::fs::remove_dir(dir) {
            Ok(()) => return Ok(Outcome::Landed),
            Err(e) => {
                let has_subdirs = std::fs::read_dir(dir)
                    .map(|it| it.flatten().any(|e| e.path().is_dir()))
                    .unwrap_or(true);
                if has_subdirs {
                    eprintln!("rimed: cgroup {path}: remove skipped ({e}); it has child cgroups");
                    return Ok(Outcome::Refused(format!(
                        "cgroup {path}: has child cgroups ({e})"
                    )));
                }
                if let Err(e2) = std::fs::remove_dir_all(dir) {
                    eprintln!("rimed: cgroup {path}: remove skipped: {e} / {e2}");
                    return Ok(Outcome::Refused(format!("cgroup {path}: {e} / {e2}")));
                }
            }
        }
        Ok(Outcome::Landed)
    }
}

impl SysWriter for RealWriter {
    fn apply(&self, action: &Action) -> Result<Outcome> {
        match action {
            Action::Governor(g) => Ok(self.write_policy_attr(
                "scaling_governor",
                "scaling_available_governors",
                g,
                governor_ladder(g),
            )),
            Action::Epp(e) => Ok(self.write_policy_attr(
                "energy_performance_preference",
                "energy_performance_available_preferences",
                e,
                epp_ladder(e),
            )),
            Action::PlatformProfile(p) => Ok(self.write_platform_profile(p)),
            Action::CpuPowerLimit { pl1_w, pl2_w } => Ok(self.apply_cpu_power_limit(*pl1_w, *pl2_w)),
            Action::CpuPowerFirmware => Ok(self.apply_cpu_power_firmware()),
            Action::CpuBoost(on) => Ok(self.write_cpu_boost(*on)),
            Action::CpuMinFreq(floor) => Ok(self.write_cpu_min_freq(*floor)),
            Action::PowerSaveAttr { path, value, what } => {
                Ok(self.write_tolerant(Path::new(path), value, what))
            }
            Action::ChargeThresholds {
                start,
                stop,
                start_path,
                end_path,
            } => {
                // The stop threshold is written first AND last. First, because
                // some ECs refuse a start at or above the current stop, so a
                // window that moves up must widen before its start moves.
                // Last, because on msi-ec both attributes are ONE EC byte (the
                // start always reads stop - 10): whichever is written last
                // decides, and the stop is the one that protects the battery.
                // Written stop-then-start, a 60/80 window landed as 60/70 on
                // an MSI Katana.
                let mut last = Outcome::Refused(
                    "charge thresholds: this battery exposes neither attribute".into(),
                );
                let mut landed = false;
                let stop_s = stop.to_string();
                if let Some(end_path) = end_path {
                    last = self.write_if_present(Path::new(end_path), &stop_s);
                    landed |= last.landed();
                }
                if let Some(start_path) = start_path {
                    last = self.write_if_present(Path::new(start_path), &start.to_string());
                    landed |= last.landed();
                    if let Some(end_path) = end_path {
                        last = self.write_if_present(Path::new(end_path), &stop_s);
                        landed |= last.landed();
                    }
                }
                // Say what the battery actually holds when it is not what was
                // asked for (msi-ec: 60/80 becomes 70/80).
                if landed && !self.dry_run {
                    let read = |p: &Option<String>| {
                        p.as_deref()
                            .and_then(|p| std::fs::read_to_string(p).ok())
                            .map(|v| v.trim().to_string())
                    };
                    let (got_start, got_stop) = (read(start_path), read(end_path));
                    let differs = got_stop.as_deref().is_some_and(|v| v != stop_s)
                        || got_start.as_deref().is_some_and(|v| v != start.to_string());
                    if differs {
                        eprintln!(
                            "rimed: charge thresholds: asked {start}/{stop}, the battery holds {}/{} \
                             (this driver cannot hold that window)",
                            got_start.as_deref().unwrap_or("-"),
                            got_stop.as_deref().unwrap_or("-"),
                        );
                    }
                }
                // The last write decides the answer as well as the window:
                // where there is a stop, that is the stop. A start that landed
                // under a refused stop is not a charge limit.
                Ok(last)
            }

            // ── M6 ───────────────────────────────────────────────────────────
            Action::FanPwmEnable { path, value } => Ok(self.write_tolerant(
                Path::new(path),
                &value.to_string(),
                "pwm_enable",
            )),
            Action::FanPwm { path, value } => {
                Ok(self.write_tolerant(Path::new(path), &value.to_string(), "pwm"))
            }
            Action::FanVendorAttr { path, value, what } => {
                Ok(self.write_tolerant(Path::new(path), value, what))
            }
            // Tolerant like the fan attributes, and for the same reason: a
            // driver that refuses a GPU knob (an amdgpu built without the
            // manual DPM feature mask, an i915 that clamps a floor differently
            // than its own published limits) must not abort the rest of a game
            // plan, least of all the plan that puts the machine back.
            Action::GpuSysfsAttr { path, value, what } => {
                Ok(self.write_tolerant(Path::new(path), value, what))
            }
            Action::FanSafeRestore {
                enable_path,
                pwm_path,
                prior_enable,
                prior_pwm,
            } => self.fan_safe_restore(
                enable_path.as_deref(),
                pwm_path.as_deref(),
                *prior_enable,
                *prior_pwm,
            ),
            Action::NvidiaPersistence { gpu, enabled } => self.run_nvidia_smi(&[
                "-i".into(),
                gpu.to_string(),
                "-pm".into(),
                u8::from(*enabled).to_string(),
            ]),
            Action::NvidiaLockGraphics {
                gpu,
                min_mhz,
                max_mhz,
            } => self.run_nvidia_smi(&[
                "-i".into(),
                gpu.to_string(),
                "-lgc".into(),
                format!("{min_mhz},{max_mhz}"),
            ]),
            Action::NvidiaLockMemory {
                gpu,
                min_mhz,
                max_mhz,
            } => self.run_nvidia_smi(&[
                "-i".into(),
                gpu.to_string(),
                "-lmc".into(),
                format!("{min_mhz},{max_mhz}"),
            ]),
            Action::NvidiaResetGraphics { gpu } => {
                self.run_nvidia_smi(&["-i".into(), gpu.to_string(), "-rgc".into()])
            }
            Action::NvidiaResetMemory { gpu } => {
                self.run_nvidia_smi(&["-i".into(), gpu.to_string(), "-rmc".into()])
            }
            // The ONE action that is exactly one write, which is why the
            // game-mode report counts these and nothing else.
            Action::IrqAffinity { path, cpus } => {
                Ok(self.write_tolerant(Path::new(path), cpus, "irq affinity"))
            }
            Action::CgroupEnsure { path, cpus, mems } => self.cgroup_ensure(path, cpus, mems),
            Action::CgroupAttach { path, pid } => Ok(self.write_forced(
                &Path::new(path).join("cgroup.procs"),
                &pid.to_string(),
                "cgroup attach",
            )),
            Action::CgroupEvacuate { path, to } => Ok(self.cgroup_evacuate(path, to)),
            Action::CgroupRemove { path } => self.cgroup_remove(path),
            Action::ScxSwitch { sched } => Ok(self.scx_load(sched)),
            Action::ScxStop => Ok(self.scx_stop()),
            Action::ScxFallback => Ok(self.scx_fallback()),
        }
    }

    fn record_game_exit(&self, exit: &[Action]) {
        let Some(dir) = self.run_dir().filter(|_| !self.dry_run) else { return };
        let path = dir.join(leftover::GAME_FILE);
        if exit.is_empty() {
            leftover::remove(&path);
        } else if let Err(e) = leftover::write(&path, exit) {
            eprintln!("rimed: game: cannot record how to undo this session ({e}); a crash would leave it in place");
        }
    }

    fn is_live(&self) -> bool {
        !self.dry_run
    }

    fn scx_state(&self) -> ScxState {
        read_scx_state(&self.sys_root)
    }

    fn kmsg_mark(&self) -> Option<u64> {
        kmsg_last_seq(&read_kmsg(self.kmsg_path.as_deref()?)?)
    }

    fn scx_kernel_reason(&self, since: Option<u64>) -> Option<String> {
        scx_disable_reason(&read_kmsg(self.kmsg_path.as_deref()?)?, since)
    }

    fn scx_enable_seq(&self) -> Option<u64> {
        read_scx_enable_seq(&self.sys_root)
    }
}

// ── capability probing: what does this kernel actually accept? ───────────────

/// Whether `systemctl is-enabled`'s answer means that the unit starts at boot.
fn is_enabled(state: &str) -> bool {
    matches!(state, "enabled" | "enabled-runtime")
}

fn read_u64(path: &Path) -> Option<u64> {
    std::fs::read_to_string(path).ok()?.trim().parse().ok()
}

/// Read a whitespace-separated sysfs list (`scaling_available_governors` and
/// friends). `None` when the attribute does not exist — which means "the driver
/// publishes no list", not "the list is empty".
fn read_tokens(path: &Path) -> Option<Vec<String>> {
    let text = std::fs::read_to_string(path).ok()?;
    Some(
        text.split_whitespace()
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty())
            .collect(),
    )
}

/// The first of `value` then `ladder` that appears in `available`.
fn pick_supported(value: &str, ladder: &[&str], available: &[String]) -> Option<String> {
    let has = |c: &str| available.iter().any(|a| a.eq_ignore_ascii_case(c));
    if has(value) {
        return Some(value.to_string());
    }
    ladder
        .iter()
        .find(|c| has(c))
        .map(|c| (*c).to_string())
}

/// Fallbacks for a `scaling_governor` value.
///
/// `performance` and `powersave` are near-universal, but they are not
/// guaranteed: a kernel can be built without `CPU_FREQ_GOV_POWERSAVE`, and some
/// ARM defconfigs ship only `schedutil` plus `performance`. Substituting the
/// nearest governor in the same direction beats writing `EINVAL` at the driver.
fn governor_ladder(value: &str) -> &'static [&'static str] {
    match value.to_ascii_lowercase().as_str() {
        "performance" => &["performance", "schedutil", "ondemand"],
        "powersave" => &["powersave", "schedutil", "conservative", "ondemand"],
        "schedutil" => &["schedutil", "ondemand", "powersave"],
        "ondemand" => &["ondemand", "schedutil", "conservative"],
        "conservative" => &["conservative", "ondemand", "schedutil", "powersave"],
        _ => &["schedutil", "ondemand", "powersave"],
    }
}

/// Fallbacks for an `energy_performance_preference` value.
///
/// The four canonical strings (`performance`, `balance_performance`,
/// `balance_power`, `power`) are what `intel_pstate` and `amd-pstate` publish,
/// but a driver in a different operating mode may offer only a subset, and
/// `default` is always a safe landing spot.
fn epp_ladder(value: &str) -> &'static [&'static str] {
    match value.to_ascii_lowercase().as_str() {
        "performance" => &["performance", "balance_performance", "default"],
        "balance_performance" => &["balance_performance", "performance", "default"],
        "balance_power" => &["balance_power", "balance_performance", "default"],
        "power" => &["power", "balance_power", "default"],
        _ => &["default", "balance_performance"],
    }
}

/// Synonyms for an ACPI `platform_profile` value, ordered by how close they are
/// to the intent. The vocabulary differs per vendor: `low-power` on one
/// machine, `quiet` or `cool` on another, and `balanced-performance` sits
/// between `balanced` and `performance` on newer firmware.
fn platform_profile_ladder(value: &str) -> &'static [&'static str] {
    match value.to_ascii_lowercase().as_str() {
        "performance" => &["performance", "balanced-performance", "balanced"],
        "balanced-performance" => &["balanced-performance", "performance", "balanced"],
        "balanced" => &["balanced", "balanced-performance", "quiet", "performance"],
        "low-power" => &["low-power", "quiet", "cool", "balanced"],
        "quiet" => &["quiet", "low-power", "cool", "balanced"],
        "cool" => &["cool", "quiet", "low-power", "balanced"],
        _ => &["balanced"],
    }
}

/// The msi-ec `shift_mode` for an ACPI `platform_profile` value.
///
/// msi-ec names its modes `turbo`, `sport`, `comfort` and `eco`, and each EC
/// configuration offers a subset; nothing maps to `sport`. Every performance
/// synonym asks for `turbo`, `balanced` for `comfort`, every frugal synonym
/// (and the `power-saver` tier ID) for `eco`.
fn msi_shift_mode_for(value: &str) -> &'static str {
    match value.to_ascii_lowercase().as_str() {
        "performance" | "balanced-performance" => "turbo",
        "low-power" | "quiet" | "cool" | "power-saver" => "eco",
        _ => "comfort",
    }
}

/// Records intended actions without touching anything. The backbone of the
/// unit tests.
#[derive(Default)]
pub struct MockWriter {
    actions: Mutex<Vec<Action>>,
}

impl MockWriter {
    pub fn new() -> MockWriter {
        MockWriter::default()
    }

    /// A snapshot of every action applied so far, in order.
    pub fn recorded(&self) -> Vec<Action> {
        self.actions.lock().unwrap().clone()
    }

    /// Clear the record.
    pub fn clear(&self) {
        self.actions.lock().unwrap().clear();
    }
}

impl SysWriter for MockWriter {
    /// Always [`Outcome::Landed`]: the mock's contract is that the plan is
    /// recorded exactly as issued. A test that needs a *refusing* writer builds
    /// one — see the game-status tests in `rimed/src/game.rs`, which is the
    /// case a mock that could refuse would have made ambiguous.
    fn apply(&self, action: &Action) -> Result<Outcome> {
        self.actions.lock().unwrap().push(action.clone());
        Ok(Outcome::Landed)
    }

    // `scx_state` is left at the trait default, which is
    // `ScxState::Unreadable`. That is the truthful answer for a writer that
    // touches nothing, and it means a plan applied through the mock reports
    // sched-ext as `unknown` rather than as loaded — a recorded intention is
    // not a scheduler. A test that wants a definite state implements the trait
    // itself; `rimed/src/game.rs` does exactly that for all three.
}

#[cfg(test)]
mod host_command_tests {
    use super::*;

    // The guard these assert exists because running the game-mode tests raised
    // a burst of polkit prompts on the developer's desktop: `scxctl` is a D-Bus
    // client for `scx_loader`, whose action is not passwordless, and a test
    // applying `ScxSwitch` through a live writer invoked it for real. `sys_root`
    // could not prevent it — a process spawn has no root to redirect.

    #[test]
    fn a_writer_does_not_run_host_commands_unless_it_is_the_daemons() {
        assert!(
            !RealWriter::new(false).runs_host_commands(),
            "the default must be OFF: this is the constructor tests reach for"
        );
        assert!(!RealWriter::new(true).runs_host_commands());
        assert!(!RealWriter::with_root(false, "/tmp/fixture").runs_host_commands());
        assert!(!RealWriter::with_root(true, "/tmp/fixture").runs_host_commands());
    }

    #[test]
    fn the_daemons_writer_does_run_them() {
        // Otherwise the guard has quietly disabled game mode in production,
        // which is the failure mode of fixing this the lazy way.
        assert!(RealWriter::for_daemon(false).runs_host_commands());
        assert!(RealWriter::for_daemon(true).runs_host_commands());
    }

    #[test]
    fn dry_run_is_still_independent_of_host_commands() {
        // Two separate axes: dry-run says "plan only", host-commands says "you
        // may leave this process". A daemon in dry-run must do neither.
        let d = RealWriter::for_daemon(true);
        assert!(d.is_dry_run());
        assert!(d.runs_host_commands());
        let live = RealWriter::for_daemon(false);
        assert!(!live.is_dry_run());
    }

    #[test]
    fn scx_and_nvidia_actions_are_accepted_and_skipped_rather_than_failing() {
        // A skipped host command must not abort a plan: the rest of game mode
        // (cpuset, IRQ affinity) is the part that matters, and a restore plan
        // that aborts half way is worse than one that logs a skip.
        //
        // This runs on the test host with host commands OFF, so it is also the
        // assertion that these two actions cannot touch it.
        let w = RealWriter::new(false);
        assert!(w
            .apply(&Action::ScxSwitch {
                sched: "scx_lavd".into()
            })
            .is_ok());
        assert!(w.apply(&Action::ScxStop).is_ok());
    }
}

#[cfg(test)]
mod outcome_tests {
    use super::*;

    /// A scratch directory that cleans itself up.
    struct Tmp(PathBuf);
    impl Tmp {
        fn new(tag: &str) -> Tmp {
            let p = std::env::temp_dir().join(format!(
                "rimed-outcome-{tag}-{}-{:?}",
                std::process::id(),
                std::thread::current().id()
            ));
            std::fs::remove_dir_all(&p).ok();
            std::fs::create_dir_all(&p).unwrap();
            Tmp(p)
        }
    }
    impl Drop for Tmp {
        fn drop(&mut self) {
            std::fs::remove_dir_all(&self.0).ok();
        }
    }

    // ── the outcome of a write is reported, not assumed ─────────────────────
    //
    // These exist because `apply` used to return `Ok(())` whether or not the
    // value reached the machine, and `rime game status` then reported the
    // PLANNED number of steered interrupts as if it had measured them. On a
    // machine that refuses every affinity write — kernel-managed MSI-X queues
    // return -EIO — status said "N IRQs steered" having steered none.
    //
    // The refusal is produced by pointing the action at a DIRECTORY. `write(2)`
    // on a directory fails with EISDIR for every user including root, so this
    // asserts the same thing whether the suite runs as the developer or in a
    // root container. A `chmod 0444` fixture would not: root ignores the mode
    // bits, and the test would silently invert in CI.

    #[test]
    fn an_irq_write_that_lands_reports_that_it_landed() {
        let t = Tmp::new("irq-landed");
        let path = t.0.join("smp_affinity_list");
        std::fs::write(&path, "0-19\n").unwrap();
        let w = RealWriter::new(false);
        assert_eq!(
            w.apply(&Action::IrqAffinity {
                path: path.to_string_lossy().to_string(),
                cpus: "12-19".into(),
            })
            .unwrap(),
            Outcome::Landed
        );
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "12-19");
    }

    #[test]
    fn an_irq_write_the_kernel_refuses_reports_the_refusal_and_the_reason() {
        let t = Tmp::new("irq-refused");
        // A directory: present, so the existence check passes, and unwritable
        // for anyone — which is exactly what a kernel-managed interrupt looks
        // like from here.
        let path = t.0.join("smp_affinity_list");
        std::fs::create_dir_all(&path).unwrap();
        let w = RealWriter::new(false);
        let outcome = w
            .apply(&Action::IrqAffinity {
                path: path.to_string_lossy().to_string(),
                cpus: "12-19".into(),
            })
            .unwrap();
        assert!(!outcome.landed(), "a refused write must not report landing");
        let Outcome::Refused(why) = outcome else {
            unreachable!("checked by the assertion above")
        };
        assert!(
            why.contains("irq affinity"),
            "the reason must name the knob: {why}"
        );
    }

    #[test]
    fn an_absent_attribute_is_a_refusal_rather_than_a_silent_success() {
        let t = Tmp::new("irq-absent");
        let w = RealWriter::new(false);
        let outcome = w
            .apply(&Action::IrqAffinity {
                path: t.0.join("no/such/smp_affinity_list").to_string_lossy().to_string(),
                cpus: "12-19".into(),
            })
            .unwrap();
        assert!(
            !outcome.landed(),
            "an attribute this machine does not have cannot have been written"
        );
    }

    #[test]
    fn a_refused_action_is_still_not_an_error() {
        // The tolerance this whole module is built on: a knob the hardware
        // refuses must never abort the rest of a plan, least of all a restore
        // plan. Reporting the refusal is a REPORTING change, not a change to
        // what aborts.
        let t = Tmp::new("irq-tolerant");
        let path = t.0.join("smp_affinity_list");
        std::fs::create_dir_all(&path).unwrap();
        let w = RealWriter::new(false);
        let plan = [
            Action::IrqAffinity {
                path: path.to_string_lossy().to_string(),
                cpus: "12-19".into(),
            },
            Action::ScxStop,
        ];
        assert!(
            w.apply_all(&plan).is_ok(),
            "a refused write must not abort the plan behind it"
        );
    }
}

// ── sched-ext: the verb, and the read-back ──────────────────────────────────
//
// The defect these close, in one sentence: Gaming Mode ran `scxctl switch`
// where the machine needed `scxctl start`, so it had NEVER loaded a scheduler
// on any boot since the feature landed — and the only surface that reported
// sched-ext said it had, because that sentence came out of the plan.
//
// Nothing here touches a real scheduler. The writer under test is rooted at a
// fixture sysfs AND handed a fake `scxctl` that writes into that fixture, so
// every one of the five states is reachable on any machine, including a
// kernel with no sched_ext at all. That matters beyond convenience: the
// production guard exists because a live writer in a test reached the
// developer's own scheduler through a process spawn, and `for_scx_test` is
// `#[cfg(test)]` so it cannot be the thing that reopens that door.
#[cfg(test)]
mod scx_tests {
    use super::*;
    use std::time::Duration;

    /// Serialises this module.
    ///
    /// These tests write a small executable and then run it. `fork` in ANOTHER
    /// thread duplicates every open fd, so a sibling test's still-open write
    /// handle to its own fake is enough to make `execve` here fail with
    /// ETXTBSY — a flake with nothing to do with what is being asserted. One
    /// lock across the module removes the overlap, and the module runs in
    /// about two tenths of a second either way.
    ///
    /// Poisoning is stepped over deliberately: one genuine failure must not
    /// turn into sixteen spurious ones that hide it.
    static SCX_LOCK: Mutex<()> = Mutex::new(());

    fn serial() -> std::sync::MutexGuard<'static, ()> {
        SCX_LOCK.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// A fixture sysfs plus a fake `scxctl`, cleaned up on drop.
    struct Lab {
        root: PathBuf,
    }

    impl Lab {
        fn new(tag: &str) -> Lab {
            let root = std::env::temp_dir().join(format!(
                "rimed-scx-{tag}-{}-{:?}",
                std::process::id(),
                std::thread::current().id()
            ));
            std::fs::remove_dir_all(&root).ok();
            std::fs::create_dir_all(&root).unwrap();
            Lab { root }
        }

        fn sys(&self) -> PathBuf {
            self.root.join("sys")
        }

        fn scx_dir(&self) -> PathBuf {
            self.sys().join("kernel/sched_ext")
        }

        /// A kernel that has sched_ext, in the given `state`.
        fn with_sched_ext(&self, state: &str) -> &Lab {
            std::fs::create_dir_all(self.scx_dir()).unwrap();
            std::fs::write(self.scx_dir().join("state"), format!("{state}\n")).unwrap();
            self
        }

        /// `root/ops`, the struct_ops name — note it is `lavd`, not
        /// `scx_lavd`.
        fn with_ops(&self, ops: &str) -> &Lab {
            std::fs::create_dir_all(self.scx_dir().join("root")).unwrap();
            std::fs::write(self.scx_dir().join("root/ops"), format!("{ops}\n")).unwrap();
            self
        }

        /// Install a fake `scxctl`.
        ///
        /// `behaviour` is a shell fragment run with `$1` as the verb. The
        /// refusal texts are the REAL ones, lifted verbatim out of the shipped
        /// `scxctl` 1.1.2 binary (and the first of them out of katana's
        /// journal), because a test that invents an error string does not test
        /// the branch that reads it.
        fn scxctl(&self, behaviour: &str) -> PathBuf {
            let bin = self.root.join("scxctl");
            std::fs::write(&bin, format!("#!/bin/sh\n{behaviour}\n")).unwrap();
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                std::fs::set_permissions(&bin, std::fs::Permissions::from_mode(0o755)).unwrap();
            }
            bin
        }

        /// A writer over this lab. The settle budget is tiny so the refusal
        /// cases do not each wait two real seconds for a state that is never
        /// coming.
        fn writer(&self, scxctl: &Path) -> RealWriter {
            RealWriter::for_scx_test(self.sys(), scxctl, Duration::from_millis(120))
        }
    }

    impl Drop for Lab {
        fn drop(&mut self) {
            std::fs::remove_dir_all(&self.root).ok();
        }
    }

    /// The fake that behaves like the real loader: `start` works when nothing
    /// is running, `switch` works when something is, each refuses in the
    /// other's state, and a success actually changes the fixture's `state`.
    const HONEST: &str = r#"
sys="$RIME_TEST_SCX_DIR"
state=$(cat "$sys/state" 2>/dev/null || echo disabled)
case "$1" in
  start)
    if [ "$state" = enabled ]; then
      echo "error: scx scheduler already running, use 'switch' instead of 'start'" >&2
      exit 1
    fi
    echo enabled > "$sys/state"; mkdir -p "$sys/root"; echo lavd > "$sys/root/ops"; exit 0 ;;
  switch)
    if [ "$state" != enabled ]; then
      echo "error: no scx scheduler running, use 'start' instead of 'switch'" >&2
      exit 1
    fi
    echo enabled > "$sys/state"; mkdir -p "$sys/root"; echo lavd > "$sys/root/ops"; exit 0 ;;
  stop)
    echo disabled > "$sys/state"; rm -rf "$sys/root"; exit 0 ;;
esac
exit 64
"#;

    fn honest(lab: &Lab) -> PathBuf {
        let dir = lab.scx_dir();
        lab.scxctl(&format!(
            "RIME_TEST_SCX_DIR='{}'\n{HONEST}",
            dir.display()
        ))
    }

    /// Record the argv the writer chose, and do nothing else.
    fn recorder(lab: &Lab, log: &Path, exit: u8) -> PathBuf {
        lab.scxctl(&format!(
            "echo \"$@\" >> '{}'\nexit {exit}\n",
            log.display()
        ))
    }

    // ── case 1: nothing running. The whole defect. ──────────────────────────

    #[test]
    fn a_kernel_with_no_scheduler_running_gets_start_and_not_switch() {
        let _serial = serial();
        // THE bug: `switch` was hardcoded, and `switch` is precisely the verb
        // that cannot work from `disabled`. This asserts the argv, not just
        // the outcome, because "it worked" could be true for the wrong reason.
        let lab = Lab::new("verb-start");
        lab.with_sched_ext("disabled");
        let log = lab.root.join("argv");
        let w = lab.writer(&recorder(&lab, &log, 0));
        let _ = w.apply(&Action::ScxSwitch {
            sched: "scx_lavd".into(),
        });
        let argv = std::fs::read_to_string(&log).unwrap_or_default();
        assert!(
            argv.starts_with("start -s scx_lavd"),
            "from `disabled` the verb must be `start`, got: {argv:?}"
        );
        assert!(
            !argv.starts_with("switch"),
            "`switch` from `disabled` is the shipped defect: {argv:?}"
        );
    }

    #[test]
    fn starting_a_scheduler_from_disabled_lands_and_the_kernel_agrees() {
        let _serial = serial();
        let lab = Lab::new("start-lands");
        lab.with_sched_ext("disabled");
        let w = lab.writer(&honest(&lab));
        assert_eq!(
            w.apply(&Action::ScxSwitch {
                sched: "scx_lavd".into()
            })
            .unwrap(),
            Outcome::Landed
        );
        assert_eq!(
            w.scx_state(),
            ScxState::Enabled {
                ops: Some("lavd".into())
            },
            "and the state the daemon reads back must be the kernel's, not the command's"
        );
    }

    // ── case 2: one already running ─────────────────────────────────────────

    #[test]
    fn a_scheduler_already_running_gets_switch_and_not_start() {
        let _serial = serial();
        let lab = Lab::new("verb-switch");
        lab.with_sched_ext("enabled");
        lab.with_ops("rusty");
        let log = lab.root.join("argv");
        let w = lab.writer(&recorder(&lab, &log, 0));
        let _ = w.apply(&Action::ScxSwitch {
            sched: "scx_lavd".into(),
        });
        let argv = std::fs::read_to_string(&log).unwrap_or_default();
        assert!(
            argv.starts_with("switch -s scx_lavd"),
            "from `enabled` the verb must be `switch`, got: {argv:?}"
        );
    }

    #[test]
    fn the_wrong_verb_is_retried_on_the_one_the_loader_names_and_only_once() {
        let _serial = serial();
        // The state can move between the read and the call, and it can be
        // unreadable at the read. scx_loader's refusal names the verb it
        // wanted, so taking it at its word is not a second guess — but it is
        // capped at one retry so a loader that ping-pongs cannot spin.
        let lab = Lab::new("retry");
        // `state` says disabled, so the writer opens with `start` — and the
        // fake refuses it as though something were running.
        lab.with_sched_ext("disabled");
        let log = lab.root.join("argv");
        let bin = lab.scxctl(&format!(
            r#"echo "$@" >> '{}'
if [ "$1" = start ]; then
  echo "error: scx scheduler already running, use 'switch' instead of 'start'" >&2
  exit 1
fi
echo enabled > '{}/state'
exit 0
"#,
            log.display(),
            lab.scx_dir().display()
        ));
        let w = lab.writer(&bin);
        let out = w
            .apply(&Action::ScxSwitch {
                sched: "scx_lavd".into(),
            })
            .unwrap();
        let argv = std::fs::read_to_string(&log).unwrap_or_default();
        let calls: Vec<&str> = argv.lines().collect();
        assert_eq!(
            calls.len(),
            2,
            "exactly one retry, no more and no fewer: {calls:?}"
        );
        assert!(calls[0].starts_with("start"), "{calls:?}");
        assert!(calls[1].starts_with("switch"), "{calls:?}");
        assert_eq!(out, Outcome::Landed, "and the retry's result is the result");
    }

    #[test]
    fn a_refusal_the_loader_does_not_name_a_verb_for_is_not_retried() {
        let _serial = serial();
        // Only the two "use X instead of Y" messages justify a second call.
        // Retrying on any failure would turn one refusal into two, and hide
        // the real reason behind the second one's.
        let lab = Lab::new("no-retry");
        lab.with_sched_ext("disabled");
        let log = lab.root.join("argv");
        let bin = lab.scxctl(&format!(
            "echo \"$@\" >> '{}'\necho 'error: scheduler not found' >&2\nexit 1\n",
            log.display()
        ));
        let w = lab.writer(&bin);
        let out = w
            .apply(&Action::ScxSwitch {
                sched: "scx_nonesuch".into(),
            })
            .unwrap();
        assert_eq!(
            std::fs::read_to_string(&log).unwrap_or_default().lines().count(),
            1,
            "an unrelated refusal must not be retried"
        );
        let Outcome::Refused(why) = out else {
            panic!("expected Refused, got {out:?}");
        };
        assert!(why.contains("scheduler not found"), "{why}");
    }

    // ── case 3: the command lies. This is the one that matters. ─────────────

    #[test]
    fn a_command_that_exits_zero_and_changes_nothing_is_refused_not_landed() {
        let _serial = serial();
        // `scxctl` exiting 0 is a fact about `scxctl`. If the kernel still
        // reads `disabled` afterwards, no scheduler attached — and reporting
        // that as success is the entire defect this unit exists for, in its
        // general form.
        let lab = Lab::new("liar");
        lab.with_sched_ext("disabled");
        let w = lab.writer(&lab.scxctl("exit 0"));
        let out = w
            .apply(&Action::ScxSwitch {
                sched: "scx_lavd".into(),
            })
            .unwrap();
        let Outcome::Refused(why) = out else {
            panic!("a success that changed nothing must not be Landed: {out:?}");
        };
        assert!(
            why.contains("reported success") && why.contains("still") && why.contains("disabled"),
            "and the reason must say the command succeeded and the machine did not move: {why}"
        );
    }

    #[test]
    fn only_the_settle_timeout_is_a_refusal_the_daemon_may_wait_out() {
        let _serial = serial();
        // A scheduler that is still loading reads `disabled` until it attaches,
        // so this refusal is "not yet", and the daemon must be able to tell it
        // from scxctl saying no.
        let lab = Lab::new("settle-timeout");
        lab.with_sched_ext("disabled");
        let w = lab.writer(&lab.scxctl("exit 0"));
        let out = w
            .apply(&Action::ScxSwitch {
                sched: "scx_lavd".into(),
            })
            .unwrap();
        let Outcome::Refused(why) = out else {
            panic!("expected Refused, got {out:?}");
        };
        assert!(scx_refusal_is_settle_timeout(&why), "{why}");
        // scxctl itself refusing is final.
        let lab = Lab::new("settle-final");
        lab.with_sched_ext("disabled");
        let w = lab.writer(&lab.scxctl("echo 'Error: scheduler not found' >&2; exit 1"));
        let Outcome::Refused(why) = w
            .apply(&Action::ScxSwitch {
                sched: "scx_lavd".into(),
            })
            .unwrap()
        else {
            panic!("expected Refused");
        };
        assert!(!scx_refusal_is_settle_timeout(&why), "{why}");
    }

    #[test]
    fn a_switch_waits_for_the_requested_scheduler_not_for_the_one_it_replaces() {
        let _serial = serial();
        // `switch` from rusty to lavd: the kernel reads `enabled` throughout,
        // with rusty's ops until the swap lands. Waiting for "any scheduler"
        // returns before the swap, and the daemon then reads rusty.
        let lab = Lab::new("switch-wait");
        lab.with_sched_ext("enabled").with_ops("rusty_1.1.4_x86_64_unknown_linux_gnu");
        let ops = lab.scx_dir().join("root/ops");
        let bin = lab.scxctl(&format!(
            // Written beside and renamed over: a shell `>` truncates first, and a poll that
            // lands in that window reads an empty `ops` (= "attached, name unknown", which
            // ends the wait by design), so the test failed under load. sysfs never truncates.
            "( sleep 0.3; echo lavd_1.1.4_x86_64_unknown_linux_gnu > '{0}.new' && mv '{0}.new' '{0}' ) >/dev/null 2>&1 &\nexit 0\n",
            ops.display()
        ));
        let w = RealWriter::for_scx_test(lab.sys(), &bin, Duration::from_secs(3));
        let out = w
            .apply(&Action::ScxSwitch {
                sched: "scx_lavd".into(),
            })
            .unwrap();
        assert_eq!(out, Outcome::Landed);
        match read_scx_state(&lab.sys()) {
            ScxState::Enabled { ops: Some(o) } => {
                assert!(scx_ops_matches(&o, "scx_lavd"), "returned before the swap: {o}")
            }
            other => panic!("{other:?}"),
        }
    }

    // ── case 4: cannot tell ─────────────────────────────────────────────────

    #[test]
    fn a_state_that_cannot_be_read_back_is_unknown_and_is_not_a_landing() {
        let _serial = serial();
        // sched_ext is present, `state` is not readable. That is neither
        // "loaded" nor "not loaded", and the third answer is the point.
        let lab = Lab::new("unknown");
        std::fs::create_dir_all(lab.scx_dir()).unwrap();
        // A directory where `state` should be: every read of it fails, and it
        // fails with something that is not NotFound.
        std::fs::create_dir_all(lab.scx_dir().join("state")).unwrap();
        let w = lab.writer(&lab.scxctl("exit 0"));
        let out = w
            .apply(&Action::ScxSwitch {
                sched: "scx_lavd".into(),
            })
            .unwrap();
        let Outcome::Unknown(why) = out.clone() else {
            panic!("an unreadable state must be Unknown, got {out:?}");
        };
        assert!(
            why.contains("could not be confirmed"),
            "and it must say so: {why}"
        );
        assert!(
            !out.landed(),
            "Unknown must never count as a landing — that is the collapse being fixed"
        );
    }

    #[test]
    fn a_scheduler_stuck_enabling_is_unknown_rather_than_rounded_to_a_yes_or_a_no() {
        let _serial = serial();
        let lab = Lab::new("influx");
        lab.with_sched_ext("disabled");
        let w = lab.writer(&lab.scxctl(&format!(
            "echo enabling > '{}/state'\nexit 0\n",
            lab.scx_dir().display()
        )));
        let out = w
            .apply(&Action::ScxSwitch {
                sched: "scx_lavd".into(),
            })
            .unwrap();
        assert!(
            matches!(out, Outcome::Unknown(_)),
            "`enabling` is mid-transition, not an answer: {out:?}"
        );
    }

    // ── case 5: no sched_ext in this kernel at all ──────────────────────────

    #[test]
    fn a_kernel_without_sched_ext_refuses_before_spawning_anything() {
        let _serial = serial();
        // No /sys/kernel/sched_ext. `scxctl` must not even be run: on such a
        // machine it fails confusingly, and the useful sentence is the one
        // naming the kernel config.
        let lab = Lab::new("nosupport");
        std::fs::create_dir_all(lab.sys()).unwrap();
        let log = lab.root.join("argv");
        let w = lab.writer(&recorder(&lab, &log, 0));
        let out = w
            .apply(&Action::ScxSwitch {
                sched: "scx_lavd".into(),
            })
            .unwrap();
        let Outcome::Refused(why) = out else {
            panic!("expected Refused, got {out:?}");
        };
        assert!(
            why.contains("CONFIG_SCHED_CLASS_EXT"),
            "the reason must name what is missing: {why}"
        );
        assert!(
            !log.exists(),
            "scxctl must not be spawned on a kernel that has no sched_ext"
        );
        assert_eq!(w.scx_state(), ScxState::Unsupported);
    }

    #[test]
    fn an_absent_scxctl_is_refused_and_named() {
        let _serial = serial();
        let lab = Lab::new("noscxctl");
        lab.with_sched_ext("disabled");
        let w = lab.writer(&lab.root.join("scxctl-that-is-not-there"));
        let out = w
            .apply(&Action::ScxSwitch {
                sched: "scx_lavd".into(),
            })
            .unwrap();
        assert_eq!(out, Outcome::Refused("scxctl: not installed".into()));
    }

    // ── the exit half, which only now does anything ─────────────────────────

    #[test]
    fn stopping_reads_back_that_the_scheduler_actually_went_away() {
        let _serial = serial();
        let lab = Lab::new("stop");
        lab.with_sched_ext("disabled");
        let bin = honest(&lab);
        let w = lab.writer(&bin);
        w.apply(&Action::ScxSwitch {
            sched: "scx_lavd".into(),
        })
        .unwrap();
        assert_eq!(w.apply(&Action::ScxStop).unwrap(), Outcome::Landed);
        assert_eq!(w.scx_state(), ScxState::Disabled);
    }

    #[test]
    fn a_stop_that_leaves_the_scheduler_attached_is_refused() {
        let _serial = serial();
        let lab = Lab::new("stop-liar");
        lab.with_sched_ext("enabled");
        lab.with_ops("lavd");
        let w = lab.writer(&lab.scxctl("exit 0"));
        let out = w.apply(&Action::ScxStop).unwrap();
        let Outcome::Refused(why) = out else {
            panic!("a stop that stopped nothing must not be Landed: {out:?}");
        };
        assert!(why.contains("still attached"), "{why}");
    }

    #[test]
    fn stopping_when_nothing_is_attached_lands_without_running_anything() {
        let _serial = serial();
        // The ordinary exit on a machine whose scheduler never loaded. It is
        // not a failure to stop something that is not running, and reporting
        // one would make every such exit look like a fault.
        let lab = Lab::new("stop-noop");
        lab.with_sched_ext("disabled");
        let log = lab.root.join("argv");
        let w = lab.writer(&recorder(&lab, &log, 1));
        assert_eq!(w.apply(&Action::ScxStop).unwrap(), Outcome::Landed);
        assert!(!log.exists(), "nothing to stop means nothing to run");
    }

    // ── reading the kernel, in its own right ────────────────────────────────

    #[test]
    fn read_scx_state_tells_absence_from_a_refused_read() {
        let _serial = serial();
        // The rule this program has broken about fourteen times: a failed stat
        // is not an absent feature. Both used to land on the same answer.
        let lab = Lab::new("read");
        std::fs::create_dir_all(lab.sys()).unwrap();
        assert_eq!(read_scx_state(&lab.sys()), ScxState::Unsupported);

        std::fs::create_dir_all(lab.scx_dir().join("state")).unwrap();
        let st = read_scx_state(&lab.sys());
        assert!(
            matches!(st, ScxState::Unreadable(_)),
            "sched_ext present and unreadable is its own answer, got {st:?}"
        );
        assert_ne!(st.verdict(), "not loaded", "and it must not read as absence");
        assert_eq!(st.verdict(), "unknown");
    }

    #[test]
    fn the_struct_ops_name_drops_the_scx_prefix_and_the_comparison_knows_it() {
        let _serial = serial();
        // `scx_lavd` attaches as `lavd`. A verbatim comparison would report a
        // perfectly good scheduler as the wrong one — this unit's own defect,
        // inverted.
        assert!(scx_ops_matches("lavd", "scx_lavd"));
        assert!(scx_ops_matches("scx_lavd", "scx_lavd"));
        assert!(scx_ops_matches("rusty", "scx_rusty"));
        assert!(!scx_ops_matches("rusty", "scx_lavd"));
        assert!(!scx_ops_matches("", "scx_lavd"));
    }

    #[test]
    fn the_build_tag_the_rust_schedulers_append_is_not_a_mismatch() {
        let _serial = serial();
        // Read verbatim off katana's /sys/kernel/sched_ext/root/ops, 2026-09-26.
        assert!(scx_ops_matches("lavd_1.1.3_x86_64_unknown_linux_gnu", "scx_lavd"));
        assert!(scx_ops_matches("rustland_1.1.3_x86_64_unknown_linux_gnu", "scx_rustland"));
        // …but a longer name is a different scheduler, tag or no tag.
        assert!(!scx_ops_matches("lavdx_1.1.3_x86_64_unknown_linux_gnu", "scx_lavd"));
        assert!(!scx_ops_matches("lavd_extra", "scx_lavd"));
        assert!(!scx_ops_matches("rusty_1.1.3_x86_64_unknown_linux_gnu", "scx_lavd"));
        assert!(!scx_ops_matches("lavd_1.1.3", ""));
    }

    #[test]
    fn the_three_verdicts_are_distinct_words() {
        let _serial = serial();
        assert_eq!(ScxState::Enabled { ops: None }.verdict(), "loaded");
        assert_eq!(ScxState::Disabled.verdict(), "not loaded");
        // A kernel that cannot run one is a definite no, not an unknown.
        assert_eq!(ScxState::Unsupported.verdict(), "not loaded");
        assert_eq!(ScxState::InFlux("enabling".into()).verdict(), "unknown");
        assert_eq!(ScxState::Unreadable("EACCES".into()).verdict(), "unknown");
    }

    #[test]
    fn a_dry_run_writer_still_never_spawns_scxctl() {
        let _serial = serial();
        let lab = Lab::new("dry");
        lab.with_sched_ext("disabled");
        let log = lab.root.join("argv");
        let bin = recorder(&lab, &log, 0);
        let mut w = lab.writer(&bin);
        w.dry_run = true;
        assert_eq!(
            w.apply(&Action::ScxSwitch {
                sched: "scx_lavd".into()
            })
            .unwrap(),
            Outcome::Landed
        );
        assert!(!log.exists(), "dry-run must not run the command");
    }

    // ── the fallback: always stop, and the kernel decides ───────────────────

    #[test]
    fn the_fallback_stops_the_loader_even_when_the_kernel_already_reads_disabled() {
        let _serial = serial();
        // An ejection: the watchdog took the scheduler away, so `state` reads
        // disabled while scx_loader still thinks it runs one. ScxStop skips
        // the call in this state; the fallback must not, or the next start is
        // refused with "already running".
        let lab = Lab::new("fallback-ejected");
        lab.with_sched_ext("disabled");
        let log = lab.root.join("argv");
        let w = lab.writer(&lab.scxctl(&format!(
            "echo \"$@\" >> '{}'\necho \"error: no scx scheduler running\" >&2\nexit 1",
            log.display()
        )));
        assert_eq!(w.apply(&Action::ScxFallback).unwrap(), Outcome::Landed);
        let argv = std::fs::read_to_string(&log).expect("the fallback must run scxctl");
        assert_eq!(argv.trim(), "stop", "one stop and nothing else: {argv}");
    }

    #[test]
    fn the_fallback_lands_when_the_scheduler_really_goes_away() {
        let _serial = serial();
        let lab = Lab::new("fallback-honest");
        lab.with_sched_ext("enabled");
        lab.with_ops("rusty");
        let w = lab.writer(&honest(&lab));
        assert_eq!(w.apply(&Action::ScxFallback).unwrap(), Outcome::Landed);
        assert_eq!(w.scx_state(), ScxState::Disabled);
    }

    #[test]
    fn a_fallback_that_leaves_a_scheduler_attached_is_refused_whatever_scxctl_said() {
        let _serial = serial();
        let lab = Lab::new("fallback-stuck");
        lab.with_sched_ext("enabled");
        lab.with_ops("lavd_1.1.3_x86_64_unknown_linux_gnu");
        let w = lab.writer(&lab.scxctl("exit 0"));
        let out = w.apply(&Action::ScxFallback).unwrap();
        let Outcome::Refused(why) = out else {
            panic!("an exit code is not a kernel reading: {out:?}");
        };
        assert!(why.contains("still attached"), "{why}");
    }

    #[test]
    fn a_fallback_with_no_scxctl_still_lands_when_the_kernel_is_on_its_own_class() {
        let _serial = serial();
        let lab = Lab::new("fallback-noscxctl");
        lab.with_sched_ext("disabled");
        let w = lab.writer(&lab.root.join("no-such-scxctl"));
        assert_eq!(w.apply(&Action::ScxFallback).unwrap(), Outcome::Landed);
    }

    // ── the kernel's reason ──────────────────────────────────────────────────

    /// The kernel's wording, as /dev/kmsg hands it out (one record per line,
    /// `prio,seq,usec,flags;text`, dictionary lines indented).
    const KMSG: &str = "\
6,1001,5000000,-;sched_ext: BPF scheduler \"lavd_1.1.3_x86_64_unknown_linux_gnu\" enabled
6,1002,9000000,-;sched_ext: BPF scheduler \"lavd_1.1.3_x86_64_unknown_linux_gnu\" disabled (unregistered from user space)
6,1003,20000000,-;sched_ext: BPF scheduler \"lavd_1.1.3_x86_64_unknown_linux_gnu\" enabled
3,1004,62000000,-;sched_ext: BPF scheduler \"lavd_1.1.3_x86_64_unknown_linux_gnu\" disabled (runnable task stall)
 SUBSYSTEM=cpu
3,1005,62000001,c;sched_ext: lavd_1.1.3_x86_64_unknown_linux_gnu: kworker/u64:3[812] failed to run for 30.512s
6,1006,62000100,-;usb 3-1: new device
";

    #[test]
    fn the_reason_is_the_last_disable_and_the_kernel_lines_that_explain_it() {
        let why = scx_disable_reason(KMSG, None).unwrap();
        assert!(why.contains("disabled (runnable task stall)"), "{why}");
        assert!(why.contains("failed to run for 30.512s"), "{why}");
        assert!(!why.contains("unregistered"), "an older disable is not this one: {why}");
        assert!(!why.contains("SUBSYSTEM"), "dictionary lines are not text: {why}");
        assert!(!why.contains("usb"), "{why}");
    }

    #[test]
    fn a_disable_from_before_the_mark_is_never_reported_as_this_one() {
        assert_eq!(kmsg_last_seq(KMSG), Some(1006));
        // Marked after the stall: nothing newer disabled anything.
        assert_eq!(scx_disable_reason(KMSG, Some(1004)), None);
        // Marked between the two: only the stall counts.
        let why = scx_disable_reason(KMSG, Some(1002)).unwrap();
        assert!(why.contains("runnable task stall"), "{why}");
        // Marked before both: still the newest.
        assert!(scx_disable_reason(KMSG, Some(1000)).unwrap().contains("stall"));
    }

    #[test]
    fn a_disable_record_is_about_the_scheduler_it_names() {
        let why = scx_disable_reason(KMSG, None).unwrap();
        assert!(scx_reason_names(&why, "scx_lavd"), "{why}");
        assert!(!scx_reason_names(&why, "scx_rusty"), "{why}");
        // The old scheduler's ordinary stop during a switch is not the new one's.
        let old = "sched_ext: BPF scheduler \"rusty_1.1.4_x86_64_unknown_linux_gnu\" disabled \
                   (unregistered from user space)";
        assert!(!scx_reason_names(old, "scx_lavd"));
        assert!(scx_reason_names(old, "scx_rusty"));
        assert!(!scx_reason_names("sched_ext: something disabled", "scx_lavd"), "no name, no claim");
    }

    #[test]
    fn the_enable_count_is_read_from_the_writers_own_sysfs() {
        let lab = Lab::new("enable-seq");
        lab.with_sched_ext("enabled");
        let w = RealWriter::with_root(false, lab.sys());
        assert_eq!(w.scx_enable_seq(), None, "no enable_seq file: no answer");
        std::fs::write(lab.sys().join("kernel/sched_ext/enable_seq"), "7\n").unwrap();
        assert_eq!(w.scx_enable_seq(), Some(7));
        std::fs::write(lab.sys().join("kernel/sched_ext/enable_seq"), "x\n").unwrap();
        assert_eq!(w.scx_enable_seq(), None, "not a number: no answer");
    }

    #[test]
    fn a_record_with_the_continuation_flag_keeps_its_sequence_number() {
        // The flags field is `-`, `c` (continued) or `+` (continuation of an
        // earlier fragment); any of them must still read as a record, or the
        // mark would treat it as unsequenced and a stale disable could pass.
        let raw = "6,2001,1,-;start\n3,2002,2,+;sched_ext: BPF scheduler \"x\" disabled (stall)\n";
        assert_eq!(kmsg_last_seq(raw), Some(2002));
        assert_eq!(scx_disable_reason(raw, Some(2002)), None);
        assert!(scx_disable_reason(raw, Some(2001)).unwrap().contains("stall"));
    }

    #[test]
    fn the_writer_reads_its_own_kernel_log_and_a_fixture_writer_reads_none() {
        let lab = Lab::new("kmsg");
        let log = lab.root.join("kmsg");
        std::fs::write(&log, KMSG).unwrap();
        let w = lab.writer(&lab.root.join("scxctl")).with_kmsg(&log);
        assert_eq!(w.kmsg_mark(), Some(1006));
        assert!(w.scx_kernel_reason(Some(1003)).unwrap().contains("stall"));
        // A fixture writer must never report the HOST's kernel log.
        let bare = RealWriter::with_root(false, lab.sys());
        assert_eq!(bare.kmsg_mark(), None);
        assert_eq!(bare.scx_kernel_reason(None), None);
    }
}
