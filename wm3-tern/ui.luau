-- Pane half for wm³ (`[ui.main]`): three views over the model the service sends.
--   Map: concepts as cards, links as curves, dream associations as dashed curves on top.
--   Thoughts: search, then the original passage behind a thought.
--   Named things: search, then one entity with its evidence and relationships.

local kit = tern.kit
local view = kit.view()

local model: any = nil

-- Kept here so typing and hovering stay crisp between model updates.
local st = {
	thoughtsDraft = "",
	entitiesDraft = "",
	hover = "",
	-- The passage whose quoted message was last brought into view.
	shown = "",
}

local TABS = {
	{ id = "map", label = "Map" },
	{ id = "thoughts", label = "Thoughts" },
	{ id = "entities", label = "Named things" },
}

local render: (ui: any) -> ()

local function send(ui: any, action: string, value: string)
	ui.send("svc", action, value)
end

-- Splits a label over two card lines, breaking at a space where it can.
local function twoLines(text: string, width: number): (string, string?)
	if #text <= width then
		return text, nil
	end
	local cut = width
	for i = width, math.floor(width * 0.55), -1 do
		if string.sub(text, i, i) == " " then
			cut = i
			break
		end
	end
	local first = string.sub(text, 1, cut)
	local rest = string.gsub(string.sub(text, cut + 1), "^%s+", "")
	if #rest > width then
		rest = string.sub(rest, 1, width - 1) .. "…"
	end
	return (string.gsub(first, "%s+$", "")), rest
end

-- -------------------------------------------------------------------- map

local function curve(x1: number, y1: number, x2: number, y2: number, bend: number): string
	-- A gentle arc: both control points sit off the straight line by `bend` of its length.
	local ox, oy = -(y2 - y1) * bend, (x2 - x1) * bend
	return string.format(
		"M %.1f %.1f C %.1f %.1f %.1f %.1f %.1f %.1f",
		x1,
		y1,
		x1 + (x2 - x1) / 3 + ox,
		y1 + (y2 - y1) / 3 + oy,
		x1 + (x2 - x1) * 2 / 3 + ox,
		y1 + (y2 - y1) * 2 / 3 + oy,
		x2,
		y2
	)
end

-- Inline drawings may only name a few theme colours, so each layer draws in
-- `currentColor` and pane.css gives the layer its colour.
local function buildMap(m: any, selected: string, dreams: boolean): ({ any }, string, string)
	local at: { [string]: any } = {}
	for _, n in ipairs(m.nodes) do
		at[n.key] = n
	end
	local halfW, halfH = m.cardW / 2, m.cardH / 2
	local parts: { string } = {}
	for _, l in ipairs(m.links) do
		local a, b = at[l.a], at[l.b]
		if a and b then
			local on = selected ~= "" and (l.a == selected or l.b == selected)
			table.insert(
				parts,
				string.format(
					'<path d="%s" stroke="%s" stroke-width="%s" fill="none" stroke-linecap="round"/>',
					curve(a.x + halfW, a.y + halfH, b.x + halfW, b.y + halfH, 0.04),
					if on then "var(--accent)" else "currentColor",
					if on then "1.9" else "1.25"
				)
			)
		end
	end
	local frame = '<svg viewBox="0 0 %d %d" fill="none">%s</svg>'
	local svg = string.format(frame, m.w, m.h, table.concat(parts))

	local dreamt: { [string]: boolean } = {}
	parts = {}
	if dreams then
		for _, l in ipairs(m.assoc) do
			local a, b = at[l.a], at[l.b]
			if a and b then
				dreamt[l.a], dreamt[l.b] = true, true
				table.insert(
					parts,
					string.format(
						'<path d="%s" stroke="currentColor" stroke-width="1.6" stroke-dasharray="5 5" fill="none" stroke-linecap="round"/>',
						curve(a.x + halfW, a.y + halfH, b.x + halfW, b.y + halfH, 0.18)
					)
				)
			end
		end
	end
	local dreamSvg = string.format(frame, m.w, m.h, table.concat(parts))

	local items: { any } = {}
	for _, n in ipairs(m.nodes) do
		local hit = "c:" .. n.key
		local isSel = n.key == selected
		local isHover = st.hover == hit
		table.insert(items, {
			"rect",
			n.x,
			n.y,
			m.cardW,
			m.cardH,
			fill = if isSel then "--bg-5" else "--bg-4",
			stroke = if isSel or isHover then "--accent" elseif dreamt[n.key] then "--ansi5" else "--l2",
			width = if isSel or isHover then 1.8 else 1.0,
			radius = 9,
			hit = hit,
		})
		local l1, l2 = twoLines(n.label, 26)
		table.insert(items, {
			"text",
			n.x + 11,
			n.y + (if l2 then 19 else 27),
			l1,
			size = 12,
			weight = if isSel then 600 else 500,
			ink = "--t1",
			hit = hit,
		})
		if l2 then
			table.insert(items, { "text", n.x + 11, n.y + 35, l2, size = 12, weight = 400, ink = "--t2", hit = hit })
		end
	end
	return items, svg, dreamSvg
end

local function section(parent: any, key: string, title: string): any
	local box = kit.el(parent, key, "div", { class = "wm-section" })
	kit.el(box, "h", "div", { class = "wm-section-h", text = title })
	return box
end

local function renderConcept(parent: any, c: any, dreams: boolean)
	local card = kit.el(parent, "concept", "div", { class = "wm-card" })
	local head = kit.el(card, "head", "div", { class = "wm-card-head" })
	kit.el(head, "name", "div", { class = "wm-card-title", text = c.name })
	kit.el(head, "thoughts", "button", {
		class = "wm-btn",
		text = "Thoughts on this",
		on = {
			click = function(u)
				send(u, "thoughts_on", c.key)
			end,
		},
	})
	kit.el(head, "close", "button", {
		class = "wm-btn wm-btn-quiet",
		text = "Close",
		on = {
			click = function(u)
				send(u, "concept", "")
			end,
		},
	})
	if c.line ~= "" then
		kit.el(card, "line", "div", { class = "wm-lead", text = c.line })
	end
	if c.d ~= "" then
		kit.el(card, "d", "div", { class = "wm-text", text = c.d })
	end

	if #c.related > 0 then
		local box = section(card, "related", "Related")
		for i, r in ipairs(c.related) do
			local row = kit.el(box, "r" .. i, "div", {
				class = "wm-row",
				on = {
					click = function(u)
						send(u, "concept", r.key)
					end,
				},
			})
			kit.el(row, "n", "span", { class = "wm-row-title", text = r.name })
			if r.d ~= "" then
				kit.el(row, "d", "span", { class = "wm-row-text", text = r.d })
			end
		end
	end

	if dreams then
		local box = section(card, "dreamt", "Dream associations")
		if #c.dreamt == 0 then
			kit.el(box, "none", "div", { class = "wm-muted", text = "None for this concept yet." })
		else
			kit.el(box, "note", "div", { class = "wm-muted", text = "Suggestions to explore, not facts." })
			for i, r in ipairs(c.dreamt) do
				local row = kit.el(box, "d" .. i, "div", {
					class = "wm-row wm-row-dream",
					on = {
						click = function(u)
							send(u, "concept", r.key)
						end,
					},
				})
				kit.el(row, "n", "span", { class = "wm-row-title", text = r.name })
			end
		end
	end

	local earlier = section(card, "earlier", "Earlier work")
	if c.earlierLoading then
		kit.el(earlier, "loading", "div", { class = "wm-muted", text = "Reading…" })
	elseif c.earlierError then
		kit.el(earlier, "error", "div", { class = "wm-error", text = c.earlierError })
	elseif #c.earlier == 0 then
		kit.el(earlier, "none", "div", { class = "wm-muted", text = "Nothing tagged yet." })
	else
		for i, e in ipairs(c.earlier) do
			local row = kit.el(earlier, "e" .. i, "div", {
				class = "wm-row",
				on = {
					click = function(u)
						send(u, "earlier", tostring(i))
					end,
				},
			})
			kit.el(row, "w", "span", { class = "wm-row-meta", text = e.when .. " · " .. e.agent })
			kit.el(row, "n", "span", { class = "wm-row-text", text = e.note })
		end
	end
end

local function renderMap(body: any)
	local m = model.map
	if #m.nodes == 0 then
		kit.el(body, "empty", "div", { class = "wm-empty", text = "The map is empty. It fills as Tether reads your sessions." })
		return
	end
	local items, svg, dreamSvg = buildMap(m, model.selected, model.dreams)
	local wrap = kit.el(body, "map", "div", { class = "wm-map" })
	local scroll = kit.el(wrap, "scroll", "div", { class = "wm-map-scroll" })
	local stage = kit.el(scroll, "stage", "div", { class = string.format("wm-stage wm-w%d wm-h%d", m.w, m.h) })
	kit.el(stage, "edges", "div", { class = "wm-edges", svg = svg })
	kit.el(stage, "dreams", "div", { class = "wm-edges wm-edges-dream", svg = dreamSvg })
	kit.el(stage, "canvas", "div", {
		class = "wm-canvas",
		canvas = items,
		on = {
			hit = function(u, ev)
				local target = ev.value or ""
				if string.sub(target, 1, 2) == "c:" then
					local key = string.sub(target, 3)
					send(u, "concept", if key == model.selected then "" else key)
				end
			end,
			hover = function(u, ev)
				local hovered = ev.value or ""
				if hovered ~= st.hover then
					st.hover = hovered
					render(u)
				end
			end,
		},
	})
	if model.dreams and #m.assoc == 0 then
		kit.el(wrap, "nodreams", "div", { class = "wm-note", text = "No dream associations yet. They appear after Dreamers have visited." })
	end
	if model.concept then
		renderConcept(wrap, model.concept, model.dreams)
	end
end

-- --------------------------------------------------------------- searching

local function searchRow(parent: any, placeholder: string, value: string, shortcut: string, onInput: (string) -> (), onGo: (any) -> ())
	local row = kit.el(parent, "search", "div", { class = "wm-search" })
	kit.el(row, "q", "input", {
		class = "wm-input",
		type = "text",
		placeholder = placeholder,
		value = value,
		on = {
			input = function(_u, ev)
				onInput(ev.value or "")
			end,
		},
		keys = { enter = shortcut },
	})
	kit.el(row, "go", "button", {
		class = "wm-btn wm-btn-primary",
		text = "Search",
		on = {
			click = function(u)
				onGo(u)
			end,
		},
	})
end

local function renderThoughts(body: any)
	local t = model.thoughts
	searchRow(body, "Search thoughts (3 letters or more)…", st.thoughtsDraft, "thoughts_submit", function(v)
		st.thoughtsDraft = v
	end, function(u)
		send(u, "thoughts", st.thoughtsDraft)
	end)
	if t.loading then
		kit.el(body, "loading", "div", { class = "wm-muted", text = "Searching…" })
		return
	end
	if t.error then
		kit.el(body, "error", "div", { class = "wm-error", text = t.error })
		return
	end
	if not t.searched then
		kit.el(body, "hint", "div", {
			class = "wm-muted",
			text = "Thoughts are the notes wm³ keeps on stretches of your sessions. Search by words, or pick a concept on the map and choose Thoughts on this.",
		})
		return
	end
	kit.el(body, "label", "div", {
		class = "wm-section-h",
		text = string.format("%d %s %s", #t.items, if #t.items == 1 then "thought" else "thoughts", t.label),
	})
	if t.warming then
		kit.el(body, "warming", "div", { class = "wm-note", text = "The index is still warming up. Search again in a moment for more." })
	elseif t.partial then
		kit.el(body, "partial", "div", { class = "wm-note", text = "Some machines did not answer, so this list may be incomplete." })
	end
	local rows = kit.el(body, "rows", "div", { class = "wm-rows" })
	for i, row in ipairs(t.items) do
		local el = kit.el(rows, "t" .. i, "div", {
			class = "wm-row wm-row-tall",
			on = {
				click = function(u)
					send(u, "thought", tostring(i))
				end,
			},
		})
		kit.el(el, "note", "span", { class = "wm-row-title", text = row.note })
		if row.match ~= "" then
			local quote = kit.el(el, "quote", "span", { class = "wm-quote" })
			kit.el(quote, "b", "span", { text = row.before })
			kit.el(quote, "m", "span", { class = "wm-match", text = row.match })
			kit.el(quote, "a", "span", { text = row.after })
		end
		if #row.concepts > 0 then
			kit.el(el, "c", "span", { class = "wm-row-meta", text = table.concat(row.concepts, " · ") })
		end
	end
end

local function badge(parent: any, key: string, text: string)
	if text ~= "" then
		kit.el(parent, key, "span", { class = "wm-badge", text = text })
	end
end

local function renderEntity(body: any, o: any)
	local card = kit.el(body, "entity", "div", { class = "wm-card wm-card-full" })
	local head = kit.el(card, "head", "div", { class = "wm-card-head" })
	kit.el(head, "name", "div", { class = "wm-card-title", text = if o.name ~= "" then o.name else "Named thing" })
	kit.el(head, "back", "button", {
		class = "wm-btn wm-btn-quiet",
		text = "Back to results",
		on = {
			click = function(u)
				send(u, "entity_close", "")
			end,
		},
	})
	if o.loading then
		kit.el(card, "loading", "div", { class = "wm-muted", text = "Opening…" })
		return
	end
	if o.error then
		kit.el(card, "error", "div", { class = "wm-error", text = o.error })
		return
	end
	local badges = kit.el(card, "badges", "div", { class = "wm-badges" })
	badge(badges, "kind", o.kind)
	badge(badges, "sig", o.significance)
	badge(badges, "cert", o.certainty)
	if o.aliases ~= "" then
		kit.el(card, "aliases", "div", { class = "wm-muted", text = "Also called: " .. o.aliases })
	end
	if o.description ~= "" then
		kit.el(card, "d", "div", { class = "wm-text", text = o.description })
	end

	local rel = section(card, "rel", "Relationships")
	if #o.relationships == 0 then
		kit.el(rel, "none", "div", { class = "wm-muted", text = "None recorded yet." })
	end
	for i, r in ipairs(o.relationships) do
		local row = kit.el(rel, "r" .. i, "div", {
			class = "wm-row",
			on = {
				click = function(u)
					send(u, "entity", r.other)
				end,
			},
		})
		local who = if r.otherName ~= "" then r.otherName else r.other
		kit.el(row, "n", "span", {
			class = "wm-row-title",
			text = if r.out then r.predicate .. " → " .. who else who .. " → " .. r.predicate,
		})
		local meta = r.status
		if r.certainty ~= "" then
			meta ..= " · " .. r.certainty
		end
		if r.from ~= "" or r.to ~= "" then
			meta ..= " · " .. r.from .. " to " .. (if r.to ~= "" then r.to else "now")
		end
		kit.el(row, "m", "span", { class = "wm-row-meta", text = meta })
		if r.description ~= "" then
			kit.el(row, "d", "span", { class = "wm-row-text", text = r.description })
		end
	end

	local evidence = section(card, "ev", "Where this comes from")
	if #o.evidence == 0 then
		kit.el(evidence, "none", "div", { class = "wm-muted", text = "No passages recorded." })
	end
	for i, e in ipairs(o.evidence) do
		local row = kit.el(evidence, "e" .. i, "div", {
			class = "wm-row",
			on = {
				click = function(u)
					send(u, "evidence", tostring(i))
				end,
			},
		})
		kit.el(row, "q", "span", { class = "wm-quote", text = "“" .. e.quote .. "”" })
		local meta = e.when .. " · said by " .. e.role .. " · " .. e.certainty
		if e.alias ~= "" then
			meta ..= " · alias " .. e.alias
		end
		kit.el(row, "m", "span", { class = "wm-row-meta", text = meta })
	end
end

local function renderEntities(body: any)
	local e = model.entities
	if e.open then
		renderEntity(body, e.open)
		return
	end
	searchRow(body, "Search people, organisations, devices, agreements…", st.entitiesDraft, "entities_submit", function(v)
		st.entitiesDraft = v
	end, function(u)
		send(u, "entities", st.entitiesDraft)
	end)
	if e.loading then
		kit.el(body, "loading", "div", { class = "wm-muted", text = "Searching…" })
		return
	end
	if e.error then
		kit.el(body, "error", "div", { class = "wm-error", text = e.error })
		return
	end
	if not e.searched then
		kit.el(body, "hint", "div", {
			class = "wm-muted",
			text = "Named things are kept apart from the map of ideas. Search by a name or an alias. wm³ only collects them from sessions written after it was switched on, so an empty result proves nothing.",
		})
		return
	end
	if #e.items == 0 then
		kit.el(body, "none", "div", { class = "wm-muted", text = "No named thing matches “" .. e.q .. "”." })
		return
	end
	kit.el(body, "label", "div", { class = "wm-section-h", text = string.format("%d matching “%s”", #e.items, e.q) })
	kit.el(body, "caution", "div", { class = "wm-note", text = "A matching name is not proof it is the same one. Open it and check where it comes from." })
	local rows = kit.el(body, "rows", "div", { class = "wm-rows" })
	for i, row in ipairs(e.items) do
		local el = kit.el(rows, "e" .. i, "div", {
			class = "wm-row wm-row-tall",
			on = {
				click = function(u)
					send(u, "entity", row.id)
				end,
			},
		})
		kit.el(el, "n", "span", { class = "wm-row-title", text = row.name })
		local meta = row.kind
		if row.significance ~= "" then
			meta ..= " · " .. row.significance
		end
		if row.aliases ~= "" then
			meta ..= " · also " .. row.aliases
		end
		kit.el(el, "m", "span", { class = "wm-row-meta", text = meta })
		if row.description ~= "" then
			kit.el(el, "d", "span", { class = "wm-row-text", text = row.description })
		end
	end
end

-- Returns the key of the quoted message the first time a passage is drawn, so the
-- caller can bring it into view once and then leave the reader's scrolling alone.
local function renderReader(body: any, r: any): string?
	local head = kit.el(body, "rhead", "div", { class = "wm-card-head" })
	kit.el(head, "title", "div", { class = "wm-card-title", text = r.title })
	kit.el(head, "back", "button", {
		class = "wm-btn wm-btn-quiet",
		text = "Back",
		on = {
			click = function(u)
				send(u, "reader_close", "")
			end,
		},
	})
	if r.sub ~= "" then
		kit.el(body, "rsub", "div", { class = "wm-muted", text = r.sub })
	end
	if r.loading then
		kit.el(body, "loading", "div", { class = "wm-muted", text = "Reading the original…" })
		return
	end
	if r.error then
		kit.el(body, "error", "div", { class = "wm-error", text = r.error })
		return
	end
	if #r.messages == 0 then
		kit.el(body, "none", "div", { class = "wm-muted", text = "Tether has no text for this stretch." })
		return
	end
	local list = kit.el(body, "messages", "div", { class = "wm-messages" })
	local focusKey: string? = nil
	for i, m in ipairs(r.messages) do
		local cls = "wm-message"
		if m.role == "user" then
			cls ..= " wm-message-user"
		end
		if m.ordinal == r.focus then
			cls ..= " wm-message-focus"
			focusKey = "shell/body/messages/m" .. i
		end
		local el = kit.el(list, "m" .. i, "div", { class = cls })
		kit.el(el, "who", "div", { class = "wm-row-meta", text = (if m.role == "user" then "You" else "Agent") .. " · " .. string.sub(m.when, 1, 10) })
		kit.el(el, "text", "div", { class = "wm-message-text", text = m.text })
	end
	if r.cut then
		kit.el(body, "cut", "div", { class = "wm-note", text = "This stretch is longer; only its first messages are shown here." })
	end
	local mark = r.title .. "|" .. r.sub .. "|" .. tostring(r.focus)
	if focusKey and st.shown ~= mark then
		st.shown = mark
		return focusKey
	end
	return nil
end

-- ------------------------------------------------------------------ shell

render = function(ui: any)
	local reveal: string? = nil
	if not (model and model.reader) then
		st.shown = ""
	end
	view.render(ui, "", nil, function(root)
		local shell = kit.el(root, "shell", "div", { class = "wm-shell" })
		if not model or model.status == "loading" then
			kit.el(shell, "empty", "div", { class = "wm-empty", text = "Reaching Tether…" })
			return
		end
		if model.status == "no_tether" or model.status == "error" then
			kit.el(shell, "empty", "div", { class = "wm-empty wm-error", text = model.message or "Tether cannot be reached." })
			if model.status == "error" then
				kit.el(shell, "retry", "button", {
					class = "wm-btn",
					text = "Try again",
					on = {
						click = function(u)
							send(u, "reload", "")
						end,
					},
				})
			end
			return
		end

		local head = kit.el(shell, "head", "div", { class = "wm-head" })
		local seg = kit.el(head, "seg", "div", { class = "wm-seg" })
		for _, t in ipairs(TABS) do
			kit.el(seg, t.id, "button", {
				class = if model.tab == t.id then "wm-seg-btn wm-on" else "wm-seg-btn",
				text = t.label,
				on = {
					click = function(u)
						send(u, "tab", t.id)
					end,
				},
			})
		end
		kit.el(head, "status", "div", {
			class = if model.refreshRunning then "wm-status wm-status-live" else "wm-status",
			text = model.refreshLine,
		})
		if model.tab == "map" then
			kit.el(head, "dreams", "button", {
				class = if model.dreams then "wm-btn wm-btn-dream wm-on" else "wm-btn wm-btn-dream",
				text = "Dreams",
				on = {
					click = function(u)
						send(u, "dreams", "")
					end,
				},
			})
		end
		kit.el(head, "reload", "button", {
			class = "wm-btn wm-btn-quiet",
			text = "Reload",
			on = {
				click = function(u)
					send(u, "reload", "")
				end,
			},
		})
		if model.message then
			kit.el(shell, "stale", "div", { class = "wm-note", text = "Showing the last map read. " .. model.message })
		end

		local body = kit.el(shell, "body", "div", { class = "wm-body wm-body-" .. (if model.reader then "reader" else model.tab) })
		if model.reader then
			reveal = renderReader(body, model.reader)
		elseif model.tab == "thoughts" then
			renderThoughts(body)
		elseif model.tab == "entities" then
			renderEntities(body)
		else
			renderMap(body)
		end
	end)
	if reveal then
		ui.scroll_into_view(reveal, "nearest")
	end
end

return {
	mount = function(ui: any, initialModel: any)
		model = initialModel
		render(ui)
	end,

	update = function(ui: any, nextModel: any)
		model = nextModel
		render(ui)
	end,

	event = function(ui: any, ev: any)
		if ev.ev == "shortcut" and ev.value == "thoughts_submit" then
			send(ui, "thoughts", st.thoughtsDraft)
			return
		elseif ev.ev == "shortcut" and ev.value == "entities_submit" then
			send(ui, "entities", st.entitiesDraft)
			return
		end
		if view.event(ui, ev) then
			render(ui)
		end
	end,
}

