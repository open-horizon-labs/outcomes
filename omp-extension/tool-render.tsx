/** @jsxImportSource @oh-my-pi/pi-tui */
/**
 * Native `@oh-my-pi/pi-tui` JSX renderers for the `outcome_tree` tool.
 *
 * Returning JSX nodes (instead of plain row objects) lets both the terminal UI
 * and Tern's native `omp` chat surface render Outcomes trees and step cards
 * directly inline in the conversation.
 */

export interface RenderOutcomeNode {
	id: string;
	title: string;
	parentId?: string | null;
	depth?: number;
	strategy?: string;
	tactic?: string;
	disposition?: string;
	status?: string;
	ohStage?: string;
	necessity?: string;
	parallelAssumption?: string;
	sufficiency?: string;
	invalidationSignal?: string;
	session?: {
		working?: boolean;
		hasLivePane?: boolean;
		peer?: string | null;
	};
	coherence?: {
		needsJudgment?: boolean;
		decisionPrompt?: string;
		pendingDecisions?: Array<{ id: string; title: string; question?: string }>;
		blocked?: boolean;
		stGaps?: string[];
		latestCheckpoint?: {
			openBlocker?: string;
			lastDecision?: string;
			nextStep?: string;
		} | null;
	};
}

export interface OutcomeToolArgs {
	action?: string;
	id?: string;
	title?: string;
	parentId?: string;
	strategy?: string;
	tactic?: string;
	stance?: string;
	text?: string;
	stage?: string;
	disposition?: string;
}

export interface OutcomeToolDetails {
	ok: boolean;
	action: string;
	targetId?: string;
	nodes?: RenderOutcomeNode[];
	outcome?: RenderOutcomeNode | null;
	ancestors?: RenderOutcomeNode[];
	children?: RenderOutcomeNode[];
	stage?: string;
	stance?: string;
	text?: string;
	error?: string;
}

export interface OutcomeToolResult {
	content?: Array<{ type: string; text?: string }>;
	details?: OutcomeToolDetails;
}

interface Span {
	t: string;
	s?: string;
}

const STAGE_LABEL: Record<string, string> = {
	aim: "Aim",
	"problem-space": "Problem",
	"problem-statement": "Problem",
	"problem-weave": "Problem",
	"solution-space": "Solution",
	execute: "Build",
	ship: "Ship",
};

function formatStage(stage?: string): string {
	if (!stage) return "";
	return STAGE_LABEL[stage] || stage;
}

function nodeGlyph(node: RenderOutcomeNode): { glyph: string; style: string } {
	const coh = node.coherence;
	if (node.status === "done") return { glyph: "✓", style: "success" };
	if (node.status === "archived") return { glyph: "□", style: "dim" };
	if (coh?.latestCheckpoint?.openBlocker || coh?.needsJudgment || coh?.blocked) {
		return { glyph: "!", style: "warning" };
	}
	if (node.session?.working) return { glyph: "●", style: "success" };
	if (node.disposition === "candidate") return { glyph: "◇", style: "warning" };
	if (node.status === "paused") return { glyph: "❚❚", style: "dim" };
	return { glyph: "○", style: "accent" };
}

function clip(text: string, max = 110): string {
	const oneLine = text.replace(/\s+/g, " ").trim();
	return oneLine.length > max ? `${oneLine.slice(0, max - 1)}…` : oneLine;
}

function extractText(result: OutcomeToolResult): string {
	const parts = result.content ?? [];
	return parts
		.map(p => (p.type === "text" && p.text ? p.text : ""))
		.filter(Boolean)
		.join("\n")
		.trim();
}

export function renderOutcomeCall(args: OutcomeToolArgs | undefined) {
	const action = args?.action || "list";
	const spans: Span[] = [
		{ t: "Outcomes", s: "toolTitle strong" },
		{ t: ` · ${action}`, s: "accent" },
	];
	if (args?.title) {
		spans.push({ t: ` “${clip(args.title, 64)}”`, s: "bold" });
		if (args.parentId || args.id) {
			spans.push({ t: ` under ${args.parentId || args.id}`, s: "dim" });
		}
	} else if (args?.id) {
		spans.push({ t: ` ${args.id}`, s: "dim" });
	}
	if (action === "stage" && args?.stage) {
		spans.push({ t: ` → ${formatStage(args.stage)}`, s: "bold" });
	} else if (action === "steer") {
		if (args?.stance) spans.push({ t: ` (${args.stance})`, s: "dim" });
		if (args?.text) spans.push({ t: ` “${clip(args.text, 64)}”` });
	}
	return <text spans={spans} />;
}

interface TreeRow {
	node: RenderOutcomeNode;
	prefix: string;
}

function buildTreeRows(nodes: RenderOutcomeNode[]): TreeRow[] {
	const byId = new Map<string, RenderOutcomeNode>();
	const byParent = new Map<string | null, RenderOutcomeNode[]>();
	for (const n of nodes) {
		byId.set(n.id, n);
	}
	for (const n of nodes) {
		const pid = n.parentId && byId.has(n.parentId) ? n.parentId : null;
		const list = byParent.get(pid) ?? [];
		list.push(n);
		byParent.set(pid, list);
	}

	const rows: TreeRow[] = [];
	const visited = new Set<string>();

	function walk(parentId: string | null, ancestorPrefix: string, isRootLevel: boolean) {
		const kids = byParent.get(parentId) ?? [];
		kids.forEach((node, idx) => {
			if (visited.has(node.id)) return;
			visited.add(node.id);
			const last = idx === kids.length - 1;
			const branch = isRootLevel ? "" : last ? "└─ " : "├─ ";
			rows.push({ node, prefix: ancestorPrefix + branch });
			const nextPrefix = isRootLevel ? "" : ancestorPrefix + (last ? "   " : "│  ");
			walk(node.id, nextPrefix, false);
		});
	}

	walk(null, "", true);
	for (const n of nodes) {
		if (!visited.has(n.id)) rows.push({ node: n, prefix: "" });
	}
	return rows;
}

function renderTree(nodes: RenderOutcomeNode[], expanded: boolean) {
	if (nodes.length === 0) {
		return <text spans={[{ t: "No steps on the tree yet.", s: "dim" }]} />;
	}
	const rows = buildTreeRows(nodes);
	const limit = expanded ? rows.length : 12;
	const shown = rows.slice(0, limit);
	const hidden = rows.length - shown.length;

	return (
		<col>
			{shown.map(({ node, prefix }) => {
				const { glyph, style } = nodeGlyph(node);
				const stage = formatStage(node.ohStage);
				const blocker = node.coherence?.latestCheckpoint?.openBlocker || node.coherence?.decisionPrompt;
				const spans: Span[] = [];
				if (prefix) spans.push({ t: prefix, s: "dim" });
				spans.push({ t: `${glyph} `, s: style });
				spans.push({ t: node.title, s: node.status === "done" ? "dim" : "bold" });
				if (stage && node.status !== "done") {
					spans.push({ t: `  ${stage}`, s: "accent" });
				}
				if (node.disposition === "candidate") {
					spans.push({ t: "  Proposed", s: "warning" });
				}
				if (node.session?.working) {
					spans.push({ t: "  working", s: "success" });
				}
				if (blocker) {
					spans.push({ t: `  · ${clip(blocker, 60)}`, s: "warning" });
				}
				return (
					<col>
						<text spans={spans} />
						{expanded && node.strategy ? (
							<text
								spans={[
									{ t: `${prefix ? prefix.replace(/[├└]─ /, "│  ") : "  "}  `, s: "dim" },
									{ t: clip(node.strategy, 110), s: "dim" },
								]}
							/>
						) : null}
					</col>
				);
			})}
			{hidden > 0 ? (
				<text spans={[{ t: `… +${hidden} more step${hidden === 1 ? "" : "s"} (expand to view all)`, s: "dim" }]} />
			) : null}
		</col>
	);
}

function renderStepCard(
	details: OutcomeToolDetails,
	expanded: boolean,
) {
	const node = details.outcome;
	const action = details.action;
	const lines: Span[][] = [];

	if (details.ancestors && details.ancestors.length > 0) {
		const trail = details.ancestors.map(a => a.title).join(" › ");
		lines.push([{ t: trail, s: "dim" }]);
	}

	if (node) {
		const { glyph, style } = nodeGlyph(node);
		const stage = formatStage(details.stage || node.ohStage);
		const head: Span[] = [
			{ t: `${glyph} `, s: style },
			{ t: node.title, s: "bold" },
		];
		if (stage) head.push({ t: `  · ${stage}`, s: "accent" });
		if (node.disposition === "candidate") {
			head.push({ t: "  · Proposed", s: "warning" });
		} else if (node.status && node.status !== "active") {
			head.push({ t: `  · ${node.status}`, s: node.status === "done" ? "success" : "dim" });
		}
		lines.push(head);

		if (action === "steer" && details.text) {
			lines.push([
				{ t: `${details.stance || "steer"}: `, s: "accent" },
				{ t: clip(details.text, expanded ? 300 : 120) },
			]);
		}
		if (node.strategy) {
			lines.push([
				{ t: "Goal: ", s: "dim" },
				{ t: clip(node.strategy, expanded ? 300 : 120) },
			]);
		}
		if (node.tactic) {
			lines.push([
				{ t: "Approach: ", s: "dim" },
				{ t: clip(node.tactic, expanded ? 300 : 120) },
			]);
		}
		const blocker = node.coherence?.latestCheckpoint?.openBlocker || node.coherence?.decisionPrompt;
		if (blocker) {
			lines.push([
				{ t: "Decision needed: ", s: "warning" },
				{ t: clip(blocker, 140), s: "warning" },
			]);
		}
		if (expanded) {
			if (node.necessity) {
				lines.push([{ t: "Why needed: ", s: "dim" }, { t: clip(node.necessity, 220) }]);
			}
			if (node.parallelAssumption) {
				lines.push([{ t: "Why this way: ", s: "dim" }, { t: clip(node.parallelAssumption, 220) }]);
			}
			if (node.sufficiency) {
				lines.push([{ t: "Covers goal: ", s: "dim" }, { t: clip(node.sufficiency, 220) }]);
			}
			if (node.invalidationSignal) {
				lines.push([{ t: "Stop if: ", s: "dim" }, { t: clip(node.invalidationSignal, 220) }]);
			}
		}
	} else {
		const summary: Span[] = [{ t: "✓ ", s: "success" }];
		if (action === "stage" && details.stage) {
			summary.push({ t: `${details.targetId || "step"} → ${formatStage(details.stage)}`, s: "bold" });
		} else if (action === "steer" && details.text) {
			summary.push({ t: `${details.stance || "steer"}: `, s: "accent" });
			summary.push({ t: clip(details.text, 120) });
		} else if (action === "done") {
			summary.push({ t: `Marked ${details.targetId || "step"} done`, s: "bold" });
		} else if (action === "archive") {
			summary.push({ t: `Archived ${details.targetId || "step"}`, s: "dim" });
		} else if (action === "bind") {
			summary.push({ t: `Bound session to ${details.targetId || "step"}`, s: "bold" });
		} else {
			summary.push({ t: details.targetId || action, s: "bold" });
		}
		lines.push(summary);
	}

	if (details.children && details.children.length > 0) {
		const cap = expanded ? details.children.length : 6;
		const shownKids = details.children.slice(0, cap);
		lines.push([{ t: `Sub-steps (${details.children.length}):`, s: "dim" }]);
		shownKids.forEach((child, idx) => {
			const { glyph, style } = nodeGlyph(child);
			const branch = idx === shownKids.length - 1 && details.children!.length <= cap ? "└─ " : "├─ ";
			const spans: Span[] = [
				{ t: branch, s: "dim" },
				{ t: `${glyph} `, s: style },
				{ t: child.title, s: child.status === "done" ? "dim" : undefined },
			];
			const cStage = formatStage(child.ohStage);
			if (cStage && child.status !== "done") spans.push({ t: `  ${cStage}`, s: "accent" });
			if (child.disposition === "candidate") spans.push({ t: "  Proposed", s: "warning" });
			lines.push(spans);
		});
		if (details.children.length > cap) {
			lines.push([{ t: `… +${details.children.length - cap} more`, s: "dim" }]);
		}
	}

	return (
		<col>
			{lines.map(spans => (
				<text spans={spans} />
			))}
		</col>
	);
}

export function renderOutcomeResult(
	result: OutcomeToolResult,
	options?: { expanded?: boolean },
) {
	const expanded = Boolean(options?.expanded);
	const details = result.details;

	if (!details || (details.ok && details.action === "board")) {
		const raw = extractText(result);
		if (!raw) return undefined;
		const lines = raw.split("\n");
		const shown = expanded ? lines : lines.slice(0, 8);
		return (
			<col>
				{shown.map(line => (
					<text spans={[{ t: line }]} />
				))}
				{!expanded && lines.length > shown.length ? (
					<text spans={[{ t: `… +${lines.length - shown.length} more lines`, s: "dim" }]} />
				) : null}
			</col>
		);
	}

	if (!details.ok) {
		const msg = details.error || extractText(result) || "Outcome command failed";
		return <text spans={[{ t: "✗ ", s: "error" }, { t: clip(msg, expanded ? 400 : 140), s: "error" }]} />;
	}

	if (details.action === "list" && Array.isArray(details.nodes)) {
		return renderTree(details.nodes, expanded);
	}

	return renderStepCard(details, expanded);
}
