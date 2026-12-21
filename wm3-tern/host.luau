-- Service half for the wm³ pane (`wm3.map` block).
--
-- Reads from the Tether on this machine and hands the pane a plain model:
--   - the concept map (`GET /graph`), laid out here, with dream associations;
--   - thoughts (`GET /thoughts`) and the original passage behind one (`POST /passage`);
--   - named things, through the librarian chat, which may only read the graph
--     (`POST /librarian`, then `entity_search` / `entity_open` on `POST /chats/{id}/graph`).
-- Nothing here writes to Tether's graphs.

local DEFAULT_PORT = "8733"
local RELOAD_MS = 15000
local MAX_MESSAGES = 80
local MAX_MESSAGE_CHARS = 6000

-- Map geometry, in pixels. The pane sizes its stage with classes, so the stage grows in steps.
local CARD_W, CARD_H = 184, 46
local GAP_X, GAP_Y = 26, 22
local SCALE_X, SCALE_Y = 190, 88
local PAD = 24
local STEP_W, MIN_W, MAX_W = 400, 800, 6000
local STEP_H, MIN_H, MAX_H = 300, 300, 6000

local function urlencode(s: string): string
	return (string.gsub(s, "[^%w%-_%.~]", function(c)
		return string.format("%%%02X", string.byte(c))
	end))
end

local function str(v: any): string
	return if type(v) == "string" then v else ""
end

local function list(v: any): { any }
	return if type(v) == "table" then v else {}
end

-- ------------------------------------------------------------------ layout

-- Places concepts so linked ones sit near each other: a spring layout in unit space
-- (kept per concept so the map holds still when a refresh adds to it), stretched to card
-- proportions, then nudged until no two cards overlap.
local function layoutMap(keys: { string }, links: { any }, unit: { [string]: any }): ({ [string]: any }, number, number)
	local n = #keys
	if n == 0 then
		return {}, MIN_W, MIN_H
	end
	local idx: { [string]: number } = {}
	local pos: { any } = {}
	local r0 = 0.6 * math.sqrt(n)
	for i, k in ipairs(keys) do
		idx[k] = i
		local p = unit[k]
		if p then
			pos[i] = { x = p.x, y = p.y }
		else
			local a = (i - 1) / n * 2 * math.pi
			pos[i] = { x = r0 * math.cos(a), y = r0 * math.sin(a) }
		end
	end
	local edges: { any } = {}
	for _, l in ipairs(links) do
		table.insert(edges, { idx[l.a], idx[l.b] })
	end

	local iterations = math.clamp(6000 // n, 40, 300)
	local temp = 0.25 * math.sqrt(n)
	local disp: { any } = {}
	for _ = 1, iterations do
		for i = 1, n do
			disp[i] = { x = 0, y = 0 }
		end
		for i = 1, n - 1 do
			for j = i + 1, n do
				local dx, dy = pos[i].x - pos[j].x, pos[i].y - pos[j].y
				local d2 = dx * dx + dy * dy
				if d2 < 1e-4 then
					dx, dy = 0.01 * (j - i), 0.013
					d2 = dx * dx + dy * dy
				end
				local f = 1 / d2
				disp[i].x += dx * f
				disp[i].y += dy * f
				disp[j].x -= dx * f
				disp[j].y -= dy * f
			end
		end
		for _, e in ipairs(edges) do
			local i, j = e[1], e[2]
			local dx, dy = pos[i].x - pos[j].x, pos[i].y - pos[j].y
			local d = math.sqrt(dx * dx + dy * dy)
			disp[i].x -= dx * d
			disp[i].y -= dy * d
			disp[j].x += dx * d
			disp[j].y += dy * d
		end
		for i = 1, n do
			local dx = disp[i].x - pos[i].x * 0.9
			local dy = disp[i].y - pos[i].y * 0.9
			local len = math.sqrt(dx * dx + dy * dy)
			if len > 0 then
				local s = math.min(len, temp) / len
				pos[i].x += dx * s
				pos[i].y += dy * s
			end
		end
		temp *= 0.985
	end
	for i, k in ipairs(keys) do
		unit[k] = { x = pos[i].x, y = pos[i].y }
	end

	local px: { any } = {}
	for i = 1, n do
		px[i] = { x = pos[i].x * SCALE_X, y = pos[i].y * SCALE_Y }
	end
	local needX, needY = CARD_W + GAP_X, CARD_H + GAP_Y
	for _ = 1, 120 do
		local moved = false
		for i = 1, n - 1 do
			for j = i + 1, n do
				local dx, dy = px[j].x - px[i].x, px[j].y - px[i].y
				local ox, oy = needX - math.abs(dx), needY - math.abs(dy)
				if ox > 0 and oy > 0 then
					moved = true
					if ox / needX < oy / needY then
						local s = ox / 2 * (if dx >= 0 then 1 else -1)
						px[i].x -= s
						px[j].x += s
					else
						local s = oy / 2 * (if dy >= 0 then 1 else -1)
						px[i].y -= s
						px[j].y += s
					end
				end
			end
		end
		if not moved then
			break
		end
	end

	local minX, minY = math.huge, math.huge
	for i = 1, n do
		minX = math.min(minX, px[i].x)
		minY = math.min(minY, px[i].y)
	end
	local at: { [string]: any } = {}
	local maxX, maxY = 0, 0
	for i, k in ipairs(keys) do
		local x = math.floor(px[i].x - minX + PAD + 0.5)
		local y = math.floor(px[i].y - minY + PAD + 0.5)
		at[k] = { x = x, y = y }
		maxX = math.max(maxX, x + CARD_W + PAD)
		maxY = math.max(maxY, y + CARD_H + PAD)
	end
	local w = math.clamp(math.ceil(maxX / STEP_W) * STEP_W, MIN_W, MAX_W)
	local h = math.clamp(math.ceil(maxY / STEP_H) * STEP_H, MIN_H, MAX_H)
	return at, w, h
end

-- ------------------------------------------------------------------- state

local function newState(saved: any): any
	local s = if type(saved) == "table" then saved else {}
	return {
		base = nil,
		problem = nil,
		loaded = false,
		error = nil,
		unmounted = false,
		timer = nil,
		tab = if s.tab == "thoughts" or s.tab == "entities" then s.tab else "map",
		dreams = s.dreams == true,
		selected = if type(s.selected) == "string" and s.selected ~= "" then s.selected else nil,
		-- the graph
		concepts = {},
		keys = {},
		links = {},
		assoc = {},
		stretches = {},
		sig = "",
		unit = {},
		at = {},
		mapW = MIN_W,
		mapH = MIN_H,
		refreshLine = "",
		refreshRunning = false,
		detail = nil, -- { key, earlier, loading, error }
		thoughts = { q = "", label = "", loading = false, error = nil, items = {}, searched = false, partial = false, warming = false },
		entities = { q = "", loading = false, error = nil, items = {}, searched = false, open = nil },
		librarian = nil,
		reader = nil,
	}
end

-- ----------------------------------------------------------------- Tether

local function request(state: any, method: string, path: string, body: any, cb: (any, string?) -> ())
	local opts: any = { method = method, timeout_ms = 20000, headers = { ["Content-Type"] = "application/json" } }
	if body ~= nil then
		opts.body = tern.json.encode(body)
	end
	tern.fetch(state.base .. path, opts, function(r)
		if state.unmounted then
			return
		end
		if r.error then
			cb(nil, "Tether did not answer (" .. r.error .. ").")
			return
		end
		local ok, data = pcall(tern.json.decode, r.body)
		if r.status ~= 200 then
			local said = if ok and type(data) == "table" then str(data.error) else ""
			cb(nil, if said ~= "" then said else "Tether answered " .. tostring(r.status) .. ".")
		elseif not ok then
			cb(nil, "Tether sent something this pane could not read.")
		else
			cb(data, nil)
		end
	end)
end

-- Named things are read through the librarian chat: Tether lets it read the graphs
-- and nothing else, and reading leaves no trace in it.
local function withLibrarian(state: any, cb: (string?, string?) -> ())
	if state.librarian then
		cb(state.librarian, nil)
		return
	end
	request(state, "POST", "/librarian", {}, function(chat, err)
		if err or type(chat) ~= "table" or str(chat.id) == "" then
			cb(nil, err or "Tether did not open its librarian.")
			return
		end
		state.librarian = chat.id
		cb(chat.id, nil)
	end)
end

local function entityTool(state: any, tool: string, args: any, cb: (any, string?) -> ())
	withLibrarian(state, function(id, err)
		if not id then
			cb(nil, err)
			return
		end
		request(state, "POST", "/chats/" .. urlencode(id) .. "/graph", { tool = tool, args = args }, function(res, rerr)
			if rerr then
				cb(nil, rerr)
				return
			end
			local ok, data = pcall(tern.json.decode, str(res.said))
			if ok then
				cb(data, nil)
			else
				cb(nil, "Tether's answer about named things could not be read.")
			end
		end)
	end)
end

local function setGraph(state: any, g: any): boolean
	local concepts = if type(g.concepts) == "table" then g.concepts else {}
	local keys: { string } = {}
	for k in concepts do
		table.insert(keys, k)
	end
	table.sort(keys)
	local function pairsOf(rows: any): ({ any }, string)
		local out: { any } = {}
		local sig: { string } = {}
		for _, l in ipairs(list(rows)) do
			if concepts[l.a] and concepts[l.b] and l.a ~= l.b then
				table.insert(out, { a = l.a, b = l.b, d = str(l.d) })
				table.insert(sig, l.a .. ">" .. l.b)
			end
		end
		return out, table.concat(sig, ",")
	end
	local links, linkSig = pairsOf(g.links)
	local assoc, assocSig = pairsOf(g.associations)
	local stretches: { [string]: number } = {}
	for _, t in ipairs(list(g.tags)) do
		for _, c in ipairs(list(t.c)) do
			stretches[c] = (stretches[c] or 0) + 1
		end
	end
	local shape = table.concat(keys, "|") .. "#" .. linkSig
	if shape ~= state.shape then
		state.at, state.mapW, state.mapH = layoutMap(keys, links, state.unit)
		state.shape = shape
	end
	local sig = shape .. "#" .. assocSig .. "#" .. tostring(#list(g.tags))
	local changed = sig ~= state.sig
	state.sig = sig
	state.concepts, state.keys, state.links, state.assoc, state.stretches = concepts, keys, links, assoc, stretches
	if state.selected and not concepts[state.selected] then
		state.selected = nil
		state.detail = nil
	end
	return changed
end

local function loadDetail(state: any, cx: any)
	local key = state.selected
	if not key then
		state.detail = nil
		return
	end
	state.detail = { key = key, earlier = {}, loading = true, error = nil }
	request(state, "GET", "/concepts/" .. urlencode(key), nil, function(d, err)
		if state.selected ~= key then
			return
		end
		state.detail = { key = key, earlier = if d then list(d.earlier) else {}, loading = false, error = err }
		cx:render()
	end)
end

local function reload(state: any, cx: any, quiet: boolean)
	request(state, "GET", "/graph", nil, function(g, err)
		local wasLoaded, hadError = state.loaded, state.error
		state.loaded = true
		state.error = err
		local changed = false
		if g then
			changed = setGraph(state, g)
			if state.selected and not state.detail then
				loadDetail(state, cx)
			end
		end
		if changed or not quiet or not wasLoaded or hadError ~= err then
			cx:render()
		end
	end)
	request(state, "GET", "/chats", nil, function(d, _err)
		local r = if d and type(d.refresh) == "table" then d.refresh else {}
		local line, running = str(r.line), r.running == true
		if line ~= state.refreshLine or running ~= state.refreshRunning then
			state.refreshLine, state.refreshRunning = line, running
			cx:render()
		end
	end)
end

local function schedule(state: any, cx: any)
	if state.unmounted then
		return
	end
	state.timer = tern.timer(RELOAD_MS, function()
		if state.unmounted then
			return
		end
		if state.base then
			reload(state, cx, true)
		end
		schedule(state, cx)
	end)
end

-- Where Tether listens: it binds only the tailnet address of its own machine.
local function findTether(state: any, cx: any)
	local set = tern.getenv("WMMM_TETHER")
	if set and set ~= "" then
		state.base = (string.gsub(set, "/+$", ""))
		reload(state, cx, false)
		return
	end
	local bin = tern.getenv("WMMM_TAILSCALE")
	if not bin or bin == "" then
		bin = "tailscale"
	end
	local port = tern.getenv("WMMM_PORT")
	if not port or port == "" then
		port = DEFAULT_PORT
	end
	local ok = pcall(tern.process.run, { bin, "ip", "-4" }, nil, function(res)
		if state.unmounted then
			return
		end
		local ip = if res.status == 0 then string.match(res.stdout or "", "(%d+%.%d+%.%d+%.%d+)") else nil
		if ip then
			state.base = "http://" .. ip .. ":" .. port
			reload(state, cx, false)
		else
			state.problem = "This machine has no tailnet address, so its Tether cannot be reached. Start Tailscale, or set WMMM_TETHER to the Tether's address."
			cx:render()
		end
	end)
	if not ok then
		state.problem = "Tailscale was not found on this machine, so its Tether cannot be reached. Set WMMM_TETHER to the Tether's address."
	end
end

-- ------------------------------------------------------------------ reader

local function messagesOf(rows: any): ({ any }, boolean)
	local out = tern.json.array()
	local cut = false
	for i, m in ipairs(list(rows)) do
		if i > MAX_MESSAGES then
			cut = true
			break
		end
		local text = str(m.text)
		if #text > MAX_MESSAGE_CHARS then
			text = string.sub(text, 1, MAX_MESSAGE_CHARS) .. " …"
		end
		table.insert(out, { ordinal = tonumber(m.ordinal) or 0, role = str(m.role), text = text, when = str(m.when) })
	end
	return out, cut
end

local function openReader(state: any, cx: any, title: string, sub: string, focus: number?, method: string, path: string, body: any)
	local reader = { title = title, sub = sub, focus = focus or -1, loading = true, error = nil, messages = tern.json.array(), cut = false }
	state.reader = reader
	cx:render()
	request(state, method, path, body, function(d, err)
		if state.reader ~= reader then
			return
		end
		reader.loading = false
		reader.error = err
		if d then
			reader.messages, reader.cut = messagesOf(d.messages)
			if str(d.title) ~= "" then
				reader.title = d.title
			end
		end
		cx:render()
	end)
end

-- ------------------------------------------------------------------ model

local function nameOf(state: any, key: string): string
	local c = state.concepts[key]
	return if c then (if str(c.s) ~= "" then c.s else str(c.name)) else key
end

local function buildModel(state: any): any
	if state.problem then
		return { status = "no_tether", message = state.problem }
	end
	if not state.loaded then
		return { status = "loading" }
	end

	local nodes = tern.json.array()
	for _, k in ipairs(state.keys) do
		local p = state.at[k]
		table.insert(nodes, { key = k, label = nameOf(state, k), x = p.x, y = p.y })
	end
	local links = tern.json.array()
	for _, l in ipairs(state.links) do
		table.insert(links, { a = l.a, b = l.b })
	end
	local assoc = tern.json.array()
	for _, l in ipairs(state.assoc) do
		table.insert(assoc, { a = l.a, b = l.b })
	end

	local concept: any = nil
	local key = state.selected
	if key and state.concepts[key] then
		local c = state.concepts[key]
		local related = tern.json.array()
		for _, l in ipairs(state.links) do
			if l.a == key or l.b == key then
				local other = if l.a == key then l.b else l.a
				table.insert(related, { key = other, name = nameOf(state, other), d = l.d })
			end
		end
		local dreamt = tern.json.array()
		for _, l in ipairs(state.assoc) do
			if l.a == key or l.b == key then
				local other = if l.a == key then l.b else l.a
				table.insert(dreamt, { key = other, name = nameOf(state, other) })
			end
		end
		local earlier = tern.json.array()
		local detail = state.detail
		if detail and detail.key == key then
			for _, e in ipairs(detail.earlier) do
				table.insert(earlier, { when = str(e.when), agent = str(e.agent), note = str(e.note) })
			end
		end
		concept = {
			key = key,
			name = str(c.name),
			line = str(c.line),
			d = str(c.d),
			stretches = state.stretches[key] or 0,
			related = related,
			dreamt = dreamt,
			earlier = earlier,
			earlierLoading = detail ~= nil and detail.loading == true,
			earlierError = if detail then detail.error else nil,
		}
	end

	local t = state.thoughts
	local thoughts = tern.json.array()
	for _, row in ipairs(t.items) do
		local names = tern.json.array()
		for _, k in ipairs(list(row.concepts)) do
			table.insert(names, nameOf(state, k))
		end
		local hit = if type(row.hit) == "table" then row.hit else {}
		table.insert(thoughts, {
			note = str(row.note),
			concepts = names,
			role = str(row.role),
			before = str(hit.before),
			match = str(hit.match),
			after = str(hit.after),
		})
	end

	local e = state.entities
	local entities = tern.json.array()
	for _, row in ipairs(e.items) do
		table.insert(entities, {
			id = str(row.id),
			name = str(row.name),
			kind = str(row.kind),
			description = str(row.description),
			significance = str(row.significance),
			certainty = str(row.certainty),
			aliases = table.concat(list(row.aliases), ", "),
		})
	end
	local open: any = nil
	if e.open then
		local o = e.open
		local evidence = tern.json.array()
		local relationships = tern.json.array()
		if o.row then
			for _, ev in ipairs(list(o.row.evidence)) do
				table.insert(evidence, {
					quote = str(ev.quote),
					when = string.sub(str(ev.when), 1, 10),
					role = str(ev.role),
					certainty = str(ev.certainty),
					alias = str(ev.alias),
				})
			end
			for _, rel in ipairs(list(o.row.relationships)) do
				local out = rel.from == o.id
				table.insert(relationships, {
					out = out,
					other = if out then str(rel.to) else str(rel.from),
					otherName = str(rel.other_name),
					predicate = str(rel.predicate),
					description = str(rel.description),
					status = str(rel.status),
					certainty = str(rel.certainty),
					from = str(rel.effective_from),
					to = str(rel.effective_to),
				})
			end
		end
		local row = o.row or {}
		open = {
			id = o.id,
			loading = o.loading == true,
			error = o.error,
			name = str(row.name),
			kind = str(row.kind),
			description = str(row.description),
			significance = str(row.significance),
			certainty = str(row.certainty),
			aliases = table.concat(list(row.aliases), ", "),
			evidence = evidence,
			relationships = relationships,
		}
	end

	return {
		status = if state.error and #state.keys == 0 then "error" else "ok",
		message = state.error,
		tab = state.tab,
		dreams = state.dreams,
		refreshLine = state.refreshLine,
		refreshRunning = state.refreshRunning,
		map = { w = state.mapW, h = state.mapH, cardW = CARD_W, cardH = CARD_H, nodes = nodes, links = links, assoc = assoc },
		selected = key or "",
		concept = concept,
		thoughts = {
			label = t.label,
			loading = t.loading,
			error = t.error,
			searched = t.searched,
			partial = t.partial,
			warming = t.warming,
			items = thoughts,
		},
		entities = { q = e.q, loading = e.loading, error = e.error, searched = e.searched, items = entities, open = open },
		reader = state.reader,
	}
end

-- ----------------------------------------------------------------- actions

local function findThoughts(state: any, cx: any, query: string, label: string)
	local t = state.thoughts
	t.label, t.loading, t.error, t.searched, t.items = label, true, nil, true, {}
	t.query = query
	state.tab = "thoughts"
	state.reader = nil
	cx:render()
	request(state, "GET", "/thoughts?" .. query, nil, function(d, err)
		if t.query ~= query then
			return
		end
		t.loading = false
		t.error = err
		t.items = if d then list(d.thoughts) else {}
		t.partial = d ~= nil and d.partial == true
		t.warming = d ~= nil and d.warming == true
		cx:render()
	end)
end

local function findEntities(state: any, cx: any, q: string)
	local e = state.entities
	e.q, e.loading, e.error, e.searched, e.items, e.open = q, true, nil, true, {}, nil
	cx:render()
	entityTool(state, "entity_search", { q = q }, function(rows, err)
		if e.q ~= q then
			return
		end
		e.loading = false
		e.error = err
		e.items = list(rows)
		cx:render()
	end)
end

local function openEntity(state: any, cx: any, id: string)
	local e = state.entities
	local open = { id = id, loading = true, error = nil, row = nil }
	e.open = open
	cx:render()
	entityTool(state, "entity_open", { id = id }, function(row, err)
		if e.open ~= open then
			return
		end
		open.loading = false
		open.error = err
		open.row = if type(row) == "table" then row else nil
		cx:render()
	end)
end

tern.block.define("map", {
	init = function(cx, _args, saved)
		local state = newState(saved)
		findTether(state, cx)
		schedule(state, cx)
		return state
	end,

	save = function(state)
		return { tab = state.tab, dreams = state.dreams, selected = state.selected or "" }
	end,

	unmount = function(state)
		state.unmounted = true
		if state.timer then
			state.timer:cancel()
			state.timer = nil
		end
	end,

	title = function(state): string
		local c = state.selected and state.concepts[state.selected] or nil
		return if c then "wm³ · " .. str(c.name) else "wm³"
	end,

	model = function(state, _cx)
		return buildModel(state)
	end,

	event = function(state, ev, cx)
		local action = ev.ev or ev.act or ""
		local val = if type(ev.value) == "string" then ev.value else ""
		if not state.base then
			return
		end

		if action == "tab" then
			if val == "map" or val == "thoughts" or val == "entities" then
				state.tab = val
				state.reader = nil
				cx:render()
			end
		elseif action == "dreams" then
			state.dreams = not state.dreams
			cx:render()
		elseif action == "reload" then
			reload(state, cx, false)
		elseif action == "concept" then
			state.selected = if val ~= "" and state.concepts[val] then val else nil
			state.tab = "map"
			state.reader = nil
			loadDetail(state, cx)
			cx:render()
		elseif action == "earlier" then
			local detail = state.detail
			local row = detail and detail.earlier[tonumber(val) or 0] or nil
			if row then
				local sub = table.concat({ str(row.when), str(row.agent), str(row.note) }, " · ")
				local path = "/sessions/" .. urlencode(str(row.session)) .. "?from=" .. tostring(row.from or 0) .. "&to=" .. tostring(row.to or 0)
				openReader(state, cx, nameOf(state, detail.key), sub, nil, "GET", path, nil)
			end
		elseif action == "thoughts" then
			findThoughts(state, cx, "q=" .. urlencode(val), "for “" .. val .. "”")
		elseif action == "thoughts_on" then
			if state.concepts[val] then
				findThoughts(state, cx, "concept=" .. urlencode(val), "on " .. nameOf(state, val))
			end
		elseif action == "thought" then
			local row = state.thoughts.items[tonumber(val) or 0]
			local hit = row and type(row.hit) == "table" and row.hit or nil
			if row and hit then
				local n = tonumber(hit.n) or 0
				openReader(state, cx, "Passage", str(row.note), n, "POST", "/passage", { source = str(row.source), n = n })
			end
		elseif action == "entities" then
			findEntities(state, cx, val)
		elseif action == "entity" then
			if val ~= "" then
				openEntity(state, cx, val)
			end
		elseif action == "entity_close" then
			state.entities.open = nil
			cx:render()
		elseif action == "evidence" then
			local open = state.entities.open
			local row = open and open.row and list(open.row.evidence)[tonumber(val) or 0] or nil
			if row then
				local at = tonumber(row.ordinal) or 0
				local path = "/sessions/" .. urlencode(str(row.session)) .. "?from=" .. tostring(math.max(0, at - 3)) .. "&to=" .. tostring(at + 3)
				openReader(state, cx, str(open.row.name), "Where this was said", at, "GET", path, nil)
			end
		elseif action == "reader_close" then
			state.reader = nil
			cx:render()
		end
	end,
})
