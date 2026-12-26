// Run from the repository: bun test ./omp-extension
import { describe, expect, test } from "bun:test";
import { parseStepMarker, refusalText, takenText, waitingText } from "./step-marker";

describe("the mark on a chat started from another computer", () => {
	test("is read from the last line `outcomes launch --on` writes", () => {
		for (const origin of ["https://github.com/acme/app.git", "git@github.com:acme/app.git", "ssh://git@[::1]/app.git"]) {
			for (const end of ["", "\n"]) {
				const prompt = `Restore filters: take up this step\n[outcome:restore-filters-a1b2c3 ${origin}]${end}`;
				expect(parseStepMarker(prompt)).toEqual({ step: "restore-filters-a1b2c3", origin });
			}
		}
	});

	test("starts nothing when it is quoted, followed by text or malformed", () => {
		for (const prompt of [
			"[outcome:restore-a1 https://example.test/app.git]\nWhy did this appear?",
			"Why did this appear?\n> [outcome:restore-a1 https://example.test/app.git]",
			"The log said:\n```\n[outcome:restore-a1 https://example.test/app.git]\n```",
			"Explain [outcome:restore-a1 https://example.test/app.git]",
			"Delete this:\n[outcome:restore-a1 https://example.test/app.git] please",
			"Take it\n[outcome:restore-a1]",
			"Take it\n[outcome:--anyway https://example.test/app.git]",
			"Take it\n[outcome:../../etc https://example.test/app.git]",
			"Build it.\n[outcome-build:restore-a1]",
		]) {
			expect(parseStepMarker(prompt)).toBeNull();
		}
	});
});

test("a computer that is not ready has the agent say why and stop", () => {
	const text = refusalText("restore-a1", ["lib: commit 0123456789ab is not on this computer.", "lib: push it."]);
	expect(text).toContain("could not be taken up on this computer");
	expect(text).toContain("- lib: commit 0123456789ab is not on this computer.\n- lib: push it.");
	expect(text).toContain("stop");
	expect(text).toContain("Do not work on the step");
});

test("a ready computer names the folder first, then gives the pack", () => {
	const text = takenText(
		"restore-a1",
		{ folder: "/w/app", repos: [{ name: "app", path: "/w/app" }, { name: "lib", path: "/w/lib" }] },
		"PACK",
	);
	const [first, second, third] = text.split("\n");
	expect(first.startsWith("Work in /w/app:")).toBe(true);
	expect(second).toBe("The step's other repositories here: lib in /w/lib.");
	expect(third).toBe("PACK");
	expect(takenText("restore-a1", { folder: null, repos: [] }, "PACK")).not.toContain("null");
});

test("the receiver distinguishes a local checkout from a transferred revision", () => {
	const receipt = takenText("audio-a1", {
		folder: "/w/service",
		repos: [{ name: "service", path: "/w/service" }, { name: "guest", path: "/w/guest" }],
		unrecorded: ["guest"],
	}, "PACK");
	expect(receipt).toContain("No source revision for guest.");
	expect(receipt).not.toContain("No source revision for service");
	expect(receipt.endsWith("\nPACK")).toBe(true);
});

test("a slow fetch sends the agent to wait rather than to start", () => {
	expect(waitingText("restore-a1")).toContain('call outcome_tree with action "wait_for_step"');
});
