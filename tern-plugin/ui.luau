--!strict
-- Client-side PaneUI bundle for Tern Outcomes (`[ui.main]`).
--
-- Renders a true spatial Strategy & Tactic tree across Desktop, Web, and iPhone:
--   - Outline view: tapered ancestor spine (no parent siblings), calm focused
--     step card with interactive 5-stage pipeline, and genuine nested CSS/SVG
--     branch rails to arbitrary depth 0..N.
--   - Map view: interactive 2D Goldratt S&T diagram drawn natively on `ui.canvas`
--     with smooth cubic Bézier connectors and click-to-zoom node cards.
--   - Native Tern context menus (`ui.menu`), modal confirmations (`ui.confirm`),
--     FLIP layout motion (`ui.motion`), and touch swipe actions (`ui.swipe`).

local kit = tern.kit
local view = kit.view()

local model: any = nil

-- Local UI state (ephemeral, stays crisp across model refreshes)
local st = {
	detailsOpen = false,
	reasoningHidden = {} :: { [string]: boolean },
	looseOpen = false,
	composer = nil :: { mode: string, targetId: string, title: string, draft: string }?,
	pendingMenuNode = nil :: any,
	-- Where a step's menu was opened, for the second menus it leads to and the way back.
	stepMenu = nil :: { anchor: string, coords: { x: number, y: number }? }?,
	-- A menu to open once the service has answered (`model.menuTick` past `after`). One opened
	-- inside another menu's answer is shown and never answers: the host has it cancelled already.
	nextMenu = nil :: { kind: "step" | "checks", node: any, after: number }?,
	-- A step's agent button or menu waiting for the service to say which agent tabs
	-- this window has (`model.agentChoice`, newer than `after`).
	agentAsk = nil :: { kind: string, node: any, anchor: string, coords: { x: number, y: number }?, after: number,
		machinesAfter: number }?,
	-- The agents and machines menu while it is up: drawn again as the other computers answer
	-- (`model.machines`, newer than `after`). `shown` is what it says of them now,
	-- `replaced` how many cancellations of earlier drawings are still to arrive.
	openMenu = nil :: { node: any, anchor: string, coords: { x: number, y: number }?, tabs: { any }, after: number,
		shown: string?, replaced: number }?,
	pendingConfirm = nil :: { act: string, id: string, title: string }?,
	hoverCanvasId = "" :: string,
}

-- Stable short DOM key registry so arbitrary N-level nesting never exceeds Tern's 128-byte key limit.
local shortKeys: { [string]: string } = {}
local nextShortKey = 0
local function sk(id: string): string
	local existing = shortKeys[id]
	if existing then
		return existing
	end
	nextShortKey += 1
	local k = "n" .. tostring(nextShortKey)
	shortKeys[id] = k
	return k
end

-- ----------------------------------------------------------------- inline SVGs
-- Uniform 16x16 viewBox, 1.75px stroke, currentColor — zero Unicode symbols.

local SVG_CHEV_R = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M6 4l4 4-4 4"/></svg>'
local SVG_CHEV_D = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6l4 4 4-4"/></svg>'
local SVG_ARROW_L = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M10 3.5L5.5 8 10 12.5"/></svg>'
local SVG_ARROW_R = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3.5L10.5 8 6 12.5"/></svg>'
local SVG_PLAY = '<svg viewBox="0 0 16 16" fill="currentColor"><path d="M4 2.5v11L13 8z"/></svg>'
local SVG_PAUSE = '<svg viewBox="0 0 16 16" fill="currentColor"><path d="M3.5 3h3v10h-3zM9.5 3h3v10h-3z"/></svg>'
local SVG_PLUS = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round"><path d="M8 3.25v9.5M3.25 8h9.5"/></svg>'
local SVG_CHECK = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3.5 8.5l3 3 6-6.5"/></svg>'
local SVG_CHECK_SM = '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 6.3l2.3 2.3 4.7-5"/></svg>'
local SVG_DOTS = '<svg viewBox="0 0 16 16" fill="currentColor"><circle cx="3.5" cy="8" r="1.35"/><circle cx="8" cy="8" r="1.35"/><circle cx="12.5" cy="8" r="1.35"/></svg>'
local SVG_TERM = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="12" height="10" rx="2"/><path d="M5 6.5l2 1.75-2 1.75M8.5 10h2.5"/></svg>'
local SVG_OUTLINE = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round"><path d="M3 4h10M5.5 8h7.5M5.5 12h7.5"/><circle cx="3" cy="8" r="0.9" fill="currentColor" stroke="none"/><circle cx="3" cy="12" r="0.9" fill="currentColor" stroke="none"/></svg>'
local SVG_MAP = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><rect x="5.5" y="2" width="5" height="3.2" rx="1"/><rect x="1.8" y="10.8" width="4.8" height="3.2" rx="1"/><rect x="9.4" y="10.8" width="4.8" height="3.2" rx="1"/><path d="M8 5.2v2.4M8 7.6H4.2v3.2M8 7.6h3.8v3.2"/></svg>'
-- The step's agent, where it is the one being asked: drawn in the pane's own stroke, not an emoji.
local SVG_ROBOT = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M8 4.5V3.1"/><circle cx="8" cy="2" r="1" fill="currentColor" stroke="none"/><rect x="2.5" y="4.5" width="11" height="8.75" rx="2.5"/><circle cx="5.9" cy="8.9" r="1" fill="currentColor" stroke="none"/><circle cx="10.1" cy="8.9" r="1" fill="currentColor" stroke="none"/></svg>'
local SVG_STEM = '<svg viewBox="0 0 12 14" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"><path d="M6 1v12"/></svg>'
local SVG_ALERT = '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="6"/><path d="M8 5.2v3.2"/><circle cx="8" cy="11.1" r="0.7" fill="currentColor" stroke="none"/></svg>'

-- ----------------------------------------------------------------- helpers

local function truncate(text: string?, maxLen: number): string
	if not text then
		return ""
	end
	if #text <= maxLen then
		return text
	end
	return string.sub(text, 1, math.max(1, maxLen - 1)) .. "…"
end

local function wrapTwoLines(text: string, maxChars: number): (string, string?)
	if #text <= maxChars then
		return text, nil
	end
	-- Break on space near maxChars
	local cut = maxChars
	for i = maxChars, math.max(8, maxChars - 10), -1 do
		if string.sub(text, i, i) == " " then
			cut = i
			break
		end
	end
	local l1 = string.gsub(string.sub(text, 1, cut), "%s+$", "")
	local rest = string.gsub(string.sub(text, cut + 1), "^%s+", "")
	if rest == "" then
		return l1, nil
	end
	return l1, truncate(rest, maxChars)
end

local function agentActionLabel(n: any): string
	if n.hasLivePane then
		return "Focus agent"
	elseif n.hasExistingSession then
		return "Resume agent"
	end
	return "Open agent"
end

-- Suggested and not yet answered by the user.
local function isProposed(n: any): boolean
	return n.disposition == "candidate" and not n.isDone
end

-- The user's answers to a proposal.
local DECISIONS = {
	{ disposition = "selected", label = "Accept", pill = "oc-pill-ok", button = "oc-btn-primary" },
	{ disposition = "deferred", label = "For later", pill = "oc-pill-muted", button = "oc-btn-subtle" },
	{ disposition = "rejected", label = "No", pill = "oc-pill-muted", button = "oc-btn-subtle" },
}

local function statusChipInfo(n: any): (string?, string?)
	if isProposed(n) then
		return "Proposed", "warn"
	elseif n.disposition == "rejected" and not n.isDone then
		return "Not chosen", "muted"
	elseif n.disposition == "deferred" and not n.isDone then
		return "For later", "muted"
	elseif n.status == "done" then
		return "Done", "ok"
	elseif n.status == "archived" then
		return "Archived", "muted"
	elseif n.status == "paused" then
		return "Paused", "muted"
	elseif n.status == "blocked" then
		return "Blocked", "bad"
	elseif n.needsAttention then
		return "Decision needed", "warn"
	elseif n.onHold then
		return "Waiting", "warn"
	end
	return nil, nil
end

local function activityClass(n: any): string
	if n.isClosed then
		return ""
	elseif n.working > 0 or n.workingBelow > 0 then
		return " oc-title-working"
	elseif n.isBuilding then
		return " oc-title-active"
	end
	return ""
end

local function workerTarget(worker: any): string
	return worker.outcomeId .. ":" .. tostring(worker.paneId) .. ":" .. worker.sessionId
end

local function workerName(worker: any): string
	return if worker.title ~= "" then worker.title else "Tab " .. tostring(worker.tab or worker.paneId)
end

-- `step` is given where the step has an agent of its own: that agent can be asked to write
-- down what its session did. It leads the group, since the three after it open a new session.
local function renderSessionChecks(parent: any, own: { any }, below: { any }?, step: any?, blocked: boolean?)
	local count = #own + (if below then #below else 0)
	if count == 0 then
		return
	end
	local group = kit.el(parent, "checks", "div", { class = "oc-session-checks" })
	if step then
		-- Named, not an icon alone: unnamed it went unseen. The same words asked or not, so it
		-- does not move under the pointer that pressed it.
		local asked = step.updateAsked == true
		local off = asked or blocked == true
		local update = kit.el(group, "update", "button", {
			class = "oc-update-tree" .. (if asked then " oc-update-asked" else ""),
			disabled = off,
			["aria-label"] = (if asked then "Asked to update tree: " else "Update tree: ") .. step.title,
			on = {
				click = function(u)
					if not off then
						u.send("svc", "update_tree", step.id)
					end
				end,
			},
		})
		kit.el(update, "ic", "span", { class = "oc-btn-ic", svg = SVG_ROBOT })
		kit.el(update, "lb", "span", { text = "Update tree" })
	end
	for _, label in { "Simulate", "Dissent", "Review", "Salvage" } do
		local kind = string.lower(label)
		local prefix = kind .. ":"
		local only = if count == 1 then own[1] or (below and below[1]) else nil
		kit.el(group, kind, "button", {
			class = "oc-session-check oc-check-" .. kind,
			text = label,
			["aria-label"] = if only then label .. " in " .. workerName(only) else label .. ": choose a session",
			on = {
				click = function(u, _ev, button)
					if only then
						u.send("svc", "session_check", prefix .. workerTarget(only))
						return
					end
					local rows = {}
					for _, workers in { own, below } do
						for _, w in workers do
							local tab = "Tab " .. tostring(w.tab or w.paneId)
							if w.windowKey ~= "" then
								tab ..= " · Window " .. w.windowKey
							end
							table.insert(rows, {
								id = "session:" .. prefix .. workerTarget(w),
								label = workerName(w) .. " · " .. tab,
							})
						end
					end
					u.menu(button.key, rows)
				end,
			},
		})
	end
end

local function renderWorker(parent: any, worker: any, name: string, duplicate: boolean, below: boolean)
	local state = if worker.working == true then "Working" elseif worker.working == false then "Idle" else "Activity unknown"
	local location = if worker.windowKey == "" then "" else " · Window " .. worker.windowKey
	local qualified = if duplicate then name .. " · Tab " .. tostring(worker.tab or worker.paneId) .. location else name
	local hint = qualified .. " · " .. state .. " on " .. worker.stepTitle
	local btn = kit.el(parent, "worker-" .. worker.paneId, "button", {
		class = "oc-pill-btn oc-worker " .. (if worker.working == true then "oc-pill-ok" else "oc-pill-muted"),
		title = hint,
		["aria-label"] = "Jump to " .. hint,
		on = {
			click = function(u)
				u.send("svc", "focus_worker", workerTarget(worker))
			end,
		},
	})
	kit.el(btn, "t", "span", { class = "oc-worker-name", text = qualified })
	if below then
		kit.el(btn, "step", "span", { class = "oc-worker-name", text = " · " .. worker.stepTitle })
	end
	kit.el(btn, "activity", "span", { class = "oc-worker-state", text = " · " .. state })
	kit.el(btn, "i", "span", { class = "oc-worker-icon", svg = SVG_ARROW_R })
end

local function renderWorkers(parent: any, n: any, inline: boolean)
	local own, below = n.workers, if inline then n.workersBelow else nil
	local remote, remoteBelow = n.remote, if inline then n.remoteBelow else nil
	local pills = kit.el(parent, "workers", "div", { class = "oc-workers" })
	local counts: { [string]: number } = {}
	for _, group in { own, below } do
		for _, w in group do
			local name = workerName(w)
			counts[name] = (counts[name] or 0) + 1
		end
	end
	for _, group in { own, below } do
		for _, w in group do
			local name = workerName(w)
			renderWorker(pills, w, name, counts[name] > 1, group == below)
		end
	end
	-- Observations are text, not jump targets. Keep the machine visible even
	-- when the session title needs to truncate.
	local duplicates = {}
	for _, group in { remote, remoteBelow } do
		for _, w in group do
			local key = w.machine .. ":" .. workerName(w)
			duplicates[key] = (duplicates[key] or 0) + 1
		end
	end
	for _, group in { remote, remoteBelow } do
		for _, w in group do
			local name = workerName(w)
			local activity = if w.unknown then "Activity unknown" elseif w.working then "Working" else "Idle"
			local label = w.machine
			if duplicates[w.machine .. ":" .. name] > 1 then
				label ..= " #" .. w.paneId
			end
			local hint = string.format("%s · %s · %s · %s (read only)", label, name, activity, w.stepTitle)
			local pill = kit.el(pills, "peer-" .. tostring(w.slot) .. "-" .. w.paneId, "span", {
				class = "oc-pill oc-worker oc-remote " .. (if w.working then "oc-pill-ok" else "oc-pill-muted"),
				title = hint, ["aria-label"] = hint,
			})
			kit.el(pill, "host", "span", { text = label .. " · " })
			kit.el(pill, "name", "span", { class = "oc-worker-name", text = name })
			if group == remoteBelow then
				kit.el(pill, "step", "span", { class = "oc-worker-name", text = " · " .. w.stepTitle })
			end
			kit.el(pill, "activity", "span", { class = "oc-worker-state", text = " · " .. activity })
		end
	end
	for _, group in { n.linked, if inline then n.linkedBelow else nil } do
		for _, chat in group do
			local waiting = chat.state == "question"
			local text = "Tether · " .. chat.where .. (if waiting then " · Needs you" else " · Working")
			if group == n.linkedBelow then text ..= " · " .. chat.stepTitle end
			kit.el(pills, "chat-" .. sk(chat.run), "span", {
				class = "oc-pill oc-linked-chat oc-remote " .. (if waiting then "oc-pill-warn" else "oc-pill-ok"),
				text = text,
				title = text .. " · " .. chat.ref .. " · See the step’s Details.",
			})
		end
	end
	-- A helper can be focused inside omp, but it is not a Tern pane or a target
	-- for assignment, stage requests or review commands.
	for _, group in { n.helpers, if inline then n.helpersBelow else nil } do
		for _, helper in group do
			local text = (if helper.working then "Building: " else "Unconfirmed: ") .. helper.name
			if group == n.helpersBelow then text ..= " · " .. helper.stepTitle end
			kit.el(pills, "helper-" .. sk(helper.run), "span", {
				class = "oc-pill oc-worker oc-helper " .. (if helper.working then "oc-pill-ok" else "oc-pill-warn"),
				text = text,
				title = text .. " · Select the helper in the parent agent’s omp Agent Hub (Ctrl+S).",
			})
		end
	end
end

-- Menu rows for a step's agent. A step with no agent of its own can use an agent
-- tab already open in this window (`tabs`, from the service) or start one.
-- The owner's other computers: one that cannot take the work is shown with its reason.
-- Without Tether there are none, and one row leads to how to get it.
local function addMachineRows(rows: { any }, machines: { any })
	if #machines == 0 then
		return
	end
	table.insert(rows, "-")
	for _, m in machines do
		table.insert(rows, if m.needsTether
			then { id = "tether", label = "Other machines need Tether · How to get it" }
			else {
				id = "on:" .. m.name,
				label = "On " .. m.name .. (if m.canTake then " · " else " — ") .. m.line,
				disabled = not m.canTake,
			})
	end
end

local function agentRows(n: any, tabs: { any }): { any }
	if n.hasLivePane or #tabs == 0 then
		return {
			{ id = "launch", label = agentActionLabel(n) },
			{ id = "launch_new", label = "Start new agent session" },
		}
	end
	local titleCount: { [string]: number } = {}
	for _, t in tabs do
		titleCount[t.title] = (titleCount[t.title] or 0) + 1
	end
	-- Agents on screen now come first (the service orders them so), marked and set apart
	-- from the tabs behind them: "this one" is usually the one you are looking at.
	local rows: { any } = {}
	for i, t in tabs do
		if i > 1 and tabs[i - 1].onScreen and not t.onScreen then
			table.insert(rows, "-")
		end
		local name: string = t.title
		if name == "" then
			name = "the agent in tab " .. tostring(t.tab)
		elseif titleCount[t.title] > 1 then
			name ..= " · tab " .. tostring(t.tab)
		end
		local label = "Use " .. name
		if t.onStep ~= "" then
			label ..= " (now on " .. t.onStep .. ")"
		end
		-- A non-breaking space: the menu draws space-separated `keys` as separate caps.
		table.insert(rows, { id = "use:" .. t.pane, label = label, keys = if t.onScreen then "on\u{A0}screen" else nil })
	end
	table.insert(rows, "-")
	if n.hasExistingSession then
		table.insert(rows, { id = "launch_resume", label = "Resume this step's agent" })
	end
	table.insert(rows, { id = "launch_new", label = "Start a new agent" })
	return rows
end

-- The second menus a step's menu leads to. Each ends with the way back.
local BACK = { id = "back", label = "Back" }

local function openAgentMenu(ui: PaneUI, anchorKey: string, n: any, coords: { x: number, y: number }?, tabs: { any },
	machines: { any })
	st.pendingMenuNode = n
	local rows = agentRows(n, tabs)
	addMachineRows(rows, machines)
	table.insert(rows, "-")
	table.insert(rows, BACK)
	ui.menu(anchorKey, rows, coords)
end

local function openCheckMenu(ui: PaneUI, anchorKey: string, n: any, coords: { x: number, y: number }?)
	st.pendingMenuNode = n
	ui.menu(anchorKey, {
		{ id = "simulate", label = "Simulate" },
		{ id = "dissent", label = "Dissent" },
		{ id = "review", label = "Review" },
		{ id = "salvage", label = "Salvage" },
		"-",
		BACK,
	}, coords)
end

-- A step's menu: what is done to the step itself, few enough rows to take in at a glance.
-- Its agents and its checks each have a second menu, so opening this one asks nothing of
-- the service or of another machine.
local function openStepMenu(ui: PaneUI, anchorKey: string, n: any, coords: { x: number, y: number }?)
	if n.disposition == "rejected" then
		return
	end
	st.pendingMenuNode = n
	st.openMenu = nil
	st.stepMenu = { anchor = anchorKey, coords = coords }
	local rows: { any } = {
		{ id = "copy_id", label = "Copy step id" },
		{ id = "nest", label = "Add sub-step" },
	}
	if n.needsAttention and not n.isDone then
		table.insert(rows, { id = "decide", label = "Record decision" })
	end
	table.insert(rows, "-")
	table.insert(rows, { id = "agents", label = "Choose agent or machine…" })
	table.insert(rows, { id = "checks", label = "Check in new session…" })
	table.insert(rows, "-")
	-- Both ask the step's agent: with none on the step there is nobody to ask.
	if not n.isDone and (n.hasLivePane or #n.workers > 0) then
		table.insert(rows, { id = "update_tree", label = "Update tree" })
		table.insert(rows, { id = "wrap_up", label = "Wrap up" })
	end
	table.insert(rows, { id = "pause", label = if n.status == "paused" then "Resume step" else "Pause step" })
	if not n.isDone then
		table.insert(rows, { id = "done", label = "Mark done" })
	end
	table.insert(rows, { id = "archive", label = "Archive step", destructive = true })
	ui.menu(anchorKey, rows, coords)
end

-- The agent button of a step that has an agent acts at once. Otherwise the service is
-- asked which agent tabs this window has, and `answerAgentAsk` opens the menu when it
-- answers:
-- A menu chosen from another menu: asked for now, opened by `drawNextMenu`.
local function openNext(ui: PaneUI, kind: "step" | "checks", n: any)
	st.nextMenu = { kind = kind, node = n, after = (model and model.menuTick) or 0 }
	ui.send("svc", "menu_next", n.id)
end

local function drawNextMenu(ui: PaneUI)
	local next, from = st.nextMenu, st.stepMenu
	if not next or not from or not model or (model.menuTick or 0) <= next.after then
		return
	end
	st.nextMenu = nil
	if next.kind == "checks" then
		openCheckMenu(ui, from.anchor, next.node, from.coords)
	else
		openStepMenu(ui, from.anchor, next.node, from.coords)
	end
end

-- "pick" (the agent button) offers the tabs, or starts an agent when there are none;
-- "menu" is the step menu's second menu: the tabs, then the owner's other machines.
local function askAgent(ui: PaneUI, kind: "pick" | "menu", n: any, anchorKey: string, coords: { x: number, y: number }?)
	if n.disposition == "rejected" or (kind == "pick" and isProposed(n)) then
		return
	end
	if n.hasLivePane and kind == "pick" then
		ui.send("svc", "launch", n.id)
		return
	end
	local last = model and model.agentChoice
	local listed = model and model.machines
	st.agentAsk = { kind = kind, node = n, anchor = anchorKey, coords = coords, after = last and last.seq or 0,
		machinesAfter = listed and listed.seq or 0 }
	ui.send("svc", kind == "menu" and "agent_menu" or "launch", n.id)
end

local function answerAgentAsk(ui: PaneUI)
	local ask = st.agentAsk
	local choice = model and model.agentChoice
	if not ask or not choice or choice.seq <= ask.after or choice.id ~= ask.node.id or choice.kind ~= ask.kind then
		return
	end
	st.agentAsk = nil
	local tabs: { any } = choice.tabs or {}
	if ask.kind == "menu" then
		st.openMenu = { node = ask.node, anchor = ask.anchor, coords = ask.coords, tabs = tabs, after = ask.machinesAfter,
			replaced = 0 }
	elseif #tabs > 0 then
		st.openMenu = nil
		st.pendingMenuNode = ask.node
		ui.menu(ask.anchor, agentRows(ask.node, tabs), ask.coords)
	end
end

-- The agents and machines menu, drawn when its tabs are known and again as the other computers answer.
local function drawOpenMenu(ui: PaneUI)
	local open = st.openMenu
	if not open then
		return
	end
	local asked = model and model.machines
	local machines: { any } = if asked and asked.id == open.node.id and asked.seq > open.after then asked.rows else {}
	local shown = ""
	for _, m in machines do
		shown ..= m.name .. "\n" .. m.line .. "\n"
	end
	if shown ~= open.shown then
		if open.shown then
			open.replaced += 1
		end
		open.shown = shown
		openAgentMenu(ui, open.anchor, open.node, open.coords, open.tabs, machines)
	end
end

local function handleMenuChoice(ui: PaneUI, choice: string)
	-- Drawing the open menu again cancels the drawing it replaces.
	local open = st.openMenu
	if choice == "" and open and open.replaced > 0 then
		open.replaced -= 1
		return
	end
	local n = st.pendingMenuNode
	st.pendingMenuNode = nil
	st.openMenu = nil -- chosen or dismissed: answers still coming do not bring it back
	if string.sub(choice, 1, 8) == "session:" then
		ui.send("svc", "session_check", string.sub(choice, 9))
		return
	end
	if not n or choice == "" then
		return
	end
	local from = st.stepMenu
	if choice == "agents" and from then
		askAgent(ui, "menu", n, from.anchor, from.coords)
	elseif choice == "checks" and from then
		openNext(ui, "checks", n)
	elseif choice == "back" and from then
		openNext(ui, "step", n)
	elseif choice == "copy_id" then
		ui.send("svc", "copy_id", n.id)
	elseif choice == "launch" then
		askAgent(ui, "pick", n, "shell/menu-host", nil)
	elseif choice == "launch_new" or choice == "launch_resume" then
		ui.send("svc", choice, n.id)
	elseif string.sub(choice, 1, 3) == "on:" then
		ui.send("svc", "launch_on", n.id .. ":" .. string.sub(choice, 4))
	elseif choice == "tether" then
		ui.send("svc", "tether_help", n.id)
	elseif string.sub(choice, 1, 4) == "use:" then
		ui.send("svc", "attach", n.id .. ":" .. string.sub(choice, 5))
	elseif choice == "simulate" or choice == "dissent" or choice == "review" or choice == "salvage" then
		ui.send("svc", "advisory", choice .. ":" .. n.id)
	elseif choice == "nest" then
		st.composer = { mode = "nest", targetId = n.id, title = n.title, draft = "" }
	elseif choice == "decide" then
		st.composer = { mode = "decide", targetId = n.id, title = n.title, draft = "" }
	elseif choice == "wrap_up" then
		ui.send("svc", "wrap_up", n.id)
	elseif choice == "update_tree" then
		ui.send("svc", "update_tree", n.id)
	elseif choice == "pause" then
		ui.send("svc", "toggle_pause", n.id)
	elseif choice == "done" then
		local activeKids = (n.totalDescendants or 0) - (n.doneDescendants or 0)
		if activeKids > 0 then
			st.pendingConfirm = { act = "mark_done", id = n.id, title = n.title }
			ui.confirm("shell/confirm-host", {
				title = "Mark step done?",
				message = string.format('"%s" still has %d open sub-step%s.', n.title, activeKids, activeKids == 1 and "" or "s"),
				confirm = "Mark done",
				cancel = "Cancel",
			})
		else
			ui.send("svc", "mark_done", n.id)
		end
	elseif choice == "archive" then
		st.pendingConfirm = { act = "archive", id = n.id, title = n.title }
		ui.confirm("shell/confirm-host", {
			title = "Archive step?",
			message = string.format('Archive "%s"? You can undo right after.', n.title),
			confirm = "Archive",
			cancel = "Cancel",
			destructive = true,
		})
	end
end

local function submitComposer(ui: PaneUI)
	local c = st.composer
	if not c then
		return
	end
	local text = string.gsub(c.draft or "", "^%s*(.-)%s*$", "%1")
	if text == "" then
		st.composer = nil
		return
	end
	if c.mode == "add_root" then
		ui.send("svc", "add_root", text)
	elseif c.mode == "nest" then
		ui.send("svc", "nest", c.targetId .. ":" .. text)
	elseif c.mode == "decide" then
		ui.send("svc", "record_decision", c.targetId .. ":" .. text)
	end
	st.composer = nil
end

-- -------------------------------------------------------- 2D S&T Map layout

type LayoutNode = {
	node: any,
	x: number,
	y: number,
	w: number,
	h: number,
	children: { LayoutNode },
	subtreeH: number,
}

local CARD_W = 212
local CARD_H = 64
local GAP_X = 48
local GAP_Y = 14
local PAD_X = 20
local PAD_Y = 20

-- Left-to-right Strategy (left) -> Tactic (right) tidy subtree layout:
-- Root always anchors on the left so it is immediately visible at scroll (0, 0).
local function measureSubtree(n: any, depth: number): LayoutNode
	local kids: { LayoutNode } = {}
	local totalH = 0
	if n.children and #n.children > 0 and (depth == 0 or n.expanded ~= false) then
		for i, ch in ipairs(n.children) do
			local ln = measureSubtree(ch, depth + 1)
			table.insert(kids, ln)
			if i > 1 then
				totalH += GAP_Y
			end
			totalH += ln.subtreeH
		end
	end
	return {
		node = n,
		x = depth * (CARD_W + GAP_X),
		y = 0,
		w = CARD_W,
		h = CARD_H,
		children = kids,
		subtreeH = math.max(CARD_H, totalH),
	}
end

local function assignPositions(ln: LayoutNode, leftX: number, topY: number)
	ln.x = leftX
	ln.y = topY + (ln.subtreeH - ln.h) / 2
	if #ln.children > 0 then
		local childTotal = 0
		for i, ch in ipairs(ln.children) do
			if i > 1 then
				childTotal += GAP_Y
			end
			childTotal += ch.subtreeH
		end
		local cursorY = topY + (ln.subtreeH - childTotal) / 2
		for _, ch in ipairs(ln.children) do
			assignPositions(ch, leftX + CARD_W + GAP_X, cursorY)
			cursorY += ch.subtreeH + GAP_Y
		end
	end
end

local function buildMapCanvas(mapRoots: { any }, focusedId: string, hoverId: string): ({ any }, string, number, number)
	local trees: { LayoutNode } = {}
	local totalH = 0
	for i, r in ipairs(mapRoots) do
		local ln = measureSubtree(r, 0)
		table.insert(trees, ln)
		if i > 1 then
			totalH += GAP_Y * 2
		end
		totalH += ln.subtreeH
	end

	local cursorY = PAD_Y
	local maxX = PAD_X + CARD_W
	local function trackMax(ln: LayoutNode)
		if ln.x + ln.w > maxX then
			maxX = ln.x + ln.w
		end
		for _, ch in ipairs(ln.children) do
			trackMax(ch)
		end
	end
	for _, ln in ipairs(trees) do
		assignPositions(ln, PAD_X, cursorY)
		trackMax(ln)
		cursorY += ln.subtreeH + GAP_Y * 2
	end

	local canvasW = math.max(520, math.floor(maxX + PAD_X * 2))
	local canvasH = math.max(300, math.floor(totalH + PAD_Y * 2))
	local items: { any } = {}
	local edgeParts: { string } = {}

	-- Crisp hardware-antialiased SVG cubic Bézier connectors (parent right -> child left)
	local function drawEdges(ln: LayoutNode)
		local x1 = ln.x + ln.w
		local y1 = ln.y + ln.h / 2
		for _, ch in ipairs(ln.children) do
			local x2 = ch.x
			local y2 = ch.y + ch.h / 2
			local midX = x1 + (x2 - x1) * 0.52
			local isAttn = ch.node.needsAttention and not ch.node.isClosed
			local isLive = ch.node.working > 0 or ch.node.workingBelow > 0
			local stroke = if isAttn then "var(--warn)" elseif isLive then "var(--ok)" else "var(--l3)"
			local sw = if isAttn or isLive then "1.9" else "1.45"
			table.insert(
				edgeParts,
				string.format(
					'<path d="M %.1f %.1f C %.1f %.1f %.1f %.1f %.1f %.1f" stroke="%s" stroke-width="%s" fill="none" stroke-linecap="round"/>',
					x1,
					y1,
					midX,
					y1,
					midX,
					y2,
					x2,
					y2,
					stroke,
					sw
				)
			)
			table.insert(
				edgeParts,
				string.format('<circle cx="%.1f" cy="%.1f" r="2.75" fill="%s"/>', x2, y2, stroke)
			)
			drawEdges(ch)
		end
	end
	for _, ln in ipairs(trees) do
		drawEdges(ln)
	end

	-- Pass 2: Rounded S&T Step cards with hit regions
	local function drawCards(ln: LayoutNode)
		local n = ln.node
		local hitName = "node:" .. n.id
		local isFocused = n.id == focusedId
		local isHovered = hoverId == hitName
		local isAttn = n.needsAttention and not n.isClosed

		local fill = if isFocused then "--bg-3" elseif n.isDone then "--bg-1" else "--bg-2"
		local stroke = if isHovered then "--accent"
			elseif isFocused then "--accent"
			elseif isAttn then "--warn"
			else "--l2"
		local strokeW = if isFocused or isHovered then 1.8 else 1.0

		table.insert(items, {
			"rect",
			ln.x,
			ln.y,
			ln.w,
			ln.h,
			fill = fill,
			stroke = stroke,
			width = strokeW,
			radius = 10,
			hit = hitName,
		})

		-- Status indicator dot (top-left of card)
		local dotFill = if n.working > 0 and not n.isClosed then "--ok"
			elseif isAttn then "--warn"
			elseif n.isDone then "--ok"
			elseif n.status == "paused" then "--t4"
			else "--t3"
		table.insert(items, {
			"rect",
			ln.x + 12,
			ln.y + 14,
			7,
			7,
			fill = dotFill,
			radius = 4,
			hit = hitName,
		})

		-- Stage label (top-left beside dot)
		local metaText = if isProposed(n) then "Proposed"
			elseif n.disposition == "rejected" and not n.isDone then "Not chosen"
			elseif n.isDone then "Done"
			elseif n.status == "paused" then "Paused"
			elseif n.status == "blocked" then "Blocked"
			elseif isAttn then "Decision"
			elseif n.onHold then "Waiting"
			else (n.stageLabel or "Aim")
		local metaInk = if isAttn or isProposed(n) then "--warn"
			elseif n.isDone then "--ok"
			else "--t3"
		table.insert(items, {
			"text",
			ln.x + 25,
			ln.y + 21,
			metaText,
			size = 11,
			weight = 600,
			ink = metaInk,
			hit = hitName,
		})

		-- Child count indicator on top-right when children exist
		local directKids = n.directChildCount or 0
		if n.totalDescendants > 0 then
			local subText = string.format("%d/%d", n.doneDescendants, n.totalDescendants)
			table.insert(items, {
				"text",
				ln.x + ln.w - 36,
				ln.y + 21,
				subText,
				size = 10.5,
				weight = 500,
				ink = "--t4",
				hit = hitName,
			})
		end

		-- Title (up to 2 lines)
		local l1, l2 = wrapTwoLines(n.title or "", 27)
		local titleInk = if n.isClosed then "--t3"
			elseif n.working > 0 or n.workingBelow > 0 then "--ok"
			elseif n.isBuilding then "--accent" else "--t1"
		table.insert(items, {
			"text",
			ln.x + 12,
			ln.y + 41,
			l1,
			size = 12.5,
			weight = if isFocused or directKids > 0 then 600 else 500,
			ink = titleInk,
			hit = hitName,
		})
		if l2 then
			table.insert(items, {
				"text",
				ln.x + 12,
				ln.y + 57,
				l2,
				size = 12,
				weight = 400,
				ink = titleInk,
				hit = hitName,
			})
		end

		for _, ch in ipairs(ln.children) do
			drawCards(ch)
		end
	end
	for _, ln in ipairs(trees) do
		drawCards(ln)
	end

	local stageW = if canvasW > 1400 then 2040 elseif canvasW > 960 then 1520 elseif canvasW > 680 then 1080 else 700
	local stageH = if canvasH > 960 then 1320 elseif canvasH > 700 then 980 elseif canvasH > 480 then 720 elseif canvasH > 320 then 500 else 320
	local edgeSvg = string.format(
		'<svg viewBox="0 0 %d %d" fill="none">%s</svg>',
		stageW,
		stageH,
		table.concat(edgeParts)
	)
	return items, edgeSvg, canvasW, canvasH
end

-- ----------------------------------------------------------------- rendering

local function renderComposer(parent: any, ui: PaneUI)
	local c = st.composer
	if not c then
		return
	end
	local placeholder = if c.mode == "add_root" then "New top-level outcome…"
		elseif c.mode == "decide" then "Decision for " .. truncate(c.title, 36) .. "…"
		else "New sub-step under " .. truncate(c.title, 32) .. "…"
	local cta = if c.mode == "decide" then "Save" else "Add"

	local box = kit.el(parent, "composer", "div", { class = "oc-composer" })
	kit.el(box, "input", "input", {
		class = "oc-composer-input",
		type = "text",
		placeholder = placeholder,
		value = c.draft,
		on = {
			input = function(_u, ev)
				if st.composer then
					st.composer.draft = ev.value or ""
				end
			end,
			keydown = function(u, ev)
				if ev.value == "Enter" then
					submitComposer(u)
					view.render(u, "", nil, function(r)
						-- re-render triggered below
					end)
				elseif ev.value == "Escape" then
					st.composer = nil
				end
			end,
		},
		keys = {
			enter = "composer_submit",
			escape = "composer_cancel",
		},
	})
	kit.el(box, "submit", "button", {
		class = "oc-btn oc-btn-primary oc-btn-sm",
		text = cta,
		on = {
			click = function(u)
				submitComposer(u)
			end,
		},
	})
	kit.el(box, "cancel", "button", {
		class = "oc-btn oc-btn-ghost oc-btn-sm",
		text = "Cancel",
		on = {
			click = function()
				st.composer = nil
			end,
		},
	})
end

local function canRunWorkflow(n: any): boolean
	if model.chat then return model.chat.boundStep == n.id and n.chatEligible end
	return not n.isClosed and not isProposed(n) and n.disposition ~= "deferred"
		and (#n.remote == 0 or #n.workers > 0)
end

local function renderWorkflow(parent: any, n: any, inline: boolean)
	local stages = model.stages or {}
	local curIdx = n.stageIndex or 1
	local canRun = canRunWorkflow(n)
	local waiting = (n.requestNote or "") ~= ""
	local chat = model.chat
	local bound = chat ~= nil and chat.boundStep == n.id
	local busy = model.busyId == n.id or (chat ~= nil and (chat.busyStep ~= "" or model.linking ~= ""))
	local function sendChat(u: PaneUI, action: string, stage: string?)
		u.send("svc", "chat_workflow", chat.workflowKey .. ":" .. n.id .. ":" .. action .. ":" .. (stage or ""))
	end
	if bound then
		kit.el(parent, "target", "div", {
			class = "oc-chat-bound", text = "Workflow: wm³ session " .. chat.id,
		})
	elseif chat and not inline and n.chatEligible then
		kit.el(parent, "use-chat", "button", {
			class = "oc-btn oc-btn-primary oc-use-chat",
			text = if chat.busyStep == n.id then "Binding…" else "Use this wm³ session",
			title = "Run this step’s workflow in chat " .. chat.id .. " without starting another agent.",
			disabled = busy or waiting,
			on = { click = function(u) sendChat(u, "bind") end },
		})
	end
	local pipeRow = kit.el(parent, "pipe-row", "div", { class = "oc-pipe-row" })
	local track = kit.el(pipeRow, "track", "div", { class = "oc-pipeline" })
	local showAutopilot = if bound then canRun or n.autopilot else canRun and (#n.workers > 0 or n.autopilot)
	if showAutopilot then
		local playing = n.autopilot == true
		local hint = if playing then "Pause Autopilot" else "Autopilot"
		local play = kit.el(track, "play", "button", {
			class = "oc-btn oc-btn-icon " .. (if playing then "oc-btn-auto-on oc-pause" else "oc-btn-primary oc-play"),
			disabled = busy or (not playing and (waiting or (bound and n.stageId == "ship"))),
			["aria-label"] = hint .. ": " .. n.title,
			on = {
				click = function(u)
					if chat then
						sendChat(u, if playing then "pause" else "play")
					else
						u.send("svc", if playing then "pause_autopilot" else "play", n.id)
					end
				end,
			},
		})
		kit.el(play, "icon", "span", { class = "oc-btn-ic", svg = if playing then SVG_PAUSE else SVG_PLAY })
		kit.el(play, "hint", "span", { class = "oc-action-hint", text = hint })
	end
	for i, s in ipairs(stages) do
		local cls = "oc-stage"
		if i < curIdx then
			cls ..= " oc-stage-past"
		elseif i == curIdx then
			cls ..= " oc-stage-now"
		end
		local stepBtn = kit.el(track, "st-" .. s.id, "button", {
			class = cls,
			disabled = not canRun or busy or (waiting and (bound or not n.countdown)),
			["aria-label"] = s.label .. ": " .. n.title,
			on = {
				click = function(u)
					if chat then sendChat(u, "next", s.id) else u.send("svc", "run_stage", n.id .. ":" .. s.id) end
				end,
			},
		})
		if i < curIdx then
			kit.el(stepBtn, "ck", "span", { class = "oc-stage-ck", svg = SVG_CHECK_SM })
		elseif i == curIdx then
			kit.el(stepBtn, "dt", "span", { class = "oc-stage-dot" })
		end
		kit.el(stepBtn, "lb", "span", { text = s.label })
	end
	if not inline and curIdx < #stages and canRun then
		local nextBtn = kit.el(pipeRow, "next", "button", {
			class = "oc-btn oc-btn-ghost oc-btn-sm oc-next-btn",
			disabled = busy or waiting,
			on = {
				click = function(u)
					if chat then sendChat(u, "next") else u.send("svc", "advance_stage", n.id) end
				end,
			},
		})
		kit.el(nextBtn, "t", "span", { text = "Next" })
		kit.el(nextBtn, "i", "span", { class = "oc-btn-ic", svg = SVG_ARROW_R })
	end
	if n.autopilot and (n.autopilotWait or "") ~= "" then
		kit.el(parent, "why", "div", { class = "oc-request oc-request-warn", text = n.autopilotWait })
	elseif n.countdown and canRun then
		kit.el(pipeRow, "countdown", "span", { class = "oc-countdown", text = n.requestNote })
	elseif waiting and canRun then
		kit.el(parent, "request", "div", { class = "oc-request", text = n.requestNote })
	end
	if canRun then
		renderSessionChecks(pipeRow, n.workers, if inline then n.workersBelow else nil,
			if #n.workers > 0 then n else nil, busy or waiting)
	end
end

-- Recorded progress is independent of a live tab. Keep checkout information
-- and historical holds on closed steps in Details.
local function showProgress(n: any, row: any): boolean
	return not n.isClosed and row.k ~= "Code" and row.k ~= "Recorded"
end

local function renderProgress(parent: any, n: any, inline: boolean)
	if inline and n.needsAttention and n.decisionPrompt ~= "" then
		kit.el(parent, "question", "div", {
			class = "oc-progress oc-progress-warn", text = n.decisionPrompt,
		})
	end
	for i, row in n.stateOfPlay do
		if showProgress(n, row) then
			local warn = row.k == "Waits on" or row.k == "Paused"
			kit.el(parent, "progress-" .. tostring(i), "div", {
				class = if warn then "oc-progress oc-progress-warn" else "oc-progress",
				text = row.k .. ": " .. row.v,
			})
		end
	end
end

-- The same case belongs to a proposed row, its focused card and later Details.
-- Only ordinary cards already show the goal separately.
local function renderReasoning(parent: any, n: any, goal: string?): boolean
	local count = 0
	local function field(key: string, label: string, value: string?)
		if not value or not string.find(value, "%S") then return end
		count += 1
		local row = kit.el(parent, key, "div", { class = "oc-kv oc-reason-" .. key })
		kit.el(row, "k", "span", { class = "oc-kv-k", text = label })
		kit.el(row, "v", "span", { class = "oc-kv-v", text = value })
	end
	if not goal then field("strategy", "Strategy", n.strategy) end
	field("need", "Why needed", n.necessity)
	if n.tactic ~= goal then field("tactic", "Tactic", n.tactic) end
	field("why", "Why this path", n.parallelAssumption)
	field("coverage", "How it fits", n.coverage)
	field("gap", "Known gap", n.coverageGap)
	field("sufficiency", "Done when", n.sufficiency)
	field("signal", "Reconsider if", n.invalidationSignal)
	return count > 0
end

local function renderProposal(parent: any, n: any)
	local body = kit.el(parent, "reasoning", "div", { class = "oc-reasoning" })
	if not renderReasoning(body, n, nil) then
		kit.el(body, "empty", "span", { class = "oc-details-empty", text = "No strategy or tactic recorded yet." })
	end
end

local renderBranch: (scope: any, parent: any, n: any, depth: number, isLast: boolean, ui: PaneUI) -> ()

-- Rows bleed back to the tree's left edge through `.oc-dN`; pane.css defines N up to this.
local MAX_BLEED_DEPTH = 10

renderBranch = function(scope: any, parent: any, n: any, depth: number, isLast: boolean, ui: PaneUI)
	local kids = n.children or {}
	local hasKids = #kids > 0
	local isExpanded = hasKids and (n.expanded == true)
	local pending = n.pendingDecisions or 0
	local needsDecision = n.needsAttention and not n.isClosed
	local hasWorker = not n.isClosed and #n.workers > 0
	local hasWorkersBelow = not n.isClosed and #n.workersBelow > 0
	local hasHelpers = not n.isClosed and (#n.helpers > 0 or #n.helpersBelow > 0)
	local hasRemote = not n.isClosed and (#n.remote > 0 or #n.remoteBelow > 0)
	local hasChat = not n.isClosed and (#n.linked > 0 or #n.linkedBelow > 0)
	local showWorkflow = (hasWorker or model.chat ~= nil) and canRunWorkflow(n)

	-- One state per node. The marker's colour carries it; its shape carries
	-- structure (a chevron means the step has sub-steps).
	local state = "todo"
	if n.isDone then
		state = "done"
	elseif needsDecision then
		state = "warn"
	elseif n.status == "paused" then
		state = "paused"
	elseif n.onHold then
		state = "warn"
	elseif pending > 0 or n.holdsBelow > 0 then
		state = "warn-soft"
	elseif not n.isClosed and n.working > 0 then
		state = "live"
	elseif not n.isClosed and n.workingBelow > 0 then
		state = "live-soft"
	end

	local branchClass = "oc-branch oc-d" .. math.min(depth, MAX_BLEED_DEPTH)
	if isLast then
		branchClass ..= " oc-branch-last"
	end
	if n.isDone then
		branchClass ..= " oc-branch-done"
	end
	-- An option that was turned down or put off: said beside the title, and dimmed.
	local setAside = if n.isDone then nil elseif n.disposition == "rejected" then "Not chosen" elseif n.disposition == "deferred" then "For later" else nil
	if setAside then
		branchClass ..= " oc-branch-aside"
	end

	-- Place in flat `scope` so nested keys stay ~12 bytes regardless of depth (0..N).
	local branch = kit.place(scope, sk(n.id), parent, "div", {
		class = branchClass,
		motion = { flip = 180, exit = 120 },
	})

	local row = kit.el(branch, "row", "div", {
		class = "oc-row" .. (if hasKids then " oc-row-parent" else "")
			.. (if hasWorker or hasWorkersBelow or hasHelpers or hasRemote or hasChat then " oc-row-with-workers" else "")
			.. (if hasRemote or hasChat or hasHelpers or hasWorkersBelow or (hasWorker and #n.workers > 2) then " oc-row-worker-stack" else ""),
		swipe = { right = "zoom", left = "agent" },
		on = {
			contextmenu = function(u, ev)
				openStepMenu(u, "shell/menu-host", n, { x = ev.clientX, y = ev.clientY })
			end,
			swipe = function(u, ev, rowNode)
				local val = ev.value or ""
				if string.find(val, "commit right", 1, true) then
					u.send("svc", "zoom", n.id)
				elseif string.find(val, "commit left", 1, true) and not n.isClosed then
					if hasWorker and #n.workers == 1 then
						u.send("svc", "focus_worker", workerTarget(n.workers[1]))
					elseif not hasWorker and not hasWorkersBelow and not hasRemote then
						askAgent(u, "pick", n, rowNode.key, nil)
					end
				end
			end,
		},
	})

	-- The row itself takes no click: the toggle, the zoom target and the agent
	-- button are siblings, so collapsing a branch can never zoom into it.
	if hasKids then
		kit.el(row, "tog", "button", {
			class = "oc-mk oc-mk-branch oc-mk-" .. state,
			svg = isExpanded and SVG_CHEV_D or SVG_CHEV_R,
			["aria-label"] = isExpanded and "Collapse sub-steps" or "Expand sub-steps",
			["aria-expanded"] = isExpanded and "true" or "false",
			on = {
				click = function(u)
					u.send("svc", "toggle_expand", n.id)
				end,
			},
		})
	end

	local main = kit.el(row, "main", "div", {
		class = "oc-row-main",
		on = {
			click = function(u)
				u.send("svc", "zoom", n.id)
			end,
		},
	})

	if not hasKids then
		if n.isDone then
			kit.el(main, "ok", "span", { class = "oc-mk oc-mk-leaf oc-mk-done", svg = SVG_CHECK_SM })
		else
			kit.el(main, "st", "span", { class = "oc-mk oc-mk-leaf oc-mk-" .. state })
		end
	end

	kit.el(main, "title", "span", { class = "oc-row-title" .. activityClass(n), text = n.title })

	local total = n.totalDescendants or 0
	if total > 0 then
		local doneD = n.doneDescendants or 0
		kit.el(main, "prog", "span", {
			class = "oc-row-prog",
			text = string.format("%d/%d", doneD, total),
			title = string.format("%d of %d sub-steps done", doneD, total),
		})
	end

	-- The inline workflow already highlights the current stage.
	if isProposed(n) then
		kit.el(main, "stage", "span", { class = "oc-pill oc-pill-warn oc-row-stage", text = "Proposed" })
	elseif setAside then
		kit.el(main, "stage", "span", { class = "oc-pill oc-pill-muted oc-row-stage", text = setAside })
	elseif not n.isDone then
		if not showWorkflow and n.status ~= "paused" then
			kit.el(main, "stage", "span", { class = "oc-pill oc-pill-muted oc-row-stage", text = n.stageLabel or "Aim" })
		end
		if not showWorkflow and n.autopilot and (n.autopilotWait or "") ~= "" then
			kit.el(main, "autopilot", "span", {
				class = "oc-pill oc-row-stage oc-pill-warn",
				text = "Autopilot waiting",
				title = n.autopilotWait,
			})
		end
	end

	if hasWorker or hasWorkersBelow or hasHelpers or hasRemote or hasChat then
		renderWorkers(row, n, true)
	end

	if isProposed(n) then
		local hidden = st.reasoningHidden[n.id] == true
		kit.el(row, "reason-toggle", "button", {
			class = "oc-pill-btn oc-pill-muted oc-reason-toggle",
			text = if hidden then "Show S&T" else "Hide S&T",
			["aria-label"] = (if hidden then "Show" else "Hide") .. " strategy and tactics: " .. n.title,
			["aria-expanded"] = if hidden then "false" else "true",
			on = { click = function() st.reasoningHidden[n.id] = not hidden end },
		})
		local proposal = kit.el(branch, "proposal", "div", { class = "oc-proposal" })
		if not hidden then renderProposal(proposal, n) end
		local decide = kit.el(proposal, "decide", "div", { class = "oc-decide" })
		for _, d in DECISIONS do
			kit.el(decide, d.disposition, "button", {
				class = "oc-pill-btn " .. d.pill,
				text = d.label,
				["aria-label"] = d.label .. ": " .. n.title,
				on = {
					click = function(u)
						u.send("svc", "promote", n.id .. ":" .. d.disposition)
					end,
				},
			})
		end
	end

	-- Decisions remain visible beside the worker control.
	local noteClass, noteText = nil, nil
	if n.isClosed then
		-- marker and dimmed title already say it
	elseif needsDecision then
		noteClass = "oc-row-end oc-pill oc-pill-warn"
		noteText = if n.status == "paused" then "Paused · Decision" elseif n.status == "blocked" then "Blocked" else "Decision"
	elseif n.onHold then
		noteClass, noteText = "oc-row-end oc-row-note oc-row-note-warn", if n.status == "paused" then "Paused" else "Waiting"
	elseif not isExpanded and (pending > 0 or n.holdsBelow > 0) then
		noteClass = "oc-row-end oc-row-note oc-row-note-warn"
		local notes = {}
		if pending > 0 then table.insert(notes, pending == 1 and "1 decision" or string.format("%d decisions", pending)) end
		if n.holdsBelow > 0 then table.insert(notes, string.format("%d on hold", n.holdsBelow)) end
		noteText = table.concat(notes, " · ")
	end
	if noteClass then
		kit.el(row, "note", "span", {
			class = noteClass,
			text = noteText,
			on = {
				click = function(u)
					u.send("svc", "zoom", n.id)
				end,
			},
		})
	end

	if not hasWorker and not hasWorkersBelow and not hasRemote and not hasHelpers and not n.isClosed and not isProposed(n)
		and not (model.chat and model.chat.boundStep == n.id) then
		kit.el(row, "qagent", "button", {
			class = "oc-icon-btn oc-qagent",
			svg = SVG_TERM,
			title = agentActionLabel(n),
			["aria-label"] = agentActionLabel(n),
			on = {
				click = function(u, _ev, btnNode)
					askAgent(u, "pick", n, btnNode.key, nil)
				end,
			},
		})
	end

	-- Rolled-up workers can be checked, but their parent has no stage controls of its own.
	local hasProgress = not n.isClosed and (#n.stateOfPlay > 0 or n.decisionPrompt ~= "")
	if showWorkflow or hasWorkersBelow or hasProgress then
		local workflow = kit.el(branch, "workflow", "div", {
			class = "oc-workflow" .. (if isExpanded then " oc-workflow-parent" else ""),
		})
		if hasProgress then renderProgress(workflow, n, true) end
		if showWorkflow then
			renderWorkflow(workflow, n, true)
		elseif hasWorkersBelow then
			renderSessionChecks(workflow, n.workersBelow, nil)
		end
	end

	if isExpanded then
		local kidsWrap = kit.el(branch, "k", "div", { class = "oc-children" })
		for idx, child in ipairs(kids) do
			renderBranch(scope, kidsWrap, child, depth + 1, idx == #kids, ui)
		end
	end
end

-- What steps point at --------------------------------------------------------

local REF_KINDS: { [string]: string } = { issue = "Issue", chat = "Chat", concept = "wm³ subject" }
local MAX_LOOSE_ROWS = 50

local function refTitle(r: any): string
	local id = string.match(r.ref, "^%a+:(.*)$") or r.ref
	if r.kind == "issue" then
		local name = if (r.title or "") ~= "" then id .. " · " .. r.title else id
		return if r.pull then "Pull request " .. name else name
	end
	return if (r.title or "") ~= "" then r.title else id
end

-- What the owner last said. An owner that could not be asked is "not known", never closed or idle.
local function refState(r: any): string
	if r.pending then
		return "reading…"
	elseif r.error ~= "" then
		return "not known: " .. r.error
	elseif r.kind == "concept" then
		return if r.state == "unknown" then "not on this wm³ map" else ""
	elseif r.kind == "chat" and r.where ~= "" then
		return r.state .. " on " .. r.where
	end
	return r.state
end

local function renderRefLines(parent: any, r: any)
	kit.el(parent, "t", "span", { class = "oc-ref-title", text = refTitle(r) })
	local state = refState(r)
	if state ~= "" then
		kit.el(parent, "s", "span", {
			class = if not r.pending and r.error ~= "" then "oc-ref-state oc-ref-unknown" else "oc-ref-state",
			text = state,
		})
	end
end

local function renderRefs(parent: any, refs: { any }, stepId: string)
	for i, r in ipairs(refs) do
		local row = kit.el(parent, "ref-" .. tostring(i), "div", { class = "oc-kv oc-ref" })
		kit.el(row, "k", "span", { class = "oc-kv-k", text = if r.pull then "Pull request" else REF_KINDS[r.kind] or r.kind })
		local words = kit.el(row, "v", "div", { class = "oc-kv-v oc-ref-v" })
		renderRefLines(words, r)
		local chatId = string.match(r.ref, "^chat:([0-9a-f]+)$")
		if chatId and #chatId == 12 then
			kit.el(words, "open", "button", {
				class = "oc-btn oc-btn-subtle oc-btn-sm oc-open-chat",
				text = "Open chat",
				on = {
					click = function(u)
						u.send("svc", "open_chat", stepId .. ":" .. chatId)
					end,
				},
			})
		end
	end
end

local LOOSE_KINDS = {
	{ key = "chat", one = "chat", many = "chats" },
	{ key = "issue", one = "issue", many = "issues" },
}

-- "Serves no step", at the foot of the tree: chats and open issues no step points at.
local function renderLoose(parent: any, loose: any, step: any)
	local parts = {}
	local counts: { string } = {}
	for _, spec in LOOSE_KINDS do
		local part = loose and loose[spec.key]
		if part and part.asked then
			table.insert(parts, { spec = spec, part = part })
			local n = #part.items
			local noun = if n == 1 then spec.one else spec.many
			-- A list an owner did not answer for is never counted as if it were whole.
			table.insert(counts, if part.stale then spec.many .. ": reading…"
				elseif #part.missing == 0 then tostring(n) .. " " .. noun
				elseif n > 0 then "at least " .. tostring(n) .. " " .. noun
				else spec.many .. " not known")
		end
	end
	if #parts == 0 then
		return
	end

	local sec = kit.el(parent, "loose", "section", { class = "oc-loose" })
	local head = kit.el(sec, "head", "button", {
		class = "oc-loose-head",
		["aria-expanded"] = if st.looseOpen then "true" else "false",
		on = {
			click = function()
				st.looseOpen = not st.looseOpen
			end,
		},
	})
	kit.el(head, "ic", "span", { class = "oc-btn-ic", svg = if st.looseOpen then SVG_CHEV_D else SVG_CHEV_R })
	kit.el(head, "lbl", "span", { class = "oc-sec-label", text = "Serves no step" })
	kit.el(head, "cnt", "span", { class = "oc-loose-count", text = table.concat(counts, " · ") })
	if not st.looseOpen then
		return
	end

	if not step then
		kit.el(sec, "hint", "p", { class = "oc-loose-note", text = "Open a step to link one of these to it." })
	end
	for _, p in parts do
		local key = p.spec.key
		for i, r in ipairs(p.part.items) do
			if i > MAX_LOOSE_ROWS then
				kit.el(sec, key .. "-more", "p", {
					class = "oc-loose-note",
					text = string.format("%d more %s. `outcomes unaligned` lists them all.", #p.part.items - MAX_LOOSE_ROWS, p.spec.many),
				})
				break
			end
			local row = kit.el(sec, "r-" .. sk(r.ref), "div", { class = "oc-loose-row oc-loose-" .. key })
			local words = kit.el(row, "w", "div", { class = "oc-ref-v" })
			renderRefLines(words, r)
			if step then
				kit.el(row, "link", "button", {
					class = "oc-btn oc-btn-subtle oc-btn-sm oc-link-btn",
					text = if model.linking == r.ref then "Linking…" else "Link",
					title = "Link to “" .. step.title .. "”",
					disabled = model.linking ~= "",
					on = {
						click = function(u)
							u.send("svc", "link_ref", step.id .. ":" .. r.ref)
						end,
					},
				})
			end
		end
		for i, line in ipairs(p.part.missing) do
			kit.el(sec, key .. "-missing-" .. tostring(i), "p", { class = "oc-loose-note oc-ref-unknown", text = line })
		end
	end
end

local function renderFocusCard(parent: any, n: any, ui: PaneUI)
	local card = kit.el(parent, "focus-card", "section", { class = "oc-card" })

	-- Card Head: Title + optional non-default status pill
	local head = kit.el(card, "head", "div", { class = "oc-card-head" })
	kit.el(head, "title", "h2", { class = "oc-card-title" .. activityClass(n), text = n.title })
	if n.chatLinked and model.chat.boundStep ~= n.id then
		kit.el(head, "chat-link", "span", {
			class = "oc-pill oc-pill-muted oc-chat-link",
			text = "Linked to this chat",
			title = "Reference only. This step’s workflow is not bound to this chat.",
		})
	end
	local chipLabel, chipTone = statusChipInfo(n)
	if chipLabel then
		kit.el(head, "status", "span", {
			class = "oc-pill oc-pill-" .. (chipTone or "muted"),
			text = chipLabel,
		})
	end

	local asked = isProposed(n)
	local goal = (n.strategy and n.strategy ~= "") and n.strategy or n.tactic
	if asked then
		renderProposal(card, n)
	elseif goal and goal ~= "" then
		kit.el(card, "goal", "p", { class = "oc-card-goal", text = goal })
	end

	local progress = {}
	if n.totalDescendants > 0 then
		table.insert(progress, string.format("%d of %d sub-steps done", n.doneDescendants, n.totalDescendants))
	end
	if not n.isClosed then
		if n.working > 0 then table.insert(progress, tostring(n.working) .. " working here") end
		if n.workingBelow > 0 then table.insert(progress, tostring(n.workingBelow) .. " working below") end
	end
	if #progress > 0 then
		kit.el(card, "summary", "div", { class = "oc-progress-summary", text = table.concat(progress, " · ") })
	end
	if not n.isClosed and #n.stateOfPlay > 0 then
		renderProgress(kit.el(card, "progress", "div", {}), n, false)
	end

	-- Where the step's Tether chat runs, when that is another machine
	if n.runningOn and n.runningOn ~= "" then
		local where = kit.el(card, "where", "div", {})
		kit.el(where, "on", "span", { class = "oc-pill oc-pill-muted", text = "Chat on " .. n.runningOn })
	end

	-- The focused step and a descendant can both need attention.
	if n.needsAttention and not n.isClosed then
		local promptText = (n.decisionPrompt and n.decisionPrompt ~= "") and n.decisionPrompt
			or (n.openBlocker and n.openBlocker ~= "") and n.openBlocker
			or "Choose how to proceed on this step."
		local callout = kit.el(card, "decision", "div", { class = "oc-callout oc-callout-warn" })
		local cLeft = kit.el(callout, "cl", "div", { class = "oc-callout-body" })
		kit.el(cLeft, "ic", "span", { class = "oc-callout-icon", svg = SVG_ALERT })
		kit.el(cLeft, "txt", "span", { class = "oc-callout-text", text = promptText })
		kit.el(callout, "btn", "button", {
			class = "oc-btn oc-btn-warn oc-btn-sm",
			text = "Decide",
			on = {
				click = function()
					st.composer = { mode = "decide", targetId = n.id, title = n.title, draft = "" }
				end,
			},
		})
	end
	if not n.isClosed and n.waitingBelowId and n.waitingBelowId ~= "" then
		local waitBar = kit.el(card, "wait-below", "button", {
			class = "oc-wait-bar",
			on = {
				click = function(u)
					u.send("svc", "zoom", n.waitingBelowId)
				end,
			},
		})
		kit.el(waitBar, "lbl", "span", {
			class = "oc-wait-lbl",
			text = if n.pendingDecisions > 0 then "Decision needed" else "On hold",
		})
		kit.el(waitBar, "ttl", "span", { class = "oc-wait-title", text = n.waitingBelowTitle or "" })
		kit.el(waitBar, "go", "span", { class = "oc-wait-go", svg = SVG_ARROW_R })
	end

	renderWorkflow(card, n, false)

	local assignment = n.assignment
	if canRunWorkflow(n) and type(assignment) == "table" then
		local failed = (assignment.failedAt or "") ~= ""
		local answered = (assignment.answeredAt or "") ~= ""
		local unconfirmed = (assignment.unconfirmedAt or "") ~= ""
		kit.el(card, "assignment", "div", {
			class = if failed or unconfirmed then "oc-request oc-request-warn" else "oc-request",
			text = if failed then "The agent didn’t acknowledge this step. Select an agent again."
				elseif answered then "The agent acknowledged this step."
				elseif unconfirmed then "Couldn’t verify the acknowledgement. Check the agent tab."
				elseif (assignment.takenAt or "") ~= "" then "The agent picked up the assignment. Waiting for its reply."
				else "Assignment queued. Waiting for the selected agent to pick it up.",
		})
	end

	-- Restrained 3-control primary action bar
	local actions = kit.el(card, "actions", "div", { class = "oc-actions" })
	local isBusy = model and model.busyId == n.id

	-- A proposal put off or turned down can still be taken up from here.
	if asked or (not n.isDone and (n.disposition == "deferred" or n.disposition == "rejected")) then
		for _, d in DECISIONS do
			if asked or d.disposition == "selected" then
				kit.el(actions, "decide-" .. d.disposition, "button", {
					class = "oc-btn " .. (if asked then d.button else "oc-btn-subtle"),
					text = d.label,
					on = {
						click = function(u)
							u.send("svc", "promote", n.id .. ":" .. d.disposition)
						end,
					},
				})
			end
		end
	end

	if not n.isClosed and (#n.workers > 0 or #n.helpers > 0 or #n.remote > 0 or #n.linked > 0) then
		renderWorkers(actions, n, false)
	end
	if (n.isClosed or #n.workers == 0) and n.disposition ~= "rejected" and not asked
		and not (model.chat and model.chat.boundStep == n.id) then
		local primaryBtn = kit.el(actions, "agent", "button", {
			class = if model.chat then "oc-btn oc-btn-subtle" else "oc-btn oc-btn-primary",
			disabled = isBusy,
			on = {
				click = function(u, _ev, btnNode)
					askAgent(u, "pick", n, btnNode.key, nil)
				end,
			},
		})
		kit.el(primaryBtn, "ic", "span", { class = "oc-btn-ic", svg = SVG_TERM })
		kit.el(primaryBtn, "lbl", "span", { text = isBusy and "Opening…" or agentActionLabel(n) })
	end

	local detBtn = kit.el(actions, "details-btn", "button", {
		class = "oc-btn oc-btn-subtle oc-details-toggle" .. (if st.detailsOpen then " oc-btn-active" else ""),
		on = {
			click = function()
				st.detailsOpen = not st.detailsOpen
			end,
		},
	})
	kit.el(detBtn, "lbl", "span", { text = "Details" })
	kit.el(detBtn, "ic", "span", { class = "oc-btn-ic", svg = st.detailsOpen and SVG_CHEV_D or SVG_CHEV_R })

	if n.disposition ~= "rejected" then
		kit.el(actions, "more-btn", "button", {
			class = "oc-btn oc-btn-subtle oc-btn-icon",
			svg = SVG_DOTS,
			["aria-label"] = "More actions",
			on = {
				click = function(u, _ev, btnNode)
					openStepMenu(u, btnNode.key, n, nil)
				end,
			},
		})
	end

	-- Disclosed S&T Reasoning & Context (`Details`)
	if st.detailsOpen then
		local det = kit.el(card, "details", "div", { class = "oc-details" })
		local rows: { { k: string, v: string } } = {}
		for _, row in n.stateOfPlay or {} do
			if not showProgress(n, row) then table.insert(rows, row) end
		end
		local hasReasoning = asked or renderReasoning(det, n, goal)
		if n.lastDecision and n.lastDecision ~= "" then
			table.insert(rows, { k = "Last decision", v = n.lastDecision })
		end
		if n.repos and #n.repos > 0 then
			table.insert(rows, { k = "Repos", v = table.concat(n.repos, ", ") })
		end
		local hostInfo = (n.tetherPeer and n.tetherPeer ~= "") and n.tetherPeer
			or (n.preferredHost and n.preferredHost ~= "") and n.preferredHost
			or ""
		if hostInfo ~= "" then
			table.insert(rows, { k = "Peer", v = hostInfo })
		end

		local refs = model.refs or {}
		if not hasReasoning and #rows == 0 and #refs == 0 then
			kit.el(det, "empty", "p", {
				class = "oc-details-empty",
				text = "No reasoning recorded yet — open an agent to flesh out this step's Strategy & Tactic.",
			})
		else
			for idx, item in ipairs(rows) do
				local dl = kit.el(det, "r-" .. tostring(idx), "div", { class = "oc-kv" })
				kit.el(dl, "k", "span", { class = "oc-kv-k", text = item.k })
				kit.el(dl, "v", "span", { class = "oc-kv-v", text = item.v })
			end
			renderRefs(det, refs, n.id)
		end

		local notesBtn = kit.el(det, "open-notes", "button", {
			class = "oc-btn oc-btn-subtle oc-details-open",
			on = {
				click = function(u)
					u.send("svc", "open_notes", n.id)
				end,
			},
		})
		kit.el(notesBtn, "lbl", "span", { text = "Open notes" })

		if n.checks and #n.checks > 0 then
			local chWrap = kit.el(det, "checks", "div", { class = "oc-checks" })
			for i, ch in ipairs(n.checks) do
				local item = kit.el(chWrap, "c-" .. tostring(i), "div", { class = "oc-check-item" })
				kit.el(item, "k", "span", { class = "oc-check-kind", text = ch.kind })
				kit.el(item, "s", "span", { class = "oc-check-sum", text = ch.summary })
			end
		end
	end

	-- Inline composer when deciding on this focused step
	if st.composer and st.composer.mode == "decide" and st.composer.targetId == n.id then
		renderComposer(card, ui)
	end
end

-- The agent tabs open on the zoomed step or the steps under it, by repo. A click brings
-- the tab forward. Nothing at all when there are none.
local function renderStepTabs(parent: any, repos: any)
	if type(repos) ~= "table" or #repos == 0 then
		return
	end
	local sec = kit.el(parent, "step-tabs", "section", { class = "oc-tabs" })
	kit.el(sec, "h", "h3", { class = "oc-tabs-head", text = "Open agent tabs" })
	for ri, g in ipairs(repos) do
		kit.el(sec, "repo-" .. tostring(ri), "div", { class = "oc-tabs-repo", text = g.repo ~= "" and g.repo or "No repo" })
		for si, s in ipairs(g.steps) do
			for ti, t in ipairs(s.tabs) do
				local name = (t.title and t.title ~= "") and t.title or ("Tab " .. tostring(t.tab or ""))
				local group = kit.el(sec, string.format("t-%d-%d-%d", ri, si, ti), "div", { class = "oc-session" })
				local row = kit.el(group, "jump", "div", {
					class = if t.onScreen then "oc-tabs-row oc-tabs-visible" else "oc-tabs-row oc-tabs-jump",
					title = if t.onScreen then "Already visible" else nil,
					on = if t.onScreen then nil else {
						click = function(u)
							u.send("svc", "focus_worker", workerTarget(t))
						end,
					},
				})
				kit.el(row, "n", "span", { class = "oc-tabs-name", text = name })
				kit.el(row, "s", "span", { class = "oc-tabs-step", text = s.title })
				renderSessionChecks(group, { t }, nil)
			end
		end
	end
end

local function renderTree(ui: PaneUI)
	view.render(ui, "", nil, function(root)
		local shell = kit.el(root, "shell", "div", {
			class = "oc-shell",
			tabindex = "0",
			keys = {
				escape = "esc",
				backspace = "up",
				r = "refresh",
				m = "toggle_map",
				h = "toggle_done",
			},
			on = {
				shortcut = function(u, ev)
					if ev.value == "esc" then
						if st.composer then
							st.composer = nil
							renderTree(u)
						elseif st.detailsOpen then
							st.detailsOpen = false
							renderTree(u)
						elseif model and model.zoomId ~= "" then
							u.send("svc", "zoom_parent", "")
						end
					elseif ev.value == "up" and not st.composer and model and model.zoomId ~= "" then
						u.send("svc", "zoom_parent", "")
					elseif ev.value == "refresh" and not st.composer then
						u.send("svc", "refresh", "")
					elseif ev.value == "toggle_map" and not st.composer and model then
						u.send("svc", "set_view", model.viewMode == "map" and "outline" or "map")
					elseif ev.value == "toggle_done" and not st.composer and model then
						u.send("svc", "set_show_done", if model.showDone then "0" else "1")
					end
				end,
			},
		})

		-- Invisible hosts for context menus and modal confirmations
		kit.el(shell, "menu-host", "div", {
			class = "oc-host-anchor",
			on = {
				menu = function(u, ev)
					handleMenuChoice(u, ev.value or "")
					renderTree(u)
				end,
			},
		})
		kit.el(shell, "confirm-host", "div", {
			class = "oc-host-anchor",
			on = {
				confirm = function(u, ev)
					local pc = st.pendingConfirm
					st.pendingConfirm = nil
					if pc and ev.value == "confirm" then
						u.send("svc", pc.act, pc.id)
					end
				end,
			},
		})

		if model and model.linkChoices then
			local choices = model.linkChoices
			local body = kit.el(shell, "links", "main", { class = "oc-body oc-chat-links" })
			local hasProjects = #choices.projects > 0
			local title = if not choices.linked then "Link this chat"
				elseif hasProjects then "Linked repositories" else "Linked trees"
			kit.el(body, "title", "h2", { class = "oc-card-title", text = title })
			if not choices.linked then
				local words = if hasProjects or #choices.other > 0 then "No linked outcomes yet. Choose a tree to link this chat."
					else "No Outcomes trees on this Tern machine."
				kit.el(body, "empty", "p", { class = "oc-loose-note", text = words })
			end
			local function group(key: string, rows: { any })
				if #rows == 0 then return end
				local list = kit.el(body, key, "div", { class = "oc-chat-group" })
				for _, tree in rows do
					local btn = kit.el(list, sk(tree.key), "button", {
						class = "oc-chat-project",
						on = { click = function(u) u.send("svc", "choose_chat_tree", tree.key) end },
					})
					kit.el(btn, "name", "span", { class = "oc-chat-name", text = tree.title, title = tree.title })
					if tree.count > 0 then
						local label = if tree.count == 1 then "1 linked outcome" else tostring(tree.count) .. " linked outcomes"
						kit.el(btn, "count", "span", { class = "oc-chat-count", text = label })
					end
				end
			end
			group("projects", choices.projects)
			if hasProjects and #choices.other > 0 then
				kit.el(body, "other-heading", "h3", { class = "oc-brand", text = "Other trees" })
			end
			group("other", choices.other)
			return
		end

		if not model or (not model.loaded and model.loading) then
			kit.el(shell, "loading", "div", { class = "oc-empty", text = "Loading outcomes…" })
			return
		end

		if model.error and model.error ~= "" then
			local errBox = kit.el(shell, "err", "div", { class = "oc-error" })
			kit.el(errBox, "t", "span", { text = model.error })
			kit.el(errBox, "b", "button", {
				class = "oc-btn oc-btn-subtle oc-btn-sm",
				text = "Retry",
				on = {
					click = function(u)
						u.send("svc", "refresh", "")
					end,
				},
			})
			return
		end

		-- ------------------------------------------------------------ Top Bar
		local topbar = kit.el(shell, "topbar", "header", { class = "oc-topbar" })
		local navLeft = kit.el(topbar, "left", "div", { class = "oc-topbar-left" })

		local isZoomed = model.zoomId and model.zoomId ~= ""
		local canZoomAll = isZoomed and ((model.rootCount or 0) > 1 or #(model.ancestors or {}) > 0)
		if canZoomAll then
			local backBtn = kit.el(navLeft, "back", "button", {
				class = "oc-nav-back",
				on = {
					click = function(u)
						if #(model.ancestors or {}) > 0 then
							u.send("svc", "zoom_parent", "")
						else
							u.send("svc", "zoom", "")
						end
					end,
				},
			})
			kit.el(backBtn, "ic", "span", { class = "oc-btn-ic", svg = SVG_ARROW_L })
			local backLabel = if #(model.ancestors or {}) > 0 then "Up" else "All"
			kit.el(backBtn, "tx", "span", { text = backLabel })
		else
			local brand = if model.storeName and model.storeName ~= "" then "Outcomes: " .. model.storeName else "Outcomes"
			kit.el(navLeft, "brand", "span", { class = "oc-brand", text = brand })
		end

		-- Segmented Outline | Map switcher
		local seg = kit.el(topbar, "seg", "div", { class = "oc-seg" })
		local isMap = model.viewMode == "map"
		local outBtn = kit.el(seg, "outline", "button", {
			class = "oc-seg-btn oc-seg-outline" .. (if isMap then "" else " oc-seg-on"),
			on = {
				click = function(u)
					u.send("svc", "set_view", "outline")
				end,
			},
		})
		kit.el(outBtn, "ic", "span", { class = "oc-seg-ic", svg = SVG_OUTLINE })
		kit.el(outBtn, "tx", "span", { text = "Tree" })

		local mapBtn = kit.el(seg, "map", "button", {
			class = "oc-seg-btn oc-seg-map" .. (if isMap then " oc-seg-on" else ""),
			on = {
				click = function(u)
					u.send("svc", "set_view", "map")
				end,
			},
		})
		kit.el(mapBtn, "ic", "span", { class = "oc-seg-ic", svg = SVG_MAP })
		kit.el(mapBtn, "tx", "span", { text = "Map" })

		-- Right controls: clickable Decisions pill (only when decisions exist) + New button
		local navRight = kit.el(topbar, "right", "div", { class = "oc-topbar-right" })
		local decisions = model.decisions or {}
		if #decisions > 0 then
			kit.el(navRight, "dec-pill", "button", {
				class = "oc-pill-btn oc-pill-warn",
				text = #decisions == 1 and "1 decision" or string.format("%d decisions", #decisions),
				on = {
					click = function(u)
						u.send("svc", "zoom", decisions[1].id)
					end,
				},
			})
		end
		local newBtn = kit.el(navRight, "new", "button", {
			class = "oc-btn oc-btn-ghost oc-btn-sm",
			on = {
				click = function()
					st.composer = { mode = "add_root", targetId = "", title = "", draft = "" }
					renderTree(ui)
				end,
			},
		})
		kit.el(newBtn, "ic", "span", { class = "oc-btn-ic", svg = SVG_PLUS })
		kit.el(newBtn, "tx", "span", { text = "New" })

		if model.localOnly or model.localLimit ~= "" or model.peerLimits ~= "" then
			local limits = {}
			if model.localOnly then table.insert(limits, "Local workers only") end
			if model.localLimit ~= "" then table.insert(limits, model.localLimit) end
			if model.peerLimits ~= "" then table.insert(limits, model.peerLimits) end
			kit.el(shell, "coverage", "div", {
				class = "oc-coverage",
				text = "Worker visibility · " .. table.concat(limits, " · "),
				title = "Some agents may be missing. Only verified sessions are shown.",
			})
		end
		if model.copyProblem and model.copyProblem ~= "" then
			kit.el(shell, "copy", "div", {
				class = "oc-coverage",
				text = "The second copy of these outcomes is not up to date. Run `outcomes project` here to see why.",
				title = model.copyProblem,
			})
		end

		-- Opened from a chat: say what could not be selected, and offer to link a chat no step serves.
		local chat = model.chat
		if chat and (chat.notice ~= "" or not chat.linked) then
			local bar = kit.el(shell, "from-chat", "div", { class = "oc-coverage oc-from-chat" })
			local step = model.focused
			local words = if chat.notice ~= "" then chat.notice
				elseif step then "No step here links chat " .. chat.id .. "."
				else "No step here links chat " .. chat.id .. ". Open a step to link it."
			kit.el(bar, "t", "span", { class = "oc-from-chat-text", text = words })
			if step and not chat.linked then
				kit.el(bar, "link", "button", {
					class = "oc-btn oc-btn-subtle oc-btn-sm",
					text = if model.linking == "chat:" .. chat.id then "Linking…" else "Link only",
					title = "Link chat " .. chat.id .. " to “" .. step.title .. "” as a reference only.",
					disabled = model.linking ~= "" or chat.busyStep ~= "",
					on = {
						click = function(u)
							u.send("svc", "link_ref", step.id .. ":chat:" .. chat.id)
						end,
					},
				})
			end
			if chat.notice ~= "" then
				kit.el(bar, "x", "button", {
					class = "oc-btn oc-btn-ghost oc-btn-sm",
					text = "Dismiss",
					on = {
						click = function(u)
							u.send("svc", "dismiss_chat_notice", "")
						end,
					},
				})
			end
		end

		for i, title in model.preparing or {} do
			kit.el(shell, "preparing-" .. tostring(i), "div", { class = "oc-coverage oc-preparing", text = "Getting this computer ready… “" .. title .. "”" })
		end

		-- Starts on other computers that did not simply work
		for _, notice in model.notices or {} do
			local box = kit.el(shell, "notice-" .. sk(notice.id), "div", { class = "oc-refused oc-notice" })
			kit.el(box, "t", "strong", { text = notice.heading })
			for i, problem in notice.problems do
				kit.el(box, "p-" .. tostring(i), "p", { class = "oc-refused-why", text = problem })
			end
			local foot = kit.el(box, "foot", "div", { class = "oc-refused-foot" })
			kit.el(foot, "x", "button", {
				class = "oc-btn oc-btn-ghost oc-btn-sm",
				text = "Dismiss",
				on = {
					click = function(u)
						u.send("svc", "dismiss_notice", notice.id)
					end,
				},
			})
		end

		-- Why nothing was opened
		local refused = model.refused
		if refused then
			local box = kit.el(shell, "refused", "div", { class = "oc-refused" })
			local what = if refused.check then refused.check .. " on “" .. refused.title .. "”" else "“" .. refused.title .. "”"
			kit.el(box, "t", "strong", { text = what .. " was not opened. This computer is not ready for the step:" })
			for i, problem in refused.problems do
				kit.el(box, "p-" .. tostring(i), "p", { class = "oc-refused-why", text = problem })
			end
			local foot = kit.el(box, "foot", "div", { class = "oc-refused-foot" })
			local hint = if refused.check
				then "Sort these out, then run " .. refused.check .. " again."
				else "`outcomes launch " .. refused.id .. " --anyway` starts an agent regardless."
			kit.el(foot, "hint", "span", { text = hint })
			kit.el(foot, "x", "button", {
				class = "oc-btn oc-btn-ghost oc-btn-sm",
				text = "Dismiss",
				on = {
					click = function(u)
						u.send("svc", "dismiss_refused", "")
					end,
				},
			})
		end

		-- Undo banner after recent archive/done
		if model.lastRetired then
			local undoBar = kit.el(shell, "undo", "div", { class = "oc-undo-bar" })
			kit.el(undoBar, "t", "span", {
				text = model.lastRetired.note or ('Updated "' .. model.lastRetired.title .. '"'),
			})
			kit.el(undoBar, "b", "button", {
				class = "oc-btn oc-btn-ghost oc-btn-sm",
				text = "Undo",
				on = {
					click = function(u)
						u.send("svc", "undo_retire", "")
					end,
				},
			})
		end

		-- Inline root composer
		if st.composer and st.composer.mode == "add_root" then
			renderComposer(shell, ui)
		end

		-- ------------------------------------------------------------ Scroll Body
		local body = kit.el(shell, "body", "main", { class = "oc-body" })

		-- Tapered Ancestor Spine (when zoomed to depth >= 1; zero parent siblings!)
		local ancestors = model.ancestors or {}
		if #ancestors > 0 then
			local spine = kit.el(body, "spine", "nav", { class = "oc-spine", ["aria-label"] = "Lineage" })
			for i, anc in ipairs(ancestors) do
				local ak = sk(anc.id)
				local ancBtn = kit.el(spine, "a-" .. ak, "button", {
					class = "oc-ancestor",
					["data-tier"] = tostring(math.min(3, #ancestors - i + 1)),
					on = {
						click = function(u)
							u.send("svc", "zoom", anc.id)
						end,
					},
				})
				kit.el(ancBtn, "t", "span", { class = "oc-ancestor-title" .. activityClass(anc), text = anc.title })
				kit.el(ancBtn, "s", "span", { class = "oc-ancestor-stage", text = anc.stage })
				-- Crisp centered vertical connector stem down to next tier / focused card
				kit.el(spine, "s-" .. ak, "div", { class = "oc-spine-stem", svg = SVG_STEM })
			end
		end

		-- Empty store state
		if (model.totalNodes or 0) == 0 then
			local empty = kit.el(body, "empty", "div", { class = "oc-empty-card" })
			kit.el(empty, "h", "h3", { text = "No outcomes yet" })
			kit.el(empty, "p", "p", { text = "Start with one top-level Strategy & Tactic outcome, then nest sub-steps as you decompose the work." })
			kit.el(empty, "b", "button", {
				class = "oc-btn oc-btn-primary",
				text = "Add first outcome",
				on = {
					click = function()
						st.composer = { mode = "add_root", targetId = "", title = "", draft = "" }
						renderTree(ui)
					end,
				},
			})
			return
		end

		-- ------------------------------------------------------------ Map Mode (2D Canvas)
		if isMap then
			local mapWrap = kit.el(body, "map-wrap", "div", { class = "oc-map-wrap" })
			local canvasItems, edgeSvg, cw, ch = buildMapCanvas(model.mapRoots or {}, model.zoomId or "", st.hoverCanvasId)
			local scroll = kit.el(mapWrap, "map-scroll", "div", { class = "oc-map-scroll" })
			local wCls = if cw > 1400 then "oc-map-w4" elseif cw > 960 then "oc-map-w3" elseif cw > 680 then "oc-map-w2" else "oc-map-w1"
			local hCls = if ch > 960 then "oc-map-h5" elseif ch > 700 then "oc-map-h4" elseif ch > 480 then "oc-map-h3" elseif ch > 320 then "oc-map-h2" else "oc-map-h1"
			local stage = kit.el(scroll, "stage", "div", { class = "oc-map-stage " .. wCls .. " " .. hCls })
			kit.el(stage, "edges", "div", { class = "oc-map-edges", svg = edgeSvg })
			kit.el(stage, "canvas", "div", {
				class = "oc-map-canvas",
				canvas = canvasItems,
				on = {
					hit = function(u, ev)
						local target = ev.value or ""
						local id = string.match(target, "^node:(.+)$")
						if id then
							if id == model.zoomId then
								u.send("svc", "set_view", "outline")
							else
								u.send("svc", "zoom", id)
							end
						end
					end,
					hover = function(u, ev)
						local nextH = ev.value or ""
						if nextH ~= st.hoverCanvasId then
							st.hoverCanvasId = nextH
							renderTree(u)
						end
					end,
				},
			})
			local hint = kit.el(mapWrap, "hint", "div", { class = "oc-map-hint" })
			kit.el(hint, "t", "span", {
				text = "Click any step to zoom in · Click the active step to open its controls",
			})
			return
		end

		-- ------------------------------------------------------------ Outline Mode
		if model.focused then
			renderFocusCard(body, model.focused, ui)
		end

		local branches = model.branches or {}
		local closedInScope = model.closedInScope or 0
		local treeSec = kit.el(body, "tree-sec", "section", { class = "oc-tree-section" })

		if #branches > 0 or closedInScope > 0 then
			local secHead = kit.el(treeSec, "head", "div", { class = "oc-sec-head" })
			local label = if model.focused then model.focused.title else "Outcomes"
			kit.el(secHead, "lbl", "span", { class = "oc-sec-label", text = label })
			kit.el(secHead, "cnt", "span", { class = "oc-sec-count", text = tostring(#branches) })
			if closedInScope > 0 then
				kit.el(secHead, "done", "button", {
					class = "oc-sec-toggle",
					text = if model.showDone then "Hide closed" else string.format("Show %d closed", closedInScope),
					on = {
						click = function(u)
							u.send("svc", "set_show_done", if model.showDone then "0" else "1")
						end,
					},
				})
			end
		end

		if #branches > 0 then
			local list = kit.el(treeSec, "list", "div", { class = "oc-tree" })
			for idx, b in ipairs(branches) do
				renderBranch(root, list, b, 0, idx == #branches, ui)
			end
		elseif closedInScope > 0 then
			local allDone = kit.el(treeSec, "leaf", "div", { class = "oc-leaf-hint" })
			kit.el(allDone, "t", "span", { text = "No open steps here." })
		elseif model.focused then
			local leafNote = kit.el(treeSec, "leaf", "div", { class = "oc-leaf-hint" })
			kit.el(leafNote, "t", "span", { text = "Leaf step — nest sub-steps whenever this tactic splits into smaller moves." })
		end

		-- Inline "+ Add sub-step" trigger & composer at bottom of current level
		if model.focused and model.focused.disposition ~= "rejected" then
			if st.composer and st.composer.mode == "nest" and st.composer.targetId == model.focused.id then
				renderComposer(treeSec, ui)
			else
				local addSub = kit.el(treeSec, "add-sub", "button", {
					class = "oc-add-sub",
					on = {
						click = function()
							st.composer = {
								mode = "nest",
								targetId = model.focused.id,
								title = model.focused.title,
								draft = "",
							}
							renderTree(ui)
						end,
					},
				})
				kit.el(addSub, "ic", "span", { class = "oc-btn-ic", svg = SVG_PLUS })
				kit.el(addSub, "tx", "span", { text = "Add sub-step" })
			end
		end
		renderStepTabs(body, model.stepTabs)
		renderLoose(body, model.loose, model.focused)
	end)
end

return {
	mount = function(ui: PaneUI, initialModel: any)
		model = initialModel
		renderTree(ui)
	end,

	update = function(ui: PaneUI, nextModel: any)
		local prevZoom = model and model.zoomId or ""
		local nextZoom = nextModel and nextModel.zoomId or ""
		if prevZoom ~= nextZoom then
			st.detailsOpen = false
			st.composer = nil
		end
		model = nextModel
		renderTree(ui)
		answerAgentAsk(ui)
		drawOpenMenu(ui)
		drawNextMenu(ui)
	end,

	event = function(ui: PaneUI, ev: PaneEvent)
		if ev.ev == "shortcut" and ev.value == "composer_submit" then
			submitComposer(ui)
			renderTree(ui)
			return
		elseif ev.ev == "shortcut" and ev.value == "composer_cancel" then
			st.composer = nil
			renderTree(ui)
			return
		elseif ev.ev == "menu" then
			handleMenuChoice(ui, ev.value or "")
			renderTree(ui)
			return
		end
		local handled = view.event(ui, ev)
		if handled then
			renderTree(ui)
		end
	end,
}
