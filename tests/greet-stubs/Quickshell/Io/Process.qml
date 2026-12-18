import QtQuick

QtObject {
    id: proc
    property var command: []
    property var environment: ({})
    property bool stdinEnabled: false
    property QtObject stdout: null
    property QtObject stderr: null
    property bool running: false
    signal started()
    signal exited(int exitCode, int exitStatus)

    // Bookkeeping for the fixture; not Quickshell API.
    property bool alive: false
    property int  starts: 0
    property int  stopRequests: 0
    property var  lastCommand: []
    property var  written: []

    function begin() {
        alive = true
        starts++
        lastCommand = command
        started()
    }
    onRunningChanged: {
        if (running && !alive) {
            begin()
        } else if (!running && alive) {
            // Quickshell: a stop is a request; `running` stays true until exit.
            stopRequests++
            running = true
        }
    }
    function write(data) { if (alive && stdinEnabled) written = written.concat([data]) }
    function fakeOutput(line) { if (alive && stdout) stdout.read(line) }
    // Quickshell 0.3.2 Process::onErrorOccurred(FailedToStart): the process
    // is dropped and `running` changes, and no `exited` is emitted.
    function fakeFailStart() {
        if (!alive) return
        alive = false
        running = false
    }
    function fakeExit(code) {
        if (!alive) return
        alive = false
        running = false
        exited(code, 0)
    }
    Component.onCompleted: {
        ProcessLog.add(proc)
        if (running && !alive) begin()
    }
}
