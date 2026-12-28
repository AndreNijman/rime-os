//! The client subcommands.

use std::fmt::Write as _;
use std::io::Write as _;
use std::time::Duration;

use anyhow::{Context, Result};
use jiff::Timestamp;
use jiff::tz::TimeZone;

use crate::daemon::unix_secs;
use crate::ipc::{Change, Client, MonitorLine, Request};
use crate::state::{Charge, Link, State};

pub async fn status(json: bool) -> Result<()> {
    let mut client = Client::send(Request::Status).await?;
    let line = client
        .line()
        .await?
        .context("the daemon closed the connection")?;
    if json {
        println!("{line}");
    } else {
        let state: State = serde_json::from_str(&line)?;
        print!("{}", describe(&state, unix_secs()));
    }
    Ok(())
}

/// Prints the state on every change and never returns on its own; while the daemon is
/// unreachable it prints the offline state once and retries.
pub async fn watch() -> Result<()> {
    let offline = serde_json::to_string(&State::offline())?;
    let mut printed_offline = false;
    // The phone's shell keeps this running for as long as the screen session lasts, so a daemon that stays away must
    // not wake the phone every other second.
    let mut wait = 2;
    loop {
        if let Ok(mut client) = Client::send(Request::Subscribe).await {
            printed_offline = false;
            wait = 2;
            while let Ok(Some(line)) = client.line().await {
                emit(&line)?;
            }
        }
        if !printed_offline {
            emit(&offline)?;
            printed_offline = true;
        }
        tokio::time::sleep(Duration::from_secs(wait)).await;
        wait = (wait * 2).min(60);
    }
}

/// Writes a line and fails once stdout is gone, so `watch` ends with its reader.
fn emit(line: &str) -> Result<()> {
    let mut out = std::io::stdout().lock();
    writeln!(out, "{line}")?;
    out.flush()?;
    Ok(())
}

pub async fn refresh() -> Result<()> {
    Client::send(Request::Refresh).await?.outcome().await
}

pub async fn set(change: Change) -> Result<()> {
    Client::send(Request::Set { change }).await?.outcome().await
}

/// A request that takes no value and is answered with its outcome.
pub async fn plain(request: Request) -> Result<()> {
    Client::send(request).await?.outcome().await
}

pub async fn enable(on: bool) -> Result<()> {
    let request = if on {
        Request::Enable
    } else {
        Request::Disable
    };
    Client::send(request).await?.outcome().await
}

pub async fn monitor() -> Result<()> {
    let mut client = Client::send(Request::Monitor).await?;
    client.outcome().await?;
    eprintln!(
        "Holding the control channel with the operation log on. Press Ctrl-C to stop and release it."
    );
    let zone = TimeZone::system();
    while let Some(line) = client.line().await? {
        let line: MonitorLine = serde_json::from_str(&line)?;
        emit(&format_monitor(&line, &zone))?;
    }
    eprintln!("The daemon ended the monitor.");
    Ok(())
}

fn format_monitor(line: &MonitorLine, zone: &TimeZone) -> String {
    let time = i64::try_from(line.t_ms)
        .ok()
        .and_then(|ms| Timestamp::from_millisecond(ms).ok())
        .map(|t| {
            t.to_zoned(zone.clone())
                .strftime("%H:%M:%S%.3f")
                .to_string()
        })
        .unwrap_or_default();
    let mut out = format!("{time} {:<4}", line.dir);
    if let (Some(kind), Some(seq)) = (line.kind, line.seq) {
        let _ = write!(out, " {kind:02x}/{seq}");
    }
    if let Some(hex) = &line.hex {
        let _ = write!(out, "  {hex}");
    }
    if let Some(text) = &line.text {
        let _ = write!(out, "  {text}");
    }
    out
}

/// The state as `rime-buds status` prints it.
fn describe(s: &State, now: u64) -> String {
    let mut out = String::new();
    if !s.daemon {
        return "The rime-buds daemon is not running.\n".into();
    }
    let Some(device) = &s.device else {
        return "No Sony earbuds are paired.\n".into();
    };
    let name = s
        .settings
        .model
        .as_deref()
        .or(device.name.as_deref())
        .unwrap_or("Sony earbuds");
    let connection = if device.connected {
        "connected"
    } else {
        "not connected"
    };
    let _ = writeln!(out, "{name} ({}), {connection}", device.address);
    if s.disabled {
        out.push_str("rime-buds is turned off and does not open the control channel; run `rime-buds enable` to turn it on.\n");
    }
    let link = match s.link {
        Link::Closed => "closed",
        Link::Opening => "opening",
        Link::Open => "open",
        Link::Busy => "in use by another device or app",
        Link::Failed => "failed",
    };
    let _ = write!(out, "Control channel: {link}");
    // The note says the earbuds closed the channel; it is not an error.
    if let Some(why) = s.link_error.as_ref().or(s.link_note.as_ref()) {
        let _ = write!(out, " ({why})");
    }
    out.push('\n');
    if let Some(worn) = s.wearing {
        let yes_no = |worn: bool| if worn { "yes" } else { "no" };
        let _ = writeln!(
            out,
            "Worn: left {}, right {}",
            yes_no(worn.left),
            yes_no(worn.right)
        );
    }

    let b = &s.battery;
    if b.read_at.is_some() || device.bluez_battery.is_some() {
        let mut parts = Vec::new();
        if let Some(read_at) = b.read_at {
            let charge = |c: Option<Charge>| {
                c.map_or("-".to_owned(), |c| {
                    format!("{}%{}", c.level, if c.charging { " charging" } else { "" })
                })
            };
            parts.push(format!(
                "left {}, right {}, case {} ({})",
                charge(b.left),
                charge(b.right),
                charge(b.case),
                ago(read_at, now)
            ));
        }
        if let Some(level) = device.bluez_battery {
            parts.push(format!("BlueZ {level}%"));
        }
        let _ = writeln!(out, "Battery: {}", parts.join("; "));
    }

    let settings = &s.settings;
    if let Some(noise) = &settings.noise {
        let on_off = |on: bool| if on { "on" } else { "off" };
        let _ = write!(out, "Noise control: {}", noise.mode.label());
        let _ = write!(out, ", ambient level {}", noise.ambient_level);
        if let Some(auto) = noise.auto_ambient {
            let _ = write!(out, ", Auto Ambient Sound {}", on_off(auto));
        }
        let _ = writeln!(out, ", Focus on Voice {}", on_off(noise.focus_on_voice));
    }
    if let Some(on) = settings.speak_to_chat {
        let _ = writeln!(out, "Speak-to-Chat: {}", if on { "on" } else { "off" });
    }
    describe_sound(&mut out, s);
    if let Some(codec) = &settings.codec {
        let _ = writeln!(out, "Codec: {codec}");
    }
    if let Some(firmware) = &settings.firmware {
        let _ = writeln!(out, "Firmware: {firmware}");
    }
    match settings.synced_at {
        Some(t) => {
            let _ = writeln!(out, "Settings read {}", ago(t, now));
        }
        None => out.push_str("Settings not read yet; run `rime-buds refresh`.\n"),
    }
    out
}

/// The equaliser, connection, touch and paired device lines of [`describe`].
fn describe_sound(out: &mut String, s: &State) {
    let settings = &s.settings;
    if let Some(eq) = &settings.equaliser {
        let bands = eq.bands.map(|b| format!("{b:+}")).join(" ");
        let _ = writeln!(out, "Equaliser: {} ({bands})", value_name(&eq.preset));
    }
    if let Some(mode) = &settings.connection_mode {
        let _ = writeln!(out, "Connection mode: {}", value_name(mode));
    }
    for (label, on) in [
        ("DSEE", settings.dsee),
        ("Pause when removed", settings.pause_when_removed),
        ("Two devices at once", settings.multipoint),
    ] {
        if let Some(on) = on {
            let _ = writeln!(out, "{label}: {}", if on { "on" } else { "off" });
        }
    }
    if let Some(touch) = &settings.touch {
        let _ = writeln!(
            out,
            "Touch: left {}, right {}",
            value_name(&touch.left),
            value_name(&touch.right)
        );
    }
    for d in s.devices.iter().filter(|d| d.connected) {
        let playing = if d.playing { ", playing" } else { "" };
        let _ = writeln!(out, "Connected to {} ({}){playing}", d.name, d.address);
    }
}

/// A setting's value as `set` takes it, or `unknown`.
fn value_name(value: &impl serde::Serialize) -> String {
    match serde_json::to_value(value) {
        Ok(serde_json::Value::String(name)) => name,
        _ => "unknown".into(),
    }
}

fn ago(then: u64, now: u64) -> String {
    let secs = now.saturating_sub(then);
    match secs {
        0..60 => "just now".into(),
        60..3600 => format!("{} min ago", secs / 60),
        3600..86_400 => format!("{} h ago", secs / 3600),
        _ => format!("{} days ago", secs / 86_400),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn describes_a_docked_earbud_and_a_closed_channel() {
        let state: State = serde_json::from_str(
            r#"{"v":1,"daemon":true,
            "device":{"address":"00:11:22:33:44:55","name":"WF-1000XM6","connected":true,"bluez_battery":90},
            "link":"closed","link_error":null,
            "battery":{"read_at":1000,"left":null,"right":{"level":84,"charging":false},"case":{"level":48,"charging":true}},
            "synced_at":1000,"model":"WF-1000XM6","firmware":"2.0.5",
            "noise":{"mode":"ambient","ambient_level":20,"focus_on_voice":false,"auto_ambient":true},
            "speak_to_chat":false,"codec":"AAC","caps":{"ambient_level":[1,20],"auto_ambient":true,"speak_to_chat":true}}"#,
        )
        .unwrap();
        assert_eq!(
            describe(&state, 1000 + 180),
            "WF-1000XM6 (00:11:22:33:44:55), connected\n\
             Control channel: closed\n\
             Battery: left -, right 84%, case 48% charging (3 min ago); BlueZ 90%\n\
             Noise control: Ambient Sound, ambient level 20, Auto Ambient Sound on, Focus on Voice off\n\
             Speak-to-Chat: off\n\
             Codec: AAC\n\
             Firmware: 2.0.5\n\
             Settings read 3 min ago\n"
        );
    }

    #[test]
    fn says_when_the_earbuds_closed_the_channel_and_who_is_worn() {
        let mut state = State::empty();
        state.device = Some(crate::state::Device {
            address: "00:11:22:33:44:55".into(),
            name: Some("WF-1000XM6".into()),
            connected: true,
            bluez_battery: None,
        });
        state.link_note = Some("the earbuds closed the control channel".into());
        state.wearing = Some(crate::state::Worn {
            left: true,
            right: false,
        });
        let text = describe(&state, 0);
        assert!(
            text.contains("Control channel: closed (the earbuds closed the control channel)\n")
        );
        assert!(text.contains("Worn: left yes, right no\n"));
    }
}
