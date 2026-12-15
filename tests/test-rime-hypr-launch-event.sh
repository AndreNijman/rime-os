#!/usr/bin/env bash
# SUPER+T, SUPER+W and SUPER+E post Hyprland's custom event `rime-launch`
# before they exec, so `rime ui hypr-boost` can boost the app's start-up
# (rimed/rime/src/ui.rs: wants_boost("custom>>rime-launch")).
#
# The shipped files/desktop/hypr/rime/keybindings.lua is run under luajit
# against a recording `hl` table: hl.bind keeps each bind, hl.dsp.* return
# descriptions, hl.dispatch records what was dispatched. Each app bind is then
# pressed by calling what it bound. Checked: the event comes first and names
# rime-launch, then the exec of the same command the key always ran; and the
# other binds (close, the switcher) are untouched; and with hl.dsp.event
# missing (a Hyprland without it), each key still starts its app. Hyprland itself accepting
# hl.dsp.event inside a bound function is `Hyprland --verify-config`'s
# (Containerfile.base) and the live socket2 line test-rime-hypr-lua.sh's.
set -uo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
lua_file="$here/../files/desktop/hypr/rime/keybindings.lua"
LUA="$(command -v luajit || command -v lua5.1 || command -v lua || true)"
[ -n "$LUA" ] || { echo "FAIL: luajit (or lua) is required"; exit 1; }

out="$("$LUA" - "$lua_file" <<'EOF'
local file = arg[1]
local binds, dispatched = {}, {}
-- hl.dsp.<a>.<b>(...) at any depth: each node is callable (a description of
-- the dispatcher) and indexable (a deeper name).
local function node(name)
    return setmetatable({}, {
        __index = function(_, k) return node(name == "" and k or name .. "." .. k) end,
        __call = function(_, ...) return { name = name, args = { ... } } end,
    })
end
hl = setmetatable({
    bind = function(combo, d, opts)
        binds[combo] = d
        return { remove = function() end, set_enabled = function() end }
    end,
    dispatch = function(d) dispatched[#dispatched + 1] = d end,
}, { __index = function() return function() end end })
hl.dsp = node("")
package.loaded["rime.keybindings"] = nil
dofile(file)

local function press(combo)
    dispatched = {}
    local d = binds[combo]
    if type(d) ~= "function" then return "not-a-function:" .. tostring(d and d.name) end
    d()
    local parts = {}
    for _, x in ipairs(dispatched) do parts[#parts + 1] = x.name .. "(" .. tostring(x.args[1]) .. ")" end
    return table.concat(parts, " ")
end
for _, combo in ipairs({ "SUPER + T", "SUPER + W", "SUPER + E" }) do
    print(combo .. " => " .. press(combo))
end
-- A Hyprland without hl.dsp.event: the key must still start its app.
local saved = rawget(getmetatable(hl.dsp), "__index")
hl.dsp = setmetatable({}, { __index = function(_, k)
    if k == "event" then error("no hl.dsp.event") end
    return saved(hl.dsp, k)
end })
print("no-event SUPER + T => " .. press("SUPER + T"))
local q = binds["SUPER + Q"]
print("SUPER + Q => " .. (type(q) == "table" and q.name or type(q)))
local tab = binds["ALT + Tab"]
print("ALT + TAB => " .. (type(tab) == "table" and tab.name .. "(" .. tostring(tab.args[1]) .. ")" or type(tab)))
EOF
)"
echo "$out" | sed 's/^/  | /'

pass=0; fail=0
ok()  { echo "  PASS  $1"; pass=$((pass + 1)); }
bad() { echo "  FAIL  $1"; fail=$((fail + 1)); }
has() { grep -qxF "$1" <<<"$out"; }

has 'SUPER + T => event(rime-launch) exec_cmd(/usr/libexec/rime-open-terminal)' \
    && ok "SUPER+T posts rime-launch, then opens the default terminal" \
    || bad "SUPER+T posts rime-launch, then opens the default terminal"
has 'SUPER + W => event(rime-launch) exec_cmd(/usr/libexec/rime-open-browser)' \
    && ok "SUPER+W posts rime-launch, then opens the default browser" \
    || bad "SUPER+W posts rime-launch, then opens the default browser"
has 'SUPER + E => event(rime-launch) exec_cmd(thunar)' \
    && ok "SUPER+E posts rime-launch, then opens the file manager" \
    || bad "SUPER+E posts rime-launch, then opens the file manager"
has 'no-event SUPER + T => exec_cmd(/usr/libexec/rime-open-terminal)' \
    && ok "without hl.dsp.event, SUPER+T still opens the terminal" \
    || bad "without hl.dsp.event, SUPER+T still opens the terminal"
has 'SUPER + Q => window.close' && ok "SUPER+Q still closes the window, with no event" \
    || bad "SUPER+Q still closes the window, with no event"
has 'ALT + TAB => exec_cmd(/usr/libexec/rime-switcher next)' && ok "ALT+TAB is untouched" \
    || bad "ALT+TAB is untouched"

echo "test-rime-hypr-launch-event: passed=$pass failed=$fail"
[ "$fail" -eq 0 ]
