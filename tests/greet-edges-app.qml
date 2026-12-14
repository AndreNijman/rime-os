import QtQuick

// ─────────────────────────────────────────────────────────────────────────────
//  greet-edges-app.qml — the shipped login surface, full screen on a private
//  compositor, so tests/test-rime-greet-edges.sh can read the pixels at the
//  edges of the output.
//
//  The two inputs that decide what the edges look like are set to the values
//  that made the defect visible: a published accent of #ffffff (the bottom
//  colour of the fallback gradient under the blurred wallpaper) and a
//  wallpaper that is one flat colour, so the blurred wallpaper is the same
//  colour everywhere and any pixel that differs from it is something else
//  showing through. wall.ppm is written next to this file by the suite.
//
//  The window is magenta and the compositor's background green: neither may
//  appear anywhere in a correct frame.
// ─────────────────────────────────────────────────────────────────────────────

Window {
    visible: true
    visibility: Window.FullScreen
    color: "#ff00ff"
    title: "rime-greet-edges-fixture"

    QtObject {
        id: stubTheme
        readonly property string fontFamily: "DejaVu Sans"
        readonly property color background: "#1a282a"
        readonly property color text:       "#cdd6f4"
        readonly property color subtext:    "#94e2d5"
        readonly property color border:     "#ffffff"
        readonly property color errorColor: "#ff5c5c"
        readonly property color active:     "#ffffff"
        readonly property url   logoSource: ""
        readonly property bool  tintLogo:   false
    }

    QtObject {
        id: stubCtx
        signal failed()

        property string username:  ""
        property string password:  ""
        property bool   checking:  false
        property bool   hasError:  false
        property string errorText: ""

        property var sessions: [ { id: "rime-hyprland", name: "Rime Tiling", exec: "x" } ]
        property int  sessionIndex: 0
        readonly property string sessionName: sessions[sessionIndex].name

        property string timeText: "09:41"
        property string dateText: "Friday, 12 September"
        readonly property url wallpaper: Qt.resolvedUrl("wall.ppm")

        property string layoutName: "us"
        property var    layouts:    [ "us" ]

        property url    shapesSource:   ""
        property bool   motionReduced:  true
        property real   motionScale:    1.0
        property string motionSpeed:    "balanced"
        property string recoveryNotice: ""

        function cycleSession(dir) {}
        function tryAuth() {}
        function cycleLayout(dir) {}
    }

    GreetSurface {
        anchors.fill: parent
        theme: stubTheme
        ctx:   stubCtx
    }
}
