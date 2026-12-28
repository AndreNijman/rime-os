//! `rime-buds daemon`: follows the earbuds in BlueZ, opens the control channel when a client needs it,
//! closes it when idle, and serves clients on the socket.

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use anyhow::{Context, Result, bail};
use bluer::{Adapter, AdapterEvent, Address, DeviceEvent, DeviceProperty, Session, SessionEvent};
use futures::StreamExt;
use futures::stream::SelectAll;
use rime_buds_proto::{Kind, Reply, Request as Mdr};
use serde::Serialize;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader, Lines};
use tokio::net::unix::{OwnedReadHalf, OwnedWriteHalf};
use tokio::net::{UnixListener, UnixStream};
use tokio::signal::unix::{SignalKind, signal};
use tokio::sync::{Mutex, MutexGuard, Notify, broadcast, watch};
use tokio::time::{Instant, sleep, sleep_until, timeout};

use crate::change::may_reconnect;
use crate::ipc::{self, Change, MonitorLine, Outcome, Request};
use crate::link::{Conn, LinkError, MDR_UUID};
use crate::state::{self, Link, Settings, State};

pub struct Options {
    pub device: Option<Address>,
    pub idle: Duration,
}

/// What the channel's reader task and the daemon share.
pub struct Shared {
    pub state: watch::Sender<State>,
    monitor: broadcast::Sender<Arc<MonitorLine>>,
    /// Set by the reader on a noise control notify; the daemon then reads the wear status again.
    pub wearing_stale: Notify,
}

impl Shared {
    pub fn apply(&self, reply: &Reply) {
        let now = unix_secs();
        self.state.send_if_modified(|s| {
            let before = s.clone();
            s.apply(reply, now);
            *s != before
        });
    }

    pub fn set_link(&self, link: Link, error: Option<String>) {
        self.state.send_if_modified(|s| {
            // A note about why the channel closed stays until the next attempt to open it.
            let note = if link == Link::Closed {
                s.link_note.clone()
            } else {
                None
            };
            let changed = s.link != link || s.link_error != error || s.link_note != note;
            s.link = link;
            s.link_error = error;
            s.link_note = note;
            changed
        });
    }

    /// The reader stopped. `by_buds` means the earbuds closed the channel or moved it to another
    /// transport, which is shown as a note and not as an error.
    pub fn link_lost(&self, reason: &str, by_buds: bool) {
        if by_buds {
            eprintln!("control channel closed: {reason}");
            self.note(format!("control channel closed: {reason}"));
        } else {
            eprintln!("control channel lost: {reason}");
            self.note(format!("control channel lost: {reason}"));
        }
        self.state.send_if_modified(|s| {
            let open = s.link == Link::Open;
            if open {
                s.link = Link::Closed;
                if by_buds {
                    s.link_note = Some(reason.to_owned());
                }
            }
            open
        });
    }

    pub fn note(&self, text: String) {
        if self.monitor.receiver_count() > 0 {
            let _ = self.monitor.send(Arc::new(MonitorLine {
                t_ms: unix_millis(),
                dir: "note".into(),
                kind: None,
                seq: None,
                hex: None,
                text: Some(text),
            }));
        }
    }

    pub fn frame(
        &self,
        dir: &str,
        kind: Kind,
        seq: u8,
        payload: &[u8],
        text: impl FnOnce() -> String,
    ) {
        if self.monitor.receiver_count() == 0 {
            return;
        }
        let hex = payload
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<Vec<_>>()
            .join(" ");
        let text = text();
        let _ = self.monitor.send(Arc::new(MonitorLine {
            t_ms: unix_millis(),
            dir: dir.into(),
            kind: Some(kind.byte()),
            seq: Some(seq),
            hex: Some(hex),
            text: (!text.is_empty()).then_some(text),
        }));
    }
}

/// The buds are busy with their own set-up right after they connect.
const READ_AFTER_CONNECT: Duration = Duration::from_secs(3);
const ADAPTER_RETRY: Duration = Duration::from_mins(2);
/// How long a change that restarts the buds' connections may take to come back.
const RECONNECT_TIMEOUT: Duration = Duration::from_secs(30);
/// rime-remoted waits five seconds longer than this.
const CONNECT_TIMEOUT: Duration = Duration::from_secs(20);

struct Daemon {
    session: Session,
    options: Options,
    shared: Arc<Shared>,
    slot: Mutex<Slot>,
    /// Wakes the idle closer when the channel opens or is used.
    wake: Notify,
    /// The buds connected.
    connected: Notify,
    cache_dir: Option<PathBuf>,
}

struct Slot {
    conn: Option<Conn>,
    last_used: Instant,
    /// Monitors that keep the channel open.
    holds: usize,
}

impl Slot {
    fn conn(&mut self) -> &mut Conn {
        self.conn.as_mut().expect("open_slot opened the channel")
    }
}

pub async fn run(options: Options) -> Result<()> {
    let path = ipc::socket_path()?;
    let listener = bind(&path).await?;
    let session = Session::new()
        .await
        .context("cannot reach BlueZ over D-Bus")?;
    let cache_dir = cache_dir();
    let disabled = cache_dir
        .as_deref()
        .is_some_and(|dir| disabled_path(dir).exists());
    let daemon = Arc::new(Daemon {
        session,
        options,
        shared: Arc::new(Shared {
            state: watch::Sender::new(State {
                disabled,
                ..State::empty()
            }),
            monitor: broadcast::Sender::new(256),
            wearing_stale: Notify::new(),
        }),
        slot: Mutex::new(Slot {
            conn: None,
            last_used: Instant::now(),
            holds: 0,
        }),
        wake: Notify::new(),
        connected: Notify::new(),
        cache_dir,
    });
    tokio::spawn(daemon.clone().follow_bluez());
    tokio::spawn(daemon.clone().close_when_idle());
    tokio::spawn(daemon.clone().refresh_wearing_on_notify());
    tokio::spawn(daemon.clone().read_on_connect());

    let mut terminate = signal(SignalKind::terminate())?;
    let result = loop {
        tokio::select! {
            accepted = listener.accept() => match accepted {
                Ok((stream, _)) => {
                    tokio::spawn(daemon.clone().serve(stream));
                }
                Err(e) => break Err(e).context("accepting a client failed"),
            },
            _ = terminate.recv() => break Ok(()),
            _ = tokio::signal::ctrl_c() => break Ok(()),
        }
    };
    let _ = std::fs::remove_file(&path);
    result
}

async fn bind(path: &Path) -> Result<UnixListener> {
    if UnixStream::connect(path).await.is_ok() {
        bail!(
            "another rime-buds daemon is already serving {}",
            path.display()
        );
    }
    match std::fs::remove_file(path) {
        Ok(()) => {}
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
        Err(e) => return Err(e).with_context(|| format!("removing {}", path.display())),
    }
    UnixListener::bind(path).with_context(|| format!("binding {}", path.display()))
}

impl Daemon {
    // BlueZ

    async fn follow_bluez(self: Arc<Self>) {
        loop {
            if let Err(e) = self.follow_adapter().await {
                eprintln!("bluetooth: {e:#}");
            }
            self.select(None).await;
            self.wait_for_adapter().await;
        }
    }

    /// Bluetooth may start long after the daemon, or not at all, so this waits for the adapter to appear instead of
    /// asking often. The timer covers a failure that no event follows.
    async fn wait_for_adapter(&self) {
        let retry = sleep(ADAPTER_RETRY);
        tokio::pin!(retry);
        let Ok(events) = self.session.events().await else {
            return retry.await;
        };
        tokio::pin!(events);
        // It may have appeared before the events were asked for.
        if self.session.default_adapter().await.is_ok() {
            return sleep(Duration::from_secs(1)).await;
        }
        loop {
            tokio::select! {
                () = &mut retry => return,
                event = events.next() => match event {
                    Some(SessionEvent::AdapterAdded(_)) => return,
                    Some(SessionEvent::AdapterRemoved(_)) => {}
                    None => return retry.await,
                },
            }
        }
    }

    async fn follow_adapter(&self) -> Result<()> {
        let adapter = self.session.default_adapter().await?;
        let mut adapter_events = adapter.events().await?;
        loop {
            let candidates = self.candidates(&adapter).await?;
            let mut device_events = SelectAll::new();
            for device in &candidates {
                let address = device.address();
                device_events.push(device.events().await?.map(move |e| (address, e)).boxed());
            }
            self.reselect(&candidates).await;
            loop {
                tokio::select! {
                    event = adapter_events.next() => match event {
                        None => bail!("the Bluetooth adapter went away"),
                        Some(AdapterEvent::DeviceAdded(address)) => {
                            if self.is_candidate(&adapter, address).await {
                                break;
                            }
                        }
                        Some(AdapterEvent::DeviceRemoved(address)) => {
                            if candidates.iter().any(|d| d.address() == address) {
                                break;
                            }
                        }
                        Some(AdapterEvent::PropertyChanged(_)) => {}
                    },
                    Some((address, DeviceEvent::PropertyChanged(property))) = device_events.next() => {
                        match property {
                            DeviceProperty::Connected(_) => self.reselect(&candidates).await,
                            DeviceProperty::Paired(_) | DeviceProperty::Uuids(_) => break,
                            DeviceProperty::BatteryPercentage(level) => {
                                self.update_device(address, |d| d.bluez_battery = Some(level));
                            }
                            DeviceProperty::Alias(name) => {
                                self.update_device(address, |d| d.name = Some(name));
                            }
                            _ => {}
                        }
                    }
                }
            }
        }
    }

    /// Paired Classic devices offering the Sony control service, or only `--device`.
    async fn candidates(&self, adapter: &Adapter) -> Result<Vec<bluer::Device>> {
        let mut found = Vec::new();
        for address in adapter.device_addresses().await? {
            if self.is_candidate(adapter, address).await {
                found.push(adapter.device(address)?);
            }
        }
        Ok(found)
    }

    async fn is_candidate(&self, adapter: &Adapter, address: Address) -> bool {
        if let Some(only) = self.options.device {
            return address == only;
        }
        let Ok(device) = adapter.device(address) else {
            return false;
        };
        // The service is found over SDP, so the buds' LE identity never lists it.
        device.is_paired().await.unwrap_or(false)
            && device
                .uuids()
                .await
                .ok()
                .flatten()
                .is_some_and(|uuids| uuids.contains(&MDR_UUID))
    }

    /// Picks the device to follow: the current one while connected, else any connected one, else
    /// the current one, else the first.
    async fn reselect(&self, candidates: &[bluer::Device]) {
        let mut connected = Vec::with_capacity(candidates.len());
        for device in candidates {
            connected.push(device.is_connected().await.unwrap_or(false));
        }
        let current = self
            .shared
            .state
            .borrow()
            .device
            .as_ref()
            .and_then(|d| d.address.parse::<Address>().ok());
        let is_current = |i: &usize| Some(candidates[*i].address()) == current;
        let indices = 0..candidates.len();
        let pick = indices
            .clone()
            .find(|i| connected[*i] && is_current(i))
            .or_else(|| indices.clone().find(|i| connected[*i]))
            .or_else(|| indices.clone().find(is_current))
            .or_else(|| indices.clone().next());
        let Some(i) = pick else {
            self.select(None).await;
            return;
        };
        let device = &candidates[i];
        self.select(Some(state::Device {
            address: device.address().to_string(),
            name: device.alias().await.ok(),
            connected: connected[i],
            bluez_battery: device.battery_percentage().await.ok().flatten(),
        }))
        .await;
    }

    async fn select(&self, device: Option<state::Device>) {
        let (same, was_connected) = {
            let state = self.shared.state.borrow();
            match (&state.device, &device) {
                (Some(old), Some(new)) => (old.address == new.address, old.connected),
                (None, None) => (true, false),
                _ => (false, false),
            }
        };
        let connected = device.as_ref().is_some_and(|d| d.connected);
        if !same || (was_connected && !connected) {
            let mut slot = self.slot.lock().await;
            self.close(&mut slot);
        }
        let settings = match &device {
            Some(d) if !same => Some(self.load_settings(&d.address)),
            _ => None,
        };
        self.shared.state.send_if_modified(|s| {
            let before = s.clone();
            if let Some(settings) = settings {
                *s = State {
                    settings,
                    disabled: s.disabled,
                    ..State::empty()
                };
            } else if device.is_none() {
                *s = State {
                    disabled: s.disabled,
                    ..State::empty()
                };
            } else if !connected {
                s.forget_connection();
            }
            s.device = device;
            *s != before
        });
        if connected && !(same && was_connected) {
            self.connected.notify_one();
        }
    }

    fn update_device(&self, address: Address, change: impl FnOnce(&mut state::Device)) {
        let address = address.to_string();
        self.shared.state.send_if_modified(|s| match &mut s.device {
            Some(d) if d.address == address => {
                let before = d.clone();
                change(d);
                *d != before
            }
            _ => false,
        });
    }

    // The control channel

    /// Reads everything once each time the buds connect, so their levels show without being asked for. The channel
    /// may be held by another device's app; the next request tries again.
    async fn read_on_connect(self: Arc<Self>) {
        loop {
            self.connected.notified().await;
            sleep(READ_AFTER_CONNECT).await;
            let wanted = {
                let s = self.shared.state.borrow();
                !s.disabled && s.device.as_ref().is_some_and(|d| d.connected)
            };
            if wanted && let Err(e) = self.refresh().await {
                eprintln!("reading the earbuds after they connected: {e:#}");
            }
        }
    }

    /// The slot with an open channel, opening it if needed. A new channel has not read the settings yet.
    async fn open_slot(&self) -> Result<MutexGuard<'_, Slot>> {
        let mut slot = self.slot.lock().await;
        if slot.conn.as_ref().is_some_and(|c| !c.alive()) {
            slot.conn = None;
        }
        if slot.conn.is_none() {
            slot.conn = Some(self.open().await?);
            slot.last_used = Instant::now();
            self.wake.notify_one();
        }
        Ok(slot)
    }

    async fn open(&self) -> Result<Conn> {
        let address = {
            let state = self.shared.state.borrow();
            if state.disabled {
                bail!("rime-buds is turned off; run `rime-buds enable` to use the earbuds again");
            }
            match &state.device {
                None => bail!("no Sony earbuds are paired"),
                Some(d) if !d.connected => bail!("the earbuds are not connected"),
                Some(d) => d.address.parse::<Address>()?,
            }
        };
        self.shared.set_link(Link::Opening, None);
        let opened = Conn::open(&self.session, address, self.shared.clone()).await;
        let conn = match opened {
            Ok(conn) => conn,
            Err(e) => {
                let link = if matches!(e, LinkError::Busy(_)) {
                    Link::Busy
                } else {
                    Link::Failed
                };
                eprintln!("opening the control channel: {e}");
                self.shared.set_link(link, Some(e.to_string()));
                return Err(e.into());
            }
        };
        eprintln!("opened the control channel to {address}");
        self.shared.set_link(Link::Open, None);
        Ok(conn)
    }

    /// Ends an operation on the channel. A broken channel is closed.
    fn done<T>(&self, slot: &mut Slot, result: Result<T, LinkError>) -> Result<T> {
        if let Err(LinkError::Broken(reason)) = &result {
            eprintln!("closing the control channel: {reason}");
            slot.conn = None;
            self.shared.set_link(Link::Failed, Some(reason.clone()));
        }
        slot.last_used = Instant::now();
        self.wake.notify_one();
        Ok(result?)
    }

    fn close(&self, slot: &mut Slot) {
        if slot.conn.take().is_some() {
            eprintln!("closed the control channel");
            self.shared.note("closed the control channel".into());
        }
        self.shared.set_link(Link::Closed, None);
    }

    async fn close_when_idle(self: Arc<Self>) {
        loop {
            let deadline = {
                let slot = self.slot.lock().await;
                (slot.conn.is_some() && slot.holds == 0).then(|| slot.last_used + self.options.idle)
            };
            let Some(deadline) = deadline else {
                self.wake.notified().await;
                continue;
            };
            tokio::select! {
                () = sleep_until(deadline) => {
                    let mut slot = self.slot.lock().await;
                    if slot.conn.is_some()
                        && slot.holds == 0
                        && slot.last_used + self.options.idle <= Instant::now()
                    {
                        self.close(&mut slot);
                    }
                }
                () = self.wake.notified() => {}
            }
        }
    }

    /// The buds do not notify wear changes, but they change the noise mode when an earbud comes
    /// out, so each noise control notify triggers a read of the wear status.
    async fn refresh_wearing_on_notify(self: Arc<Self>) {
        loop {
            self.shared.wearing_stale.notified().await;
            let mut slot = self.slot.lock().await;
            if slot.conn.as_ref().is_some_and(Conn::alive) {
                let result = slot.conn().read_wearing(&self.shared).await;
                let _ = self.done(&mut slot, result);
            }
        }
    }

    async fn refresh(&self) -> Result<()> {
        let mut slot = self.open_slot().await?;
        let conn = slot.conn();
        // Another request read everything a moment ago.
        if conn
            .synced
            .is_some_and(|t| t.elapsed() < Duration::from_secs(2))
        {
            return self.done(&mut slot, Ok(()));
        }
        let result = conn.sync(&self.shared).await;
        self.done(&mut slot, result)?;
        self.synced();
        Ok(())
    }

    /// Turns the daemon off or on. While off it closes the control channel and never opens it, so
    /// other devices and apps can hold it.
    async fn set_disabled(&self, disabled: bool) {
        // Published first, so a request that is opening the channel cannot leave it open.
        self.shared.state.send_if_modified(|s| {
            let changed = s.disabled != disabled;
            s.disabled = disabled;
            changed
        });
        if disabled {
            let mut slot = self.slot.lock().await;
            self.close(&mut slot);
        }
        let Some(dir) = self.cache_dir.as_deref() else {
            return;
        };
        let path = disabled_path(dir);
        let saved = if disabled {
            std::fs::create_dir_all(dir).and_then(|()| std::fs::write(&path, b""))
        } else {
            match std::fs::remove_file(&path) {
                Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
                other => other,
            }
        };
        if let Err(e) = saved {
            eprintln!("saving {}: {e}", path.display());
        }
    }

    async fn set(&self, change: Change) -> Result<()> {
        let mut slot = self.open_slot().await?;
        let caps = self.shared.state.borrow().settings.caps.clone();
        let result = slot.conn().set(&self.shared, change, &caps).await;
        let restarts = may_reconnect(change)
            && slot.conn().written
            && matches!(result, Err(LinkError::Broken(_)));
        if restarts {
            self.close(&mut slot);
            drop(slot);
            self.confirm_after_reconnect(change).await?;
        } else {
            self.done(&mut slot, result)?;
        }
        self.save_settings();
        Ok(())
    }

    /// The buds dropped their connections to make `change`. Waits for them and checks it.
    async fn confirm_after_reconnect(&self, change: Change) -> Result<()> {
        let deadline = Instant::now() + RECONNECT_TIMEOUT;
        loop {
            sleep(Duration::from_secs(1)).await;
            if let Ok(mut slot) = self.open_slot().await {
                let result = slot.conn().holds(&self.shared, change).await;
                if let Ok(held) = self.done(&mut slot, result) {
                    if held {
                        return Ok(());
                    }
                    bail!("the earbuds reconnected without making the change");
                }
            }
            if Instant::now() > deadline {
                bail!("the earbuds disconnected to make the change and have not come back");
            }
        }
    }

    /// Connects or disconnects the earbuds here. BlueZ connects the sound with it; the control channel opens by itself
    /// a moment later.
    async fn set_connected(&self, connect: bool) -> Result<()> {
        let address = match &self.shared.state.borrow().device {
            None => bail!("no Sony earbuds are paired"),
            Some(d) => d.address.parse::<Address>()?,
        };
        let device = self.session.default_adapter().await?.device(address)?;
        if device.is_connected().await? == connect {
            return Ok(());
        }
        if !connect {
            let mut slot = self.slot.lock().await;
            self.close(&mut slot);
            drop(slot);
            return device
                .disconnect()
                .await
                .context("the earbuds did not disconnect");
        }
        timeout(CONNECT_TIMEOUT, device.connect())
            .await
            .context("the earbuds did not answer; are they out of their case?")?
            .context("the earbuds did not connect; are they out of their case?")
    }

    async fn power_off(&self) -> Result<()> {
        let mut slot = self.open_slot().await?;
        if !slot.conn().support.power_off {
            bail!("these earbuds cannot be turned off from here");
        }
        let result = slot.conn().request(&self.shared, Mdr::PowerOff).await;
        self.done(&mut slot, result)?;
        Ok(())
    }

    /// Reads the settings on a channel that a change opened. The change was already answered, so it did not wait.
    async fn read_if_new(&self) {
        let mut slot = self.slot.lock().await;
        if slot
            .conn
            .as_ref()
            .is_some_and(|c| c.alive() && c.synced.is_none())
        {
            let result = slot.conn().sync(&self.shared).await;
            if self.done(&mut slot, result).is_ok() {
                self.synced();
            }
        }
    }

    // Clients

    async fn serve(self: Arc<Self>, stream: UnixStream) {
        let (read, mut write) = stream.into_split();
        let mut lines = BufReader::new(read).lines();
        let Ok(Some(line)) = lines.next_line().await else {
            return;
        };
        let request = match serde_json::from_str::<Request>(&line) {
            Ok(request) => request,
            Err(e) => {
                let outcome = Outcome::from_result(Err(e).context("bad request"));
                let _ = write.write_all(&json_line(&outcome)).await;
                return;
            }
        };
        match request {
            Request::Status => {
                let line = json_line(&*self.shared.state.borrow());
                let _ = write.write_all(&line).await;
            }
            Request::Subscribe => self.subscribe(write, lines).await,
            Request::Refresh => {
                let outcome = Outcome::from_result(self.refresh().await);
                let _ = write.write_all(&json_line(&outcome)).await;
            }
            Request::Set { change } => {
                let outcome = Outcome::from_result(self.set(change).await);
                let _ = write.write_all(&json_line(&outcome)).await;
                self.read_if_new().await;
            }
            Request::Monitor => self.monitor(write, lines).await,
            Request::PowerOff => {
                let outcome = Outcome::from_result(self.power_off().await);
                let _ = write.write_all(&json_line(&outcome)).await;
            }
            Request::Connect | Request::Disconnect => {
                let result = self
                    .set_connected(matches!(request, Request::Connect))
                    .await;
                let _ = write
                    .write_all(&json_line(&Outcome::from_result(result)))
                    .await;
            }
            Request::LetGo => {
                let mut slot = self.slot.lock().await;
                self.close(&mut slot);
                drop(slot);
                let _ = write
                    .write_all(&json_line(&Outcome::from_result(Ok(()))))
                    .await;
            }
            Request::Enable | Request::Disable => {
                self.set_disabled(matches!(request, Request::Disable)).await;
                let _ = write
                    .write_all(&json_line(&Outcome::from_result(Ok(()))))
                    .await;
            }
        }
    }

    async fn subscribe(
        &self,
        mut write: OwnedWriteHalf,
        mut lines: Lines<BufReader<OwnedReadHalf>>,
    ) {
        let mut states = self.shared.state.subscribe();
        loop {
            let line = json_line(&*states.borrow_and_update());
            if write.write_all(&line).await.is_err() {
                return;
            }
            tokio::select! {
                changed = states.changed() => if changed.is_err() { return },
                // Anything but more input means the client went away.
                next = lines.next_line() => if !matches!(next, Ok(Some(_))) { return },
            }
        }
    }

    /// Holds the channel open with the operation log on and streams its frames.
    async fn monitor(&self, mut write: OwnedWriteHalf, mut lines: Lines<BufReader<OwnedReadHalf>>) {
        let mut frames = self.shared.monitor.subscribe();
        let started = async {
            let mut slot = self.open_slot().await?;
            let result = slot
                .conn()
                .request(&self.shared, Mdr::OperationLog(true))
                .await;
            self.done(&mut slot, result)?;
            slot.holds += 1;
            anyhow::Ok(())
        }
        .await;
        let worn = |s: &State| (s.battery.left.is_some(), s.battery.right.is_some());
        let mut buds = worn(&self.shared.state.borrow());
        let ok = started.is_ok();
        let _ = write
            .write_all(&json_line(&Outcome::from_result(started)))
            .await;
        if !ok {
            return;
        }
        let mut states = self.shared.state.subscribe();
        self.read_presets().await;
        loop {
            tokio::select! {
                frame = frames.recv() => match frame {
                    Ok(line) => {
                        if write.write_all(&json_line(&*line)).await.is_err() {
                            break;
                        }
                    }
                    Err(broadcast::error::RecvError::Lagged(n)) => {
                        self.shared.note(format!("{n} frames were not shown"));
                    }
                    Err(broadcast::error::RecvError::Closed) => break,
                },
                changed = states.changed() => {
                    if changed.is_err() || states.borrow_and_update().link != Link::Open {
                        // Let the note about the closed channel through first.
                        while let Ok(line) = frames.try_recv() {
                            let _ = write.write_all(&json_line(&*line)).await;
                        }
                        break;
                    }
                    // An earbud went into or came out of its case.
                    let now = worn(&states.borrow());
                    if now != buds {
                        buds = now;
                        self.read_presets().await;
                    }
                }
                next = lines.next_line() => if !matches!(next, Ok(Some(_))) { break },
            }
        }
        let mut slot = self.slot.lock().await;
        slot.holds -= 1;
        if slot.holds == 0 && slot.conn.as_ref().is_some_and(Conn::alive) {
            let result = slot
                .conn()
                .request(&self.shared, Mdr::OperationLog(false))
                .await;
            let _ = self.done(&mut slot, result);
        } else {
            slot.last_used = Instant::now();
            self.wake.notify_one();
        }
    }

    /// Reads the touch presets so the monitor shows them, for example after an earbud is docked.
    async fn read_presets(&self) {
        let mut slot = self.slot.lock().await;
        if slot.conn.as_ref().is_some_and(Conn::alive) {
            let result = slot
                .conn()
                .request(&self.shared, Mdr::AssignablePresets)
                .await;
            let _ = self.done(&mut slot, result);
        }
    }

    // The settings cache

    fn synced(&self) {
        let now = unix_secs();
        self.shared
            .state
            .send_modify(|s| s.settings.synced_at = Some(now));
        self.save_settings();
    }

    fn settings_path(&self, address: &str) -> Option<PathBuf> {
        Some(self.cache_dir.as_ref()?.join(format!("{address}.json")))
    }

    fn load_settings(&self, address: &str) -> Settings {
        self.settings_path(address)
            .and_then(|path| std::fs::read(path).ok())
            .and_then(|bytes| serde_json::from_slice(&bytes).ok())
            .unwrap_or_default()
    }

    fn save_settings(&self) {
        let (address, settings) = {
            let state = self.shared.state.borrow();
            let Some(device) = &state.device else { return };
            (device.address.clone(), state.settings.clone())
        };
        let Some(path) = self.settings_path(&address) else {
            return;
        };
        if let Err(e) = write_atomic(&path, &json_line(&settings)) {
            eprintln!("saving {}: {e:#}", path.display());
        }
    }
}

fn cache_dir() -> Option<PathBuf> {
    let base = std::env::var_os("XDG_STATE_HOME")
        .map(PathBuf::from)
        .or_else(|| Some(PathBuf::from(std::env::var_os("HOME")?).join(".local/state")))?;
    Some(base.join("rime-buds"))
}

/// Exists while the daemon is turned off, so it stays off across restarts.
fn disabled_path(cache_dir: &Path) -> PathBuf {
    cache_dir.join("disabled")
}

fn write_atomic(path: &Path, bytes: &[u8]) -> Result<()> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    let tmp = path.with_extension("json.tmp");
    std::fs::write(&tmp, bytes)?;
    std::fs::rename(&tmp, path)?;
    Ok(())
}

fn json_line(value: &impl Serialize) -> Vec<u8> {
    let mut line = serde_json::to_vec(value).expect("plain data serializes");
    line.push(b'\n');
    line
}

pub fn unix_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| d.as_secs())
}

fn unix_millis() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |d| u64::try_from(d.as_millis()).unwrap_or(u64::MAX))
}
