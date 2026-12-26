import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { randomUUID } from "node:crypto";
import * as fs from "node:fs";
import * as path from "node:path";

// omp sends a bare assignment, wraps it, or prefixes a stepped task with its
// numbered heading. Accept instructions on the marker line too, never a later mention.
const BUILD = /^(?:Complete assignment thoroughly:\s*)?(?:# Step \d+ of \d+\r?\n)?\[outcome-build:([a-z0-9][a-z0-9-]{0,62})\](?=\s|$)/;

interface Assignment {
	step: string;
	store: string;
	run: string;
}

// omp rebinds the extension factory per child. A queued task or a parked child
// being viewed is not a build: prepare its pack before the loop, report only the loop.
export function observeHelperActivity(
	pi: ExtensionAPI,
	sessionsPath: string,
	runPython: (args: string[]) => { ok: boolean; stdout: string },
	packFor: (step: string, store: string) => string,
) {
	const dir = `${sessionsPath}.helpers`;
	let assignment: Assignment | undefined;
	let running = false;
	let continuing = false;
	let stop: (() => void) | undefined;

	function clear() {
		running = false;
		continuing = false;
		assignment = undefined;
		stop?.();
		stop = undefined;
	}

	function observe(ctx: ExtensionContext) {
		if (!running || !assignment?.store || stop) return;
		stop = observeTurn(ctx, dir, assignment, () => {
			if (!ctx.isIdle()) return true;
			if (!continuing) {
				clear();
				return false;
			}
			if (ctx.getAsyncJobSnapshot()?.running.length) return true;
			// Between loops the assignment survives, but without live work
			// do not report a running worker. agent_start restores its lease.
			stop?.();
			stop = undefined;
			return false;
		});
	}

	pi.on("before_agent_start", (event, ctx) => {
		if (ctx.agent.kind !== "sub" || event.reason === "revive") return;
		const step = BUILD.exec(event.prompt.trimStart())?.[1];
		// A steering message may arrive inside the loop with no second agent_start.
		if (!step) {
			if (!running) assignment = undefined;
			return;
		}
		stop?.();
		stop = undefined;
		const match = runPython(["match-step", step]);
		const store = match.ok ? match.stdout : "";
		// Startup notices precede agent_start. Reserve this attempt's identity now,
		// but publish it only while the helper is working.
		assignment = { step, store, run: randomUUID() };
		observe(ctx);
		const pack = store && packFor(step, store);
		const content = pack
			? `${pack}\nThis is your helper assignment. Do not bind the parent tab or advance a stage to report activity.`
			: `Could not resolve a unique project and fresh context pack for helper step ${step}. Check the assignment with the coordinator; do not use the parent tab's step.`;
		return { message: { customType: "outcome-context-pack", content, display: false } };
	});

	pi.on("agent_start", (_event, ctx) => {
		if (ctx.agent.kind !== "sub") return;
		running = true;
		continuing = false;
		observe(ctx);
	});
	pi.on("agent_end", event => {
		if (event.willContinue) continuing = true;
		else clear();
	});
	pi.on("session_switch", clear);
	pi.on("session_shutdown", clear);
	return () => assignment;
}

function observeTurn(ctx: ExtensionContext, dir: string, { run, step, store }: Assignment, active: () => boolean) {
	// One file per attempt: a late end or retry with the same display name must
	// never clear another run. Nothing here registers a pane or edits the tree.
	const file = path.join(dir, `${run}.json`);
	try {
		const observation = { step, name: ctx.agent.id, store: fs.realpathSync(store), pid: process.pid };
		fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
		fs.writeFileSync(file, JSON.stringify(observation), { flag: "wx", mode: 0o600 });
	} catch {
		return; // A local status write must not prevent a task from running.
	}
	const timer = ctx.setInterval(() => {
		if (!active()) return;
		const now = new Date();
		try {
			fs.utimesSync(file, now, now);
		} catch {
			ctx.clearTimer(timer); // A lost observation expires in the reader.
		}
	}, 1500);
	function clear() {
		ctx.clearTimer(timer);
		try {
			fs.rmSync(file, { force: true });
		} catch {
			// A missed cleanup also expires.
		}
	}
	return clear;
}
