-- Rime GPU choice for Hyprland. Not loaded by default.
--
-- Rime-owned: `rime update` replaces this file.
--
-- Opt in from ~/.config/hypr/rime/user-overrides.lua with
--
--     require("rime.gpu").render_on_external_gpu()
--
-- and log out and back in. On a hybrid laptop whose external monitor is wired
-- to the dGPU, Hyprland then renders on the dGPU, so frames for that monitor
-- are no longer composited on the iGPU and copied across. The decision is made
-- once per login by /usr/libexec/rime-hypr-gpu-order, which prints nothing (and
-- this changes nothing) unless every connected external display hangs off one
-- other GPU and the machine is on AC or has no system battery (a desktop). Run
-- that helper by hand to see why.
--
-- The choice holds until the next login, whatever is unplugged in between:
-- read the helper's header for what that costs. To undo, delete the line and
-- log out and back in.

local M = {}

local HELPER = "/usr/libexec/rime-hypr-gpu-order"

-- Two or more /dev/dri/cardN paths, colon-separated: the only shape the helper
-- prints. Anything else is ignored rather than handed to the compositor.
local function well_formed(value)
    if value == nil then
        return false
    end
    local n = 0
    for part in (value .. ":"):gmatch("([^:]*):") do
        if not part:match("^/dev/dri/card%d+$") then
            return false
        end
        n = n + 1
    end
    return n >= 2
end

-- Whether this compositor has already opened its GPUs. Hyprland writes
-- $XDG_RUNTIME_DIR/hypr/$HYPRLAND_INSTANCE_SIGNATURE/hyprland.lock when it
-- starts serving, after the backend exists (CCompositor::startCompositor), so
-- the file is absent while the config is parsed at login and present on every
-- `hyprctl reload`. Without the signature this is not a Hyprland config parse
-- at all: treat it as too late.
local function compositor_started()
    local sig = os.getenv("HYPRLAND_INSTANCE_SIGNATURE")
    local runtime = os.getenv("XDG_RUNTIME_DIR")
    if not sig or sig == "" or not runtime or runtime == "" then
        return true
    end
    local lock = io.open(runtime .. "/hypr/" .. sig .. "/hyprland.lock", "r")
    if lock then
        lock:close()
        return true
    end
    return false
end

function M.render_on_external_gpu()
    -- Hyprland reads AQ_DRM_DEVICES once, before it opens a GPU, and this
    -- config is parsed before that (the log shows the config manager's
    -- postConfigReload ahead of "Creating an Aquamarine backend!"). A value
    -- that is already set came from the user, or from this function at login
    -- on a later `hyprctl reload`: leave it. On a reload the GPUs are already
    -- open, so a value set then would change nothing on screen and would only
    -- be inherited by programs started afterwards: decide at login or not at
    -- all.
    if os.getenv("AQ_DRM_DEVICES") or compositor_started() then
        return nil
    end
    local pipe = io.popen(HELPER)
    if not pipe then
        return nil
    end
    local value = pipe:read("*l")
    pipe:close()
    if not well_formed(value) then
        return nil
    end
    hl.env("AQ_DRM_DEVICES", value)
    return value
end

return M
