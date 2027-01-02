import QtQuick
import QtTest

// The login screen's two looks, read off the shipped GreetSurface.qml.
// Run via tests/test-rime-greet-drift.sh, which stages it beside this file with
// plates.qml, a stand-in for Rime Shell's DriftPlates with the same four sizes.
Item {
    id: fixture
    width: 1920
    height: 1080

    QtObject {
        id: stubTheme
        readonly property string fontFamily: "DejaVu Sans"
        readonly property color background: "#000000"
        readonly property color text: "#cdd6f4"
        readonly property color subtext: "#94e2d5"
        readonly property color border: "#ffffff"
        readonly property color errorColor: "#ff5c5c"
        readonly property color active: "#a6d0f7"
        readonly property url logoSource: ""
        readonly property bool tintLogo: false
    }
    QtObject {
        id: stubCtx
        signal failed()
        property string username: ""
        property string password: ""
        property bool checking: false
        property bool hasError: false
        property string errorText: ""
        property string recoveryNotice: ""
        property var sessions: [ { id: "a", name: "Hyprland", exec: "a", icon: "" } ]
        property int sessionIndex: 0
        readonly property var currentSession: sessions[sessionIndex]
        readonly property string sessionName: currentSession.name
        readonly property string sessionIcon: ""
        property string timeText: "09:41"
        property string dateText: "Friday, 12 September"
        property string shortDateText: "Fri 12 Sep"
        readonly property url wallpaper: ""
        property string layoutName: "us"
        property var layouts: [ "us" ]
        property url shapesSource: ""
        property bool motionReduced: true
        property real motionScale: 1
        property string motionSpeed: "balanced"
        property string loginStyle: "drift"
        property url platesSource: Qt.resolvedUrl("plates.qml")
        function cycleSession(dir) {}
        function cycleLayout(dir) {}
        function tryAuth() {}
    }
    Loader {
        id: host
        anchors.fill: parent
        sourceComponent: GreetSurface { theme: stubTheme; ctx: stubCtx }
    }

    TestCase {
        name: "greet-drift"
        when: windowShown

        function box(name) {
            const it = findChild(host.item, name)
            verify(it, name)
            const p = it.mapToItem(host.item, 0, 0)
            return { top: p.y, bottom: p.y + it.height, left: p.x, right: p.x + it.width, it: it }
        }
        function init() {
            stubCtx.loginStyle = "drift"; stubCtx.platesSource = Qt.resolvedUrl("plates.qml")
            stubCtx.hasError = false; stubCtx.errorText = ""
            stubCtx.sessions = [ { id: "a", name: "Hyprland", exec: "a", icon: "" } ]
            fixture.width = 1920; fixture.height = 1080
            host.active = false; host.active = true
            wait(50)
        }
        function plates() { return findChild(host.item, "greetPlates") }

        function test_drift_data() { return [
            { tag: "1920x1080", w: 1920, h: 1080 }, { tag: "1366x768", w: 1366, h: 768 },
            { tag: "1280x720", w: 1280, h: 720 }, { tag: "800x600", w: 800, h: 600 } ] }
        function test_drift(size) {
            fixture.width = size.w; fixture.height = size.h; wait(50)
            verify(plates().visible, "the plates are drawn")
            const p = plates().item, dock = { top: size.h - p.dockHeight, left: (size.w - p.dockWidth) / 2, right: (size.w + p.dockWidth) / 2 }
            for (const n of ["greetUsernameField", "greetLayoutButton", "greetPasswordField", "greetSessionPrev", "greetSessionName", "greetSessionNext"]) {
                const b = box(n)
                verify(b.top > dock.top && b.bottom < size.h && b.left > dock.left && b.right < dock.right, n + " stands on the dock")
            }
            const clock = box("greetClock"), date = box("greetTopRow")
            verify(clock.top >= p.topHeight && clock.bottom < dock.top, "the clock is between the plates")
            verify(date.it.visible && date.bottom <= p.topHeight && date.right - date.left < p.topWidth, "the date is on the top plate")
            verify(box("greetStatusLine").bottom <= box("greetSessionPrev").top, "the status line has its own place")
        }
        function test_a_refused_password_moves_nothing() {
            const at = box("greetPasswordField").top
            stubCtx.errorText = "Wrong password. Try again."; stubCtx.hasError = true; wait(50)
            compare(box("greetPasswordField").top, at)
        }
        function test_long_texts_stay_on_the_dock() {
            stubCtx.errorText = "A long message from the login service, longer than the dock usually is"; stubCtx.hasError = true
            stubCtx.sessions = [ { id: "l", name: "A session with a name that goes on and on and on", exec: "l", icon: "" } ]
            wait(50)
            for (const n of ["greetStatusLine", "greetSessionName"])
                verify(box(n).right - box(n).left < plates().item.dockWidth, n)
        }
        function classic() {
            verify(!plates().visible && !box("greetTopRow").it.visible, "no plates, no date on them")
            const mid = (box("greetCard").top + box("greetCard").bottom) / 2
            verify(Math.abs(mid - (fixture.height / 2 + 90)) <= 1, "the card is where Classic has it: " + mid)
            compare(box("greetClock").bottom, box("greetCard").top - 56)
        }
        function test_classic_chosen() {
            stubCtx.loginStyle = "classic"; wait(50); classic()
            stubCtx.loginStyle = "drift"; wait(50)
            verify(plates().visible, "and back")
        }
        function test_no_plates_to_load_is_classic() {
            ignoreWarning(/missing\.qml/)
            stubCtx.platesSource = Qt.resolvedUrl("missing.qml"); wait(50); classic()
        }
        function test_the_keyboard_goes_round_the_same() {
            box("greetUsernameField").it.forceActiveFocus()
            for (const n of ["greetLayoutButton", "greetPasswordField", "greetSessionPrev", "greetSessionNext", "greetUsernameField"]) {
                keyClick(Qt.Key_Tab); verify(box(n).it.activeFocus, n)
            }
        }
    }
}
