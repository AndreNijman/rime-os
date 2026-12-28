//! The value types of the settings beyond noise control: sound, touch, power, calls and paired devices.

use std::fmt;
use std::str::FromStr;

/// Bands of the WF-1000XM6's equaliser: 31, 63, 125, 250, 500 Hz, 1, 2, 4, 8 and 16 kHz.
pub const EQ_BANDS: usize = 10;
/// A band is sent as its gain plus this. The range is -6 to +6.
pub const EQ_FLAT: u8 = 6;

/// The equaliser preset ids, as the buds list them in their capability reply.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Preset {
    Off,
    Game,
    Heavy,
    Clear,
    Hard,
    Soft,
    Custom,
    User1,
    User2,
    Other(u8),
}

impl Preset {
    #[must_use]
    pub fn from_byte(b: u8) -> Self {
        match b {
            0x00 => Self::Off,
            0x20 => Self::Game,
            0x30 => Self::Heavy,
            0x31 => Self::Clear,
            0x32 => Self::Hard,
            0x33 => Self::Soft,
            0xA0 => Self::Custom,
            0xA1 => Self::User1,
            0xA2 => Self::User2,
            other => Self::Other(other),
        }
    }

    #[must_use]
    pub fn byte(self) -> u8 {
        match self {
            Self::Off => 0x00,
            Self::Game => 0x20,
            Self::Heavy => 0x30,
            Self::Clear => 0x31,
            Self::Hard => 0x32,
            Self::Soft => 0x33,
            Self::Custom => 0xA0,
            Self::User1 => 0xA1,
            Self::User2 => 0xA2,
            Self::Other(b) => b,
        }
    }

    /// Whether the bands of this preset can be changed.
    #[must_use]
    pub fn is_editable(self) -> bool {
        matches!(self, Self::Custom | Self::User1 | Self::User2)
    }
}

/// The equaliser record: the preset and its raw bands ([`EQ_FLAT`] is 0 dB).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Equaliser {
    pub preset: Preset,
    pub bands: [u8; EQ_BANDS],
}

/// What the buds favour on Bluetooth Classic (`PriorMode`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Priority {
    SoundQuality,
    StableConnection,
    LowLatency,
}

impl Priority {
    pub(crate) fn from_byte(b: u8) -> Option<Self> {
        match b {
            0 => Some(Self::SoundQuality),
            1 => Some(Self::StableConnection),
            2 => Some(Self::LowLatency),
            _ => None,
        }
    }

    pub(crate) fn byte(self) -> u8 {
        match self {
            Self::SoundQuality => 0,
            Self::StableConnection => 1,
            Self::LowLatency => 2,
        }
    }
}

/// How easily Speak-to-Chat starts, and how long after speech it ends. Raw wire values.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct SpeakToChatDetail {
    /// 0 automatic, 1 high, 2 low.
    pub sensitivity: u8,
    /// 0 short, 1 standard, 2 long, 3 never.
    pub timeout: u8,
}

/// Automatic power off: the choice in force and the last timed one, which a SET must repeat.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct AutoPowerOff {
    pub current: u8,
    pub last: u8,
}

impl AutoPowerOff {
    pub const WHEN_REMOVED: u8 = 0x10;
    pub const NEVER: u8 = 0x11;
}

/// The yes/no settings that the buds describe by name (`GENERAL_SETTING1` to `4`, 0xD1 to 0xD4).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GeneralInfo {
    pub slot: u8,
    pub name: String,
}

/// A Bluetooth address, sent as 17 ASCII characters.
#[derive(Clone, Copy, PartialEq, Eq)]
pub struct Mac(pub [u8; 6]);

impl fmt::Display for Mac {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        for (i, byte) in self.0.iter().enumerate() {
            write!(f, "{}{byte:02X}", if i == 0 { "" } else { ":" })?;
        }
        Ok(())
    }
}

impl fmt::Debug for Mac {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        fmt::Display::fmt(self, f)
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct BadMac;

impl fmt::Display for BadMac {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("not a Bluetooth address such as 00:11:22:33:44:55")
    }
}

impl std::error::Error for BadMac {}

impl FromStr for Mac {
    type Err = BadMac;

    fn from_str(s: &str) -> Result<Self, BadMac> {
        let mut out = [0; 6];
        let mut parts = s.split(':');
        for byte in &mut out {
            let part = parts.next().ok_or(BadMac)?;
            if part.len() != 2 || !part.bytes().all(|b| b.is_ascii_hexdigit()) {
                return Err(BadMac);
            }
            *byte = u8::from_str_radix(part, 16).map_err(|_| BadMac)?;
        }
        if parts.next().is_some() {
            return Err(BadMac);
        }
        Ok(Self(out))
    }
}

/// A device in the buds' own pairing list.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PairedDevice {
    pub address: Mac,
    pub name: String,
    pub connected: bool,
    /// The device whose sound the buds play.
    pub playing: bool,
    /// The Bluetooth class of device, 24 bits.
    pub class: u32,
}

impl PairedDevice {
    /// `count`, then per device: address, connection id (0 is not connected), class of device and a
    /// length-prefixed name; last the connection id that has the playback right.
    pub(crate) fn parse_list(p: &[u8]) -> Option<Vec<Self>> {
        let (&count, mut rest) = p.split_first()?;
        let mut found = Vec::with_capacity(usize::from(count));
        for _ in 0..count {
            let (address, tail) = rest.split_at_checked(17)?;
            let address = std::str::from_utf8(address).ok()?.parse().ok()?;
            let [id, c0, c1, c2, len, tail @ ..] = tail else {
                return None;
            };
            let (name, tail) = tail.split_at_checked(usize::from(*len))?;
            found.push((
                *id,
                Self {
                    address,
                    name: String::from_utf8_lossy(name).into_owned(),
                    connected: *id != 0,
                    playing: false,
                    class: u32::from_be_bytes([0, *c0, *c1, *c2]),
                },
            ));
            rest = tail;
        }
        let playing = *rest.first()?;
        Some(
            found
                .into_iter()
                .map(|(id, d)| Self {
                    playing: id != 0 && id == playing,
                    ..d
                })
                .collect(),
        )
    }
}

/// What to do with a device in the buds' pairing list.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DeviceAction {
    Connect,
    Disconnect,
}

/// The touch-sensor presets the WF-1000XM6 offers for one earbud.
pub mod touch {
    pub const PLAYBACK: u8 = 0x20;
    pub const AMBIENT_SOUND: u8 = 0x35;
    pub const NONE: u8 = 0xFF;
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Reply, Request, Support};

    /// Hex as the recordings print it. The WF-1000XM6 replies here are from units on firmware 2.0.5
    /// (austin-karren/xmbuds) and 3.x (remon-nomer66/perch issue 31).
    fn hex(s: &str) -> Vec<u8> {
        s.split_whitespace()
            .map(|b| u8::from_str_radix(b, 16).unwrap())
            .collect()
    }

    #[test]
    fn decodes_the_ten_band_equaliser() {
        let presets = hex("51 04 0A 0D 09 00 00 30 00 31 00 32 00 33 00 20 00 A0 00 A1 00 A2 00");
        let Reply::EqualiserPresets(presets) = Reply::parse(&presets) else {
            panic!()
        };
        assert_eq!(presets.len(), 9);
        assert_eq!((presets[5], presets[8]), (Preset::Game, Preset::User2));
        let eq = Equaliser {
            preset: Preset::User2,
            bands: [8, 8, 7, 6, 6, 6, 6, 6, 6, 6],
        };
        let reply = Reply::parse(&hex("57 04 A2 0A 08 08 07 06 06 06 06 06 06 06"));
        assert_eq!(reply, Reply::Equaliser(eq));
        assert_eq!(
            Request::SetBands(eq).payload(),
            hex("58 04 A2 0A 08 08 07 06 06 06 06 06 06 06")
        );
        // As Sony's app selects "Off" on the WF-1000XM6.
        assert_eq!(
            Request::SetPreset(Preset::Off).payload(),
            hex("58 04 00 00")
        );
        // The WF-1000XM5's record, a count that does not match, and a list that ends early.
        for bad in [
            "57 00 A0 06 0A 0A 0A 0A 0A 0A",
            "57 04 A2 0A 08 08",
            "51 04 0A 0D 09 00 00 30",
        ] {
            assert_eq!(Reply::parse(&hex(bad)), Reply::Unknown, "{bad}");
        }
    }

    #[test]
    fn decodes_the_sound_and_touch_records() {
        for (bytes, want) in [
            (
                "E7 05 01",
                Reply::ConnectionMode(Priority::StableConnection),
            ),
            ("E7 01 00", Reply::Dsee(false)),
            ("E7 01 01", Reply::Dsee(true)),
            ("F7 01 00", Reply::PauseWhenRemoved(true)),
            (
                "FB 0C 00 01",
                Reply::SpeakToChatDetail(SpeakToChatDetail {
                    sensitivity: 0,
                    timeout: 1,
                }),
            ),
            (
                "F7 03 02 35 20",
                Reply::AssignablePresets {
                    left: touch::AMBIENT_SOUND,
                    right: touch::PLAYBACK,
                },
            ),
            ("99 00 71 01", Reply::Alert { message: 0x71 }),
            ("E7 05 09", Reply::Unknown),
        ] {
            assert_eq!(Reply::parse(&hex(bytes)), want, "{bytes}");
        }
        assert!(Reply::is_notification(&hex("99 00 71 01")));
    }

    #[test]
    fn finds_a_general_setting_by_its_name() {
        let reply = hex(
            "D1 D2 00 01 12 4D 55 4C 54 49 50 4F 49 4E 54 5F 53 45 54 54 49 4E 47 29 4D 55 4C 54 49 50 4F 49 4E 54 \
             5F 53 45 54 54 49 4E 47 5F 53 55 4D 4D 41 52 59 5F 4C 44 41 43 5F 41 56 41 49 4C 41 42 4C 45",
        );
        assert_eq!(
            Reply::parse(&reply),
            Reply::GeneralCapability(GeneralInfo {
                slot: 0xD2,
                name: "MULTIPOINT_SETTING".into(),
            })
        );
        let reply = Reply::parse(&hex("D7 D2 00 00"));
        assert_eq!(
            reply,
            Reply::General {
                slot: 0xD2,
                on: true
            }
        );
        assert!(Request::General(0xD2).answered_by(&reply));
        assert!(!Request::General(0xD1).answered_by(&reply));
    }

    #[test]
    fn decodes_the_pairing_list() {
        let mut p = vec![0x37, 0x02, 2];
        // Two entries laid out as recorded; the recording has its addresses and names blanked.
        p.extend(b"AA:BB:CC:DD:EE:01\x02\x6C\x01\x04\x04work");
        p.extend(b"AA:BB:CC:DD:EE:02\x00\x5A\x02\x0C\x00");
        p.push(2);
        let Reply::PairedDevices(list) = Reply::parse_table2(&p) else {
            panic!()
        };
        assert_eq!((list[0].name.as_str(), list[0].class), ("work", 0x6C_0104));
        assert!(list[0].connected && list[0].playing);
        assert!(!list[1].connected && !list[1].playing);
        for cut in 3..p.len() {
            assert_eq!(Reply::parse_table2(&p[..cut]), Reply::Unknown);
        }
        // Nothing plays: a device that is not connected has the same id, 0.
        *p.last_mut().unwrap() = 0;
        let Reply::PairedDevices(list) = Reply::parse_table2(&p) else {
            panic!()
        };
        assert!(list.iter().all(|d| !d.playing));
    }

    #[test]
    fn reads_an_address_only_in_full() {
        let mac: Mac = "00:1a:FF:33:44:55".parse().unwrap();
        assert_eq!(mac.to_string(), "00:1A:FF:33:44:55");
        for bad in [
            "",
            "00:11:22:33:44",
            "00:11:22:33:44:55:66",
            "00:11:22:33:44:+5",
            "0:11:22:33:44:55",
        ] {
            assert!(bad.parse::<Mac>().is_err(), "{bad}");
        }
        assert_eq!(
            Request::PlayFrom(mac).payload(),
            [&[0x3C, 0x01], mac.to_string().as_bytes()].concat()
        );
    }

    #[test]
    fn reads_the_xm6s_whole_support_list() {
        let table1 = hex(
            "07 00 31 10 FF 12 FF 13 FF 14 FF 15 FF 16 FF 17 FF 23 FF 25 38 11 FF 27 FF 29 FF 2A FF 92 FF 57 13 56 FF \
             6D 0B 71 02 90 FF A1 14 C1 FF C2 FF E2 1D F1 3A FC 0D F6 35 F9 43 D1 3D D4 3B 94 FF 40 30 42 3C 44 FF FF \
             2F 2B 36 19 FF F3 28 E6 0E E7 1C D2 22 EB 10 B7 17 FD 2D B6 1F B0 44 B2 45 B8 21 34 41 F4 25",
        );
        let table2 = hex(
            "07 00 11 42 3F 53 FF 54 FF F1 FF 60 FF 61 FF F2 FF 63 FF F6 34 F5 27 22 37 F9 33 34 FF FD FF F8 32 33 05 \
             31 FF",
        );
        let (Reply::SupportFunctions(one), Reply::SupportFunctions2(two)) =
            (Reply::parse(&table1), Reply::parse_table2(&table2))
        else {
            panic!()
        };
        let s = Support::from_functions(&one).with_table2(&two);
        assert!(s.equaliser && s.connection_mode && s.dsee && s.touch && s.auto_power_off);
        assert!(s.power_off && s.paired_devices && s.source_switch && s.voice_volume);
        assert_eq!(s.general_slots().collect::<Vec<_>>(), [0xD1, 0xD2, 0xD4]);
    }
}
