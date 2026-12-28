//! The state the daemon publishes, and how replies from the buds change it.

use rime_buds_proto::{
    Battery, EQ_FLAT, Equaliser, GeneralInfo, Level, NcAsm, NcAsmType, NoiseMode, PairedDevice,
    Reply, Support, Wearing,
};
use serde::{Deserialize, Serialize};

use crate::change::{MULTIPOINT, ONE_BUD_NOISE, SIDETONE};
use crate::ipc::{
    Change, ConnectionMode, NoiseTarget, PowerOffAfter, PresetName, Sensitivity, Timeout,
    TouchAction,
};

pub const SCHEMA_VERSION: u32 = 1;

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct State {
    pub v: u32,
    pub daemon: bool,
    /// Set by `rime-buds disable`: the daemon keeps the control channel closed.
    #[serde(default)]
    pub disabled: bool,
    pub device: Option<Device>,
    pub link: Link,
    pub link_error: Option<String>,
    /// Why the channel is closed when the earbuds closed it or asked for another transport. It is
    /// not an error.
    #[serde(default)]
    pub link_note: Option<String>,
    pub battery: Batteries,
    /// Which earbuds are in the ears, or `None` when unknown.
    #[serde(default)]
    pub wearing: Option<Worn>,
    /// The devices the earbuds are paired with, this one included.
    #[serde(default)]
    pub devices: Vec<Peer>,
    #[serde(flatten)]
    pub settings: Settings,
    /// The last NC/ASM record, needed to build a SET.
    #[serde(skip)]
    pub record: Option<NcAsm>,
    /// The NC/ASM record type this model uses, known once the support list is read.
    #[serde(skip)]
    pub ncasm: Option<NcAsmType>,
    /// The names of the general settings, which their values do not repeat.
    #[serde(skip)]
    pub general: Vec<GeneralInfo>,
}

impl State {
    /// What the daemon publishes before it knows anything.
    #[must_use]
    pub fn empty() -> Self {
        Self {
            v: SCHEMA_VERSION,
            daemon: true,
            disabled: false,
            device: None,
            link: Link::Closed,
            link_error: None,
            link_note: None,
            battery: Batteries::default(),
            wearing: None,
            devices: Vec::new(),
            settings: Settings::default(),
            record: None,
            ncasm: None,
            general: Vec::new(),
        }
    }

    /// What `rime-buds watch` prints while the daemon is unreachable.
    #[must_use]
    pub fn offline() -> Self {
        Self {
            daemon: false,
            ..Self::empty()
        }
    }

    /// Takes in a reply or notification. `now` is Unix time in seconds.
    pub fn apply(&mut self, reply: &Reply, now: u64) {
        let s = &mut self.settings;
        match reply {
            Reply::Model(model) => s.model = Some(model.clone()),
            Reply::Firmware(firmware) => s.firmware = Some(firmware.clone()),
            Reply::SupportFunctions(functions) => {
                let support = Support::from_functions(functions);
                self.ncasm = Some(support.ncasm);
                s.caps.auto_ambient = support.ncasm == NcAsmType::DualNoiseAdaptation;
                s.caps.speak_to_chat = support.speak_to_chat;
                if !support.speak_to_chat {
                    s.speak_to_chat = None;
                }
            }
            Reply::Battery(Battery::Buds { left, right }) => {
                self.battery.left = Charge::from_level(*left);
                self.battery.right = Charge::from_level(*right);
                self.battery.read_at = Some(now);
            }
            Reply::Battery(Battery::Case(level)) => {
                self.battery.case = Charge::from_level(*level);
                self.battery.read_at = Some(now);
            }
            Reply::Codec(codec) => s.codec = Some(codec.name().to_owned()),
            Reply::AmbientRange { kind, min, max } if self.ncasm == Some(*kind) => {
                s.caps.ambient_level = Some([*min, *max]);
            }
            // The XM6 answers for the XM5's record type too, with zeros.
            Reply::NcAsm(record) if self.ncasm == Some(record.kind) => {
                self.record = Some(*record);
                s.noise = Some(Noise::from(record));
            }
            Reply::SpeakToChat(on) => s.speak_to_chat = Some(*on),
            Reply::Wearing(wearing) => self.wearing = wearing.map(Worn::from),
            Reply::EqualiserPresets(presets) => {
                s.caps.equaliser_presets = presets
                    .iter()
                    .filter_map(|p| PresetName::from_byte(p.byte()))
                    .collect();
            }
            Reply::Equaliser(eq) => s.equaliser = Some(eq.into()),
            Reply::ConnectionMode(mode) => s.connection_mode = Some((*mode).into()),
            Reply::Dsee(on) => s.dsee = Some(*on),
            Reply::PauseWhenRemoved(on) => s.pause_when_removed = Some(*on),
            Reply::SpeakToChatDetail(d) => {
                s.speak_to_chat_sensitivity = Sensitivity::from_byte(d.sensitivity);
                s.speak_to_chat_timeout = Timeout::from_byte(d.timeout);
            }
            Reply::AssignablePresets { left, right } => {
                s.touch = Some(Touch {
                    left: TouchAction::from_byte(*left),
                    right: TouchAction::from_byte(*right),
                });
            }
            Reply::AutoPowerOff(a) => s.auto_power_off = PowerOffAfter::from_byte(a.current),
            Reply::VoiceVolume(v) => s.voice_volume = Some(*v),
            Reply::PairedDevices(devices) => {
                self.devices = devices.iter().map(Peer::from).collect();
            }
            Reply::GeneralCapability(info) => {
                self.general.retain(|g| g.slot != info.slot);
                self.general.push(info.clone());
            }
            Reply::General { slot, on } => {
                let name = self.general.iter().find(|g| g.slot == *slot);
                match name.map(|g| g.name.as_str()) {
                    Some(MULTIPOINT) => s.multipoint = Some(*on),
                    Some(SIDETONE) => s.sidetone = Some(*on),
                    Some(ONE_BUD_NOISE) => s.one_bud_noise = Some(*on),
                    _ => {}
                }
            }
            _ => {}
        }
    }

    /// Forgets what only holds while the buds are connected.
    pub fn forget_connection(&mut self) {
        self.battery = Batteries::default();
        self.wearing = None;
        self.devices.clear();
        self.record = None;
        self.link = Link::Closed;
        self.link_error = None;
        self.link_note = None;
    }
}

/// Whether each earbud is in an ear.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct Worn {
    pub left: bool,
    pub right: bool,
}

impl From<Wearing> for Worn {
    fn from(w: Wearing) -> Self {
        Self {
            left: w.left,
            right: w.right,
        }
    }
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Device {
    pub address: String,
    pub name: Option<String>,
    pub connected: bool,
    pub bluez_battery: Option<u8>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Link {
    Closed,
    Opening,
    Open,
    Busy,
    Failed,
}

#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct Batteries {
    pub read_at: Option<u64>,
    pub left: Option<Charge>,
    pub right: Option<Charge>,
    pub case: Option<Charge>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct Charge {
    pub level: u8,
    pub charging: bool,
}

impl Charge {
    /// The buds report 0% for a level they do not know, such as an earbud in its case.
    fn from_level(level: Level) -> Option<Self> {
        (level.percent > 0).then_some(Self {
            level: level.percent,
            charging: level.charging,
        })
    }
}

/// What the daemon caches per device, so a restart does not lose it.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Settings {
    pub synced_at: Option<u64>,
    pub model: Option<String>,
    pub firmware: Option<String>,
    pub noise: Option<Noise>,
    pub speak_to_chat: Option<bool>,
    pub speak_to_chat_sensitivity: Option<Sensitivity>,
    pub speak_to_chat_timeout: Option<Timeout>,
    pub equaliser: Option<EqualiserState>,
    pub connection_mode: Option<ConnectionMode>,
    pub dsee: Option<bool>,
    pub pause_when_removed: Option<bool>,
    pub touch: Option<Touch>,
    pub auto_power_off: Option<PowerOffAfter>,
    pub multipoint: Option<bool>,
    pub sidetone: Option<bool>,
    pub one_bud_noise: Option<bool>,
    pub voice_volume: Option<i8>,
    pub codec: Option<String>,
    pub caps: Caps,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct EqualiserState {
    /// `None` for a preset rime-buds has no name for.
    pub preset: Option<PresetName>,
    /// Gains in dB, from 31 Hz to 16 kHz.
    pub bands: [i8; 10],
}

impl From<&Equaliser> for EqualiserState {
    fn from(eq: &Equaliser) -> Self {
        Self {
            preset: PresetName::from_byte(eq.preset.byte()),
            bands: eq
                .bands
                .map(|b| b.cast_signed().saturating_sub_unsigned(EQ_FLAT)),
        }
    }
}

/// What a tap on each earbud does; `None` for an action only Sony's app can set.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct Touch {
    pub left: Option<TouchAction>,
    pub right: Option<TouchAction>,
}

/// A device in the earbuds' pairing list.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Peer {
    pub address: String,
    pub name: String,
    pub connected: bool,
    pub playing: bool,
    /// `phone`, `computer` or `other`, from its class of device.
    pub kind: String,
}

impl From<&PairedDevice> for Peer {
    fn from(d: &PairedDevice) -> Self {
        Self {
            address: d.address.to_string(),
            name: d.name.clone(),
            connected: d.connected,
            playing: d.playing,
            kind: match (d.class >> 8) & 0x1F {
                1 => "computer",
                2 => "phone",
                _ => "other",
            }
            .into(),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub struct Noise {
    pub mode: Mode,
    pub ambient_level: u8,
    pub focus_on_voice: bool,
    pub auto_ambient: Option<bool>,
}

impl From<&NcAsm> for Noise {
    fn from(r: &NcAsm) -> Self {
        Self {
            mode: r.mode.into(),
            ambient_level: r.ambient_level,
            focus_on_voice: r.focus_on_voice,
            auto_ambient: r.auto_ambient.map(|(on, _)| on),
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum Mode {
    Nc,
    Ambient,
    Off,
}

impl From<NoiseMode> for Mode {
    fn from(m: NoiseMode) -> Self {
        match m {
            NoiseMode::NoiseCanceling => Self::Nc,
            NoiseMode::Ambient => Self::Ambient,
            NoiseMode::Off => Self::Off,
        }
    }
}

impl Mode {
    #[must_use]
    pub fn label(self) -> &'static str {
        match self {
            Self::Nc => "Noise Canceling",
            Self::Ambient => "Ambient Sound",
            Self::Off => "Off",
        }
    }
}

#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Caps {
    pub ambient_level: Option<[u8; 2]>,
    pub auto_ambient: bool,
    pub speak_to_chat: bool,
    pub equaliser_presets: Vec<PresetName>,
}

/// The NC/ASM record that makes `change`, built from the buds' current one.
///
/// # Errors
/// When the model lacks the setting or the value is out of range.
pub fn change_record(current: NcAsm, change: Change, caps: &Caps) -> Result<NcAsm, String> {
    let mut next = current;
    match change {
        Change::Noise(target) => {
            next.mode = match target {
                NoiseTarget::Nc => NoiseMode::NoiseCanceling,
                NoiseTarget::Ambient => NoiseMode::Ambient,
                NoiseTarget::Off => NoiseMode::Off,
                NoiseTarget::Cycle => match current.mode {
                    NoiseMode::Off => NoiseMode::NoiseCanceling,
                    NoiseMode::NoiseCanceling => NoiseMode::Ambient,
                    NoiseMode::Ambient => NoiseMode::Off,
                },
            };
        }
        Change::AmbientLevel(level) => {
            let [min, max] = caps.ambient_level.unwrap_or([1, 20]);
            if !(min..=max).contains(&level) {
                return Err(format!("the ambient level must be between {min} and {max}"));
            }
            next.ambient_level = level;
        }
        Change::AutoAmbient(on) => {
            let Some((_, sensitivity)) = current.auto_ambient else {
                return Err("these earbuds have no Auto Ambient Sound".into());
            };
            next.auto_ambient = Some((on, sensitivity));
        }
        Change::FocusOnVoice(on) => next.focus_on_voice = on,
        _ => return Err("this is not a noise setting".into()),
    }
    Ok(next)
}

/// Whether `read` shows the part of `wanted` that `change` is about. The buds may adjust the other
/// fields themselves.
#[must_use]
pub fn change_applied(read: NcAsm, wanted: NcAsm, change: Change) -> bool {
    match change {
        Change::Noise(_) => read.mode == wanted.mode,
        Change::AmbientLevel(_) => read.ambient_level == wanted.ambient_level,
        Change::AutoAmbient(_) => {
            read.auto_ambient.map(|(on, _)| on) == wanted.auto_ambient.map(|(on, _)| on)
        }
        Change::FocusOnVoice(_) => read.focus_on_voice == wanted.focus_on_voice,
        _ => false,
    }
}

/// Why the buds did not apply a change, from the wear status read after the write. `None` means
/// no specific reason is known and the generic message applies. One worn earbud is no reason: on
/// firmware 2.0.5 the WF-1000XM6 switches itself to Ambient Sound then, but still applies Noise
/// Canceling when asked.
#[must_use]
pub fn not_applied_reason(worn: Option<Wearing>, kind: NcAsmType) -> Option<&'static str> {
    match worn {
        Some(w) if !w.left && !w.right => {
            Some("the earbuds did not apply the change because no earbud is worn")
        }
        // Seen on firmware 2.0.5: the write is acknowledged and dropped while no earbud is worn.
        None if kind == NcAsmType::DualNoiseAdaptation => Some(
            "the earbuds did not apply the change; the WF-1000XM6 ignores noise control changes while no earbud is worn",
        ),
        Some(_) | None => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn xm6() -> State {
        let mut s = State::empty();
        s.apply(&Reply::SupportFunctions(vec![0x6D, 0xFC]), 0);
        s
    }

    fn record(mode: NoiseMode) -> NcAsm {
        NcAsm {
            kind: NcAsmType::DualNoiseAdaptation,
            mode,
            focus_on_voice: false,
            ambient_level: 20,
            auto_ambient: Some((true, 0)),
        }
    }

    #[test]
    fn ignores_the_other_models_record() {
        let mut s = xm6();
        let mut zeros = record(NoiseMode::Off);
        zeros.kind = NcAsmType::Dual;
        s.apply(&Reply::NcAsm(zeros), 0);
        assert_eq!(s.settings.noise, None);
        s.apply(&Reply::NcAsm(record(NoiseMode::Ambient)), 0);
        assert_eq!(s.settings.noise.unwrap().mode, Mode::Ambient);
        assert_eq!(s.settings.noise.unwrap().auto_ambient, Some(true));
    }

    #[test]
    fn a_docked_earbud_has_no_level() {
        let mut s = xm6();
        let level = |percent| Level {
            percent,
            charging: false,
        };
        s.apply(
            &Reply::Battery(Battery::Buds {
                left: level(0),
                right: level(70),
            }),
            9,
        );
        assert_eq!(s.battery.left, None);
        assert_eq!(s.battery.right.unwrap().level, 70);
        assert_eq!(s.battery.read_at, Some(9));
    }

    #[test]
    fn serializes_every_documented_key() {
        let json = serde_json::to_value(State::empty()).unwrap();
        let keys: Vec<_> = json.as_object().unwrap().keys().cloned().collect();
        for key in [
            "v",
            "daemon",
            "disabled",
            "device",
            "link",
            "link_error",
            "link_note",
            "wearing",
            "synced_at",
            "model",
            "firmware",
            "battery",
            "noise",
            "speak_to_chat",
            "codec",
            "caps",
            "devices",
            "speak_to_chat_sensitivity",
            "speak_to_chat_timeout",
            "equaliser",
            "connection_mode",
            "dsee",
            "pause_when_removed",
            "touch",
            "auto_power_off",
            "multipoint",
            "sidetone",
            "one_bud_noise",
            "voice_volume",
        ] {
            assert!(keys.contains(&key.to_owned()), "missing {key}");
        }
        assert_eq!(keys.len(), 29);
    }

    #[test]
    fn a_wear_status_is_kept_until_the_buds_disconnect() {
        let mut s = xm6();
        s.apply(
            &Reply::Wearing(Some(Wearing {
                left: false,
                right: true,
            })),
            0,
        );
        assert_eq!(
            s.wearing,
            Some(Worn {
                left: false,
                right: true
            })
        );
        s.apply(&Reply::Wearing(None), 0);
        assert_eq!(s.wearing, None);
        s.wearing = Some(Worn {
            left: true,
            right: true,
        });
        s.link_note = Some("note".into());
        s.forget_connection();
        assert_eq!((s.wearing, s.link_note), (None, None));
    }

    #[test]
    fn cycle_goes_off_nc_ambient_off() {
        let caps = Caps::default();
        let mut r = record(NoiseMode::Off);
        for want in [
            NoiseMode::NoiseCanceling,
            NoiseMode::Ambient,
            NoiseMode::Off,
        ] {
            r = change_record(r, Change::Noise(NoiseTarget::Cycle), &caps).unwrap();
            assert_eq!(r.mode, want);
        }
    }

    #[test]
    fn checks_the_level_range_and_auto_ambient_support() {
        let caps = Caps {
            ambient_level: Some([1, 20]),
            ..Caps::default()
        };
        let r = record(NoiseMode::Ambient);
        assert!(change_record(r, Change::AmbientLevel(0), &caps).is_err());
        assert_eq!(
            change_record(r, Change::AmbientLevel(7), &caps)
                .unwrap()
                .ambient_level,
            7
        );
        let mut xm5 = r;
        xm5.kind = NcAsmType::Dual;
        xm5.auto_ambient = None;
        assert!(change_record(xm5, Change::AutoAmbient(true), &caps).is_err());
    }

    #[test]
    fn explains_a_change_the_buds_did_not_apply_by_who_is_worn() {
        let dna = NcAsmType::DualNoiseAdaptation;
        let worn = |left, right| Some(Wearing { left, right });
        let none = not_applied_reason(worn(false, false), dna).unwrap();
        assert!(none.contains("no earbud is worn"));
        for some in [worn(true, false), worn(false, true), worn(true, true)] {
            assert_eq!(not_applied_reason(some, dna), None);
        }
        // Unknown wear status: only the XM6 hint remains.
        assert!(not_applied_reason(None, dna).is_some());
        assert_eq!(not_applied_reason(None, NcAsmType::Dual), None);
    }

    #[test]
    fn a_change_counts_as_applied_by_its_own_field() {
        let wanted = record(NoiseMode::NoiseCanceling);
        let mut read = wanted;
        read.focus_on_voice = true;
        let change = Change::Noise(NoiseTarget::Nc);
        assert!(change_applied(read, wanted, change));
        read.mode = NoiseMode::Ambient;
        assert!(!change_applied(read, wanted, change));
    }
}
