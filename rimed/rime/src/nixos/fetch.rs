//! The two signed documents (§4, §3): the channel document at `nix-channels`, and the release manifest it names by
//! digest. Both go through `verify.rs` (skopeo, openssl, the pinned Fulcio root, SAN + issuer + payload binding),
//! against the Nix release identity from the configuration.

use rimed_core::nixrel::channel::{self, ChannelDoc, ChannelVerdict, Query};
use rimed_core::nixrel::manifest::{self, Manifest, Refusal};
use rimed_core::nixrel::{NIX_CHANNELS_MEDIA_TYPE, NIX_CHANNELS_TAG, NIX_RELEASE_MEDIA_TYPE};

use crate::trust::Roots;
use crate::verify::{self, Verdict};

use super::{now, read_json, state, write_json, Config};

/// A refusal: the exit code and the lines the user reads.
#[derive(Debug)]
pub struct Stop {
    pub code: i32,
    pub message: String,
}

fn stop(message: impl Into<String>) -> Stop {
    Stop { code: 1, message: message.into() }
}

/// The exit code (EX_TEMPFAIL) of a check that never reached the release server: no network yet, or none at all.
/// rime-update-check.service retries on exactly this code, a few minutes later; every other refusal fails the unit.
pub const UNREACHABLE: i32 = 75;

/// Whether a registry error says no connection was ever made. Go's net package (skopeo) words every such failure
/// "dial tcp …": no DNS answer ("lookup …: no such host"), no route ("connect: network is unreachable"), refused, or
/// timed out while connecting. A registry that answered (401, 429, 5xx) or a TLS failure does not say it.
fn never_connected(why: &str) -> bool {
    why.contains("dial tcp")
}

/// How a signature verdict reads (§14 F2-F4). `None` = verified.
fn refusal(what: &str, v: &Verdict) -> Option<String> {
    match v {
        Verdict::Verified { .. } => None,
        Verdict::Absent(why) => Some(format!("rime: {what} is not signed ({why}), so it was not read")),
        Verdict::Failed(why) => Some(format!(
            "rime: this update is being held. The release it would install does not verify.\n  {what}: {why}"
        )),
        Verdict::CouldNotRun(why) => Some(format!(
            "rime: the signature on {what} could not be verified — which is not the same as failing to verify.\n  {why}"
        )),
    }
}

/// Verify the signature over `digest`; under `--allow-unverified` a refusal is printed and ignored.
fn check_signature(cfg: &Config, roots: &Roots, digest: &str, what: &str, allow_unverified: bool) -> Result<bool, Stop> {
    let v = verify::verify_signature_as(roots, &cfg.repository, digest, &cfg.expect());
    match refusal(what, &v) {
        None => Ok(true),
        Some(m) if allow_unverified => {
            eprintln!("{m}\nrime: continuing anyway (--allow-unverified)");
            Ok(false)
        }
        Some(m) => Err(stop(m)),
    }
}

#[derive(Debug, Default, serde::Serialize, serde::Deserialize)]
struct Seen {
    serial: u64,
}

pub enum Pointer {
    Take { digest: String, release: String },
    /// Held or halted: no OS step, the passes still run, exit 0.
    Hold(String),
}

fn fetch_channel_doc(cfg: &Config, roots: &Roots, allow_unverified: bool) -> Result<(ChannelDoc, bool), Stop> {
    let what = format!("{}:{NIX_CHANNELS_TAG}", cfg.repository);
    let digest = resolve_artifact(roots, &cfg.repository, NIX_CHANNELS_TAG).map_err(|e| Stop {
        code: if never_connected(&e) { UNREACHABLE } else { 1 },
        message: format!("rime: could not reach the release server ({e}); nothing was changed."),
    })?;
    let verified = check_signature(cfg, roots, &digest, &what, allow_unverified)?;
    let bytes = verify::artifact_layer_at(roots, &cfg.repository, NIX_CHANNELS_TAG, &digest, NIX_CHANNELS_MEDIA_TYPE)
        .map_err(|e| stop(format!("rime: could not read {what} ({e}); nothing was changed.")))?;
    let doc = channel::parse(&bytes).map_err(|e| stop(format!("rime: {e}; nothing was changed.")))?;
    Ok((doc, verified))
}

/// The digest a tag names, as the sha256 of the manifest the registry serves for it. Not `skopeo inspect`
/// (`verify::resolve`): that parses the config as an image's, and the channel document is an OCI artifact with an
/// empty config (§3.3), which skopeo refuses ("unsupported image-specific operation on artifact").
fn resolve_artifact(roots: &Roots, repo: &str, tag: &str) -> Result<String, String> {
    let fetched = match verify::fetch(roots, repo, tag) {
        Ok(f) => f,
        Err(crate::trust::Artifact::Absent) => return Err(format!("{repo}:{tag} does not exist")),
        Err(crate::trust::Artifact::Unavailable(why)) => return Err(why),
    };
    verify::sha256_of(&fetched.blobs.join("manifest.json")).map(|h| format!("sha256:{h}"))
}

/// §8.2 step 3. `record` = remember the accepted serial (not under `--check`, never for an unverified document).
pub fn channel(cfg: &Config, roots: &Roots, allow_unverified: bool, force: bool, record: bool) -> Result<Pointer, Stop> {
    let seen_path = state("channels.json");
    let seen: Option<Seen> = read_json(&seen_path);
    let slot = rimed_core::channel::bucket(&std::fs::read_to_string("/etc/machine-id").unwrap_or_default());
    let mut refetched = false;
    loop {
        let (doc, verified) = fetch_channel_doc(cfg, roots, allow_unverified)?;
        let q = Query { channel: &cfg.channel, repository: &cfg.repository, now: now(), seen_serial: seen.as_ref().map(|s| s.serial), slot };
        let (verdict, warnings) = channel::decide(&doc, &q);
        for w in warnings {
            eprintln!("{w}");
        }
        let accept = |doc: &ChannelDoc| {
            // Only a VERIFIED document moves the replay bar: an unverified one with a huge serial must not block the
            // next genuine one (§15.2 refuse-replay).
            if record && verified {
                let _ = write_json(&seen_path, &Seen { serial: doc.serial }, 0o644);
            }
        };
        return match verdict {
            ChannelVerdict::Take { digest, release } => {
                accept(&doc);
                Ok(Pointer::Take { digest, release })
            }
            ChannelVerdict::Held { slot, percent } if !force => {
                accept(&doc);
                Ok(Pointer::Hold(format!("rime: this release is reaching {percent}% of machines and this one is slot {slot}; it is not this machine's turn yet")))
            }
            ChannelVerdict::Halted { reason } if !force => {
                accept(&doc);
                Ok(Pointer::Hold(format!("rime: the publisher stopped this release: {reason}")))
            }
            ChannelVerdict::Held { .. } | ChannelVerdict::Halted { .. } => {
                // --force skips the ramp and the halt, never the signature.
                let e = doc.channels.iter().find(|e| e.channel == cfg.channel).expect("entry exists");
                Ok(Pointer::Take { digest: e.digest.clone(), release: e.release.clone().unwrap_or_default() })
            }
            ChannelVerdict::Expired { expires } if !refetched => {
                let _ = expires;
                refetched = true;
                continue;
            }
            ChannelVerdict::Expired { expires } => Err(stop(format!(
                "rime: the newest channel document this machine can find expired on unix {expires}. Rime may be unable to publish, or something is holding updates back. The OS was not updated."
            ))),
            ChannelVerdict::NothingPublished { channel } => {
                Ok(Pointer::Hold(format!("rime: nothing is published on {channel} yet")))
            }
            ChannelVerdict::Refused(m) => Err(stop(m)),
        };
    }
}

pub struct Release {
    pub manifest: Manifest,
    pub digest: String,
    pub bytes: Vec<u8>,
    pub verified: bool,
    /// The system of this release this machine installs: its base plus its switched-on features (variant.rs).
    pub variant: super::variant::Choice,
}

/// §8.2 step 4, the trust gate: by digest, signature, then §3.2.
pub fn manifest(cfg: &Config, roots: &Roots, digest: &str, release: &str, allow_unverified: bool) -> Result<Release, Stop> {
    let what = format!("the release manifest for {release} ({}@{digest})", cfg.repository);
    let verified = check_signature(cfg, roots, digest, &what, allow_unverified)?;
    let bytes = verify::artifact_layer_at(roots, &cfg.repository, digest, digest, NIX_RELEASE_MEDIA_TYPE)
        .map_err(|e| stop(format!("rime: could not read {what} ({e}); nothing was changed.")))?;
    let m = manifest::parse(&bytes).map_err(|r: Refusal| stop(r.message()))?;
    if m.release != release {
        return Err(stop(format!(
            "rime: the release manifest for {release} is not usable: it says it is {}. Nothing was changed.",
            m.release
        )));
    }
    let names: Vec<&str> = m.variants.keys().map(String::as_str).collect();
    let Some(variant) = super::variant::for_machine(&cfg.variant, &names) else {
        return Err(stop(format!(
            "rime: release {release} has no {} system; this machine was installed as {}. Nothing was changed.",
            cfg.variant, cfg.variant
        )));
    };
    Ok(Release { manifest: m, digest: digest.to_string(), bytes, verified, variant })
}

#[cfg(test)]
mod tests {
    use super::*;

    const CONFIG_TOML: &str = r#"
cache_keys = []
cache_url = "https://cache.example"
channel = "edge"
issuer = "https://token.actions.githubusercontent.com"
nix = "/nix/store/x-nix/bin/nix"
nix_env = "/nix/store/x-nix/bin/nix-env"
nix_store = "/nix/store/x-nix/bin/nix-store"
repository = "registry.example/rime/rime-os"
signers = ["https://github.com/example/rime-os/.github/workflows/nix-release.yml@refs/heads/main"]
variant = "plain"
"#;

    /// A fixture root whose registry answers the channel tag with `error` (skopeo's stderr), or serves a channel
    /// document and a signature artifact that does not verify when `error` is None.
    fn registry(name: &str, error: Option<&str>) -> (std::path::PathBuf, Roots) {
        let root = std::env::temp_dir().join(format!("rime-fetch-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        let reg = root.join("registry");
        std::fs::create_dir_all(&reg).unwrap();
        match error {
            Some(e) => std::fs::write(reg.join(format!("{NIX_CHANNELS_TAG}.error")), e).unwrap(),
            None => {
                let doc = reg.join(NIX_CHANNELS_TAG);
                std::fs::create_dir_all(&doc).unwrap();
                std::fs::write(doc.join("manifest.json"), r#"{"schemaVersion":2,"layers":[]}"#).unwrap();
                let digest = format!("sha256:{}", verify::sha256_of(&doc.join("manifest.json")).unwrap());
                let sig = reg.join(crate::trust::cosign_tag(&digest, ".sig").unwrap());
                std::fs::create_dir_all(&sig).unwrap();
                // A simple-signing layer with no certificate and signature: a signature that does not verify.
                std::fs::write(
                    sig.join("manifest.json"),
                    r#"{"schemaVersion":2,"layers":[{"mediaType":"application/vnd.dev.cosign.simplesigning.v1+json","digest":"sha256:00","size":0}]}"#,
                )
                .unwrap();
            }
        }
        (root.clone(), Roots { fixture: Some(root) })
    }

    fn code(name: &str, error: Option<&str>) -> (i32, String) {
        let cfg = Config::parse(CONFIG_TOML).unwrap();
        let (root, roots) = registry(name, error);
        let r = channel(&cfg, &roots, false, false, false);
        let _ = std::fs::remove_dir_all(root);
        match r {
            Ok(_) => panic!("{name}: the channel was taken"),
            Err(s) => (s.code, s.message),
        }
    }

    #[test]
    fn a_check_that_never_reached_the_server_exits_with_the_retry_code() {
        // skopeo's last line when DNS has no answer yet (the form seen on a laptop right after a resume).
        let dns = "time=\"2026-12-01T00:00:00Z\" level=fatal msg=\"initializing source docker://registry.example/rime/rime-os:nix-channels: pinging container registry registry.example: Get \\\"https://registry.example/v2/\\\": dial tcp: lookup registry.example: no such host\"";
        let (c, m) = code("dns", Some(dns));
        assert_eq!(c, UNREACHABLE, "{m}");
        assert!(m.contains("could not reach the release server"), "{m}");
        let route = "Get \"https://registry.example/v2/\": dial tcp 192.0.2.1:443: connect: network is unreachable";
        assert_eq!(code("route", Some(route)).0, UNREACHABLE);
    }

    #[test]
    fn a_registry_that_answered_is_not_a_retry() {
        for (name, e) in [
            ("500", "reading manifest nix-channels in registry.example/rime/rime-os: received unexpected HTTP status: 500 Internal Server Error"),
            ("401", "reading manifest nix-channels in registry.example/rime/rime-os: unauthorized: authentication required"),
            ("tls", "Get \"https://registry.example/v2/\": tls: failed to verify certificate: x509: certificate signed by unknown authority"),
        ] {
            let (c, m) = code(name, Some(e));
            assert_eq!(c, 1, "{name}: {m}");
        }
    }

    #[test]
    fn a_signature_that_does_not_verify_still_fails_loudly() {
        let (c, m) = code("badsig", None);
        assert_eq!(c, 1, "{m}");
        assert!(m.contains("does not verify"), "{m}");
    }
}
