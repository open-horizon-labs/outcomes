/**
 * The step this chat was started for, while it is being taken up: who gets the result, and
 * how long omp's `before_agent_start` hook may spend on it.
 */

/** How long the hook waits for `take` before it tells the agent to wait with `wait_for_step`. */
export const TAKE_WAIT_MS = 10_000;

/** omp drops what a hook answers after 30 seconds. The wait and every CLI call share this. */
export const HOOK_BUDGET_MS = 22_000;

/** The time a synchronous CLI call may take when the hook has to answer by `deadline`. */
export function cliTimeout(deadline: number, now: number, limit = 6000): number {
	return Math.max(1, Math.min(limit, deadline - now));
}

/**
 * `waiting`: the time ran out. `aborted`: the caller was interrupted and nobody will read
 * what it returns. `gone`: another caller was given it, or a later choice replaced it.
 */
export type Claim<R> = { step: string; result: R } | "waiting" | "aborted" | "gone";

export class TakeUp<R> {
	#pending: { step: string; run: Promise<R> } | null = null;

	get step(): string {
		return this.#pending?.step ?? "";
	}

	start(step: string, run: Promise<R>): void {
		this.#pending = { step, run };
	}

	/** Another step was chosen, or the conversation changed: the result is no longer wanted. */
	drop(): void {
		this.#pending = null;
	}

	/** Waits for the result, and gives it to one caller only, one that is still there to deliver it. */
	async claim(signal?: AbortSignal, waitMs?: number): Promise<Claim<R>> {
		const wanted = this.#pending;
		if (!wanted) return "gone";
		if (signal?.aborted) return "aborted";
		const stop = Promise.withResolvers<"waiting" | "aborted">();
		const abort = () => stop.resolve("aborted");
		signal?.addEventListener("abort", abort, { once: true });
		const timer = waitMs === undefined ? undefined : setTimeout(stop.resolve, waitMs, "waiting");
		try {
			const first = await Promise.race([wanted.run.then(result => ({ result })), stop.promise]);
			if (signal?.aborted) return "aborted";
			if (this.#pending !== wanted) return "gone";
			if (typeof first === "string") return first;
			this.#pending = null;
			return { step: wanted.step, result: first.result };
		} finally {
			clearTimeout(timer);
			signal?.removeEventListener("abort", abort);
		}
	}
}
