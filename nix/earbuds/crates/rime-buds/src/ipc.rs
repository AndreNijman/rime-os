//! The daemon's socket protocol: one JSON request line from the client, then JSON lines back.

use std::path::PathBuf;

use anyhow::{Context, Result, bail};
use rime_buds_proto::{AutoPowerOff, Mac, Preset, Priority, touch};
use serde::{Deserialize, Serialize};
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader, Lines};
use tokio::net::UnixStream;
use tokio::net::unix::{OwnedReadHalf, OwnedWriteHalf};

/// What a client asks for.
#[derive(Debug, Clone, Copy, Serialize, Deserialize)]
#[serde(tag = "cmd", rename_all = "kebab-case")]
pub enum Request {
    /// One state line, then the connection closes.
    Status,
    /// A state line now and one on every change, until the client goes away.
    Subscribe,
    /// Open the control channel and read everything. Answered with an [`Outcome`].
    Refresh,
    /// Answered with an [`Outcome`] once a read-back shows the change.
    Set { change: Change },
    /// An [`Outcome`], then [`MonitorLine`]s while the client stays connected.
    Monitor,
    /// Let the daemon open the control channel again. Answered with an [`Outcome`].
    Enable,
    /// Close the control channel and keep it closed until [`Request::Enable`]. Answered with an
    /// [`Outcome`].
    Disable,
    /// Connect the earbuds to this machine. Answered with an [`Outcome`].
    Connect,
    /// Disconnect them from this machine. Answered with an [`Outcome`].
    Disconnect,
    /// Close the control channel now instead of when idle, so another device can open it. The next request opens it
    /// again. Answered with an [`Outcome`].
    LetGo,
    /// Turn the earbuds off. Answered with an [`Outcome`] once they took the command.
    PowerOff,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "setting", content = "value", rename_all = "kebab-case")]
pub enum Change {
    Noise(NoiseTarget),
    AmbientLevel(u8),
    AutoAmbient(bool),
    FocusOnVoice(bool),
    SpeakToChat(bool),
    SpeakToChatSensitivity(Sensitivity),
    SpeakToChatTimeout(Timeout),
    Equaliser(PresetName),
    /// Gains in dB, -6 to 6, from 31 Hz to 16 kHz.
    EqualiserBands([i8; 10]),
    ConnectionMode(ConnectionMode),
    Dsee(bool),
    PauseWhenRemoved(bool),
    TouchLeft(TouchAction),
    TouchRight(TouchAction),
    AutoPowerOff(PowerOffAfter),
    Multipoint(bool),
    Sidetone(bool),
    OneBudNoise(bool),
    VoiceVolume(i8),
    PlayFrom(Address),
    ConnectDevice(Address),
    DisconnectDevice(Address),
}

/// A Bluetooth address, as text on the socket.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(try_from = "String", into = "String")]
pub struct Address(pub Mac);

impl std::str::FromStr for Address {
    type Err = rime_buds_proto::BadMac;

    fn from_str(s: &str) -> Result<Self, Self::Err> {
        s.parse().map(Self)
    }
}

impl TryFrom<String> for Address {
    type Error = rime_buds_proto::BadMac;

    fn try_from(s: String) -> Result<Self, Self::Error> {
        s.parse()
    }
}

impl From<Address> for String {
    fn from(a: Address) -> Self {
        a.0.to_string()
    }
}

/// Defines a setting's named values, each with its byte on the wire.
macro_rules! named_bytes {
    ($(#[$doc:meta])* $name:ident { $($(#[$vdoc:meta])* $variant:ident = $byte:expr),+ $(,)? }) => {
        $(#[$doc])*
        #[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, clap::ValueEnum)]
        #[serde(rename_all = "kebab-case")]
        pub enum $name { $($(#[$vdoc])* $variant),+ }

        impl $name {
            #[must_use]
            pub fn byte(self) -> u8 {
                match self { $(Self::$variant => $byte),+ }
            }

            /// `None` for a value rime-buds has no name for.
            #[must_use]
            pub fn from_byte(b: u8) -> Option<Self> {
                [$(Self::$variant),+].into_iter().find(|v| v.byte() == b)
            }
        }
    };
}

named_bytes!(Sensitivity {
    Auto = 0,
    High = 1,
    Low = 2,
});

named_bytes!(
    /// How long Speak-to-Chat goes on after the last word.
    Timeout {
        Short = 0,
        Standard = 1,
        Long = 2,
        Never = 3,
    }
);

named_bytes!(PresetName {
    Off = 0x00,
    Game = 0x20,
    Heavy = 0x30,
    Clear = 0x31,
    Hard = 0x32,
    Soft = 0x33,
    Custom = 0xA0,
    #[serde(rename = "user-1")]
    #[value(name = "user-1")]
    User1 = 0xA1,
    #[serde(rename = "user-2")]
    #[value(name = "user-2")]
    User2 = 0xA2,
});

impl From<PresetName> for Preset {
    fn from(p: PresetName) -> Self {
        Self::from_byte(p.byte())
    }
}

named_bytes!(TouchAction {
    /// Play, pause and skip.
    Playback = touch::PLAYBACK,
    /// Switch between Noise Canceling and Ambient Sound.
    Noise = touch::AMBIENT_SOUND,
    None = touch::NONE,
});

named_bytes!(PowerOffAfter {
    WhenRemoved = AutoPowerOff::WHEN_REMOVED,
    #[serde(rename = "5-min")]
    #[value(name = "5-min")]
    Min5 = 0x00,
    #[serde(rename = "15-min")]
    #[value(name = "15-min")]
    Min15 = 0x04,
    #[serde(rename = "30-min")]
    #[value(name = "30-min")]
    Min30 = 0x01,
    #[serde(rename = "1-hour")]
    #[value(name = "1-hour")]
    Hour1 = 0x02,
    #[serde(rename = "3-hours")]
    #[value(name = "3-hours")]
    Hours3 = 0x03,
    Never = AutoPowerOff::NEVER,
});

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, clap::ValueEnum)]
#[serde(rename_all = "kebab-case")]
pub enum ConnectionMode {
    /// Priority on sound quality, which LDAC needs.
    Quality,
    /// Priority on a stable connection.
    Stable,
    LowLatency,
}

impl From<ConnectionMode> for Priority {
    fn from(m: ConnectionMode) -> Self {
        match m {
            ConnectionMode::Quality => Self::SoundQuality,
            ConnectionMode::Stable => Self::StableConnection,
            ConnectionMode::LowLatency => Self::LowLatency,
        }
    }
}

impl From<Priority> for ConnectionMode {
    fn from(p: Priority) -> Self {
        match p {
            Priority::SoundQuality => Self::Quality,
            Priority::StableConnection => Self::Stable,
            Priority::LowLatency => Self::LowLatency,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, clap::ValueEnum)]
#[serde(rename_all = "lowercase")]
pub enum NoiseTarget {
    Nc,
    Ambient,
    Off,
    /// Off, Noise Canceling, Ambient Sound, Off.
    Cycle,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Outcome {
    pub ok: bool,
    #[serde(default)]
    pub error: Option<String>,
}

impl Outcome {
    pub fn from_result(result: Result<()>) -> Self {
        match result {
            Ok(()) => Self {
                ok: true,
                error: None,
            },
            Err(e) => Self {
                ok: false,
                error: Some(format!("{e:#}")),
            },
        }
    }
}

/// One frame on the control channel, or a note about the channel itself.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct MonitorLine {
    /// Unix time in milliseconds.
    pub t_ms: u64,
    /// `in`, `out` or `note`.
    pub dir: String,
    pub kind: Option<u8>,
    pub seq: Option<u8>,
    pub hex: Option<String>,
    pub text: Option<String>,
}

/// `$XDG_RUNTIME_DIR/rime-buds.sock`.
///
/// # Errors
/// When `XDG_RUNTIME_DIR` is unset.
pub fn socket_path() -> Result<PathBuf> {
    let dir = std::env::var_os("XDG_RUNTIME_DIR").context("XDG_RUNTIME_DIR is not set")?;
    Ok(PathBuf::from(dir).join("rime-buds.sock"))
}

/// A client connection to the daemon.
pub struct Client {
    lines: Lines<BufReader<OwnedReadHalf>>,
    // Kept so the daemon does not see the client hang up.
    _write: OwnedWriteHalf,
}

impl Client {
    /// Connects and sends `request`.
    ///
    /// # Errors
    /// When the daemon is not running.
    pub async fn send(request: Request) -> Result<Self> {
        let path = socket_path()?;
        let stream = UnixStream::connect(&path).await.with_context(|| {
            format!(
                "the rime-buds daemon is not running (no socket at {}); start it with `systemctl --user start rime-buds`",
                path.display()
            )
        })?;
        let (read, mut write) = stream.into_split();
        let mut line = serde_json::to_vec(&request)?;
        line.push(b'\n');
        write.write_all(&line).await?;
        Ok(Self {
            lines: BufReader::new(read).lines(),
            _write: write,
        })
    }

    /// The next line from the daemon, `None` once it closes the connection.
    pub async fn line(&mut self) -> Result<Option<String>> {
        Ok(self.lines.next_line().await?)
    }

    /// Reads an [`Outcome`] and turns a failure into an error.
    pub async fn outcome(&mut self) -> Result<()> {
        let line = self
            .line()
            .await?
            .context("the daemon closed the connection")?;
        let outcome: Outcome = serde_json::from_str(&line)?;
        if !outcome.ok {
            bail!(outcome.error.unwrap_or_else(|| "failed".into()));
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn requests_have_a_stable_wire_form() {
        let set = Request::Set {
            change: Change::Noise(NoiseTarget::Cycle),
        };
        assert_eq!(
            serde_json::to_string(&set).unwrap(),
            r#"{"cmd":"set","change":{"setting":"noise","value":"cycle"}}"#
        );
        let level: Request =
            serde_json::from_str(r#"{"cmd":"set","change":{"setting":"ambient-level","value":7}}"#)
                .unwrap();
        assert!(matches!(
            level,
            Request::Set {
                change: Change::AmbientLevel(7)
            }
        ));
        for (change, json) in [
            (
                Change::Equaliser(PresetName::User1),
                r#"{"setting":"equaliser","value":"user-1"}"#,
            ),
            (
                Change::AutoPowerOff(PowerOffAfter::Min15),
                r#"{"setting":"auto-power-off","value":"15-min"}"#,
            ),
            (
                Change::PlayFrom("00:11:22:33:44:5f".parse().unwrap()),
                r#"{"setting":"play-from","value":"00:11:22:33:44:5F"}"#,
            ),
        ] {
            assert_eq!(serde_json::to_string(&change).unwrap(), json);
            assert_eq!(serde_json::from_str::<Change>(json).unwrap(), change);
        }
        assert!(serde_json::from_str::<Change>(r#"{"setting":"play-from","value":"x"}"#).is_err());
    }
}
