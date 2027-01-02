import QtQuick
import QtQuick.Effects

// ─────────────────────────────────────────────────────────────
// GreetSurface — the per-output visual.
//
// A pixel-faithful port of the Brain_Shell Lockscreen surface:
// gradient fallback + blurred/dimmed wallpaper, the big clock block,
// and the pill auth card (username + password). Binds to a shared
// GreetContext (`ctx`) and the inlined palette (`theme`) supplied by
// shell.qml.
// ─────────────────────────────────────────────────────────────

Item {
    id: root
    required property var theme
    required property var ctx

    // Wallpaper is a system path (not shipped with the greeter); a
    // missing file falls back to the gradient below. Resolved by the
    // shared context: the last user's own published wallpaper when
    // there is one, the shipped default otherwise. It used to be this
    // literal default, which is why the login screen never followed the
    // wallpaper you picked in Rime Shell — see GreetContext.
    readonly property url wallpaper: root.ctx.wallpaper

    property real shakeOffset: 0
    property bool capsOn:      false

    // ── Initial-focus state ──────────────────────────────────────
    // True once a human has actually typed in the username field. The
    // last-user name arrives asynchronously, and it must never yank
    // focus away from someone who is already mid-type.
    property bool usernameEdited:     false
    // The returning-user jump to the password field happens once, not on
    // every subsequent change to the username.
    property bool initialFocusApplied: false
    // True while text was typed into either field within the last
    // powerTypingGuardMs. The power menu reads it to tell a deliberate press
    // from one brushed in the middle of typing (powerMenu below). A Timer, not
    // a wall-clock timestamp: Qt's timers run on the monotonic clock, so a
    // clock step (NTP, a manual change) cannot shorten or stretch the guard.
    property bool typedRecently: false
    function noteTyping() {
        root.typedRecently = true
        typingClock.restart()
    }
    Timer {
        id: typingClock
        interval: root.powerTypingGuardMs
        onTriggered: root.typedRecently = false
    }

    focus: true
    // Any stray keystroke lands in the password field.
    Keys.forwardTo: [passwordInput]
    // The power key reaches this window only while the greeter holds logind's
    // handle-power-key lock (GreetContext "The power key at the login screen");
    // no field here takes it, so it arrives here from whichever has focus.
    // While the menu is open the menu takes every key itself (powerMenu below),
    // so a second press can never activate the button that has focus.
    Keys.onPressed: function(event) {
        if (event.key === Qt.Key_PowerOff) {
            console.info("rime-greet: power key pressed")
            if (root.ctx.openPowerMenu) root.ctx.openPowerMenu()
            event.accepted = true
        }
    }

    // Re-shake + clear the field whenever an attempt fails.
    Connections {
        target: root.ctx
        function onFailed() {
            passwordInput.text = ""
            shakeAnim.restart()
        }
    }

    // Keep the username field in sync when the last-user file resolves
    // asynchronously after this surface has already loaded — and move focus
    // to the password field when it does.
    //
    // THE BUG THIS FIXES: booting with a remembered username left the cursor
    // in the USERNAME field, so the first thing a returning user typed went
    // into the wrong box. focusInitial() has always had the right rule, but it
    // runs at Component.onCompleted, and at that instant ctx.username is still
    // "" — the last-user file is read by a Process that resolves a few
    // milliseconds later. So the empty-username branch always won on a fresh
    // boot, and nothing re-evaluated once the name actually arrived.
    Connections {
        target: root.ctx
        function onUsernameChanged() {
            if (!usernameInput.activeFocus) usernameInput.text = root.ctx.username

            if (root.usernameEdited || root.initialFocusApplied) return
            if (root.ctx.username.length === 0) return

            root.initialFocusApplied = true
            // Assign explicitly rather than relying on the guarded sync above:
            // focusInitial() may already have focused this field, in which case
            // that line is skipped and the pill would sit visibly empty while
            // the context knows the name.
            usernameInput.text = root.ctx.username
            // Not while the power menu is open. Closing it then goes to the
            // password field (focusInitial, which reads the name set here),
            // never back to the username field that now shows this name.
            if (root.ctx.powerMenuOpen !== true) passwordInput.forceActiveFocus()
            else powerMenu.returnFocus = null
        }
    }

    // ── Background: gradient fallback ──────────────────────────────
    // Always present so an empty / broken wallpaper path can never
    // leave a blank surface.
    Rectangle {
        anchors.fill: parent
        gradient: Gradient {
            orientation: Gradient.Vertical
            GradientStop { position: 0.0; color: Qt.darker(root.theme.background, 1.15) }
            GradientStop {
                position: 1.0
                color: Qt.rgba(root.theme.active.r, root.theme.active.g, root.theme.active.b, 1.0)
            }
        }
    }

    // Wallpaper texture (hidden; fed into the blur effect).
    Image {
        id: wallImg
        anchors.fill: parent
        source:       root.wallpaper
        fillMode:     Image.PreserveAspectCrop
        asynchronous: true
        cache:        true
        visible:      false
    }

    // Blurred + dimmed wallpaper; hidden if the image fails to load,
    // revealing the gradient underneath.
    //
    // autoPaddingEnabled is off so the blur samples the wallpaper's own edge
    // pixels. With the default padding it blurred the wallpaper against
    // transparent pixels outside the screen, so its outer ~48 px faded out and
    // the gradient above showed through: a light frame round every output,
    // white with a white accent (its bottom colour).
    MultiEffect {
        anchors.fill: parent
        source:      wallImg
        visible:     wallImg.status === Image.Ready
        blurEnabled: true
        blur:        1.0
        blurMax:     48
        autoPaddingEnabled: false
        brightness: -0.30
        saturation: -0.10
    }

    // Extra scrim for legibility.
    Rectangle {
        anchors.fill: parent
        color: Qt.rgba(0, 0, 0, 0.35)
    }

    // Clicking anywhere re-focuses the password field.
    MouseArea {
        anchors.fill: parent
        onClicked: passwordInput.forceActiveFocus()
    }

    // ── The look: Drift, or Classic (legacy) ───────────────────────
    // Drift is the lock screen's arrangement: a black plate with the date
    // hanging from the top edge, and the login fields and the session picker
    // in a dock growing out of the bottom one. The plates are Rime Shell's
    // DriftPlates, loaded from the vendored shell tree as the password shapes
    // are. Classic has everything in the middle of the screen; it is there for
    // whoever chose it in Settings (ctx.loginStyle), and it is what is drawn
    // when the plates cannot be loaded. The fields, their order and what a
    // reader is told are the same in both: only positions and paint differ.
    readonly property bool drift: driftPlates.status === Loader.Ready && root.ctx.loginStyle !== "classic"
    readonly property string uiFont: root.drift ? "sans-serif" : root.theme.fontFamily
    readonly property color pillColor: root.drift ? Qt.rgba(1, 1, 1, 0.07)
        : Qt.rgba(root.theme.background.r, root.theme.background.g, root.theme.background.b, 0.55)
    readonly property real dockTop: root.height - (driftPlates.item ? driftPlates.item.dockHeight : 0)

    Loader {
        id: driftPlates
        objectName: "greetPlates"
        anchors.fill: parent
        visible: root.drift
        source:  root.ctx.platesSource || ""
        onLoaded: {
            item.topWidth   = Qt.binding(function () { return Math.max(190, topRow.width + 44) })
            item.dockWidth  = Qt.binding(function () { return Math.max(404, sessionPicker.width + 48, statusLine.implicitWidth + 48) })
            item.dockHeight = Qt.binding(function () { return 20 + card.height + 6 + sessionPicker.height + 14 })
        }
    }

    Row {
        id: topRow
        objectName: "greetTopRow"
        visible: root.drift
        anchors.horizontalCenter: parent.horizontalCenter
        height: 38
        spacing: 10
        Text {
            anchors.verticalCenter: parent.verticalCenter
            // Named by the long date under the clock, which a reader reads.
            Accessible.ignored: true
            text: root.ctx.shortDateText || ""
            color: root.theme.subtext
            font.family:    root.uiFont
            font.pixelSize: 13
        }
        Text {
            anchors.verticalCenter: parent.verticalCenter
            Accessible.ignored: true
            text: "Log in"
            color: root.theme.text
            font.family:    root.uiFont
            font.pixelSize: 13
            font.weight:    Font.DemiBold
        }
    }

    // ── Clock + date ───────────────────────────────────────────────
    Column {
        id: clockBlock
        objectName: "greetClock"
        anchors.horizontalCenter: parent.horizontalCenter
        // Drift: a fifth of the way down, as on the lock screen, and on a low
        // screen as far up as the dock needs.
        y: root.drift ? Math.round(Math.max(44, Math.min(root.height * 0.22, root.dockTop - height - 24)))
                      : card.y - height - 56
        spacing: 4

        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            text:           root.ctx.timeText
            color:          root.theme.text
            font.family:    root.uiFont
            font.features:  root.drift ? ({ "tnum": 1 }) : ({})
            font.pixelSize: root.drift ? 136 : 120
            font.letterSpacing: root.drift ? -3 : 0
            font.bold:      true
        }
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            text:           root.ctx.dateText
            color:          root.theme.subtext
            font.family:    root.uiFont
            font.pixelSize: 22
        }
    }

    // ── Auth card ──────────────────────────────────────────────────
    Column {
        id: card
        objectName: "greetCard"
        anchors.horizontalCenter: parent.horizontalCenter
        y: root.drift ? root.dockTop + 20 : (parent.height - height) / 2 + 90
        spacing: root.drift ? 10 : 14
        transform: Translate { x: root.shakeOffset }

        // Drift logo, centred above the username. Tinted to the user's accent
        // when one is published; drawn as-is (the edition colour) otherwise.
        // Wrapped in an Item because the Column positions its children and
        // MultiEffect must overlay the Image rather than sit below it.
        Item {
            anchors.horizontalCenter: parent.horizontalCenter
            width:  logo.implicitWidth
            height: logo.implicitHeight
            Image {
                id: logo
                source:            root.theme.logoSource
                sourceSize.height: root.drift ? 40 : 84
                fillMode:          Image.PreserveAspectFit
                smooth:            true
                asynchronous:      true
                visible:           !root.theme.tintLogo
            }
            MultiEffect {
                anchors.fill:      logo
                source:            logo
                visible:           root.theme.tintLogo && logo.status === Image.Ready
                colorization:      1.0
                colorizationColor: root.theme.active
            }
        }

        // Username pill (smaller variant of the password pill).
        Rectangle {
            id: userField
            anchors.horizontalCenter: parent.horizontalCenter
            width:  340
            height: 44
            radius: height / 2
            color:  root.pillColor
            border.width: 2
            border.color: usernameInput.activeFocus ? root.theme.active : root.theme.border
            Behavior on border.color { ColorAnimation { duration: 140 } }

            // Person glyph
            Text {
                anchors.verticalCenter: parent.verticalCenter
                anchors.left:           parent.left
                anchors.leftMargin:     18
                text:  "󰀄"
                color: root.theme.subtext
                font.family:    root.theme.fontFamily
                font.pixelSize: 16
            }

            TextInput {
                id: usernameInput
                objectName:          "greetUsernameField"
                anchors.fill:        parent
                anchors.leftMargin:  44
                anchors.rightMargin: 18
                verticalAlignment:   TextInput.AlignVCenter
                clip:                true
                enabled:             !root.ctx.checking
                color:               root.theme.text
                selectionColor:      root.theme.active
                font.family:         root.uiFont
                font.pixelSize:      16

                // What a screen reader announces. The placeholder below is a
                // sibling Text that disappears the moment anything is typed, so
                // it is not a label — without this the reader reaches an
                // unnamed edit box on the screen where a machine is unlocked.
                Accessible.role:        Accessible.EditableText
                Accessible.name:        "Username"
                Accessible.description: "The account to log in as"

                // Tab / Shift+Tab walk the whole card so a keyboard-only login
                // works when no username is prefilled. The ring runs
                // username → keyboard layout → password → session picker, and
                // the layout indicator sits BEFORE the password deliberately:
                // it is the thing that has to be checked before a password is
                // typed, not after it has already failed.
                activeFocusOnTab:    true
                KeyNavigation.tab:     layoutPill
                KeyNavigation.backtab: nextArrow
                onTextChanged: root.ctx.username = text
                // textEdited fires ONLY for human edits, not for programmatic
                // assignment — which is exactly the distinction needed here, so
                // the async last-user arrival cannot steal focus mid-type.
                onTextEdited:  { root.usernameEdited = true; root.noteTyping() }
                onAccepted:    passwordInput.forceActiveFocus()
                Component.onCompleted: text = root.ctx.username

                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.left:           parent.left
                    visible: usernameInput.text.length === 0
                    text:  "Username"
                    color: root.theme.subtext
                    font.family:    usernameInput.font.family
                    font.pixelSize: usernameInput.font.pixelSize
                }
            }
        }

        // ── Keyboard layout, shown BEFORE the password is typed ──────
        //
        // The defect this exists for is recorded in three places already —
        // sway-greet.conf, labwc-greet/environment and the keymap generator all
        // carry the same note: on a QWERTZ or AZERTY machine a password typed
        // on a US map does not match, and the user cannot log in to the system
        // they just installed. Those three fixed the layout the greeter COMES
        // UP on. None of them tells the user what that layout is, and none lets
        // them change it, so a wrong one is still discovered as an
        // indistinguishable "wrong password".
        //
        // So: always visible, always in the Tab ring (a screen-reader user has
        // no other way to learn which map is live), and switchable in place
        // when the system has more than one configured. With a single layout it
        // is an indicator and nothing else — a control that answers a keypress
        // by doing nothing is worse than one that is plainly not a control.
        Rectangle {
            id: layoutPill
            objectName: "greetLayoutButton"
            anchors.horizontalCenter: parent.horizontalCenter
            width:  340
            height: 30
            radius: height / 2
            color:  root.drift ? root.pillColor
                  : Qt.rgba(root.theme.background.r, root.theme.background.g, root.theme.background.b,
                            layoutPill.activeFocus ? 0.75 : 0.40)
            border.width: layoutPill.activeFocus ? 2 : 1
            border.color: layoutPill.activeFocus ? root.theme.active : root.theme.border
            Behavior on border.color { ColorAnimation { duration: 140 } }

            readonly property bool switchable: root.ctx.layouts !== undefined
                                               && root.ctx.layouts.length > 1

            activeFocusOnTab: true
            KeyNavigation.tab:     passwordInput
            KeyNavigation.backtab: usernameInput

            Accessible.role: Accessible.Button
            // The layout name is IN the accessible name rather than only in the
            // description: a reader that announces role-then-name gives the
            // user the live map in the first phrase, which is the whole point.
            Accessible.name: "Keyboard layout: " + root.ctx.layoutName
                             + (layoutPill.switchable ? " (press Space to change)" : "")
            Accessible.description: layoutPill.switchable
                ? "Cycles through the layouts configured on this system"
                : "This system has one keyboard layout configured"
            Accessible.onPressAction: layoutPill.activate()

            function activate() {
                if (!layoutPill.switchable) return
                root.ctx.cycleLayout(1)
            }

            Keys.onPressed: function(event) {
                if (event.key === Qt.Key_Space
                    || event.key === Qt.Key_Return
                    || event.key === Qt.Key_Enter) {
                    layoutPill.activate()
                    event.accepted = true
                }
            }

            Row {
                anchors.centerIn: parent
                spacing: 8

                // Keyboard glyph.
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text:  "󰌌"
                    color: root.theme.subtext
                    font.family:    root.theme.fontFamily
                    font.pixelSize: 14
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    text:  root.ctx.layoutName
                    color: layoutPill.activeFocus ? root.theme.active : root.theme.subtext
                    font.family:    root.theme.fontFamily
                    font.pixelSize: 13
                }
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    visible: layoutPill.switchable
                    text:  "⇄"
                    color: root.theme.subtext
                    font.family:    root.uiFont
                    font.pixelSize: 13
                }
            }

            MouseArea {
                anchors.fill: parent
                enabled:      layoutPill.switchable
                cursorShape:  Qt.PointingHandCursor
                onClicked: {
                    layoutPill.forceActiveFocus()
                    layoutPill.activate()
                }
            }
        }

        // Password pill (geometry verbatim from the Lockscreen).
        Rectangle {
            id: field
            anchors.horizontalCenter: parent.horizontalCenter
            width:  340
            height: 52
            radius: height / 2
            color:  root.pillColor
            border.width: 2
            border.color: root.ctx.hasError
                              ? root.theme.errorColor
                              : (passwordInput.activeFocus ? root.theme.active : root.theme.border)
            Behavior on border.color { ColorAnimation { duration: 140 } }

            // Lock glyph
            Text {
                anchors.verticalCenter: parent.verticalCenter
                anchors.left:           parent.left
                anchors.leftMargin:     18
                text:  "󰌾"
                color: root.theme.subtext
                font.family:    root.theme.fontFamily
                font.pixelSize: 18
            }

            TextInput {
                id: passwordInput
                objectName:          "greetPasswordField"
                anchors.fill:        parent
                anchors.leftMargin:  46
                anchors.rightMargin: 52
                verticalAlignment:   TextInput.AlignVCenter
                clip:                true
                enabled:             !root.ctx.checking
                focus:               true
                // With the shapes loaded the field paints nothing itself —
                // mask characters, cursor and selection all transparent — and
                // the shapes show its LENGTH. Without them (the component
                // could not be loaded) it is the plain masked field it always
                // was. Either way it stays echoMode Password, mask delay 0.
                color:               shapes.active ? "transparent" : root.theme.text
                selectionColor:      shapes.active ? "transparent" : root.theme.active
                selectedTextColor:   shapes.active ? "transparent" : root.theme.background
                // The caret is not painted in `color`: with the shapes on it
                // would float where the invisible mask text ends. No caret
                // then; the stock one when the field is plain dots.
                cursorDelegate:      shapes.active ? noCaret : null
                font.family:         root.theme.fontFamily
                font.pixelSize:      18
                echoMode:            TextInput.Password
                passwordCharacter:   "●"
                passwordMaskDelay:   0
                activeFocusOnPress:  true

                // passwordEdit is not decoration: it is what tells an assistive
                // technology this field's content must not be echoed.
                //
                // It comes at a price Qt imposes and does not document well.
                // qquickaccessibleattached_p.h:91-93 —
                //
                //     QString name() const {
                //         if (m_state.passwordEdit)
                //             return QString();
                //
                // — so setting it makes `Accessible.name` report empty no matter
                // what is assigned here. `description()` (:111) has no such
                // guard, so the LABEL lives there; the name is left in place
                // against the day Qt stops suppressing it. The choice is
                // between a field a reader will not echo and a field a reader
                // can name, and echoing a typed password aloud is the worse of
                // the two. tests/greet-a11y-test.qml pins this behaviour so the
                // trade is re-examined if Qt ever changes it.
                Accessible.role:         Accessible.EditableText
                Accessible.name:         "Password"
                Accessible.passwordEdit: true
                Accessible.description:  "Password. Press Enter to log in, Escape to clear the field."

                // Tab steps on to the session picker; Shift+Tab steps back to
                // the keyboard-layout indicator.
                activeFocusOnTab:    true
                KeyNavigation.tab:     prevArrow
                KeyNavigation.backtab: layoutPill

                // Mirror the buffer into shared state (used by Greetd).
                //
                // The error clears when the user TYPES, not when the field is
                // emptied: onFailed below clears the field after fail() has set
                // hasError, and a reset on every text change meant the refusal
                // was undone the moment it was shown — the red outline and the
                // shapes' refusal tint never survived their own frame.
                onTextChanged: {
                    root.ctx.password = text
                    if (root.ctx.hasError && text.length > 0) root.ctx.hasError = false
                }
                onTextEdited: root.noteTyping()

                // Enter submits.
                onAccepted: root.ctx.tryAuth()

                Keys.onPressed: function(event) {
                    if (event.key === Qt.Key_Escape) {
                        text = ""
                        event.accepted = true
                        return
                    }
                    if (event.key === Qt.Key_CapsLock) {
                        // Best-effort toggle; the case heuristic below
                        // corrects it as soon as a letter is typed.
                        root.capsOn = !root.capsOn
                        return
                    }
                    // Alt+Left / Alt+Right cycle the session (keyboard
                    // parity with the on-screen ‹ › picker).
                    if ((event.modifiers & Qt.AltModifier) &&
                        (event.key === Qt.Key_Left || event.key === Qt.Key_Right)) {
                        root.ctx.cycleSession(event.key === Qt.Key_Left ? -1 : 1)
                        event.accepted = true
                        return
                    }
                    // Caps-Lock detection via typed-character case.
                    if (event.text.length === 1) {
                        var c = event.text
                        var isLower = (c >= "a" && c <= "z")
                        var isUpper = (c >= "A" && c <= "Z")
                        var shift   = (event.modifiers & Qt.ShiftModifier) !== 0
                        if (isLower || isUpper)
                            root.capsOn = shift ? isLower : isUpper
                    }
                }

                // Placeholder. With the shapes loaded it waits for them to
                // have actually left, so it never draws over a leaving row.
                Text {
                    anchors.verticalCenter: parent.verticalCenter
                    anchors.left:           parent.left
                    visible: (shapes.active ? shapes.item.empty
                                            : passwordInput.text.length === 0)
                             && !root.ctx.checking
                    text:  "Enter password"
                    color: root.theme.subtext
                    font.family:    passwordInput.font.family
                    font.pixelSize: passwordInput.font.pixelSize
                }
            }

            Component { id: noCaret; Item {} }

            // What the field holds, as shapes: Rime Shell's PasswordShapes,
            // handed the field's LENGTH and never its text (see GreetContext's
            // shapesSource). Its motion is the last user's own — speed, scale
            // and Reduce Motion as their session published them.
            Loader {
                id: shapes
                readonly property bool active: status === Loader.Ready && item !== null
                anchors.fill: passwordInput
                source: root.ctx.shapesSource
                onLoaded: {
                    item.length      = Qt.binding(function () { return passwordInput.length })
                    item.accent      = Qt.binding(function () { return root.theme.active })
                    item.text        = Qt.binding(function () { return root.theme.text })
                    item.background  = Qt.binding(function () { return root.theme.background })
                    item.danger      = Qt.binding(function () { return root.theme.errorColor })
                    item.error       = Qt.binding(function () { return root.ctx.hasError })
                    item.busy        = Qt.binding(function () { return root.ctx.checking })
                    item.speed       = Qt.binding(function () { return root.ctx.motionSpeed })
                    item.motionScale = Qt.binding(function () { return root.ctx.motionScale })
                    item.reduced     = Qt.binding(function () { return root.ctx.motionReduced })
                    item.size        = 15
                }
            }

            // Spinner (shown while the auth conversation is in flight).
            Item {
                id: spinner
                anchors.verticalCenter: parent.verticalCenter
                anchors.right:          parent.right
                anchors.rightMargin:    16
                width:  22
                height: 22
                visible: root.ctx.checking

                Rectangle {
                    anchors.fill: parent
                    radius: width / 2
                    color: "transparent"
                    border.width: 3
                    border.color: Qt.rgba(root.theme.active.r, root.theme.active.g, root.theme.active.b, 0.25)
                }
                Rectangle {
                    width: 6; height: 6; radius: 3
                    color: root.theme.active
                    anchors.horizontalCenter: parent.horizontalCenter
                    y: -1
                }
                RotationAnimator on rotation {
                    running: spinner.visible
                    loops:   Animation.Infinite
                    from: 0; to: 360
                    duration: 850
                }
            }
        }

        // Status line — error message, recovery notice, or caps-lock warning.
        //
        // Everything this line says, the surface ALSO says in a way no reader
        // can hear: a shake, a red border, a Nerd Font glyph. AlertMessage is
        // what makes a reader interrupt for it rather than wait to be asked,
        // and the accessible name drops the glyph — a reader given "󰪛" spells
        // out a private-use codepoint or says nothing at all. The recovery
        // notice carries "󰀦" (nf-md-alert) on the same terms, out of the same
        // Material Design range as the three glyphs already on this surface.
        //
        // Three tiers, in this order. The middle one tests the notice for TRUTH
        // and not against "": a ctx that does not carry the property at all
        // yields undefined, `undefined !== ""` is TRUE in JavaScript, and the
        // line would then render undefined and swallow BOTH the caps-lock
        // warning and — through the accessible name — anything a reader was
        // waiting on. tests/greet-a11y-test.qml caught exactly that.
        // Three tiers, in this order. The recovery notice (roadmap P2-018) sits
        // above Caps Lock because it is the only thing on this screen that
        // explains why the session picker moved by itself — a greeter that
        // silently changed the selection would read as the machine having lost
        // the user's preference, which is the failure the notice exists to
        // prevent. It sits below the auth error because an error is about the
        // keystroke the user just made. It goes with the preselection: cycling
        // the picker clears both (GreetContext cycleSession).
        Text {
            id: statusLine
            objectName: "greetStatusLine"
            anchors.horizontalCenter: parent.horizontalCenter
            height:  18
            // A Column leaves out an item with no width. In the dock the line
            // keeps its place while it is empty, so that a refused password
            // does not move the fields.
            width: root.drift ? Math.max(1, implicitWidth) : implicitWidth
            text: root.ctx.hasError ? root.ctx.errorText
                : (root.ctx.recoveryNotice ? "󰀦  " + root.ctx.recoveryNotice
                : (root.capsOn ? "󰪛  Caps Lock is on" : ""))
            color: root.ctx.hasError ? root.theme.errorColor : root.theme.subtext
            font.family:    root.theme.fontFamily
            font.pixelSize: 14

            Accessible.role: Accessible.AlertMessage
            Accessible.name: root.ctx.hasError ? root.ctx.errorText
                           : (root.ctx.recoveryNotice ? root.ctx.recoveryNotice
                           : (root.capsOn ? "Caps Lock is on" : ""))
        }
    }

    // ── Session picker (subtle, bottom-centre) ────────────────────
    // Matches the Lockscreen typography: JetBrainsMono, subtext colour.
    // Rendered as "‹ [logo] Session ›"; arrows cycle, hover picks up the accent.
    //
    // The logo is the session entry's Icon= file (GreetContext.sessionIcon),
    // drawn in its own colours to the left of the name. It is as tall as the
    // name's text line (the label's own height, so it follows the font
    // size), centred on the capitals, and the logo and the name are centred
    // together as one unit. The unit's box is as wide as
    // the widest session's logo + gap + name, so the arrows stay put while the
    // picker cycles. A session with no logo, or one whose file does not load,
    // gets the generic desktop drawn below, in the same box: there is never a
    // gap where a logo should be. The file is read synchronously, so the logo
    // and the name change in the same frame.
    readonly property real sessionCapHeight: sessionCapMetrics.tightBoundingRect.height
    readonly property int  sessionIconSize:  Math.max(12, Math.round(sessionLabel.implicitHeight))
    readonly property int  sessionIconGap:   Math.round(root.sessionIconSize * 0.5)

    TextMetrics {
        id: sessionCapMetrics
        font: sessionLabel.font
        text: "H"
    }

    // What the picker shows, one line per change, for the VM tests and for
    // anyone reading the greeter's journal (journalctl -t rime-greet). Logged
    // only once the logo has settled (ready, error, or none to load). `logo=`
    // is the file the Image actually holds, not the one the context asked for,
    // so a logo that failed to follow the name shows up as a mismatch.
    readonly property string sessionIconState:
        (root.ctx.sessionIcon || "") === ""       ? "generic"
      : sessionLogo.status === Image.Ready        ? "ready"
      : sessionLogo.status === Image.Error        ? "error"
      : sessionLogo.status === Image.Loading      ? "loading"
      :                                             "none"
    function _logPicker() {
        if (root.sessionIconState === "loading") return
        var s = root.ctx.currentSession
        var held = sessionLogo.source.toString()
        console.info("rime-greet: picker session=" + (s ? s.id : "")
                     + " name=" + JSON.stringify(root.ctx.sessionName)
                     + " logo=" + (held !== "" ? decodeURI(held.replace(/^file:\/\//, "")) : "-")
                     + " state=" + root.sessionIconState)
    }
    // Qt.callLater: after every binding the change touched has settled, so the
    // line reports the name and the logo of the same frame. Calls within one
    // turn of the event loop collapse into one line.
    onSessionIconStateChanged: Qt.callLater(root._logPicker)
    Connections {
        target: root.ctx
        function onSessionIndexChanged() { Qt.callLater(root._logPicker) }
        function onSessionsChanged()     { Qt.callLater(root._logPicker) }
    }

    // The widest name any session would show, measured with the label's own
    // font, so the unit's box can be sized for all of them at once.
    Item {
        visible: false
        Repeater {
            id: sessionNameProbe
            model: root.ctx.sessions
            delegate: Text {
                required property var modelData
                text: modelData.name
                font: sessionLabel.font
            }
        }
    }
    function _widestSessionName() {
        var w = 0
        for (var i = 0; i < sessionNameProbe.count; i++) {
            var it = sessionNameProbe.itemAt(i)
            if (it) w = Math.max(w, it.implicitWidth)
        }
        return w
    }

    Row {
        id: sessionPicker
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom:           parent.bottom
        anchors.bottomMargin:     root.drift ? 14 : 40
        spacing: 14
        visible: root.ctx.sessions.length > 0

        // The two arrows were Text + MouseArea, which is a control to a mouse
        // and scenery to everything else: not in the Tab ring, no role, no
        // name. The only keyboard route to them was Alt+Left / Alt+Right buried
        // in passwordInput's Keys.onPressed — undiscoverable, and unreachable
        // for anyone who cannot get to the password field in the first place.
        Text {
            id: prevArrow
            objectName: "greetSessionPrev"
            anchors.verticalCenter: parent.verticalCenter
            text:  "‹"
            color: (prevMouse.containsMouse || prevArrow.activeFocus)
                       ? root.theme.active : root.theme.subtext
            font.family:    root.theme.fontFamily
            font.pixelSize: 20

            activeFocusOnTab: true
            KeyNavigation.tab:     nextArrow
            KeyNavigation.backtab: passwordInput

            Accessible.role: Accessible.Button
            Accessible.name: "Previous session"
            Accessible.description: "Chooses which desktop this login starts"
            Accessible.onPressAction: root.ctx.cycleSession(-1)

            Keys.onPressed: function(event) {
                if (event.key === Qt.Key_Space
                    || event.key === Qt.Key_Return
                    || event.key === Qt.Key_Enter) {
                    root.ctx.cycleSession(-1)
                    event.accepted = true
                }
            }

            // A focus ring, because the accent-colour swap alone is the same
            // signal hover uses and a keyboard user cannot tell them apart.
            Rectangle {
                anchors.fill: parent
                anchors.margins: -4
                radius: 4
                color: "transparent"
                border.width: 1
                border.color: root.theme.active
                visible: prevArrow.activeFocus
            }

            MouseArea {
                id: prevMouse
                anchors.fill: parent
                hoverEnabled: true
                cursorShape:  Qt.PointingHandCursor
                onClicked:    root.ctx.cycleSession(-1)
            }
        }
        Item {
            id: sessionUnit
            objectName: "greetSessionUnit"
            anchors.verticalCenter: parent.verticalCenter
            width: Math.max(160, root.sessionIconSize + root.sessionIconGap
                                 + Math.max(root._widestSessionName(), sessionLabel.implicitWidth))
            height: Math.max(sessionLabel.implicitHeight, root.sessionIconSize)

            // The logo and the name, centred together.
            Item {
                id: sessionContent
                objectName: "greetSessionContent"
                anchors.horizontalCenter: parent.horizontalCenter
                width:  root.sessionIconSize + root.sessionIconGap + sessionLabel.implicitWidth
                height: parent.height

                Item {
                    id: sessionIcon
                    objectName: "greetSessionIcon"
                    x: 0
                    // Centred on the capitals, not on the line box: the line
                    // box includes the descender, and an icon centred on it
                    // sits visibly low.
                    y: Math.round(sessionLabel.y + sessionLabel.baselineOffset
                                  - root.sessionCapHeight / 2 - height / 2)
                    width:  root.sessionIconSize
                    height: root.sessionIconSize
                    // Decoration: the name beside it is what a reader announces.
                    Accessible.ignored: true

                    Image {
                        id: sessionLogo
                        objectName: "greetSessionLogo"
                        anchors.fill: parent
                        // The SVG is rasterised at the box's size in DEVICE
                        // pixels: Qt multiplies an SVG's sourceSize by the
                        // window's scale factor itself, so this is 2x the box
                        // on a 2x output. Multiplying here as well would render
                        // at 4x and shrink it back, softening the edges.
                        sourceSize: Qt.size(root.sessionIconSize, root.sessionIconSize)
                        source: (root.ctx.sessionIcon || "") !== ""
                                ? "file://" + encodeURI(root.ctx.sessionIcon) : ""
                        fillMode:     Image.PreserveAspectFit
                        asynchronous: false
                        cache:        true
                        smooth:       true
                        mipmap:       false
                        visible:      status === Image.Ready
                    }

                    // The generic desktop: a screen on a stand, in the
                    // picker's text colour, for a session with no logo.
                    Item {
                        id: sessionGeneric
                        objectName: "greetSessionGenericIcon"
                        anchors.fill: parent
                        visible: sessionLogo.status !== Image.Ready
                        Rectangle {
                            x: 0; y: Math.round(parent.height * 0.1)
                            width: parent.width
                            height: Math.round(parent.height * 0.62)
                            radius: Math.max(1, Math.round(parent.width * 0.12))
                            color: "transparent"
                            border.color: root.theme.subtext
                            border.width: Math.max(1, Math.round(parent.width / 10))
                        }
                        Rectangle {
                            anchors.horizontalCenter: parent.horizontalCenter
                            y: Math.round(parent.height * 0.72)
                            width: Math.max(1, Math.round(parent.width / 10))
                            height: Math.round(parent.height * 0.12)
                            color: root.theme.subtext
                        }
                        Rectangle {
                            anchors.horizontalCenter: parent.horizontalCenter
                            y: Math.round(parent.height * 0.82)
                            width: Math.round(parent.width * 0.5)
                            height: Math.max(1, Math.round(parent.width / 10))
                            radius: height / 2
                            color: root.theme.subtext
                        }
                    }
                }

                Text {
                    id: sessionLabel
                    objectName: "greetSessionName"
                    x: root.sessionIconSize + root.sessionIconGap
                    anchors.verticalCenter: parent.verticalCenter
                    text:  root.ctx.sessionName
                    color: root.theme.subtext
                    font.family:    root.uiFont
                    font.pixelSize: 15

                    // Named rather than left to the default text reading, so the
                    // announcement says WHAT the value is. Two buttons that change an
                    // unnamed word are two buttons that change nothing a reader can
                    // report.
                    Accessible.role: Accessible.StaticText
                    Accessible.name: "Session: " + root.ctx.sessionName
                }
            }
        }
        Text {
            id: nextArrow
            objectName: "greetSessionNext"
            anchors.verticalCenter: parent.verticalCenter
            text:  "›"
            color: (nextMouse.containsMouse || nextArrow.activeFocus)
                       ? root.theme.active : root.theme.subtext
            font.family:    root.theme.fontFamily
            font.pixelSize: 20

            activeFocusOnTab: true
            KeyNavigation.tab:     usernameInput
            KeyNavigation.backtab: prevArrow

            Accessible.role: Accessible.Button
            Accessible.name: "Next session"
            Accessible.description: "Chooses which desktop this login starts"
            Accessible.onPressAction: root.ctx.cycleSession(1)

            Keys.onPressed: function(event) {
                if (event.key === Qt.Key_Space
                    || event.key === Qt.Key_Return
                    || event.key === Qt.Key_Enter) {
                    root.ctx.cycleSession(1)
                    event.accepted = true
                }
            }

            Rectangle {
                anchors.fill: parent
                anchors.margins: -4
                radius: 4
                color: "transparent"
                border.width: 1
                border.color: root.theme.active
                visible: nextArrow.activeFocus
            }

            MouseArea {
                id: nextMouse
                anchors.fill: parent
                hoverEnabled: true
                cursorShape:  Qt.PointingHandCursor
                onClicked:    root.ctx.cycleSession(1)
            }
        }
    }

    // ── Power menu (the power key at the login screen) ────────────
    // Opened by the power key (Keys.onPressed above) once the greeter holds
    // logind's lock, on every output at once (the state is the context's).
    // Nothing happens to the machine until a choice is made: Suspend, Restart,
    // Shut Down, or Cancel. Escape, Cancel and a click outside the card close
    // it and hand focus back to the login fields.
    //
    // A press brushed while typing `name<Tab>password<Enter>` blind must not
    // turn the rest of that typing into a choice:
    //  * focus starts on Cancel, so a stray Enter does nothing;
    //  * any printable key closes the menu and is not passed on, so typing on
    //    dismisses it rather than moving through it;
    //  * Enter and Space do nothing on anything but Cancel for the first
    //    powerGuardMs after it opens, or powerTypingGuardMs when text was
    //    typed within powerTypingGuardMs before it opened;
    //  * Up/Down move down the list and stop at its ends (no wrap from Cancel
    //    round to Suspend); Tab/Shift+Tab cycle inside the menu. A mouse click
    //    and a screen reader's press are deliberate and are not delayed.
    readonly property int powerGuardMs:       400
    readonly property int powerTypingGuardMs: 1500
    component PowerChoice: Rectangle {
        id: choice
        required property string label
        required property string glyph
        required property string hint
        required property var theme
        property bool danger: false
        signal chosen()       // a click or a screen reader's press
        signal keyChosen()    // Enter or Space: the menu decides whether it counts

        width:  280
        height: 44
        radius: height / 2
        color:  Qt.rgba(choice.theme.background.r, choice.theme.background.g, choice.theme.background.b,
                        choice.activeFocus || choiceMouse.containsMouse ? 0.85 : 0.45)
        border.width: choice.activeFocus ? 2 : 1
        border.color: choice.activeFocus ? (choice.danger ? choice.theme.errorColor : choice.theme.active)
                                         : Qt.rgba(choice.theme.border.r, choice.theme.border.g, choice.theme.border.b, 0.35)
        Behavior on border.color { ColorAnimation { duration: 140 } }

        activeFocusOnTab: true
        Accessible.role: Accessible.Button
        Accessible.name: choice.label
        Accessible.description: choice.hint
        // Qt keeps a hidden item's node on the accessibility bus (measured in
        // checks.greet-power-key), and its press action can still be called
        // there: a closed menu's button must do nothing. It says so in the
        // log, which is how that test knows the press arrived.
        Accessible.onPressAction: {
            if (choice.visible) choice.chosen()
            else console.info("rime-greet: power menu: '" + choice.label + "' pressed while the menu is closed, ignored")
        }

        // Enter or Space chooses; a held key's repeats do not: Enter held down
        // from the login field must not land on whatever has focus here. A
        // function so a test can pass the repeat flag, which Qt Quick Test's
        // key events cannot set. Returns whether the key was taken.
        function chooseKey(key, isAutoRepeat) {
            if (key !== Qt.Key_Space && key !== Qt.Key_Return && key !== Qt.Key_Enter) return false
            if (!isAutoRepeat) choice.keyChosen()
            return true
        }
        Keys.onPressed: function(event) {
            if (choice.chooseKey(event.key, event.isAutoRepeat)) event.accepted = true
        }

        Row {
            anchors.verticalCenter: parent.verticalCenter
            anchors.left:           parent.left
            anchors.leftMargin:     22
            spacing: 14
            Text {
                anchors.verticalCenter: parent.verticalCenter
                width: 20
                horizontalAlignment: Text.AlignHCenter
                text:  choice.glyph
                color: choice.activeFocus ? (choice.danger ? choice.theme.errorColor : choice.theme.active)
                                          : choice.theme.subtext
                font.family:    choice.theme.fontFamily
                font.pixelSize: 17
                // Decoration: the label beside it is the button's name.
                Accessible.ignored: true
            }
            Text {
                anchors.verticalCenter: parent.verticalCenter
                text:  choice.label
                color: choice.theme.text
                font.family:    choice.theme.fontFamily
                font.pixelSize: 16
                Accessible.ignored: true
            }
        }

        MouseArea {
            id: choiceMouse
            anchors.fill: parent
            hoverEnabled: true
            cursorShape:  Qt.PointingHandCursor
            onClicked:    choice.chosen()
        }
    }

    Item {
        id: powerMenu
        objectName: "greetPowerMenu"
        anchors.fill: parent
        z: 100
        visible: root.ctx.powerMenuOpen === true

        // Focus goes back only after the menu was actually shown: the first
        // evaluation of `visible` at startup is not a close.
        property bool shown: false
        // Enter/Space on Suspend, Restart or Shut Down count once this is true
        // (powerGuard, a Timer: the monotonic clock, as typingClock). False
        // until a menu has been shown and its guard has run out.
        property bool armed: false
        // Where focus goes when the menu closes. Typing blind must never land
        // in a visible field unless it would have landed there with no menu:
        //  - a printable key as the FIRST key since the menu opened closes it
        //    and gives focus back to the field it was opened from (returnFocus),
        //    because that is someone mid-word in that field;
        //  - every other close (Cancel, Escape, a click, the lock lost) and a
        //    printable key after any navigation key (Tab, the arrows, Enter,
        //    Space, Escape) goes where the surface puts it on arrival
        //    (focusInitial): the password field once there is a username.
        //    Enter or Tab from the username field means "next field".
        property Item returnFocus: null
        property bool untouched: false    // no navigation key since it opened
        property bool typedClose: false   // closed by a printable first key
        onVisibleChanged: {
            if (visible) {
                powerMenu.adopt()
            } else if (powerMenu.shown) {
                powerMenu.shown = false
                var f = powerMenu.returnFocus
                var back = powerMenu.typedClose
                powerMenu.returnFocus = null
                powerMenu.typedClose = false
                powerMenu.untouched = false
                if (back && f && f.visible && f.enabled) f.forceActiveFocus()
                else root.focusInitial()
            }
        }
        Timer {
            id: powerGuard
            onTriggered: powerMenu.armed = true
        }
        function ownsItem(item) {
            for (var p = item; p; p = p.parent) if (p === root) return true
            return false
        }
        // Shown: on Cancel, with the guard set from how recently text was typed.
        // Also how a surface created while the menu is already open (a screen
        // plugged in) takes it up: `visible` starts true there and never changes.
        function adopt() {
            var fresh = !powerMenu.shown
            if (fresh) {
                var f = root.Window.activeFocusItem
                powerMenu.returnFocus = (f && f !== root && powerMenu.ownsItem(f)) ? f : null
            }
            powerMenu.shown = true
            powerMenu.armed = false
            powerGuard.interval = root.typedRecently ? root.powerTypingGuardMs : root.powerGuardMs
            powerGuard.restart()
            powerCancel.forceActiveFocus()
            // After Cancel has focus: moving it there is not a navigation key.
            if (fresh) {
                powerMenu.untouched = true
                powerMenu.typedClose = false
            }
        }
        function keyChoice(choice) {
            powerMenu.untouched = false
            if (!powerMenu.armed) {
                console.info("rime-greet: power menu: " + choice + " ignored, too soon after it opened")
                return
            }
            root.ctx.powerAction(choice)
        }

        // Every key ends here while the menu is open: the buttons take Enter,
        // Space and the arrows, this takes Escape, and nothing else falls
        // through to the root's forwarding into the password field. The power
        // key itself is swallowed, never passed on to the button with focus.
        // A printable key closes the menu and is not passed on: it is someone
        // typing. The menu going away is the sign the key was taken, and focus
        // goes back to the field they were typing in (returnFocus).
        // Tab, Shift+Tab and Up reach the buttons' KeyNavigation and never get
        // here: a button other than Cancel taking focus counts as navigation
        // (onActiveFocusChanged on each). A modifier pressed on its own (the
        // Shift of a capital) and the power key itself do not count.
        // Printable means no control character: Escape's text is "\x1b" and
        // Backspace's "\b", which trim() keeps.
        Keys.onPressed: function(event) {
            var typed = event.text.length > 0 && event.text.trim().length > 0
                && !/[\x00-\x1f\x7f]/.test(event.text)
                && (event.modifiers & (Qt.ControlModifier | Qt.AltModifier | Qt.MetaModifier)) === 0
            var bare = [Qt.Key_Shift, Qt.Key_Control, Qt.Key_Alt, Qt.Key_AltGr, Qt.Key_Meta,
                        Qt.Key_Super_L, Qt.Key_Super_R, Qt.Key_CapsLock, Qt.Key_PowerOff]
            if (typed) {
                powerMenu.typedClose = powerMenu.untouched
                root.ctx.closePowerMenu()
            } else if (bare.indexOf(event.key) < 0) {
                powerMenu.untouched = false
                if (event.key === Qt.Key_Escape) root.ctx.closePowerMenu()
            }
            event.accepted = true
        }

        Rectangle {
            anchors.fill: parent
            color: Qt.rgba(0, 0, 0, 0.65)
        }
        // A click outside the card is a Cancel; one on it goes to its buttons.
        MouseArea {
            anchors.fill: parent
            onClicked: root.ctx.closePowerMenu()
        }

        Rectangle {
            id: powerCard
            objectName: "greetPowerCard"
            anchors.centerIn: parent
            width:  powerColumn.width + 48
            height: powerColumn.height + 48
            radius: 28
            // Opaque: the clock and the login card sit right behind it.
            color:  root.theme.background
            border.width: 1
            border.color: Qt.rgba(root.theme.border.r, root.theme.border.g, root.theme.border.b, 0.25)

            Accessible.role: Accessible.Dialog
            Accessible.name: "Power options"
            Accessible.description: "Choose what this computer does. Escape cancels."

            MouseArea { anchors.fill: parent }   // a click on the card's padding is not a Cancel

            Column {
                id: powerColumn
                anchors.centerIn: parent
                spacing: 10

                Text {
                    anchors.horizontalCenter: parent.horizontalCenter
                    bottomPadding: 6
                    text:  "Power"
                    color: root.theme.text
                    font.family:    root.theme.fontFamily
                    font.pixelSize: 20
                    font.bold:      true
                    Accessible.ignored: true
                }

                PowerChoice {
                    id: powerSuspend
                    onActiveFocusChanged: if (activeFocus) powerMenu.untouched = false
                    objectName: "greetPowerSuspend"
                    theme: root.theme
                    label: "Suspend"; glyph: "󰤄"
                    hint:  "Puts the computer to sleep"
                    KeyNavigation.down:    powerRestart
                    KeyNavigation.tab:     powerRestart
                    KeyNavigation.backtab: powerCancel
                    onChosen:    root.ctx.powerAction("suspend")
                    onKeyChosen: powerMenu.keyChoice("suspend")
                }
                PowerChoice {
                    id: powerRestart
                    onActiveFocusChanged: if (activeFocus) powerMenu.untouched = false
                    objectName: "greetPowerRestart"
                    theme: root.theme
                    label: "Restart"; glyph: "󰜉"
                    hint:  "Restarts the computer"
                    KeyNavigation.up:      powerSuspend
                    KeyNavigation.down:    powerShutdown
                    KeyNavigation.tab:     powerShutdown
                    KeyNavigation.backtab: powerSuspend
                    onChosen:    root.ctx.powerAction("reboot")
                    onKeyChosen: powerMenu.keyChoice("reboot")
                }
                PowerChoice {
                    id: powerShutdown
                    onActiveFocusChanged: if (activeFocus) powerMenu.untouched = false
                    objectName: "greetPowerShutdown"
                    theme: root.theme
                    label: "Shut Down"; glyph: "󰐥"
                    hint:  "Turns the computer off"
                    danger: true
                    KeyNavigation.up:      powerRestart
                    KeyNavigation.down:    powerCancel
                    KeyNavigation.tab:     powerCancel
                    KeyNavigation.backtab: powerRestart
                    onChosen:    root.ctx.powerAction("poweroff")
                    onKeyChosen: powerMenu.keyChoice("poweroff")
                }
                PowerChoice {
                    id: powerCancel
                    objectName: "greetPowerCancel"
                    theme: root.theme
                    label: "Cancel"; glyph: "󰜺"
                    hint:  "Back to the login screen"
                    KeyNavigation.up:      powerShutdown
                    KeyNavigation.tab:     powerSuspend
                    KeyNavigation.backtab: powerShutdown
                    onChosen:    root.ctx.closePowerMenu()
                    onKeyChosen: { powerMenu.untouched = false; root.ctx.closePowerMenu() }
                }

                Text {
                    anchors.horizontalCenter: parent.horizontalCenter
                    topPadding: 4
                    text:  "Esc to cancel"
                    color: root.theme.subtext
                    font.family:    root.theme.fontFamily
                    font.pixelSize: 13
                    Accessible.ignored: true
                }
            }
        }
    }

    // ── Error shake (values verbatim from the Lockscreen) ──────────
    SequentialAnimation {
        id: shakeAnim
        NumberAnimation { target: root; property: "shakeOffset"; from: 0; to:  14; duration: 45 }
        NumberAnimation { target: root; property: "shakeOffset"; to: -14; duration: 45 }
        NumberAnimation { target: root; property: "shakeOffset"; to:  10; duration: 45 }
        NumberAnimation { target: root; property: "shakeOffset"; to: -10; duration: 45 }
        NumberAnimation { target: root; property: "shakeOffset"; to:   6; duration: 45 }
        NumberAnimation { target: root; property: "shakeOffset"; to:   0; duration: 45 }
    }

    // Grab keyboard focus as soon as the surface appears. Start on the
    // username field when nothing is prefilled (fresh boot / no last-user)
    // so a username can be typed without a mouse; otherwise go straight to
    // the password field, matching the returning-user fast path.
    // Note this is only half the story: on a fresh boot ctx.username is still
    // empty here and the Connections block above applies the returning-user
    // jump once last-user resolves. This branch covers the case where the name
    // is already known by the time a surface appears (a re-show, or a second
    // output mapping late).
    function focusInitial() {
        // A surface that appears while the menu is open (a screen plugged in)
        // joins it, on Cancel, instead of opening on the password field.
        if (root.ctx.powerMenuOpen === true) {
            powerMenu.adopt()
            return
        }
        if (root.ctx.username.length === 0) {
            usernameInput.forceActiveFocus()
        } else {
            root.initialFocusApplied = true
            passwordInput.forceActiveFocus()
        }
    }
    // The context holds logind's power-key lock only while some surface can
    // show the menu (GreetContext "The power key at the login screen"). A
    // surface existing is not enough: with every output gone Qt hands the
    // window a placeholder screen with no size (measured under sway: "There
    // are no outputs - creating placeholder screen"), the compositor maps it
    // nowhere, and the key would reach nothing. So a surface counts only while
    // its screen has an area.
    readonly property bool canShowMenu: Screen.width > 0 && Screen.height > 0
    property bool countedForMenu: false
    function countForMenu() {
        var want = root.canShowMenu && root.completed
        if (want === root.countedForMenu) return
        root.countedForMenu = want
        console.info("rime-greet: power key: a window on screen '" + Screen.name + "' (" + Screen.width + "x"
                     + Screen.height + ") " + (want ? "can" : "can no longer") + " show the menu")
        if (want  && root.ctx.surfaceShown) root.ctx.surfaceShown()
        if (!want && root.ctx.surfaceGone)  root.ctx.surfaceGone()
    }
    property bool completed: false
    onCanShowMenuChanged: countForMenu()
    Component.onCompleted: {
        root.completed = true
        countForMenu()
        focusInitial()
    }
    Component.onDestruction: if (root.countedForMenu && root.ctx.surfaceGone) root.ctx.surfaceGone()
    onVisibleChanged: if (visible) focusInitial()
}
