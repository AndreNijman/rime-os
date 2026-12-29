//! `rime ui` — the input-triggered UI boost from the command line, and the
//! Hyprland watcher that asks for it on every window and workspace change.
//!
//! rimed decides everything (cap, coalescing, rate limit, which tiers are
//! boosted, the exact restore; see docs/rimed-dbus.md, `org.rimeos.Rimed1.Ui`).
//! This side only asks, and asks without waiting for an answer, so a
//! compositor event is never held up by the bus.

use std::time::{Duration, Instant};

use clap::Subcommand;
use tokio::io::{AsyncBufReadExt, BufReader};

use crate::proxy::UiProxy;

#[derive(Subcommand, Debug)]
pub enum UiCmd {
    /// Ask rimed for a UI boost of `ms` milliseconds, print what it does (0
    /// means nothing was boosted) and stay on the bus until it ends: rimed ends
    /// a boost early when its caller leaves. rimed gives at most 600 ms a call,
    /// so a longer boost, such as an app's start, asks again before each part
    /// runs out. rimed's 1.5 s for one window holds.
    Boost {
        /// Milliseconds; 0 gives this caller's share back.
        ms: u32,
    },
    /// Follow Hyprland's event socket and ask for a boost on every window
    /// open/close, layer (Shell panel) open/close, workspace switch and
    /// fullscreen change. Started by the
    /// Hyprland session; does nothing outside one.
    HyprBoost {
        /// Milliseconds asked per event (rimed caps it at 600).
        #[arg(long, default_value_t = HYPR_BOOST_MS)]
        ms: u32,
    },
}

/// One Hyprland window animation (`rimeArrive`, speed 4.8 = 480 ms) plus a
/// frame of slack.
pub const HYPR_BOOST_MS: u32 = 500;

/// The least time between two asks. A workspace switch emits several events
/// in the same frame (`workspace`, `workspacev2`, `focusedmon`, ...); rimed
/// coalesces them anyway, this keeps the watcher well inside rimed's per-caller
/// rate (20 a second) so a scrub is never answered `LimitsExceeded`.
pub const MIN_GAP: Duration = Duration::from_millis(100);

/// The data of the custom event (`hl.dsp.event`) Rime sends when it starts an
/// application: Rime's app keybinds (`rime/keybindings.lua` and the Shell's
/// generated binds) and the Shell's launcher and dock dispatch it just before
/// they exec. Hyprland posts it on socket2 as `custom>>rime-launch`, the
/// earliest sign of a launch there is, and well before the `openwindow` that
/// otherwise brought the first boost after the app had done its start-up.
pub const LAUNCH_EVENT: &str = "rime-launch";

/// Whether a socket2 line starts an animation (or an app launch) worth a
/// boost. The boost is the same bounded one either way: rimed caps a call at
/// 600 ms, a window at 1.5 s, then answers 0 for 1 s, so repeated launches
/// cannot hold the CPU policy up.
pub fn wants_boost(line: &str) -> bool {
    if let Some(("custom", data)) = line.split_once(">>") {
        return data == LAUNCH_EVENT;
    }
    let event = line.split_once(">>").map_or(line, |(e, _)| e);
    matches!(
        event,
        "openwindow"
            | "closewindow"
            | "workspace"
            | "workspacev2"
            | "activespecial"
            | "activespecialv2"
            | "fullscreen"
            | "movewindow"
            | "movewindowv2"
            // A layer surface mapping or unmapping: every Rime Shell panel
            // (dashboard, launcher, notifications, OSD) is one, and opens and
            // closes on its own animation. Hyprland 0.57.2 posts these from
            // the layer's onMap/onUnmap, the data being its namespace.
            | "openlayer"
            | "closelayer"
    )
}

/// Client-side throttle: at most one ask per [`MIN_GAP`].
#[derive(Debug, Default)]
pub struct Throttle {
    last: Option<Instant>,
}

impl Throttle {
    pub fn allow(&mut self, now: Instant) -> bool {
        if self.last.is_some_and(|l| now.duration_since(l) < MIN_GAP) {
            return false;
        }
        self.last = Some(now);
        true
    }
}

pub async fn main(cmd: UiCmd) -> i32 {
    match cmd {
        UiCmd::Boost { ms } => boost(ms).await,
        UiCmd::HyprBoost { ms } => hypr_boost(ms).await,
    }
}

async fn proxy() -> Result<UiProxy<'static>, String> {
    let conn = zbus::Connection::system()
        .await
        .map_err(|e| format!("system bus unreachable: {e}"))?;
    UiProxy::new(&conn)
        .await
        .map_err(|e| format!("rimed unreachable: {e}"))
}

/// Stay until the boost ends, asking for the rest of it until `until`.
async fn hold(p: &UiProxy<'_>, until: Instant, mut got: u32) {
    while let Some(ask) = next_ask(Instant::now(), until, got) {
        tokio::time::sleep(ask.wait).await;
        match p.boost(ask.ms).await {
            Ok(more) if more > 0 => got = more,
            _ => return,
        }
    }
    tokio::time::sleep(Duration::from_millis(u64::from(got))).await;
}

/// When to ask again, and for how long. `None` when `got` reaches the end.
#[derive(Debug, PartialEq, Eq)]
struct Ask {
    wait: Duration,
    ms: u32,
}

fn next_ask(now: Instant, until: Instant, got: u32) -> Option<Ask> {
    let left = u32::try_from(until.saturating_duration_since(now).as_millis()).unwrap_or(u32::MAX);
    // A few milliseconds go by between the asking and here.
    if left <= got + 20 {
        return None;
    }
    // Early enough that the two parts meet.
    let wait = got.saturating_sub(100).max(20);
    Some(Ask {
        wait: Duration::from_millis(u64::from(wait)),
        ms: left.saturating_sub(wait).max(1),
    })
}

async fn boost(ms: u32) -> i32 {
    let p = match proxy().await {
        Ok(p) => p,
        Err(e) => {
            eprintln!("rime ui boost: {e}");
            return 1;
        }
    };
    match p.boost(ms).await {
        Ok(got) => {
            let lever = p.lever().await.unwrap_or_default();
            if got == 0 {
                println!(
                    "not boosted (0 ms){}",
                    if lever.is_empty() {
                        ": this tier is not boosted"
                    } else {
                        ""
                    }
                );
            } else {
                println!("boosted for {got} ms: {lever}");
                hold(&p, Instant::now() + Duration::from_millis(u64::from(ms)), got).await;
            }
            0
        }
        Err(e) => {
            eprintln!("rime ui boost: {e}");
            1
        }
    }
}

/// `$XDG_RUNTIME_DIR/hypr/$HYPRLAND_INSTANCE_SIGNATURE/.socket2.sock`.
fn hypr_socket() -> Option<std::path::PathBuf> {
    let sig = std::env::var_os("HYPRLAND_INSTANCE_SIGNATURE").filter(|s| !s.is_empty())?;
    let run = std::env::var_os("XDG_RUNTIME_DIR").filter(|s| !s.is_empty())?;
    Some(
        std::path::Path::new(&run)
            .join("hypr")
            .join(sig)
            .join(".socket2.sock"),
    )
}

async fn hypr_boost(ms: u32) -> i32 {
    let Some(sock) = hypr_socket() else {
        eprintln!("rime ui hypr-boost: not inside a Hyprland session; nothing to watch");
        return 0;
    };
    let stream = match tokio::net::UnixStream::connect(&sock).await {
        Ok(s) => s,
        Err(e) => {
            eprintln!("rime ui hypr-boost: {}: {e}", sock.display());
            return 1;
        }
    };
    let p = match proxy().await {
        Ok(p) => p,
        Err(e) => {
            eprintln!("rime ui hypr-boost: {e}");
            return 1;
        }
    };
    let mut lines = BufReader::new(stream).lines();
    let mut throttle = Throttle::default();
    loop {
        match lines.next_line().await {
            Ok(Some(line)) => {
                if wants_boost(&line) && throttle.allow(Instant::now()) {
                    // Fire and forget: a refused ask (rate, cooldown, a tier
                    // that is not boosted) is rimed's answer, not an error here.
                    let _ = p.boost_no_reply(ms).await;
                }
            }
            // Hyprland exited: the session is over.
            Ok(None) => return 0,
            Err(e) => {
                eprintln!("rime ui hypr-boost: reading {}: {e}", sock.display());
                return 1;
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn animation_events_ask_and_the_rest_do_not() {
        for l in [
            "openwindow>>80a6f50,2,kitty,Kitty",
            "closewindow>>80a6f50",
            "workspace>>2",
            "workspacev2>>2,2",
            "activespecial>>special:term,DP-1",
            "fullscreen>>1",
            "openlayer>>quickshell",
            "closelayer>>quickshell",
        ] {
            assert!(wants_boost(l), "{l}");
        }
        for l in [
            "activewindow>>kitty,~",
            "focusedmon>>DP-1,2",
            "windowtitle>>80a6f50",
            "openwindowx>>1",
            "openlayerx>>quickshell",
            "",
        ] {
            assert!(!wants_boost(l), "{l}");
        }
    }

    #[test]
    fn a_long_boost_asks_again_before_each_part_ends() {
        let t = Instant::now();
        let at = |ms: u64| t + Duration::from_millis(ms);
        let ask = |wait, ms| {
            Some(Ask {
                wait: Duration::from_millis(wait),
                ms,
            })
        };
        assert_eq!(next_ask(at(5), at(300), 300), None);
        assert_eq!(next_ask(at(0), at(1200), 600), ask(500, 700));
        // rimed gave 600 of those 700: one more part.
        assert_eq!(next_ask(at(500), at(1200), 600), ask(500, 200));
        assert_eq!(next_ask(at(1000), at(1200), 200), None);
    }

    #[test]
    fn rimes_launch_event_asks_and_other_custom_events_do_not() {
        assert!(wants_boost("custom>>rime-launch"));
        for line in [
            "custom>>rime-launchx",
            "custom>>something-else",
            "custom>>",
            "custom",
            "customx>>rime-launch",
        ] {
            assert!(!wants_boost(line), "{line} must not ask for a boost");
        }
    }

    #[test]
    fn the_throttle_lets_one_ask_through_per_gap() {
        let mut t = Throttle::default();
        let t0 = Instant::now();
        assert!(t.allow(t0));
        assert!(!t.allow(t0 + Duration::from_millis(10)));
        assert!(!t.allow(t0 + Duration::from_millis(99)));
        assert!(t.allow(t0 + MIN_GAP));
    }
}
