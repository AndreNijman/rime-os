//! The one installer image this build will install from, fixed at compile
//! time.
//!
//! The Windows program and the installer ISO are released together: the
//! workflow that publishes an ISO builds this program with that ISO's URL,
//! size and SHA-256 baked in (RIME_ISO_URL, RIME_ISO_BYTES, RIME_ISO_SHA256).
//! A file that does not hash to the pinned value is never read for anything
//! but its hash, whether it came from the network or from the user's own
//! Downloads folder. That is what makes downloading over the network safe:
//! the network is not trusted, the hash is, and the hash arrived with the
//! program the user chose to run.
//!
//! A build without the three variables has no image and refuses to install.

pub const ISO_URL: &str = match option_env!("RIME_ISO_URL") { Some(v) => v, None => "" };
pub const ISO_SHA256: &str = match option_env!("RIME_ISO_SHA256") { Some(v) => v, None => "" };
const ISO_BYTES_TEXT: &str = match option_env!("RIME_ISO_BYTES") { Some(v) => v, None => "" };
/// The pinned image holds everything it installs (RIME_ISO_OFFLINE=1), or its
/// installer downloads Rime OS (anything else). Only the words on the first
/// and the last page depend on it; what is written depends on the image.
pub const OFFLINE: bool = is_yes(option_env!("RIME_ISO_OFFLINE"));

const fn is_yes(v: Option<&str>) -> bool {
    matches!(v, Some(v) if matches!(v.as_bytes(), b"1"))
}

/// What the image is called where people download it, and so what a copy
/// beside this program is called: the last part of its address.
pub fn iso_file_name(url: &str) -> Option<&str> {
    let name = url.strip_prefix("https://")?.split(['?', '#']).next()?.rsplit_once('/')?.1;
    let plain = name.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'));
    (plain && name.len() > 4 && name.ends_with(".iso")).then_some(name)
}

/// What this program calls its own download: the public name is the same for
/// every release, and a half-finished older release must never be continued
/// with bytes of this one.
pub fn cache_name(sha256: &str) -> String {
    format!("rime-os-{}.iso", &sha256[..16])
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Pin {
    pub url: String,
    pub sha256: String,
    pub bytes: u64,
}

/// The compiled-in pin, or why there is none.
pub fn pin() -> Result<Pin, String> {
    let bytes: u64 = ISO_BYTES_TEXT.parse().map_err(|_| "this build has no installer image pinned (RIME_ISO_BYTES)".to_string())?;
    let ok_hash = ISO_SHA256.len() == 64 && ISO_SHA256.bytes().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase());
    if !ok_hash {
        return Err("this build has no installer image pinned (RIME_ISO_SHA256)".to_string());
    }
    if !ISO_URL.starts_with("https://") {
        return Err("this build has no installer image pinned (RIME_ISO_URL)".to_string());
    }
    if iso_file_name(ISO_URL).is_none() {
        return Err(format!("this build's installer image has no usable file name (RIME_ISO_URL {ISO_URL})"));
    }
    Ok(Pin { url: ISO_URL.to_string(), sha256: ISO_SHA256.to_string(), bytes })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_copy_beside_the_program_has_the_name_people_downloaded() {
        // build-installer-iso.yml's address, and build-offline-iso.yml's.
        let net = "https://github.com/AndreNijman/rime-os/releases/download/installer-v3.2.2/rime-os-netinstall-x86_64.iso";
        assert_eq!(iso_file_name(net), Some("rime-os-netinstall-x86_64.iso"));
        assert_eq!(iso_file_name("https://downloads.rimeos.com/2026.12.30.6/rime-os-x86_64.iso"), Some("rime-os-x86_64.iso"));
        assert_eq!(iso_file_name("https://example.org/a.iso?x=/b.iso"), Some("a.iso"));
        for bad in ["", "https://example.org", "https://example.org/", "https://example.org/x", "https://example.org/.iso",
                    "https://example.org/a%2Fb.iso", "https://example.org/..\\b.iso", "http://example.org/a.iso"] {
            assert_eq!(iso_file_name(bad), None, "{bad}");
        }
    }

    #[test]
    fn only_a_clear_yes_makes_an_offline_build() {
        assert!(is_yes(Some("1")));
        for no in [None, Some(""), Some("0"), Some("no"), Some("11")] {
            assert!(!is_yes(no), "{no:?}");
        }
        assert_eq!(OFFLINE, option_env!("RIME_ISO_OFFLINE") == Some("1"));
    }
}
