#!/usr/bin/env bash
# SUPER+drag over Settings or the notepad goes to Rime Shell, which moves its
# own window; anywhere else Hyprland moves the window there.
#
# The shipped files/desktop/hypr/rime/keybindings.lua is run under luajit
# against a recording `hl` table, and the bind is pressed with the pointer in
# and around the places the shell reported (M.shell_windows). Checked: over one
# the press is passed on, said first (rime-shell:super-press), and no window is
# dragged; beside it, after it closed, with the shell gone, with no place ever
# reported and when the question or the telling fails, the window drag is dispatched
# and its own answer returned. Mutants of each half must fail.
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
lua_file="$here/../files/desktop/hypr/rime/keybindings.lua"
LUA="$(command -v luajit || command -v lua5.1 || command -v lua || true)"
[ -n "$LUA" ] || { echo "FAIL: luajit (or lua) is required"; exit 1; }

run() {   # run <keybindings.lua>: one line per press
"$LUA" - "$1" <<'EOF'
local binds, opts_of, said, at, layers = {}, {}, {}, { x = 0, y = 0 }, { quickshell = 3, ["rime-notepad"] = 1 }
local broken   -- the call that raises
local function node(name)
    return setmetatable({}, {
        __index = function(_, k) return node(name == "" and k or name .. "." .. k) end,
        __call = function(_, ...) return { name = name, args = { ... } } end,
    })
end
hl = setmetatable({
    bind = function(combo, d, opts)
        binds[combo] = d; opts_of[combo] = opts
        return { remove = function() end }
    end,
    dispatch = function(d)
        if d.name == broken then error("dispatch failed") end
        said[#said + 1] = d.name .. "(" .. tostring(d.args[1] or "") .. ")"
        return { ok = true, pass_event = false, by = d.name }
    end,
    get_cursor_pos = function() if broken == "pointer" then error("no seat") end; return at end,
    get_layers = function(q) local t = {}; for i = 1, layers[q.namespace] or 0 do t[i] = i end; return t end,
}, { __index = function() return function() end end })
hl.dsp = node("")
local M = dofile(arg[1])
local function press(name, x, y)
    at, said = x and { x = x, y = y }, {}
    local r = binds["SUPER + mouse:272"]()
    print(name .. " => " .. table.concat(said, " ") .. " pass=" .. tostring(r and r.pass_event) .. " by=" .. tostring(r and r.by))
end
press("none reported", 150, 150)
M.shell_windows({ { namespace = "quickshell", x = 1000, y = 100, w = 400, h = 300 },
                  { namespace = "rime-notepad", x = 100, y = 100, w = 200, h = 100 } })
press("over settings", 1200, 200)
press("over notepad", 100, 100)
press("right edge", 300, 150)
press("below", 150, 200)
press("no pointer")
broken = "pointer"; press("asking raises", 1200, 200)
broken = "global"; press("telling raises", 1200, 200)
broken = nil
layers = {}
press("shell gone", 150, 150)
layers = { ["rime-notepad"] = 1 }
M.shell_windows({})
press("closed", 150, 150)
M.shell_windows(nil)
press("nil", 150, 150)
local o = opts_of["SUPER + mouse:272"]
print("opts => " .. tostring(o.mouse) .. " " .. tostring(o.release or o.drag) .. " " .. o.description)
EOF
}

want="$(cat <<'EOF'
none reported => window.drag() pass=false by=window.drag
over settings => global(rime-shell:super-press) pass=true by=nil
over notepad => global(rime-shell:super-press) pass=true by=nil
right edge => window.drag() pass=false by=window.drag
below => window.drag() pass=false by=window.drag
no pointer => window.drag() pass=false by=window.drag
asking raises => window.drag() pass=false by=window.drag
telling raises => window.drag() pass=false by=window.drag
shell gone => window.drag() pass=false by=window.drag
closed => window.drag() pass=false by=window.drag
nil => window.drag() pass=false by=window.drag
opts => true nil Move window
EOF
)"

pass=0; fail=0
ok()  { echo "  PASS  $1"; pass=$((pass + 1)); }
bad() { echo "  FAIL  $1"; fail=$((fail + 1)); }

got="$(run "$lua_file" 2>&1)"
if [ "$got" = "$want" ]; then ok "SUPER+drag goes to the shell over its windows, to Hyprland everywhere else"
else bad "SUPER+drag goes to the shell over its windows, to Hyprland everywhere else"; diff <(echo "$want") <(echo "$got") | sed 's/^/        /'; fi

M="$(mktemp)"; trap 'rm -f "$M"' EXIT
mutant() {   # mutant <name> <sed expression>
    sed "$2" "$lua_file" > "$M"
    if cmp -s "$M" "$lua_file"; then bad "self-test $1: the mutation did not apply"
    elif [ "$(run "$M" 2>&1)" = "$want" ]; then bad "self-test $1: SURVIVED"
    else ok "self-test $1: caught"; fi
}
mutant "the press is kept from the shell" 's/pass_event = true }/pass_event = false }/'
mutant "the shell is not told"            's/ and pcall(hl.dispatch, super_press) then/ then/'
mutant "a failed telling loses the drag"  's/pcall(hl.dispatch, super_press)/hl.dispatch(super_press)/'
mutant "a failed question loses the drag" 's/= pcall(over_shell_window)/= true, over_shell_window()/'
mutant "the drag's own answer is dropped" 's/return hl.dispatch(drag_window)/hl.dispatch(drag_window); return { pass_event = false }/'
mutant "a dead shell keeps its places"    's/ and #hl.get_layers.* > 0 then/ then/'
mutant "the pointer is not looked at"     's/at.x >= w.x/true/'

echo "test-rime-hypr-super-drag: passed=$pass failed=$fail"
[ "$fail" -eq 0 ]
