import QtQuick
import QtTest

// ─────────────────────────────────────────────────────────────────────────────
//  greet-picker-test.qml — the session picker's logos, read off the live
//  surface.
//
//  Run via tests/test-rime-greet-picker.sh, which stages the SHIPPED
//  files/desktop/rime-greet/GreetSurface.qml and the vendored logos
//  (files/desktop/rime-greet/session-icons) next to this file and hands it to
//  qmltestrunner on the offscreen platform. The surface is the shipped file
//  byte for byte; the palette and the context are fakes, as in
//  greet-a11y-test.qml.
//
//  What the owner asked for, and what each test holds the surface to:
//    * a logo to the LEFT of each name                          test_010
//    * as tall as the name's text line, centred on its capitals test_011
//    * logo and name centred together as one unit               test_012
//    * no jump when switching between names of other lengths    test_013
//    * the bigger logo moves nothing else on the login screen   test_014
//    * the logo and the name change together, with no frame
//      in between where the logo is missing                     test_020
//    * a session with no logo gets a generic icon, never a gap  test_021, 022
//    * the logo is decoration: the reader still announces the
//      session by name                                          test_030
// ─────────────────────────────────────────────────────────────────────────────

Item {
    id: fixture
    width:  1280
    height: 800

    // The staged logos, as the absolute paths a session entry's Icon= holds.
    function iconPath(file) {
        return Qt.resolvedUrl("icons/" + file).toString().replace(/^file:\/\//, "")
    }

    QtObject {
        id: stubTheme
        readonly property string fontFamily: "DejaVu Sans"
        readonly property color background: "#1a282a"
        readonly property color text:       "#cdd6f4"
        readonly property color subtext:    "#94e2d5"
        readonly property color border:     "#ffffff"
        readonly property color errorColor: "#ff5c5c"
        readonly property color active:     "#a6d0f7"
        readonly property url   logoSource: ""
    }

    QtObject {
        id: stubCtx
        signal failed()

        property string username:  ""
        property string password:  ""
        property bool   checking:  false
        property bool   hasError:  false
        property string errorText: ""
        property string recoveryNotice: ""

        // Names of very different lengths, a logo that loads, no logo at all,
        // and a logo whose file is missing.
        property var sessions: [
            { id: "niri",     name: "niri",               exec: "a", icon: fixture.iconPath("niri.svg") },
            { id: "hyprland", name: "Hyprland",           exec: "b", icon: fixture.iconPath("hyprland.svg") },
            { id: "safe",     name: "Rime Safe Graphics", exec: "c", icon: "" },
            { id: "broken",   name: "A session whose logo is missing", exec: "d", icon: "/nonexistent/rime-test/logo.svg" }
        ]
        property int sessionIndex: 0
        readonly property var    currentSession: sessions[sessionIndex]
        readonly property string sessionName:    currentSession.name
        readonly property string sessionIcon:    currentSession.icon

        property string timeText: "09:41"
        property string dateText: "Friday, 12 September"
        readonly property url wallpaper: ""
        property string layoutName: "us"
        property var    layouts:    [ "us" ]

        function cycleSession(dir) {
            var n = sessions.length
            sessionIndex = ((sessionIndex + dir) % n + n) % n
        }
        function tryAuth()        {}
        function cycleLayout(dir) {}
    }

    GreetSurface {
        id: surface
        anchors.fill: parent
        theme: stubTheme
        ctx:   stubCtx
    }

    function walk(item, out) {
        if (!item || !item.children) return out
        for (var i = 0; i < item.children.length; i++) {
            out.push(item.children[i])
            walk(item.children[i], out)
        }
        return out
    }
    function named(objName) {
        var a = walk(surface, [])
        for (var i = 0; i < a.length; i++)
            if (a[i].objectName === objName) return a[i]
        return null
    }
    // An item's rectangle in the surface's coordinates.
    function box(it) {
        var p = it.mapToItem(surface, 0, 0)
        return { x: p.x, y: p.y, w: it.width, h: it.height }
    }

    TestCase {
        id: tc
        name: "greet-picker"
        when: windowShown

        property var icon:    null
        property var logo:    null
        property var generic: null
        property var label:   null
        property var unit:    null
        property var content: null
        property var prev:    null
        property var next:    null

        function init() {
            stubCtx.sessionIndex = 0
            icon    = fixture.named("greetSessionIcon")
            logo    = fixture.named("greetSessionLogo")
            generic = fixture.named("greetSessionGenericIcon")
            label   = fixture.named("greetSessionName")
            unit    = fixture.named("greetSessionUnit")
            content = fixture.named("greetSessionContent")
            prev    = fixture.named("greetSessionPrev")
            next    = fixture.named("greetSessionNext")
        }

        // Every lookup is checked first: an assertion whose subject vanished
        // would otherwise pass.
        function test_000_the_picker_parts_exist() {
            var parts = { greetSessionIcon: icon, greetSessionLogo: logo,
                          greetSessionGenericIcon: generic, greetSessionName: label,
                          greetSessionUnit: unit, greetSessionContent: content,
                          greetSessionPrev: prev, greetSessionNext: next }
            for (var k in parts)
                verify(parts[k] !== null, "no item named " + k)
        }

        function test_010_the_logo_is_left_of_the_name() {
            var i = fixture.box(icon), l = fixture.box(label)
            verify(i.x + i.w <= l.x - 2,
                   "the logo (x " + i.x + ", w " + i.w + ") does not end left of the name (x " + l.x + ")")
            // A consistent gap: the same for every session.
            var gaps = []
            for (var s = 0; s < stubCtx.sessions.length; s++) {
                stubCtx.sessionIndex = s
                var ii = fixture.box(icon), ll = fixture.box(label)
                gaps.push(ll.x - (ii.x + ii.w))
            }
            for (var g = 1; g < gaps.length; g++)
                compare(gaps[g], gaps[0], "the gap between logo and name differs between sessions: " + gaps)
        }

        function test_011_logo_size_and_vertical_centre_follow_the_capitals() {
            var cap = surface.sessionCapHeight
            verify(cap > 5, "the measured cap height is " + cap)
            compare(icon.width, icon.height, "the logo box is not square")
            // Read off the label itself, not recomputed from the surface's
            // formula: at 0.9 of the line or more the logo reads as a logo
            // beside the name, not a speck.
            verify(label.height > cap, "the name's line is " + label.height + " px")
            verify(icon.height >= 0.9 * label.height,
                   "logo " + icon.height + " px for a " + label.height + " px line (want at least " + (0.9 * label.height) + ")")
            verify(icon.height <= 1.25 * label.height,
                   "logo " + icon.height + " px towers over a " + label.height + " px line")
            // The capitals' vertical centre, in the surface's coordinates.
            var l = fixture.box(label), i = fixture.box(icon)
            var capMid = l.y + label.baselineOffset - cap / 2
            verify(Math.abs((i.y + i.h / 2) - capMid) <= 1,
                   "logo centre " + (i.y + i.h / 2) + ", capitals' centre " + capMid)
        }

        function test_012_logo_and_name_are_centred_together() {
            for (var s = 0; s < stubCtx.sessions.length; s++) {
                stubCtx.sessionIndex = s
                var i = fixture.box(icon), l = fixture.box(label), u = fixture.box(unit)
                var left = i.x, right = l.x + label.implicitWidth
                var mid = (left + right) / 2, unitMid = u.x + u.w / 2
                verify(Math.abs(mid - unitMid) <= 1,
                       stubCtx.sessionName + ": logo+name centred at " + mid + ", the picker at " + unitMid)
                verify(left >= u.x - 0.5 && right <= u.x + u.w + 0.5,
                       stubCtx.sessionName + ": logo+name [" + left + ", " + right
                       + "] spill out of the picker's box [" + u.x + ", " + (u.x + u.w) + "]")
            }
        }

        function test_013_arrows_do_not_move_between_sessions() {
            var p0 = fixture.box(prev), n0 = fixture.box(next), u0 = fixture.box(unit)
            for (var s = 1; s < stubCtx.sessions.length; s++) {
                stubCtx.sessionIndex = s
                var p = fixture.box(prev), n = fixture.box(next), u = fixture.box(unit)
                compare(p.x, p0.x, "the previous arrow moved for " + stubCtx.sessionName)
                compare(n.x, n0.x, "the next arrow moved for " + stubCtx.sessionName)
                compare(u.w, u0.w, "the picker's box changed width for " + stubCtx.sessionName)
            }
        }

        // The picker's row is as tall as its arrows, so a logo the height of
        // the name changes nothing above it: the row keeps its bottom margin
        // and its height, and the logo stays inside it.
        function test_014_the_logo_moves_nothing_else() {
            var row = unit.parent
            compare(row.height, Math.max(prev.height, next.height),
                    "the picker row is " + row.height + " px, taller than its arrows: everything centred on it moves")
            compare(surface.height - (row.mapToItem(surface, 0, 0).y + row.height), 40,
                    "the picker row left its 40 px bottom margin")
            var i = fixture.box(icon), r = fixture.box(row)
            verify(i.y >= r.y && i.y + i.h <= r.y + r.h,
                   "the logo [" + i.y + ", " + (i.y + i.h) + "] spills out of the row [" + r.y + ", " + (r.y + r.h) + "]")
        }

        // Set the index and read back in the SAME turn of the event loop: the
        // logo is loaded synchronously, so a frame drawn now has the new name
        // and the new logo, never the new name beside an empty box.
        function test_020_name_and_logo_change_together() {
            stubCtx.sessionIndex = 0
            compare(label.text, "niri")
            compare(logo.status, Image.Ready, "niri's logo did not load")
            verify(logo.source.toString().indexOf("niri.svg") >= 0, "logo source " + logo.source)
            compare(surface.sessionIconState, "ready")

            stubCtx.cycleSession(1)
            compare(label.text, "Hyprland")
            verify(logo.source.toString().indexOf("hyprland.svg") >= 0,
                   "after cycling, the name is Hyprland but the logo is " + logo.source)
            compare(logo.status, Image.Ready, "Hyprland's logo was not ready in the same turn as its name")
            verify(logo.visible && !generic.visible, "Hyprland: the logo is not the one shown")
            // Rasterised at the box's size; Qt multiplies an SVG's sourceSize
            // by the output's scale factor, so that is device pixels on HiDPI.
            // Any other size is resampled, and without mipmaps a downscale
            // aliases.
            compare(logo.sourceSize.width, icon.width, "the logo is rasterised at a size other than its box")
            compare(logo.sourceSize.height, icon.height, "the logo is rasterised at a size other than its box")
            verify(logo.smooth && !logo.mipmap, "the logo is not drawn smooth with mipmaps off")
        }

        function test_021_no_logo_gets_the_generic_icon() {
            stubCtx.sessionIndex = 2
            compare(label.text, "Rime Safe Graphics")
            compare(surface.sessionIconState, "generic")
            verify(generic.visible, "a session with no Icon= shows no icon at all")
            verify(!logo.visible, "a session with no Icon= still shows the previous logo")
            compare(icon.width, surface.sessionIconSize, "the icon box was not reserved")
        }

        function test_022_a_logo_that_does_not_load_gets_the_generic_icon() {
            stubCtx.sessionIndex = 3
            compare(label.text, "A session whose logo is missing")
            compare(logo.status, Image.Error)
            compare(surface.sessionIconState, "error")
            verify(generic.visible, "a missing logo file leaves a gap")
        }

        function test_030_the_logo_is_decoration() {
            verify(icon.Accessible.ignored, "the logo is exposed to a screen reader as an object of its own")
            verify(label.Accessible.name.indexOf(stubCtx.sessionName) >= 0,
                   "the announced name is '" + label.Accessible.name + "'")
        }
    }
}
