-- Optional Hyprland Lua configuration example (0.55+).
-- Add this snippet to your configuration, or run the explicit installer option.
hl.on("hyprland.start", function()
    hl.exec_cmd("computeruser-tray")
end)
hl.bind("SUPER + SHIFT + A", hl.dsp.exec_cmd("computeruserctl viewer-toggle"))
hl.bind("SUPER + SHIFT + V", hl.dsp.exec_cmd("computeruserctl viewer-toggle"))
hl.bind("SUPER + SHIFT + P", hl.dsp.exec_cmd("computeruserctl pause"))
hl.bind("SUPER + SHIFT + C", hl.dsp.exec_cmd("computeruserctl takeover"))
hl.bind("SUPER + SHIFT + Escape", hl.dsp.exec_cmd("computeruserctl emergency-stop"))

-- Native fullscreen workspace. Do not duplicate the shortcut above.
hl.window_rule({name="computeruser-workspace", match={class="^(computeruser|computeruser-tray|ComputerUser)$", title="^ComputerUser Workspace$"},
    workspace="special:computeruser silent", fullscreen=true, border_size=0, rounding=0})
hl.workspace_rule({workspace="special:computeruser", gaps_in=0, gaps_out=0, border_size=0, decorate=false})
