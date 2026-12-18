pragma Singleton
import QtQuick

QtObject {
    property var all: []
    function add(p) { all = all.concat([p]) }
    function clear() { all = [] }
    // The processes whose program (command[0]) ends with `name`.
    function named(name) {
        var out = []
        for (var i = 0; i < all.length; i++) {
            var c = all[i].command
            if (c && c.length > 0 && String(c[0]).endsWith(name)) out.push(all[i])
        }
        return out
    }
}
