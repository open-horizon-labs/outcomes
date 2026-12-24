"""A step keeps references; what each one says now is asked of the system that owns it."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from outcomes_core import public, refs  # noqa: E402
from outcomes_core.project import adopt_machine_store, preview, share, start  # noqa: E402
from outcomes_core.store import OutcomeStore, ValidationError  # noqa: E402
from outcomes_core.treemerge import merge_store  # noqa: E402

CLI = ROOT / "cli" / "outcomes.py"
REPO = [{"name": "app", "origin": "git@github.com:Acme/App.git", "role": "primary"}]


def git(where: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True, text=True).stdout.strip()


def identify(repo: Path) -> None:
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")


def as_written_before(store: OutcomeStore, step: str, *keys: str) -> None:
    """The step as the previous release wrote it: concept keys in `conceptRefs`."""
    path = store.root / "nodes" / f"{step}.json"
    node = json.loads(path.read_text(encoding="utf-8"))
    node.pop("refs", None)
    node["conceptRefs"] = list(keys)
    path.write_text(json.dumps(node, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    git(store.root, "add", "-A")
    git(store.root, "commit", "-q", "--allow-empty", "-m", "written by the previous release")


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = OutcomeStore(self.root / "store")

    def step(self, title: str, **fields: object) -> str:
        return self.store.create_outcome(title, **fields)["outcome"]["id"]


class Recording(Case):
    def test_every_spelling_of_an_issue_is_one_reference(self) -> None:
        step = self.step("Sleep", repos=REPO)
        for spelling in ("Acme/App#12", "https://github.com/acme/app/issues/12#issuecomment-4", "#12"):
            self.assertEqual(refs.add(self.store, step, [spelling]), ["issue:acme/app#12"], spelling)

    def test_a_malformed_reference_is_refused_and_nothing_is_recorded(self) -> None:
        step = self.step("Sleep")
        for bad in ("acme/app", "acme/app#0", "#12", "https://github.com/acme/app/pull/3", "outcomes", "chat:a b",
                    "concept:"):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                refs.add(self.store, step, ["concept:good", bad])
        self.assertEqual(self.store.get_node(step)["refs"], [])

    def test_issues_and_steps_are_many_to_many(self) -> None:
        one, two = self.step("Sleep"), self.step("Wake")
        refs.add(self.store, one, ["acme/app#1", "acme/app#2"])
        refs.add(self.store, two, ["acme/app#1"])
        self.assertEqual(self.store.get_node(one)["refs"], ["issue:acme/app#1", "issue:acme/app#2"])
        self.assertEqual({n["id"] for n in refs.steps_for(self.store, "Acme/App#1")}, {one, two})
        refs.remove(self.store, one, ["acme/app#1"])
        self.assertEqual([n["id"] for n in refs.steps_for(self.store, "acme/app#1")], [two])

    def test_removing_what_is_not_there_says_so(self) -> None:
        step = self.step("Sleep")
        refs.add(self.store, step, ["chat:abc"])
        with self.assertRaises(ValidationError):
            refs.remove(self.store, step, ["chat:abc", "chat:abd"])
        self.assertEqual(self.store.get_node(step)["refs"], ["chat:abc"])


class OldTrees(Case):
    def test_opening_an_old_tree_keeps_its_concepts_and_the_brief_finds_them(self) -> None:
        step = self.step("Sleep")
        as_written_before(self.store, step, "sleep", "laptop")
        reopened = OutcomeStore(self.store.root)
        node = reopened.get_node(step)
        self.assertEqual(node["refs"], ["concept:laptop", "concept:sleep"])
        self.assertNotIn("conceptRefs", node)
        self.assertEqual(git(self.store.root, "status", "--porcelain"), "")
        tool = self.root / "wm-here"
        tool.write_text('#!/bin/sh\necho "## asked: $*"\n', encoding="utf-8")
        tool.chmod(0o755)
        done = subprocess.run([sys.executable, str(CLI), "--store", str(self.store.root), "pack", step],
                              capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "HOME": str(self.root),
                                                                   "OUTCOMES_WM_HERE": str(tool)})
        self.assertIn("asked: brief laptop sleep", done.stdout, done.stderr)

    def test_a_removed_reference_does_not_come_back_from_a_copy_not_yet_upgraded(self) -> None:
        step = self.step("Sleep")
        as_written_before(self.store, step, "a", "b")
        identify(self.store.root)
        other = self.root / "other"
        subprocess.run(["git", "clone", "-q", str(self.store.root), str(other)], check=True)
        identify(other)
        here = OutcomeStore(self.store.root)
        refs.remove(here, step, ["concept:b"])
        # The other machine still runs the previous release and adds a concept.
        path = other / "nodes" / f"{step}.json"
        node = json.loads(path.read_text(encoding="utf-8"))
        node["conceptRefs"] = ["a", "b", "c"]
        path.write_text(json.dumps(node), encoding="utf-8")
        git(other, "commit", "-qam", "added c")
        git(here.root, "fetch", "-q", str(other), "HEAD")
        merge_store(here, "FETCH_HEAD", "the other machine")
        merged = here.get_node(step)
        self.assertEqual(merged["refs"], ["concept:a", "concept:c"])
        self.assertNotIn("conceptRefs", merged)

    def test_an_old_machine_tree_can_still_be_taken_into_a_repository(self) -> None:
        step = self.step("Sleep")
        as_written_before(self.store, step, "sleep")
        repo = self.root / "app"
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        identify(repo)
        git(repo, "commit", "-q", "--allow-empty", "-m", "code")
        _, tree = adopt_machine_store(repo, self.store.root, home=self.root / "home")
        self.assertEqual(OutcomeStore(tree).get_node(step)["refs"], ["concept:sleep"])


class Publishing(Case):
    def test_readers_get_the_references_and_the_preview_prints_a_new_one(self) -> None:
        remote, repo, home = self.root / "remote.git", self.root / "app", self.root / "home"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        identify(repo)
        git(repo, "commit", "-q", "--allow-empty", "-m", "code")
        git(repo, "remote", "add", "origin", str(remote))
        _, tree = start(repo, home=home)
        store = OutcomeStore(tree)
        step = store.create_outcome("Sleep")["outcome"]["id"]
        refs.add(store, step, ["concept:sleep"])
        share(tree, publish=True)
        refs.add(store, step, ["acme/app#7"])
        shown = preview(tree)
        self.assertIn("issue:acme/app#7", shown)
        self.assertNotIn("concept:sleep", shown)  # readers already have it
        share(tree)
        published = json.loads(git(remote, "show", f"refs/outcomes/tree:nodes/{step}.json"))
        self.assertEqual(published["refs"], ["concept:sleep", "issue:acme/app#7"])

    def test_concepts_an_older_release_published_are_not_dropped(self) -> None:
        old = json.dumps({"id": "s", "title": "Step", "conceptRefs": ["sleep"]}).encode()
        self.assertEqual(json.loads(public.public_file("nodes/s.json", old))["refs"], ["concept:sleep"])


if __name__ == "__main__":
    unittest.main()
