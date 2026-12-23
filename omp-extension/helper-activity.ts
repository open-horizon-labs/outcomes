import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { randomUUID } from "node:crypto";
import * as fs from "node:fs";
import * as path from "node:path";

// A task can be queued before a child exists, and viewing a parked child can revive
// its session. Neither is a build. Only observe the explicitly assigned turn.
export function observeHelperActivity(pi: ExtensionAPI, sessionsPath: string, storeFor: (cwd: string) => string) {
	const dir = `${sessionsPath}.helpers`;
	let pending = "";
	let stop: (() => void) | undefined;

	pi.on("before_agent_start", (event, ctx) => {
		if (ctx.agent?.kind !== "sub") return;
		// omp wraps a task's assignment; never scan quoted text or shared context for a step.
		pending = /^(?:Complete assignment thoroughly:\s*)?\[outcome-build:([a-zA-Z0-9_-]+)\](?:\r?\n|$)/.exec(event.prompt.trimStart())?.[1] ?? "";
	});

	pi.on("agent_start", (_event, ctx) => {
		if (!pending || ctx.agent?.kind !== "sub") return;
		const step = pending;
		pending = "";
		stop?.();
		const storeDir = storeFor(ctx.cwd);
		stop = storeDir ? observeTurn(ctx, dir, storeDir, step) : undefined;
	});
	const clear = () => {
		pending = "";
		stop?.();
		stop = undefined;
	};
	pi.on("agent_end", clear);
	pi.on("session_switch", clear);
	pi.on("session_shutdown", clear);
}

function observeTurn(ctx: ExtensionContext, dir: string, storeDir: string, step: string) {
	// One file per attempt: a late end or retry with the same display name must
	// never clear another run. Nothing here registers a pane or edits the tree.
	const file = path.join(dir, `${randomUUID()}.json`);
	try {
		const observation = { step, name: ctx.agent.id, store: fs.realpathSync(storeDir), pid: process.pid };
		fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
		fs.writeFileSync(file, JSON.stringify(observation), { flag: "wx", mode: 0o600 });
	} catch {
		return; // A local status write must not prevent a task from running.
	}
	const timer = ctx.setInterval(() => {
		if (ctx.isIdle()) return clear();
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
