import { afterEach, beforeEach, expect, test } from "bun:test";
import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { execFileSync } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { observeHelperActivity } from "./helper-activity";

let root: string;
let sessions: string;
let project: string;
beforeEach(() => {
	root = fs.mkdtempSync(path.join(os.tmpdir(), "outcomes-helper-"));
	sessions = path.join(root, "sessions.json");
	project = path.join(fs.realpathSync(root), ".outcomes", "projects", "receiver");
	fs.mkdirSync(project, { recursive: true });
});
afterEach(() => fs.rmSync(root, { recursive: true, force: true }));

function observations() {
	const dir = `${sessions}.helpers`;
	return fs.existsSync(dir) ? fs.readdirSync(dir).map(name => path.join(dir, name)) : [];
}

// One extension factory per child, as in omp. Deliver startup separately from
// the loop: a rejected prompt never reaches agent_start.
function session(id: string, kind = "sub", run = ([, step]: string[]) => ({
	ok: true, stdout: step === "build-a1" ? project : step === "build-b2" ? root : "",
})) {
	type Handler = (event: object, ctx: ExtensionContext) => { message: { content: string } } | undefined;
	const hooks = new Map<string, Handler>();
	const timers = new Set<() => void>();
	let idle = false;
	let jobs = 0;
	const ctx = {
		cwd: root, hasUI: true, agent: { id, kind, name: "task" }, isIdle: () => idle,
		getAsyncJobSnapshot: () => ({ running: Array(jobs) }),
		setInterval(fn: () => void) { timers.add(fn); return fn; },
		clearTimer(fn: () => void) { timers.delete(fn); },
	} as unknown as ExtensionContext;
	const assignment = observeHelperActivity(
		{ on: (name: string, fn: Handler) => hooks.set(name, fn) } as unknown as ExtensionAPI,
		sessions,
		run,
		(step, store) => `Pack ${step} from ${store}`,
	);
	return {
		assignment,
		prompt: (prompt: string, reason = "prompt") => hooks.get("before_agent_start")!({ prompt, reason }, ctx)?.message.content,
		emit: (event: string, payload = {}) => hooks.get(event)!(payload, ctx),
		tick(isIdle = false, activeJobs = 0) {
			idle = isIdle;
			jobs = activeJobs;
			for (const fn of timers) fn();
		},
	};
}

test("the CLI sees the helper only in its target project, even with a different inherited store", () => {
	const parent = path.join(root, "parent");
	function cli(args: string[]) {
		const stdout = execFileSync("python3", [path.resolve(import.meta.dir, "../cli/outcomes.py"), ...args], {
			cwd: root, encoding: "utf8",
			env: { PATH: process.env.PATH, HOME: root, OUTCOMES_STORE: parent, OUTCOMES_SESSIONS: sessions, TERN_BIN: "/bin/false" },
		});
		return { ok: true, stdout: stdout.trim() };
	}
	function workers(store: string) {
		return JSON.parse(cli(["--store", store, "--json", "workers"]).stdout);
	}
	fs.mkdirSync(parent);
	fs.mkdirSync(path.join(project, "nodes"));
	fs.writeFileSync(path.join(project, ".revision"), "1");
	fs.writeFileSync(path.join(project, "nodes/build-a1.json"), JSON.stringify({ id: "build-a1" }));
	const child = session("Builder", "sub", cli);
	child.prompt("Complete assignment thoroughly:\n\n[outcome-build:build-a1] Implement.");
	child.emit("agent_start");
	expect(workers(project)).toMatchObject({
		workers: {}, helpers: { "build-a1": [{ name: "Builder", run: child.assignment()!.run, working: true }] },
	});
	expect(workers(parent).helpers).toEqual({});
	child.emit("agent_end");
	expect(workers(project).helpers).toEqual({});
	expect(fs.existsSync(sessions)).toBeFalse();
});

test("a wrapped inline assignment uses the receiving project's pack, worker ID and live heartbeat", () => {
	const child = session("Builder");
	expect(child.prompt("Complete assignment thoroughly:\n\n[outcome-build:build-a1] Own the extension."))
		.toStartWith(`Pack build-a1 from ${project}`);
	const { run } = child.assignment()!;
	expect(observations()).toEqual([]);
	child.emit("agent_start");
	const [file] = observations();
	expect(path.basename(file, ".json")).toBe(run);
	expect(JSON.parse(fs.readFileSync(file, "utf8"))).toEqual({ step: "build-a1", store: project, name: "Builder", pid: process.pid });
	fs.utimesSync(file, 1, 1);
	child.prompt("A steering message, not a new assignment");
	child.tick();
	expect(fs.statSync(file).mtimeMs).toBeGreaterThan(1000);
	expect(child.assignment()).toEqual({ step: "build-a1", store: project, run });
	child.emit("agent_end");
	expect(child.assignment()).toBeUndefined();
	expect(observations()).toEqual([]);
	expect(fs.existsSync(sessions)).toBeFalse();
});

test("a yielded helper keeps its job, stops claiming idle time, and resumes the same step", () => {
	const child = session("Builder");
	child.prompt("[outcome-build:build-a1] Compile");
	child.emit("agent_start");
	const [file] = observations();
	child.emit("agent_end", { willContinue: true, awaitingAsyncWork: true });
	child.tick(true, 1);
	expect(observations()).toEqual([file]);
	child.tick(true);
	expect(observations()).toEqual([]);
	child.prompt("The compiler finished.", "revive");
	child.emit("agent_start");
	child.tick();
	expect(observations()).toEqual([file]);
	expect(JSON.parse(fs.readFileSync(file, "utf8")).step).toBe("build-a1");
	child.emit("agent_end", { messages: [{ role: "assistant", stopReason: "aborted" }] });
	expect(child.assignment()).toBeUndefined();
	expect(observations()).toEqual([]);
});

test("a failed helper cannot clear another attempt with the same name; switching and shutdown release their own runs", () => {
	const a = session("Builder"), b = session("Builder");
	for (const child of [a, b]) {
		child.prompt("[outcome-build:build-a1]\r\nBuild");
		child.emit("agent_start");
	}
	const first = a.assignment()!.run, second = b.assignment()!.run;
	expect(first).not.toBe(second);
	expect(observations()).toHaveLength(2);
	a.emit("agent_end", { messages: [{ role: "assistant", stopReason: "error" }] });
	expect(observations()).toEqual([path.join(`${sessions}.helpers`, `${second}.json`)]);
	b.emit("session_switch");
	expect(observations()).toEqual([]);
	b.prompt("Complete assignment thoroughly:\n\n# Step 1 of 2\n[outcome-build:build-a1]\nBuild");
	b.emit("agent_start");
	expect(b.assignment()!.run).not.toBe(second);
	expect(observations()).toHaveLength(1);
	b.emit("session_shutdown");
	expect(observations()).toEqual([]);
});

test("an in-loop reassignment moves the observation; missed stop and revival do not revive work", () => {
	const child = session("Owner");
	child.prompt("[outcome-build:build-a1]\nFirst");
	child.emit("agent_start");
	const first = child.assignment()!.run;
	child.prompt("[outcome-build:build-b2]\nSecond");
	expect(child.assignment()!.run).not.toBe(first);
	const rows = observations().map(file => JSON.parse(fs.readFileSync(file, "utf8")));
	expect(rows).toEqual([{ name: "Owner", step: "build-b2", store: fs.realpathSync(root), pid: process.pid }]);
	child.tick(true);
	expect(observations()).toEqual([]);
	child.prompt("", "revive");
	child.emit("agent_start");
	expect(observations()).toEqual([]);
});

test("main prompts, quoted markers, preflight failure and unknown steps cannot claim a worker", () => {
	const main = session("Main", "main");
	const child = session("Reader");
	const marker = "[outcome-build:build-a1]";
	expect(main.prompt(`${marker}\nBuild`)).toBeUndefined();
	main.emit("agent_start");
	child.prompt(`${marker}\nDropped before dispatch`);
	for (const text of [`Review:\n${marker}`, `> ${marker}`, `${marker}suffix`, "[outcome-build:../../bad]", ""]) {
		expect(child.prompt(text)).toBeUndefined();
		child.emit("agent_start");
		expect(observations()).toEqual([]);
		child.emit("agent_end");
	}
	expect(child.prompt("[outcome-build:unknown]\nBuild")).toContain("Could not resolve");
	child.emit("agent_start");
	expect(observations()).toEqual([]);
});
