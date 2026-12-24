/**
 * Runs `outcomes launch`, which first fetches and may clone the step's repositories: it
 * can take a long time, has to be ended whole when given up on, and is never run twice
 * at once for a step.
 */
import { spawn } from "node:child_process";

/** Longer than the CLI allows itself (25 minutes), so that it is the CLI that ends and says why. */
export const LAUNCH_LIMIT_MS = 30 * 60_000;

export interface LaunchResult {
	ok: boolean;
	stdout: string;
	stderr: string;
}

const running = new Set<string>();

/** null when `key` is already being launched. */
export function runLaunch(key: string, command: string, args: string[], limitMs = LAUNCH_LIMIT_MS): Promise<LaunchResult> | null {
	if (running.has(key)) return null;
	running.add(key);
	const { promise, resolve } = Promise.withResolvers<LaunchResult>();
	// A group of its own, so that giving up ends git and its helpers too, not only Python.
	const child = spawn(command, args, { stdio: ["ignore", "pipe", "pipe"], detached: true });
	let stdout = "";
	let stderr = "";
	let timedOut = false;
	let force: NodeJS.Timeout | undefined;
	const end = (signal: NodeJS.Signals) => {
		try {
			if (child.pid) process.kill(-child.pid, signal);
		} catch {
			// Already gone
		}
	};
	const timer = setTimeout(() => {
		timedOut = true;
		end("SIGTERM");
		force = setTimeout(() => end("SIGKILL"), 10_000);
	}, limitMs);
	const done = (ok: boolean, failure = "") => {
		clearTimeout(timer);
		clearTimeout(force);
		running.delete(key);
		const [count, unit] = limitMs < 120_000 ? [Math.round(limitMs / 1000), "second"] : [Math.round(limitMs / 60_000), "minute"];
		const limit = `${count} ${unit}${count === 1 ? "" : "s"}`;
		const said = timedOut ? `Getting this computer ready took more than ${limit} and was stopped.` : failure || stderr.trim();
		resolve({ ok: ok && !timedOut, stdout: stdout.trim(), stderr: said });
	};
	child.stdout.setEncoding("utf8").on("data", chunk => (stdout += chunk));
	child.stderr.setEncoding("utf8").on("data", chunk => (stderr += chunk));
	child.on("error", err => done(false, err.message));
	child.on("close", code => done(code === 0));
	return promise;
}
