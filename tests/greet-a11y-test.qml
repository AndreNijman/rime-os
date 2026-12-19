import QtQuick
import QtTest
// The shipped files/desktop/rime-greet/power.js, staged beside this file:
// the rules GreetContext applies to the power menu, tested as shipped.
import "power.js" as Power

// ─────────────────────────────────────────────────────────────────────────────
//  greet-a11y-test.qml — what a screen reader and a keyboard-only user actually
//  get from the login screen (roadmap P2-003 "accessible login", and the
//  greeter half of P2-004's "keyboard layout before password").
//
//  Run via tests/test-rime-greet-a11y.sh, which stages the SHIPPED
//  files/desktop/rime-greet/GreetSurface.qml next to theme and ctx stubs and
//  hands this file to qmltestrunner on the offscreen platform. The surface
//  under test is the shipped file byte for byte; only the palette it paints
//  with and the auth backend it talks to are fakes, and no assertion here looks
//  at a colour or authenticates anything.
//
//  ── Why this is not a grep ──────────────────────────────────────────────────
//
//  "Does the greeter have accessible names" can be answered by grepping for
//  `Accessible.name`, and that answer is worth nothing: the property can be
//  present and bound to an empty string, present on a wrapper the screen reader
//  never reaches, or present on four of six controls. So every assertion in
//  here READS THE LIVE OBJECT — `item.Accessible.name` resolved on a walked
//  instance, which is the same attached object QAccessible publishes to AT-SPI
//  — and every focus assertion POSTS A REAL Qt.Key_Tab through the window's
//  delivery agent rather than reading `KeyNavigation.tab` out of the source.
//
//  A worked example of the difference: `KeyNavigation.tab: passwordInput` on
//  the username field looks like a complete Tab chain in the source. Pressing
//  Tab shows it is a two-element ring — the session picker, which is a pair of
//  Text items with MouseArea children, is not in it at all, so a keyboard-only
//  user cannot reach the control that chooses which desktop they log into.
//
//  ── Finding controls ────────────────────────────────────────────────────────
//
//  By objectName, never by label text or by shape. A lookup that finds the
//  password field by `echoMode === TextInput.Password` stops finding it the day
//  someone changes the echo mode, and an assertion whose subject has vanished
//  passes instead of failing. Every lookup here is therefore checked for a hit
//  first — `verify(it !== null)` — and the Tab-chain assertions compare against
//  an expected ORDERED LIST whose length is itself asserted, so deleting a
//  control shortens the chain and fails rather than quietly narrowing the test.
// ─────────────────────────────────────────────────────────────────────────────

Item {
    id: fixture
    width:  1280
    height: 800

    // ── The fakes ────────────────────────────────────────────────────────────
    // Only what GreetSurface.qml reads. Kept minimal on purpose: a stub that
    // grows members the surface does not use is a stub nobody can check against
    // the real GreetContext.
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
        // The real GreetContext carries this (roadmap P2-018); the stub must
        // too, or the surface's status line binds against undefined and this
        // fixture stops testing the thing it is named for. It did: the notice
        // shipped tested against "" rather than for truth, `undefined !== ""`
        // is TRUE, and test_041 went red with the line rendering undefined.
        property string recoveryNotice: ""

        property var    sessions:    [ { id: "rime-labwc", name: "Rime Desktop", exec: "x" },
                                       { id: "rime-gaming", name: "Rime Gaming", exec: "y" } ]
        property int    sessionIndex: 0
        readonly property string sessionName: sessions[sessionIndex].name

        property string timeText: "09:41"
        property string dateText: "Friday, 12 September"
        readonly property url wallpaper: ""

        // The keyboard layout the session came up on. Read by the surface's
        // layout indicator; the fixture drives it to prove the indicator is
        // bound to the context rather than to a literal.
        property string layoutName:   "us"
        property var    layouts:      [ "us" ]

        property int cycleCount:  0
        property int authCount:   0
        property int layoutCycles: 0

        function cycleSession(dir) { cycleCount++ }
        function tryAuth()         { authCount++ }
        function cycleLayout(dir)  { layoutCycles++ }

        // The power menu (GreetContext "The power key at the login screen").
        // powerKeyHeld stands for logind having granted the greeter its
        // handle-power-key lock; the real context opens the menu only then.
        // powerAction goes through the shipped power.js exactly as
        // GreetContext's does; powerActions records what would have reached
        // systemctl.
        property bool   powerKeyHeld:  true
        property bool   powerMenuOpen: false
        property var    powerActions:  []
        property int    powerSurfaces: 0
        function openPowerMenu()  { if (powerKeyHeld) powerMenuOpen = true }
        function closePowerMenu() { powerMenuOpen = false }
        function powerAction(choice) {
            var v = Power.actionFor(powerMenuOpen, choice)
            powerMenuOpen = false
            if (v !== "") powerActions = powerActions.concat([v])
        }
        function surfaceShown() { powerSurfaces++ }
        function surfaceGone()  { powerSurfaces-- }
    }

    // ── Premise probes ───────────────────────────────────────────────────────
    // Not part of the greeter. These pin the Qt behaviour the assertions below
    // are built on, so that if a future Qt changes it this suite says so
    // instead of quietly asserting something that stopped being true.
    TextInput {
        id: probePlain
        visible: false
        Accessible.role: Accessible.EditableText
        Accessible.name: "probe-name"
        Accessible.description: "probe-desc"
    }
    TextInput {
        id: probePassword
        visible: false
        Accessible.role: Accessible.EditableText
        Accessible.name: "probe-name"
        Accessible.description: "probe-desc"
        Accessible.passwordEdit: true
    }

    // ── The surface under test: the shipped file ─────────────────────────────
    // Declared, not Loader'd: `theme` and `ctx` are `required property`, and a
    // required property can only be supplied at creation. A Loader would have
    // to assign them in onLoaded, which is too late and fails the component.
    GreetSurface {
        id: surface
        anchors.fill: parent
        theme: stubTheme
        ctx:   stubCtx
    }

    // ── Tree helpers ─────────────────────────────────────────────────────────
    function walk(item, out) {
        if (!item || !item.children) return out
        for (var i = 0; i < item.children.length; i++) {
            var c = item.children[i]
            out.push(c)
            walk(c, out)
        }
        return out
    }

    function all() { return walk(surface, []) }

    function named(objName) {
        var a = all()
        for (var i = 0; i < a.length; i++)
            if (a[i].objectName === objName) return a[i]
        return null
    }

    // Every item carrying a non-empty objectName, in tree order.
    function namedItems() {
        var a = all(), out = []
        for (var i = 0; i < a.length; i++)
            if (a[i].objectName && a[i].objectName.length > 0) out.push(a[i])
        return out
    }

    // The item that actually holds focus: activeFocus is true all the way up
    // the ancestor chain, so the focus OWNER is the deepest such item.
    function focusedItem() {
        var a = all(), deepest = null
        for (var i = 0; i < a.length; i++) {
            var c = a[i]
            if (!c.activeFocus) continue
            var childHasIt = false
            for (var j = 0; j < c.children.length; j++)
                if (c.children[j].activeFocus) { childHasIt = true; break }
            if (!childHasIt) deepest = c
        }
        return deepest
    }

    function focusedName() {
        var f = focusedItem()
        return f ? (f.objectName || "<unnamed>") : "<none>"
    }

    TestCase {
        id: tc
        name: "greet-a11y"
        when: windowShown

        // ── 000: the fixture is real ─────────────────────────────────────────
        // TestCase sets visible:false on itself, so a surface parented to the
        // TestCase would be invisible, fail hit-testing and receive no key
        // event — and every "focus moved" assertion would then be a vacuous
        // pass. The surface is a sibling here, and this proves it.
        function test_000_fixture_is_live() {
            verify(surface !== null,
                   "GreetSurface.qml did not load; every assertion below would be vacuous")
            verify(surface.visible, "the surface is not visible")
            verify(fixture.all().length > 20,
                   "only " + fixture.all().length + " items in the surface tree")
        }

        // The two text fields are the subject of most of what follows. If the
        // surface ever stops having exactly two, the suite must fail rather
        // than silently assert over whatever is left.
        function test_001_two_text_fields() {
            var a = fixture.all(), inputs = 0
            for (var i = 0; i < a.length; i++)
                if (a[i] instanceof TextInput) inputs++
            compare(inputs, 2, "expected exactly two TextInput fields in the greeter")
        }

        // ── Accessible names: what a screen reader announces ─────────────────
        function test_010_username_has_accessible_name() {
            var it = fixture.named("greetUsernameField")
            verify(it !== null, "no item named greetUsernameField")
            verify(it.Accessible.name.length > 0,
                   "the username field has no accessible name; a screen reader announces an unlabelled edit box")
        }

        // ── The premise, pinned ──────────────────────────────────────────────
        //
        // Qt makes `Accessible.name` and `Accessible.passwordEdit` mutually
        // exclusive. From qquickaccessibleattached_p.h:91-93 —
        //
        //     QString name() const {
        //         if (m_state.passwordEdit)
        //             return QString();
        //
        // — so an item flagged as a password edit reports NO accessible name at
        // all, whatever the QML says. `description()` (same header, :111) has no
        // such guard.
        //
        // That is why the password field below is asserted on its DESCRIPTION
        // rather than its name. Without this probe that assertion looks like a
        // sloppy choice; with it, it is the only choice Qt leaves, and the day
        // Qt changes its mind this test fails and the greeter can go back to
        // carrying the label where it belongs.
        function test_002_qt_suppresses_name_for_password_edits() {
            compare(probePlain.Accessible.name, "probe-name",
                    "a plain editable text reports the name it was given")
            compare(probePassword.Accessible.name, "",
                    "Qt no longer suppresses the accessible name of a password edit — " +
                    "move the greeter's label back from description to name")
            compare(probePassword.Accessible.description, "probe-desc",
                    "description is suppressed too; the password field has no label at all")
        }

        // Given the above, this is what a reader can actually be told about the
        // field. Asserted on content, not merely on non-emptiness: a
        // description that says nothing about what the field is would satisfy a
        // length check and help nobody.
        function test_011_password_is_identified_to_a_reader() {
            var it = fixture.named("greetPasswordField")
            verify(it !== null, "no item named greetPasswordField")
            verify(it.Accessible.description.toLowerCase().indexOf("password") >= 0,
                   "the password field's accessible description is '" +
                   it.Accessible.description + "', which does not say it is the password")
        }

        // A role of NoRole (0) is what an item with no declared role reports,
        // and it is the difference between "edit box, Password" and an
        // anonymous element the reader skips.
        function test_012_fields_declare_roles() {
            var u = fixture.named("greetUsernameField")
            var p = fixture.named("greetPasswordField")
            verify(u !== null && p !== null, "a named field is missing")
            compare(u.Accessible.role, Accessible.EditableText,
                    "username field role")
            compare(p.Accessible.role, Accessible.EditableText,
                    "password field role")
        }

        // Without this a reader announces the masked bullets as the value.
        function test_013_password_is_marked_a_password() {
            var p = fixture.named("greetPasswordField")
            verify(p !== null, "no item named greetPasswordField")
            verify(p.Accessible.passwordEdit,
                   "the password field is not flagged as a password edit")
        }

        // The session picker decides which desktop the login starts. It is a
        // control, so it has to announce itself as one.
        function test_014_session_controls_have_names() {
            var names = ["greetSessionPrev", "greetSessionNext"]
            for (var i = 0; i < names.length; i++) {
                var it = fixture.named(names[i])
                verify(it !== null, "no item named " + names[i])
                verify(it.Accessible.name.length > 0,
                       names[i] + " has no accessible name")
                compare(it.Accessible.role, Accessible.Button, names[i] + " role")
            }
        }

        // The session NAME is the only thing that says which desktop is
        // selected. Unannounced, the two buttons change something invisible.
        function test_015_session_name_is_announced() {
            var it = fixture.named("greetSessionName")
            verify(it !== null, "no item named greetSessionName")
            verify(it.Accessible.name.indexOf(stubCtx.sessionName) >= 0,
                   "the announced session name does not contain '" + stubCtx.sessionName +
                   "'; got '" + it.Accessible.name + "'")
        }

        // ── Keyboard-only login: the real Tab chain ──────────────────────────
        // Pressed, not read off KeyNavigation. Each press is followed by a
        // read of who actually holds focus.
        function tabChain(steps) {
            var seen = []
            for (var i = 0; i < steps; i++) {
                seen.push(fixture.focusedName())
                keyClick(Qt.Key_Tab)
            }
            return seen
        }

        function test_020_every_control_is_reachable_by_tab() {
            // Start from a known place rather than from whatever focusInitial()
            // left behind, so the chain is a property of the surface and not of
            // the order the tests happened to run in.
            var u = fixture.named("greetUsernameField")
            verify(u !== null, "no item named greetUsernameField")
            u.forceActiveFocus()

            var chain = tc.tabChain(5)

            // The expected ring, in order. Asserted as a whole: a control that
            // is dropped shortens the ring and fails here, and one that is
            // inserted in the wrong place fails here too.
            //
            // The layout indicator sits between the username and the password
            // on purpose — see test_032. That ordering is the focus-order half
            // of "keyboard layout before password".
            var want = ["greetUsernameField", "greetLayoutButton",
                        "greetPasswordField", "greetSessionPrev", "greetSessionNext"]
            compare(chain.length, want.length, "tab chain length")
            for (var i = 0; i < want.length; i++)
                compare(chain[i], want[i], "tab stop " + i)
        }

        // The ring walk above is driven by explicit KeyNavigation links, and
        // Qt honours those even for an item whose activeFocusOnTab is false —
        // so the walk alone cannot tell whether these are really tab stops.
        // Flipping that flag on a control was a mutation this suite SURVIVED
        // until this assertion existed. Read off the live objects, not the
        // source.
        function test_023_every_ring_member_is_a_tab_stop() {
            var names = ["greetUsernameField", "greetLayoutButton",
                         "greetPasswordField", "greetSessionPrev", "greetSessionNext"]
            for (var i = 0; i < names.length; i++) {
                var it = fixture.named(names[i])
                verify(it !== null, "no item named " + names[i])
                verify(it.activeFocusOnTab,
                       names[i] + " is reachable only through an explicit " +
                       "KeyNavigation link, not as a tab stop of its own")
            }
        }

        function test_021_tab_ring_closes() {
            var u = fixture.named("greetUsernameField")
            verify(u !== null, "no item named greetUsernameField")
            u.forceActiveFocus()
            for (var i = 0; i < 5; i++) keyClick(Qt.Key_Tab)
            compare(fixture.focusedName(), "greetUsernameField",
                    "five tabs from the username field must come back to it")
        }

        // A control that takes focus and does nothing on Space or Enter is not
        // keyboard-operable, however well it is labelled.
        function test_022_session_buttons_operate_from_the_keyboard() {
            var next = fixture.named("greetSessionNext")
            verify(next !== null, "no item named greetSessionNext")
            var before = stubCtx.cycleCount
            next.forceActiveFocus()
            keyClick(Qt.Key_Space)
            compare(stubCtx.cycleCount, before + 1,
                    "Space on the focused session-next button did not cycle the session")
        }

        // ── The keyboard layout, before the password is typed (P2-004) ───────
        // A user on AZERTY whose password contains a symbol cannot type it on a
        // US map, and the login screen is where that is discovered. So the
        // layout has to be VISIBLE before the password field is used, and
        // readable by a screen reader.
        function test_030_layout_indicator_exists_and_is_visible() {
            var it = fixture.named("greetLayoutButton")
            verify(it !== null, "no item named greetLayoutButton")
            verify(it.visible, "the layout indicator is not visible")
        }

        // Bound to the context, not to a literal: drive the context and the
        // indicator has to follow, which a hardcoded "us" cannot do.
        function test_031_layout_indicator_follows_the_session() {
            var it = fixture.named("greetLayoutButton")
            verify(it !== null, "no item named greetLayoutButton")
            stubCtx.layoutName = "fr"
            verify(it.Accessible.name.toLowerCase().indexOf("fr") >= 0,
                   "the layout indicator still announces '" + it.Accessible.name +
                   "' after the session layout became fr")
            stubCtx.layoutName = "us"
        }

        // It must come before the password field on screen. "Before" is a
        // position, and this reads the mapped geometry rather than the source
        // order, because a Column reorders nothing but an anchor can.
        function test_032_layout_is_above_the_password_field() {
            var lay = fixture.named("greetLayoutButton")
            var pw  = fixture.named("greetPasswordField")
            verify(lay !== null && pw !== null, "a named control is missing")
            var lp = lay.mapToItem(surface, 0, 0)
            var pp = pw.mapToItem(surface, 0, 0)
            verify(lp.y < pp.y,
                   "the layout indicator sits at y=" + lp.y +
                   ", below the password field at y=" + pp.y)
        }

        // With more than one layout configured it has to be switchable without
        // a mouse — and a single-layout machine must not offer a switch that
        // does nothing.
        function test_033_layout_switches_from_the_keyboard() {
            var it = fixture.named("greetLayoutButton")
            verify(it !== null, "no item named greetLayoutButton")
            stubCtx.layouts = ["us", "fr"]
            var before = stubCtx.layoutCycles
            it.forceActiveFocus()
            keyClick(Qt.Key_Space)
            compare(stubCtx.layoutCycles, before + 1,
                    "Space on the focused layout indicator did not cycle the layout")
        }

        // The other half of the same claim: a machine with one layout must not
        // offer a switch that does nothing. Without this assertion the
        // indicator could satisfy test_033 by cycling unconditionally, and a
        // single-layout user would press Space on a control that answers by
        // changing nothing — which is the failure mode the surface's own
        // comment says it exists to avoid.
        function test_034_single_layout_offers_no_switch() {
            var it = fixture.named("greetLayoutButton")
            verify(it !== null, "no item named greetLayoutButton")
            stubCtx.layouts = ["us"]
            var before = stubCtx.layoutCycles
            it.forceActiveFocus()
            keyClick(Qt.Key_Space)
            compare(stubCtx.layoutCycles, before,
                    "Space cycled the layout on a machine with only one configured")
        }

        // ── Status: the things the surface says only in colour or in glyphs ──
        // Caps Lock on and a failed attempt are both announced today by a
        // shake, a border colour and a Nerd Font glyph. None of the three
        // reaches a screen reader.
        function test_040_error_text_is_announced() {
            var it = fixture.named("greetStatusLine")
            verify(it !== null, "no item named greetStatusLine")
            stubCtx.errorText = "Authentication failed"
            stubCtx.hasError  = true
            verify(it.Accessible.name.indexOf("Authentication failed") >= 0,
                   "the status line announces '" + it.Accessible.name +
                   "' while the context is reporting an error")
            compare(it.Accessible.role, Accessible.AlertMessage,
                    "the status line must be an alert, or a reader will not interrupt for it")
            stubCtx.hasError  = false
            stubCtx.errorText = ""
        }

        function test_041_caps_lock_is_announced() {
            var pw = fixture.named("greetPasswordField")
            var st = fixture.named("greetStatusLine")
            verify(pw !== null && st !== null, "a named control is missing")
            pw.forceActiveFocus()
            // A capital typed with no Shift is the surface's own caps-lock
            // heuristic; this drives it exactly as a user would.
            keyClick("A")
            verify(st.Accessible.name.toLowerCase().indexOf("caps") >= 0,
                   "caps lock is on and the status line announces '" +
                   st.Accessible.name + "'")
            keyClick(Qt.Key_Escape)
        }

        // The recovery notice (roadmap P2-018) is the only thing on this screen
        // that explains why the session picker moved by itself. It is announced
        // on the same terms as the other two: through Accessible.name, WITHOUT
        // the Nerd Font glyph the visible text carries, because a reader handed
        // a private-use codepoint spells it out or says nothing at all.
        function test_042_recovery_notice_is_announced() {
            var st = fixture.named("greetStatusLine")
            verify(st !== null, "no item named greetStatusLine")
            stubCtx.recoveryNotice = "Your desktop did not start — Rime Safe Graphics selected"
            verify(st.Accessible.name.indexOf("Rime Safe Graphics") >= 0,
                   "a recovery session was preselected and the status line announces '" +
                   st.Accessible.name + "'")
            verify(st.Accessible.name.indexOf("\uf0026") < 0,
                   "the accessible name carries the alert glyph: '" + st.Accessible.name + "'")
            compare(st.Accessible.role, Accessible.AlertMessage,
                    "the notice must be an alert, or a reader will not interrupt for it")
            // An auth error is about the keystroke the user just made, so it
            // outranks a notice about something that happened before they sat
            // down. Both are set here; the error must be the one announced.
            stubCtx.errorText = "Authentication failed"
            stubCtx.hasError  = true
            verify(st.Accessible.name.indexOf("Authentication failed") >= 0,
                   "an auth error must outrank the recovery notice, but the line says '" +
                   st.Accessible.name + "'")
            stubCtx.hasError       = false
            stubCtx.errorText      = ""
            stubCtx.recoveryNotice = ""
        }

        // ── The power key: a menu, never an action ───────────────────────────
        // The key is PRESSED (Qt.Key_PowerOff, what XF86PowerOff maps to) from
        // the field that has focus, so these go through the surface's own key
        // handling and not through a call into the context.
        function openFrom(field) {
            stubCtx.powerKeyHeld  = true
            stubCtx.powerMenuOpen = false
            stubCtx.powerActions  = []
            surface.typedRecently = false  // nothing typed recently, unless a test types
            var f = fixture.named(field)
            verify(f !== null, "no item named " + field)
            f.forceActiveFocus()
            keyClick(Qt.Key_PowerOff)
        }
        function openFromPassword() { tc.openFrom("greetPasswordField") }
        // Past the guard a fresh open sets on Enter and Space (GreetSurface
        // powerGuardMs), read from the shipped surface rather than repeated here.
        function waitArmed() { wait(surface.powerGuardMs + 150) }

        function test_050_power_key_opens_the_menu_on_cancel() {
            tc.openFromPassword()
            verify(stubCtx.powerMenuOpen, "the power key did not open the power menu")
            var menu = fixture.named("greetPowerMenu")
            verify(menu !== null && menu.visible, "the power menu is not on screen")
            compare(fixture.focusedName(), "greetPowerCancel",
                    "the menu must open with Cancel focused, never Shut Down")
            compare(stubCtx.powerActions.length, 0, "opening the menu did something to the machine")
            keyClick(Qt.Key_Escape)
        }

        function test_051_menu_is_announced() {
            tc.openFromPassword()
            var card = fixture.named("greetPowerCard")
            verify(card !== null, "no item named greetPowerCard")
            compare(card.Accessible.role, Accessible.Dialog, "the power menu must be a dialog to a reader")
            compare(card.Accessible.name, "Power options")
            var want = [["greetPowerSuspend", "Suspend"], ["greetPowerRestart", "Restart"],
                        ["greetPowerShutdown", "Shut Down"], ["greetPowerCancel", "Cancel"]]
            for (var i = 0; i < want.length; i++) {
                var it = fixture.named(want[i][0])
                verify(it !== null, "no item named " + want[i][0])
                compare(it.Accessible.role, Accessible.Button, want[i][0] + " role")
                compare(it.Accessible.name, want[i][1], want[i][0] + " name")
                verify(it.activeFocusOnTab, want[i][0] + " is not a tab stop")
            }
            keyClick(Qt.Key_Escape)
        }

        // Escape puts focus where the surface puts it on arrival: the password
        // field for a known user, even when the menu was opened from the
        // username field, and the username field when there is none.
        function test_052_escape_closes_and_gives_focus_back() {
            stubCtx.username = "rime"
            tc.openFromPassword()
            keyClick(Qt.Key_Escape)
            verify(!stubCtx.powerMenuOpen, "Escape did not close the power menu")
            verify(!fixture.named("greetPowerMenu").visible, "the menu is still on screen")
            compare(fixture.focusedName(), "greetPasswordField",
                    "focus did not come back to the password field")
            compare(stubCtx.powerActions.length, 0, "Escape did something to the machine")

            tc.openFrom("greetUsernameField")
            keyClick(Qt.Key_Escape)
            compare(fixture.focusedName(), "greetPasswordField",
                    "Escape put focus back in the username field of a known user")

            stubCtx.username = ""
            tc.openFromPassword()
            keyClick(Qt.Key_Escape)
            compare(fixture.focusedName(), "greetUsernameField",
                    "with no username, focus did not come back to the username field")
        }

        // Someone typing blind into a menu they did not mean to open: a letter
        // closes it and does not reach the password field behind it, so the
        // rest of the typing dismisses the menu instead of moving through it.
        // A second press of the power key does nothing at all.
        function test_053_printable_key_closes_and_is_not_passed_on() {
            tc.openFromPassword()
            var pw = fixture.named("greetPasswordField")
            var before = pw.text
            keyClick("x")
            verify(!stubCtx.powerMenuOpen, "a letter typed into the open menu did not close it")
            compare(pw.text, before, "a letter typed into the open menu reached the password field")
            compare(stubCtx.powerActions.length, 0, "a letter did something to the machine")

            tc.openFromPassword()
            fixture.named("greetPowerShutdown").forceActiveFocus()
            tc.waitArmed()
            keyClick(Qt.Key_PowerOff)
            compare(stubCtx.powerActions.length, 0,
                    "a second power key press activated the focused button")
            verify(stubCtx.powerMenuOpen, "a second power key press closed the menu")
            keyClick(Qt.Key_Escape)
        }

        function test_054_arrows_and_enter_choose() {
            tc.openFromPassword()
            tc.waitArmed()
            keyClick(Qt.Key_Up)
            compare(fixture.focusedName(), "greetPowerShutdown", "Up from Cancel")
            keyClick(Qt.Key_Return)
            compare(stubCtx.powerActions.join(","), "poweroff", "Enter on Shut Down")
            verify(!stubCtx.powerMenuOpen, "the menu stayed open after a choice")

            tc.openFromPassword()
            tc.waitArmed()
            keyClick(Qt.Key_Up); keyClick(Qt.Key_Up); keyClick(Qt.Key_Up)
            compare(fixture.focusedName(), "greetPowerSuspend", "three Ups from Cancel")
            keyClick(Qt.Key_Space)
            compare(stubCtx.powerActions.join(","), "suspend", "Space on Suspend")

            tc.openFromPassword()
            keyClick(Qt.Key_Return)
            compare(stubCtx.powerActions.length, 0, "Enter on the default (Cancel) did something")
            verify(!stubCtx.powerMenuOpen, "Enter on Cancel did not close the menu")
        }

        function test_055_tab_ring_inside_the_menu() {
            tc.openFromPassword()
            var chain = tc.tabChain(5)
            var want = ["greetPowerCancel", "greetPowerSuspend", "greetPowerRestart",
                        "greetPowerShutdown", "greetPowerCancel"]
            compare(chain.length, want.length, "tab chain length")
            for (var i = 0; i < want.length; i++)
                compare(chain[i], want[i], "menu tab stop " + i)
            keyClick(Qt.Key_Escape)
        }

        // A screen reader presses a button through its accessible press action,
        // and Qt keeps the closed menu's buttons on the bus. Pressed while the
        // menu is closed, Shut Down must do nothing; pressed while it is open,
        // Suspend does what it says.
        // Two layers, each checked on its own: the button does not fire while
        // hidden (the spy), and the context's rule refuses a closed menu
        // (power.js actionFor, test_061).
        SignalSpy { id: shutdownChosen; signalName: "chosen" }
        function test_056_press_action_only_while_open() {
            stubCtx.powerMenuOpen = false
            stubCtx.powerActions  = []
            var sd = fixture.named("greetPowerShutdown")
            verify(sd !== null, "no item named greetPowerShutdown")
            shutdownChosen.target = sd
            shutdownChosen.clear()
            sd.Accessible.pressAction()
            compare(shutdownChosen.count, 0, "a closed menu's Shut Down fired on a press action")
            compare(stubCtx.powerActions.length, 0, "a closed menu's Shut Down acted on a press action")

            tc.openFromPassword()
            fixture.named("greetPowerSuspend").Accessible.pressAction()
            compare(stubCtx.powerActions.join(","), "suspend", "the open menu's Suspend did not act")
        }

        // Up and Down stop at the ends of the list: Down from Cancel does not
        // come round to Suspend, Up from Suspend does not come round to Cancel.
        function test_057_arrows_do_not_wrap() {
            tc.openFromPassword()
            keyClick(Qt.Key_Down)
            compare(fixture.focusedName(), "greetPowerCancel", "Down from Cancel (the last) moved")
            keyClick(Qt.Key_Up); keyClick(Qt.Key_Up); keyClick(Qt.Key_Up)
            compare(fixture.focusedName(), "greetPowerSuspend", "three Ups from Cancel")
            keyClick(Qt.Key_Up)
            compare(fixture.focusedName(), "greetPowerSuspend", "Up from Suspend (the first) moved")
            verify(stubCtx.powerMenuOpen, "an arrow closed the menu")
            compare(stubCtx.powerActions.length, 0, "an arrow did something to the machine")
            keyClick(Qt.Key_Escape)
        }

        // Tab then Enter straight after the menu opens (the `<Tab>...<Enter>` of
        // a login typed blind) does nothing; the same keys once the guard has
        // passed are a choice.
        function test_058_tab_enter_inside_the_guard_does_nothing() {
            tc.openFromPassword()
            keyClick(Qt.Key_Tab)
            compare(fixture.focusedName(), "greetPowerSuspend", "Tab from Cancel")
            keyClick(Qt.Key_Return)
            keyClick(Qt.Key_Space)
            compare(stubCtx.powerActions.length, 0, "Tab+Enter just after the menu opened suspended")
            verify(stubCtx.powerMenuOpen, "Tab+Enter inside the guard closed the menu")

            tc.waitArmed()
            keyClick(Qt.Key_Return)
            compare(stubCtx.powerActions.join(","), "suspend", "Enter on Suspend after the guard")
        }

        // Text typed just before the press stretches the guard to
        // powerTypingGuardMs: past the short guard, Enter still does nothing.
        function test_059_typing_just_before_stretches_the_guard() {
            stubCtx.username = "rime"
            var pw = fixture.named("greetPasswordField")
            pw.forceActiveFocus()
            pw.text = ""
            keyClick("a")
            compare(pw.text, "a", "the fixture did not type into the password field")
            stubCtx.powerMenuOpen = false
            stubCtx.powerActions  = []
            keyClick(Qt.Key_PowerOff)
            verify(stubCtx.powerMenuOpen, "the power key did not open the menu")
            tc.waitArmed()
            keyClick(Qt.Key_Tab)
            keyClick(Qt.Key_Return)
            compare(stubCtx.powerActions.length, 0,
                    "Enter " + (surface.powerGuardMs + 150) + " ms after a press made mid-typing suspended")
            verify(stubCtx.powerMenuOpen, "Enter inside the typing guard closed the menu")

            wait(surface.powerTypingGuardMs)
            keyClick(Qt.Key_Return)
            compare(stubCtx.powerActions.join(","), "suspend", "Enter on Suspend after the typing guard")
            pw.text = ""
        }

        // A screen plugged in while the menu is open: its new surface joins
        // the menu on Cancel instead of putting focus in its password field.
        // Each surface also registers with the context, which holds logind's
        // lock only while one exists (power.js lockWanted, test_061).
        function test_060_a_surface_created_while_the_menu_is_open_joins_it() {
            compare(stubCtx.powerSurfaces, 1, "the fixture's surface did not register with the context")
            stubCtx.username = "rime"
            tc.openFromPassword()
            var comp = Qt.createComponent("GreetSurface.qml")
            compare(comp.status, Component.Ready, comp.errorString())
            var second = comp.createObject(fixture, { theme: stubTheme, ctx: stubCtx,
                                                      width: 640, height: 400 })
            verify(second !== null, "the second surface was not created")
            compare(stubCtx.powerSurfaces, 2, "the second surface did not register")
            var items = fixture.walk(second, [])
            var cancel = null, pw = null, menu = null
            for (var i = 0; i < items.length; i++) {
                if (items[i].objectName === "greetPowerCancel")   cancel = items[i]
                if (items[i].objectName === "greetPasswordField") pw     = items[i]
                if (items[i].objectName === "greetPowerMenu")     menu   = items[i]
            }
            verify(cancel !== null && pw !== null && menu !== null, "the second surface's parts")
            verify(menu.visible, "the second surface does not show the open menu")
            verify(cancel.activeFocus, "the second surface did not put focus on its Cancel")
            verify(!pw.activeFocus, "the second surface put focus in its password field under the menu")
            second.destroy()
            tryCompare(stubCtx, "powerSurfaces", 1, 2000, "the second surface did not unregister when it went away")
            keyClick(Qt.Key_Escape)
            stubCtx.powerMenuOpen = false
        }

        // Someone halfway through typing their USERNAME brushes the power key
        // and types on: the letter that lands on the menu closes it and is
        // swallowed (the menu going away is the sign), and the rest of the name
        // goes into the username field, not hidden into the password field.
        function test_062_typing_a_username_on_through_the_menu() {
            stubCtx.username = ""
            var un = fixture.named("greetUsernameField")
            var pw = fixture.named("greetPasswordField")
            verify(un !== null && pw !== null, "the login fields")
            un.forceActiveFocus()
            un.text = ""
            pw.text = ""
            keyClick("a"); keyClick("n")
            compare(un.text, "an", "the fixture did not type into the username field")
            stubCtx.powerMenuOpen = false
            stubCtx.powerActions  = []
            keyClick(Qt.Key_PowerOff)
            verify(stubCtx.powerMenuOpen, "the power key did not open the menu")
            // A capital: Shift goes down on its own first, and is not a
            // navigation key.
            keyPress(Qt.Key_Shift)
            keyClick(Qt.Key_D, Qt.ShiftModifier)
            keyRelease(Qt.Key_Shift)
            verify(!stubCtx.powerMenuOpen, "a letter typed into the open menu did not close it")
            compare(fixture.focusedName(), "greetUsernameField",
                    "focus did not go back to the username field it was typed in")
            keyClick("r"); keyClick("e")
            compare(un.text, "anre", "the rest of the name did not reach the username field")
            compare(pw.text, "", "the rest of the name was typed into the hidden password field")
            compare(stubCtx.powerActions.length, 0, "typing did something to the machine")
            un.text = ""
        }

        // The username typed, then the power key brushed, then what is typed
        // next: returns the fields as they stand. Starts from an empty, unedited
        // surface, as on arrival with no remembered user.
        function typeUsernameThenPower(name) {
            var un = fixture.named("greetUsernameField")
            var pw = fixture.named("greetPasswordField")
            verify(un !== null && pw !== null, "the login fields")
            stubCtx.username = ""
            un.forceActiveFocus()
            un.text = ""
            pw.text = ""
            surface.usernameEdited = false
            surface.initialFocusApplied = false
            for (var i = 0; i < name.length; i++) keyClick(name[i])
            compare(un.text, name, "the fixture did not type into the username field")
            stubCtx.powerKeyHeld  = true
            stubCtx.powerMenuOpen = false
            stubCtx.powerActions  = []
            keyClick(Qt.Key_PowerOff)
            verify(stubCtx.powerMenuOpen, "the power key did not open the menu")
            return { un: un, pw: pw }
        }

        // Enter after the username means "go to the password field". It lands
        // on the menu's Cancel and closes the menu; the password typed next
        // must go to the hidden password field, never the visible username one.
        function test_064_enter_then_the_password_stays_hidden() {
            var f = tc.typeUsernameThenPower("an")
            keyClick(Qt.Key_Return)
            verify(!stubCtx.powerMenuOpen, "Enter on Cancel did not close the menu")
            keyClick("p"); keyClick("w")
            compare(f.un.text, "an", "the password was typed in clear into the username field")
            compare(f.pw.text, "pw", "the password did not reach the password field")
            compare(fixture.focusedName(), "greetPasswordField")
            compare(stubCtx.powerActions.length, 0, "typing did something to the machine")
            f.un.text = ""; f.pw.text = ""
        }

        // Tab after the username means the same. It moves the menu to Suspend;
        // the first letter of the password closes the menu and is swallowed,
        // and the rest must go to the hidden password field.
        function test_065_tab_then_the_password_stays_hidden() {
            var f = tc.typeUsernameThenPower("an")
            keyClick(Qt.Key_Tab)
            compare(fixture.focusedName(), "greetPowerSuspend", "Tab from Cancel")
            keyClick("x")
            verify(!stubCtx.powerMenuOpen, "a letter after Tab did not close the menu")
            keyClick("p"); keyClick("w")
            compare(f.un.text, "an", "the password was typed in clear into the username field")
            compare(f.pw.text, "pw", "the password did not reach the password field")
            compare(stubCtx.powerActions.length, 0, "typing did something to the machine")
            f.un.text = ""; f.pw.text = ""
        }

        // The remembered user arrives while the menu is open: with no menu the
        // surface would have jumped to the password field, so closing it does,
        // even on a letter typed first.
        function test_066_a_name_arriving_under_the_menu_still_goes_to_the_password() {
            var un = fixture.named("greetUsernameField")
            var pw = fixture.named("greetPasswordField")
            stubCtx.username = ""
            un.text = ""
            pw.text = ""
            surface.usernameEdited = false
            surface.initialFocusApplied = false
            tc.openFrom("greetUsernameField")
            verify(stubCtx.powerMenuOpen, "the power key did not open the menu")
            stubCtx.username = "rime"
            compare(un.text, "rime", "the remembered user did not reach the username field")
            keyClick("x")
            verify(!stubCtx.powerMenuOpen, "a letter did not close the menu")
            keyClick("p"); keyClick("w")
            compare(un.text, "rime", "typing went into the username field that shows the remembered user")
            compare(pw.text, "pw", "typing did not reach the password field")
            un.text = ""; pw.text = ""
        }

        // A held Enter or Space repeats; the repeats are not a choice. Qt Quick
        // Test cannot set a key event's repeat flag, so the button's own key
        // function is called with it; Keys.onPressed passes event.isAutoRepeat.
        SignalSpy { id: suspendKeyChosen; signalName: "keyChosen" }
        function test_063_held_enter_is_not_a_choice() {
            var su = fixture.named("greetPowerSuspend")
            verify(su !== null, "no item named greetPowerSuspend")
            suspendKeyChosen.target = su
            var keys = [Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space]
            for (var i = 0; i < keys.length; i++) {
                suspendKeyChosen.clear()
                verify(su.chooseKey(keys[i], true), "a repeated choice key was passed on")
                compare(suspendKeyChosen.count, 0, "a repeated key " + keys[i] + " chose Suspend")
                verify(su.chooseKey(keys[i], false))
                compare(suspendKeyChosen.count, 1, "a pressed key " + keys[i] + " did not choose Suspend")
            }
            suspendKeyChosen.clear()
            verify(!su.chooseKey(Qt.Key_A, false), "a letter was taken as a choice key")
            compare(suspendKeyChosen.count, 0)
        }

        // The rules GreetContext applies, from the shipped power.js.
        function test_061_power_rules_as_shipped() {
            compare(Power.actionFor(false, "poweroff"), "", "a closed menu acted")
            compare(Power.actionFor(true,  "poweroff"), "poweroff")
            compare(Power.actionFor(true,  "reboot"),   "reboot")
            compare(Power.actionFor(true,  "suspend"),  "suspend")
            var junk = ["constructor", "toString", "__proto__", "hasOwnProperty", "valueOf", "", "halt"]
            for (var i = 0; i < junk.length; i++)
                compare(Power.actionFor(true, junk[i]), "", "'" + junk[i] + "' became a power action")
            compare(Power.lockWanted(true, 0),  false, "the lock is wanted with no screen to show the menu on")
            compare(Power.lockWanted(true, 1),  true,  "the lock is not wanted with a screen")
            compare(Power.lockWanted(true, 3),  true)
            compare(Power.lockWanted(false, 2), false, "the lock is wanted with the feature off")
        }
    }
}
