//! `rime-buds`: control Sony WF-1000XM6 and WF-1000XM5 earbuds. See the README for the commands and the
//! state format.

mod change;
mod client;
mod daemon;
mod ipc;
mod link;
mod state;

use std::process::ExitCode;
use std::time::Duration;

use clap::{Parser, Subcommand, ValueEnum};

use crate::ipc::{
    Address, Change, ConnectionMode, NoiseTarget, PowerOffAfter, PresetName, Request, Sensitivity,
    Timeout, TouchAction,
};

#[derive(Parser)]
#[command(version, about = "Control Sony WF-1000XM6 and WF-1000XM5 earbuds")]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Run the daemon that owns the control channel (normally a systemd user service).
    Daemon {
        /// Follow only this device instead of any paired Sony earbuds.
        #[arg(long, value_name = "ADDRESS")]
        device: Option<bluer::Address>,
        /// Close the control channel after this many seconds without requests.
        #[arg(long, value_name = "SECONDS", default_value_t = 20)]
        idle_secs: u64,
    },
    /// Print the current state once.
    Status {
        /// Print the state as JSON.
        #[arg(long)]
        json: bool,
    },
    /// Print the state as JSON now and on every change.
    Watch,
    /// Open the control channel and read every setting and battery level.
    Refresh,
    /// Change a setting and wait until the earbuds show it.
    Set {
        #[command(subcommand)]
        setting: Setting,
    },
    /// Hold the control channel and print every frame, with the gesture log on.
    Monitor,
    /// Close the control channel and keep it closed until `rime-buds enable`, so other devices and apps
    /// can use it. Lasts across restarts.
    Disable,
    /// Let rime-buds open the control channel again after `rime-buds disable`.
    Enable,
    /// Connect the earbuds to this machine.
    Connect,
    /// Disconnect the earbuds from this machine.
    Disconnect,
    /// Close the control channel now, so another device can use the controls. The next command opens it again.
    LetGo,
    /// Turn the earbuds off.
    PowerOff,
}

#[derive(Subcommand)]
enum Setting {
    /// Noise control mode.
    Noise {
        #[arg(value_enum)]
        mode: NoiseTarget,
    },
    /// Ambient Sound level, 1 to 20 on the WF-1000XM6.
    AmbientLevel { level: u8 },
    /// Auto Ambient Sound (WF-1000XM6).
    AutoAmbient {
        #[arg(value_enum)]
        state: Switch,
    },
    /// Focus on Voice.
    FocusOnVoice {
        #[arg(value_enum)]
        state: Switch,
    },
    /// Speak-to-Chat.
    SpeakToChat {
        #[arg(value_enum)]
        state: Switch,
    },
    /// How easily Speak-to-Chat starts.
    SpeakToChatSensitivity {
        #[arg(value_enum)]
        value: Sensitivity,
    },
    /// How long Speak-to-Chat goes on after the last word.
    SpeakToChatTimeout {
        #[arg(value_enum)]
        value: Timeout,
    },
    /// Equaliser preset.
    Equaliser {
        #[arg(value_enum)]
        preset: PresetName,
    },
    /// Equaliser gains in dB, -6 to 6, for 31, 63, 125, 250, 500 Hz, 1, 2, 4, 8 and 16 kHz. They go to the preset
    /// that is on if it can be edited, else to user-1.
    EqualiserBands {
        #[arg(num_args = 10, allow_negative_numbers = true, required = true)]
        gains: Vec<i8>,
    },
    /// What the connection favours. `quality` is needed for LDAC. The earbuds may reconnect.
    ConnectionMode {
        #[arg(value_enum)]
        mode: ConnectionMode,
    },
    /// DSEE, which fills in what compression removed.
    Dsee {
        #[arg(value_enum)]
        state: Switch,
    },
    /// Pause when an earbud comes out.
    PauseWhenRemoved {
        #[arg(value_enum)]
        state: Switch,
    },
    /// What taps on the left earbud do. If neither side has playback, the voice assistant goes off.
    TouchLeft {
        #[arg(value_enum)]
        action: TouchAction,
    },
    /// What taps on the right earbud do.
    TouchRight {
        #[arg(value_enum)]
        action: TouchAction,
    },
    /// When the earbuds turn themselves off.
    AutoPowerOff {
        #[arg(value_enum)]
        after: PowerOffAfter,
    },
    /// Two devices connected at once. The earbuds may reconnect.
    Multipoint {
        #[arg(value_enum)]
        state: Switch,
    },
    /// Hear your own voice in calls.
    Sidetone {
        #[arg(value_enum)]
        state: Switch,
    },
    /// Noise control with one earbud in.
    OneBudNoise {
        #[arg(value_enum)]
        state: Switch,
    },
    /// Voice guidance volume, -2 to 2.
    VoiceVolume {
        #[arg(allow_negative_numbers = true)]
        volume: i8,
    },
    /// Play sound from this connected device.
    PlayFrom { address: Address },
    /// Connect the earbuds to a device they are paired with.
    ConnectDevice { address: Address },
    /// Disconnect the earbuds from a device.
    DisconnectDevice { address: Address },
}

#[derive(Clone, Copy, ValueEnum)]
enum Switch {
    On,
    Off,
}

impl From<Switch> for bool {
    fn from(s: Switch) -> Self {
        matches!(s, Switch::On)
    }
}

impl From<Setting> for Change {
    fn from(s: Setting) -> Self {
        match s {
            Setting::Noise { mode } => Self::Noise(mode),
            Setting::AmbientLevel { level } => Self::AmbientLevel(level),
            Setting::AutoAmbient { state } => Self::AutoAmbient(state.into()),
            Setting::FocusOnVoice { state } => Self::FocusOnVoice(state.into()),
            Setting::SpeakToChat { state } => Self::SpeakToChat(state.into()),
            Setting::SpeakToChatSensitivity { value } => Self::SpeakToChatSensitivity(value),
            Setting::SpeakToChatTimeout { value } => Self::SpeakToChatTimeout(value),
            Setting::Equaliser { preset } => Self::Equaliser(preset),
            Setting::EqualiserBands { gains } => {
                Self::EqualiserBands(gains.try_into().expect("clap takes ten values"))
            }
            Setting::ConnectionMode { mode } => Self::ConnectionMode(mode),
            Setting::Dsee { state } => Self::Dsee(state.into()),
            Setting::PauseWhenRemoved { state } => Self::PauseWhenRemoved(state.into()),
            Setting::TouchLeft { action } => Self::TouchLeft(action),
            Setting::TouchRight { action } => Self::TouchRight(action),
            Setting::AutoPowerOff { after } => Self::AutoPowerOff(after),
            Setting::Multipoint { state } => Self::Multipoint(state.into()),
            Setting::Sidetone { state } => Self::Sidetone(state.into()),
            Setting::OneBudNoise { state } => Self::OneBudNoise(state.into()),
            Setting::VoiceVolume { volume } => Self::VoiceVolume(volume),
            Setting::PlayFrom { address } => Self::PlayFrom(address),
            Setting::ConnectDevice { address } => Self::ConnectDevice(address),
            Setting::DisconnectDevice { address } => Self::DisconnectDevice(address),
        }
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> ExitCode {
    let result = match Cli::parse().command {
        Command::Daemon { device, idle_secs } => {
            daemon::run(daemon::Options {
                device,
                idle: Duration::from_secs(idle_secs),
            })
            .await
        }
        Command::Status { json } => client::status(json).await,
        Command::Watch => client::watch().await,
        Command::Refresh => client::refresh().await,
        Command::Set { setting } => client::set(setting.into()).await,
        Command::Monitor => client::monitor().await,
        Command::Disable => client::enable(false).await,
        Command::Enable => client::enable(true).await,
        Command::Connect => client::plain(Request::Connect).await,
        Command::Disconnect => client::plain(Request::Disconnect).await,
        Command::LetGo => client::plain(Request::LetGo).await,
        Command::PowerOff => client::plain(Request::PowerOff).await,
    };
    match result {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("rime-buds: {e:#}");
            ExitCode::FAILURE
        }
    }
}
