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

-- Check the installed host halves without switching windows or dispatching work.
tern.command({
	id = "check-workers",
	title = "Check worker visibility",
	icon = "target",
	run = function(cx)
		local cli, store = resolvePaths()
		tern.process.run({ "python3", "-B", cli, "--store", store, "--json", "worker-scope" },
			{ timeout_ms = 1500 }, function(res, window)
				local ok, scope = pcall(tern.json.decode, res.stdout)
				local here = window or cx
				if not ok or type(scope) ~= "table" or scope.op ~= "observe_workers" then
					here:toast("warning", "Worker check unavailable", "Could not identify this project.")
					return
				end
				for _, host in here.hosts:list() do
					if host.state == "connected" then
						here.hosts:send(host.id, scope, { timeout_ms = 3200 }):next(function(report, err, wcx)
							local target = wcx or here
							if err or type(report) ~= "table" or type(report.workers) ~= "table"
								or (report.coverage ~= "complete" and report.coverage ~= "partial") then
								local reason = if type(report) == "table" then report.reason else nil
								target:toast("warning", host.name, err or reason or "Unavailable")
								return
							end
							local working = 0
							for _, worker in report.workers do
								if worker.working == true then
									working += 1
								end
							end
							target:toast("info", host.name, string.format("%d working · %d observed · %s",
								working, #report.workers, report.coverage))
						end)
					end
				end
			end)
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
