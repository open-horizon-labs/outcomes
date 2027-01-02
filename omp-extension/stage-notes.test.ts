import { expect, test } from "bun:test";
import { invokedStage, stageNote, STAGES } from "./stage-notes";

test("tasks, skill lookups and quoted commands don't request a stage", () => {
	for (const prompt of [
		"Install wm3 over adb on the DC-1 tablet",
		"Read skill://execute and skill://ship for guidance",
		"Explain this command:\n/ship",
		'Why did it say: User invoked the "aim" skill?',
		"/shipment",
		"Run the execute skill for this step (read skill://ship first).",
		"Run the execute skill for this step (read skill://ship first). Carry the change through.",
	]) expect(invokedStage(prompt)).toBe("");
});

test("explicit stage requests work without a subsequent skill read", () => {
	for (const stage of STAGES) {
		const request = `Run the ${stage} skill for this step (read skill://${stage} first).`;
		const withIntent = `${request} Focus on what changes the decision.`;
		for (const prompt of [
			`/${stage} preserve shared filters`,
			`/skill:${stage}`,
			`[IMPORTANT: User invoked the "${stage}" skill; follow its instructions. Full skill below.]\n\n# Instructions`,
			request,
			withIntent,
			`${withIntent}\nOutcomes step: shared-filters-ab1234`,
		]) expect(invokedStage(prompt)).toBe(stage);
	}
});

test("v2 stage notes keep execute open to late-constraint testing and separate ship audits from releases", () => {
	const execNote = stageNote("execute", "step-1", "Example");
	expect(execNote).toContain("skill://problem-space");
	expect(execNote).toContain("reopen an earlier stage");
	const shipNote = stageNote("ship", "step-1", "Example");
	expect(shipNote).toContain("read-only delivery audit");
});
