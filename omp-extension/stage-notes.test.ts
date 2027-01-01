import { expect, test } from "bun:test";
import { invokedStage, STAGES } from "./stage-notes";

test("tasks, skill lookups and quoted commands don't request a stage", () => {
	for (const prompt of [
		"Install wm3 over adb on the DC-1 tablet",
		"Read skill://execute and skill://ship for guidance",
		"Explain this command:\n/ship",
		'Why did it say: User invoked the "aim" skill?',
		"/shipment",
		"Run the execute skill for this step (read skill://ship first).",
	]) expect(invokedStage(prompt)).toBe("");
});

test("explicit stage requests work without a subsequent skill read", () => {
	for (const stage of STAGES) {
		const request = `Run the ${stage} skill for this step (read skill://${stage} first).`;
		for (const prompt of [
			`/${stage} preserve shared filters`,
			`/skill:${stage}`,
			`[IMPORTANT: User invoked the "${stage}" skill; follow its instructions. Full skill below.]\n\n# Instructions`,
			request,
			`${request}\nOutcomes step: shared-filters-ab1234`,
		]) expect(invokedStage(prompt)).toBe(stage);
	}
});
