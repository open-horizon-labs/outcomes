"""A step's whole story in one document (outcomes_core.record and `outcomes record`)."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from outcomes_core import OutcomeStore, SessionRegistry, WorktreeRegistry
from outcomes_core import record

CLI = Path(__file__).resolve().parents[1] / "cli" / "outcomes.py"


class RecordTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = OutcomeStore(self.root / "store", git_commit=False)
        self.step = self.store.create_outcome("Open the notes", strategy="Open the notes")["outcome"]["id"]

    def doc(self, files=()) -> str:
        return record.render_record(self.store, self.step, files)

    def test_a_step_with_only_a_title_has_no_empty_headings(self) -> None:
        md = self.doc()
        self.assertTrue(md.startswith("# Open the notes\n"))
        headings = [i for i, line in enumerate(md.splitlines()) if line.startswith("#")]
        lines = md.splitlines()
        for i in headings:
            following = [ln for ln in lines[i + 1:] if ln.strip()]
            self.assertTrue(following and not following[0].startswith("#"), f"empty heading: {lines[i]}")
        self.assertIn("No `.oh` notes were found", md)
        self.assertNotIn("## The story", md)
        self.assertNotIn("## Challenges", md)

    def test_notes_come_oldest_first_and_a_steer_reads_as_the_users_decision(self) -> None:
        self.store.capture_or_steer(self.step, "note", "first thing", source="tern")
        self.store.capture_or_steer(self.step, "steer", "Use the cache folder", source="tern")
        self.store.capture_or_steer(self.step, "note", "agent found a file", source="omp-agent")
        # Notes are kept in the order written; the document sorts by date, so make dates differ.
        node = self.store.get_node(self.step)
        for i, n in enumerate(node["notes"]):
            n["at"] = f"2026-01-0{i + 1}T10:00:00Z"
        node["notes"].reverse()
        path = self.store._node_path(self.step)
        path.write_text(json.dumps(node), encoding="utf-8")

        md = self.doc()
        order = [md.index(t) for t in ("first thing", "Use the cache folder", "agent found a file")]
        self.assertEqual(order, sorted(order))
        self.assertIn("2026-01-02 10:00 UTC · from the pane · **You decided:** Use the cache folder", md)
        self.assertIn("from the agent · **Note:** agent found a file", md)

    def test_a_recorded_dissent_verdict_is_listed_under_challenges(self) -> None:
        self.store.record_adversarial_check(self.step, "dissent", verdict="holds", summary="The cache may be wiped.")
        md = self.doc()
        challenges = md.split("## Challenges", 1)[1]
        self.assertIn("**Dissent**", challenges)
        self.assertIn("Verdict: holds.", challenges)
        self.assertIn("The cache may be wiped.", challenges)

    def test_set_aside_sub_steps_show_the_decision_in_plain_language(self) -> None:
        kid = self.store.create_outcome("Edit the tree back", parent_id=self.step)["outcome"]["id"]
        self.store.edit_step(kid, disposition="rejected")
        self.store.capture_or_steer(kid, "steer", "Out of scope for this step", source="tern")
        later = self.store.create_outcome("Revisit the cache", parent_id=self.step)["outcome"]["id"]
        self.store.edit_step(later, disposition="deferred")
        md = self.doc().split("## Sub-steps", 1)[1]
        self.assertIn("**Edit the tree back**: not chosen", md)
        self.assertIn("Why: Out of scope for this step", md)
        self.assertIn("**Revisit the cache**: for later", md)

    def test_oh_files_from_session_and_worktree_folders_come_in_full_newest_first(self) -> None:
        work = self.root / "work"
        tree = self.root / "wt"
        (work / ".oh").mkdir(parents=True)
        (tree / ".oh").mkdir(parents=True)
        old = work / ".oh" / "aim.md"
        new = tree / ".oh" / "review.md"
        old.write_text("# Aim\nline one\nline two\n", encoding="utf-8")
        new.write_text("# Review\nall of it\n", encoding="utf-8")
        os.utime(old, (1_700_000_000, 1_700_000_000))
        os.utime(new, (1_800_000_000, 1_800_000_000))
        sessions = SessionRegistry(self.root / "sessions.json")
        sessions.record(self.step, session_id="s1", cwd=str(work))
        worktrees = WorktreeRegistry(self.root / "worktrees.json")
        worktrees.bind(self.step, "h", "repo", tree)
        folders = [e["cwd"] for e in sessions.for_outcome(self.step)] + worktrees.outcome_paths(self.step, "h")

        md = self.doc(record.session_note_files(folders))
        # Whole text, with the file's own headings nested under its entry.
        self.assertIn("\n#### Aim\nline one\nline two\n", md)
        self.assertIn("\n#### Review\nall of it\n", md)
        self.assertLess(md.index("### review.md"), md.index("### aim.md"))
        self.assertIn(f"Folder: {work / '.oh'}.", md)
        self.assertNotIn("No `.oh` notes were found", md)

    def test_write_puts_the_file_outside_the_trees_folder(self) -> None:
        cache = self.root / "cache"
        env = {k: v for k, v in os.environ.items() if k != "XDG_CACHE_HOME"}
        env.update(
            OUTCOMES_STORE=str(self.store.root),
            OUTCOMES_SESSIONS=str(self.root / "sessions.json"),
            OUTCOMES_REGISTRY=str(self.root / "worktrees.json"),
            XDG_CACHE_HOME=str(cache),
        )

        def run(*args: str, ok: bool = True) -> str:
            res = subprocess.run(["python3", str(CLI), *args], capture_output=True, text=True, env=env)
            self.assertEqual(res.returncode == 0, ok, res.stderr or res.stdout)
            return res.stdout if ok else res.stderr

        printed = run("record", self.step, "--write").strip()
        path = Path(printed)
        self.assertEqual(path, cache.resolve() / "outcomes" / "records" / f"{self.step}.md")
        self.assertNotIn(self.store.root, path.parents)
        self.assertTrue(path.read_text(encoding="utf-8").startswith("# Open the notes"))

        data = json.loads(run("--json", "record", self.step, "--write"))
        self.assertEqual(data["path"], printed)
        self.assertEqual(data["markdown"], path.read_text(encoding="utf-8"))

        # A cache folder inside the tree would be committed with it: refuse.
        env["XDG_CACHE_HOME"] = str(self.store.root / "cache")
        self.assertIn("inside the tree", run("record", self.step, "--write", ok=False))
        self.assertFalse((self.store.root / "cache").exists())


if __name__ == "__main__":
    unittest.main()
