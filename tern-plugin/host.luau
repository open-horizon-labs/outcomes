--!strict
-- Service half for the Tern Outcomes plugin (`outcomes.tree` block).
--
-- Owns state, CLI persistence, 750ms external-revision sync, and serializable
-- `model(state, cx)` consumed by `ui.luau` (`[ui.main]` PaneUI bundle) on
-- Desktop, Web, and Tern iOS.

type Checkpoint = {
	recordedAt: string?,
	hostId: string?,
	lastDecision: string?,
	openBlocker: string?,
	nextStep: string?,
}

type AdversarialCheck = {
	id: string?,
	kind: string?,
	stage: string?,
	verdict: string?,
	summary: string?,
	at: string?,
}

type SessionInfo = {
	hasExisting: boolean?,
	hasLivePane: boolean?,
	livePaneId: string?,
	working: boolean?,
	savedSessionId: string?,
	tetherChatId: string?,
	summary: string?,
}

type CoherenceInfo = {
	decisionPrompt: string?,
	needsJudgment: boolean?,
	blocked: boolean?,
	latestCheckpoint: Checkpoint?,
}

-- What a step's agent has been asked to do (`outcomes next`, `outcomes update`, `outcomes wrap-up`): `takenAt` is
-- empty while the agent has not picked it up.
type StepRequest = {
	id: string?,
	kind: string?,
	stage: string?,
	takenAt: string?,
	finishedAt: string?,
	notBefore: number?,
	countdown: number?,
}

type OutcomeNode = {
	id: string,
	title: string,
	parentId: string?,
	depth: number?,
	order: number?,
	status: string?,
	disposition: string?,
	strategy: string?,
	tactic: string?,
	necessity: string?,
	parallelAssumption: string?,
	sufficiency: string?,
	invalidationSignal: string?,
	sufficiencyGroup: string?,
	sufficiencyGroups: { { id: string, coverageClaim: string?, knownGap: string? } }?,
	decisionPrompt: string?,
	ohStage: string?,
	stage: string?,
	repos: { any }?,
	preferredHost: string?,
	peer: string?,
	refs: { string }?,
	stateOfPlay: any?,
	requiredCapabilities: { string }?,
	tetherPeer: string?,
	tetherChatId: string?,
	session: SessionInfo?,
	coherence: CoherenceInfo?,
	lastCheckpoint: Checkpoint?,
	adversarialChecks: { AdversarialCheck }?,
	notes: { any }?,
	request: StepRequest?,
	assignment: { takenAt: string?, answeredAt: string?, failedAt: string?, unconfirmedAt: string? }?,
	autopilot: boolean?,
	autopilotWait: string?,
	updatedAt: string?,
}

-- What an owner last said about one reference.
type Said = { entry: any, at: number, raw: string }
-- One half of "Serves no step": the chats, or the issues, no step points at.
type Loose = { entries: { any }, coverage: { any }, at: number, read: boolean, busy: boolean, raw: string, failed: string?, note: string? }

-- A reference is not a workflow target. Only chat-links and a confirmed
-- chat-workflow response supply the binding, never the saved pane or client.
type OriginChat = { id: string, treeKey: string, boundStep: string?, busyStep: string?, requestSeq: number? }

type State = {
	cliPath: string,
	folder: string, -- the folder whose tree this panel shows
	folderChosen: boolean, -- false: `folder` is only where Tern started the panel
	sourceSession: string?, -- only for the initial lookup, never after a navigation or restore
	restored: boolean,
	linkChoices: any?,
	storePath: string, -- "" until that tree is found
	storeName: string,
	copyProblem: string?, -- why this tree's second copy is not up to date; "" when it is
	computerTree: boolean, -- remote worker reports are only collected for this computer's tree
	loaded: boolean,
	loading: boolean,
	refreshSeq: number,
	failedRevision: number?,
	error: string?,
	revision: number,
	here: string,
	tetherOnline: boolean,
	-- Why to want Tether and whom to ask, where it is not set up on this computer; empty where it is.
	tetherHelp: { string },
	-- Counts the pane's requests to open a menu from another menu.
	menuTick: number,
	nodes: { OutcomeNode },
	byId: { [string]: OutcomeNode },
	childrenByParent: { [string]: { OutcomeNode } },
	zoomId: string?,
	viewMode: "outline" | "map",
	showDone: boolean,
	expanded: { [string]: boolean },
	busyId: string?,
	-- Steps whose computer is being got ready, by id; a repeat of one is ignored meanwhile.
	preparing: { [string]: string },
	-- Steps an agent is being started for on another computer, by id.
	sending: { [string]: boolean },
	-- The last step nothing was opened for, and why; kept until dismissed, until opening it
	-- succeeds, or until looking again finds nothing in the way.
	refused: { id: string, title: string, check: string?, problems: { string } }?,
	-- What became of starts on other computers that did not simply work, by step id; each
	-- kept until dismissed or another start of that step.
	notices: { [string]: { id: string, heading: string, problems: { string } } },
	recheckTick: number?,
	rechecking: boolean?,
	-- The latest answer to a pane asking which agent a step can use (see `offerAgentTabs`).
	agentChoice: { seq: number, id: string, kind: string, tabs: { any } }?,
	-- The step menu's rows for the owner's other computers, filled as each one answers.
	machines: { seq: number, id: string, rows: { any } }?,
	choiceSeq: number,
	-- The Tern window that last sent an event, and the open agent tabs serving the zoomed
	-- step or the steps under it (`step-tabs`), grouped by repo, for the step `id`.
	windowKey: string?,
	stepTabs: { id: string, repos: { any }, raw: string }?,
	-- Tabs open and close without the store changing, so the watcher asks again every few ticks.
	tabsTick: number?,
	tabsBusy: boolean?,
	workers: { [string]: { any } },
	workersBelow: { [string]: { any } },
	remote: { [string]: { any } },
	remoteBelow: { [string]: { any } },
	chatActivity: { [string]: any },
	linked: { [string]: { any } },
	linkedBelow: { [string]: { any } },
	peerReports: { [string]: any },
	peerLimits: string,
	remoteDirty: boolean?,
	paneKey: string,
	helpers: { [string]: { any } },
	helpersBelow: { [string]: { any } },
	localLimit: string,
	workersRaw: string?,
	workersBusy: boolean?,
	-- What Tether, GitHub and wm³ say, kept in memory only and asked again as it ages.
	said: { [string]: Said },
	saying: { [string]: boolean },
	loose: { chat: Loose, issue: Loose },
	linking: string?,
	-- The wm³ chat this panel was opened from and the tree it asked for; nil when opened otherwise.
	chat: OriginChat?,
	companion: string?,
	block: BlockCx,
	reveal: string?, -- a step to select once the steps are read, if it still points at that chat
	chatNotice: string?,
	lastRetired: { id: string, title: string, note: string? }?,
	undoTimer: TimerHandle?,
	-- Wrap-ups whose agent tab is waiting to be closed (see `closeWrappedTabs`)
	wrapChecking: boolean,
	wrapTicks: number,
	wrapNoted: { [string]: string },
	watcher: TimerHandle?,
	countdownTimer: TimerHandle?,
	unmounted: boolean,
}

local OH_STAGES: { { id: string, label: string } } = {
	{ id = "aim", label = "Aim" },
	{ id = "problem-space", label = "Problem" },
	{ id = "solution-space", label = "Solution" },
	{ id = "execute", label = "Build" },
	{ id = "ship", label = "Ship" },
}

local STAGE_ALIAS: { [string]: string } = {
	aim = "aim",
	["problem-space"] = "problem-space",
	["problem-statement"] = "problem-space",
	["problem-weave"] = "problem-space",
	["solution-space"] = "solution-space",
	execute = "execute",
	ship = "ship",
}

local function normalizeStage(raw: string?): string
	if not raw or raw == "" then
		return "aim"
	end
	return STAGE_ALIAS[raw] or "aim"
end

local function stageIndex(raw: string?): number
	local id = normalizeStage(raw)
	for i, item in OH_STAGES do
		if item.id == id then
			return i
		end
	end
	return 1
end

local function stageLabel(raw: string?): string
	return OH_STAGES[stageIndex(raw)].label
end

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

-- First-run setup after `tern plugin install`: link the omp plugin, ~/.local/bin/outcomes,
-- the outcomes skill, and any missing Open Horizons workflow skills. Skipped under test
-- harnesses (which set OUTCOMES_CLI) or when OUTCOMES_NO_AUTO_INSTALL is non-empty.
local autoInstallStarted = false
local function ensureInstalled()
	if autoInstallStarted then
		return
	end
	autoInstallStarted = true
	local overrideCli = tern.getenv("OUTCOMES_CLI")
	local disabled = tern.getenv("OUTCOMES_NO_AUTO_INSTALL")
	if (overrideCli and overrideCli ~= "") or (disabled and disabled ~= "") then
		return
	end
	local cli = resolvePaths()
	tern.process.run({ "python3", "-B", cli, "install", "--skip-tern" }, { timeout_ms = 120000 }, function(_res)
	end)
end

tern.timer(50, ensureInstalled)

-- Transient, display-only reports. No remote value enters workers, stepTabs,
-- assignment or the command path. A closing block takes its reports with it.
local mounted: { [string]: State } = {}
local function receiveView(view: any)
	if type(view.panes) ~= "table" or type(view.peers) ~= "table" or type(view.machine) ~= "string"
		or type(view.slot) ~= "number" or type(view.report) ~= "table" or type(view.started) ~= "number" then
		return
	end
	local key = tostring(view.slot) .. ":" .. view.machine
	local present = {}
	for _, peer in view.peers do
		if type(peer) ~= "table" or type(peer.name) ~= "string" or type(peer.id) ~= "number" then return end
		present[tostring(peer.id) .. ":" .. peer.name] = true
	end
	if not present[key] then return end
	local raw = tern.json.encode(view.report)
	for _, id in view.panes do
		local state = mounted[id]
		if not state or not state.computerTree or (view.revision and view.revision ~= state.revision) then continue end
		local previous = state.peerReports[key]
		if previous and previous.raw and previous.started >= view.started then continue end
		for k in state.peerReports do
			if not present[k] then
				state.peerReports[k] = nil
				state.remoteDirty = true
			end
		end
		if previous and previous.raw == raw then
			previous.started = view.started
			previous.untilMs = tern.now() + 9000
		else
			state.peerReports[key] = {
				raw = raw, machine = view.machine, slot = view.slot, report = view.report,
				started = view.started, untilMs = tern.now() + 9000,
			}
			state.remoteDirty = true
		end
	end
end

-- A connected window may refocus its companion, never supply a command or store.
local revealLink: (state: State, step: string) -> ()
tern.on("message", function(ev, _cx)
	local request = ev.data
	if type(request) == "table" and request.op == "reveal_link" then
		for _, state in mounted do
			if state.companion and state.companion == request.token and type(request.step) == "string" then
				revealLink(state, request.step)
				return true
			end
		end
		return false
	end
	if type(request) == "table" and request.op == "worker_view" then
		receiveView(request)
		return true
	end
	if type(request) ~= "table" or request.op ~= "observe_workers" then
		return { coverage = "unavailable", reason = "unsupported request" }
	end
	local panes = tern.json.array()
	for _, pane in tern.pane.list() do
		table.insert(panes, tostring(pane.pane))
	end
	local cli, store = resolvePaths()
	local input = tern.json.encode({ request = request, panes = panes })
	if #input > 262144 then
		return { coverage = "unavailable", reason = "request too large" }
	end
	tern.process.run({ "python3", "-B", cli, "--store", store, "--json", "worker-observation" },
		{ stdin = input, timeout_ms = 2600 }, function(res)
			if res.status == 0 then
				local ok, report = pcall(tern.json.decode, res.stdout)
				if ok and type(report) == "table" and type(report.coverage) == "string" then
					ev:reply(report)
					return
				end
			end
			ev:reply({ coverage = "unavailable", reason = "worker check failed" })
		end)
	return nil
end)

local function friendlyError(stderr: string?, fallback: string): string
	if string.find(stderr or "", "revision conflict", 1, true) then
		return "Changed elsewhere; refreshed."
	end
	local trimmed = string.gsub(stderr or "", "^%s*(.-)%s*$", "%1")
	trimmed = string.gsub(trimmed, "^error:%s*", "")
	return trimmed ~= "" and trimmed or fallback
end

local function nodeStage(n: OutcomeNode): string
	return normalizeStage(n.ohStage or n.stage)
end

local function nodeCheckpoint(n: OutcomeNode): Checkpoint
	if n.coherence and n.coherence.latestCheckpoint then
		return n.coherence.latestCheckpoint
	end
	return n.lastCheckpoint or {}
end

local function isDone(n: OutcomeNode): boolean
	return n.status == "done" or n.status == "archived"
end

local function isClosed(n: OutcomeNode): boolean
	return isDone(n) or n.disposition == "rejected"
end

local function hasHold(n: OutcomeNode): boolean
	return n.status == "paused" or (n.stateOfPlay ~= nil and (n.stateOfPlay.blocker or "") ~= "")
end

local function needsAttention(n: OutcomeNode): boolean
	local cp = nodeCheckpoint(n)
	return n.status == "blocked"
		or n.status == "needs_judgment"
		or (n.decisionPrompt ~= nil and n.decisionPrompt ~= "")
		or (cp.openBlocker ~= nil and cp.openBlocker ~= "")
end

local function chatEligible(state: State, node: OutcomeNode): boolean
	local step: OutcomeNode? = node
	while step do
		-- A finished parent can still have active work below it.
		if (step == node and (step.status or "active") ~= "active")
			or hasHold(step) or needsAttention(step) or step.disposition == "candidate"
			or step.disposition == "deferred" or step.disposition == "rejected" then
			return false
		end
		step = if step.parentId then state.byId[step.parentId] else nil
	end
	return true
end

local function isBuilding(n: OutcomeNode): boolean
	return nodeStage(n) == "execute" and not isClosed(n) and not hasHold(n) and not needsAttention(n)
		and n.disposition ~= "deferred" and n.disposition ~= "candidate"
end

local function nodeDecisionPrompt(n: OutcomeNode): string
	if not needsAttention(n) then
		return ""
	end
	if n.decisionPrompt and n.decisionPrompt ~= "" then
		return n.decisionPrompt
	end
	local cp = nodeCheckpoint(n)
	if cp.openBlocker and cp.openBlocker ~= "" then
		return cp.openBlocker
	end
	if n.coherence and n.coherence.decisionPrompt and n.coherence.decisionPrompt ~= "" then
		return n.coherence.decisionPrompt
	end
	return ""
end

local function sortWeight(n: OutcomeNode): number
	if isClosed(n) then
		return 4
	elseif n.status == "paused" then
		return 3
	elseif needsAttention(n) then
		return 1
	end
	return 2
end

local function rebuildIndex(state: State)
	state.byId = {}
	state.childrenByParent = {}
	for _, n in state.nodes do
		state.byId[n.id] = n
	end
	for _, n in state.nodes do
		local key = (n.parentId and n.parentId ~= "" and state.byId[n.parentId]) and n.parentId or "__root__"
		if not state.childrenByParent[key] then
			state.childrenByParent[key] = {}
		end
		table.insert(state.childrenByParent[key], n)
	end
	-- Keep decision-needed & active branches ahead of paused/done branches
	for _, list in state.childrenByParent do
		table.sort(list, function(a, b)
			local wa, wb = sortWeight(a), sortWeight(b)
			if wa ~= wb then
				return wa < wb
			end
			return (a.title or "") < (b.title or "")
		end)
	end
end

local function getChildren(state: State, parentId: string?): { OutcomeNode }
	local key = (parentId and parentId ~= "") and parentId or "__root__"
	return state.childrenByParent[key] or {}
end

-- Answering a checkpoint cannot clear a recorded hold. Count the two separately.
local function waitingBelow(state: State, rootId: string): (number, number, OutcomeNode?)
	local decisions, holds = 0, 0
	local firstDecision, firstHold = nil :: OutcomeNode?, nil :: OutcomeNode?
	for _, c in getChildren(state, rootId) do
		if not isClosed(c) then
			if needsAttention(c) then
				decisions += 1
				firstDecision = firstDecision or c
			elseif hasHold(c) then
				holds += 1
				firstHold = firstHold or c
			end
			local d, h, nextWait = waitingBelow(state, c.id)
			decisions += d
			holds += h
			if d > 0 then
				firstDecision = firstDecision or nextWait
			else
				firstHold = firstHold or nextWait
			end
		end
	end
	return decisions, holds, firstDecision or firstHold
end

local function countDescendants(state: State, rootId: string): (number, number, number)
	local total, doneCount, closedCount = 0, 0, 0
	for _, c in getChildren(state, rootId) do
		if isClosed(c) then
			closedCount += 1
		end
		if c.disposition ~= "rejected" then
			local st, sd, sc = countDescendants(state, c.id)
			closedCount += sc
			-- A proposal is not work yet: it and its sub-steps stay out of progress.
			if c.disposition ~= "candidate" or isDone(c) then
				total += 1 + st
				doneCount += sd + (if isDone(c) then 1 else 0)
			end
		end
	end
	return total, doneCount, closedCount
end

local function workingCount(workers: { any }?): number
	local count = 0
	if workers then
		for _, worker in workers do
			if worker.working == true then
				count += 1
			end
		end
	end
	return count
end

local function groupedBelow(state: State, byStep: { [string]: { any } }): { [string]: { any } }
	local below: { [string]: { any } } = {}
	for id, workers in byStep do
		local node = state.byId[id]
		if node then
			for _, worker in workers do
				worker.stepTitle = node.title
			end
		end
		while node and not isClosed(node) and node.parentId and node.parentId ~= "" do
			local parent = state.byId[node.parentId]
			if not parent or isClosed(parent) then
				break
			end
			local group = below[parent.id]
			if not group then
				group = {}
				below[parent.id] = group
			end
			for _, worker in workers do
				table.insert(group, worker)
			end
			node = parent
		end
	end
	for _, group in below do
		table.sort(group, function(a, b)
			if (a.working == true) ~= (b.working == true) then
				return a.working == true
			end
			if a.slot ~= b.slot then return a.slot < b.slot end
			return (a.paneId or a.run) < (b.paneId or b.run)
		end)
	end
	return below
end

local CHAT_TTL_MS = 10000

-- Reuse the swarm read for "Serves no step". A chat reference is not a
-- pane, a launch target, or another worker to add to the head count.
local function rollUpChats(state: State)
	local linked: { [string]: { any } } = {}
	for _, node in state.nodes do
		for _, ref in node.refs or {} do
			local chat = state.chatActivity[ref]
			if type(chat) == "table" and (chat.state == "working" or chat.state == "question")
				and type(chat.where) == "string" and chat.where ~= "" then
				local list = linked[node.id] or tern.json.array()
				linked[node.id] = list
				table.insert(list, {
					ref = ref, where = chat.where, state = chat.state, run = node.id .. ":" .. ref,
				})
			end
		end
	end
	state.linked = linked
	state.linkedBelow = groupedBelow(state, linked)
end

local function rollUpWorkers(state: State)
	state.workersBelow = groupedBelow(state, state.workers)
	state.helpersBelow = groupedBelow(state, state.helpers)
	state.remoteBelow = groupedBelow(state, state.remote)
end

local function activity(state: State, id: string): (number, number)
	return workingCount(state.workers[id]) + workingCount(state.remote[id]) + workingCount(state.helpers[id]),
		workingCount(state.workersBelow[id]) + workingCount(state.remoteBelow[id]) + workingCount(state.helpersBelow[id])
end

local function hasWorker(state: State, id: string): boolean
	local workers = state.workers[id]
	return workers ~= nil and #workers > 0
end

local function refreshRemote(state: State, cx: BlockCx)
	local now = tern.now()
	for _, peer in state.peerReports do
		if peer.raw and now >= peer.untilMs then
			peer.raw = nil
			peer.report = { coverage = "stale" }
			state.remoteDirty = true
		end
	end
	if not state.remoteDirty then return end
	state.remoteDirty = false
	local limits = {}
	local remote: { [string]: { any } } = {}
	for _, peer in state.peerReports do
		local report = peer.report
		local covered = report.coverage == "complete" or report.coverage == "partial"
		if not covered or type(report.workers) ~= "table" then
			local reason = if report.coverage == "offline" then "offline" elseif report.coverage == "stale" then "stale" else "unavailable"
			table.insert(limits, peer.machine .. " " .. reason)
			continue
		end
		local partial = report.coverage == "partial"
		local seen = {}
		for _, w in report.workers do
			if type(w) ~= "table" or type(w.outcomeId) ~= "string" or not state.byId[w.outcomeId]
				or type(w.paneId) ~= "string" or not string.match(w.paneId, "^%d+$") or seen[w.paneId]
				or type(w.sessionId) ~= "string" or w.sessionId == "" or type(w.title) ~= "string"
				or type(w.windowKey) ~= "string" then
				partial = true
				continue
			end
			seen[w.paneId] = true
			if type(w.working) ~= "boolean" then partial = true end
			local list = remote[w.outcomeId] or tern.json.array()
			remote[w.outcomeId] = list
			-- Deliberately omit the session id and action target from the UI model.
			table.insert(list, {
				slot = peer.slot, machine = peer.machine, paneId = w.paneId,
				title = w.title, windowKey = w.windowKey, working = w.working == true,
				unknown = type(w.working) ~= "boolean",
			})
		end
		if partial then table.insert(limits, peer.machine .. " partial") end
	end
	table.sort(limits)
	state.peerLimits = table.concat(limits, " · ")
	state.remote = remote
	state.remoteBelow = groupedBelow(state, remote)
	cx:render()
end

local function buildAncestors(state: State, nodeId: string?): { any }
	local chain: { OutcomeNode } = {}
	local curId = nodeId
	local guard = 0
	while curId and guard < 64 do
		local n = state.byId[curId]
		if not n then
			break
		end
		table.insert(chain, 1, n)
		curId = n.parentId
		guard += 1
	end
	-- Exclude the focused node itself (last item) so ancestors = root -> parent
	local out = tern.json.array()
	for i = 1, #chain - 1 do
		local a = chain[i]
		local stId = nodeStage(a)
		local working, workingBelow = activity(state, a.id)
		table.insert(out, {
			id = a.id,
			title = a.title,
			stage = stageLabel(stId),
			stageId = stId,
			status = a.status or "active",
			isClosed = isClosed(a),
			isBuilding = isBuilding(a),
			working = working,
			workingBelow = workingBelow,
			depth = i - 1,
		})
	end
	return out
end

local function seedDefaults(state: State)
	-- Auto-expand active nodes that have children so the multi-level tree is
	-- immediately visible on open; keep Done branches collapsed by default.
	for _, n in state.nodes do
		if state.expanded[n.id] == nil then
			local kids = getChildren(state, n.id)
			if #kids > 0 and not isClosed(n) then
				state.expanded[n.id] = true
			end
		end
	end
end

local function reconcileZoom(state: State, preferredZoomId: string?, firstLoad: boolean)
	seedDefaults(state)
	if preferredZoomId and state.byId[preferredZoomId] then
		state.zoomId = preferredZoomId
		return
	end
	if state.zoomId and not state.byId[state.zoomId] then
		state.zoomId = nil
	end
	-- When there is a single top-level root, enter it automatically on first load
	-- so you land directly on its Strategy/Tactic hierarchy without an extra click.
	if firstLoad and not state.restored and not state.zoomId then
		local roots = getChildren(state, nil)
		if #roots == 1 then
			state.zoomId = roots[1].id
		end
	end
end

local function isChatId(id: string): boolean
	return #id == 12 and string.match(id, "^[0-9a-f]+$") ~= nil
end

local function isStepId(id: string): boolean
	return string.match(id, "^[%w_-]+$") ~= nil
end

local function pointsAtChat(n: OutcomeNode, chatId: string): boolean
	return table.find(n.refs or {}, "chat:" .. chatId) ~= nil
end

-- Selects the step a chat asked for, only while that step still points at the chat.
local function revealStep(state: State)
	local chat, id = state.chat, state.reveal
	if not chat or not id then
		return
	end
	state.reveal = nil
	local node = state.byId[id]
	if node and pointsAtChat(node, chat.id) then
		state.zoomId = id
		state.expanded[id] = true
		state.chatNotice = nil
	else
		state.chatNotice = "Step " .. id .. " no longer links this chat, so it was not selected."
	end
end

-- Words for a stage id: "problem-space" -> "problem space".
local function stageWords(id: string): string
	return (string.gsub(id, "-", " "))
end

-- The waiting request of a step as a sentence for the pane; "" when nothing waits.
local function requestNote(n: OutcomeNode): string
	local req = n.request
	if type(req) ~= "table" or (req.takenAt and req.takenAt ~= "") then
		return ""
	end
	if req.kind == "next" then
		if req.countdown then
			local name = stageLabel(req.stage)
			if name == "Problem" then
				name = "Problem " .. string.sub(stageWords(req.stage or "problem-space"), 9)
			end
			return name .. " in " .. tostring(req.countdown) .. "s"
		end
		return "Queued: " .. stageWords(req.stage or "next") .. ". Waiting for the agent to pick it up."
	elseif req.kind == "wrap-up" then
		return "Asked the agent to wrap up. Waiting for it to pick that up."
	elseif req.kind == "update" then
		return "Asked the agent to bring the tree up to date. Waiting for it to pick that up."
	elseif req.kind == "simulate" or req.kind == "dissent" or req.kind == "review" or req.kind == "salvage" then
		return "Queued " .. req.kind .. " in the selected session."
	end
	return ""
end

-- A step whose Tether chat is on another peer runs there, not on this computer.
local function runningOn(state: State, n: OutcomeNode): string
	local peer = n.tetherPeer or n.peer or ""
	return if peer ~= "" and peer ~= state.here then peer else ""
end

local function noticeList(state: State): any
	local list = tern.json.array()
	for _, notice in state.notices do
		table.insert(list, notice)
	end
	return list
end

local function preparingTitles(state: State): any
	local titles = tern.json.array()
	for _, title in state.preparing do
		table.insert(titles, title)
	end
	return titles
end

-- The step's state of play as rows for its details; empty when none is recorded.
local function stateOfPlayRows(n: OutcomeNode): any
	local rows = tern.json.array()
	local s = n.stateOfPlay or {}
	local function add(k: string, v: any)
		if type(v) == "string" and v ~= "" then
			table.insert(rows, { k = k, v = v })
		end
	end
	if n.status == "paused" and n.notes then
		for i = #n.notes, 1, -1 do
			local note = n.notes[i]
			if note.stance == "pause" then
				add("Paused", note.text)
				break
			end
		end
	end
	add("Stands", s.stands)
	add("Waits on", s.blocker)
	local cp = nodeCheckpoint(n)
	local newerNext = (cp.nextStep or "") ~= "" and (cp.recordedAt or "") >= (s.at or "")
	add("Next", if newerNext then cp.nextStep else s.next)
	if not n.stateOfPlay then return rows end
	local code = {}
	for _, w in (if type(s.work) == "table" then s.work else {}) :: { any } do
		local on = if type(w.branch) == "string" then " on " .. w.branch else ""
		table.insert(code, tostring(w.repo) .. on .. " at " .. string.sub(tostring(w.commit), 1, 12))
	end
	add("Code", table.concat(code, "; "))
	add("Recorded", if type(s.age) == "string" and s.age ~= "" then s.age else s.at)
	return rows
end

local function serializeNode(state: State, n: OutcomeNode, includeChildren: boolean, depth: number): any
	local kids = getChildren(state, n.id)
	local totalDesc, doneDesc = countDescendants(state, n.id)
	local pending, held, waitNode = waitingBelow(state, n.id)
	local working, workingBelow = activity(state, n.id)
	local sess = n.session or {}
	local cp = nodeCheckpoint(n)
	local stId = nodeStage(n)
	local isExp = state.expanded[n.id] == true
	local parent = n.parentId and state.byId[n.parentId]
	local coverage, gap = "", ""
	if parent and n.sufficiencyGroup and n.sufficiencyGroup ~= "" then
		for _, group in parent.sufficiencyGroups or {} do
			if group.id == n.sufficiencyGroup then
				coverage, gap = group.coverageClaim or "", group.knownGap or ""
				break
			end
		end
	end
	local serializedKids = tern.json.array()
	local hiddenDone = 0
	if includeChildren then
		for _, child in kids do
			if state.showDone or not isClosed(child) then
				table.insert(serializedKids, serializeNode(state, child, true, depth + 1))
			else
				hiddenDone += 1
			end
		end
	end
	local checks = tern.json.array()
	if n.adversarialChecks then
		for _, ch in n.adversarialChecks do
			table.insert(checks, {
				kind = ch.kind or "",
				stage = stageLabel(ch.stage),
				verdict = ch.verdict or "",
				summary = ch.summary or "",
				at = ch.at or "",
			})
		end
	end
	local repos = tern.json.array()
	if n.repos then
		for _, r in n.repos do
			if type(r) == "string" then
				table.insert(repos, r)
			elseif type(r) == "table" and type(r.name) == "string" then
				table.insert(repos, r.name)
			end
		end
	end
	return {
		id = n.id,
		title = n.title,
		parentId = n.parentId or "",
		depth = depth,
		status = n.status or "active",
		disposition = n.disposition or "",
		isDone = isDone(n),
		isClosed = isClosed(n),
		needsAttention = needsAttention(n),
		strategy = n.strategy or "",
		tactic = n.tactic or "",
		necessity = n.necessity or "",
		stateOfPlay = stateOfPlayRows(n),
		parallelAssumption = n.parallelAssumption or "",
		sufficiency = n.sufficiency or "",
		invalidationSignal = n.invalidationSignal or "",
		coverage = coverage,
		coverageGap = gap,
		decisionPrompt = nodeDecisionPrompt(n),
		stageId = stId,
		stageLabel = stageLabel(stId),
		stageIndex = stageIndex(stId),
		repos = repos,
		preferredHost = n.preferredHost or "",
		tetherPeer = n.tetherPeer or n.peer or "",
		runningOn = runningOn(state, n),
		linked = state.linked[n.id] or tern.json.array(),
		linkedBelow = if not isExp then state.linkedBelow[n.id] or tern.json.array() else tern.json.array(),
		chatLinked = if state.chat and state.zoomId == n.id then pointsAtChat(n, state.chat.id) else nil,
		chatEligible = if state.chat and (state.zoomId == n.id or state.chat.boundStep == n.id)
			then chatEligible(state, n) else nil,
		requestNote = requestNote(n),
		updateAsked = type(n.request) == "table" and n.request.kind == "update"
			and (n.request.takenAt == nil or n.request.takenAt == ""),
		countdown = n.request and n.request.countdown,
		assignment = n.assignment,
		autopilot = n.autopilot == true,
		autopilotWait = n.autopilotWait or "",
		hasLivePane = hasWorker(state, n.id),
		hasExistingSession = sess.hasExisting == true,
		isBuilding = isBuilding(n),
		workers = state.workers[n.id] or tern.json.array(),
		helpers = state.helpers[n.id] or tern.json.array(),
		helpersBelow = if not isExp then state.helpersBelow[n.id] or tern.json.array() else tern.json.array(),
		workersBelow = if not isExp then state.workersBelow[n.id] or tern.json.array() else tern.json.array(),
		remote = state.remote[n.id] or tern.json.array(),
		remoteBelow = if not isExp then state.remoteBelow[n.id] or tern.json.array() else tern.json.array(),
		working = working,
		workingBelow = workingBelow,
		sessionSummary = sess.summary or "",
		lastDecision = cp.lastDecision or "",
		openBlocker = cp.openBlocker or "",
		directChildCount = #kids,
		hiddenDone = hiddenDone,
		totalDescendants = totalDesc,
		doneDescendants = doneDesc,
		pendingDecisions = pending,
		holdsBelow = held,
		onHold = hasHold(n),
		waitingBelowId = waitNode and waitNode.id or "",
		waitingBelowTitle = waitNode and waitNode.title or "",
		expanded = isExp,
		checks = checks,
		children = serializedKids,
	}
end

-- How long what an owner said is used before it is asked again.
local ISSUE_TTL_MS = 120000

-- A JSON null or a missing field is "" to the pane.
local function plainEntry(e: any): any
	local function text(v: any): string
		return if type(v) == "string" then v else ""
	end
	return {
		ref = text(e.ref),
		kind = text(e.kind),
		title = text(e.title),
		state = text(e.state),
		where = text(e.where),
		error = text(e.error),
		pull = e.pull == true,
	}
end

-- The focused step's references, each with what its owner last said.
local function refsModel(state: State, node: OutcomeNode?): { any }
	local out = tern.json.array()
	for _, ref in (node and node.refs) or {} do
		local kind = string.match(ref, "^(%a+):") or ""
		local said = state.said[ref]
		-- One read long ago (the step was not on screen since) is not shown as how things are now.
		local fresh = said ~= nil and tern.now() - said.at < 2 * (if kind == "chat" then CHAT_TTL_MS else ISSUE_TTL_MS)
		table.insert(out, if said and fresh then said.entry else { ref = ref, kind = kind, pending = true })
	end
	return out
end

-- "Serves no step": what was last read, less what a step has come to point at since.
local function looseModel(state: State): any
	local pointed: { [string]: boolean } = {}
	for _, n in state.nodes do
		for _, ref in n.refs or {} do
			pointed[ref] = true
		end
	end
	local out = {}
	for kind, part in state.loose :: { [string]: Loose } do
		local items = tern.json.array()
		for _, e in part.entries do
			if not pointed[e.ref] then
				table.insert(items, e)
			end
		end
		local missing = tern.json.array()
		if part.failed then
			table.insert(missing, (if kind == "chat" then "Chats" else "Issues") .. " could not be read: " .. part.failed)
		end
		for _, c in part.coverage do
			if kind == "chat" and c.answered ~= true then
				table.insert(missing, tostring(c.member) .. " did not answer, so its chats may be missing.")
			elseif kind == "issue" and type(c.reason) == "string" then
				table.insert(missing, tostring(c.repo) .. ": " .. c.reason)
			end
		end
		if part.note then
			table.insert(missing, part.note)
		end
		-- As with a step's references, a list read long ago is not shown as how things are now.
		local stale = part.read and tern.now() - part.at >= 2 * (if kind == "chat" then CHAT_TTL_MS else ISSUE_TTL_MS)
		out[kind] = {
			items = if stale then tern.json.array() else items,
			missing = if stale then tern.json.array() else missing,
			stale = stale,
			-- Nothing to say until an owner was asked: none is where Tether is not set up
			-- or no step names a GitHub repository.
			asked = part.read and (#part.coverage > 0 or part.failed ~= nil),
		}
	end
	return out
end

-- Invalidate a second click from the same view even if the CLI has already replied.
local function workflowKey(chat: OriginChat): string
	return chat.treeKey .. "-" .. tostring(chat.requestSeq or 0)
end

local function chatModel(state: State, chat: OriginChat): any
	local linked = false
	for _, n in state.nodes do
		if pointsAtChat(n, chat.id) then
			linked = true
			break
		end
	end
	return {
		id = chat.id, workflowKey = workflowKey(chat), linked = linked, notice = state.chatNotice or "",
		boundStep = chat.boundStep or "", busyStep = chat.busyStep or "",
	}
end

local function buildModel(state: State): any
	if state.linkChoices then return { loaded = true, linkChoices = state.linkChoices.model } end
	local roots = getChildren(state, nil)
	local focused = state.zoomId and state.byId[state.zoomId] or nil

	local allDecisions = tern.json.array()
	local function addDecisions(nodes: { OutcomeNode }, parentTitle: string)
		for _, n in nodes do
			if not isClosed(n) then
				if needsAttention(n) then
					table.insert(allDecisions, {
						id = n.id,
						title = n.title,
						parentTitle = parentTitle,
						decisionPrompt = nodeDecisionPrompt(n),
					})
				end
				addDecisions(getChildren(state, n.id), n.title)
			end
		end
	end
	addDecisions(roots, "")

	-- Closed steps and their branches remain available on request, not in active work.
	local scopeNodes = focused and getChildren(state, focused.id) or roots
	local closedInScope = 0
	local branchNodes = tern.json.array()
	for _, child in scopeNodes do
		if isClosed(child) then
			closedInScope += 1
		else
			local _, _, closedBelow = countDescendants(state, child.id)
			closedInScope += closedBelow
		end
		if state.showDone or not isClosed(child) then
			table.insert(branchNodes, serializeNode(state, child, true, 0))
		end
	end

	local mapRoots = tern.json.array()
	if focused then
		-- In Map mode while zoomed, show focused node as the active root of its local subtree
		-- with ancestors above it.
		table.insert(mapRoots, serializeNode(state, focused, true, 0))
	else
		for _, r in roots do
			if state.showDone or not isClosed(r) then
				table.insert(mapRoots, serializeNode(state, r, true, 0))
			end
		end
	end

	local stages = tern.json.array()
	for i, s in OH_STAGES do
		table.insert(stages, { id = s.id, label = s.label, index = i })
	end

	return {
		loaded = state.loaded,
		loading = state.loading,
		error = state.error or "",
		revision = state.revision,
		here = state.here,
		storeName = state.storeName,
		tetherOnline = state.tetherOnline,
		menuTick = state.menuTick,
		peerLimits = state.peerLimits,
		localLimit = state.localLimit,
		localOnly = not state.computerTree,
		copyProblem = state.copyProblem or "",
		busyId = state.busyId or "",
		refused = state.refused,
		notices = noticeList(state),
		preparing = preparingTitles(state),
		agentChoice = state.agentChoice,
		machines = state.machines,
		stepTabs = if state.stepTabs and focused and state.stepTabs.id == focused.id then state.stepTabs.repos else tern.json.array(),
		viewMode = state.viewMode,
		showDone = state.showDone,
		closedInScope = closedInScope,
		rootCount = #roots,
		totalNodes = #state.nodes,
		zoomId = focused and focused.id or "",
		focused = focused and serializeNode(state, focused, false, 0) or nil,
		ancestors = focused and buildAncestors(state, focused.id) or tern.json.array(),
		branches = branchNodes,
		mapRoots = mapRoots,
		decisions = allDecisions,
		stages = stages,
		lastRetired = state.lastRetired,
		refs = refsModel(state, focused),
		loose = looseModel(state),
		linking = state.linking or "",
		chat = if state.chat then chatModel(state, state.chat) else nil,
	}
end

-- The open agent tabs for the zoomed step; a failed or empty answer shows nothing.
local function fetchStepTabs(state: State, cx: BlockCx)
	local id = state.zoomId
	if not id then
		state.stepTabs = nil
		return
	end
	local argv = { "python3", state.cliPath, "--store", state.storePath, "--json", "step-tabs", id }
	if state.windowKey then
		table.insert(argv, "--window")
		table.insert(argv, state.windowKey)
	end
	state.tabsBusy = true
	tern.process.run(argv, nil, function(res)
		state.tabsBusy = false
		if state.unmounted or state.zoomId ~= id then
			return
		end
		local repos = tern.json.array()
		local raw = ""
		if res.status == 0 then
			local ok, decoded = pcall(tern.json.decode, res.stdout)
			if ok and type(decoded) == "table" and type(decoded.repos) == "table" then
				repos = decoded.repos
				raw = res.stdout
			end
		end
		local before = state.stepTabs
		state.stepTabs = { id = id, repos = repos, raw = raw }
		if before == nil or before.id ~= id or before.raw ~= raw then
			cx:render()
		end
	end)
end

-- Pane activity changes without a store revision. Refresh just the worker snapshot.
local function fetchWorkers(state: State, cx: BlockCx)
	if state.workersBusy or state.unmounted then
		return
	end
	state.workersBusy = true
	tern.process.run({ "python3", state.cliPath, "--store", state.storePath, "--json", "workers" }, { timeout_ms = 5000 }, function(res)
		state.workersBusy = false
		if state.unmounted then
			return
		end
		local raw = if res.status == 0 then res.stdout else ""
		if raw == state.workersRaw then
			return
		end
		local ok, decoded = pcall(tern.json.decode, raw)
		local valid = ok and type(decoded) == "table" and type(decoded.workers) == "table"
		state.workersRaw = raw
		state.workers = if valid then decoded.workers else {}
		state.helpers = if valid and type(decoded.helpers) == "table" then decoded.helpers else {}
		-- Older workers responses include sightings but no coverage. They
		-- can't establish that a step with no sightings is really idle.
		state.localLimit = if not valid or decoded.coverage == "unavailable" then "Local activity unavailable"
			elseif decoded.coverage == "complete" then ""
			elseif decoded.coverage == "partial" then "Local activity partial"
			else "Local coverage unknown"
		rollUpWorkers(state)
		cx:render()
	end)
end

-- Readings of what steps point at. Each runs beside the tree: one that is slow or
-- fails changes only the lines it was asked for.
local READ_TIMEOUT_MS = 60000 -- the CLI's own limits are far shorter
local SAID_GROUPS = {
	{ name = "chat", ttl = CHAT_TTL_MS, kinds = { "chat" } },
	{ name = "slow", ttl = ISSUE_TTL_MS, kinds = { "issue", "concept" } },
}

local function emptyLoose(): Loose
	return { entries = {}, coverage = {}, at = -math.huge, read = false, busy = false, raw = "" }
end

-- Ask about the zoomed step's references that were never read or have aged.
local function fetchSaid(state: State, cx: BlockCx)
	local node = state.zoomId and state.byId[state.zoomId] or nil
	if not node or state.unmounted or state.storePath == "" then
		return
	end
	local now = tern.now()
	for _, group in SAID_GROUPS do
		local asked: { string } = {}
		local stale = false
		for _, ref in node.refs or {} do
			local kind = string.match(ref, "^(%a+):")
			if kind and table.find(group.kinds, kind) then
				table.insert(asked, ref)
				local said = state.said[ref]
				stale = stale or said == nil or now - said.at >= group.ttl
			end
		end
		local key = node.id .. ":" .. group.name
		if stale and not state.saying[key] then
			state.saying[key] = true
			local argv = { "python3", state.cliPath, "--store", state.storePath, "--json", "refs", node.id }
			for _, kind in group.kinds do
				table.insert(argv, "--only")
				table.insert(argv, kind)
			end
			tern.process.run(argv, { timeout_ms = READ_TIMEOUT_MS }, function(res)
				state.saying[key] = nil
				if state.unmounted then
					return
				end
				local answers: { [string]: any } = {}
				local ok, decoded = pcall(tern.json.decode, res.stdout)
				if res.status == 0 and ok and type(decoded) == "table" and type(decoded.refs) == "table" then
					for _, e in decoded.refs do
						answers[e.ref] = plainEntry(e)
					end
				end
				local changed = false
				for _, ref in asked do
					-- Without an answer an earlier one is not repeated: it may no longer be so.
					local entry = answers[ref] or plainEntry({
						ref = ref,
						kind = string.match(ref, "^(%a+):"),
						error = friendlyError(res.stderr, "It could not be read."),
					})
					local raw = tern.json.encode(entry)
					local before = state.said[ref]
					-- One long aged was shown as being read, so the same answer is news to the pane.
					changed = changed or before == nil or before.raw ~= raw or tern.now() - before.at >= 2 * group.ttl
					state.said[ref] = { entry = entry, at = tern.now(), raw = raw }
				end
				if changed then
					cx:render()
				end
			end)
		end
	end
end

-- Ask which chats and open issues no step points at, each half as it ages.
local function fetchLoose(state: State, cx: BlockCx)
	if state.unmounted or not state.loaded or state.storePath == "" or state.viewMode ~= "outline" then
		return
	end
	for kind, ttl in { chat = CHAT_TTL_MS, issue = ISSUE_TTL_MS } do
		local part = (state.loose :: { [string]: Loose })[kind]
		if part.busy or tern.now() - part.at < ttl then
			continue
		end
		part.busy = true
		local argv = { "python3", state.cliPath, "--store", state.storePath, "--json", "unaligned", "--only", kind }
		if kind == "chat" then table.insert(argv, "--with-linked") end
		tern.process.run(argv, { timeout_ms = READ_TIMEOUT_MS }, function(res)
			part.busy = false
			if state.unmounted then
				return
			end
			local aged = tern.now() - part.at >= 2 * ttl
			part.at = tern.now()
			part.read = true
			local field = kind .. "s"
			local ok, decoded = pcall(tern.json.decode, res.stdout)
			local good = res.status == 0 and ok and type(decoded) == "table" and type(decoded.coverage) == "table"
			local failed = if good then nil else friendlyError(res.stderr, "no answer")
			local raw = if good then res.stdout else "failed: " .. tostring(failed)
			if raw == part.raw and not aged then
				return
			end
			part.raw = raw
			part.failed = failed
			part.entries = {}
			part.coverage = {}
			part.note = nil
			if kind == "chat" then
				state.chatActivity = if good and type(decoded.linkedChats) == "table" then decoded.linkedChats else {}
				rollUpChats(state)
			end
			if good then
				for _, e in decoded[field] do
					table.insert(part.entries, plainEntry(e))
				end
				part.coverage = decoded.coverage[field]
				if kind == "chat" and type(decoded.coverage.note) == "string" then
					part.note = decoded.coverage.note
				end
			end
			cx:render()
		end)
	end
end

-- Translate the CLI's wall-clock deadlines to Tern's monotonic clock at load.
-- One timer redraws only when a displayed second changes, never by polling the CLI.
local function startCountdown(state: State, cx: BlockCx, now: number)
	if state.countdownTimer then
		state.countdownTimer:cancel()
		state.countdownTimer = nil
	end
	local offset = tern.now() - now * 1000
	local pending = {}
	for _, node in state.nodes do
		local req = node.request
		if req and req.notBefore and not req.takenAt then
			table.insert(pending, req)
		end
	end
	local function tick()
		local elapsed = tern.now() - offset
		local nextTick = 1001
		for _, req in pending do
			local remaining = req.notBefore * 1000 - elapsed
			local seconds = math.ceil(remaining / 1000)
			req.countdown = if seconds > 0 then seconds else nil
			if seconds > 0 then
				nextTick = math.min(nextTick, remaining - (seconds - 1) * 1000)
			end
		end
		if nextTick <= 1000 then
			state.countdownTimer = tern.timer(math.ceil(nextTick), function()
				state.countdownTimer = nil
				if not state.unmounted then
					tick()
					cx:render()
				end
			end)
		end
	end
	tick()
end

local function readStoreRevision(storePath: string): number?
	local ok, content = pcall(tern.fs.read, storePath .. "/.revision")
	if not ok or type(content) ~= "string" then
		return nil
	end
	local trimmed = string.gsub(content, "%s+", "")
	return tonumber(trimmed)
end

local function loadFailed(state: State, cx: BlockCx, revision: number?, detail: string)
	-- Tern statuses are single-line labels. Keep CLI diagnostics (including
	-- tracebacks) in the panel, never in the status or a repeating toast.
	state.failedRevision = revision
	if state.error ~= detail then
		state.error = detail
		cx:status("error", { msg = "Could not load outcomes" })
	end
	cx:render()
end

-- Forward declaration
local refresh: (state: State, cx: BlockCx, preferredZoomId: string?) -> ()

refresh = function(state: State, cx: BlockCx, preferredZoomId: string?)
	state.loading = true
	state.refreshSeq += 1
	local seq, zoomAtStart = state.refreshSeq, state.zoomId
	-- Retry explicitly or on new data, not every 750 ms on the same error.
	-- Sample before launch so an edit during a failed read still triggers a retry.
	local revision = readStoreRevision(state.storePath)
	tern.process.run(
		{ "python3", state.cliPath, "--store", state.storePath, "--json", "list" },
		nil,
		function(res)
			if state.unmounted or state.refreshSeq ~= seq then return end
			state.loading = false
			if res.status ~= 0 then
				loadFailed(state, cx, revision, friendlyError(res.stderr, "Could not load outcomes"))
				return
			end
			local ok, decoded = pcall(tern.json.decode, res.stdout)
			if not ok or type(decoded) ~= "table" then
				loadFailed(state, cx, revision, "Invalid JSON from outcomes CLI")
				return
			end
			local firstLoad = not state.loaded or #state.nodes == 0
			state.error = nil
			state.failedRevision = nil
			state.loaded = true
			state.revision = tonumber(decoded.revision) or 0
			state.nodes = type(decoded.nodes) == "table" and decoded.nodes or {}
			startCountdown(state, cx, decoded.now or 0)
			state.here = type(decoded.here) == "string" and decoded.here or ""
			state.tetherOnline = decoded.tetherOnline == true
			state.tetherHelp = type(decoded.tetherHelp) == "table" and decoded.tetherHelp or {}
			state.copyProblem = type(decoded.copyProblem) == "string" and decoded.copyProblem or ""
			rebuildIndex(state)
			rollUpWorkers(state)
			rollUpChats(state)
			-- A slow list response must never undo navigation or discard a new draft.
			reconcileZoom(state, if state.zoomId == zoomAtStart then preferredZoomId else nil, firstLoad)
			local selecting = state.reveal ~= nil
			revealStep(state)
			if firstLoad or selecting then cx:save() end
			cx:status("idle", { msg = string.format("%d steps", #state.nodes) })
			cx:render()
			fetchStepTabs(state, cx)
			fetchSaid(state, cx)
			fetchLoose(state, cx)
		end
	)
end

-- `windowKey` is the Tern window the request came from (`ev.window`; "" is the
-- first window). Without it tern acts on the first window, not the one you are in.
-- Longer than the CLI allows itself, so that it is the CLI that ends and says why.
local PREPARE_LIMIT_MS = 30 * 60 * 1000
local PREPARE_TOO_LONG = "Getting this computer ready took more than 30 minutes and was stopped."

-- A refusal (`launch` or `adversarial` exit 3) stays in the pane with its reasons. Returns
-- false when the answer is anything else.
local function keepRefusal(state: State, node: OutcomeNode, res: any, check: string?): boolean
	if res.status ~= 3 then
		return false
	end
	local read, result = pcall(tern.json.decode, res.stdout)
	if not (read and type(result) == "table" and type(result.problems) == "table") then
		return false
	end
	state.refused = { id = node.id, title = node.title, check = check, problems = result.problems }
	return true
end

local function launchSession(state: State, node: OutcomeNode, mode: "open" | "new" | "auto", cx: BlockCx, windowKey: string?)
	if state.busyId == node.id or state.preparing[node.id] then
		return
	end
	state.busyId = node.id
	-- An agent that is already there is only focused: nothing to get ready.
	if mode == "new" or not hasWorker(state, node.id) then
		state.preparing[node.id] = node.title
	end
	cx:render()
	local argv = {
		"python3",
		state.cliPath,
		"--store",
		state.storePath,
		"--json",
		"launch",
		node.id,
		"--tern",
	}
	if mode == "open" then
		table.insert(argv, "--open")
	elseif mode == "new" then
		table.insert(argv, "--new")
	end
	if windowKey then
		table.insert(argv, "--window")
		table.insert(argv, windowKey)
	end
	-- Before opening, the CLI fetches and may clone the step's repositories.
	tern.process.run(argv, { timeout_ms = PREPARE_LIMIT_MS }, function(res)
		state.busyId = nil
		state.preparing[node.id] = nil
		if keepRefusal(state, node, res, nil) then
			refresh(state, cx, state.zoomId)
			cx:render()
			return
		end
		if res.status ~= 0 then
			cx:toast("error", "Could not open agent", if res.timed_out then PREPARE_TOO_LONG else friendlyError(res.stderr, node.title))
			refresh(state, cx, state.zoomId)
			return
		end
		if state.refused and state.refused.id == node.id then
			state.refused = nil
		end
		local ok, decoded = pcall(tern.json.decode, res.stdout)
		local verb = "Opened agent"
		if ok and type(decoded) == "table" then
			if decoded.sessionMode == "focus_pane" then
				verb = if type(decoded.movedFromWindow) == "string" then "Brought agent to this window" else "Focused agent"
			elseif decoded.sessionMode == "resume_session" then
				verb = "Resumed agent"
			elseif decoded.sessionMode == "new_session" then
				verb = "Started new agent"
			end
		end
		-- What the CLI found short of ready for a new agent is said, not swallowed.
		local warnings = ok and type(decoded) == "table" and decoded.sessionMode ~= "focus_pane" and decoded.warnings
		if type(warnings) == "table" and #warnings > 0 then
			cx:toast("warn", verb, table.concat(warnings, "\n"))
		else
			cx:toast("info", verb, node.title)
		end
		fetchWorkers(state, cx)
		refresh(state, cx, state.zoomId)
	end)
end

-- "On MACHINE": a new agent on the step, on another of the owner's computers.
local function launchOn(state: State, node: OutcomeNode, machine: string, cx: BlockCx)
	if state.busyId == node.id or state.sending[node.id] or state.preparing[node.id] then
		return
	end
	state.busyId = node.id
	state.sending[node.id] = true
	state.notices[node.id] = nil
	if state.refused and state.refused.id == node.id then
		state.refused = nil
	end
	cx:render()
	local argv = { "python3", state.cliPath, "--store", state.storePath, "--json", "launch", node.id, "--on", machine }
	tern.process.run(argv, { timeout_ms = 600000 }, function(res)
		state.busyId = nil
		state.sending[node.id] = nil
		local ok, result = pcall(tern.json.decode, res.stdout)
		if res.status == 0 and ok and type(result) == "table" then
			local said = if type(result.note) == "string" then result.note else node.title
			cx:toast("info", "Started new agent on " .. tostring(result.machine), said)
		else
			-- Kept where it can be read: it may hold the only sight of a started chat.
			local heading = "It is not known whether an agent was started on " .. machine .. " for “" .. node.title .. "”:"
			local problems = { friendlyError(res.stderr, "outcomes did not say what happened.") }
			if ok and type(result) == "table" and type(result.problems) == "table" then
				problems = result.problems
				if result.started == true then
					heading = "A chat was started for “" .. node.title .. "”, but:"
				elseif result.started == false then
					heading = "No agent was started on " .. machine .. " for “" .. node.title .. "”:"
				end
			else
				table.insert(problems, "Look at the chats on " .. machine .. " before trying again.")
			end
			state.notices[node.id] = { id = node.id, heading = heading, problems = problems }
		end
		refresh(state, cx, state.zoomId)
		cx:render()
	end)
end

-- What a step's agent menu says of one of the owner's computers.
local function fitness(m: any): string
	if m.canTake ~= true then
		return tostring(m.reason)
	end
	if m.workerVia then
		return "work only · " .. m.model .. " via " .. m.workerVia
	end
	local parts = {}
	if type(m.signedIn) == "table" then
		for _, provider in m.signedIn do
			local left = m.remaining[provider]
			table.insert(parts, provider .. " " .. (if type(left) == "number"
				then string.format("%d%% left", math.floor(left * 100 + 0.5))
				else "quota not known"))
		end
	else
		table.insert(parts, "sign-in not known")
	end
	table.insert(parts, if type(m.working) ~= "number"
		then "chats working not known"
		else tostring(m.working) .. (if m.working == 1 then " chat working" else " chats working"))
	if type(m.restartPending) ~= "boolean" then
		table.insert(parts, "restart not known")
	end
	return table.concat(parts, " · ")
end

-- The owner's other computers for a step's menu: named at once, then each with what it
-- says now. Asked when the menu opens, never polled; none are shown when the CLI names none.
local function askMachines(state: State, node: OutcomeNode, cx: BlockCx)
	state.choiceSeq += 1
	local seq = state.choiceSeq
	local rows: { any } = tern.json.array()
	-- A fresh table for each change: the pane is not told of one made inside the last.
	local function publish()
		local shown = tern.json.array()
		for index, row in rows do
			shown[index] = row
		end
		state.machines = { seq = seq, id = node.id, rows = shown }
		cx:render()
	end
	-- Without Tether there is none to ask about: one row says so and leads to how to get it.
	if #state.tetherHelp > 0 then
		rows[1] = { name = "", needsTether = true, canTake = false, line = "" }
		publish()
		return
	end
	local function ask(what: string, answered: (any) -> ())
		local argv = { "python3", state.cliPath, "--json", "machines", what }
		tern.process.run(argv, { timeout_ms = 10000 }, function(res)
			local ok, decoded = pcall(tern.json.decode, res.stdout)
			-- A menu opened since has its own answers coming.
			if state.machines and state.machines.seq == seq then
				answered(if res.status == 0 and ok and type(decoded) == "table" then decoded else nil)
				publish()
			end
		end)
	end
	publish()
	ask("--names", function(names)
		for index, name in names or {} do
			-- A menu holds 64 rows, the step's own among them.
			if index > 24 then
				break
			end
			rows[index] = { name = name, canTake = false, line = "asking…" }
			ask(name, function(records)
				local m = records and records[1]
				rows[index] = {
					name = name,
					asked = true,
					canTake = m ~= nil and m.canTake == true,
					line = if m then fitness(m) else "It could not be asked.",
				}
			end)
		end
	end)
end

-- Chat-origin controls carry the tree key as well as the step. An event
-- from an old view must never become a native agent request or change trees.
local function chatWorkflow(state: State, cx: BlockCx, value: string)
	local chat = state.chat
	if not chat or chat.busyStep or state.linking then return end
	local key, id, action, stage = string.match(value, "^([^:]+):([^:]+):(%a+):([%a-]*)$")
	if key ~= workflowKey(chat) or not id or not action or not stage then return end
	local node = state.byId[id]
	if not node or state.busyId == id then return end
	if action == "bind" then
		if state.zoomId ~= id or chat.boundStep == id then return end
	elseif chat.boundStep ~= id then
		return
	elseif action == "pause" then
		if not node.autopilot then return end
	elseif action == "play" then
		if node.autopilot or nodeStage(node) == "ship" then return end
	elseif action ~= "next" then
		return
	end
	if action ~= "pause" and (not chatEligible(state, node) or requestNote(node) ~= "") then return end
	local args = { "python3", "-B", state.cliPath, "--store", state.storePath, "--json", "chat-workflow", chat.id, action, id }
	if stage ~= "" then
		if action ~= "next" or not STAGE_ALIAS[stage] then return end
		table.insert(args, "--stage")
		table.insert(args, stage)
	end
	chat.requestSeq = (chat.requestSeq or 0) + 1
	chat.busyStep = id
	cx:render()
	-- Allow the owner check and a cold session resume to report their own result.
	tern.process.run(args, { timeout_ms = 190000 }, function(res)
		if state.unmounted then return end
		chat.busyStep = nil
		local ok, answer = pcall(tern.json.decode, res.stdout)
		if res.status == 0 and ok and type(answer) == "table" and answer.boundStep == id and type(answer.message) == "string" then
			chat.boundStep = id
			cx:toast("info", answer.message, node.title)
		else
			cx:toast("error", "wm³ workflow", friendlyError(res.stderr, "Check this chat before trying again."))
		end
		refresh(state, cx, state.zoomId)
	end)
end

-- Let the CLI check for an agent: the pane's worker list may be stale.
local function askAgentToRun(state: State, node: OutcomeNode, kind: "next" | "wrap-up" | "update", cx: BlockCx, stage: string?)
	if state.busyId == node.id or isClosed(node) or node.disposition == "candidate" then
		return
	end
	if kind == "next" and requestNote(node) ~= "" and not (stage and node.request and node.request.countdown) then
		return
	end
	state.busyId = node.id
	cx:render()
	local args = { "python3", state.cliPath, "--store", state.storePath, "--json", kind, node.id }
	if stage then
		table.insert(args, "--stage")
		table.insert(args, stage)
	end
	table.insert(args, "--source")
	table.insert(args, "tern")
	tern.process.run(
		args,
		nil,
		function(res)
			state.busyId = nil
			if res.status ~= 0 then
				local action = if stage then stageLabel(stage)
					elseif kind == "next" then "Next"
					elseif kind == "update" then "Tree update"
					else "Wrap-up"
				cx:toast("warning", action .. " not requested", friendlyError(res.stderr, node.title))
			else
				local ok, decoded = pcall(tern.json.decode, res.stdout)
				local said = if ok and type(decoded) == "table" and type(decoded.message) == "string" then decoded.message else "Request queued."
				cx:toast("info", said, node.title)
			end
			refresh(state, cx, state.zoomId)
		end
	)
end

-- Clip to `max` characters (not bytes) for a menu label.
local function clip(text: string, max: number): string
	local past = utf8.offset(text, max + 1)
	if not past or past > #text then
		return text
	end
	return string.sub(text, 1, (utf8.offset(text, max) :: number) - 1) .. "…"
end

-- Every ask from a pane's agent button or step menu is answered through the model
-- (`agentChoice`), where the pane that asked opens its menu from `tabs`.
local function answerAgentAsk(state: State, node: OutcomeNode, kind: "pick" | "menu", tabs: { any })
	state.choiceSeq += 1
	state.agentChoice = { seq = state.choiceSeq, id = node.id, kind = kind, tabs = tabs }
end

-- A step with no agent of its own can take over an agent tab that is already open
-- in the window that asked; the tabs are read fresh for each ask.
-- "pick" is the agent button: with nothing to choose from it starts an agent at once.
-- "menu" is the step's menu, which only lists them.
local function offerAgentTabs(state: State, node: OutcomeNode, kind: "pick" | "menu", cx: BlockCx, windowKey: string?)
	if kind == "pick" then
		if state.busyId == node.id then
			return
		end
		state.busyId = node.id
		cx:render()
	end
	local tabs = tern.json.array()
	-- The menu of a step with an agent of its own has no use for another tab's.
	local wantTabs = kind == "pick" or not hasWorker(state, node.id)
	local function answered()
		answerAgentAsk(state, node, kind, tabs)
		if kind == "pick" then
			state.busyId = nil
			if #tabs == 0 then
				launchSession(state, node, "auto", cx, windowKey)
				return
			end
		end
		cx:render()
	end
	if not wantTabs then
		answered()
		return
	end
	local argv = {
		"python3",
		state.cliPath,
		"--store",
		state.storePath,
		"--json",
		"agent-tabs",
		node.id,
	}
	if windowKey then
		table.insert(argv, "--window")
		table.insert(argv, windowKey)
	end
	tern.process.run(argv, nil, function(res)
		local ok, decoded = pcall(tern.json.decode, res.stdout)
		if res.status == 0 and ok and type(decoded) == "table" and decoded.hasLivePane ~= true and type(decoded.agentTabs) == "table" then
			for _, t in decoded.agentTabs do
				-- A menu holds 64 rows; no window has this many agents to choose from.
				if #tabs == 24 then
					break
				end
				table.insert(tabs, {
					pane = tostring(t.paneId),
					title = if type(t.title) == "string" then clip(t.title, 44) else "",
					tab = tonumber(t.tab) or 0,
					onScreen = t.onScreen == true,
					onStep = if type(t.outcomeTitle) == "string" then clip(t.outcomeTitle, 32) else "",
				})
			end
		end
		answered()
	end)
end

-- Writes the step's whole story (`outcomes record --write`) to a file outside the tree
-- and shows it beside the pane, in the preview of the window that asked.
local function openNotes(state: State, node: OutcomeNode, cx: BlockCx)
	tern.process.run(
		{ "python3", state.cliPath, "--store", state.storePath, "record", node.id, "--write" },
		nil,
		function(res)
			local path = string.match(res.stdout or "", "[^\r\n]+")
			if res.status ~= 0 or not path then
				cx:toast("error", "Could not open the notes", friendlyError(res.stderr, node.title))
				return
			end
			local argv = { "tern", "open", "--preview" }
			if state.windowKey then
				table.insert(argv, "--window")
				table.insert(argv, state.windowKey)
			end
			table.insert(argv, path)
			tern.process.run(argv, nil, function(opened)
				if opened.status ~= 0 then
					cx:toast("error", "Could not show the notes", friendlyError(opened.stderr, path))
				end
			end)
		end
	)
end

local function attachAgentTab(state: State, node: OutcomeNode, paneId: string, cx: BlockCx)
	if state.busyId == node.id then
		return
	end
	state.busyId = node.id
	cx:render()
	tern.process.run(
		{ "python3", state.cliPath, "--store", state.storePath, "--json", "attach", node.id, "--pane-id", paneId },
		nil,
		function(res)
			state.busyId = nil
			if res.status ~= 0 then
				cx:toast("error", "Could not use that agent", friendlyError(res.stderr, node.title))
				refresh(state, cx, state.zoomId)
				return
			end
			local ok, decoded = pcall(tern.json.decode, res.stdout)
			local agent = "that agent"
			local from = ""
			if ok and type(decoded) == "table" then
				if type(decoded.paneTitle) == "string" and decoded.paneTitle ~= "" then
					agent = clip(decoded.paneTitle, 44)
				end
				if type(decoded.movedFromTitle) == "string" then
					from = decoded.movedFromTitle
				end
			end
			local text = if from ~= "" then string.format("Moved %s from %s", agent, from) else "Now using " .. agent
			cx:toast("info", text, node.title)
			fetchWorkers(state, cx)
			refresh(state, cx, state.zoomId)
		end
	)
end

local function runWorkflowCheck(
	state: State,
	node: OutcomeNode,
	kind: "simulate" | "dissent" | "review" | "salvage",
	cx: BlockCx,
	windowKey: string?,
	pane: string?,
	sid: string?
)
	if state.busyId == node.id or state.preparing[node.id] then
		return
	end
	state.busyId = node.id
	-- A tab of its own is opened on the step's code; a running session is only asked.
	if not (pane and sid) then
		state.preparing[node.id] = node.title
	end
	cx:render()
	local labels = { simulate = "Simulate", dissent = "Dissent", review = "Review", salvage = "Salvage" }
	local argv = {
		"python3",
		state.cliPath,
		"--store",
		state.storePath,
		"--json",
		"adversarial",
		node.id,
		kind,
	}
	if pane and sid then
		table.insert(argv, "--worker")
		table.insert(argv, pane)
		table.insert(argv, sid)
	else
		table.insert(argv, "--tern")
		if windowKey then
			table.insert(argv, "--window")
			table.insert(argv, windowKey)
		end
	end
	tern.process.run(
		argv,
		{ timeout_ms = PREPARE_LIMIT_MS },
		function(res)
			state.busyId = nil
			state.preparing[node.id] = nil
			local label = labels[kind] or kind
			if keepRefusal(state, node, res, label) then
				cx:render()
			elseif res.status ~= 0 then
				cx:toast("error", label .. " failed", if res.timed_out then PREPARE_TOO_LONG else friendlyError(res.stderr, node.title))
			else
				if state.refused and state.refused.id == node.id then
					state.refused = nil
				end
				cx:toast("info", if pane then "Queued " .. label .. " in this session" else "Opened " .. label, node.title)
			end
			refresh(state, cx, state.zoomId)
		end
	)
end

-- The user's answer to a proposed step: accept it, keep it for later, or turn it down.
local DECISION_TOASTS = { selected = "Accepted", deferred = "Kept for later", rejected = "Not chosen" }

local function decideStep(state: State, node: OutcomeNode, disposition: string, cx: BlockCx)
	if state.busyId == node.id or not DECISION_TOASTS[disposition] then
		return
	end
	state.busyId = node.id
	cx:render()
	tern.process.run(
		{
			"python3",
			state.cliPath,
			"--store",
			state.storePath,
			"promote",
			node.id,
			"--disposition",
			disposition,
			"--expected-revision",
			tostring(state.revision),
		},
		nil,
		function(res)
			state.busyId = nil
			if res.status ~= 0 then
				cx:toast("error", "Could not save that", friendlyError(res.stderr, node.title))
			else
				cx:toast("info", DECISION_TOASTS[disposition], node.title)
			end
			refresh(state, cx, state.zoomId)
		end
	)
end

local function togglePause(state: State, node: OutcomeNode, cx: BlockCx)
	if state.busyId == node.id then
		return
	end
	local resuming = node.status == "paused"
	state.busyId = node.id
	cx:render()
	tern.process.run(
		{
			"python3",
			state.cliPath,
			"--store",
			state.storePath,
			"steer",
			node.id,
			resuming and "steer" or "pause",
			resuming and "Resumed from Tern" or "Paused from Tern",
			"--source",
			"tern",
			"--expected-revision",
			tostring(state.revision),
		},
		nil,
		function(res)
			state.busyId = nil
			if res.status ~= 0 then
				cx:toast("error", resuming and "Resume failed" or "Pause failed", friendlyError(res.stderr, node.title))
			else
				cx:toast("info", resuming and "Resumed" or "Paused", node.title)
			end
			refresh(state, cx, state.zoomId)
		end
	)
end

-- Undo stays on offer this long after a step is retired (done, archived or wrapped up).
local UNDO_WINDOW_MS = 15 * 60 * 1000

local function offerUndo(state: State, node: OutcomeNode, note: string?, cx: BlockCx)
	local offered = { id = node.id, title = node.title, note = note }
	state.lastRetired = offered
	if state.undoTimer then
		state.undoTimer:cancel()
	end
	state.undoTimer = tern.timer(UNDO_WINDOW_MS, function()
		if state.lastRetired == offered then
			state.lastRetired = nil
			cx:render()
		end
	end)
end

local function retireNode(state: State, node: OutcomeNode, act: "done" | "archived", cx: BlockCx)
	if state.busyId == node.id then
		return
	end
	state.busyId = node.id
	cx:render()
	tern.process.run(
		{
			"python3",
			state.cliPath,
			"--store",
			state.storePath,
			"archive",
			node.id,
			"--status",
			act,
			"--expected-revision",
			tostring(state.revision),
		},
		nil,
		function(res)
			state.busyId = nil
			if res.status ~= 0 then
				cx:toast("warning", act == "done" and "Mark done blocked" or "Archive blocked", friendlyError(res.stderr, node.title))
			else
				offerUndo(state, node, nil, cx)
				cx:toast("info", act == "done" and "Marked done" or "Archived", node.title)
			end
			refresh(state, cx, state.zoomId)
		end
	)
end

local function undoLastRetire(state: State, cx: BlockCx)
	local last = state.lastRetired
	if not last then
		return
	end
	state.busyId = last.id
	cx:render()
	tern.process.run(
		{
			"python3",
			state.cliPath,
			"--store",
			state.storePath,
			"promote",
			last.id,
			"--status",
			"active",
			"--expected-revision",
			tostring(state.revision),
		},
		nil,
		function(res)
			state.busyId = nil
			if res.status ~= 0 then
				cx:toast("error", "Restore failed", friendlyError(res.stderr, last.title))
			else
				state.lastRetired = nil
				cx:toast("info", "Restored", last.title)
			end
			refresh(state, cx, state.zoomId)
		end
	)
end

local function setAutopilot(state: State, node: OutcomeNode, mode: string, cx: BlockCx)
	if state.busyId == node.id then
		return
	end
	state.busyId = node.id
	cx:render()
	tern.process.run(
		{ "python3", state.cliPath, "--store", state.storePath, "autopilot", node.id, mode },
		nil,
		function(res)
			state.busyId = nil
			if res.status ~= 0 then
				cx:toast("error", "Autopilot not changed", friendlyError(res.stderr, node.title))
			end
			refresh(state, cx, state.zoomId)
		end
	)
end

local function addStep(state: State, parentId: string?, title: string, cx: BlockCx)
	local trimmed = string.gsub(title, "^%s*(.-)%s*$", "%1")
	if trimmed == "" then
		return
	end
	local argv = {
		"python3",
		state.cliPath,
		"--store",
		state.storePath,
		"--json",
		"add",
		trimmed,
		"--expected-revision",
		tostring(state.revision),
	}
	if parentId and parentId ~= "" then
		table.insert(argv, "--parent")
		table.insert(argv, parentId)
		state.expanded[parentId] = true
	end
	tern.process.run(argv, nil, function(res)
		if res.status ~= 0 then
			cx:toast("error", "Could not add step", friendlyError(res.stderr, trimmed))
			refresh(state, cx, state.zoomId)
			return
		end
		local newId: string? = nil
		local ok, decoded = pcall(tern.json.decode, res.stdout)
		if ok and type(decoded) == "table" and type(decoded.id) == "string" then
			newId = decoded.id
		end
		cx:toast("info", parentId and "Added sub-step" or "Added root outcome", trimmed)
		refresh(state, cx, parentId and state.zoomId or newId)
	end)
end

local function recordDecision(state: State, node: OutcomeNode, decision: string, cx: BlockCx)
	local trimmed = string.gsub(decision, "^%s*(.-)%s*$", "%1")
	if trimmed == "" then
		return
	end
	state.busyId = node.id
	cx:render()
	tern.process.run(
		{
			"python3",
			state.cliPath,
			"--store",
			state.storePath,
			"steer",
			"--answer",
			"--source",
			"tern",
			"--expected-revision",
			tostring(state.revision),
			"--",
			node.id,
			"steer",
			trimmed,
		},
		nil,
		function(res)
			state.busyId = nil
			if res.status ~= 0 then
				cx:toast("error", "Could not save decision", friendlyError(res.stderr, node.title))
			else
				cx:toast("info", if node.status == "paused" then "Decision saved · Still paused" else "Decision saved", node.title)
			end
			refresh(state, cx, state.zoomId)
		end
	)
end

-- A step that was wrapped up and is now done has its agent's tab closed, once nothing in
-- its worktrees is left uncommitted and its agent has stopped. The CLI decides (and does it);
-- this asks every few ticks while such a step exists. A closed tab brings the Undo bar.
local WRAP_CHECK_EVERY = 4

local function closeWrappedTabs(state: State, cx: BlockCx)
	if state.wrapChecking then
		return
	end
	local found: OutcomeNode? = nil
	for _, n in state.nodes do
		local req = n.request
		if
			n.status == "done"
			and type(req) == "table"
			and req.kind == "wrap-up"
			and req.takenAt ~= nil
			and req.takenAt ~= ""
			and (req.finishedAt == nil or req.finishedAt == "")
		then
			found = n
			break
		end
	end
	if not found then
		state.wrapTicks = 0
		return
	end
	state.wrapTicks += 1
	if state.wrapTicks % WRAP_CHECK_EVERY ~= 1 then
		return
	end
	local node: OutcomeNode = found
	local reqId = (node.request and node.request.id) or node.id
	local function said(msg: string, title: string)
		if state.wrapNoted[reqId] ~= msg then
			state.wrapNoted[reqId] = msg
			cx:toast("warning", title, msg)
		end
	end
	state.wrapChecking = true
	tern.process.run(
		{ "python3", state.cliPath, "--store", state.storePath, "--json", "wrap-up", node.id, "--close" },
		{ timeout_ms = 10000 },
		function(res)
			state.wrapChecking = false
			if res.status ~= 0 then
				said(friendlyError(res.stderr, node.title), "Could not close the agent's tab")
				return
			end
			local ok, decoded = pcall(tern.json.decode, res.stdout)
			if not ok or type(decoded) ~= "table" then
				return
			end
			if decoded.closed == true then
				offerUndo(state, node, 'Wrapped up "' .. node.title .. '". Its agent tab is closed.', cx)
				cx:toast("info", "Wrapped up", node.title)
				refresh(state, cx, state.zoomId)
			elseif type(decoded.dirty) == "table" and #decoded.dirty > 0 then
				said(tostring(decoded.reason), "Agent tab left open")
			elseif decoded.final == true then
				refresh(state, cx, state.zoomId)
			end
		end
	)
end

-- Point the step the pane is showing at a chat or issue listed under "Serves no step".
local function linkRef(state: State, cx: BlockCx, id: string, ref: string)
	local node = state.byId[id]
	if not node or state.linking or (state.chat and state.chat.busyStep) then
		return
	end
	state.linking = ref
	cx:render()
	local argv = { "python3", state.cliPath, "--store", state.storePath, "--json", "ref", id, ref }
	tern.process.run(argv, nil, function(res)
		state.linking = nil
		if state.unmounted then
			return
		end
		if res.status ~= 0 then
			cx:toast("error", "Could not link it", friendlyError(res.stderr, ref))
			cx:render()
			return
		end
		-- The refreshed card confirms this link without covering the chat's toolbar.
		if not state.chat or state.zoomId ~= id or ref ~= "chat:" .. state.chat.id then
			cx:toast("info", "Linked", ref .. " → " .. node.title)
		end
		refresh(state, cx, state.zoomId)
	end)
end

-- While a refusal is shown, look again: what has been sorted out is taken off, and with
-- nothing left the banner goes.
local function recheckRefused(state: State, cx: BlockCx)
	local refused = state.refused
	state.recheckTick = ((state.recheckTick or 0) + 1) % 4
	if not refused or state.recheckTick ~= 0 or state.rechecking or state.preparing[refused.id] then
		return
	end
	state.rechecking = true
	local argv = { "python3", state.cliPath, "--store", state.storePath, "--json", "take", refused.id, "--check" }
	tern.process.run(argv, { timeout_ms = 180000 }, function(res)
		state.rechecking = false
		local ok, result = pcall(tern.json.decode, res.stdout)
		if state.refused ~= refused or not ok or type(result) ~= "table" or type(result.problems) ~= "table" then
			return
		end
		if res.status == 0 then
			state.refused = nil
			cx:render()
		elseif res.status == 3 and table.concat(result.problems, "\n") ~= table.concat(refused.problems, "\n") then
			refused.problems = result.problems
			cx:render()
		end
	end)
end

local function scheduleWatcher(state: State, cx: BlockCx)
	if state.unmounted then
		return
	end
	state.watcher = tern.timer(750, function()
		if state.unmounted then
			return
		end
		refreshRemote(state, cx)
		if next(state.chatActivity) and tern.now() - state.loose.chat.at >= 2 * CHAT_TTL_MS then
			state.chatActivity, state.linked, state.linkedBelow = {}, {}, {}
			cx:render()
		end
		fetchSaid(state, cx)
		fetchLoose(state, cx)
		local diskRev = readStoreRevision(state.storePath)
		if diskRev and diskRev ~= state.revision and diskRev ~= state.failedRevision and not state.loading then
			refresh(state, cx, state.zoomId)
		end
		state.tabsTick = ((state.tabsTick or 0) + 1) % 6
		if state.tabsTick % 2 == 0 then
			fetchWorkers(state, cx)
		end
		if state.tabsTick == 0 and state.zoomId and not state.tabsBusy and not state.loading then
			fetchStepTabs(state, cx)
		end
		closeWrappedTabs(state, cx)
		recheckRefused(state, cx)
		scheduleWatcher(state, cx)
	end)
end

-- Each panel shows the tree of the folder it was opened from, else of the agent beside it,
-- and keeps to that folder from then on. A repository without a tree says so, and the
-- panel fills in once it has been started.
-- A panel opened from a chat shows only the tree that chat asked for, never one guessed
-- from a folder.
local function chatChoices(trees: { any })
	-- An unlinked chat needs a way to choose its first tree. Once linked,
	-- don't mix unrelated projects into the list, even for a single match.
	local linked = false
	for _, tree in trees do
		if #tree.steps > 0 then
			linked = true
			break
		end
	end
	local projects, other, byKey = tern.json.array(), tern.json.array(), {}
	for _, tree in trees do
		local count = #tree.steps
		if linked and count == 0 then continue end
		local group = if tree.repository then projects else other
		table.insert(group, { key = tree.key, title = tree.name, count = count })
		-- Only the host sees the path. Accept keys from this picker, not arbitrary stores.
		byKey[tree.key] = tree
	end
	return { model = { linked = linked, projects = projects, other = other }, byKey = byKey }
end

local function loadTree(state: State, cx: BlockCx, tree: any)
	if state.chat then
		state.chat.boundStep = tree.boundStep
		if not state.restored and not state.reveal and (tree.boundStep or "") ~= "" then
			state.reveal = tree.boundStep
		end
	end
	state.storePath = tree.path
	state.folder = tree.folder
	state.folderChosen = true
	state.storeName = tree.name or ""
	state.computerTree = tree.computer == true
	refresh(state, cx, state.zoomId)
	fetchWorkers(state, cx)
	scheduleWatcher(state, cx)
end

-- A companion can reopen the picker ("") or a specific step. Both need
-- fresh bindings, but neither should start another watcher for the same tree.
local function openStore(state: State, cx: BlockCx, reopenStep: string?)
	local chat = state.chat
	local requestSeq = chat and chat.requestSeq
	local argv: { string }
	if chat then
		if not (isChatId(chat.id) and (chat.treeKey == "" or (#chat.treeKey == 64 and string.match(chat.treeKey, "^[0-9a-f]+$")))
			and (not state.reveal or isStepId(state.reveal))) then
			state.loading = false
			state.error = "This chat link is not valid."
			cx:render()
			return
		end
		argv = { "python3", "-B", state.cliPath, "--json", "chat-links", chat.id }
	else
		argv = { "python3", "-B", state.cliPath, "--json", "project", "where", state.folder }
		if state.sourceSession then
			table.insert(argv, "--session-id")
			table.insert(argv, state.sourceSession)
		elseif not state.folderChosen then
			table.insert(argv, "--beside")
			table.insert(argv, state.paneKey)
		end
	end
	tern.process.run(argv, { timeout_ms = if chat then 15000 else 6000 }, function(res)
		if state.unmounted or (state.storePath ~= "" and not reopenStep)
			or (chat and (chat.busyStep or chat.requestSeq ~= requestSeq)) then
			return
		end
		if state.watcher and not reopenStep then
			state.watcher:cancel()
		end
		local ok, answer = pcall(tern.json.decode, res.stdout)
		local tree: any = nil
		local problem = friendlyError(res.stderr,
			if chat then "Could not look up this chat's steps" else "Could not find this folder's outcomes")
		if res.status == 0 and ok and type(answer) == "table" then
			if not chat then
				tree = answer
				if not state.restored then state.zoomId = tree.outcomeId end
				state.sourceSession = nil
			elseif type(answer.trees) == "table" then
				if reopenStep == "" or chat.treeKey == "" then
					state.linkChoices = chatChoices(answer.trees)
					state.loading = false
					cx:render()
					return
				end
				for _, t in answer.trees do
					if t.key == chat.treeKey then
						tree = t
					end
				end
				problem = "The outcomes tree this chat asked for is not known on this computer."
			end
		end
		if type(tree) == "table" and type(tree.path) == "string" then
			if chat and reopenStep then
				chat.boundStep = tree.boundStep
				state.reveal = reopenStep
				refresh(state, cx, state.zoomId)
			else
				loadTree(state, cx, tree)
			end
			return
		end
		if reopenStep then
			cx:toast("warning", "Could not load linked outcomes", problem)
			return
		end
		state.loading = false
		state.error = problem
		cx:render()
		-- A stale chat link cannot become a different tree. Don't repeatedly
		-- walk all projects waiting for an unknown key to appear.
		if chat and res.status == 0 then return end
		state.watcher = tern.timer(3000, function()
			if not state.unmounted then
				openStore(state, cx)
			end
		end)
	end)
end

revealLink = function(state: State, step: string)
	if not state.chat then return end
	if step == "" and not state.loading then
		openStore(state, state.block, "")
	elseif isStepId(step) then
		if state.storePath == "" then
			state.reveal = step
		else
			openStore(state, state.block, step)
		end
	end
end

-- A pane can change projects. Give callbacks and timers their own tree state
-- so replies from the previous project cannot update the new one.
type Panel = { current: State }
local treeLifecycle = {
	init = function(cx, args, saved, selected: any?): State
		local cli = resolvePaths()
		-- A wm³ chat opens `{ "wm3-chat", chatId, treeKey, stepId or "" }`; a restored panel
		-- keeps the chat and tree but not the first step, so later navigation holds.
		local chat: OriginChat? = nil
		local reveal: string? = nil
		if type(saved) == "table" then
			if type(saved.chat) == "table" then
				chat = { id = tostring(saved.chat.id), treeKey = tostring(saved.chat.treeKey) }
				reveal = saved.chat.reveal
			end
		elseif args[1] == "wm3-chat" then
			chat = { id = args[2] or "", treeKey = args[3] or "" }
			reveal = args[4]
		end
		if reveal == "" then
			reveal = nil
		end
		local kept: string? = nil
		if type(saved) == "table" and type(saved.folder) == "string" and saved.folder ~= "" then
			kept = saved.folder
		elseif not chat then
			kept = args[1]
		end
		local state: State = {
			cliPath = cli,
			folder = kept or cx.cwd or tern.getenv("HOME") or "/",
			folderChosen = kept ~= nil,
			restored = type(saved) == "table" and saved.loaded ~= false,
			sourceSession = if not chat and (not saved or saved.loaded == false) then args[2] else nil,
			storePath = "",
			storeName = "",
			computerTree = false,
			loaded = false,
			loading = true,
			refreshSeq = 0,
			error = nil,
			revision = -1,
			here = "",
			tetherOnline = false,
			tetherHelp = {},
			menuTick = 0,
			nodes = {},
			byId = {},
			childrenByParent = {},
			zoomId = (type(saved) == "table" and type(saved.zoomId) == "string" and saved.zoomId ~= "") and saved.zoomId or nil,
			viewMode = (type(saved) == "table" and saved.viewMode == "map") and "map" or "outline",
			showDone = type(saved) == "table" and saved.showDone == true,
			expanded = {},
			busyId = nil,
			preparing = {},
			sending = {},
			notices = {},
			workers = {},
			said = {},
			saying = {},
			loose = { chat = emptyLoose(), issue = emptyLoose() },
			linking = nil,
			chat = chat,
			block = cx,
			companion = if chat then args[5] else nil,
			reveal = reveal,
			chatNotice = nil,
			workersBelow = {},
			remote = {},
			remoteBelow = {},
			chatActivity = {},
			linked = {},
			linkedBelow = {},
			peerReports = {},
			peerLimits = "",
			paneKey = tostring(cx.pane),
			helpers = {},
			helpersBelow = {},
			localLimit = "Checking local activity…",
			agentChoice = nil,
			choiceSeq = 0,
			lastRetired = nil,
			undoTimer = nil,
			wrapChecking = false,
			wrapTicks = 0,
			wrapNoted = {},
			watcher = nil,
			unmounted = false,
		}
		mounted[state.paneKey] = state
		ensureInstalled()
		-- A conversation may have moved since the user chose this view. Its
		-- folder may never have belonged to the selected tree in the first place.
		if selected then
			loadTree(state, cx, selected)
		elseif not chat and state.restored and saved.tree and readStoreRevision(saved.tree.path) then
			loadTree(state, cx, saved.tree)
		else
			openStore(state, cx)
		end
		return state
	end,

	save = function(state: State)
		return {
			zoomId = state.zoomId or "",
			loaded = state.loaded,
			tree = if state.loaded and not state.chat
				then { path = state.storePath, name = state.storeName, folder = state.folder, computer = state.computerTree }
				else nil,
			folder = if state.folderChosen then state.folder else "",
			viewMode = state.viewMode,
			showDone = state.showDone,
			chat = if state.chat
				then { id = state.chat.id, treeKey = state.chat.treeKey, reveal = state.reveal or "" }
				else nil,
		}
	end,

	unmount = function(state: State)
		state.unmounted = true
		mounted[state.paneKey] = nil
		if state.countdownTimer then
			state.countdownTimer:cancel()
			state.countdownTimer = nil
		end
		if state.watcher then
			state.watcher:cancel()
			state.watcher = nil
		end
		if state.undoTimer then
			state.undoTimer:cancel()
			state.undoTimer = nil
		end
	end,

}

tern.block.define("tree", {
	init = function(cx, args, saved): Panel
		return { current = treeLifecycle.init(cx, args, saved, nil) }
	end,

	save = function(panel: Panel)
		return treeLifecycle.save(panel.current)
	end,

	unmount = function(panel: Panel)
		treeLifecycle.unmount(panel.current)
	end,

	title = function(panel: Panel): string
		local state = panel.current
		if state.linkChoices then return "Outcomes · Choose a tree" end
		local focused = state.zoomId and state.byId[state.zoomId] or nil
		if focused then
			return "Outcomes · " .. focused.title
		end
		return if state.storeName ~= "" then "Outcomes: " .. state.storeName else "Outcomes"
	end,

	model = function(panel: Panel, _cx: BlockCx): any
		return buildModel(panel.current)
	end,

	event = function(panel: Panel, ev: any, cx: BlockCx)
		local state = panel.current
		local action = ev.ev or ev.act or ""
		local val = type(ev.value) == "string" and ev.value or ""
		local windowKey: string? = if type(ev.window) == "string" then ev.window else nil
		if windowKey then
			state.windowKey = windowKey
		end

		if state.linkChoices and state.chat then
			local tree = state.linkChoices.byKey[val]
			if action ~= "choose_chat_tree" or not tree then return end
			state.linkChoices = nil
			if state.storePath == "" then
				state.chat.treeKey = val
				state.loading = true
				loadTree(state, cx, tree)
			elseif state.chat.treeKey ~= val then
				local args = { "wm3-chat", state.chat.id, val, "", state.companion }
				treeLifecycle.unmount(state)
				panel.current = treeLifecycle.init(cx, args, nil, tree)
				panel.current.windowKey = windowKey
			else
				state.chat.boundStep = tree.boundStep
			end
			cx:render()
		elseif action == "chat_workflow" then
			chatWorkflow(state, cx, val)
		elseif action == "focus_worker" then
			local oid, pane, sid = string.match(val, "^([^:]+):(%d+):([^:]+)$")
			if oid and pane and sid then
				tern.process.run({ "python3", state.cliPath, "--store", state.storePath, "focus-worker", oid, pane, sid }, nil, function(res)
					if res.status ~= 0 then
						cx:toast("warning", "Could not focus that worker", friendlyError(res.stderr, "The worker may have closed."))
						fetchWorkers(state, cx)
					end
					if not state.unmounted and not state.tabsBusy then
						fetchStepTabs(state, cx)
					end
				end)
			end
		elseif action == "zoom" then
			if val == "" then
				state.zoomId = nil
			elseif state.byId[val] then
				state.zoomId = val
				state.expanded[val] = true
			end
			cx:render()
			fetchStepTabs(state, cx)
			fetchSaid(state, cx)
		elseif action == "zoom_parent" then
			local focused = state.zoomId and state.byId[state.zoomId] or nil
			if focused and focused.parentId and state.byId[focused.parentId] then
				state.zoomId = focused.parentId
			else
				state.zoomId = nil
			end
			cx:render()
			fetchStepTabs(state, cx)
			fetchSaid(state, cx)
		elseif action == "toggle_expand" then
			if state.byId[val] then
				state.expanded[val] = not (state.expanded[val] == true)
				cx:render()
			end
		elseif action == "set_view" then
			if val == "map" or val == "outline" then
				state.viewMode = val
				cx:render()
			end
		elseif action == "set_show_done" then
			state.showDone = val == "1"
			cx:render()
		elseif action == "dismiss_notice" then
			state.notices[val] = nil
			cx:render()
		elseif action == "dismiss_refused" then
			state.refused = nil
			cx:render()
		elseif action == "launch" then
			local n = state.byId[val]
			if n then
				if hasWorker(state, n.id) then
					answerAgentAsk(state, n, "pick", tern.json.array())
					launchSession(state, n, "auto", cx, windowKey)
				else
					offerAgentTabs(state, n, "pick", cx, windowKey)
				end
			end
		elseif action == "tether_help" then
			local n = state.byId[val]
			if n and #state.tetherHelp > 0 then
				state.notices[n.id] = {
					id = n.id,
					heading = "Starting an agent on another machine needs Tether, which is not set up on this computer.",
					problems = state.tetherHelp,
				}
				cx:render()
			end
		elseif action == "launch_on" then
			local id, machine = string.match(val, "^([^:]+):(.+)$")
			local n = id and state.byId[id] or nil
			if n and machine then
				launchOn(state, n, machine, cx)
			end
		elseif action == "agent_menu" then
			local n = state.byId[val]
			if n then
				offerAgentTabs(state, n, "menu", cx, windowKey)
				askMachines(state, n, cx)
			end
		elseif action == "launch_resume" then
			local n = state.byId[val]
			if n then
				launchSession(state, n, "open", cx, windowKey)
			end
		elseif action == "launch_new" then
			local n = state.byId[val]
			if n then
				launchSession(state, n, "new", cx, windowKey)
			end
		elseif action == "attach" then
			local id, paneId = string.match(val, "^([^:]+):(.+)$")
			local n = id and state.byId[id] or nil
			if n and paneId then
				attachAgentTab(state, n, paneId, cx)
			end
		elseif action == "advisory" or action == "session_check" then
			local kind, id = string.match(val, "^([^:]+):(.+)$")
			local pane, sid
			if action == "session_check" then
				id, pane, sid = string.match(id or "", "^([^:]+):(%d+):([^:]+)$")
				if not pane or not sid then
					return
				end
			end
			local n = id and state.byId[id] or nil
			if n and (kind == "simulate" or kind == "dissent" or kind == "review" or kind == "salvage") then
				runWorkflowCheck(state, n, kind :: "simulate" | "dissent" | "review" | "salvage", cx, windowKey, pane, sid)
			end
		elseif action == "promote" then
			local id, disposition = string.match(val, "^([^:]+):(%a+)$")
			local n = id and state.byId[id] or nil
			if n and disposition then
				decideStep(state, n, disposition, cx)
			end
		elseif action == "run_stage" and not state.chat then
			local id, stage = string.match(val, "^([^:]+):(.+)$")
			local n = id and state.byId[id] or nil
			if n and stage then
				askAgentToRun(state, n, "next", cx, stage)
			end
		elseif action == "advance_stage" and not state.chat then
			local n = state.byId[val]
			if n then
				askAgentToRun(state, n, "next", cx)
			end
		elseif action == "add_root" then
			addStep(state, nil, val, cx)
		elseif action == "nest" then
			local parentId, title = string.match(val, "^([^:]+):(.+)$")
			if parentId and title then
				addStep(state, parentId, title, cx)
			end
		elseif action == "record_decision" then
			local id, text = string.match(val, "^([^:]+):(.+)$")
			local n = id and state.byId[id] or nil
			if n and text then
				recordDecision(state, n, text, cx)
			end
		elseif (action == "play" or action == "pause_autopilot") and not state.chat then
			local n = state.byId[val]
			if n then
				setAutopilot(state, n, if action == "play" then "play" else "off", cx)
			end
		elseif action == "wrap_up" then
			local n = state.byId[val]
			if n then
				askAgentToRun(state, n, "wrap-up", cx)
			end
		elseif action == "update_tree" then
			local n = state.byId[val]
			if n then
				askAgentToRun(state, n, "update", cx)
			end
		elseif action == "menu_next" then
			-- A second menu is opened on this answer, not in the answer to the first.
			state.menuTick += 1
			cx:render()
		elseif action == "copy_id" then
			-- What a command or an agent is given to name this step.
			if state.byId[val] then
				cx:copy(val)
				cx:toast("info", "Copied step id", val)
			end
		elseif action == "toggle_pause" then
			local n = state.byId[val]
			if n then
				togglePause(state, n, cx)
			end
		elseif action == "mark_done" then
			local n = state.byId[val]
			if n then
				retireNode(state, n, "done", cx)
			end
		elseif action == "archive" then
			local n = state.byId[val]
			if n then
				retireNode(state, n, "archived", cx)
			end
		elseif action == "open_notes" then
			local n = state.byId[val]
			if n then
				openNotes(state, n, cx)
			end
		elseif action == "open_chat" then
			local id, chatId = string.match(val, "^([%w_-]+):(%w+)$")
			local node = id and state.byId[id]
			if node and chatId and isChatId(chatId) and pointsAtChat(node, chatId) then
				-- Goes to the window that asked, whose wm³ link route opens the chat.
				cx:open(string.format("wm3://chat/%s/outcome/%s/%s", chatId, tern.sha256(state.storePath), node.id))
			else
				cx:toast("warning", "Could not open the chat", "This step no longer links it.")
			end
		elseif action == "dismiss_chat_notice" then
			state.chatNotice = nil
			cx:render()
		elseif action == "link_ref" then
			local id, ref = string.match(val, "^([^:]+):(.+)$")
			if id and ref then
				linkRef(state, cx, id, ref)
			end
		elseif action == "undo_retire" then
			undoLastRetire(state, cx)
		elseif action == "refresh" then
			-- Asking for a refresh asks the owners again too.
			state.said = {}
			state.loose.chat.at = -math.huge
			state.loose.issue.at = -math.huge
			if state.storePath == "" then
				openStore(state, cx)
			else
				fetchWorkers(state, cx)
				refresh(state, cx, state.zoomId)
			end
		end
	end,
})

-- Shell command lens for `outcomes` / `outcomes list`: renders the plain-text
-- tree output into an interactive table with filter pills and one-click ID copy.
do
	local ui = tern.ui
	local MAX_LENS_ROWS = 500
	local STAGE_NAMES: { [string]: string } = {
		["aim"] = "Aim",
		["problem-space"] = "Problem",
		["problem-statement"] = "Problem",
		["problem-weave"] = "Problem",
		["solution-space"] = "Solution",
		["execute"] = "Build",
		["ship"] = "Ship",
	}

	type LensRow = {
		depth: number,
		status: string,
		title: string,
		id: string,
		disposition: string,
		stage: string,
		live: boolean,
		saved: boolean,
		gaps: number,
	}

	type LensState = {
		rows: { LensRow },
		other: { string },
		filter: string,
	}

	local function lensBadge(label: string, active: boolean, act: string)
		local node = ui.badge(label, if active then "accent" else "muted")
		local p: { [string]: any } = node.p or {}
		p.actions = { click = act }
		node.p = p
		return node
	end

	local function isDecisionRow(r: LensRow): boolean
		return string.find(r.status, "BLOCKED", 1, true) ~= nil
			or string.find(r.status, "DECISION", 1, true) ~= nil
	end

	local function rowVisual(r: LensRow): (string, string, string, string)
		if r.status == "DONE" then
			return "✓", "success", "Done", "success"
		elseif string.find(r.status, "BLOCKED", 1, true) then
			return "!", "error", "Blocked", "error"
		elseif string.find(r.status, "DECISION", 1, true) then
			return "!", "warning", "Decision", "warning"
		elseif r.live then
			return "●", "success", "Live", "success"
		elseif r.disposition == "candidate" then
			return "◇", "warning", "Proposed", "warning"
		elseif r.status == "PAUSED" then
			return "❚❚", "muted", "Paused", "muted"
		elseif r.status == "ARCHIVED" then
			return "□", "muted", "Archived", "muted"
		end
		return "○", "accent", "Active", "muted"
	end

	local function parseOutcomeLine(text: string): LensRow?
		local depthStr, status, rest = string.match(text, "^%s*L(%d+) %[([^%]]+)%] (.+)$")
		if not depthStr or not status or not rest then
			return nil
		end
		local sep = " · "
		local firstSep = string.find(rest, sep, 1, true)
		if not firstSep then
			return nil
		end
		local head = string.sub(rest, 1, firstSep - 1)
		local afterFirst = string.sub(rest, firstSep + #sep)
		local secondSep = string.find(afterFirst, sep, 1, true)
		if not secondSep then
			return nil
		end
		local disposition = string.sub(afterFirst, 1, secondSep - 1)
		local tail = string.sub(afterFirst, secondSep + #sep)
		local title, id = string.match(head, "^(.+) %(([^()%s]+)%)$")
		if not title or not id then
			return nil
		end
		local stage = string.match(tail, "^(%S+)") or "aim"
		local gapsStr = string.match(tail, "%[gaps:(%d+)%]")
		return {
			depth = tonumber(depthStr) or 0,
			status = status,
			title = title,
			id = id,
			disposition = disposition,
			stage = stage,
			live = string.find(tail, "[live]", 1, true) ~= nil,
			saved = string.find(tail, "[saved]", 1, true) ~= nil,
			gaps = if gapsStr then (tonumber(gapsStr) or 0) else 0,
		}
	end

	tern.lens.define("list", {
		open = function(_run, _cx): LensState
			return { rows = {}, other = {}, filter = "all" }
		end,

		line = function(state: LensState, l)
			local text = l.text or ""
			if text == "" or string.match(text, "^Outcomes %(%d+%)$") then
				return
			end
			local row = parseOutcomeLine(text)
			if row then
				table.insert(state.rows, row)
			else
				table.insert(state.other, text)
			end
		end,

		finish = function(_state: LensState, _status) end,

		view = function(state: LensState)
			if #state.rows == 0 then
				return nil
			end
			local activeCount = 0
			local doneCount = 0
			local decisionCount = 0
			for _, r in state.rows do
				if r.status == "DONE" then
					doneCount += 1
				elseif r.status ~= "ARCHIVED" then
					activeCount += 1
				end
				if isDecisionRow(r) then
					decisionCount += 1
				end
			end

			local visible: { LensRow } = {}
			for _, r in state.rows do
				if state.filter == "active" then
					if r.status ~= "DONE" and r.status ~= "ARCHIVED" then
						table.insert(visible, r)
					end
				elseif state.filter == "decisions" then
					if isDecisionRow(r) then
						table.insert(visible, r)
					end
				else
					table.insert(visible, r)
				end
			end

			local cells: { { any } } = {}
			local limit = math.min(#visible, MAX_LENS_ROWS)
			for i = 1, limit do
				local r = visible[i]
				local glyph, glyphTone, stateLabel, stateTone = rowVisual(r)
				local stepSpans: { any } = {}
				if r.depth > 0 then
					local hasNextSibling = false
					for j = i + 1, #visible do
						if visible[j].depth < r.depth then
							break
						elseif visible[j].depth == r.depth then
							hasNextSibling = true
							break
						end
					end
					local pad = string.rep("\u{00A0}\u{00A0}", r.depth - 1)
					local branch = if hasNextSibling then "├─ " else "└─ "
					table.insert(stepSpans, ui.span(pad .. branch, "muted"))
				end
				table.insert(stepSpans, ui.span(glyph .. " ", glyphTone))
				table.insert(stepSpans, ui.span(r.title, if r.status == "DONE" then "muted" elseif r.depth == 0 then "strong" else nil))
				local stageText = STAGE_NAMES[r.stage] or r.stage
				cells[i] = {
					stepSpans,
					{ ui.span(stageText, if r.status == "DONE" then "muted" else "accent") },
					{ badge = { text = stateLabel, tone = stateTone } },
					{ button = { text = r.id, act = "copy=" .. r.id } },
				}
			end

			local head: { any } = {
				ui.text({
					ui.span(tostring(#state.rows), "strong num"),
					ui.span(" steps", "muted"),
					ui.span(string.format(" · %d active · %d done", activeCount, doneCount), "muted"),
				}),
				lensBadge("All", state.filter == "all", "filter=all"),
				lensBadge("Active (" .. tostring(activeCount) .. ")", state.filter == "active", "filter=active"),
			}
			if decisionCount > 0 then
				table.insert(head, lensBadge("Decisions (" .. tostring(decisionCount) .. ")", state.filter == "decisions", "filter=decisions"))
			end

			local body: { any } = { ui.row(head) }
			if #visible == 0 then
				table.insert(body, ui.text({ ui.span("No steps match this filter.", "muted") }))
			else
				table.insert(body, ui.table({
					{ id = "step", head = "Step", grow = 1, truncate = "end" },
					{ id = "stage", head = "Stage", priority = 0 },
					{ id = "state", head = "State", priority = -1 },
					{ id = "id", head = "ID", priority = -2, truncate = "end", mono = true },
				}, cells))
			end
			if #visible > MAX_LENS_ROWS then
				table.insert(body, ui.overflow(#visible - MAX_LENS_ROWS))
			end
			for _, msg in state.other do
				table.insert(body, ui.text({ ui.span(msg, "warning") }))
			end
			return ui.col(body)
		end,

		event = function(state: LensState, ev, cx)
			if ev.ev ~= "action" then
				return
			end
			if ev.act == "filter" then
				if ev.value == "active" or ev.value == "decisions" then
					state.filter = ev.value
				else
					state.filter = "all"
				end
			elseif ev.act == "copy" and type(ev.value) == "string" and ev.value ~= "" then
				cx:copy(ev.value)
				cx:toast("info", "Copied step id", ev.value)
			end
		end,
	})
end
