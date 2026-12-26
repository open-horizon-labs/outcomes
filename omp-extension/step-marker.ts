/**
 * A chat that another computer started for a step (`outcomes launch STEP --on MACHINE`, written
 * by `outcomes_core/machines.py`): the mark its first message ends with, and what the agent is
 * told about taking the step up here.
 */

export interface StepMarker {
	step: string;
	/** Address of the repository whose outcomes hold the step. */
	origin: string;
}

/** The parts of `outcomes --json take` the agent is told about. */
export interface Taken {
	folder: string | null;
	repos: Array<{ name: string; path: string | null }>;
	unrecorded?: string[];
}

/** Only a last line that is nothing but the mark counts: one quoted, or followed by text, starts nothing. */
export function parseStepMarker(prompt: string): StepMarker | null {
	const match = /(?:^|\n)\[outcome:([A-Za-z0-9][\w.-]*) (\S+)\]\s*$/.exec(prompt);
	return match ? { step: match[1], origin: match[2] } : null;
}

export function refusalText(step: string, problems: string[]): string {
	return (
		`[Outcomes: step ${step} could not be taken up on this computer.\n- ${problems.join("\n- ")}\n` +
		"Tell the user exactly this, with these reasons, and stop. Do not work on the step, here or anywhere else, and do not try to get around the reasons.]"
	);
}

export function waitingText(step: string): string {
	return (
		`[Outcomes: this computer is still fetching what step ${step} needs. ` +
		`Before anything else, call outcome_tree with action "wait_for_step" and follow what it returns. Do no other work until then.]`
	);
}

export function takenText(step: string, taken: Taken, pack: string): string {
	const others = taken.repos.filter(r => r.path && r.path !== taken.folder).map(r => `${r.name} in ${r.path}`);
	const where = taken.folder
		? `Work in ${taken.folder}: this computer's checkout for step ${step}. This session started somewhere else, so go there for every command and file.`
		: `Step ${step} names no repository, so there is no folder of its own to work in.`;
	const also = others.length ? `\nThe step's other repositories here: ${others.join(", ")}.` : "";
	const hold = taken.unrecorded?.length
		? `\nNo source revision for ${taken.unrecorded.join(", ")}. Report these gaps before resuming existing work. A local checkout is not evidence of transfer.`
		: "";
	return `${where}${also}${hold}\n${pack}`;
}
