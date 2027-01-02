/**
 * What each Open Horizons stage owes the Outcomes tree.
 *
 * The stage skills (`aim`, `problem-statement`, `solution-space`, `ship`…) are stock and
 * know nothing of the tree. When one is run, the plugin adds the matching note below to
 * that turn, so the tree follows the work without the skills being changed.
 */

export const STAGES = [
	"aim",
	"problem-space",
	"problem-statement",
	"problem-weave",
	"solution-space",
	"execute",
	"ship",
] as const;

export type Stage = (typeof STAGES)[number];

const NAMES = STAGES.join("|");
// User commands (raw or expanded by omp), and the request sent by
// flow.stage_request_text for Next, Autopilot and the pane. Tether appends a step id.
const INVOKED = new RegExp(`^(?:(?:\\[IMPORTANT: )?User invoked the "(${NAMES})" skill\\b|/(?:skill:)?(${NAMES})(?=\\s|$))`);
const REQUEST = new RegExp(`^Run the (${NAMES}) skill for this step \\(read skill://\\1 first\\)\\.(?: [^\\n]+)?(?:\\nOutcomes step: \\S+)?$`);

/** The stage skill a prompt runs, or "". */
export function invokedStage(prompt: string): Stage | "" {
	const text = prompt.trim();
	const m = INVOKED.exec(text);
	return (m?.[1] || m?.[2] || REQUEST.exec(text)?.[1] || "") as Stage | "";
}

/** What to write to the step during each stage, said to an agent that has the `outcome_tree` tool. */
const OWES: Record<Stage, (step: string) => string> = {
	aim: step =>
		`When the aim is settled, record what counts as improvement and why (strategy) and what would show it is wrong or misled (invalidation) via outcome_tree edit ${step}, then outcome_tree stage aim. ` +
		`If the aim is a different outcome, leave this step intact and find the step for that outcome before creating one.`,
	"problem-space": step =>
		`Record the consequential distinctions, real obligations, and self-imposed restrictions you uncovered or dropped as notes on the step (outcome_tree steer ${step}, stance note), then outcome_tree stage problem-space. ` +
		`Use skill://problem-statement or skill://problem-weave on this turn too if reframing, rival explanations, or colliding perspectives change the choice.`,
	"problem-statement": step =>
		`If the reframing or rival explanation changed what we are solving, update the step's strategy and invalidation (outcome_tree edit ${step}), keeping the user's words where they chose them, and note any discriminating test (outcome_tree steer ${step}, stance note). Then outcome_tree stage problem-statement.`,
	"problem-weave": step =>
		`Preserve independent accounts and open disagreements as notes (outcome_tree steer ${step}, stance note) rather than forcing consensus. ` +
		`Only propose children for distinct results worth evaluating in their own right (outcome_tree add, parentId ${step}, disposition candidate, with strategy and tactic). Keep implementation choices on the parent. Then outcome_tree stage problem-weave. For groups see skill://outcomes, section 4.`,
	"solution-space": step =>
		`Compare genuinely different arrangements on this step, favoring the smallest one that meets the need and leaving choices open where deferring is cheap. Only propose a child for a distinct outcome, not for each way to achieve the same result. ` +
		`When one is chosen, set the step's own tactic, justification, and invalidation (outcome_tree edit ${step}) and mark every candidate: outcome_tree edit with disposition selected, rejected or deferred. Selecting is never refused; say why the chosen one is needed and why this way when you know. ` +
		`Use skill://simulate or skill://dissent if handoffs, timing, scale, or hard-to-reverse choices are in play. Then outcome_tree stage solution-space.`,
	execute: step =>
		`Carry the authorized change through its real uses and verify it there. Record the user's decisions in their words (outcome_tree steer ${step}). Keep tasks in the work plan, not in child steps. ` +
		`If late constraints or new rules emerge while building, test them against the real promise (skill://problem-space or skill://review) rather than absorbing them as compliance, and reopen an earlier stage if the framing breaks. ` +
		`Record progress with outcome_tree stage execute; this does not assign a worker. ` +
		`For a named helper building a step, put [outcome-build:STEP_ID] alone on the first line of that item's task text, using its exact step id. Check \`outcomes --json workers\` in the owning project and reconcile with the task result (skill://outcomes, section 4). ` +
		`Before stopping unfinished work, read \`outcomes state ${step}\` there and record \`outcomes state ${step} --stands "…" --next "…"\`, including --blocker while blocked. For a handoff, follow section 7: verify each pushed revision and preview the tree before any authorized publication or launch.`,
	ship: step =>
		`Separate a read-only delivery audit from an authorized release. Closing the step is the last act of an actual release: once the authorized change is pushed or merged, running where it runs and checked there, mark it done (outcome_tree done ${step}) without asking, and tell the user it is closed and how to reopen it (outcomes edit ${step} --status active). ` +
		`Leave it open for an audit or while something still has to happen. In the owning project read \`outcomes state ${step}\`, then record \`outcomes state ${step} --stands "…" --next "…"\`, including --blocker while blocked.`,
};

/** Said with every stage: what the step answers and who works it belong on the step too. */
const POINTS_AT =
	`Verify the step and its owning tree before writing: the shell, pane and conversation can refer to different projects. If the step does not yet name the GitHub issue it answers, the Tether chat working it or its wm³ concept and you know one, ` +
	`add it: \`outcomes ref STEP_ID owner/repo#12\`, \`outcomes ref STEP_ID chat:CHAT_ID\`, \`outcomes ref STEP_ID concept:KEY\`. ` +
	`Only the reference is kept and nothing is written to GitHub. Chats and open issues that no step points at are listed under “Serves no step”.`;

/**
 * The note for a stage: what to write to the tree this turn. `step` is the id of the step
 * the session is on ("" when it has none) and `title` its title.
 */
export function stageNote(stage: Stage, step: string, title: string): string {
	const head = `[Outcomes tree: ${stage}. A task is not an outcome, regardless of effort. An outcome is a change someone wants and can judge independently of whether the work was done. ` +
		`For a standalone task (install an app, run checks, restart a service), skip the tree entirely: no step, binding, tracking question or status report. ` +
		`If a task advances an existing outcome, keep any meaningful evidence there; completing the task alone does not complete the outcome. Apply the following only to the outcome itself.`;
	const tail = `${POINTS_AT.replaceAll("STEP_ID", step || "STEP_ID")} Commands and rules: skill://outcomes.]`;
	if (step) {
		const on = title ? `This session is on step ${step} (“${title}”).` : `This session is on step ${step}.`;
		return `${head} ${on} ${OWES[stage](step)} ${tail}`;
	}
	const open =
		`For a distinct outcome, look for an existing step in the owning project (outcome_tree list). Reuse it. Only add a child for a separately valuable change (outcome_tree add with title, strategy and parentId). ` +
		`Bind only when taking responsibility for that outcome (outcome_tree bind). Ask before creating a new top-level goal.`;
	if (stage === "aim") {
		return `${head} ${open} Its strategy is the aim once that is settled: the change in behaviour and why it matters. ${tail}`;
	}
	return `${head} ${open} Then, on that step: ${OWES[stage]("STEP_ID")} ${tail}`;
}
