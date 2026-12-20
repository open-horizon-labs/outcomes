--!strict
-- Window half for the Tern Outcomes plugin: Command Palette entries to open the
-- Outcomes S&T tree block beside the active pane or add a top-level S&T step.

local function resolvePaths(): (string, string)
	local cli = tern.getenv("OUTCOMES_CLI")
	if not cli or cli == "" then
		cli = tern.plugin.dir .. "/../cli/outcomes.py"
	end
	local store = tern.getenv("OUTCOMES_STORE")
	if not store or store == "" then
		local home = tern.getenv("HOME") or ""
		store = home .. "/.outcomes/store"
	end
	return cli, store
end

tern.command({
	id = "open",
	title = "Open Outcomes S&T Tree",
	icon = "target",
	run = function(cx)
		cx:new_block("outcomes.tree", nil, "beside")
	end,
})

tern.command({
	id = "add-root",
	title = "Add Top-Level S&T Step",
	icon = "plus",
	run = function(cx)
		local cli, store = resolvePaths()
		cx:prompt({ placeholder = "Step title…", icon = "target", action = "next" }):next(function(title, err, wcx)
			if err or not title or title == "" then
				return
			end
			local nextCx = wcx or cx
			nextCx:prompt({ placeholder = "Strategy: what objective and why? (optional)", icon = "target", action = "next" }):next(function(strategy, serr, scx)
				local tacticCx = scx or nextCx
				tacticCx:prompt({ placeholder = "Tactic: how will you advance this strategy? (optional)", icon = "git-branch", action = "create" }):next(function(tactic, terr, tcx)
					local argv = { "python3", cli, "--store", store, "add", title }
					if not serr and strategy and strategy ~= "" then
						table.insert(argv, "--strategy")
						table.insert(argv, strategy)
					end
					if not terr and tactic and tactic ~= "" then
						table.insert(argv, "--tactic")
						table.insert(argv, tactic)
					end
					tern.process.run(argv, nil, function(res, pcx)
						local target = pcx or tcx or scx or wcx
						if target then
							if res.status == 0 then
								target:toast("info", "Added S&T step", title)
							else
								target:toast("error", "Could not add S&T step", res.stderr)
							end
						end
					end)
				end)
			end)
		end)
	end,
})
