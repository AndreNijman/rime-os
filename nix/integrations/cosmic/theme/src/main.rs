//! COSMIC's themes with Rime's accent, as system defaults (docs/nixos/desktops.md §12.17). Run at build time only.
//!
//!     rime-cosmic-theme <out> <dark accent #RRGGBB> <light accent #RRGGBB>
//!
//! For each mode it reads COSMIC's own theme builder through cosmic-config (the system defaults cosmic-settings ships,
//! found on XDG_DATA_DIRS: the caller points it at cosmic-settings alone), sets the accent, and builds the theme with
//! libcosmic's own `ThemeBuilder::build`, the code COSMIC Settings runs when a person picks an accent. It writes:
//!
//!   <out>/rime/cosmic/<Theme id>/v<N>/*          the built theme: every key a COSMIC app reads
//!   <out>/rime/cosmic/<Builder id>/v<N>/*        the builder with the accent: COSMIC Settings rebuilds from it
//!   <out>/stock/cosmic/<Theme id>/v<N>/*         the theme built from the unchanged builder
//!   <out>/default/cosmic/<Theme id>/v<N>/*       libcosmic's compiled-in theme: what COSMIC shows with no theme file
//!
//! The last two are for the record: the caller (default.nix passthru.theme) logs how they differ from the shipped theme.
use std::path::PathBuf;
use std::process::ExitCode;

use cosmic_config::{Config, ConfigGet, CosmicConfigEntry};
use cosmic_theme::palette::Srgb;
use cosmic_theme::{
    CosmicPalette, DARK_THEME_BUILDER_ID, DARK_THEME_ID, LIGHT_THEME_BUILDER_ID, LIGHT_THEME_ID, Theme, ThemeBuilder,
};

fn parse_hex(s: &str) -> Result<Srgb, String> {
    let h = s.strip_prefix('#').filter(|h| h.len() == 6).ok_or(format!("{s} is not #RRGGBB"))?;
    let byte = |i: usize| u8::from_str_radix(&h[i..i + 2], 16).map_err(|e| format!("{s}: {e}"));
    Ok(Srgb::new(byte(0)?, byte(2)?, byte(4)?).into_format())
}

fn write<T: CosmicConfigEntry>(entry: &T, out: &PathBuf, id: &str) -> Result<(), String> {
    let config = Config::with_custom_path(id, T::VERSION, out.clone()).map_err(|e| format!("{id}: {e}"))?;
    entry.write_entry(&config).map_err(|e| format!("{id}: {e}"))
}

fn run() -> Result<(), String> {
    let args: Vec<String> = std::env::args().collect();
    let [_, out, dark, light] = args.as_slice() else {
        return Err("usage: rime-cosmic-theme <out> <dark accent #RRGGBB> <light accent #RRGGBB>".into());
    };
    let out = PathBuf::from(out);
    let modes = [
        (DARK_THEME_BUILDER_ID, DARK_THEME_ID, parse_hex(dark)?, true),
        (LIGHT_THEME_BUILDER_ID, LIGHT_THEME_ID, parse_hex(light)?, false),
    ];
    for (builder_id, theme_id, accent, is_dark) in modes {
        let config = if is_dark { ThemeBuilder::dark_config() } else { ThemeBuilder::light_config() }
            .map_err(|e| format!("{builder_id}: {e}"))?;
        // A key that does not parse reads as the builder's own default, as it does in COSMIC Settings and the settings
        // daemon. One such key is known and allowed: COSMIC 1.11.0's dark builder (v2) writes its palette without the
        // `Dark(...)` variant, so every COSMIC component falls back to libcosmic's dark palette (the same one). Any
        // other key that does not parse stops the build, so a change upstream is seen rather than built over.
        let builder = match ThemeBuilder::get_entry(&config) {
            Ok(b) => b,
            Err((errors, b)) => {
                let errors: Vec<_> = errors.iter().filter(|e| e.is_err()).collect();
                let palette_unreadable = config.get::<CosmicPalette>("palette").is_err();
                for e in &errors {
                    eprintln!("{builder_id}: {e:?}");
                }
                if !(is_dark && palette_unreadable && errors.len() == 1) {
                    return Err(format!(
                        "{builder_id}: {} key(s) do not parse (palette unreadable: {palette_unreadable}); only the dark palette is allowed to",
                        errors.len()
                    ));
                }
                eprintln!("{builder_id}: palette does not parse; libcosmic's dark palette is used, as COSMIC does");
                b
            }
        };
        if builder.accent.is_some() {
            return Err(format!("{builder_id}: COSMIC's default builder already names an accent: {:?}", builder.accent));
        }
        let default = if is_dark { Theme::dark_default() } else { Theme::light_default() };
        write(&builder.clone().build(), &out.join("stock"), theme_id)?;
        write(&default, &out.join("default"), theme_id)?;
        let rime = builder.accent(accent);
        write(&rime.clone().build(), &out.join("rime"), theme_id)?;
        write(&rime, &out.join("rime"), builder_id)?;
    }
    Ok(())
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("rime-cosmic-theme: {e}");
            ExitCode::FAILURE
        }
    }
}
