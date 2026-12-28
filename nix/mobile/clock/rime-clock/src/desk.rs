//! Ringing: the sound, the notification with its two buttons, and keeping the phone awake meanwhile.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use futures_util::StreamExt;
use tokio::process::Command;
use tokio::sync::{mpsc, oneshot};
use zbus::message::Type;
use zbus::zvariant::{OwnedFd, Value};
use zbus::{Connection, MatchRule, MessageStream};

use crate::model::{Item, Kind};

const NOTES: &str = "org.freedesktop.Notifications";
const PATIENCE: Duration = Duration::from_secs(2);

pub enum Press {
    Stop,
    Snooze,
}

pub struct Desk {
    press: Arc<dyn Fn(Press) + Send + Sync>,
    session: Option<Connection>,
    sound: Option<oneshot::Sender<()>>,
    awake: Option<OwnedFd>,
    /// The notification for what is ringing now; 0 for none. The listener reads it.
    note: Arc<Mutex<u32>>,
    shown: Vec<String>,
}

impl Desk {
    pub fn new(press: impl Fn(Press) + Send + Sync + 'static) -> Desk {
        Desk { press: Arc::new(press), session: None, sound: None, awake: None, note: Arc::default(), shown: vec![] }
    }

    /// Make the phone match: `ringing` now, and `missed` since the last call. Nothing that fails here stops the rest:
    /// an alarm without a notification must still make a noise, and the other way round.
    pub async fn show(&mut self, ringing: &[Item], missed: &[Item]) {
        let ids: Vec<String> = ringing.iter().map(|i| i.id.clone()).collect();
        if ids != self.shown {
            self.shown = ids;
            self.ring(!ringing.is_empty());
            if ringing.is_empty() {
                self.awake = None;
                let id = std::mem::take(&mut *self.note.lock().unwrap());
                if id != 0 {
                    report("the notification", self.close(id).await);
                }
            } else {
                if self.awake.is_none() {
                    match inhibit().await {
                        Ok(fd) => self.awake = Some(fd),
                        Err(e) => eprintln!("rime-clock: the phone may sleep while it rings: {e}"),
                    }
                }
                let words = ringing.iter().map(title).collect::<Vec<_>>().join(", ");
                let replaces = *self.note.lock().unwrap();
                match self.notify(replaces, &words, "", true).await {
                    Ok(id) => *self.note.lock().unwrap() = id,
                    Err(e) => eprintln!("rime-clock: no notification: {e}"),
                }
            }
        }
        for i in missed {
            report("the notification", self.notify(0, &format!("Missed: {}", title(i)), "It rang for five minutes.", false).await.map(drop));
        }
    }

    fn ring(&mut self, on: bool) {
        // Dropping the sender stops the one that is ringing.
        if !on {
            self.sound = None;
        } else if self.sound.is_none() {
            let (stop, stopped) = oneshot::channel();
            self.sound = Some(stop);
            tokio::spawn(noise(stopped));
        }
    }

    /// The session's notifications. The connection is made when first needed: alarms come before the desktop does.
    async fn bus(&mut self) -> zbus::Result<Connection> {
        if let Some(c) = &self.session {
            return Ok(c.clone());
        }
        let bus = Connection::session().await?;
        let rule = MatchRule::builder().msg_type(Type::Signal).interface(NOTES)?.build();
        let mut signals = MessageStream::for_match_rule(rule, &bus, None).await?;
        let (press, note) = (self.press.clone(), self.note.clone());
        tokio::spawn(async move {
            while let Some(Ok(m)) = signals.next().await {
                let ours = |id: u32| id != 0 && id == *note.lock().unwrap();
                match m.header().member().map(|n| n.as_str()) {
                    Some("ActionInvoked") => match m.body().deserialize::<(u32, String)>() {
                        Ok((id, a)) if ours(id) => press(if a == "snooze" { Press::Snooze } else { Press::Stop }),
                        _ => {}
                    },
                    // 2: a person threw it away.
                    Some("NotificationClosed") => match m.body().deserialize::<(u32, u32)>() {
                        Ok((id, 2)) if ours(id) => press(Press::Stop),
                        _ => {}
                    },
                    _ => {}
                }
            }
        });
        self.session = Some(bus.clone());
        Ok(bus)
    }

    async fn notify(&mut self, replaces: u32, title: &str, body: &str, ringing: bool) -> zbus::Result<u32> {
        let bus = self.bus().await?;
        let actions: &[&str] = if ringing { &["default", "Stop", "stop", "Stop", "snooze", "Snooze"] } else { &[] };
        let mut hints = HashMap::from([
            ("desktop-entry", Value::from("org.rimeos.Clock")),
            ("category", Value::from("x-rime.alarm")),
            ("urgency", Value::from(if ringing { 2u8 } else { 1 })),
        ]);
        if ringing {
            // A watch rings by itself and has its own buttons (WatchNotes.qml).
            hints.insert("x-rime-key", Value::from("rime-clock"));
            // The sound is already playing.
            hints.insert("suppress-sound", Value::from(true));
        }
        let args = ("Clock", replaces, "alarm-symbolic", title, body, actions, hints, if ringing { 0i32 } else { -1 });
        let call = bus.call_method(Some(NOTES), "/org/freedesktop/Notifications", Some(NOTES), "Notify", &args);
        // A desktop that hangs must not hold up Stop.
        let r = tokio::time::timeout(PATIENCE, call).await.map_err(|_| zbus::Error::Failure("nobody answered".into()))??;
        r.body().deserialize()
    }

    async fn close(&mut self, id: u32) -> zbus::Result<()> {
        let bus = self.bus().await?;
        let args = (id,);
        let call = bus.call_method(Some(NOTES), "/org/freedesktop/Notifications", Some(NOTES), "CloseNotification", &args);
        tokio::time::timeout(PATIENCE, call).await.map_err(|_| zbus::Error::Failure("nobody answered".into()))?.map(drop)
    }
}

/// Sound until told to stop. If it ends or fails it is tried again: at the start of a session the speaker comes late.
async fn noise(mut stopped: oneshot::Receiver<()>) {
    loop {
        match Command::new("rime-ring-alarm").spawn() {
            Ok(mut child) => tokio::select! {
                _ = child.wait() => {}
                _ = &mut stopped => {
                    if let Some(pid) = child.id() {
                        // SIGTERM, so that it puts the volume back.
                        // SAFETY: the child has not been waited for, so its pid is still its own.
                        unsafe { libc::kill(pid as i32, libc::SIGTERM) };
                    }
                    let _ = child.wait().await;
                    return;
                }
            },
            Err(e) => eprintln!("rime-clock: no sound: {e}"),
        }
        tokio::select! {
            _ = tokio::time::sleep(Duration::from_secs(2)) => {}
            _ = &mut stopped => return,
        }
    }
}

fn title(i: &Item) -> String {
    match (i.label.is_empty(), i.kind) {
        (false, _) => i.label.clone(),
        (_, Kind::Alarm) => format!("Alarm, {}:{:02}", i.hour, i.minute),
        (_, Kind::Timer) => format!("Timer, {}", length(i.length)),
    }
}

fn length(ms: u64) -> String {
    let s = ms.div_ceil(1000);
    let parts = [(s / 3600, "h"), (s / 60 % 60, "min"), (s % 60, "s")];
    parts.iter().filter(|(n, _)| *n > 0).map(|(n, u)| format!("{n} {u}")).collect::<Vec<_>>().join(" ")
}

fn report(what: &str, r: zbus::Result<()>) {
    if let Err(e) = r {
        eprintln!("rime-clock: {what}: {e}");
    }
}

/// Held for as long as the descriptor is.
async fn inhibit() -> zbus::Result<OwnedFd> {
    let bus = Connection::system().await?;
    let r = bus.call_method(Some("org.freedesktop.login1"), "/org/freedesktop/login1", Some("org.freedesktop.login1.Manager"),
        "Inhibit", &("idle", "Rime Clock", "An alarm is ringing", "block")).await?;
    r.body().deserialize()
}

/// A message each time the time zone changes. Without timedated there are none.
pub async fn zone_changes() -> mpsc::UnboundedReceiver<()> {
    let (tx, rx) = mpsc::unbounded_channel();
    let listen = async {
        let bus = Connection::system().await?;
        let rule = MatchRule::builder().msg_type(Type::Signal).path("/org/freedesktop/timedate1")?
            .interface("org.freedesktop.DBus.Properties")?.build();
        MessageStream::for_match_rule(rule, &bus, None).await
    };
    match listen.await {
        Ok(mut s) => drop(tokio::spawn(async move {
            while let Some(Ok(_)) = s.next().await {
                if tx.send(()).is_err() {
                    return;
                }
            }
            // The bus is gone. Keep the sender, or the receiver would answer for ever.
            std::future::pending::<()>().await;
        })),
        Err(e) => {
            eprintln!("rime-clock: a new time zone will only be noticed after a restart: {e}");
            std::mem::forget(tx);
        }
    }
    rx
}

#[cfg(test)]
mod tests {
    #[test]
    fn lengths() {
        assert_eq!((super::length(600_000), super::length(5_430_000)), ("10 min".into(), "1 h 30 min 30 s".into()));
    }
}
