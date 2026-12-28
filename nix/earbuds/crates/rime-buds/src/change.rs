//! How each setting outside noise control is read, written and checked.
//!
//! A write replaces a whole record, so every change starts from the record the buds hold now.

use rime_buds_proto::{
    AutoPowerOff, DeviceAction, EQ_FLAT, Equaliser, GeneralInfo, Preset, Reply, Request,
    SpeakToChatDetail, Support,
};

use crate::ipc::Change;

/// Names of the general settings, as the buds report them.
pub const SIDETONE: &str = "SIDETONE_SETTING";
pub const MULTIPOINT: &str = "MULTIPOINT_SETTING";
pub const ONE_BUD_NOISE: &str = "TWS_ONE_SIDE_USE_NCASM_SETTING";

/// The largest band gain, in dB either way.
pub const MAX_GAIN: i8 = 6;

/// The general setting `change` is about.
#[must_use]
pub fn general_name(change: Change) -> Option<&'static str> {
    match change {
        Change::Sidetone(_) => Some(SIDETONE),
        Change::Multipoint(_) => Some(MULTIPOINT),
        Change::OneBudNoise(_) => Some(ONE_BUD_NOISE),
        _ => None,
    }
}

/// The request that reads the record `change` is part of.
///
/// # Errors
/// When these earbuds do not have the setting.
pub fn read_for(
    change: Change,
    support: Support,
    general: &[GeneralInfo],
) -> Result<Request, String> {
    let (has, request) = match change {
        Change::Equaliser(_) | Change::EqualiserBands(_) => (support.equaliser, Request::Equaliser),
        Change::ConnectionMode(_) => (support.connection_mode, Request::ConnectionMode),
        Change::Dsee(_) => (support.dsee, Request::Dsee),
        Change::PauseWhenRemoved(_) => (support.pause_when_removed, Request::PauseWhenRemoved),
        Change::SpeakToChat(_) => (support.speak_to_chat, Request::SpeakToChat),
        Change::SpeakToChatSensitivity(_) | Change::SpeakToChatTimeout(_) => {
            (support.speak_to_chat, Request::SpeakToChatDetail)
        }
        Change::TouchLeft(_) | Change::TouchRight(_) => (support.touch, Request::AssignablePresets),
        Change::AutoPowerOff(_) => (support.auto_power_off, Request::AutoPowerOff),
        Change::VoiceVolume(_) => (support.voice_volume, Request::VoiceVolume),
        Change::PlayFrom(_) => (
            support.paired_devices && support.source_switch,
            Request::PairedDevices,
        ),
        Change::ConnectDevice(_) | Change::DisconnectDevice(_) => {
            (support.paired_devices, Request::PairedDevices)
        }
        Change::Sidetone(_) | Change::Multipoint(_) | Change::OneBudNoise(_) => {
            let name = general_name(change);
            let slot = general.iter().find(|g| Some(g.name.as_str()) == name);
            (slot.is_some(), Request::General(slot.map_or(0, |g| g.slot)))
        }
        Change::Noise(_)
        | Change::AmbientLevel(_)
        | Change::AutoAmbient(_)
        | Change::FocusOnVoice(_) => return Err("this is a noise setting".into()),
    };
    if has {
        Ok(request)
    } else {
        Err("these earbuds do not have this setting".into())
    }
}

/// The request that makes `change`, given the record the buds hold now.
///
/// # Errors
/// When the value cannot be set.
pub fn write_for(change: Change, current: &Reply) -> Result<Request, String> {
    Ok(match (change, current) {
        (Change::Equaliser(preset), _) => Request::SetPreset(preset.into()),
        (Change::EqualiserBands(gains), Reply::Equaliser(eq)) => {
            Request::SetBands(edited(*eq, gains)?)
        }
        (Change::ConnectionMode(mode), _) => Request::SetConnectionMode(mode.into()),
        (Change::Dsee(on), _) => Request::SetDsee(on),
        (Change::PauseWhenRemoved(on), _) => Request::SetPauseWhenRemoved(on),
        (Change::SpeakToChat(on), _) => Request::SetSpeakToChat(on),
        (Change::SpeakToChatSensitivity(s), Reply::SpeakToChatDetail(d)) => {
            Request::SetSpeakToChatDetail(SpeakToChatDetail {
                sensitivity: s.byte(),
                ..*d
            })
        }
        (Change::SpeakToChatTimeout(t), Reply::SpeakToChatDetail(d)) => {
            Request::SetSpeakToChatDetail(SpeakToChatDetail {
                timeout: t.byte(),
                ..*d
            })
        }
        (Change::TouchLeft(action), Reply::AssignablePresets { right, .. }) => {
            Request::SetAssignablePresets {
                left: action.byte(),
                right: *right,
            }
        }
        (Change::TouchRight(action), Reply::AssignablePresets { left, .. }) => {
            Request::SetAssignablePresets {
                left: *left,
                right: action.byte(),
            }
        }
        (Change::AutoPowerOff(when), Reply::AutoPowerOff(now)) => {
            let current = when.byte();
            let timed = !matches!(current, AutoPowerOff::WHEN_REMOVED | AutoPowerOff::NEVER);
            Request::SetAutoPowerOff(AutoPowerOff {
                current,
                last: if timed { current } else { now.last },
            })
        }
        (Change::VoiceVolume(v), _) => {
            if !(-2..=2).contains(&v) {
                return Err("the voice guidance volume must be between -2 and 2".into());
            }
            Request::SetVoiceVolume(v)
        }
        (
            Change::Sidetone(on) | Change::Multipoint(on) | Change::OneBudNoise(on),
            Reply::General { slot, .. },
        ) => Request::SetGeneral(*slot, on),
        (
            Change::PlayFrom(a) | Change::ConnectDevice(a) | Change::DisconnectDevice(a),
            Reply::PairedDevices(devices),
        ) => {
            let device = devices
                .iter()
                .find(|d| d.address == a.0)
                .ok_or("the earbuds are not paired with that device")?;
            match change {
                Change::PlayFrom(_) if !device.connected => {
                    return Err("that device is not connected to the earbuds".into());
                }
                Change::PlayFrom(_) => Request::PlayFrom(a.0),
                Change::ConnectDevice(_) => Request::ManageDevice(DeviceAction::Connect, a.0),
                _ => Request::ManageDevice(DeviceAction::Disconnect, a.0),
            }
        }
        _ => return Err("the earbuds did not report this setting".into()),
    })
}

/// The bands to send for `gains`: in the preset that is on if it can be edited, else in User setting 1, which is
/// where Sony's app puts them too.
fn edited(current: Equaliser, gains: [i8; 10]) -> Result<Equaliser, String> {
    if gains.iter().any(|g| !(-MAX_GAIN..=MAX_GAIN).contains(g)) {
        return Err(format!(
            "each band must be between -{MAX_GAIN} and {MAX_GAIN}"
        ));
    }
    Ok(Equaliser {
        preset: if current.preset.is_editable() {
            current.preset
        } else {
            Preset::User1
        },
        bands: gains.map(|g| EQ_FLAT.saturating_add_signed(g)),
    })
}

/// Whether `reply` shows that the buds made `change`.
#[must_use]
pub fn applied(change: Change, reply: &Reply) -> bool {
    match (change, reply) {
        (Change::Equaliser(preset), Reply::Equaliser(eq)) => eq.preset == preset.into(),
        (Change::EqualiserBands(gains), Reply::Equaliser(eq)) => {
            eq.preset.is_editable() && eq.bands == gains.map(|g| EQ_FLAT.saturating_add_signed(g))
        }
        (Change::ConnectionMode(mode), Reply::ConnectionMode(now)) => *now == mode.into(),
        (Change::Dsee(want), Reply::Dsee(on))
        | (Change::PauseWhenRemoved(want), Reply::PauseWhenRemoved(on))
        | (Change::SpeakToChat(want), Reply::SpeakToChat(on))
        | (
            Change::Sidetone(want) | Change::Multipoint(want) | Change::OneBudNoise(want),
            Reply::General { on, .. },
        ) => want == *on,
        (Change::SpeakToChatSensitivity(s), Reply::SpeakToChatDetail(d)) => {
            d.sensitivity == s.byte()
        }
        (Change::SpeakToChatTimeout(t), Reply::SpeakToChatDetail(d)) => d.timeout == t.byte(),
        (Change::TouchLeft(a), Reply::AssignablePresets { left, .. }) => *left == a.byte(),
        (Change::TouchRight(a), Reply::AssignablePresets { right, .. }) => *right == a.byte(),
        (Change::AutoPowerOff(when), Reply::AutoPowerOff(now)) => now.current == when.byte(),
        (Change::VoiceVolume(want), Reply::VoiceVolume(v)) => want == *v,
        (Change::PlayFrom(a), Reply::PairedDevices(l)) => {
            l.iter().any(|d| d.address == a.0 && d.playing)
        }
        (Change::ConnectDevice(a), Reply::PairedDevices(l)) => {
            l.iter().any(|d| d.address == a.0 && d.connected)
        }
        (Change::DisconnectDevice(a), Reply::PairedDevices(l)) => {
            !l.iter().any(|d| d.address == a.0 && d.connected)
        }
        _ => false,
    }
}

/// Whether the buds may drop every connection to make `change`, and come back with it made.
#[must_use]
pub fn may_reconnect(change: Change) -> bool {
    matches!(change, Change::ConnectionMode(_) | Change::Multipoint(_))
}

/// Whether the buds may ask a question before they make `change`.
#[must_use]
pub fn may_ask(change: Change) -> bool {
    may_reconnect(change) || matches!(change, Change::TouchLeft(_) | Change::TouchRight(_))
}

/// Whether to answer yes to the buds' question `message` (`AlertMessageType`). Only questions about what `change`
/// itself brings are: a reconnect, or LDAC with two devices, for the connection; for touch, that the voice assistant
/// goes off or a side loses its playback controls.
#[must_use]
pub fn accepts(change: Change, message: u8) -> bool {
    match change {
        Change::ConnectionMode(_) => {
            matches!(message, 0x00 | 0x1C | 0x2C | 0x53 | 0x70..=0x72 | 0x74..=0x77)
        }
        Change::Multipoint(_) => matches!(message, 0x06 | 0x07 | 0x70..=0x72),
        Change::TouchLeft(_) | Change::TouchRight(_) => {
            matches!(message, 0x01 | 0x09 | 0x0E..=0x11 | 0x5E..=0x61 | 0x65 | 0x66)
        }
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ipc::{Address, ConnectionMode, PowerOffAfter, PresetName, TouchAction};
    use rime_buds_proto::{PairedDevice, touch};

    /// What a WF-1000XM6 on firmware 2.0.5 lists, less the functions rime-buds does not use.
    fn xm6() -> Support {
        Support::from_functions(&[0x57, 0xE7, 0xE2, 0xF1, 0xFC, 0xF3, 0x25, 0x23, 0xD2])
            .with_table2(&[0x33, 0x31, 0x42])
    }

    fn eq(preset: Preset, bands: [u8; 10]) -> Reply {
        Reply::Equaliser(Equaliser { preset, bands })
    }

    #[test]
    fn a_setting_the_buds_lack_is_refused() {
        let none = Support::from_functions(&[]);
        for change in [
            Change::Equaliser(PresetName::Off),
            Change::ConnectionMode(ConnectionMode::Quality),
            Change::Dsee(true),
            Change::Multipoint(true),
            Change::TouchLeft(TouchAction::None),
        ] {
            assert!(read_for(change, none, &[]).is_err(), "{change:?}");
        }
        assert!(read_for(Change::Dsee(true), xm6(), &[]).is_ok());
        // The buds have a slot for it, but it holds another setting.
        let other = [GeneralInfo {
            slot: 0xD2,
            name: SIDETONE.into(),
        }];
        assert!(read_for(Change::Multipoint(true), xm6(), &other).is_err());
        assert_eq!(
            read_for(Change::Sidetone(true), xm6(), &other),
            Ok(Request::General(0xD2))
        );
    }

    #[test]
    fn bands_go_to_a_preset_that_can_be_edited() {
        let gains = [-6, 0, 6, 0, 0, 0, 0, 0, 0, 1];
        let sent = |current| match write_for(Change::EqualiserBands(gains), &current) {
            Ok(Request::SetBands(eq)) => eq,
            other => panic!("{other:?}"),
        };
        let from_fixed = sent(eq(Preset::Heavy, [9; 10]));
        assert_eq!(from_fixed.preset, Preset::User1);
        assert_eq!(from_fixed.bands, [0, 6, 12, 6, 6, 6, 6, 6, 6, 7]);
        assert_eq!(sent(eq(Preset::User2, [6; 10])).preset, Preset::User2);
        let mut loud = gains;
        loud[3] = 7;
        assert!(write_for(Change::EqualiserBands(loud), &eq(Preset::Off, [6; 10])).is_err());
    }

    #[test]
    fn a_touch_change_repeats_the_other_side() {
        let now = Reply::AssignablePresets {
            left: touch::AMBIENT_SOUND,
            right: touch::PLAYBACK,
        };
        let Ok(write) = write_for(Change::TouchLeft(TouchAction::None), &now) else {
            panic!()
        };
        assert_eq!(write.payload(), [0xF8, 0x03, 0x02, 0xFF, 0x20]);
    }

    #[test]
    fn auto_power_off_keeps_the_last_timed_choice() {
        let now = Reply::AutoPowerOff(AutoPowerOff {
            current: 0x04,
            last: 0x04,
        });
        let write = |when| {
            write_for(Change::AutoPowerOff(when), &now)
                .unwrap()
                .payload()
        };
        assert_eq!(write(PowerOffAfter::Never), [0x28, 0x05, 0x11, 0x04]);
        assert_eq!(write(PowerOffAfter::Hour1), [0x28, 0x05, 0x02, 0x02]);
    }

    #[test]
    fn sound_moves_only_to_a_connected_device() {
        let address: Address = "00:11:22:33:44:55".parse().unwrap();
        let list = |connected, playing| {
            Reply::PairedDevices(vec![PairedDevice {
                address: address.0,
                name: "phone".into(),
                connected,
                playing,
                class: 0,
            }])
        };
        let play = Change::PlayFrom(address);
        assert!(write_for(play, &list(false, false)).is_err());
        assert_eq!(
            write_for(play, &list(true, false)),
            Ok(Request::PlayFrom(address.0))
        );
        assert!(!applied(play, &list(true, false)));
        assert!(applied(play, &list(true, true)));
        let stranger = Change::PlayFrom("00:11:22:33:44:56".parse().unwrap());
        assert!(write_for(stranger, &list(true, false)).is_err());
    }

    #[test]
    fn answers_yes_only_to_questions_about_the_change() {
        let quality = Change::ConnectionMode(ConnectionMode::Quality);
        assert!(accepts(quality, 0x71));
        // A firmware update in progress, and leaving Google Assistant for Siri.
        for message in [0x1D, 0x51] {
            for change in [
                quality,
                Change::Multipoint(true),
                Change::TouchLeft(TouchAction::None),
            ] {
                assert!(!accepts(change, message));
            }
        }
        assert!(!accepts(Change::Dsee(true), 0x00));
    }
}
