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

-- Work started from the window belongs to the folder of the pane you are in.
local function focusedFolder(cx): string
	local id = cx.session:focused()
	local pane = id and cx.session:pane(id)
	return if pane and pane.cwd and pane.cwd ~= "" then pane.cwd else (tern.getenv("HOME") or "/")
end

-- Capture focus before splitting the tab. Window pane IDs may be tagged for
-- another host, but the omp session ID is the same on that host.
local function openTree(cx)
	local source = cx.session:focused()
	local args = { focusedFolder(cx) }
	for _, agent in cx.agents:list() do
		if agent.pane == source and agent.state ~= "exited" and agent.omp_session_file then
			args[2] = agent.omp_session_file:match("_([%x%-]+)%.jsonl$")
			break
		end
	end
	return cx:new_block("outcomes.tree", args, "beside")
end

tern.command({
	id = "open",
	title = "Open Outcomes S&T Tree",
	icon = "outcomes",
	run = function(cx)
		openTree(cx)
	end,
})

-- Only reuse the split we opened for this particular chat. Host pane IDs can
-- differ from a window's tagged IDs, so give the pair its own address.
local companions = {}
tern.on("pane_closed", function(ev)
	companions[ev.pane] = nil
end)

tern.route.link(function(link, cx)
	if link.url:match("^wm3://chat/%x+/outcome/") then
		for _, block in cx.session:block_types() do
			if block.kind == "wm3.chat" then return nil end -- the wm³ window handles it
		end
		cx:toast("error", "Enable wm³ on this Tern machine to open chats.")
		return { handled = true }
	end
	local chat, project, step = link.url:match("^wm3://outcomes/([a-f0-9]+)/([a-f0-9]+)/([%w_-]*)$")
	if not chat then chat, project, step = link.url:match("^wm3://outcomes/([a-f0-9]+)$"), "", "" end
	if not chat or #chat ~= 12 or (project ~= "" and #project ~= 64) then return nil end
	local source = cx.session:focused()
	if not source then return nil end
	local pair = companions[source]
	local tree = pair and cx.session:pane(pair.pane)
	if tree and tree.block == "outcomes.tree" and tree.tab == cx.session:tab_of(source)
		and pair.project == project and pair.chat == chat then
		cx.layout:focus(pair.pane)
		if step ~= "" or project == "" then
			cx.hosts:send(nil, { op = "reveal_link", token = pair.token, step = step }):next(function(ok, err, here)
				if not ok then here:toast("warning", "Could not select the linked step", err or "Reopen the Outcomes pane.") end
			end)
		end
	else
		local token = string.format("%d-%d-%d", source, tern.now(), math.random(1, 0x7fffffff))
		local pane = cx:new_block("outcomes.tree", { "wm3-chat", chat, project, step, token }, "beside")
		if not pane then
			cx:toast("error", "Enable Outcomes on this Tern machine.")
		else
			companions[source] = { pane = pane, project = project, chat = chat, token = token }
		end
	end
	return { handled = true }
end)

-- Desktop tabs name only their focused pane, so icon.css cannot tell which of a tab's icons
-- are ours. The window can: it gives the panes that show Outcomes the icon by their ids.
local marked = ""
local function markTabs(cx)
	local ids = {}
	for _, pane in cx.session:panes() do
		if pane.block == "outcomes.tree" then
			table.insert(ids, tostring(pane.pane))
		end
	end
	table.sort(ids)
	local now = table.concat(ids, " ")
	if now == marked then return end
	marked = now
	local mask = "var(--outcomes-mark) center / contain no-repeat"
	local tile = "var(--outcomes-mark) center / 68% no-repeat #17191e"
	local rules = {}
	for _, id in ids do
		-- Text-only tabs draw a flat symbol in the text's color, the others an app tile.
		local face = string.format(".tn-face[data-pane='%s'] svg.ico", id)
		local card = string.format(".tn-dk-c[data-pane='%s']", id)
		table.insert(rules, face .. " { background: currentColor; -webkit-mask: " .. mask .. "; mask: " .. mask .. "; }")
		table.insert(rules, face .. " > * { visibility: hidden; }")
		table.insert(rules, card .. " { background: " .. tile .. "; border-radius: 24%; }")
		table.insert(rules, card .. " svg.ico { visibility: hidden; }")
	end
	tern.css("tabs", table.concat(rules, "\n"))
end
tern.on("focus", function(_, cx) markTabs(cx) end) -- a new pane takes the focus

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
	markTabs(cx)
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
	icon = "eye",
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
		local cli, folder = resolvePaths(), focusedFolder(cx)
		cx:prompt({ placeholder = "Step title…", icon = "tree", action = "next" }):next(function(title, err, wcx)
			if err or not title or title == "" then
				return
			end
			local nextCx = wcx or cx
			nextCx:prompt({ placeholder = "Strategy: what objective and why? (optional)", icon = "tree", action = "next" }):next(function(strategy, serr, scx)
				local tacticCx = scx or nextCx
				tacticCx:prompt({ placeholder = "Tactic: how will you advance this strategy? (optional)", icon = "git-branch", action = "create" }):next(function(tactic, terr, tcx)
					local argv = { "python3", cli, "add", title }
					if not serr and strategy and strategy ~= "" then
						table.insert(argv, "--strategy")
						table.insert(argv, strategy)
					end
					if not terr and tactic and tactic ~= "" then
						table.insert(argv, "--tactic")
						table.insert(argv, tactic)
					end
					tern.process.run(argv, { cwd = folder }, function(res, pcx)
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

-- Carly window-plugin integration: expose read/write access to the Outcomes S&T
-- tree through `plugins.outcomes.*` and advertise open panes in Carly's context.
if tern.carly then
	local function runOutcomesJson(cx, args: { string }, call: any, timeoutMs: number?, allowJsonNonZero: boolean?)
		local cli = resolvePaths()
		local argv = { "python3", "-B", cli, "--json" }
		for _, a in args do
			table.insert(argv, a)
		end
		local budget = timeoutMs or 12000
		tern.process.run(argv, { cwd = focusedFolder(cx), timeout_ms = budget }, function(res)
			if res.status ~= 0 then
				if allowJsonNonZero and res.stdout and res.stdout ~= "" then
					local ok, decoded = pcall(tern.json.decode, res.stdout)
					if ok then
						call:reply(decoded)
						return
					end
				end
				local msg = if res.stderr and res.stderr ~= "" then res.stderr else res.stdout
				call:fail(if msg and msg ~= "" then msg else ("outcomes exited with status " .. tostring(res.status)))
				return
			end
			local ok, decoded = pcall(tern.json.decode, res.stdout)
			if ok then
				call:reply(decoded)
			else
				call:reply({ raw = res.stdout })
			end
		end)
		return call:wait(budget + 1000)
	end

	tern.carly.context(function(cx)
		local treePanes = {}
		for _, host in cx.hosts:list() do
			if host.kind == "local" then
				for _, id in host.panes do
					local p = cx.session:pane(id)
					if p and p.block == "outcomes.tree" then
						table.insert(treePanes, tostring(id))
					end
				end
			end
		end
		if #treePanes > 0 then
			return "Outcomes S&T pane open (pane " .. table.concat(treePanes, ", ") .. "). Use plugins.outcomes to list, inspect, steer, advance, or close steps."
		end
		return "Outcomes plugin loaded. Use plugins.outcomes to list, inspect, add, steer, or open the Outcomes S&T tree."
	end)

	tern.carly.export("list", {
		sig = "(include_all?: boolean) -> table",
		doc = "Return the Outcomes S&T tree snapshot (pass true to include done/archived steps).",
	}, function(include_all, cx, call)
		local args = { "list", "--fast" }
		if include_all == true then
			table.insert(args, "--all")
		end
		return runOutcomesJson(cx, args, call, 12000)
	end)

	tern.carly.export("detail", {
		sig = "(id: string) -> table",
		doc = "Return full S&T detail, ancestors, children, sufficiency groups, and context pack for a step id.",
	}, function(id, cx, call)
		if type(id) ~= "string" or id == "" then
			error("detail requires a non-empty step id")
		end
		return runOutcomesJson(cx, { "detail", id }, call, 12000)
	end)

	tern.carly.export("showing", {
		sig = "() -> table",
		doc = "Return the step currently shown in the Outcomes pane in this window.",
	}, function(cx, call)
		return runOutcomesJson(cx, { "showing" }, call, 8000, true)
	end)

	tern.carly.export("add", {
		sig = "(title: string, opts?: {parent?: string, strategy?: string, tactic?: string, disposition?: string, necessity?: string, justification?: string, sufficiency?: string, invalidation?: string}) -> table",
		doc = "Add a top-level or nested Outcomes S&T step.",
	}, function(title, opts, cx, call)
		if type(title) ~= "string" or title == "" then
			error("add requires a non-empty title")
		end
		local args = { "add", title }
		if type(opts) == "table" then
			if type(opts.parent) == "string" and opts.parent ~= "" then
				table.insert(args, "--parent")
				table.insert(args, opts.parent)
			end
			if type(opts.strategy) == "string" and opts.strategy ~= "" then
				table.insert(args, "--strategy")
				table.insert(args, opts.strategy)
			end
			if type(opts.tactic) == "string" and opts.tactic ~= "" then
				table.insert(args, "--tactic")
				table.insert(args, opts.tactic)
			end
			if type(opts.disposition) == "string" and opts.disposition ~= "" then
				table.insert(args, "--disposition")
				table.insert(args, opts.disposition)
			end
			if type(opts.necessity) == "string" and opts.necessity ~= "" then
				table.insert(args, "--necessity")
				table.insert(args, opts.necessity)
			end
			if type(opts.justification) == "string" and opts.justification ~= "" then
				table.insert(args, "--pa")
				table.insert(args, opts.justification)
			end
			if type(opts.sufficiency) == "string" and opts.sufficiency ~= "" then
				table.insert(args, "--sufficiency")
				table.insert(args, opts.sufficiency)
			end
			if type(opts.invalidation) == "string" and opts.invalidation ~= "" then
				table.insert(args, "--invalidation")
				table.insert(args, opts.invalidation)
			end
		end
		return runOutcomesJson(cx, args, call, 12000)
	end)

	tern.carly.export("edit", {
		sig = "(id: string, opts: {title?: string, strategy?: string, tactic?: string, disposition?: string, status?: string, necessity?: string, justification?: string, sufficiency?: string, invalidation?: string}) -> table",
		doc = "Edit S&T fields, disposition, or status on an existing step.",
	}, function(id, opts, cx, call)
		if type(id) ~= "string" or id == "" then
			error("edit requires a non-empty step id")
		end
		if type(opts) ~= "table" then
			error("edit requires an opts table")
		end
		local args = { "edit", id }
		local map = {
			{ "title", "--title" },
			{ "strategy", "--strategy" },
			{ "tactic", "--tactic" },
			{ "disposition", "--disposition" },
			{ "status", "--status" },
			{ "necessity", "--necessity" },
			{ "justification", "--tactic-justification" },
			{ "sufficiency", "--sufficiency" },
			{ "invalidation", "--invalidation" },
		}
		for _, pair in map do
			local val = opts[pair[1]]
			if type(val) == "string" and val ~= "" then
				table.insert(args, pair[2])
				table.insert(args, val)
			end
		end
		return runOutcomesJson(cx, args, call, 12000)
	end)

	tern.carly.export("steer", {
		sig = "(id: string, text: string, stance?: string, answer?: boolean) -> table",
		doc = "Record a decision, note, pause, or hypothesis on a step. Plain steer resumes a paused step; set answer=true to answer a question without lifting a pause.",
	}, function(id, text, stance, answer, cx, call)
		if type(id) ~= "string" or id == "" then
			error("steer requires a non-empty step id")
		end
		if type(text) ~= "string" or text == "" then
			error("steer requires non-empty text")
		end
		local kind = if type(stance) == "string" and stance ~= "" then stance else "steer"
		local args = { "steer", id, kind, text, "--source", "carly" }
		if answer == true then
			table.insert(args, "--answer")
		end
		return runOutcomesJson(cx, args, call, 12000)
	end)

	tern.carly.export("stage", {
		sig = "(id: string, stage: string) -> table",
		doc = "Set or advance a step's Open Horizons stage (aim, problem-space, problem-statement, problem-weave, solution-space, execute, ship, or next).",
	}, function(id, stage, cx, call)
		if type(id) ~= "string" or id == "" then
			error("stage requires a non-empty step id")
		end
		if type(stage) ~= "string" or stage == "" then
			error("stage requires a non-empty stage name")
		end
		return runOutcomesJson(cx, { "stage", id, stage }, call, 12000)
	end)

	tern.carly.export("done", {
		sig = "(id: string) -> table",
		doc = "Mark an Outcomes step done.",
	}, function(id, cx, call)
		if type(id) ~= "string" or id == "" then
			error("done requires a non-empty step id")
		end
		return runOutcomesJson(cx, { "archive", id, "--status", "done" }, call, 12000)
	end)

	tern.carly.export("open", {
		sig = "() -> {opened: boolean}",
		doc = "Open the Outcomes S&T Tree pane beside the active pane.",
	}, function(cx, _call)
		return { opened = openTree(cx) ~= nil }
	end)
end
