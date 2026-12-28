//! Sony MDR v2, the control protocol of Sony's Sound Connect earbuds, as far as rime-buds uses it.
//!
//! [`frame`] packs and splits the byte stream. [`message`] builds requests and decodes replies of
//! both tables, and [`settings`] holds their value types. Nothing here does I/O.

pub mod frame;
pub mod message;
pub mod settings;

pub use frame::{Decoder, Frame, FrameError, InboundSeq, Kind, ack_matches, encode};
pub use message::{
    Battery, BatteryKind, Codec, Level, NcAsm, NcAsmType, NoiseMode, ProtocolInfo, Reply, Request,
    SourceSwitchResult, Support, Transport, Wearing,
};
pub use settings::{
    AutoPowerOff, BadMac, DeviceAction, EQ_BANDS, EQ_FLAT, Equaliser, GeneralInfo, Mac,
    PairedDevice, Preset, Priority, SpeakToChatDetail, touch,
};
