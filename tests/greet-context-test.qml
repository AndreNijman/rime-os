import QtQuick
import QtTest
import Quickshell
import Quickshell.Io

// ─────────────────────────────────────────────────────────────────────────────
//  greet-context-test.qml — the SHIPPED files/desktop/rime-greet/GreetContext.qml
//  under qmltestrunner, for the power key's lock and the power menu's actions.
//
//  Run via tests/test-rime-greet-context.sh, which stages GreetContext.qml and
//  power.js byte for byte and puts tests/greet-stubs on the import path in
//  place of Quickshell. The stubs run nothing: a Process records what it was
//  asked to run and exits when this fixture says so (fakeExit), which is how
//  the lock's lifecycle is driven step by step here. Like Quickshell's own, a
//  stub Process asked to stop keeps `running` true until it has exited.
// ─────────────────────────────────────────────────────────────────────────────

Item {
    id: fixture
    width: 100; height: 100

    property var comp: Qt.createComponent("GreetContext.qml")
    property var ctx: null
    property var lock: null

    function makeContext(enabled) {
        Quickshell.envOverrides = enabled ? { "RIME_GREET_POWER_KEY": "1" } : {}
        ProcessLog.clear()
        ctx = comp.createObject(fixture)
        var locks = ProcessLog.named("systemd-inhibit")
        lock = locks.length === 1 ? locks[0] : null
    }

    // Every systemctl the context started, as argument lists.
    function systemctlRuns() {
        var out = []
        for (var i = 0; i < ProcessLog.all.length; i++) {
            var p = ProcessLog.all[i]
            if (p.starts > 0 && p.lastCommand.length > 0 && String(p.lastCommand[0]).endsWith("systemctl"))
                out.push(p.lastCommand.join(" "))
        }
        return out
    }

    TestCase {
        id: tc
        name: "greet-context"
        when: windowShown

        function init() {
            compare(fixture.comp.status, Component.Ready, fixture.comp.errorString())
            fixture.makeContext(true)
            verify(fixture.ctx !== null, "GreetContext.qml did not build")
            verify(fixture.lock !== null, "no systemd-inhibit Process in the context")
        }
        function cleanup() {
            if (fixture.ctx) fixture.ctx.destroy()
            fixture.ctx = null
            wait(0)
        }

        // Taken only once a window can show the menu, and then of the power key
        // alone, in block mode; `held` from the holder is what makes it held.
        function test_010_lock_waits_for_a_screen() {
            compare(fixture.lock.starts, 0, "the lock was taken with no window to show the menu on")
            fixture.ctx.surfaceShown()
            compare(fixture.lock.starts, 1, "a window appeared and the lock was not taken")
            var c = fixture.lock.lastCommand.join(" ")
            verify(c.indexOf("--what=handle-power-key") >= 0 && c.indexOf("--mode=block") >= 0, c)
            verify(!fixture.ctx.powerKeyHeld, "held before logind granted it")
            fixture.lock.fakeOutput("held")
            verify(fixture.ctx.powerKeyHeld, "the holder said held and the context did not believe it")
        }

        function test_011_no_lock_when_the_feature_is_off() {
            fixture.ctx.destroy()
            fixture.makeContext(false)
            fixture.ctx.surfaceShown()
            compare(fixture.lock.starts, 0, "the lock was taken without RIME_GREET_POWER_KEY=1")
        }

        // The last window gone: the lock is let go, and not taken again on its
        // own; a window back: taken again.
        function test_012_no_screen_lets_the_lock_go() {
            fixture.ctx.surfaceShown()
            fixture.lock.fakeOutput("held")
            fixture.ctx.surfaceGone()
            compare(fixture.lock.stopRequests, 1, "the last window went and the lock was kept")
            fixture.lock.fakeExit(143)
            wait(200)
            compare(fixture.lock.starts, 1, "the lock was taken again with no window")
            fixture.ctx.surfaceShown()
            compare(fixture.lock.starts, 2, "a window came back and the lock was not taken again")
        }

        // The flap: wanted, unwanted (a stop is sent), wanted again before the
        // holder has exited, all before logind granted it. The process still
        // reads as running, so nothing can start it then; its exit must.
        function test_013_a_flap_before_held_takes_the_lock_again() {
            fixture.ctx.surfaceShown()
            fixture.ctx.surfaceGone()
            compare(fixture.lock.stopRequests, 1)
            fixture.ctx.surfaceShown()
            verify(fixture.lock.running, "the stub let `running` drop before the exit")
            fixture.lock.fakeExit(143)
            tryCompare(fixture.lock, "starts", 2, 2000, "the lock was lost for good after a flap")
        }

        function test_014_a_flap_after_held_takes_the_lock_again() {
            fixture.ctx.surfaceShown()
            fixture.lock.fakeOutput("held")
            fixture.ctx.surfaceGone()
            fixture.ctx.surfaceShown()
            fixture.lock.fakeExit(143)
            // At once, not after the retry a lost lock waits for.
            tryCompare(fixture.lock, "starts", 2, 2000, "a flap after held did not take the lock again at once")
            verify(!fixture.ctx.powerKeyHeld, "held before the new holder said so")
        }

        // A holder that fails to start after a stop was sent: no `exited`
        // comes. The next stop must still be sent, or the lock would be held
        // with no window to show the menu on.
        function test_018_a_failed_start_does_not_swallow_the_next_stop() {
            fixture.ctx.surfaceShown()
            fixture.ctx.surfaceGone()
            compare(fixture.lock.stopRequests, 1)
            fixture.lock.fakeFailStart()
            verify(!fixture.lock.running)
            fixture.ctx.surfaceShown()
            compare(fixture.lock.starts, 2, "the lock was not taken again after a failed start")
            fixture.ctx.surfaceGone()
            compare(fixture.lock.stopRequests, 2, "the last window went and the lock was kept")
        }

        // Held and lost while wanted (the holder's heartbeat timed out): taken
        // again after a beat.
        function test_015_lost_while_held_is_taken_again() {
            fixture.ctx.surfaceShown()
            fixture.lock.fakeOutput("held")
            fixture.lock.fakeExit(1)
            verify(!fixture.ctx.powerKeyHeld)
            tryCompare(fixture.lock, "starts", 2, fixture.ctx.powerKeyBeatMs + 2000,
                       "a lock lost while held was not taken again")
        }

        // Never granted: logind said no, and asking again on a loop is not an
        // answer to that.
        function test_016_a_refused_lock_is_not_retried() {
            fixture.ctx.surfaceShown()
            fixture.lock.fakeExit(1)
            wait(fixture.ctx.powerKeyBeatMs + 700)
            compare(fixture.lock.starts, 1, "a refused lock was asked for again")
        }

        // The heartbeat the holder waits for, written only while held.
        function test_017_heartbeat_while_held() {
            fixture.ctx.surfaceShown()
            wait(fixture.ctx.powerKeyBeatMs + 500)
            compare(fixture.lock.written.length, 0, "a heartbeat before the lock was held")
            fixture.lock.fakeOutput("held")
            wait(fixture.ctx.powerKeyBeatMs + 500)
            verify(fixture.lock.written.length >= 1, "no heartbeat while held")
            compare(fixture.lock.written[0], "\n")
        }

        // powerAction acts only from the open menu and only for the three
        // verbs: through the shipped context, not a copy of its rule.
        function test_020_power_action_only_from_the_open_menu() {
            fixture.ctx.powerAction("poweroff")
            compare(fixture.systemctlRuns().length, 0, "a closed menu powered off")

            fixture.ctx.surfaceShown()
            fixture.lock.fakeOutput("held")
            fixture.ctx.openPowerMenu()
            verify(fixture.ctx.powerMenuOpen, "the menu did not open with the lock held")
            fixture.ctx.powerAction("constructor")
            compare(fixture.systemctlRuns().length, 0, "'constructor' became a power action")
            verify(!fixture.ctx.powerMenuOpen, "a choice left the menu open")

            fixture.ctx.openPowerMenu()
            fixture.ctx.powerAction("poweroff")
            compare(fixture.systemctlRuns().join(";"), "/usr/bin/systemctl poweroff")
        }

        function test_021_no_menu_without_the_lock() {
            fixture.ctx.surfaceShown()
            fixture.ctx.openPowerMenu()
            verify(!fixture.ctx.powerMenuOpen, "the menu opened before logind granted the lock")
        }
    }
}
