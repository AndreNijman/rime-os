//! BlueZ over D-Bus: finding the watch, pairing with it, and opening the channel.
//!
//! Registering a `GattProfile1` for the watch's service is what makes BlueZ reconnect by itself, so nothing here scans
//! or retries on a clock while the watch is away.

use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use anyhow::{anyhow, bail, Context, Result};
use futures_util::StreamExt;
use tokio::sync::{mpsc, oneshot, Notify};
use zbus::message::Type;
use zbus::zvariant::{ObjectPath, OwnedObjectPath, OwnedValue, Value};
use zbus::{interface, Connection, MatchRule, MessageStream};

use crate::hub::{Event, Pairing};
use crate::proto::{self, FromWatch, Lines};
use crate::sys::{Address, Channel};

const ROOT: &str = "/org/rimeos/watch";
type Props = HashMap<String, OwnedValue>;
type Objects = HashMap<OwnedObjectPath, HashMap<String, Props>>;

#[derive(Debug, Clone)]
pub struct Device {
    /// Which of LE and classic BlueZ reconnects over; only for a watch it knows to have both.
    pub bearer: Option<String>,
    pub path: OwnedObjectPath,
    pub name: String,
    pub paired: bool,
    pub connected: bool,
    pub resolved: bool,
    pub address: Option<Address>,
}

fn get<T: TryFrom<OwnedValue>>(p: &Props, key: &str) -> Option<T> {
    p.get(key).and_then(|v| v.try_clone().ok()).and_then(|v| T::try_from(v).ok())
}

pub async fn objects(bus: &Connection) -> Result<Objects> {
    let r = bus.call_method(Some("org.bluez"), "/", Some("org.freedesktop.DBus.ObjectManager"), "GetManagedObjects", &()).await?;
    Ok(r.body().deserialize()?)
}

/// Every device offering the watch's service, paired ones first.
pub fn watches(all: &Objects) -> Vec<Device> {
    let mut out: Vec<Device> = all.iter().filter_map(|(path, ifaces)| {
        let p = ifaces.get("org.bluez.Device1")?;
        let uuids: Vec<String> = get(p, "UUIDs").unwrap_or_default();
        uuids.iter().any(|u| u.eq_ignore_ascii_case(proto::SERVICE)).then(|| Device {
            path: path.clone(),
            name: get(p, "Alias").unwrap_or_default(),
            paired: get(p, "Paired").unwrap_or(false),
            connected: get(p, "Connected").unwrap_or(false),
            resolved: get(p, "ServicesResolved").unwrap_or(false),
            bearer: get(p, "PreferredBearer"),
            address: Address::parse(&get::<String>(p, "Address").unwrap_or_default(), &get::<String>(p, "AddressType").unwrap_or_default()),
        })
    }).collect();
    out.sort_by_key(|d| (!d.paired, d.path.to_string()));
    out
}

fn adapter(all: &Objects) -> Option<(OwnedObjectPath, bool)> {
    let mut found: Vec<_> = all.iter().filter(|(_, i)| i.contains_key("org.bluez.GattManager1"))
        .map(|(p, i)| (p.clone(), i.get("org.bluez.Adapter1").and_then(|a| get(a, "Powered")).unwrap_or(false))).collect();
    found.sort_by_key(|(p, _)| p.to_string());
    found.into_iter().next()
}

/// Wakes whenever something about a Bluetooth device, or BlueZ itself, has changed. A burst counts once.
pub struct Changes(Arc<Notify>, tokio::task::JoinHandle<()>);

impl Changes {
    pub async fn next(&self) {
        self.0.notified().await;
    }
}

impl Drop for Changes {
    fn drop(&mut self) {
        self.1.abort();
    }
}

pub async fn changes(bus: &Connection) -> Result<Changes> {
    let owner = MatchRule::builder().msg_type(Type::Signal).sender("org.freedesktop.DBus")?
        .member("NameOwnerChanged")?.arg(0, "org.bluez")?.build();
    let mut rules = vec![owner];
    for (iface, member) in [
        ("org.freedesktop.DBus.Properties", "PropertiesChanged"),
        ("org.freedesktop.DBus.ObjectManager", "InterfacesAdded"),
        ("org.freedesktop.DBus.ObjectManager", "InterfacesRemoved"),
    ] {
        rules.push(MatchRule::builder().msg_type(Type::Signal).sender("org.bluez")?.interface(iface)?.member(member)?.build());
    }
    signals(bus, rules).await
}

/// Read at once, whoever is busy: a full queue would hold up everything else on this connection.
pub async fn signals(bus: &Connection, rules: Vec<MatchRule<'static>>) -> Result<Changes> {
    let mut all = futures_util::stream::SelectAll::new();
    for r in rules {
        all.push(MessageStream::for_match_rule(r, bus, Some(64)).await?);
    }
    let wake = Arc::new(Notify::new());
    let ring = wake.clone();
    Ok(Changes(wake, tokio::spawn(async move {
        while all.next().await.is_some() {
            ring.notify_one();
        }
    })))
}

struct Profile;
#[interface(name = "org.bluez.GattProfile1")]
impl Profile {
    fn release(&self) {}
    #[zbus(property, name = "UUIDs")]
    fn uuids(&self) -> Vec<String> {
        vec![proto::SERVICE.into()]
    }
}

/// Answers BlueZ's question during pairing by asking the person.
struct Agent {
    events: mpsc::UnboundedSender<Event>,
    answer: Answer,
}
#[interface(name = "org.bluez.Agent1")]
impl Agent {
    fn release(&self) {}
    fn cancel(&self) {
        self.answer.lock().unwrap().take();
    }
    async fn request_confirmation(&self, _device: ObjectPath<'_>, passkey: u32) -> zbus::fdo::Result<()> {
        let (tx, rx) = oneshot::channel();
        *self.answer.lock().unwrap() = Some(tx);
        let _ = self.events.send(Event::Pairing(Pairing::Confirm { code: format!("{passkey:06}") }));
        match tokio::time::timeout(Duration::from_secs(60), rx).await {
            Ok(Ok(true)) => Ok(()),
            _ => Err(zbus::fdo::Error::AuthFailed("not confirmed".into())),
        }
    }
    // Pairing without a code on both screens is refused: nothing would show that this is the right watch.
    fn request_authorization(&self, _device: ObjectPath<'_>) -> zbus::fdo::Result<()> {
        Err(zbus::fdo::Error::AuthFailed("the watch offered no code".into()))
    }
}

type Answer = Arc<Mutex<Option<oneshot::Sender<bool>>>>;

pub struct Bluez {
    bus: Connection,
    events: mpsc::UnboundedSender<Event>,
    answer: Answer,
    pairing: Mutex<Option<tokio::task::JoinHandle<()>>>,
    out: Mutex<Option<mpsc::Sender<Vec<u8>>>>,
    hang_up: Notify,
}

impl Bluez {
    pub async fn new(bus: Connection, events: mpsc::UnboundedSender<Event>) -> Result<Arc<Bluez>> {
        let answer = Answer::default();
        let server = bus.object_server();
        server.at(ROOT, zbus::fdo::ObjectManager).await?;
        server.at(format!("{ROOT}/profile"), Profile).await?;
        server.at(format!("{ROOT}/agent"), Agent { events: events.clone(), answer: answer.clone() }).await?;
        Ok(Arc::new(Bluez { bus, events, answer, pairing: Mutex::default(), out: Mutex::default(), hang_up: Notify::new() }))
    }

    async fn call<B>(&self, path: &ObjectPath<'_>, iface: &str, method: &str, body: &B) -> zbus::Result<()>
    where
        B: serde::Serialize + zbus::zvariant::DynamicType,
    {
        self.bus.call_method(Some("org.bluez"), path, Some(iface), method, body).await.map(drop)
    }

    /// Queue a line for the watch. A watch too slow to take 256 of them is dropped and starts again from a snapshot.
    pub fn send(&self, line: Vec<u8>) {
        let mut out = self.out.lock().unwrap();
        if out.as_ref().is_some_and(|o| o.try_send(line).is_err()) {
            *out = None;
            self.hang_up.notify_one();
        }
    }

    /// Keep the channel open whenever the paired watch is connected. Never returns.
    pub async fn run(self: Arc<Self>) -> Result<()> {
        let changed = changes(&self.bus).await?;
        let mut registered = None;
        let mut known = None;
        let mut wait = Duration::from_secs(1);
        loop {
            // BlueZ may not be running, or have no adapter yet; a signal says when that changes.
            let all = objects(&self.bus).await.unwrap_or_default();
            let adapter = adapter(&all);
            if registered != adapter {
                if let Some((path, true)) = &adapter {
                    let options: HashMap<&str, Value<'_>> = HashMap::new();
                    let root = ObjectPath::try_from(ROOT)?;
                    if let Err(e) = self.call(path, "org.bluez.GattManager1", "RegisterApplication", &(root, options)).await {
                        eprintln!("rime-watch: BlueZ will not reconnect the watch by itself: {e}");
                    }
                }
                registered = adapter;
            }
            let device = watches(&all).into_iter().find(|d| d.paired);
            // By default BlueZ reconnects over whichever of LE and classic was used last, so one classic page from the
            // watch, which is how it wakes this phone, would end the LE link's own reconnecting. The setting appears
            // once BlueZ knows that the watch has both.
            if let Some(d) = device.as_ref().filter(|d| d.bearer.as_deref().is_some_and(|b| b != "le")) {
                let le = ("org.bluez.Device1", "PreferredBearer", Value::from("le"));
                if let Err(e) = self.call(&d.path, "org.freedesktop.DBus.Properties", "Set", &le).await {
                    eprintln!("rime-watch: BlueZ may not reconnect the watch by itself: {e}");
                }
            }
            let name = device.as_ref().map(|d| d.name.clone());
            if known.as_ref() != Some(&name) {
                known = Some(name.clone());
                let _ = self.events.send(Event::Paired(name));
            }
            let mut retry = false;
            if let Some(d) = device.filter(|d| d.connected && d.resolved) {
                match self.serve(&d, &all).await {
                    Ok(()) => wait = Duration::from_secs(1),
                    Err(e) => eprintln!("rime-watch: {e:#}"),
                }
                retry = true;
            } else {
                wait = Duration::from_secs(1);
            }
            // While the watch is connected without a channel (its app was restarted, say), try again now and then.
            let pause = async {
                if retry { tokio::time::sleep(wait).await } else { std::future::pending().await }
            };
            tokio::select! {
                // Signals come in bursts; one look just after is enough.
                _ = changed.next() => tokio::time::sleep(Duration::from_millis(50)).await,
                _ = pause => wait = (wait * 2).min(Duration::from_secs(60)),
            }
        }
    }

    async fn serve(&self, d: &Device, all: &Objects) -> Result<()> {
        let prefix = format!("{}/", d.path.as_str());
        let char = all.iter().find(|(p, i)| {
            p.as_str().starts_with(&prefix)
                && i.get("org.bluez.GattCharacteristic1").and_then(|c| get::<String>(c, "UUID"))
                    .is_some_and(|u| u.eq_ignore_ascii_case(proto::PSM_CHAR))
        }).map(|(p, _)| p).ok_or_else(|| anyhow!("the watch is connected but its Rime app is not running"))?;
        let options: HashMap<&str, Value<'_>> = HashMap::new();
        let limit = Duration::from_secs(20);
        let r = tokio::time::timeout(limit, self.bus.call_method(Some("org.bluez"), char, Some("org.bluez.GattCharacteristic1"), "ReadValue", &(options,)))
            .await.context("asking the watch for its channel")??;
        let value: Vec<u8> = r.body().deserialize()?;
        let psm = u16::from_le_bytes(value.as_slice().try_into().context("the watch gave no channel number")?);
        let address = d.address.ok_or_else(|| anyhow!("BlueZ gave no address for the watch"))?;
        let channel = tokio::time::timeout(limit, Channel::connect(address, psm)).await?.context("opening the channel to the watch")?;

        let (tx, mut rx) = mpsc::channel::<Vec<u8>>(256);
        *self.out.lock().unwrap() = Some(tx);
        let _ = self.events.send(Event::Up);
        let read = async {
            let (mut lines, mut buf) = (Lines::default(), [0u8; 4096]);
            loop {
                let n = channel.read(&mut buf).await?;
                if n == 0 {
                    return Ok(());
                }
                for l in lines.push(&buf[..n]).map_err(|()| anyhow!("the watch sent a line that never ended"))? {
                    match serde_json::from_slice::<FromWatch>(&l) {
                        Ok(m) => drop(self.events.send(Event::Watch(m))),
                        Err(e) => eprintln!("rime-watch: a message from the watch made no sense: {e}"),
                    }
                }
            }
        };
        let write = async {
            while let Some(mut l) = rx.recv().await {
                // Everything already waiting goes in one burst, so the radio wakes once.
                while let Ok(more) = rx.try_recv() {
                    l.extend(more);
                }
                channel.write_all(&l).await?;
            }
            Ok(())
        };
        let end: Result<()> = tokio::select! { r = read => r, r = write => r, _ = self.hang_up.notified() => Ok(()) };
        *self.out.lock().unwrap() = None;
        let _ = self.events.send(Event::Down);
        // Walking out of range ends the socket with an error; that is not a fault.
        match end {
            Err(e) if e.downcast_ref::<std::io::Error>().is_none() => Err(e),
            _ => Ok(()),
        }
    }

    pub fn confirm(&self, ok: bool) {
        if let Some(a) = self.answer.lock().unwrap().take() {
            let _ = a.send(ok);
        }
    }

    /// Look for a watch in pairing mode for a minute and pair with it. A second call starts over.
    pub fn pair(self: &Arc<Self>) {
        let me = self.clone();
        let task = tokio::spawn(async move {
            let _ = me.events.send(Event::Pairing(Pairing::Searching));
            let end = match me.try_pair().await {
                Ok(()) => Pairing::Done,
                Err(e) => Pairing::Failed { why: format!("{e:#}") },
            };
            let _ = me.events.send(Event::Pairing(end));
        });
        if let Some(old) = self.pairing.lock().unwrap().replace(task) {
            old.abort();
        }
    }

    async fn try_pair(&self) -> Result<()> {
        let all = objects(&self.bus).await.context("Bluetooth is not running")?;
        let (adapter, powered) = adapter(&all).ok_or_else(|| anyhow!("this phone has no Bluetooth radio"))?;
        if !powered {
            bail!("Bluetooth is off");
        }
        if let Some(d) = watches(&all).into_iter().find(|d| d.paired) {
            bail!("{} is already paired; forget it first", d.name);
        }
        let changed = changes(&self.bus).await?;
        let filter: HashMap<&str, Value<'_>> = HashMap::from([("UUIDs", Value::from(vec![proto::SERVICE])), ("Transport", Value::from("le"))]);
        self.call(&adapter, "org.bluez.Adapter1", "SetDiscoveryFilter", &(filter,)).await?;
        self.call(&adapter, "org.bluez.Adapter1", "StartDiscovery", &()).await?;
        let found = tokio::time::timeout(Duration::from_secs(60), async {
            loop {
                if let Some(d) = watches(&objects(&self.bus).await?).into_iter().next() {
                    return anyhow::Ok(d);
                }
                changed.next().await;
            }
        }).await;
        let _ = self.call(&adapter, "org.bluez.Adapter1", "StopDiscovery", &()).await;
        let device = found.map_err(|_| anyhow!("no watch found; open Rime on the watch and choose Pair"))??;

        let agent = ObjectPath::try_from(format!("{ROOT}/agent"))?;
        let bluez = ObjectPath::try_from("/org/bluez")?;
        let _ = self.call(&bluez, "org.bluez.AgentManager1", "UnregisterAgent", &(&agent,)).await;
        self.call(&bluez, "org.bluez.AgentManager1", "RegisterAgent", &(&agent, "DisplayYesNo")).await?;
        let paired = self.call(&device.path, "org.bluez.Device1", "Pair", &()).await;
        let _ = self.call(&bluez, "org.bluez.AgentManager1", "UnregisterAgent", &(&agent,)).await;
        if let Err(e) = paired {
            let _ = self.call(&adapter, "org.bluez.Adapter1", "RemoveDevice", &(&device.path,)).await;
            bail!(match e {
                zbus::Error::MethodError(_, Some(why), _) => format!("the watch was not paired: {why}"),
                e => format!("the watch was not paired: {e}"),
            });
        }
        self.call(&device.path, "org.freedesktop.DBus.Properties", "Set", &("org.bluez.Device1", "Trusted", Value::from(true))).await?;
        // No Connect: the pairing left it connected and the profile keeps it so. On a device that also has classic
        // Bluetooth, as a watch does, Connect would open a second, classic link beside this one.
        Ok(())
    }

    pub async fn forget(&self) -> Result<()> {
        // Let the goodbye leave first.
        tokio::time::sleep(Duration::from_millis(500)).await;
        let all = objects(&self.bus).await?;
        let (adapter, _) = adapter(&all).ok_or_else(|| anyhow!("this phone has no Bluetooth radio"))?;
        for d in watches(&all).into_iter().filter(|d| d.paired) {
            self.call(&adapter, "org.bluez.Adapter1", "RemoveDevice", &(&d.path,)).await?;
        }
        Ok(())
    }
}
