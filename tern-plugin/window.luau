--!strict
-- Window half for the Tern Outcomes plugin: Command Palette entries to open the
-- Outcomes S&T tree block beside the active pane or add a top-level S&T step.

local function resolvePaths(): (string, string)
	local cli = tern.getenv("OUTCOMES_CLI")
	if not cli or cli == "" then
		local direct = tern.plugin.dir .. "/cli/outcomes.py"
		cli = if tern.fs.exists(direct) then direct else (tern.plugin.dir .. "/../cli/outcomes.py")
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

-- Only the window knows which peers are connected. Publish observations to its
-- local tree blocks, never as registrations or command targets.
local cachedRevision, cachedScope
local round = 0
local saved: { [string]: boolean } = {}
local nextInventory = 0

-- hosts:list() describes this window. A saved host that isn't attached must
-- not disappear from coverage when another peer is still answering.
local function includeDisconnected(peers)
	if tern.now() >= nextInventory then
		nextInventory = tern.now() + 60000
		tern.process.run({ "tern", "remote", "hosts" }, { timeout_ms = 1500 }, function(res)
			if res.status ~= 0 then return end
			local names = {}
			for name in string.gmatch(res.stdout, "[^\t\n]+\t([^\r\n]+)") do
				names[name] = true
			end
			saved = names
		end)
	end
	local attached = {}
	for _, host in peers do
		attached[host.name] = true
		saved[host.name] = true
	end
	for name in saved do
		if not attached[name] then
			table.insert(peers, { id = -1, name = name, state = "offline" })
		end
	end
end

local function pollWorkers(cx)
	tern.timer(4500, pollWorkers)
	round += 1
	local turn = round
	local started = tern.now()
	local panes, peers = tern.json.array(), tern.json.array()
	for _, host in cx.hosts:list() do
		if host.kind == "local" then
			for _, id in host.panes do
				local p = cx.session:pane(id)
				if p and p.block == "outcomes.tree" then
					table.insert(panes, tostring(id))
				end
			end
		else
			table.insert(peers, { id = host.id, name = host.name, state = host.state })
		end
	end
	if #panes == 0 then return end
	includeDisconnected(peers)
	if #peers == 0 then return end
	local cli, store = resolvePaths()
	local ok, rev = pcall(tern.fs.read, store .. "/.revision")
	local revision = if ok then tonumber(rev) else nil
	local function check(scope, window)
		if turn ~= round then return end
		local function publish(peer, report, here)
			if turn ~= round then return end
			here.hosts:send("local", {
				op = "worker_view", panes = panes, machine = peer.name, slot = peer.id,
				report = report, revision = revision, peers = peers, started = started,
			}):next(function() end)
		end
		for _, peer in peers do
			if peer.state ~= "connected" or not scope then
				publish(peer, { coverage = if peer.state == "connected" then "unavailable" else "offline" }, window)
			else
				window.hosts:send(peer.id, scope, { timeout_ms = 3200 }):next(function(report, err, here)
					publish(peer, if err or not report then { coverage = "unavailable" } else report, here or window)
				end)
			end
		end
	end
	local connected = false
	for _, peer in peers do
		if peer.state == "connected" then
			connected = true
			break
		end
	end
	if not connected then
		check(nil, cx)
		return
	end
	if cachedScope and revision and revision == cachedRevision then
		check(cachedScope, cx)
		return
	end
	tern.process.run({ "python3", "-B", cli, "--store", store, "--json", "worker-scope" },
		{ timeout_ms = 1100 }, function(res, window)
			if turn ~= round then return end
			local valid, scope = pcall(tern.json.decode, res.stdout)
			cachedRevision = revision
			cachedScope = if valid and type(scope) == "table" and scope.op == "observe_workers" then scope else nil
			check(cachedScope, window or cx)
		end)
end
tern.timer(300, pollWorkers)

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
				local hosts = here.hosts:list()
				local pending = #hosts
				local results = {}
				local incomplete = false
				local function finish(i, summary, target)
					results[i] = hosts[i].name .. ": " .. summary
					pending -= 1
					if pending == 0 then
						target:toast(if incomplete then "warning" else "info",
							"Workers · active / observed", table.concat(results, "   ·   "))
					end
				end
				for i, host in hosts do
					if host.state ~= "connected" then
						incomplete = true
						finish(i, "offline", here)
						continue
					end
					here.hosts:send(host.id, scope, { timeout_ms = 3200 }):next(function(report, err, wcx)
						local target = wcx or here
						if err or type(report) ~= "table" or type(report.workers) ~= "table"
							or (report.coverage ~= "complete" and report.coverage ~= "partial") then
							incomplete = true
							finish(i, "unavailable", target)
							return
						end
						local partial = report.coverage == "partial"
						incomplete = incomplete or partial
						if #report.workers == 0 then
							finish(i, if partial then "unknown" else "none", target)
							return
						end
						local working = 0
						for _, worker in report.workers do
							if worker.working == true then
								working += 1
							end
						end
						finish(i, string.format("%d/%d%s", working, #report.workers, if partial then " partial" else ""), target)
					end)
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
