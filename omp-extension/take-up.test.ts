// Run from the repository: bun test ./omp-extension
import { expect, test } from "bun:test";
import { cliTimeout, HOOK_BUDGET_MS, TAKE_WAIT_MS, TakeUp } from "./take-up";

test("an interrupted wait leaves the result for the turn that is still there", async () => {
	const take = new TakeUp<string>();
	const run = Promise.withResolvers<string>();
	take.start("restore-a1", run.promise);
	const interrupted = new AbortController();
	const abandoned = take.claim(interrupted.signal);
	interrupted.abort();
	expect(await abandoned).toBe("aborted");
	const next = take.claim(undefined, 1000);
	run.resolve("ready");
	expect(await next).toEqual({ step: "restore-a1", result: "ready" });
});

test("the result is given once, to the live caller, even when an abandoned one asked first", async () => {
	const take = new TakeUp<string>();
	const run = Promise.withResolvers<string>();
	take.start("restore-a1", run.promise);
	const interrupted = new AbortController();
	const first = take.claim(interrupted.signal);
	const second = take.claim();
	// The take ends and the interrupt lands before either caller resumes.
	run.resolve("ready");
	interrupted.abort();
	expect(await first).toBe("aborted");
	expect(await second).toEqual({ step: "restore-a1", result: "ready" });
	expect(await take.claim()).toBe("gone");
});

test("a step chosen while the take runs is not replaced when it ends", async () => {
	const take = new TakeUp<string>();
	const run = Promise.withResolvers<string>();
	take.start("restore-a1", run.promise);
	const waiting = take.claim();
	take.drop();
	run.resolve("ready");
	expect(await waiting).toBe("gone");
	expect(take.step).toBe("");
});

test("a wait that runs out keeps the take pending", async () => {
	const take = new TakeUp<string>();
	take.start("restore-a1", new Promise<string>(() => {}));
	expect(await take.claim(undefined, 1)).toBe("waiting");
	expect(take.step).toBe("restore-a1");
});

test("the wait and any number of CLI calls fit inside omp's 30 seconds", () => {
	let now = TAKE_WAIT_MS;
	for (let call = 0; call < 8; call++) now += cliTimeout(HOOK_BUDGET_MS, now);
	expect(now).toBeLessThan(25_000);
});
