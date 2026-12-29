"""`outcomes chat-links` finds a chat's steps across every tree known on this computer."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from outcomes_core import refs  # noqa: E402
from outcomes_core.project import start  # noqa: E402
from outcomes_core.store import OutcomeStore  # noqa: E402

CLI = Path(__file__).resolve().parent.parent / "cli" / "outcomes.py"
ENV = {
    **{k: v for k, v in os.environ.items() if not k.startswith("OUTCOMES_")},
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
}
CHAT = "0123456789ab"


class ChatLinks(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()

    def project(self, name: str):
        repo = self.root / name
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, env=ENV)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", "first"], check=True, env=ENV)
        _, tree = start(repo, home=self.home)
        return repo, OutcomeStore(tree)

    def step(self, store: OutcomeStore, title: str, chat: str = "", **fields: object) -> str:
        step = store.create_outcome(title, **fields)["outcome"]["id"]
        if chat:
            refs.add(store, step, [f"chat:{chat}"])
        return step

    def cli(self, *args: str, **extra: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(CLI), *args], cwd=self.root, capture_output=True, text=True,
                              env={**ENV, **extra, "HOME": str(self.home)})

    def trees(self, *args: str, **extra: str) -> dict:
        done = self.cli(*args, "--json", "chat-links", CHAT, **extra) if args else self.cli("--json", "chat-links", CHAT, **extra)
        self.assertEqual(done.returncode, 0, done.stderr)
        return {tree["name"]: tree for tree in json.loads(done.stdout)["trees"]}

    def test_a_computer_with_no_trees_has_no_links_and_gains_no_tree(self) -> None:
        self.assertEqual(self.trees(), {})
        self.assertEqual(list(self.home.iterdir()), [])

    def test_an_unlinked_chat_still_lists_every_known_tree(self) -> None:
        _, app = self.project("app")
        self.step(app, "Someone else's", chat="ffffffffffff")
        machine = OutcomeStore(self.home / ".outcomes" / "store")
        found = self.trees()
        self.assertEqual({name: (t["steps"], t["computer"]) for name, t in found.items()},
                         {"app": ([], False), "this computer": ([], True)})
        self.assertEqual(found["this computer"]["path"], str(machine.root))
        self.assertFalse(found["this computer"]["repository"])

    def test_every_open_or_finished_step_is_offered_and_archived_ones_are_not(self) -> None:
        _, app = self.project("app")
        active = self.step(app, "Now", chat=CHAT)
        app.set_oh_stage(active, "execute")
        done = self.step(app, "Before", chat=CHAT, status="done")
        self.step(app, "Dropped", chat=CHAT, status="archived")
        self.step(app, "Unrelated")
        steps = {s["id"]: s for s in self.trees()["app"]["steps"]}
        self.assertEqual(set(steps), {active, done})
        self.assertEqual(steps[active], {"id": active, "title": "Now", "status": "active", "stage": "execute"})
        self.assertEqual(steps[done]["status"], "done")

    def test_links_in_two_projects_are_both_returned_with_a_way_back_to_each(self) -> None:
        wanted = {}
        for name in ("app", "lib"):
            repo, store = self.project(name)
            wanted[name] = (repo, store, self.step(store, "Same title", chat=CHAT))
        # The machine tree taken over by a project is that one tree, listed once.
        (self.home / ".outcomes" / "store").symlink_to(wanted["app"][1].root)
        found = self.trees()
        self.assertEqual(sorted(found), ["app", "lib"])
        for name, (repo, store, step) in wanted.items():
            tree = found[name]
            self.assertTrue(tree["repository"])
            self.assertEqual([s["id"] for s in tree["steps"]], [step])
            self.assertEqual((tree["path"], tree["folder"], tree["computer"]),
                             (str(store.root), str(repo), name == "app"))
            self.assertEqual(tree["key"], hashlib.sha256(str(store.root).encode()).hexdigest())
            where = json.loads(self.cli("--json", "project", "where", tree["folder"]).stdout)
            self.assertEqual(where["path"], tree["path"])

    def test_a_named_tree_is_the_only_one_asked(self) -> None:
        _, app = self.project("app")
        _, lib = self.project("lib")
        self.step(app, "In app", chat=CHAT)
        self.assertEqual(list(self.trees(OUTCOMES_STORE=str(app.root))), ["app"])
        self.assertEqual(list(self.trees("--store", str(lib.root), OUTCOMES_STORE=str(app.root))), ["lib"])

    def test_a_tree_that_cannot_be_read_is_a_failure_and_not_an_absent_link(self) -> None:
        _, app = self.project("app")
        step = self.step(app, "Linked", chat=CHAT)
        (app.root / "nodes" / f"{step}.json").write_text("{", encoding="utf-8")
        for args in ((), ("--store", str(self.root / "nowhere"))):
            done = self.cli(*args, "--json", "chat-links", CHAT)
            self.assertEqual((done.returncode, done.stdout), (1, ""), done.stderr)
        self.assertFalse((self.root / "nowhere").exists())

    def test_only_a_chat_id_is_looked_up(self) -> None:
        for bad in ("0123456789AB", "0123", "concept:x"):
            self.assertEqual(self.cli("chat-links", bad).returncode, 1, bad)


if __name__ == "__main__":
    unittest.main()
