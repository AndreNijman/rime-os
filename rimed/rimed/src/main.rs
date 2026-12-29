//! `rimed` — the Rime OS power daemon.
//!
//! Detects the machine, selects a layered profile, exposes the
//! `org.rimeos.Rimed1` D-Bus surface, auto-switches tiers on AC/battery
//! transitions, and serves Prometheus metrics. Never writes hardware when
//! `RIMED_DRY_RUN=1` (or `--dry-run`).
//!
//! Nothing here assumes a particular machine: every capability (batteries,
//! charge thresholds, cpufreq knobs, the ACPI platform profile, fans, GPUs) is
//! probed at start-up, and an absent one is reported rather than fatal.

mod boost;
mod choice;
mod dbus;
mod fan;
mod game;
mod hold;
mod metrics;
mod polkit;
mod powercap;
mod ppd;
mod session;
mod state;
mod switch;
mod updates;

#[cfg(test)]
mod bus_tests;

use std::path::Path;
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::time::{Duration, Instant};

use anyhow::{Context, Result};
use rimed_core::gpu::{NvidiaSmi, RealNvidiaSmi};
use rimed_core::syswriter::{RealWriter, SysWriter};
use rimed_core::{select, Fingerprint, ProfileSet};

use crate::dbus::{
    BatteryIface, FanIface, GameModeIface, MetricsIface, ModeIface, PowerIface, ProfileIface,
    UiIface, BUS_NAME, OBJECT_PATH,
};
use crate::state::{read_ac_online, Ctx, State};

#[tokio::main]
async fn main() -> Result<()> {
    let dry_run = rimed_core::dry_run_from_env() || std::env::args().any(|a| a == "--dry-run");

    // `rimed --release`: give back what a rimed that is gone still held, and exit. rimed.service's ExecStopPost=
    // runs it however rimed ended, a SIGKILL included.
    if std::env::args().any(|a| a == "--release") {
        RealWriter::for_daemon(dry_run).release_leftovers();
        return Ok(());
    }

    // Detect + select (read-only).
    let fingerprint = Fingerprint::detect();
    let profiles = ProfileSet::load(Some(Path::new(rimed_core::PROFILE_DIR)))
        .context("loading system profiles")?;
    let selection = select(&fingerprint, &profiles);

    eprintln!(
        "rimed: {} / {} — profile active={} class={} device={} (dry_run={})",
        fingerprint.sys_vendor,
        fingerprint.product_version,
        selection.active,
        selection.class_or_empty(),
        selection.device_or_empty(),
        dry_run
    );

    // Writer: real sysfs, gated by dry-run.
    let real = RealWriter::for_daemon(dry_run);
    // Before anything is read as "the state before rimed": whatever a killed rimed left behind is not that. Usually
    // nothing, because ExecStopPost= has been here already.
    real.release_leftovers();
    let writer: Arc<dyn SysWriter> = Arc::new(real);

    // Initial state.
    let on_ac = read_ac_online(Path::new("/sys"));
    let profile = profiles
        .get(&selection.active)
        .or_else(|| profiles.get(&selection.generic))
        .context("profile set has no generic layer")?;
    let (charge_start, charge_stop) = profile.charge_window().unwrap_or((0, 100));
    let initial_tier = if on_ac {
        profile.defaults.ac
    } else {
        profile.defaults.battery
    };
    let initial = State {
        tier: initial_tier,
        auto_switch: true,
        on_ac,
        travel_mode: false,
        charge_start,
        charge_stop,
    };

    let nvidia: Arc<dyn NvidiaSmi> = Arc::new(RealNvidiaSmi);
    let ctx = Ctx::new(
        profiles,
        selection,
        fingerprint,
        writer,
        dry_run,
        initial,
        Path::new("/sys"),
        Path::new(rimed_core::irq::PROC_IRQ),
        Path::new("/proc"),
        nvidia,
        mode_file(),
    );

    eprintln!("rimed: batteries: {}", ctx.batteries.summary());
    if ctx.fan.supported() {
        eprintln!("rimed: fan control: {}", ctx.fan.backends().join("; "));
    } else {
        eprintln!("rimed: fan control: no controllable fan found (reporting unsupported)");
    }

    // Before the first tier: a power limit zone that registers from here on is heard, whichever side of the tier it
    // falls. Only a profile that sets power limits has anything to do with one.
    let zones = ctx.profile().sets_cpu_power_limits().then(powercap::Watch::open);

    // Bring hardware to the initial state (charge thresholds + tier + fan).
    ctx.apply_charge_defaults().await.ok();
    // The user's tier for this power source wins over the profile's default
    // (choice.rs): a restart or a live update must not undo their pick.
    let initial_tier = ctx.auto_target().await;
    ctx.apply_tier(initial_tier).await.ok();
    ctx.fan.apply_default().await;
    if let Some(zones) = zones {
        tokio::spawn(zones.run(ctx.clone()));
    }

    // The mode the user chose, put back. Every start, not only boot: a daemon
    // restart (an update, `Restart=on-failure`) is "anything happens" too.
    ctx.restore_held().await;

    // rimed is the one writer of the CPU's power policy, so it answers
    // power-profiles-daemon's API on that daemon's own names (ppd.rs): bootc
    // masks power-profiles-daemon.service (Containerfile.base) and NixOS ships
    // none (nix/modules/desktops.nix). `RIMED_POWER_PROFILES=0` leaves the
    // names alone, for a system that runs power-profiles-daemon on purpose.
    let power_profiles = std::env::var("RIMED_POWER_PROFILES").as_deref() != Ok("0");
    let conn = serve(
        zbus::connection::Builder::system().context("connecting to the system bus")?,
        ctx.clone(),
        updates::Paths::system(),
        power_profiles,
    )
    .await?;

    eprintln!("rimed: serving {BUS_NAME} at {OBJECT_PATH}, and {} at {}", ppd::NAME, ppd::PATH);

    // Metrics endpoint.
    tokio::spawn(metrics::serve(ctx.clone()));

    // AC/battery poll loop.
    tokio::spawn(ac_event_loop(ctx.clone(), conn.clone()));

    // The watch that lets a destroyed Gaming Mode session release the machine.
    tokio::spawn(game_owner_watch(ctx.clone(), conn.clone()));

    // Run until told to stop, then unwind in the reverse order of set-up.
    wait_for_shutdown().await;
    eprintln!("rimed: shutting down");
    // 1. Leave game mode: releases the GPU clock locks, the IRQ affinities and
    //    the cpuset, and restores the tier the session interrupted.
    ctx.game_exit().await.ok();
    // 2. Hand the fans back to the firmware. This must happen before the
    //    process can exit for any *graceful* reason; a crash is covered by
    //    `ExecStopPost=/usr/bin/rime fan restore --local` in rimed.service.
    ctx.fan.restore().await;
    // 3. Leave the machine on the middle tier rather than on whatever the last
    //    request happened to be — a stopped daemon should not leave a laptop
    //    pinned to `performance` with nothing left to walk it back down.
    ctx.apply_tier(rimed_core::Tier::Balanced).await.ok();
    Ok(())
}

/// Build the D-Bus service on `builder` (the system bus; a private bus in tests): the `org.rimeos.Rimed1` interfaces
/// on one path, the power-profiles API on its two (ppd.rs), the peers' watch, then the power-profiles names (only when
/// `power_profiles`) and the update files' watch.
pub async fn serve(
    builder: zbus::connection::Builder<'_>,
    ctx: Arc<Ctx>,
    update_paths: updates::Paths,
    power_profiles: bool,
) -> Result<zbus::Connection> {
    let conn = builder
        .name(BUS_NAME)
        .context("claiming bus name")?
        .serve_at(OBJECT_PATH, PowerIface { ctx: ctx.clone() })?
        .serve_at(OBJECT_PATH, BatteryIface { ctx: ctx.clone() })?
        .serve_at(OBJECT_PATH, ProfileIface { ctx: ctx.clone() })?
        .serve_at(OBJECT_PATH, MetricsIface { ctx: ctx.clone() })?
        .serve_at(OBJECT_PATH, FanIface { ctx: ctx.clone() })?
        .serve_at(OBJECT_PATH, GameModeIface { ctx: ctx.clone() })?
        .serve_at(OBJECT_PATH, ModeIface { ctx: ctx.clone() })?
        .serve_at(OBJECT_PATH, switch::SwitchIface::system())?
        .serve_at(OBJECT_PATH, UiIface { ctx: ctx.clone() })?
        .serve_at(OBJECT_PATH, updates::UpdatesIface::new(update_paths.clone()))?
        .serve_at(ppd::PATH, ppd::PowerProfiles { ctx: ctx.clone() })?
        .serve_at(ppd::LEGACY_PATH, ppd::LegacyPowerProfiles { ctx: ctx.clone() })?
        .build()
        .await
        .context("building the D-Bus service")?;
    ppd::install_props(&conn, &ctx)
        .await
        .context("installing the power-profiles Properties interface")?;
    // Callers that leave the bus give back their UI boost and their profile holds. Subscribed before the
    // power-profiles names are claimed, so no hold can be taken by a peer the watch has not started watching.
    tokio::spawn(peer_watch(ctx.clone(), conn.clone()).await);
    if power_profiles {
        ppd::claim_names(&conn).await;
    }
    tokio::spawn(updates::watch(conn.clone(), update_paths));
    Ok(conn)
}

/// `$STATE_DIRECTORY/mode` (rimed.service sets `StateDirectory=rimed`), else
/// `/var/lib/rimed/mode`.
fn mode_file() -> std::path::PathBuf {
    let dir = std::env::var_os("STATE_DIRECTORY")
        .filter(|d| !d.is_empty())
        .map(std::path::PathBuf::from)
        .unwrap_or_else(|| hold::DEFAULT_STATE_DIR.into());
    dir.join(hold::MODE_FILE)
}

/// How long AC must stay unplugged before auto-switch drops to the battery tier.
///
/// Measured on a laptop over 21 days: 46 of 77 unplugs had AC back within 10 s
/// (a loose plug, a dock renegotiating), and each one flipped the tier down and
/// straight back up. Only the downward switch waits: `OnAcPower` changes at
/// once, plugging in applies the AC tier at once, and start-up picks the tier
/// from the AC state it reads, with no wait.
pub const AC_UNPLUG_SETTLE: Duration = Duration::from_secs(10);

/// An unplug [`ac_tick`] is waiting out before it switches the tier.
pub struct AcSettle {
    /// [`AC_UNPLUG_SETTLE`] in the daemon.
    pub delay: Duration,
    /// When AC went off, while the battery tier is still to be applied.
    pub off_since: Option<Instant>,
}

impl AcSettle {
    pub fn new(delay: Duration) -> Self {
        Self { delay, off_since: None }
    }
}

/// Poll AC state; on a transition, update state, emit the property change, and
/// (when auto-switch is on) reconcile the tier.
async fn ac_event_loop(ctx: Arc<Ctx>, conn: zbus::Connection) {
    let mut ticker = tokio::time::interval(Duration::from_secs(2));
    let mut degraded = ctx.ppd_degraded().await;
    let mut settle = AcSettle::new(AC_UNPLUG_SETTLE);
    loop {
        ticker.tick().await;
        ac_tick(&ctx, &conn, &mut degraded, &mut settle, Instant::now()).await;
    }
}

/// One tick of [`ac_event_loop`] at time `at`. Also notices power-profiles' `PerformanceDegraded` change
/// (`degraded` is the value last announced). An unplug switches the tier only once AC has stayed off for
/// `settle.delay`; AC back before then leaves the tier as it is.
pub async fn ac_tick(
    ctx: &Arc<Ctx>,
    conn: &zbus::Connection,
    degraded: &mut String,
    settle: &mut AcSettle,
    at: Instant,
) {
    let now_degraded = ctx.ppd_degraded().await;
    if now_degraded != *degraded {
        *degraded = now_degraded;
        ppd::emit_degraded_changed(conn).await;
    }
    let now = read_ac_online(&ctx.sys_root);
    let (changed, auto) = {
        let mut st = ctx.state.lock().await;
        let changed = st.on_ac != now;
        st.on_ac = now;
        if changed {
            ctx.unplug_settling.store(!now, Ordering::Relaxed);
        }
        (changed, st.auto_switch)
    };
    if changed {
        if let Err(e) = dbus::emit_ac_changed(conn).await {
            eprintln!("rimed: emit OnAcPower failed: {e}");
        }
        if now {
            // AC back inside the settle time. Nothing to undo unless something set a tier
            // while AC was off (a pick made on battery, a hold): then fall through and apply.
            if settle.off_since.take().is_some() {
                let current = ctx.state.lock().await.tier;
                if !auto || current == ctx.auto_target().await {
                    if auto {
                        eprintln!("rimed: AC back within {} s of an unplug: tier unchanged", settle.delay.as_secs());
                    }
                    return;
                }
            }
        } else {
            settle.off_since = Some(at);
        }
    }
    if !now {
        match settle.off_since {
            Some(since) if at.saturating_duration_since(since) >= settle.delay => {
                settle.off_since = None;
                // The end of a game in the meantime has already put the machine on its battery tier.
                if !ctx.unplug_settling.swap(false, Ordering::Relaxed) {
                    return;
                }
            }
            _ => return,
        }
    } else if !changed {
        return;
    }
    if auto {
        let target = ctx.auto_target().await;
        // Power-profiles holds keep the tier; the tier auto-switch wants becomes the one they return to.
        if ctx.ppd_absorb(target).await {
            eprintln!("rimed: AC {}: tier {} after the power-profiles holds", if now { "on" } else { "off" }, target);
            return;
        }
        if let Err(e) = ctx.apply_tier(target).await {
            eprintln!("rimed: auto-switch apply failed: {e:#}");
            return;
        }
        if let Err(e) = dbus::emit_tier_changed(conn, target).await {
            eprintln!("rimed: emit TierChanged failed: {e}");
        }
        eprintln!("rimed: AC {} -> tier {}", if now { "on" } else { "off" }, target);
    }
}

/// Release game mode when the process that asked for it has died.
///
/// THE DEFECT, measured on katana 2026-09-19 (evidence §3.4): Gaming Mode's
/// session script releases game mode from an EXIT trap that runs
/// `rime game stop`. That is polkit action `org.rimeos.rimed.manage-power`,
/// `allow_active=yes` and `auth_admin` otherwise, so the moment logind stops
/// calling the session active — a `systemctl restart greetd`, a VT switch away,
/// any logind-driven teardown — the trap's call is REFUSED and does nothing.
/// The machine was left with a p-core cpuset, steered IRQs, the `performance`
/// tier and `scx_lavd` loaded, with nothing able to undo them.
///
/// The daemon is root and asks polkit nothing about itself, so it is the one
/// party that can still act after the session is gone. Two seconds is the same
/// cadence [`ac_event_loop`] already runs at; a loop this cheap (one `read` of
/// one small file, and only while a session with an owner is live) does not
/// deserve an event mechanism, and a poll cannot miss an edge the way a dropped
/// signal subscription can.
///
/// The tick also runs the sched-ext watch: a scheduler the kernel ejects
/// mid-session is noticed within two seconds, stopped once, and the fallback
/// to the kernel's own scheduler read back.
///
/// An UNREADABLE `/proc` is not a release. Releasing on it would let an I/O
/// error change the machine's power state; it is logged once per run of
/// failures and the session is left alone.
async fn game_owner_watch(ctx: Arc<Ctx>, conn: zbus::Connection) {
    let mut ticker = tokio::time::interval(Duration::from_secs(2));
    let mut complained = false;
    loop {
        ticker.tick().await;
        // The same tick watches the session's sched-ext scheduler: one the
        // kernel ejected mid-game is stopped once and the fallback to the
        // kernel's own scheduler is read back (see `Ctx::game_scx_check`). The
        // function logs; there is nothing for the bus to announce, since the
        // session itself stays on.
        let _ = ctx.game_scx_check().await;
        match ctx.game_release_if_owner_gone().await {
            Ok(None) => complained = false,
            Ok(Some(_why)) => {
                complained = false;
                // Tell the bus, or rime-shell keeps drawing a session that is
                // over and `rime game status` disagrees with the hardware.
                if let Err(e) = dbus::emit_game_mode_changed(&conn, false).await {
                    eprintln!("rimed: game: emitting the owner-driven release failed: {e}");
                }
            }
            Err(e) => {
                if !complained {
                    eprintln!(
                        "rimed: game: the session owner could not be read ({e:#}); \
                         leaving the session alone"
                    );
                    complained = true;
                }
            }
        }
    }
}

/// Subscribe to `NameOwnerChanged` now, and answer the task that handles it.
///
/// A unique name that loses its owner is a peer that left the bus: its UI
/// boost share and its power-profiles holds go with it (so a crashed client
/// can never leave the machine boosted or held), and the caller policy forgets
/// its uid.
async fn peer_watch(
    ctx: Arc<Ctx>,
    conn: zbus::Connection,
) -> impl std::future::Future<Output = ()> {
    use zbus::export::futures_util::StreamExt;
    let stream = match zbus::fdo::DBusProxy::new(&conn).await {
        Ok(p) => p.receive_name_owner_changed().await.ok(),
        Err(_) => None,
    };
    async move {
        let Some(mut stream) = stream else {
            eprintln!("rimed: cannot watch bus peers; boosts end on their timer only, holds when released");
            return;
        };
        while let Some(sig) = stream.next().await {
            let Ok(a) = sig.args() else { continue };
            if a.new_owner().is_some() {
                continue;
            }
            let name = a.name().to_string();
            if !name.starts_with(':') {
                continue;
            }
            ctx.callers.forget(&name);
            ctx.ui_boost_peer_gone(&name).await;
            match ctx.ppd_release(|h| h.owner == name).await {
                Ok(gone) if !gone.is_empty() => {
                    ppd::emit_released(&conn, &gone).await;
                    dbus::emit_state_changed(&conn, &ctx).await;
                }
                Ok(_) => {}
                Err(e) => eprintln!("rimed: power profiles: releasing the holds of {name} failed: {e:#}"),
            }
        }
    }
}

/// Resolve on SIGINT or SIGTERM.
async fn wait_for_shutdown() {
    #[cfg(unix)]
    {
        use tokio::signal::unix::{signal, SignalKind};
        let mut term = match signal(SignalKind::terminate()) {
            Ok(s) => s,
            Err(_) => {
                let _ = tokio::signal::ctrl_c().await;
                return;
            }
        };
        tokio::select! {
            _ = term.recv() => {}
            _ = tokio::signal::ctrl_c() => {}
        }
    }
    #[cfg(not(unix))]
    {
        let _ = tokio::signal::ctrl_c().await;
    }
}
