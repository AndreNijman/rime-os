pragma Singleton
import QtQuick

QtObject {
    property bool available: true
    property int  state: 0
    signal authMessage(string message, bool error, bool responseRequired, bool echoResponse)
    signal readyToLaunch()
    signal authFailure(string message)
    signal error(string message)
    function createSession(user) {}
    function respond(response) {}
    function launch(argv, env) {}
    function cancelSession() {}
}
