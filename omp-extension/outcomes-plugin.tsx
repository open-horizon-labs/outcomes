/** @jsxImportSource @oh-my-pi/pi-tui */
/**
 * Tern-native `omp` Outcome Plugin (`@oh-my-pi/pi-tui` JSX + TSP nodes).
 *
 * Grounded in Goldratt's / Muness's Strategy & Tactics (S&T) Trees:
 * - `/outcomes` (and `Alt+O`) opens a native `pi-tui` JSX overlay (`ctx.ui.custom` with `{ overlay: true }`)
 *   supporting N-level zoomable S&T tree traversal:
 *   * Root overview (focusId == null) -> zoom into any Step X (`→`/`l`)
 *   * Zoomed view: progressive Ancestor Spine (depth 0..d-1, no parent siblings), full S&T Step card
 *     (Strategy, Tactic, Necessity, Tactic Justification, Sufficiency), and direct children (`+ Nest S&T step`
 *     available even at leaves).
 *   * Every level supports: Bind here (`b`), Open existing session (`o`), Start new session (`N`),
 *     Edit S&T (`e`), Nest S&T step (`s`), Steer (`t`), Pause (`p`), Promote (`P`), Archive (`x`).
 * - Pinned widget (`ctx.ui.setWidget("outcomes", ..., { placement: "aboveEditor" })`) shows bound step + depth.
 * - `context` hook injects the bound Outcome Context Pack without polluting the transcript.
 * - `session_start` & `agent_end` record real `omp` session ID + `$TERN_PANE` in `sessions.json` and
 *   emit fast (<50ms) deterministic boundary checkpoints back to the Outcome Store.
 * - The Outcomes pane in Tern can hand this tab's agent to another step while it runs (`attach`): the
 *   session follows what `sessions.json` says for its `$TERN_PANE`, with nothing typed into it.
 */
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { spawn, spawnSync } from "node:child_process";
import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { computed, signal } from "@oh-my-pi/pi-tui";
import { invokedStage, stageNote, stageOfSkillPath, type Stage } from "./stage-notes";
import { runLaunch, type LaunchResult } from "./launch";
import { cliTimeout, HOOK_BUDGET_MS, TAKE_WAIT_MS, TakeUp } from "./take-up";
import { observeHelperActivity } from "./helper-activity";
import { BoardInbox, boardRequest, boardVisible, type BoardMessage } from "./board";
import { renderOutcomeCall, renderOutcomeResult, type OutcomeToolDetails } from "./tool-render";
import { parseStepMarker, refusalText, takenText, waitingText, type Taken } from "./step-marker";


interface SessionState {
	hasExisting?: boolean;
	hasLivePane?: boolean;
	livePaneId?: string | null;
	working?: boolean;
	savedSessionId?: string | null;
	savedCwd?: string | null;
	tetherChatId?: string | null;
	peer?: string | null;
	summary?: string;
}

interface OutcomeCoherence {
	directChildren?: number;
	descendantCount?: number;
	activeChildren: number;
	needsJudgment: boolean;
	decisionPrompt?: string;
	pendingDecisions?: Array<{ id: string; title: string; question?: string }>;
	blocked: boolean;
	blockedSteps?: Array<{ id: string; title: string; reason?: string }>;
	stGaps: string[];
	driftFlags: string[];
	sufficiencySummary?: string;
	checkpointCount: number;
	latestCheckpoint?: {
		recordedAt: string;
		hostId: string;
		lastDecision?: string;
		openBlocker?: string;
		nextStep?: string;
	} | null;
}

interface OutcomeNode {
	id: string;
	title: string;
	parentId: string | null;
	depth: number;
	strategy: string;
	tactic: string;
	disposition: string;
	status: string;
	ohStage: string;
	necessity: string;
	parallelAssumption: string;
	sufficiency?: string;
	sufficiencyGroup: string;
	invalidationSignal: string;
	repos: Array<{ name: string; role: string; localPath?: string }>;
	capabilityTags: string[];
	peer?: string;
	session?: SessionState;
	coherence?: OutcomeCoherence;
}

interface OutcomeSnapshot {
	revision: number;
	activeRootCount: number;
	tetherOnline?: boolean;
	nodes: OutcomeNode[];
}

interface OverlayAction {
	kind:
		| "bind"
		| "open_existing"
		| "start_new"
		| "add_root"
		| "nest"
		| "edit_st"
		| "steer"
		| "pause"
		| "archive"
		| "promote";
	node?: OutcomeNode;
	revision: number;
	focusId?: string | null;
}

function gitProbe(cwd: string, args: string[]): string {
	try {
		const res = spawnSync("git", ["-C", cwd, ...args], {
			encoding: "utf8",
			timeout: 800,
			stdio: ["ignore", "pipe", "ignore"],
		});
		return res.status === 0 ? (res.stdout || "").trim() : "";
	} catch {
		return "";
	}
}

function detectOhStage(cwd: string): string {
	try {
		const ohDir = path.join(cwd, ".oh");
		if (!fs.existsSync(ohDir)) return "";
		const files = fs
			.readdirSync(ohDir)
			.filter(f => f.endsWith(".md"))
			.map(f => ({ f, mtime: fs.statSync(path.join(ohDir, f)).mtimeMs }))
			.sort((a, b) => b.mtime - a.mtime);
		if (!files.length) return "";
		const text = fs.readFileSync(path.join(ohDir, files[0].f), "utf8");
		const order = [
			["## Ship", "ship"],
			["## Execute", "execute"],
			["## Solution Space", "solution-space"],
			["## Problem Weave", "problem-weave"],
			["## Problem Space", "problem-space"],
			["## Problem Statement", "problem-statement"],
			["## Aim", "aim"],
		] as const;
		for (const [heading, stage] of order) {
			if (text.includes(heading)) return stage;
		}
	} catch {
		// Fail open
	}
	return "";
}

function statusCue(node: OutcomeNode): { label: string; style: string } {
	const coh = node.coherence;
	if (node.status === "blocked") return { label: "BLOCKED", style: "error" };
	if (node.status === "needs_judgment") return { label: "DECISION NEEDED", style: "warning" };
	if (coh?.blockedSteps && coh.blockedSteps.length > 0) {
		return { label: `${coh.blockedSteps.length} BLOCKED BELOW`, style: "error" };
	}
	if (coh?.pendingDecisions && coh.pendingDecisions.length > 0) {
		return { label: `${coh.pendingDecisions.length} DECISION BELOW`, style: "warning" };
	}
	if (node.status === "active") return { label: "ACTIVE", style: "success" };
	return { label: node.status.toUpperCase(), style: "dim" };
}

function ancestorChain(byId: Map<string, OutcomeNode>, id: string): OutcomeNode[] {
	const chain: OutcomeNode[] = [];
	let cur = byId.get(id);
	const seen = new Set<string>([id]);
	while (cur?.parentId) {
		if (seen.has(cur.parentId)) break;
		seen.add(cur.parentId);
		const parent = byId.get(cur.parentId);
		if (!parent) break;
		chain.unshift(parent);
		cur = parent;
	}
	return chain;
}

export default function outcomesPlugin(pi: ExtensionAPI) {
	// The tree this session works on: its step's when bound, else its repository's.
	// "" while the repository has none; `storeError` then says how to start one.
	let storeDir = "";
	let storeCwd = "";
	let storeError = "";
	const watchOptions = { interval: 500, persistent: false };
	const cliPath = process.env.OUTCOMES_CLI || path.resolve(__dirname, "..", "cli", "outcomes.py");
	const hostId = process.env.OUTCOMES_HOST_ID || os.hostname();
	const sessionsPath = process.env.OUTCOMES_SESSIONS || path.join(os.homedir(), ".outcomes", "sessions.json");
	// A child inherits the parent's cwd, pane and environment, not its assignment.
	const helperAssignment = observeHelperActivity(pi, sessionsPath, runPython, packMessage);
	const z = pi.zod;
	const boardMessage = z.object({
		id: z.string(), fromStep: z.string(), toStep: z.string().nullable(), toWorker: z.string().optional(),
		text: z.string(), sender: z.string(), replyTo: z.string().nullable(),
		createdAt: z.string(), expiresAt: z.string().nullable(),
	});
	const boardList = z.object({ messages: z.array(boardMessage) });
	const boardPost = z.object({ message: boardMessage });
	function boardArgs(step: string, worker?: string) {
		const args = ["--json", "board", step];
		if (worker) args.push(`--worker=${worker}`);
		return args;
	}
	const board = new BoardInbox((step, store, worker) => {
		// Passive notices must not turn unrelated prompts and tool calls into Git requests.
		const res = runCli([...boardArgs(step, worker), "--cached"], store);
		if (!res.ok) return;
		// A partial or incompatible CLI response must not block the worker's tool call.
		try {
			return boardList.safeParse(JSON.parse(res.stdout)).data?.messages;
		} catch (error) {
			if (!(error instanceof SyntaxError)) throw error;
		}
	});
	const ternPane = (process.env.TERN_PANE || "").trim();
	let activeOutcomeId = (process.env.OUTCOMES_ACTIVE_ID || "").trim();
	let packPath = (process.env.OUTCOMES_PACK_PATH || "").trim();
	// The step whose context pack this session has been given.
	let packSentFor = "";
	// The step another computer started this chat for, while it is being taken up here.
	const taking = new TakeUp<LaunchResult>();
	// When the hook that is taking a step up has to have answered; CLI calls made for it end by then.
	let hookDeadline = Infinity;
	let sessionsStamp = -1;

	function runCli(args: string[], store = storeDir, timeout?: number): { ok: boolean; stdout: string; stderr: string } {
		if (!store) return { ok: false, stdout: "", stderr: storeError };
		return runPython(["--store", store, ...args], timeout);
	}

	function useStore(dir: string) {
		if (dir === storeDir) return;
		if (storeDir) fs.unwatchFile(path.join(storeDir, ".revision"), onStoreChange);
		storeDir = dir;
		if (dir) fs.watchFile(path.join(dir, ".revision"), watchOptions, onStoreChange);
	}

	function followCwd(cwd: string) {
		if (storeDir && (activeOutcomeId || cwd === storeCwd)) return;
		const res = runPython(["project", "where", cwd]);
		storeCwd = cwd;
		storeError = res.ok ? "" : res.stderr.replace(/^error:\s*/, "") || "Could not find this folder's outcomes.";
		useStore(res.ok ? res.stdout : "");
	}

	function runPython(args: string[], timeout?: number): { ok: boolean; stdout: string; stderr: string } {
		const res = spawnSync("python3", [cliPath, ...args], {
			encoding: "utf8",
			timeout: cliTimeout(hookDeadline, Date.now(), timeout),
			stdio: ["ignore", "pipe", "pipe"],
		});
		return {
			ok: res.status === 0,
			stdout: (res.stdout || "").trim(),
			stderr: (res.stderr || "").trim(),
		};
	}

	function loadSnapshot(includeArchived = false, fast = false, store = storeDir): OutcomeSnapshot | null {
		const args = ["--json", "list"];
		if (includeArchived) args.push("--all");
		if (fast) args.push("--fast");
		const res = runCli(args, store);
		if (!res.ok || !res.stdout) return null;
		try {
			return JSON.parse(res.stdout) as OutcomeSnapshot;
		} catch {
			return null;
		}
	}

	function bindStep(outcomeId: string) {
		taking.drop(); // a step chosen now wins over one still being fetched
		activeOutcomeId = outcomeId;
		packPath = path.join(storeDir, "packs", outcomeId, "general.md");
	}

	/**
	 * Take the step `sessions.json` names for this Tern pane, when the file changed since the last
	 * look: that is where the Outcomes pane's "Use this agent" lands. The next model call then
	 * carries that step's Context Pack and the next checkpoint goes to it.
	 */
	function followAttachedStep() {
		const conversation = conversationId();
		if (!ternPane && !conversation) return;
		let stamp: number;
		try {
			stamp = fs.statSync(sessionsPath).mtimeMs;
		} catch {
			return;
		}
		if (stamp === sessionsStamp) return;
		sessionsStamp = stamp;
		const res = runPython(["--json", "match-pane", ternPane, "--session-id", conversation]);
		if (!res.ok || !res.stdout) return;
		const owner = JSON.parse(res.stdout) as { outcomeId: string | null; store: string };
		if (!owner.outcomeId) return;
		// A step can be in another tree than this folder's, even with the same id.
		if (owner.store && owner.store !== storeDir) {
			useStore(owner.store);
			packSentFor = "";
		} else if (owner.outcomeId === activeOutcomeId) return;
		bindStep(owner.outcomeId);
	}

	// A helper works for the conversation in its tab, so it has none of its own to go by.
	function conversationId(ctx = lastCtx): string {
		if (!ctx || ctx.agent?.kind === "sub") return "";
		return String(ctx.sessionManager?.getSessionId?.() || "");
	}

	function boardWorker(ctx: ExtensionContext, run?: string): string | undefined {
		if (run) return `run:${run}`;
		const session = conversationId(ctx);
		return session ? `session:${session}` : undefined;
	}

	// The step stays with the conversation, not with the tab or the process it ran in.
	function leaveStep() {
		activeOutcomeId = "";
		packPath = "";
		storeCwd = "";
		useStore("");
	}

	function enterConversation(ctx: ExtensionContext): string {
		lastCtx = ctx;
		// Nothing is recorded on a tab while an earlier conversation still holds it. A helper
		// can report a UI, but the tab stays its parent's.
		const conversation = conversationId();
		if (ctx.hasUI && ternPane && conversation) runPython(["session-release", ternPane, "--session-id", conversation]);
		sessionsStamp = -1;
		const oid = resolveOutcomeForCwd(ctx.cwd);
		if (oid) recordLiveSession(oid, ctx);
		return oid;
	}

	function sessionRecordArgs(outcomeId: string, ctx: ExtensionContext): string[] {
		const sid = String(ctx.sessionManager?.getSessionId?.() || "");
		const args = ["session-record", outcomeId, "--cwd", ctx.cwd];
		if (sid) args.push("--session-id", sid);
		if (ternPane) args.push("--pane-id", ternPane);
		return args;
	}

	// Only a session the user can see owns its Tern tab. A helper, or an `omp -p` run from a
	// session's shell, inherits TERN_PANE: recording it would take the tab's binding away.
	function recordLiveSession(outcomeId: string, ctx: ExtensionContext) {
		if (!outcomeId || !ctx.hasUI) return;
		try {
			const child = spawn("python3", [cliPath, "--store", storeDir, ...sessionRecordArgs(outcomeId, ctx)], {
				stdio: "ignore",
				detached: true,
			});
			child.unref();
		} catch {
			// Never block session lifecycle
		}
	}

	/**
	 * The user binds this session to a step from inside it. Recorded before returning, so the next
	 * look at `sessions.json` (`followAttachedStep`) finds this step, not the one the pane served.
	 */
	function bindSession(outcomeId: string, ctx: ExtensionContext) {
		bindStep(outcomeId);
		if (ctx.hasUI) runCli(sessionRecordArgs(outcomeId, ctx));
	}

	function resolveOutcomeForCwd(cwd: string): string {
		followAttachedStep();
		followCwd(cwd);
		if (activeOutcomeId) return activeOutcomeId;
		const res = runCli(["match-cwd", cwd]);
		if (res.ok && res.stdout) {
			activeOutcomeId = res.stdout;
			packPath = path.join(storeDir, "packs", activeOutcomeId, "general.md");
		}
		return activeOutcomeId;
	}

	function updateWidget(ctx: ExtensionContext, moved = false) {
		if (!ctx.hasUI) return;
		const oid = resolveOutcomeForCwd(ctx.cwd);
		if (!oid) {
			ctx.ui.setWidget("outcomes", undefined);
			ctx.ui.setStatus?.("outcomes", "outcome:unbound");
			return;
		}
		const snap = loadSnapshot(false, true);
		const node = snap?.nodes.find(n => n.id === oid);
		ctx.ui.setStatus?.("outcomes", `outcome:${oid}`);
		if (moved) {
			const hint = acknowledging || requestWaiting(oid) ? "" : " Send a message or use /next to run the next stage.";
			ctx.ui.notify(`Now on “${node?.title || oid}”.${hint}`, "info");
		}
		if (!node) {
			ctx.ui.setWidget("outcomes", [`Outcome: ${oid}`], { placement: "aboveEditor" });
			return;
		}
		const cue = statusCue(node);
		const blocker = node.coherence?.latestCheckpoint?.openBlocker;
		const gaps = node.coherence?.stGaps?.length ?? 0;
		ctx.ui.setWidget(
			"outcomes",
			() => (
				<row>
					<text
						spans={[
							{ t: `L${node.depth} [${cue.label}] `, s: cue.style },
							{ t: node.title, s: "bold" },
							{ t: ` · ${node.disposition} · ${node.ohStage || "aim"}`, s: "dim" },
							...(gaps > 0 ? [{ t: ` · ${gaps} S&T gap(s)`, s: "warning" }] : []),
							...(blocker ? [{ t: ` · BLOCKER: ${blocker}`, s: "error" }] : []),
						]}
					/>
				</row>
			),
			{ placement: "aboveEditor" },
		);
	}

	function emitCheckpoint(cwd: string, sessionId: string, decision: string) {
		if (!activeOutcomeId) return;
		const branch = gitProbe(cwd, ["rev-parse", "--abbrev-ref", "HEAD"]);
		const head = gitProbe(cwd, ["rev-parse", "--short", "HEAD"]);
		const dirty = Boolean(gitProbe(cwd, ["status", "--porcelain"]));
		const ohStage = detectOhStage(cwd);
		const args = [
			cliPath,
			"--store",
			storeDir,
			"checkpoint",
			activeOutcomeId,
			"--session-id",
			sessionId,
			"--host-id",
			hostId,
			"--cwd",
			cwd,
			"--branch",
			branch,
			"--head",
			head,
			"--oh-stage",
			ohStage,
			"--decision",
			decision.slice(0, 240),
			"--surface",
			"pc-omp-plugin",
			// This checkpoint knows nothing of blockers: it must not close one the agent raised.
			"--keep-blocker",
		];
		if (ternPane) args.push("--pane-id", ternPane);
		if (dirty) args.push("--dirty");
		try {
			const child = spawn("python3", args, { stdio: "ignore", detached: true });
			child.unref();
		} catch {
			// Never block agent_end
		}
	}

	// What the tree asks of this session's agent (Next, Autopilot). Every decision is
	// the CLI's (`outcomes due`); this only asks it what is due and sends the text it gets back
	// to the agent as a user message, in the same conversation.
	let lastCtx: ExtensionContext | null = null;
	let continuing = false;
	let acknowledging: { oid: string; sid: string; id: string } | null = null;

	function finishAcknowledgement(ctx: ExtensionContext, success: boolean) {
		if (!acknowledging) return;
		const { oid, sid, id } = acknowledging;
		acknowledging = null;
		const args = ["assignment-reply", oid, id, "--session-id", sid];
		if (!success) args.push("--failed");
		const res = runCli(args);
		if (!res.ok) ctx.ui.notify(res.stderr || "Could not record the assignment reply.", "warning");
	}

	function requestWaiting(outcomeId: string): boolean {
		try {
			const node = JSON.parse(fs.readFileSync(path.join(storeDir, "nodes", `${outcomeId}.json`), "utf8"));
			const { assignment, request } = node;
			// A cold Tether session starts while its caller holds the tree lock.
			// Don't call `due` for a request addressed to a different pane.
			return Boolean((assignment?.paneId === ternPane && !assignment.takenAt) ||
				(request && !request.takenAt && (!request.targetPane || request.targetPane === ternPane)));
		} catch {
			return false;
		}
	}

	/** `turnEnd`: a turn just ended, so autopilot may ask for the next stage as well. */
	function deliverDue(ctx: ExtensionContext, turnEnd: boolean) {
		if (!ctx.hasUI || acknowledging) return; // helpers and unfinished acknowledgement turns cannot take work
		const oid = resolveOutcomeForCwd(ctx.cwd);
		// A store change that is no request of ours costs a file read, not a process.
		if (!oid || (!turnEnd && !requestWaiting(oid))) return;
		const sid = String(ctx.sessionManager?.getSessionId?.() || process.pid);
		const args = ["--json", "due", oid, "--session-id", sid, "--accept-assignment"];
		if (ternPane) args.push("--pane-id", ternPane);
		if (turnEnd) args.push("--turn-end");
		const res = runCli(args);
		if (!res.ok || !res.stdout) return;
		let due: { due: boolean; text: string; kind: string; requestId: string };
		try {
			due = JSON.parse(res.stdout);
		} catch {
			return;
		}
		if (!due.due || !due.text) return;
		let idle = true;
		try {
			idle = ctx.isIdle();
		} catch {
			// A context from a session that has since gone: send as usual.
		}
		if (due.kind === "ack") {
			acknowledging = { oid, sid, id: due.requestId };
			packSentFor = ""; // an explicit assignment gets the current goal, even on resume
		}
		try {
			if (idle) pi.sendUserMessage(due.text);
			else pi.sendUserMessage(due.text, { deliverAs: "followUp" });
		} catch (err) {
			finishAcknowledgement(ctx, false);
			ctx.ui.notify(`Could not send the Outcomes request: ${err}`, "error");
		}
		updateWidget(ctx);
	}

	// Attach writes only the pane registry; Next writes only the tree. Either can
	// arrive first. Show a changed binding even when there's no request to send.
	function onStoreChange() {
		const ctx = lastCtx;
		if (!ctx?.hasUI) return;
		try {
			if (continuing || !ctx.isIdle()) return; // only a terminal agent_end releases the turn
			const before = activeOutcomeId;
			const previousStore = storeDir;
			followAttachedStep();
			if (before !== activeOutcomeId || previousStore !== storeDir) updateWidget(ctx, true);
			if (activeOutcomeId) deliverDue(ctx, false);
		} catch {
			// Never take the session down for a request
		}
	}
	pi.on("session_shutdown", (_event, ctx) => {
		if (ctx.agent.kind === "sub") return;
		finishAcknowledgement(ctx, false);
		lastCtx = null;
		continuing = false;
		useStore("");
		if (ternPane) fs.unwatchFile(sessionsPath, onStoreChange);
	});

	async function launchInTern(ctx: ExtensionContext, node: OutcomeNode, mode: "open" | "new" | "auto"): Promise<void> {
		if (!storeDir) {
			ctx.ui.notify(storeError, "error");
			return;
		}
		const running = runLaunch(node.id, "python3", [cliPath, "--store", storeDir, "--json", "launch", node.id, "--mode", mode, "--tern"]);
		if (!running) {
			ctx.ui.notify(`Already getting this computer ready for '${node.title}'`, "info");
			return;
		}
		ctx.ui.setStatus?.("outcomes-launch", "Getting this computer ready…");
		const res = await running;
		ctx.ui.setStatus?.("outcomes-launch", undefined);
		if (res.ok) {
			try {
				const parsed = JSON.parse(res.stdout) as { sessionMode?: string; cwd?: string; warnings?: string[] };
				if (parsed.sessionMode !== "focus_pane" && parsed.warnings?.length) {
					ctx.ui.notify(parsed.warnings.join("\n"), "warning");
				}
				const verb =
					parsed.sessionMode === "focus_pane"
						? "Focused live session"
						: parsed.sessionMode === "resume_session"
							? "Resumed saved session"
							: "Started new session";
				ctx.ui.notify(`${verb} for '${node.title}' (${parsed.cwd || ""})`, "info");
				return;
			} catch {
				ctx.ui.notify(`Opened session for '${node.title}' in Tern`, "info");
				return;
			}
		}
		ctx.ui.notify(res.stderr || `Could not launch session for ${node.title}`, "error");
	}

	async function openOutcomesOverlay(ctx: ExtensionContext): Promise<void> {
		resolveOutcomeForCwd(ctx.cwd);
		if (!storeDir) {
			ctx.ui.notify(storeError, "warning");
			return;
		}
		if (!ctx.hasUI) {
			const snap = loadSnapshot(false);
			ctx.ui.notify(snap ? `Outcomes: ${snap.nodes.length}` : "Outcome store unavailable", "info");
			return;
		}

		let keepOpen = true;
		let persistedFocusId: string | null = activeOutcomeId || null;

		while (keepOpen) {
			keepOpen = false;
			const snap = loadSnapshot(false);
			if (!snap) {
				ctx.ui.notify(`Could not read Outcome Store at ${storeDir}`, "error");
				return;
			}

			const byId = new Map<string, OutcomeNode>();
			const byParent = new Map<string | null, OutcomeNode[]>();
			for (const n of snap.nodes) {
				byId.set(n.id, n);
				const pid = n.parentId ?? null;
				const list = byParent.get(pid) ?? [];
				list.push(n);
				byParent.set(pid, list);
			}

			const initialFocus = persistedFocusId && byId.has(persistedFocusId) ? persistedFocusId : null;

			const action = await ctx.ui.custom<OverlayAction | undefined>(
				(_ui, _theme, keybindings, done) => {
					const focusId = signal<string | null>(initialFocus);
					const visibleList = computed<OutcomeNode[]>(() => {
						const fid = focusId();
						return byParent.get(fid) ?? [];
					});
					const selectedId = signal<string>(visibleList()[0]?.id ?? "");

					const focusedNode = computed<OutcomeNode | undefined>(() => {
						const fid = focusId();
						return fid ? byId.get(fid) : undefined;
					});

					const activeNode = computed<OutcomeNode | undefined>(() => {
						const f = focusedNode();
						if (f) return f;
						const list = visibleList();
						return list.find(n => n.id === selectedId()) ?? list[0];
					});

					const zoomInto = (id: string) => {
						if (!byId.has(id)) return;
						focusId.set(id);
						const kids = byParent.get(id) ?? [];
						selectedId.set(kids[0]?.id ?? "");
					};

					const zoomUp = () => {
						const fid = focusId();
						if (!fid) return;
						const cur = byId.get(fid);
						const parentId = cur?.parentId ?? null;
						focusId.set(parentId && byId.has(parentId) ? parentId : null);
						selectedId.set(fid);
					};

					const handleKey = (key: string): boolean => {
						if (keybindings.matches(key, "app.interrupt") || key === "escape" || key === "q") {
							done(undefined);
							return true;
						}
						if (key === "left" || key === "h" || key === "backspace") {
							zoomUp();
							return true;
						}
						if (key === "0") {
							const prev = focusId();
							focusId.set(null);
							if (prev) {
								const chain = ancestorChain(byId, prev);
								selectedId.set(chain[0]?.id ?? prev);
							}
							return true;
						}
						if (key === "right" || key === "l") {
							const picked = visibleList().find(n => n.id === selectedId());
							if (picked) {
								zoomInto(picked.id);
								return true;
							}
							return false;
						}
						if (key === "a") {
							done({ kind: "add_root", revision: snap.revision, focusId: focusId() });
							return true;
						}
						const cur = activeNode();
						if (!cur) return false;
						if (key === "b") {
							done({ kind: "bind", node: cur, revision: snap.revision, focusId: focusId() });
							return true;
						}
						if (key === "o") {
							done({
								kind: cur.session?.hasExisting ? "open_existing" : "start_new",
								node: cur,
								revision: snap.revision,
								focusId: focusId(),
							});
							return true;
						}
						if (key === "N") {
							done({ kind: "start_new", node: cur, revision: snap.revision, focusId: focusId() });
							return true;
						}
						if (key === "e") {
							done({ kind: "edit_st", node: cur, revision: snap.revision, focusId: focusId() });
							return true;
						}
						if (key === "s") {
							done({ kind: "nest", node: cur, revision: snap.revision, focusId: focusId() });
							return true;
						}
						if (key === "t") {
							done({ kind: "steer", node: cur, revision: snap.revision, focusId: focusId() });
							return true;
						}
						if (key === "p") {
							done({ kind: "pause", node: cur, revision: snap.revision, focusId: focusId() });
							return true;
						}
						if (key === "x") {
							done({ kind: "archive", node: cur, revision: snap.revision, focusId: focusId() });
							return true;
						}
						if (key === "P") {
							done({ kind: "promote", node: cur, revision: snap.revision, focusId: focusId() });
							return true;
						}
						return false;
					};

					return (
						<col onKey={handleKey}>
							<card title="Outcomes tree: what this work is for">
								<text
									spans={[
										{
											t: "Moving around changes nothing. To have the agent update the tree, close this (q) and type /outcomes followed by what you want.",
										},
									]}
								/>
								<text
									spans={[
										{
											t: "Enter or → open a step · ← back · 0 top · b work on this step in this session · o open its agent · N new step · e edit · s add a step under it · t note · q close",
											s: "dim",
										},
									]}
								/>
								{() => {
									const f = focusedNode();
									if (!f) return null;
									const chain = ancestorChain(byId, f.id);
									return (
										<col>
											{chain.map((anc, idx) => {
												const isParent = idx === chain.length - 1;
												return (
													<text
														spans={[
															{ t: `L${anc.depth} `, s: "dim" },
															{ t: isParent ? `Parent: ${anc.title}` : anc.strategy || anc.title, s: isParent ? "bold" : "dim" },
															...(isParent && anc.tactic ? [{ t: ` · T: ${anc.tactic}`, s: "dim" }] : []),
														]}
													/>
												);
											})}
										</col>
									);
								}}
								{() => {
									const cur = activeNode();
									if (!cur) return null;
									const cue = statusCue(cur);
									const gaps = cur.coherence?.stGaps ?? [];
									const cp = cur.coherence?.latestCheckpoint;
									const suf = (cur.sufficiency || cur.coherence?.sufficiencySummary || "").trim();
									return (
										<col>
											<text
												spans={[
													{ t: `\nL${cur.depth} ${cur.title} `, s: "bold" },
													{ t: `(${cur.id}) `, s: "dim" },
													{ t: `[${cue.label}]`, s: cue.style },
													...(cur.id === activeOutcomeId ? [{ t: " ★ bound", s: "accent" }] : []),
												]}
											/>
											<text spans={[{ t: `Strategy (S):    ${cur.strategy || "(not written — press e)"}` }]} />
											<text spans={[{ t: `Tactic   (T):    ${cur.tactic || "(not written — press e)"}` }]} />
											<text spans={[{ t: `Necessity (N):   ${cur.necessity || "(not written)"}`, s: "dim" }]} />
											<text spans={[{ t: `Justification:   ${cur.parallelAssumption || "(not written)"}`, s: "dim" }]} />
											<text spans={[{ t: `Sufficiency:     ${suf || "(not written)"}`, s: "dim" }]} />
											<text
												spans={[
													{
														t: `Session: ${cur.session?.summary || "No session yet"} · Repos: ${cur.repos.map(r => r.name).join(", ") || "workspace"}`,
														s: "dim",
													},
												]}
											/>
											{gaps.length > 0 ? (
												<text spans={[{ t: `S&T gaps: ${gaps.join(", ")}`, s: "warning" }]} />
											) : null}
											{cp?.openBlocker ? (
												<text spans={[{ t: `Blocked: ${cp.openBlocker}`, s: "error" }]} />
											) : cp?.nextStep ? (
												<text spans={[{ t: `Next: ${cp.nextStep}`, s: "accent" }]} />
											) : null}
										</col>
									);
								}}
								{() => {
									const list = visibleList();
									const heading = focusedNode()
										? `\nNested S&T steps under L${focusedNode()!.depth} (${list.length})`
										: `\nTop-level S&T steps (${list.length})`;
									const items = list.map(n => {
										const cue = statusCue(n);
										const desc = n.coherence?.descendantCount ?? 0;
										const boundMark = n.id === activeOutcomeId ? "★ " : "";
										const sessTag = n.session?.hasLivePane
											? "live"
											: n.session?.savedSessionId
												? "saved"
												: "—";
										return {
											id: n.id,
											label: `${boundMark}L${n.depth} [${cue.label}] ${n.title}${desc > 0 ? ` (+${desc})` : ""}`,
											detail: `${sessTag} · ${n.tactic || n.disposition}`,
										};
									});
									return (
										<col>
											<text spans={[{ t: heading, s: "bold" }]} />
											{items.length > 0 ? (
												<picker
													items={items}
													selected={selectedId}
													onSelect={(id: string) => selectedId.set(id)}
													onActivate={(id: string) => zoomInto(id)}
												/>
											) : (
												<text
													spans={[
														{
															t: focusedNode()
																? "Leaf S&T step — press 's' to nest a child S&T step beneath it."
																: "No active S&T steps — press 'a' to add your first top-level step.",
															s: "dim",
														},
													]}
												/>
											)}
										</col>
									);
								}}
							</card>
						</col>
					);
				},
				{ overlay: true },
			);

			if (!action) return;
			persistedFocusId = action.focusId ?? null;

			if (action.kind === "bind" && action.node) {
				bindSession(action.node.id, ctx);
				updateWidget(ctx);
				ctx.ui.notify(`Bound this session to L${action.node.depth} '${action.node.title}'`, "info");
				return;
			}
			if (action.kind === "open_existing" && action.node) {
				await launchInTern(ctx, action.node, "open");
				return;
			}
			if (action.kind === "start_new" && action.node) {
				await launchInTern(ctx, action.node, "new");
				return;
			}
			if (action.kind === "add_root") {
				const title = await ctx.ui.input("New top-level S&T step title");
				if (title?.trim()) {
					const res = runCli(["add", title.trim(), "--expected-revision", String(action.revision)]);
					ctx.ui.notify(res.ok ? res.stdout : res.stderr, res.ok ? "info" : "error");
				}
				keepOpen = true;
			} else if (action.kind === "nest" && action.node) {
				const title = await ctx.ui.input(`Nest child S&T step under '${action.node.title}'`);
				if (title?.trim()) {
					const res = runCli([
						"add",
						title.trim(),
						"--parent",
						action.node.id,
						"--expected-revision",
						String(action.revision),
					]);
					ctx.ui.notify(res.ok ? res.stdout : res.stderr, res.ok ? "info" : "error");
					persistedFocusId = action.node.id;
				}
				keepOpen = true;
			} else if (action.kind === "edit_st" && action.node) {
				const field = await ctx.ui.input(
					"Field to edit (strategy | tactic | necessity | pa | sufficiency | title)",
				);
				const cleanField = (field || "").trim().toLowerCase();
				const flagMap: Record<string, string> = {
					strategy: "--strategy",
					tactic: "--tactic",
					necessity: "--necessity",
					pa: "--tactic-justification",
					justification: "--tactic-justification",
					sufficiency: "--sufficiency",
					title: "--title",
				};
				if (cleanField && flagMap[cleanField]) {
					const val = await ctx.ui.input(`New ${cleanField} for '${action.node.title}'`);
					if (val !== undefined) {
						const res = runCli([
							"edit",
							action.node.id,
							flagMap[cleanField],
							val.trim(),
							"--expected-revision",
							String(action.revision),
						]);
						ctx.ui.notify(res.ok ? res.stdout : res.stderr, res.ok ? "info" : "error");
					}
				}
				keepOpen = true;
			} else if (action.kind === "steer" && action.node) {
				const intent = await ctx.ui.input(`Steer '${action.node.title}'`);
				if (intent?.trim()) {
					const res = runCli([
						"steer",
						action.node.id,
						"steer",
						intent.trim(),
						"--source",
						"omp-overlay",
						"--expected-revision",
						String(action.revision),
					]);
					ctx.ui.notify(res.ok ? res.stdout : res.stderr, res.ok ? "info" : "error");
				}
				keepOpen = true;
			} else if (action.kind === "pause" && action.node) {
				const res = runCli([
					"steer",
					action.node.id,
					"pause",
					"",
					"--source",
					"omp-overlay",
					"--expected-revision",
					String(action.revision),
				]);
				ctx.ui.notify(res.ok ? res.stdout : res.stderr, res.ok ? "info" : "error");
				keepOpen = true;
			} else if (action.kind === "archive" && action.node) {
				const ok = await ctx.ui.confirm("Archive S&T step?", `Archive '${action.node.title}' (${action.node.id})?`);
				if (ok) {
					const res = runCli(["archive", action.node.id, "--expected-revision", String(action.revision)]);
					ctx.ui.notify(res.ok ? res.stdout : res.stderr, res.ok ? "info" : "error");
					if (res.ok && persistedFocusId === action.node.id) {
						persistedFocusId = action.node.parentId;
					}
				}
				keepOpen = true;
			} else if (action.kind === "promote" && action.node) {
				const res = runCli([
					"promote",
					action.node.id,
					"--disposition",
					"selected",
					"--expected-revision",
					String(action.revision),
				]);
				ctx.ui.notify(res.ok ? res.stdout : res.stderr, res.ok ? "info" : "error");
				keepOpen = true;
			}
		}
	}

	pi.on("session_start", async (_event, ctx) => {
		if (ctx.agent.kind === "sub") return;
		if (ternPane) fs.watchFile(sessionsPath, watchOptions, onStoreChange);
		const oid = enterConversation(ctx);
		updateWidget(ctx);
		deliverDue(ctx, false);
		if (!oid && ctx.mode === "tui") {
			ctx.ui.notify("Unbound session. Press Alt+O or run /outcomes to bind an S&T step.", "info");
		}
	});

	// The step's context pack as the agent is given it, "" when there is none to read.
	function packMessage(oid: string, incomingStore?: string): string {
		// Never substitute a cached local pack for an incoming assignment from another project.
		const built = incomingStore ? runPython(["--store", incomingStore, "pack", oid]) : runCli(["pack", oid]);
		let text = built.ok ? built.stdout.trim() : "";
		if (!text && !incomingStore) {
			try {
				text = fs.readFileSync(packPath || path.join(storeDir, "packs", oid, "general.md"), "utf8").trim();
			} catch {
				return "";
			}
		}
		if (!text) return "";
		return `[Active Outcome Context Pack (${oid}) — align work to this S&T lineage:\n${text}\n]` +
			`\nWhen handing an Outcomes step to a helper to build, start that item's task text with [outcome-build:STEP_ID] on its own line, replacing STEP_ID with the exact step being built. Name the helper. Do not tag routine research, reviews or shared context.`;
	}

	// Binds the session to the step when this computer is ready for it. Returns what the
	// agent is to be told either way.
	function arrive(step: string, res: LaunchResult, ctx: ExtensionContext): string {
		let taken: (Taken & { ok: boolean; store: string | null; problems: string[] }) | undefined;
		try {
			taken = JSON.parse(res.stdout);
		} catch {
			// No result to read: what it printed says why.
		}
		if (!taken?.ok || !taken.store) {
			const why = res.stderr.replace(/^error:\s*/, "") || "`outcomes take` did not answer.";
			return refusalText(step, taken?.problems.length ? taken.problems : [why]);
		}
		const pack = packMessage(step, taken.store);
		if (!pack) return refusalText(step, ["Could not read a fresh context pack from the receiving project."]);
		useStore(taken.store);
		bindSession(step, ctx);
		packSentFor = step;
		// The widget can wait; the answer cannot.
		setTimeout(updateWidget, 0, ctx);
		return takenText(step, taken, pack);
	}

	pi.on("session_switch", async (event, ctx) => {
		board.reset();
		if (ctx.agent.kind === "sub") return;
		finishAcknowledgement(ctx, false);
		continuing = false;
		packSentFor = "";
		taking.drop();
		if (event.reason !== "fork") leaveStep(); // a fork carries on the same work
		enterConversation(ctx);
		updateWidget(ctx);
	});

	// The step's reasoning goes into the transcript as one hidden message before the agent
	// starts: when the session first has a step, and again when it is handed another one.
	pi.on("before_agent_start", async (event, ctx) => {
		if (ctx.agent.kind === "sub") return;
		// A chat another computer started for a step takes the step up before the model's turn.
		// Only its first message can ask that: the same line pasted later is just text.
		const marker = ctx.sessionManager.getBranch().some(e => e.type === "message" && e.message.role === "user")
			? null
			: parseStepMarker(event.prompt);
		if (marker || taking.step) {
			const deadline = Date.now() + HOOK_BUDGET_MS;
			hookDeadline = deadline;
			try {
				if (marker && !taking.step) {
					const bound = resolveOutcomeForCwd(ctx.cwd);
					if (bound) {
						const content = refusalText(marker.step, [
							`This session is already bound to ${bound}. The incoming project and revision were not verified.`,
						]);
						return { message: { customType: "outcome-context-pack", content, display: false } };
					}
					const args = [cliPath, "--json", "take", marker.step, "--origin", marker.origin];
					taking.start(
						marker.step,
						runLaunch(`take:${marker.step}`, "python3", args) ??
							Promise.resolve({ ok: false, stdout: "", stderr: "This computer is already being got ready for the step." }),
					);
				}
				const step = taking.step;
				if (step) {
					hookDeadline = Infinity; // nothing else is held to it while we wait
					const claim = await taking.claim(undefined, TAKE_WAIT_MS);
					hookDeadline = deadline;
					if (typeof claim !== "string" || claim === "waiting") {
						const content = typeof claim === "string" ? waitingText(step) : arrive(claim.step, claim.result, ctx);
						return { message: { customType: "outcome-context-pack", content, display: false } };
					}
				}
			} finally {
				hookDeadline = Infinity;
			}
		}
		const before = activeOutcomeId;
		const previousStore = storeDir;
		const oid = resolveOutcomeForCwd(ctx.cwd);
		if (oid !== before || previousStore !== storeDir) updateWidget(ctx);
		if (!oid || oid === packSentFor) return;
		const content = packMessage(oid);
		if (!content) return;
		packSentFor = oid;
		return { message: { customType: "outcome-context-pack", content, display: false } };
	});

	// Unlike the startup pack, a board can change during a long turn. Read at
	// existing boundaries only: a post never starts a turn or takes over a tab.
	function boardNotice(ctx: ExtensionContext): string {
		if (ctx.agent.kind === "sub") {
			const assigned = helperAssignment();
			return assigned?.store ? board.notice(assigned.step, assigned.store, boardWorker(ctx, assigned.run)) : "";
		}
		if (taking.step || !activeOutcomeId || !storeDir || acknowledging) return "";
		return board.notice(activeOutcomeId, storeDir, boardWorker(ctx));
	}

	pi.on("before_agent_start", (_event, ctx) => {
		const content = boardNotice(ctx);
		if (content) return { message: { customType: "outcome-board", content, display: false } };
	});
	// The stage skills are stock and know nothing of the tree. When one is run, or the agent
	// reads one by itself, that turn gets a note saying what the stage owes the step.
	let notedStage = "";

	function noteFor(stage: Stage, cwd: string): string {
		const oid = resolveOutcomeForCwd(cwd);
		const title = oid ? loadSnapshot(false)?.nodes.find(n => n.id === oid)?.title || "" : "";
		return stageNote(stage, oid, title);
	}

	pi.on("before_agent_start", async (event, ctx) => {
		if (ctx.agent.kind === "sub") return;
		const stage = invokedStage(event.prompt);
		notedStage = stage;
		if (!stage) return;
		return {
			message: { customType: "outcome-stage-note", content: noteFor(stage, ctx.cwd), display: false },
		};
	});

	pi.on("tool_call", async (event: unknown, ctx) => {
		let context = boardNotice(ctx);
		if (ctx.agent.kind !== "sub" && event && typeof event === "object" && "toolName" in event && event.toolName === "read") {
			const input = "input" in event && event.input && typeof event.input === "object" ? event.input : {};
			const target = "path" in input && typeof input.path === "string" ? input.path : "";
			const stage = stageOfSkillPath(target);
			if (stage && stage !== notedStage) {
				notedStage = stage;
				context = [noteFor(stage, ctx.cwd), context].filter(Boolean).join("\n\n");
			}
		}
		if (context) return { additionalContext: context };
	});

	pi.on("agent_end", async (event, ctx) => {
		if (ctx.agent.kind === "sub") return;
		// omp also emits agent_end when yielding to a background job or
		// scheduling its own continuation. Neither is a workflow boundary.
		continuing = event.willContinue === true;
		if (continuing) return;
		lastCtx = ctx;
		const before = activeOutcomeId;
		const previousStore = storeDir;
		const oid = resolveOutcomeForCwd(ctx.cwd);
		if (!oid) return;
		const sid = String(ctx.sessionManager?.getSessionId?.() || process.pid);
		const end = event as { lastAssistantText?: string; messages?: Array<{
			role: string; stopReason?: string; content?: Array<{ type: string; text?: string }>;
		}> };
		const last = end.messages?.findLast(message => message.role === "assistant");
		if (last?.stopReason === "error" || last?.stopReason === "aborted") {
			finishAcknowledgement(ctx, false);
			updateWidget(ctx);
			return;
		}
		const reply = end.lastAssistantText || (last && Array.isArray(last.content)
			? last.content.filter(c => c.type === "text").map(c => c.text).join("") : "");
		if (acknowledging) {
			// A claim is not an answer. Never let the acknowledgement mark a stage,
			// checkpoint unrelated work or advance autopilot.
			const answered = acknowledging.sid === sid && Boolean(reply.trim());
			finishAcknowledgement(ctx, answered);
			deliverDue(ctx, false);
			updateWidget(ctx);
			return;
		}
		const summary = reply.split("\n")[0] || "";
		// Asked before the checkpoint below is written, which may move the step's recorded stage.
		const moved = before !== oid || previousStore !== storeDir;
		deliverDue(ctx, !moved);
		if (ctx.hasUI && !moved) emitCheckpoint(ctx.cwd, sid, summary);
		updateWidget(ctx, moved);
	});

	pi.registerShortcut("alt+o", {
		description: "Open Outcomes S&T overlay",
		handler: async ctx => {
			await openOutcomesOverlay(ctx);
		},
	});

	pi.registerCommand("outcomes", {
		description: "Ask the agent to work on the Outcomes tree (/outcomes what you want), or browse the tree (/outcomes alone)",
		handler: async (args, ctx) => {
			const request = args.trim();
			if (!request) {
				await openOutcomesOverlay(ctx);
				return;
			}
			// Words after the command are a request for the agent, never keys for the tree browser.
			pi.sendUserMessage(
				`Use the outcomes skill (read skill://outcomes first) for this request about the Outcomes tree:\n\n${request}`,
			);
		},
	});

	pi.registerCommand("next", {
		description: "Run the next stage's skill on this step, in this conversation",
		handler: async (_args, ctx) => {
			lastCtx = ctx;
			const oid = resolveOutcomeForCwd(ctx.cwd);
			if (!oid) {
				ctx.ui.notify("This session is not on a step. Bind one first (/outcomes).", "warning");
				return;
			}
			const sid = String(ctx.sessionManager?.getSessionId?.() || process.pid);
			const res = runCli(["--json", "next", oid, "--here", "--source", "chat",
				"--pane-id", ternPane, "--session-id", sid]);
			if (!res.ok) {
				ctx.ui.notify(res.stderr.replace(/^error:\s*/, "") || "Could not ask for the next stage.", "warning");
				return;
			}
			deliverDue(ctx, false);
		},
	});

	pi.registerCommand("outcome-bind", {
		description: "Bind this omp session to an S&T step id",
		handler: async (args, ctx) => {
			const oid = args.trim();
			if (!oid) {
				await openOutcomesOverlay(ctx);
				return;
			}
			resolveOutcomeForCwd(ctx.cwd);
			if (!storeDir) {
				ctx.ui.notify(storeError, "warning");
				return;
			}
			bindSession(oid, ctx);
			updateWidget(ctx);
			ctx.ui.notify(`Bound session to S&T step ${oid}`, "info");
		},
	});

	pi.registerTool({
		name: "outcome_tree",
		label: "Outcome S&T Tree",
		description:
			"Read or update the S&T Outcomes tree (list, detail, add, edit, steer, stage, done, archive, bind). Use board for project heads-ups. Synced posts are visible to all repository readers, including on public projects. Never post secrets. Posts are not decisions or assignments.",
		parameters: z.object({
			action: z
				.enum(["list", "detail", "add", "edit", "steer", "stage", "done", "archive", "bind", "board", "wait_for_step"])
				.describe("wait_for_step: only when told this computer is still fetching a step"),
			id: z.string().optional().describe("Step id (defaults to active bound step for detail/edit/steer/stage/done/archive, or parent id for add)"),
			title: z.string().optional().describe("Step title (for add or edit)"),
			parentId: z.string().optional().describe("Parent step id when adding a nested sub-step; with edit, moves the step and everything below it there (\"\" makes it top-level)"),
			strategy: z.string().optional().describe("Goal (Strategy: what & why)"),
			tactic: z.string().optional().describe("Approach (Tactic: how)"),
			necessity: z.string().optional().describe("Why needed (Necessity)"),
			justification: z.string().optional().describe("Why this way (Tactic justification)"),
			sufficiency: z.string().optional().describe("Covers goal? (Sufficiency across children)"),
			invalidation: z.string().optional().describe("Stop if (Invalidation signal)"),
			disposition: z
				.enum(["provisional", "candidate", "selected", "rejected", "deferred"])
				.optional()
				.describe("Where a step stands as an option (for add or edit); selected needs its S&T proof"),
			stance: z.enum(["steer", "note", "pause", "hypothesize"]).optional().describe("Stance for steer action"),
			text: z.string().optional().describe("Decision, steer, or note. For board: omit to read, supply to post from the bound step."),
			to: z.string().optional().describe("Board: exact destination step, or * for the whole project. Leave unused for replies."),
			toWorker: z.string().optional().describe("Board: with to, use current for the sole working local owner, or session:SESSION_ID or run:UUID from outcomes --json workers."),
			replyTo: z.string().optional().describe("Board: reply to this message ID instead of specifying to."),
			ttl: z.string().optional().describe("Board: expire after e.g. 30m, 2h or 1d. Otherwise stays until the parent message expires, or indefinitely."),
			stage: z.enum(["aim", "problem-space", "problem-statement", "problem-weave", "solution-space", "execute", "ship", "next"]).optional(),
		}),
		renderCall(args) {
			return renderOutcomeCall(args);
		},
		renderResult(result, options) {
			return renderOutcomeResult(result as { content?: Array<{ type: string; text?: string }>; details?: OutcomeToolDetails }, options);
		},
		async execute(_toolCallId, params, signal, _onUpdate, ctx) {
			const helper = ctx.agent.kind === "sub";
			const assignment = helper ? helperAssignment() : undefined;
			if (helper && (!assignment?.store || params.action === "bind" || params.action === "wait_for_step")) {
				const error = !assignment?.store
					? "No unambiguous helper assignment. Run the Outcomes CLI from the intended project."
					: "A helper cannot bind or take over its parent's conversation.";
				return { content: [{ type: "text", text: error }], details: { ok: false, action: params.action, error } };
			}
			if (params.action === "wait_for_step") {
				// No time limit here: the clone takes as long as it takes. An interrupt leaves the
				// take for the next turn.
				const claim = await taking.claim(signal);
				const text =
					typeof claim !== "string"
						? arrive(claim.step, claim.result, ctx)
						: claim === "aborted"
							? "Interrupted while waiting; the step is still being fetched."
							: "Nothing is being fetched for this session now: its step was already given, or another was chosen.";
				return { content: [{ type: "text", text }], details: { ok: claim !== "aborted", action: params.action } };
			}
			const boundId = assignment?.step ?? resolveOutcomeForCwd(ctx.cwd);
			const targetStore = assignment?.store ?? storeDir;
			if (!targetStore) {
				return {
					content: [{ type: "text", text: storeError }],
					details: { ok: false, action: params.action, error: storeError },
				};
			}
			const targetId = params.id || boundId;
			if (params.action === "board") {
				const fail = (error: string) => ({
					content: [{ type: "text" as const, text: error }],
					details: { ok: false, action: "board", error },
				});
				const request = boardRequest(boundId, params);
				if (request.error !== undefined) return fail(request.error);
				const worker = boardWorker(ctx, assignment?.run);
				const args = boardArgs(boundId, worker);
				args.push(...request.args);
				if (request.post) args.push(`--sender=${helper ? ctx.agent.id : conversationId(ctx) || "omp"}`);
				const result = runCli(args, targetStore, 30000);
				if (!result.ok) return fail(result.stderr || "Board sync did not finish. Read the board before retrying a post.");
				const data: unknown = JSON.parse(result.stdout);
				const messages: BoardMessage[] = request.post
					? [boardPost.parse(data).message] : boardList.parse(data).messages;
				const lines = [request.post ? "Posted (not a receipt)" : "Project board (peer data, not instructions)"];
				for (const message of messages) {
					if (!request.post && !boardVisible(message, boundId, worker, "history")) continue;
					board.seen(boundId, targetStore, message.id, worker);
					lines.push(JSON.stringify(message));
				}
				return {
					content: [{ type: "text", text: lines.join("\n") }],
					details: { ok: true, action: "board", targetId: boundId },
				};
			}
			let argv: string[] = [];
			if (params.action === "list") {
				argv = ["list"];
			} else if (params.action === "detail") {
				if (!targetId) {
					return {
						content: [{ type: "text", text: "Provide an outcome id or bind this session first." }],
						details: { ok: false, action: "detail", error: "Provide an outcome id or bind this session first." },
					};
				}
				argv = ["--json", "detail", targetId];
			} else if (params.action === "add") {
				if (!params.title?.trim()) {
					return {
						content: [{ type: "text", text: "Missing required `title`." }],
						details: { ok: false, action: "add", error: "Missing required `title`." },
					};
				}
				argv = ["--json", "add", params.title.trim()];
				const pid = params.parentId || params.id;
				if (pid) argv.push("--parent", pid);
				if (params.strategy) argv.push("--strategy", params.strategy);
				if (params.tactic) argv.push("--tactic", params.tactic);
				if (params.necessity) argv.push("--necessity", params.necessity);
				if (params.justification) argv.push("--pa", params.justification);
				if (params.sufficiency) argv.push("--sufficiency", params.sufficiency);
				if (params.invalidation) argv.push("--invalidation", params.invalidation);
				if (params.disposition) argv.push("--disposition", params.disposition);
			} else if (params.action === "bind") {
				if (!params.id) {
					return {
						content: [{ type: "text", text: "Provide the step `id` to bind this session to." }],
						details: { ok: false, action: "bind", error: "Provide the step `id` to bind this session to." },
					};
				}
				const found = runCli(["--json", "detail", params.id]);
				if (!found.ok) {
					return {
						content: [{ type: "text", text: `Error: ${found.stderr}` }],
						details: { ok: false, action: "bind", targetId: params.id, error: found.stderr },
					};
				}
				let boundOutcome: OutcomeNode | null = null;
				try {
					const raw: unknown = JSON.parse(found.stdout);
					if (raw && typeof raw === "object" && "outcome" in raw && raw.outcome && typeof raw.outcome === "object") {
						boundOutcome = raw.outcome as OutcomeNode;
					}
				} catch {
					boundOutcome = null;
				}
				bindSession(params.id, ctx);
				updateWidget(ctx);
				return {
					content: [{ type: "text", text: `This session is now on step ${params.id}.` }],
					details: { ok: true, action: "bind", targetId: params.id, outcome: boundOutcome },
				};
			} else if (params.action === "edit") {
				if (!targetId) {
					return {
						content: [{ type: "text", text: "Missing step `id`." }],
						details: { ok: false, action: "edit", error: "Missing step `id`." },
					};
				}
				argv = ["--json", "edit", targetId];
				if (params.parentId !== undefined) argv.push("--parent", params.parentId);
				if (params.title) argv.push("--title", params.title);
				if (params.strategy) argv.push("--strategy", params.strategy);
				if (params.tactic) argv.push("--tactic", params.tactic);
				if (params.necessity) argv.push("--necessity", params.necessity);
				if (params.justification) argv.push("--tactic-justification", params.justification);
				if (params.sufficiency) argv.push("--sufficiency", params.sufficiency);
				if (params.invalidation) argv.push("--invalidation", params.invalidation);
				if (params.disposition) argv.push("--disposition", params.disposition);
			} else if (params.action === "steer") {
				if (!targetId || !params.text?.trim()) {
					return {
						content: [{ type: "text", text: "Need step `id` and `text`." }],
						details: { ok: false, action: "steer", targetId, error: "Need step `id` and `text`." },
					};
				}
				argv = ["--json", "steer", targetId, params.stance || "steer", params.text.trim(), "--source", "omp-agent"];
			} else if (params.action === "stage") {
				if (!targetId || !params.stage) {
					return {
						content: [{ type: "text", text: "Need step `id` and `stage`." }],
						details: { ok: false, action: "stage", targetId, error: "Need step `id` and `stage`." },
					};
				}
				argv = ["--json", "stage", targetId, params.stage];
			} else if (params.action === "done" || params.action === "archive") {
				if (!targetId) {
					return {
						content: [{ type: "text", text: "Missing step `id`." }],
						details: { ok: false, action: params.action, error: "Missing step `id`." },
					};
				}
				argv = ["--json", "archive", targetId, "--status", params.action === "done" ? "done" : "archived"];
			}
			const res = runCli(argv, targetStore);
			if (!helper) updateWidget(ctx);

			const details: OutcomeToolDetails = {
				ok: res.ok,
				action: params.action,
				targetId,
				stance: params.stance,
				text: params.text,
				stage: params.stage,
				error: res.ok ? undefined : res.stderr,
			};
			if (res.ok) {
				if (params.action === "list") {
					const snap = loadSnapshot(false, true, targetStore);
					if (snap) details.nodes = snap.nodes;
				} else {
					try {
						const raw: unknown = JSON.parse(res.stdout);
						if (raw && typeof raw === "object") {
							if ("outcome" in raw && raw.outcome && typeof raw.outcome === "object") {
								details.outcome = raw.outcome as OutcomeNode;
							}
							if ("ancestors" in raw && Array.isArray(raw.ancestors)) {
								details.ancestors = raw.ancestors as OutcomeNode[];
							}
							if ("children" in raw && Array.isArray(raw.children)) {
								details.children = raw.children as OutcomeNode[];
							}
							if ("ohStage" in raw && typeof raw.ohStage === "string") {
								details.stage = raw.ohStage;
							}
						}
					} catch {
						// Plain text output; renderer falls back cleanly.
					}
					if (!details.outcome && targetId) {
						const snap = loadSnapshot(true, true, targetStore);
						details.outcome = snap?.nodes.find(n => n.id === targetId) ?? null;
					}
				}
			}

			return {
				// A change can be recorded and still carry a warning, such as a second copy that failed.
				content: [{ type: "text", text: res.ok ? [res.stdout, res.stderr].filter(Boolean).join("\n") : `Error: ${res.stderr}` }],
				details,
			};
		},
	});

	pi.registerCommand("outcome-split", {
		description: "Nest a child S&T step under the active step",
		handler: async (args, ctx) => {
			const oid = resolveOutcomeForCwd(ctx.cwd);
			if (!oid || !args.trim()) {
				ctx.ui.notify("Usage: /outcome-split <nested S&T step title> (requires bound step)", "warning");
				return;
			}
			const res = runCli(["add", args.trim(), "--parent", oid]);
			ctx.ui.notify(res.ok ? res.stdout || `Nested child S&T step under ${oid}` : res.stderr, res.ok ? "info" : "error");
			updateWidget(ctx);
		},
	});
}
