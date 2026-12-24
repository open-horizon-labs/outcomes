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
// omp opens a user-invoked skill with `User invoked the "aim" skill`; the raw forms
// cover a prompt seen before that expansion.
const INVOKED = new RegExp(`User invoked the "(${NAMES})" skill|^\\s*/(?:skill:)?(${NAMES})(?=\\s|$)`, "m");
const SKILL_PATH = new RegExp(`^skill://(${NAMES})(?:/SKILL\\.md)?(?::[^/]*)?$`);

/** The stage skill a prompt runs, or "". */
export function invokedStage(prompt: string): Stage | "" {
	const m = INVOKED.exec(prompt);
	return ((m && (m[1] || m[2])) || "") as Stage | "";
}

/** The stage skill a `read` of this path loads, when the agent picks one up itself, or "". */
export function stageOfSkillPath(target: string): Stage | "" {
	const m = SKILL_PATH.exec(target.trim());
	return (m ? m[1] : "") as Stage | "";
}

/** What to write to the step during each stage, said to an agent that has the `outcome_tree` tool. */
const OWES: Record<Stage, (step: string) => string> = {
	aim: step =>
		`When the aim is settled, write it to the step: outcome_tree edit ${step} with strategy (the change in behaviour and why it matters) and invalidation (what would show the aim was wrong), then outcome_tree stage aim. ` +
		`If the aim turns out to be a different piece of work from this step, do not rewrite the step: nest a new one under the step it serves (outcome_tree add with parentId) and bind this session to it (outcome_tree bind).`,
	"problem-space": step =>
		`Record the constraints and open questions you settle on as notes on the step (outcome_tree steer ${step}, stance note), then outcome_tree stage problem-space.`,
	"problem-statement": step =>
		`Rewrite the step's Strategy to the framing that was chosen (outcome_tree edit ${step}, strategy), keeping the user's words where they chose them, then outcome_tree stage problem-statement.`,
	"problem-weave": step =>
		`Give each candidate tactic its own nested step (outcome_tree add, parentId ${step}, disposition candidate, with strategy and tactic), then outcome_tree stage problem-weave. The group that says which of them cover the parent is made with the CLI: see skill://outcomes, section 4.`,
	"solution-space": step =>
		`Lay the options out as a tree: one nested step per candidate (outcome_tree add, parentId ${step}, disposition candidate, tactic = the option, justification = why it might be right). ` +
		`When one is chosen, set the step's own tactic and justification (outcome_tree edit ${step}) and mark every candidate: outcome_tree edit with disposition selected, rejected or deferred. Selecting is never refused; say why the chosen one is needed and why this way when you know. Then outcome_tree stage solution-space.`,
	execute: step =>
		`Record each decision the user makes when they make it, in their words (outcome_tree steer ${step}), and nest a step when the work forks into something that could be finished or dropped by itself. outcome_tree stage execute as you start. ` +
		`Before you stop with the step unfinished, or when the work is to go on elsewhere, commit and push it and run \`outcomes state ${step} --stands "…" --next "…"\`: work reaches another machine only when it is committed and pushed and the tree is pushed (\`outcomes project push\`, where the tree is shared). Then the user picks the machine from the step's menu in the Outcomes pane, or \`outcomes launch ${step} --on MACHINE\` starts an agent there; \`outcomes take ${step}\` brings it in by hand.`,
	ship: step =>
		`Closing the step is the last act of shipping. Once the work is pushed or merged, running where it runs and checked there, mark it done (outcome_tree done ${step}) without asking, and tell the user it is closed and how to reopen it (outcomes edit ${step} --status active). ` +
		`Leave it open only while something still has to happen, and record what with \`outcomes state ${step} --stands "…" --next "…"\`.`,
};

/** Said with every stage: what the step answers and who works it belong on the step too. */
const POINTS_AT =
	`If the step does not yet name the GitHub issue it answers, the Tether chat working it or its wm³ concept and you know one, ` +
	`add it: \`outcomes ref STEP_ID owner/repo#12\`, \`outcomes ref STEP_ID chat:CHAT_ID\`, \`outcomes ref STEP_ID concept:KEY\`. ` +
	`Only the reference is kept and nothing is written to GitHub. Chats and open issues that no step points at are listed under “Serves no step”.`;

/**
 * The note for a stage: what to write to the tree this turn. `step` is the id of the step
 * the session is on ("" when it has none) and `title` its title.
 */
export function stageNote(stage: Stage, step: string, title: string): string {
	const head = `[Outcomes tree: this turn runs the ${stage} stage.`;
	const tail = `${POINTS_AT.replaceAll("STEP_ID", step || "STEP_ID")} Commands and rules: skill://outcomes.]`;
	if (step) {
		const on = title ? `This session is on step ${step} (“${title}”).` : `This session is on step ${step}.`;
		return `${head} ${on} ${OWES[stage](step)} ${tail}`;
	}
	const open =
		`No step on the Outcomes tree covers this session yet. Find the step this work serves (outcome_tree list) and open one under it (outcome_tree add with title, strategy and parentId), ` +
		`then bind this session to the new step (outcome_tree bind) so the rest of the work is recorded on it. If nothing on the tree fits, ask the user which outcome this serves before making a top-level step.`;
	if (stage === "aim") {
		return `${head} ${open} Its strategy is the aim once that is settled: the change in behaviour and why it matters. ${tail}`;
	}
	return `${head} ${open} Then, on that step: ${OWES[stage]("STEP_ID")} ${tail}`;
}
