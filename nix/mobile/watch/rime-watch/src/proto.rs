//! What the phone and the watch say to each other: one JSON object per line, over an encrypted L2CAP channel.
//!
//! `t` names the message. A message neither end knows decodes to `Unknown` and is skipped, so either end can be
//! updated first. `vectors.json` holds one of each; the watch app's tests read the same file.

use serde::{Deserialize, Serialize};

pub const VERSION: u32 = 1;

/// The service the watch advertises, and the characteristic holding its L2CAP PSM (u16, little-endian).
pub const SERVICE: &str = "7269d001-6f73-4d6f-6269-6c6557617463";
pub const PSM_CHAR: &str = "7269d002-6f73-4d6f-6269-6c6557617463";

/// The longest line either end accepts.
pub const MAX_LINE: usize = 64 * 1024;

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Action {
    pub id: String,
    pub label: String,
    /// The action takes a typed or spoken answer.
    #[serde(default)]
    pub reply: bool,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Note {
    pub key: String,
    pub app: String,
    #[serde(default)]
    pub title: String,
    #[serde(default)]
    pub text: String,
    /// Unix time in milliseconds.
    #[serde(default)]
    pub time: u64,
    #[serde(default)]
    pub urgent: bool,
    #[serde(default)]
    pub silent: bool,
    #[serde(default)]
    pub actions: Vec<Action>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Media {
    pub title: String,
    #[serde(default)]
    pub artist: String,
    #[serde(default)]
    pub app: String,
    pub playing: bool,
    /// Milliseconds.
    #[serde(default)]
    pub position: u64,
    #[serde(default)]
    pub length: u64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CallState {
    Incoming,
    Outgoing,
    Active,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Call {
    pub id: String,
    pub who: String,
    pub state: CallState,
}

/// One of Rime's own watch faces.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Face {
    pub id: String,
    pub name: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Faces {
    pub list: Vec<Face>,
    /// The one installed. The watch holds one at a time.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub current: Option<String>,
    /// The watch is showing it. If not, the wearer has to choose it on the watch: an app may do that only once.
    pub shown: bool,
    #[serde(default)]
    pub failed: bool,
}

/// A setting of the watch's that its app may change. A switch goes from 0 to 1.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Setting {
    pub name: String,
    pub value: i32,
    pub min: i32,
    pub max: i32,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "t", rename_all = "snake_case")]
pub enum ToWatch {
    Hello { v: u32, name: String },
    /// Every notification the phone still has. The watch removes any other it is showing.
    Sync { keys: Vec<String> },
    Note(Note),
    Gone { key: String },
    Media(Media),
    MediaGone,
    Call(Call),
    CallGone { id: String },
    Dnd { on: bool },
    Battery { pct: u8, charging: bool },
    /// Make the watch ring.
    Ring { on: bool },
    HealthAck { seq: u64 },
    /// Every alarm and timer. rime-clock's model.rs says what an item is and how two lists become one.
    Clock { items: Vec<serde_json::Value> },
    /// Wear this one.
    Face { id: String },
    Set { name: String, value: i32 },
    /// The phone has forgotten this watch.
    Unpair,
    #[serde(other)]
    Unknown,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MediaCmd {
    Play,
    Pause,
    Next,
    Previous,
    VolumeUp,
    VolumeDown,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CallCmd {
    Answer,
    Hangup,
}

/// One reading: `kind` over `start..=end` (Unix milliseconds).
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Sample {
    pub kind: String,
    pub start: u64,
    pub end: u64,
    pub value: f64,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "t", rename_all = "snake_case")]
pub enum FromWatch {
    Hello { v: u32, name: String },
    Dismiss { key: String },
    Act {
        key: String,
        action: String,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        text: Option<String>,
    },
    Media { cmd: MediaCmd },
    Call { id: String, cmd: CallCmd },
    Dnd { on: bool },
    Battery { pct: u8, charging: bool },
    /// Make the phone ring.
    Ring { on: bool },
    /// Sent again until `seq` is acknowledged.
    Health { seq: u64, samples: Vec<Sample> },
    /// As the phone's.
    Clock { items: Vec<serde_json::Value> },
    /// On joining and on every change. A watch that cannot take a face never says this.
    Faces(Faces),
    /// Likewise; and after every `set`, whether or not it took.
    Settings { list: Vec<Setting> },
    #[serde(other)]
    Unknown,
}

pub fn line<T: Serialize>(message: &T) -> Vec<u8> {
    let mut out = serde_json::to_vec(message).expect("a protocol message always serialises");
    out.push(b'\n');
    out
}

/// Bytes in, whole lines out. The channel is a stream: a line may arrive in pieces, or several at once.
#[derive(Default)]
pub struct Lines {
    held: Vec<u8>,
}

impl Lines {
    /// `Err` when the other end sent more than [`MAX_LINE`] without a newline.
    pub fn push(&mut self, bytes: &[u8]) -> Result<Vec<Vec<u8>>, ()> {
        self.held.extend_from_slice(bytes);
        let mut out = Vec::new();
        while let Some(end) = self.held.iter().position(|b| *b == b'\n') {
            let rest = self.held.split_off(end + 1);
            let mut one = std::mem::replace(&mut self.held, rest);
            one.pop();
            out.push(one);
        }
        if self.held.len() > MAX_LINE { Err(()) } else { Ok(out) }
    }
}

/// Text for a screen: no tags, no control characters, no direction overrides, at most `cap` characters.
pub fn plain(text: &str, cap: usize) -> String {
    let mut out = String::new();
    let mut rest = text;
    while let Some(open) = rest.find('<') {
        let after = &rest[open + 1..];
        let tag = after.starts_with(|c: char| c.is_ascii_alphabetic() || c == '/');
        match after.find('>') {
            Some(close) if tag => {
                out.push_str(&rest[..open]);
                if after[..close].starts_with("br") {
                    out.push('\n');
                }
                rest = &after[close + 1..];
            }
            _ => {
                out.push_str(&rest[..=open]);
                rest = after;
            }
        }
    }
    out.push_str(rest);
    let out = out.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", "\"").replace("&apos;", "'")
        .replace("&#39;", "'").replace("&amp;", "&");
    let clean = out.chars().filter(|c| {
        *c == '\n' || !(c.is_control() || matches!(*c, '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}'))
    });
    let mut short: String = clean.take(cap + 1).collect();
    if short.chars().count() > cap {
        short.pop();
        short.pop();
        short.push('…');
    }
    short.trim().to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;

    #[test]
    fn every_vector_survives_a_round_trip_and_every_message_has_one() {
        let all: Value = serde_json::from_str(include_str!("../vectors.json")).unwrap();
        let mut seen = std::collections::BTreeSet::new();
        for v in all["to_watch"].as_array().unwrap() {
            let m: ToWatch = serde_json::from_value(v.clone()).unwrap();
            assert_ne!(m, ToWatch::Unknown, "{v}");
            assert_eq!(&serde_json::to_value(&m).unwrap(), v);
            seen.insert(format!("to {}", v["t"].as_str().unwrap()));
        }
        for v in all["from_watch"].as_array().unwrap() {
            let m: FromWatch = serde_json::from_value(v.clone()).unwrap();
            assert_ne!(m, FromWatch::Unknown, "{v}");
            assert_eq!(&serde_json::to_value(&m).unwrap(), v);
            seen.insert(format!("from {}", v["t"].as_str().unwrap()));
        }
        assert_eq!(seen.len(), 16 + 12, "{seen:?}");
    }

    #[test]
    fn a_newer_message_is_skipped() {
        assert_eq!(serde_json::from_str::<FromWatch>(r#"{"t":"tomorrow","x":1}"#).unwrap(), FromWatch::Unknown);
    }

    #[test]
    fn lines_are_cut_wherever_the_packets_were() {
        let mut l = Lines::default();
        assert!(l.push(b"on").unwrap().is_empty());
        assert_eq!(l.push(b"e\ntwo\nth").unwrap(), [b"one".to_vec(), b"two".to_vec()]);
        assert_eq!(l.push(b"ree\n").unwrap(), [b"three".to_vec()]);
        assert!(l.push(&vec![b'x'; MAX_LINE + 1]).is_err());
    }

    #[test]
    fn text_loses_its_markup_and_nothing_else() {
        assert_eq!(plain("<b>Hi</b> &amp; <a href=\"x\">bye</a>", 99), "Hi & bye");
        assert_eq!(plain("1 < 2 and 3 > 2 <3", 99), "1 < 2 and 3 > 2 <3");
        assert_eq!(plain("a\u{202e}b\u{7}c<br/>d", 99), "abc\nd");
        assert_eq!(plain("abcdef", 4), "abc…");
        assert_eq!(plain("abcd", 4), "abcd");
    }
}
