//! One open control channel: RFCOMM through a BlueZ client profile, a reader task that ACKs and
//! decodes everything the buds send, and requests sent one at a time.

use std::fmt;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;

use bluer::rfcomm::stream::{OwnedReadHalf, OwnedWriteHalf};
use bluer::rfcomm::{Profile, ProfileHandle, ReqError, Role};
use bluer::{Address, ErrorKind, Session, Uuid};
use futures::StreamExt;
use rime_buds_proto::{
    Decoder, GeneralInfo, InboundSeq, Kind, Reply, Request, Support, Transport, Wearing,
    ack_matches, encode,
};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::sync::{Mutex, mpsc};
use tokio::task::JoinHandle;
use tokio::time::{Instant, sleep, timeout, timeout_at};

use crate::change::{accepts, applied, general_name, may_ask, read_for, write_for};
use crate::daemon::Shared;
use crate::ipc::Change;
use crate::state::{Caps, change_applied, change_record, not_applied_reason};

/// The Sony control service the buds offer over SDP.
pub const MDR_UUID: Uuid = Uuid::from_u128(0x956c_7b26_d49a_4ba8_b03f_b17d_393c_b6e2);
const OPEN_TIMEOUT: Duration = Duration::from_secs(10);
/// How long to wait for an ACK before sending the same frame again. This is Sound Connect's value.
const ACK_TIMEOUT: Duration = Duration::from_millis(750);
/// Sends of the same frame after the first one, before the channel counts as broken.
const MAX_RESENDS: u32 = 10;
/// The buds ACK a request they do not support and send nothing else.
const REPLY_TIMEOUT: Duration = Duration::from_millis(1500);
/// A read-back right after a write can still show the old value.
const CONFIRM_ATTEMPTS: u32 = 3;
const CONFIRM_DELAY: Duration = Duration::from_millis(400);
/// Read-backs while the buds connect or drop another device, which takes them seconds.
const DEVICE_CONFIRM_ATTEMPTS: u32 = 25;
/// How long the buds get to ask a question about a write before it is read back.
const ALERT_WAIT: Duration = Duration::from_millis(300);
/// Questions answered for one change, so a pair that keeps asking cannot hold the channel.
const MAX_ALERTS: u32 = 4;

#[derive(Debug)]
pub enum LinkError {
    /// Another client holds the control channel.
    Busy(String),
    /// The channel cannot be used any more and must be closed.
    Broken(String),
    /// The request failed; the channel still works.
    Failed(String),
}

impl fmt::Display for LinkError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Busy(m) | Self::Broken(m) | Self::Failed(m) => f.write_str(m),
        }
    }
}

impl std::error::Error for LinkError {}

enum Inbound {
    Ack(u8),
    Reply(Reply),
}

pub struct Conn {
    write: Arc<Mutex<OwnedWriteHalf>>,
    inbox: mpsc::UnboundedReceiver<Inbound>,
    /// The buds' questions ([`Reply::Alert`]).
    alerts: mpsc::UnboundedReceiver<u8>,
    seq: u8,
    alive: Arc<AtomicBool>,
    reader: JoinHandle<()>,
    pub support: Support,
    /// The general settings by name, once read.
    general: Option<Vec<GeneralInfo>>,
    /// A [`Request`] of the change being made was acknowledged.
    pub written: bool,
    /// Whether the buds answer the wear status request. Off when they do not support it.
    wearing: bool,
    /// When the last full read finished.
    pub synced: Option<Instant>,
    // Unregisters the profile when the channel closes.
    _profile: ProfileHandle,
}

impl Drop for Conn {
    fn drop(&mut self) {
        self.reader.abort();
    }
}

impl Conn {
    /// Opens the channel and runs the handshake.
    pub async fn open(
        session: &Session,
        address: Address,
        shared: Arc<Shared>,
    ) -> Result<Self, LinkError> {
        let broken = |what: &str, e: bluer::Error| LinkError::Broken(format!("{what}: {e}"));
        let device = session
            .default_adapter()
            .await
            .and_then(|adapter| adapter.device(address))
            .map_err(|e| broken("no Bluetooth adapter", e))?;
        // Auto-connect stays off: the channel opens only when a client asks for it.
        let mut profile = session
            .register_profile(Profile {
                uuid: MDR_UUID,
                role: Some(Role::Client),
                auto_connect: Some(false),
                ..Profile::default()
            })
            .await
            .map_err(|e| match e.kind {
                ErrorKind::AlreadyExists => LinkError::Busy(
                    "another program on this computer has registered the Sony control profile"
                        .into(),
                ),
                _ => broken("could not register the Sony control profile", e),
            })?;
        let stream = timeout(OPEN_TIMEOUT, async {
            let connect = device.connect_profile(&MDR_UUID);
            tokio::pin!(connect);
            let mut connecting = true;
            loop {
                tokio::select! {
                    result = &mut connect, if connecting => {
                        result.map_err(|e| connect_error(&e))?;
                        connecting = false;
                    }
                    request = profile.next() => {
                        let request = request.ok_or_else(|| {
                            LinkError::Broken("BlueZ dropped the Sony control profile".into())
                        })?;
                        if request.device() != address {
                            request.reject(ReqError::Rejected);
                            continue;
                        }
                        return request
                            .accept()
                            .map_err(|e| broken("could not accept the control channel", e));
                    }
                }
            }
        })
        .await
        .map_err(|_| LinkError::Broken("timed out opening the control channel".into()))??;

        let (read, write) = stream.into_split();
        let write = Arc::new(Mutex::new(write));
        let (inbox_tx, inbox) = mpsc::unbounded_channel();
        let (alerts_tx, alerts) = mpsc::unbounded_channel();
        let alive = Arc::new(AtomicBool::new(true));
        let reader = tokio::spawn(read_loop(
            read,
            write.clone(),
            inbox_tx,
            alerts_tx,
            shared.clone(),
            alive.clone(),
        ));
        let mut conn = Self {
            write,
            inbox,
            alerts,
            seq: 0,
            alive,
            reader,
            support: Support::from_functions(&[]),
            general: None,
            written: false,
            wearing: false,
            synced: None,
            _profile: profile,
        };
        conn.handshake(&shared).await?;
        Ok(conn)
    }

    pub fn alive(&self) -> bool {
        self.alive.load(Ordering::Acquire)
    }

    async fn handshake(&mut self, shared: &Shared) -> Result<(), LinkError> {
        let silent = |e| match e {
            LinkError::Broken(_) => LinkError::Busy(
                "the earbuds did not answer; another device may be using the control channel"
                    .into(),
            ),
            other => other,
        };
        let Some(Reply::ProtocolInfo(info)) = self
            .request(shared, Request::ProtocolInfo)
            .await
            .map_err(silent)?
        else {
            return Err(LinkError::Broken(
                "the earbuds did not report their protocol version".into(),
            ));
        };
        let version = format!(
            "protocol version {:#010x}, table 1 {}, table 2 {}",
            info.version,
            if info.table1 { "yes" } else { "no" },
            if info.table2 { "yes" } else { "no" },
        );
        eprintln!("the earbuds report {version}");
        shared.note(format!("the earbuds report {version}"));
        if !info.table1 {
            return Err(LinkError::Broken(format!(
                "the earbuds do not speak the control protocol rime-buds uses ({version})"
            )));
        }
        // Wear status is a table 2 request.
        self.wearing = info.table2;
        self.request(shared, Request::Model).await?;
        self.request(shared, Request::Firmware).await?;
        let Some(Reply::SupportFunctions(functions)) =
            self.request(shared, Request::SupportFunctions).await?
        else {
            return Err(LinkError::Broken(
                "the earbuds did not list their functions".into(),
            ));
        };
        self.support = Support::from_functions(&functions);
        if info.table2
            && let Some(Reply::SupportFunctions2(functions)) =
                self.request(shared, Request::SupportFunctions2).await?
        {
            self.support = self.support.with_table2(&functions);
        }
        self.wearing &= self.support.wearing;
        self.request(shared, Request::NcAsmCapability(self.support.ncasm))
            .await?;
        Ok(())
    }

    async fn send(&self, bytes: &[u8]) -> Result<(), LinkError> {
        self.write
            .lock()
            .await
            .write_all(bytes)
            .await
            .map_err(|e| LinkError::Broken(format!("could not write to the earbuds: {e}")))
    }

    /// Reads which earbuds are worn; the reader task stores the reply. When the buds only ACK the
    /// request, they do not support it and it is not asked again on this channel.
    pub async fn read_wearing(&mut self, shared: &Shared) -> Result<Option<Wearing>, LinkError> {
        if !self.wearing {
            return Ok(None);
        }
        let reply = self.request(shared, Request::WearingStatus).await?;
        if let Some(Reply::Wearing(wearing)) = reply {
            return Ok(wearing);
        }
        self.wearing = false;
        shared.note("the earbuds do not report which earbuds are worn".into());
        Ok(None)
    }

    /// Reads every setting and battery level; the reader task stores the replies.
    pub async fn sync(&mut self, shared: &Shared) -> Result<(), LinkError> {
        let s = self.support;
        let mut requests = vec![
            Request::Battery(s.buds_battery),
            Request::Battery(s.case_battery),
            Request::NcAsm(s.ncasm),
        ];
        if s.speak_to_chat {
            requests.push(Request::SpeakToChat);
        }
        for (has, request) in [
            (s.codec, Request::Codec),
            (s.speak_to_chat, Request::SpeakToChatDetail),
            (s.equaliser, Request::EqualiserPresets),
            (s.equaliser, Request::Equaliser),
            (s.connection_mode, Request::ConnectionMode),
            (s.dsee, Request::Dsee),
            (s.pause_when_removed, Request::PauseWhenRemoved),
            (s.touch, Request::AssignablePresets),
            (s.auto_power_off, Request::AutoPowerOff),
            (s.voice_volume, Request::VoiceVolume),
            (s.paired_devices, Request::PairedDevices),
        ] {
            if has {
                requests.push(request);
            }
        }
        let general = self.general(shared).await?;
        requests.extend(general.iter().map(|g| Request::General(g.slot)));
        for request in requests {
            self.request(shared, request).await?;
        }
        self.read_wearing(shared).await?;
        self.synced = Some(Instant::now());
        Ok(())
    }

    /// Writes `change` and reads it back until the buds show it.
    pub async fn set(
        &mut self,
        shared: &Shared,
        change: Change,
        caps: &Caps,
    ) -> Result<(), LinkError> {
        if !matches!(
            change,
            Change::Noise(_)
                | Change::AmbientLevel(_)
                | Change::AutoAmbient(_)
                | Change::FocusOnVoice(_)
        ) {
            return self.set_other(shared, change).await;
        }
        let kind = self.support.ncasm;
        let Some(Reply::NcAsm(current)) = self.request(shared, Request::NcAsm(kind)).await? else {
            return Err(LinkError::Failed(
                "the earbuds did not report their noise control settings".into(),
            ));
        };
        let wanted = change_record(current, change, caps).map_err(LinkError::Failed)?;
        if wanted == current {
            return Ok(());
        }
        self.request(shared, Request::SetNcAsm(wanted)).await?;
        let confirmed = self
            .confirm(
                shared,
                Request::NcAsm(kind),
                |r| matches!(r, Reply::NcAsm(read) if change_applied(*read, wanted, change)),
            )
            .await;
        if let Err(LinkError::Failed(_)) = &confirmed {
            // The buds send no wear notify, so ask now.
            let worn = self.read_wearing(shared).await?;
            if let Some(why) = not_applied_reason(worn, kind) {
                return Err(LinkError::Failed(why.into()));
            }
        }
        confirmed
    }

    /// The buds' general settings by name, read once per channel.
    async fn general(&mut self, shared: &Shared) -> Result<Vec<GeneralInfo>, LinkError> {
        if let Some(known) = &self.general {
            return Ok(known.clone());
        }
        let mut found = Vec::new();
        for slot in self.support.general_slots() {
            if let Some(Reply::GeneralCapability(info)) = self
                .request(shared, Request::GeneralCapability(slot))
                .await?
            {
                found.push(info);
            }
        }
        self.general = Some(found.clone());
        Ok(found)
    }

    /// The record `change` is part of, as the buds hold it now.
    async fn read_record(
        &mut self,
        shared: &Shared,
        change: Change,
    ) -> Result<(Request, Reply), LinkError> {
        let general = if general_name(change).is_some() {
            self.general(shared).await?
        } else {
            Vec::new()
        };
        let read = read_for(change, self.support, &general).map_err(LinkError::Failed)?;
        let reply = self
            .request(shared, read)
            .await?
            .ok_or_else(|| LinkError::Failed("the earbuds did not report this setting".into()))?;
        Ok((read, reply))
    }

    /// Whether the buds hold `change` already.
    pub async fn holds(&mut self, shared: &Shared, change: Change) -> Result<bool, LinkError> {
        Ok(applied(change, &self.read_record(shared, change).await?.1))
    }

    /// [`Self::set`] for every setting that is not in the noise control record.
    async fn set_other(&mut self, shared: &Shared, change: Change) -> Result<(), LinkError> {
        self.written = false;
        let (read, current) = self.read_record(shared, change).await?;
        let write = write_for(change, &current).map_err(LinkError::Failed)?;
        if applied(change, &current) {
            return Ok(());
        }
        if !may_ask(change) {
            self.request(shared, write).await?;
            let attempts = match change {
                Change::PlayFrom(_) | Change::ConnectDevice(_) | Change::DisconnectDevice(_) => {
                    DEVICE_CONFIRM_ATTEMPTS
                }
                _ => CONFIRM_ATTEMPTS,
            };
            return self
                .confirm_within(shared, attempts, read, |r| applied(change, r))
                .await;
        }
        while self.alerts.try_recv().is_ok() {}
        self.request(shared, Request::Alerts(true)).await?;
        let result = self.write_and_answer(shared, change, write, read).await;
        if !matches!(result, Err(LinkError::Broken(_))) {
            self.request(shared, Request::Alerts(false)).await?;
        }
        result
    }

    /// Writes a change the buds may question, answers what they ask, then reads it back.
    async fn write_and_answer(
        &mut self,
        shared: &Shared,
        change: Change,
        write: Request,
        read: Request,
    ) -> Result<(), LinkError> {
        self.request(shared, write).await?;
        self.written = true;
        for _ in 0..MAX_ALERTS {
            let Ok(Some(message)) = timeout(ALERT_WAIT, self.alerts.recv()).await else {
                break;
            };
            let yes = accepts(change, message);
            self.request(shared, Request::AnswerAlert { message, yes })
                .await?;
            if !yes {
                return Err(LinkError::Failed(format!(
                    "the earbuds asked a question that only Sony's app can answer (0x{message:02x})"
                )));
            }
        }
        self.confirm(shared, read, |r| applied(change, r)).await
    }

    async fn confirm(
        &mut self,
        shared: &Shared,
        read: Request,
        applied: impl Fn(&Reply) -> bool,
    ) -> Result<(), LinkError> {
        self.confirm_within(shared, CONFIRM_ATTEMPTS, read, applied)
            .await
    }

    async fn confirm_within(
        &mut self,
        shared: &Shared,
        attempts: u32,
        read: Request,
        applied: impl Fn(&Reply) -> bool,
    ) -> Result<(), LinkError> {
        for attempt in 0..attempts {
            if attempt > 0 {
                sleep(CONFIRM_DELAY).await;
            }
            if self
                .request(shared, read)
                .await?
                .as_ref()
                .is_some_and(&applied)
            {
                return Ok(());
            }
        }
        Err(LinkError::Failed(
            "the earbuds accepted the change but did not apply it".into(),
        ))
    }

    /// Sends `request`, waits for its ACK and, if it has one, its reply. `None` means the buds
    /// only acknowledged it.
    pub async fn request(
        &mut self,
        shared: &Shared,
        request: Request,
    ) -> Result<Option<Reply>, LinkError> {
        // Replies that came after an earlier request gave up.
        while self.inbox.try_recv().is_ok() {}
        let payload = request.payload();
        let kind = request.kind();
        shared.frame("out", kind, self.seq, &payload, || format!("{request:?}"));
        // A resend repeats these bytes, with the same sequence number.
        let bytes = encode(kind, self.seq, &payload);
        self.send(&bytes).await?;

        let mut deadline = Instant::now() + ACK_TIMEOUT;
        let mut resends = 0;
        let mut acked = false;
        let mut reply = None;
        loop {
            if acked && (reply.is_some() || !request.expects_reply()) {
                return Ok(reply);
            }
            match timeout_at(deadline, self.inbox.recv()).await {
                Err(_) if acked => return Ok(None),
                Err(_) => {
                    if resends == MAX_RESENDS {
                        return Err(LinkError::Broken(
                            "the earbuds did not acknowledge a request".into(),
                        ));
                    }
                    resends += 1;
                    shared.note(format!("no ACK, sending the frame again ({resends})"));
                    self.send(&bytes).await?;
                    deadline = Instant::now() + ACK_TIMEOUT;
                }
                Ok(None) => return Err(LinkError::Broken("the control channel closed".into())),
                Ok(Some(Inbound::Ack(seq))) if !acked => {
                    if ack_matches(self.seq, seq) {
                        // The next request carries the sequence number of this ACK.
                        self.seq = seq;
                        acked = true;
                        deadline = Instant::now() + REPLY_TIMEOUT;
                    } else {
                        shared.note(format!("ignored a stale ACK with sequence number {seq}"));
                    }
                }
                Ok(Some(Inbound::Ack(_))) => {}
                Ok(Some(Inbound::Reply(r))) => {
                    if request.answered_by(&r) {
                        reply = Some(r);
                    }
                }
            }
        }
    }
}

fn connect_error(e: &bluer::Error) -> LinkError {
    let message = e.message.to_lowercase();
    if matches!(e.kind, ErrorKind::InProgress | ErrorKind::AlreadyConnected)
        || message.contains("busy")
        || message.contains("refused")
    {
        LinkError::Busy(format!(
            "the control channel is in use by another device or app ({e})"
        ))
    } else {
        LinkError::Broken(format!("could not open the control channel: {e}"))
    }
}

/// Why the reader stopped.
enum Ended {
    /// The channel failed.
    Lost(String),
    /// The earbuds closed the channel or moved it to another transport. Not an error.
    ByBuds(String),
}

/// What the buds' notice on `LEA_NTFY_PARAM` means for the channel, if it ends it.
fn control_notice(reply: &Reply) -> Option<String> {
    match reply {
        Reply::ControlClosing => Some("the earbuds closed the control channel".into()),
        Reply::ControlSwitch {
            transport: Transport::Spp,
            ..
        } => Some(
            "the earbuds moved the control channel; rime-buds opens it again when needed".into(),
        ),
        Reply::ControlSwitch {
            transport: Transport::BleGatt,
            ..
        } => Some(
            "the earbuds switched control to LE Audio, which rime-buds does not support".into(),
        ),
        _ => None,
    }
}

/// ACKs the data frames at once, as the buds expect, drops repeats and hands replies to the
/// waiting request.
async fn read_loop(
    mut read: OwnedReadHalf,
    write: Arc<Mutex<OwnedWriteHalf>>,
    inbox: mpsc::UnboundedSender<Inbound>,
    alerts: mpsc::UnboundedSender<u8>,
    shared: Arc<Shared>,
    alive: Arc<AtomicBool>,
) {
    let mut decoder = Decoder::new();
    let mut inbound = InboundSeq::default();
    let mut buf = [0u8; 2048];
    let ended = 'read: loop {
        let n = match read.read(&mut buf).await {
            Ok(0) => break Ended::ByBuds("the earbuds closed the control channel".to_owned()),
            Ok(n) => n,
            Err(e) => break Ended::Lost(format!("reading from the earbuds failed: {e}")),
        };
        decoder.push(&buf[..n]);
        while let Some(frame) = decoder.next_frame() {
            let frame = match frame {
                Ok(frame) => frame,
                Err(e) => {
                    shared.note(format!("dropped a frame: {e}"));
                    continue;
                }
            };
            if frame.kind == Kind::Ack {
                let _ = inbox.send(Inbound::Ack(frame.seq));
                continue;
            }
            let acked = frame.kind.needs_ack();
            if acked && let Err(e) = write.lock().await.write_all(&frame.ack()).await {
                break 'read Ended::Lost(format!("could not acknowledge a frame: {e}"));
            }
            shared.frame(
                "in",
                frame.kind,
                frame.seq,
                &frame.payload,
                || match frame.kind {
                    Kind::Table1 => format!("{:?}", Reply::parse(&frame.payload)),
                    Kind::Table2 => format!("{:?}", Reply::parse_table2(&frame.payload)),
                    _ => String::new(),
                },
            );
            if !acked {
                continue;
            }
            // The buds send the same frame again when they miss our ACK. It was ACKed above.
            let exempt = frame.kind == Kind::Table1 && Reply::is_protocol_info(&frame.payload);
            if inbound.is_repeat(frame.seq, exempt) {
                shared.note(format!(
                    "dropped a repeated frame with sequence number {}",
                    frame.seq
                ));
                continue;
            }
            let (reply, notification) = match frame.kind {
                Kind::Table1 => (
                    Reply::parse(&frame.payload),
                    Reply::is_notification(&frame.payload),
                ),
                Kind::Table2 => (
                    Reply::parse_table2(&frame.payload),
                    Reply::is_notification_table2(&frame.payload),
                ),
                _ => continue,
            };
            shared.apply(&reply);
            // The buds send no wear notify. A noise control change can follow a bud being removed
            // or inserted, so the daemon reads the wear status again.
            if notification && matches!(reply, Reply::NcAsm(_)) {
                shared.wearing_stale.notify_one();
            }
            if let Reply::Alert { message } = reply {
                let _ = alerts.send(message);
            }
            if let Some(why) = control_notice(&reply) {
                break 'read Ended::ByBuds(why);
            }
            if !notification {
                let _ = inbox.send(Inbound::Reply(reply));
            }
        }
    };
    alive.store(false, Ordering::Release);
    match ended {
        Ended::Lost(reason) => shared.link_lost(&reason, false),
        Ended::ByBuds(reason) => shared.link_lost(&reason, true),
    }
    // Close our side too, so the buds see the channel end.
    let _ = write.lock().await.shutdown().await;
}
