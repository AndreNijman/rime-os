pragma Singleton
import QtQuick

QtObject {
    property var envOverrides: ({})
    function env(name) {
        return Object.prototype.hasOwnProperty.call(envOverrides, name) ? envOverrides[name] : undefined
    }
}
