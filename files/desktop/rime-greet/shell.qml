import QtQuick
import Quickshell
import Quickshell.Wayland
import Quickshell.Io

// ─────────────────────────────────────────────────────────────
// rime-greet — standalone greetd greeter for Rime OS.
//
// A visual + interaction port of Brain_Shell's Lockscreen, made
// fully self-contained: none of the shell singletons the Lockscreen
// leaned on (Theme, WallpaperService, LockState) exist at greeter
// stage, so the palette, wallpaper, clock and all state are inlined
// here instead of imported.
//
// Runtime model: this runs under `sway` (a wlroots kiosk compositor)
// launched by greetd — NOT a session lock. sway implements
// wlr-layer-shell natively (the same path gtkgreet uses), so the
// fullscreen surface is a PanelWindow anchored to all four edges with
// Exclusive keyboard focus, one per output via Variants over
// Quickshell.screens. (Host changed cage → sway in M1: cage 0.2.0 did
// not serve layer-shell to quickshell 0.3.0 — see M0 spike A / README.)
//
// Auth backend is Quickshell.Services.Greetd (see GreetContext.qml),
// which replaces the Lockscreen's PamContext.
// ─────────────────────────────────────────────────────────────

ShellRoot {
    id: shell

    // ── Inlined palette (ThemeGreet) ──────────────────────────────
    // Values lifted verbatim from Brain_Shell's colours.json fallbacks
    // (src/theme/ColorLoader.qml) — the same defaults the Lockscreen
    // paints with before any live theme is loaded. `active` and the
    // spark logo are edition-derived so gaming / daily / dev each get
    // their own accent.
    QtObject {
        id: greetTheme
        readonly property string fontFamily: "JetBrainsMono Nerd Font"
        readonly property color background: "#1a282a"
        readonly property color text:       "#cdd6f4"
        readonly property color subtext:    "#94e2d5"
        readonly property color border:     "#ffffff"
        readonly property color errorColor: "#ff5c5c"

        // Edition accent: rime (the one published image) and the legacy
        // daily → chartreuse, legacy gaming → gold, anything else (dev box
        // / VARIANT_ID unset) → the Brain_Shell blue so the greeter is
        // pixel-identical to the Lockscreen off-target.
        // The user's own accent when Rime Shell has published one, so the
        // login screen matches the desktop; the edition colour otherwise.
        readonly property color active:
            greetCtx.accent !== ""        ? greetCtx.accent
          : greetCtx.edition === "gaming" ? "#fde047"
          : greetCtx.edition === "rime"   ? "#d9f99d"
          : greetCtx.edition === "daily"  ? "#d9f99d"
          : "#a6d0f7"

        // Assets ship alongside this file, so Qt.resolvedUrl works both
        // in-tree (dev) and installed at /usr/share/rime-greet/.
        // With a published accent the WHITE spark is used and tinted to it in
        // GreetSurface — white keeps full luminance, so the tint is the accent
        // itself rather than a darkened version of it.
        readonly property bool tintLogo: greetCtx.accent !== ""
        readonly property url logoSource:
            greetCtx.accent !== ""        ? Qt.resolvedUrl("assets/spark-white.png")
          : greetCtx.edition === "gaming" ? Qt.resolvedUrl("assets/spark-gold.png")
          : greetCtx.edition === "rime"   ? Qt.resolvedUrl("assets/spark-chartreuse.png")
          : greetCtx.edition === "daily"  ? Qt.resolvedUrl("assets/spark-chartreuse.png")
          : Qt.resolvedUrl("assets/spark-white.png")
    }

    // ── Shared greeter state + auth backend ───────────────────────
    GreetContext { id: greetCtx }

    // ── One fullscreen layer-shell surface per output ─────────────
    Variants {
        model: Quickshell.screens
        PanelWindow {
            id: win
            required property var modelData
            screen: modelData

            // Opaque base so there is never a transparent flash before
            // the wallpaper / gradient paints.
            color: "black"

            WlrLayershell.layer:        WlrLayer.Overlay
            WlrLayershell.keyboardFocus: WlrKeyboardFocus.Exclusive
            WlrLayershell.namespace:     "rime-greet"

            // All four edges anchored → fills the output.
            anchors {
                top:    true
                bottom: true
                left:   true
                right:  true
            }

            GreetSurface {
                anchors.fill: parent
                theme: greetTheme
                ctx:   greetCtx
            }

            // ── The boot splash, carried over ─────────────────────────
            // The first frame is the boot splash's last one: black, with
            // the splash's own picture of the lockup (rime-plymouth-accent
            // publishes it for the theme the machine booted with) where the
            // splash drew it. It then fades, and the login screen under it
            // comes up in its place, so power-on to login is one picture
            // changing rather than a series of screens. Without a picture
            // that loads (none published, a link left by another generation,
            // a file that cannot be read) there is no overlay at all: the
            // login screen's first frame is the login screen, as it was
            // before the splash was carried over.
            Rectangle {
                id: handover
                anchors.fill: parent
                color: "black"
                visible: splashFrame.status === Image.Ready && opacity > 0

                Image {
                    id: splashFrame
                    anchors.fill: parent
                    // The splash's -hd masters on a screen taller than 1500
                    // pixels; only the sharpness depends on this choice.
                    source: (handover.height * (win.modelData.devicePixelRatio || 1) > 1500)
                        ? "file:///var/lib/rime-greet/wallpapers/.splash-hd.png"
                        : "file:///var/lib/rime-greet/wallpapers/.splash.png"
                    // Scaled by height and centred, as the splash lays it out.
                    fillMode: Image.PreserveAspectFit
                    // In the first frame, or not at all.
                    asynchronous: false
                    cache: false
                    smooth: true
                }

                SequentialAnimation on opacity {
                    running: true
                    PauseAnimation { duration: 300 }
                    NumberAnimation {
                        from: 1; to: 0; duration: 600
                        easing.type: Easing.InOutCubic
                    }
                }
            }

            // The login screen has drawn once this window's first frame has
            // been handed to the compositor (frameSwapped, after the frame was
            // rendered and committed), not when this client merely started.
            // rime-plymouth-handover waits for the file to end the splash
            // keeping its last frame; a login screen that never gets a frame
            // out never writes it, and the splash then ends plainly after
            // 20 s, leaving what went wrong on the text console.
            Connections {
                target: handover.Window.window
                enabled: !shell.drawn
                function onFrameSwapped() {
                    if (shell.drawn) return
                    shell.drawn = true
                    drawnProc.running = true
                }
            }
        }
    }

    property bool drawn: false
    Process {
        id: drawnProc
        command: ["sh", "-c", 'd="${XDG_RUNTIME_DIR:-}"; [ -n "$d" ] && : > "$d/rime-greet-drawn"']
    }
}
