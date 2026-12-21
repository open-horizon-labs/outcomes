-- Window half for the wm³ pane: the Command Palette entry that opens it.

tern.command({
	id = "open",
	title = "Open wm³ Map",
	icon = "target",
	run = function(cx)
		cx:new_block("wm3.map", nil, "beside")
	end,
})
