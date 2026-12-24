"""A step's state of play, and taking the step up on another computer.

Each computer is its own home folder with its own clones; the only thing they share is
the bare repositories that stand in for the remote.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any, Dict, Tuple
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from outcomes_core import stateofplay  # noqa: E402
from outcomes_core.hydration import WorktreeRegistry  # noqa: E402
from outcomes_core.project import share, start  # noqa: E402
from outcomes_core.store import OutcomeStore  # noqa: E402

CLI = ROOT / "cli" / "outcomes.py"
APP = "https://example.test/app.git"  # the project: its code and its outcomes
LIB = "https://example.test/lib.git"  # a second repository the step works in


class Computer:
    def __init__(self, root: Path, name: str) -> None:
        self.name = name
        self.home = root / name
        self.src = self.home / "src"
        self.src.mkdir(parents=True)
        config = self.home / ".gitconfig"
        # The published address is a real-looking one; git reads the bare repository beside us.
        config.write_text(f'[user]\n\tname = t\n\temail = t@example.com\n[url "{root}/"]\n\tinsteadOf = https://example.test/\n',
                          encoding="utf-8")
        inherited = {k: v for k, v in os.environ.items() if not k.startswith(("OUTCOMES_", "GIT_", "TERN_"))}
        self.env = {**inherited, "HOME": str(self.home), "GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1",
                    "OUTCOMES_HOST_ID": f"host-{name}", "OUTCOMES_REPOS_ROOT": str(self.src), "OUTCOMES_SKIP_TERN": "1"}

    def git(self, repo: Path, *args: str) -> str:
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                              env=self.env).stdout.strip()

    def clone(self, url: str, name: str) -> Path:
        self.git(self.src, "clone", "-q", url, name)
        return self.src / name

    def run(self, *args: str, cwd: Path, **env: str) -> "subprocess.CompletedProcess[str]":
        return subprocess.run([sys.executable, str(CLI), *args], cwd=cwd, env={**self.env, **env},
                              capture_output=True, text=True, check=False)

    def ok(self, *args: str, cwd: Path) -> str:
        res = self.run(*args, cwd=cwd)
        if res.returncode:
            raise AssertionError(f"outcomes {' '.join(args)} on {self.name}: {res.stdout}{res.stderr}")
        return res.stdout

    def take(self, step: str, *extra: str, cwd: Path) -> Tuple[int, Dict[str, Any]]:
        res = self.run("--json", "take", step, *extra, cwd=cwd)
        try:
            return res.returncode, json.loads(res.stdout)
        except ValueError:
            raise AssertionError(f"take on {self.name}: {res.stdout}{res.stderr}") from None

    def commit(self, checkout: Path, name: str) -> str:
        (checkout / name).write_text(name, encoding="utf-8")
        self.git(checkout, "add", "-A")
        self.git(checkout, "commit", "-q", "-m", name)
        return self.git(checkout, "rev-parse", "HEAD")


class TwoComputers(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        for bare in ("app", "lib"):
            subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.root / f"{bare}.git")], check=True)
        self.one = Computer(self.root, "one")
        self.app = self.one.clone(APP, "app")
        lib = self.one.clone(LIB, "lib")
        for repo in (self.app, lib):
            self.one.commit(repo, "first")
            self.one.git(repo, "push", "-q", "origin", "HEAD:main")
        self.one.ok("project", "init", cwd=self.app)
        self.step = json.loads(self.one.ok("--json", "add", "Filters restore", "--repo", f"lib:{LIB}", cwd=self.app))["outcome"]["id"]
        self.branch = f"outcome/{self.step}"
        code, taken = self.one.take(self.step, cwd=self.app)
        self.assertEqual(code, 0, taken)
        self.work = Path(taken["folder"])

    # -- helpers --------------------------------------------------------------------

    def leave(self, file: str, *, push_branch: bool = True) -> str:
        """Machine one commits, says where the work stands, and publishes the tree."""
        commit = self.one.commit(self.work, file)
        if push_branch:
            self.one.git(self.work, "push", "-q", "origin", self.branch)
        self.one.ok("state", self.step, "--stands", f"{file} done", "--next", "carry on", cwd=self.app)
        self.one.ok("project", "push", "--publish", cwd=self.app)
        return commit

    def second(self) -> Tuple[Computer, Path]:
        two = Computer(self.root, "two")
        app = two.clone(APP, "app")
        two.ok("project", "init", cwd=app)
        return two, app

    def unplug(self) -> None:
        for bare in ("app", "lib"):
            (self.root / f"{bare}.git").rename(self.root / f"{bare}.away")

    # -- taking a step up -------------------------------------------------------------

    def test_a_computer_that_never_saw_the_repository_ends_at_the_recorded_commit(self) -> None:
        commit = self.leave("work")
        two, app = self.second()
        self.assertFalse((two.src / "lib").exists())
        code, taken = two.take(self.step, cwd=app)
        self.assertEqual((code, taken["ok"], taken["tree"], taken["problems"]), (0, True, "current", []), taken)
        checkout = two.home / ".outcomes" / "worktrees" / self.step / "lib"
        self.assertEqual(taken["folder"], str(checkout))
        self.assertEqual(taken["repos"], [{"name": "lib", "path": str(checkout), "branch": self.branch,
                                           "commit": commit, "state": "ready"}])
        self.assertEqual(two.git(checkout, "rev-parse", "HEAD"), commit)
        self.assertEqual(two.git(checkout, "symbolic-ref", "--short", "HEAD"), self.branch)
        self.assertEqual(two.git(checkout, "rev-parse", "--abbrev-ref", "@{upstream}"), f"origin/{self.branch}")

        # The next statement moves the same checkout forward.
        later = self.leave("more")
        code, taken = two.take(self.step, cwd=app)
        self.assertEqual((code, taken["repos"][0]["state"]), (0, "ready"), taken)
        self.assertEqual(two.git(checkout, "rev-parse", "HEAD"), later)

    def test_a_commit_that_was_never_pushed_is_named_and_nothing_is_made_from_head(self) -> None:
        (self.work / "scratch").write_text("not committed", encoding="utf-8")
        commit = self.one.commit(self.work, "unpushed")
        (self.work / "more").write_text("not committed", encoding="utf-8")
        said = self.one.ok("state", self.step, "--stands", "half", "--next", "finish", cwd=self.app)
        self.assertIn("uncommitted changes", said)
        self.assertIn(f"commit {commit[:12]} is not on the remote", said)
        self.one.ok("project", "push", "--publish", cwd=self.app)

        two, app = self.second()
        code, taken = two.take(self.step, cwd=app)
        self.assertEqual((code, taken["ok"], taken["repos"][0]["state"], taken["folder"]), (3, False, "missing-commit", None), taken)
        self.assertIn(commit[:12], taken["problems"][0])
        self.assertIn(f"git push origin {self.branch}", taken["problems"][0])
        self.assertFalse((two.home / ".outcomes" / "worktrees" / self.step / "lib").exists())
        self.assertEqual(two.git(two.src / "lib", "branch", "--list", self.branch), "")

        # A launch opens nothing and says why; `--anyway` starts without making the branch either.
        refused = two.run("launch", self.step, "--new", "--dry-run", cwd=app)
        self.assertEqual(refused.returncode, 3, refused.stdout)
        self.assertIn(commit[:12], refused.stderr)
        forced = two.run("launch", self.step, "--new", "--dry-run", "--anyway", cwd=app)
        self.assertEqual(forced.returncode, 0, forced.stderr)
        env = json.loads(forced.stdout)["env"]
        pack = two.run("pack", self.step, cwd=app, **env).stdout
        self.assertLess(pack.index(commit[:12]), pack.index("# Context pack:"))
        self.assertEqual(two.git(two.src / "lib", "branch", "--list", self.branch), "")

        # Once it is pushed, the same computer gets there, detached folder and all.
        self.one.git(self.work, "push", "-q", "origin", self.branch)
        code, taken = two.take(self.step, cwd=app)
        self.assertEqual((code, taken["repos"][0]["state"]), (0, "ready"), taken)
        self.assertEqual(two.git(Path(taken["folder"]), "symbolic-ref", "--short", "HEAD"), self.branch)
        self.assertEqual(two.git(Path(taken["folder"]), "rev-parse", "HEAD"), commit)

    def test_local_work_beyond_the_recorded_commit_is_fine_and_left_alone(self) -> None:
        commit = self.leave("work")
        two, app = self.second()
        checkout = Path(two.take(self.step, cwd=app)[1]["folder"])
        self.assertNotIn("not at the recorded commit", two.ok("pack", self.step, cwd=app))
        mine = two.commit(checkout, "mine")
        (checkout / "draft").write_text("unsaved", encoding="utf-8")
        code, taken = two.take(self.step, cwd=app)
        self.assertEqual((code, taken["ok"], taken["repos"][0]["state"]), (0, True, "ahead"), taken)
        self.assertEqual(two.git(checkout, "rev-parse", "HEAD"), mine)
        self.assertEqual((checkout / "draft").read_text(encoding="utf-8"), "unsaved")
        pack = two.ok("pack", self.step, cwd=app)
        # The section belongs to the current step: nothing else comes between them.
        before, section = pack.split("## State of play\n")
        self.assertIn("(CURRENT STEP)", before.rsplit("\n## ", 1)[-1])
        section = section.split("\n## ")[0]
        self.assertIn(f"not at the recorded commit: lib is at {mine[:12]}, past it", section)
        for line in ("**Where it stands:** work done", "**Next:** carry on", "**Recorded:** just now",
                     f"`lib` on `{self.branch}` at `{commit[:12]}`"):
            self.assertIn(line, section)
        self.assertNotIn(commit, section)

    def test_work_that_went_two_ways_is_reported_and_the_branch_is_not_touched(self) -> None:
        self.leave("work")
        two, app = self.second()
        checkout = Path(two.take(self.step, cwd=app)[1]["folder"])
        mine = two.commit(checkout, "mine")
        self.leave("theirs")
        code, taken = two.take(self.step, cwd=app)
        self.assertEqual((code, taken["ok"], taken["repos"][0]["state"]), (3, False, "diverged"), taken)
        self.assertIn("different ways", taken["problems"][0])
        self.assertEqual(two.git(checkout, "rev-parse", "HEAD"), mine)
        self.assertEqual(two.git(two.src / "lib", "rev-parse", self.branch), mine)

    def test_a_remote_out_of_reach_is_said_and_nothing_is_called_current(self) -> None:
        self.leave("work")
        plain = json.loads(self.one.ok("--json", "add", "No statement yet", "--repo", f"lib:{LIB}", cwd=self.app))["outcome"]["id"]
        self.one.ok("project", "push", cwd=self.app)
        two, app = self.second()
        self.assertEqual(two.take(self.step, cwd=app)[0], 0)
        self.unplug()
        code, taken = two.take(self.step, cwd=app)
        self.assertEqual((code, taken["ok"], taken["tree"]), (3, False, "unreachable"), taken)
        self.assertIn("could not be reached", " ".join(taken["problems"]))
        # A step with nothing recorded still opens, but is not called current either.
        code, taken = two.take(plain, cwd=app)
        self.assertEqual((code, taken["tree"]), (0, "unreachable"), taken)
        self.assertIn("could not be reached", two.run("take", plain, cwd=app).stdout)

    def test_what_is_published_names_no_computer_folder_or_session(self) -> None:
        self.one.ok("session-record", self.step, "--session-id", "session-private-1", "--cwd", str(self.work), cwd=self.app)
        commit = self.leave("work")
        published = self.one.git(self.root / "app.git", "show", f"refs/outcomes/tree:nodes/{self.step}.json")
        state = json.loads(published)["stateOfPlay"]
        self.assertEqual(state["work"], [{"repo": "lib", "branch": self.branch, "commit": commit}])
        for private in ("host-one", str(self.root), "session-private-1"):
            self.assertNotIn(private, published)

    def test_one_repository_that_cannot_be_had_stops_the_launch_but_not_the_others(self) -> None:
        step = json.loads(self.one.ok("--json", "add", "Two repositories", "--repo", "ghost", "--repo", f"lib:{LIB}",
                                      cwd=self.app))["outcome"]["id"]
        refused = self.one.run("launch", step, "--new", "--dry-run", cwd=self.app)
        self.assertEqual(refused.returncode, 3, refused.stdout)
        self.assertIn("ghost: this computer has no checkout of it", refused.stderr)
        lib = self.one.home / ".outcomes" / "worktrees" / step / "lib"
        self.assertTrue((lib / ".git").exists())

        forced = self.one.run("launch", step, "--new", "--dry-run", "--anyway", cwd=self.app)
        self.assertEqual(forced.returncode, 0, forced.stderr)
        info = json.loads(forced.stdout)
        self.assertEqual(info["cwd"], str(lib))
        self.assertIn(f"ghost could not be checked out here, so the agent starts in {lib} instead.", info["warnings"])

    def test_a_fallback_folder_is_named(self) -> None:
        step = json.loads(self.one.ok("--json", "add", "No code", "--repo", "ghost", cwd=self.app))["outcome"]["id"]
        forced = self.one.run("launch", step, "--new", "--dry-run", "--anyway", cwd=self.app)
        self.assertEqual(forced.returncode, 0, forced.stderr)
        info = json.loads(forced.stdout)
        self.assertIn(f"the agent starts in the fallback folder {info['cwd']}.", " ".join(info["warnings"]))

    # -- from any folder ----------------------------------------------------------------

    def test_a_computer_with_no_checkout_of_the_project_takes_the_step_by_its_address(self) -> None:
        commit = self.leave("work")
        three = Computer(self.root, "three")
        elsewhere = three.home / "elsewhere"
        elsewhere.mkdir()
        code, taken = three.take(self.step, "--origin", APP, cwd=elsewhere)
        self.assertEqual((code, taken["ok"], taken["tree"], taken["problems"]), (0, True, "current", []), taken)
        self.assertEqual(three.git(Path(taken["folder"]), "rev-parse", "HEAD"), commit)
        self.assertTrue((three.src / "app" / ".git").is_dir())
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.assertIn("work done", three.ok("--store", taken["store"], "pack", self.step, cwd=elsewhere))
        again = three.take(self.step, "--origin", APP, cwd=elsewhere)
        self.assertEqual((again[0], again[1]["store"], again[1]["folder"]), (0, taken["store"], taken["folder"]))

    def test_a_wrong_address_says_why_and_leaves_nothing_in_the_way(self) -> None:
        self.leave("work")
        three = Computer(self.root, "three")
        for url, tree, why in (("https://example.test/nope.git", "unreachable", "could not be reached"),
                               (LIB, "local-only", "has no outcomes")):
            with self.subTest(url=url):
                code, taken = three.take(self.step, "--origin", url, cwd=three.home)
                self.assertEqual((code, taken["ok"], taken["tree"], taken["store"]), (3, False, tree, None), taken)
                self.assertIn(why, taken["problems"][0])
                self.assertEqual(list(three.src.iterdir()), [])
                self.assertFalse((three.home / ".outcomes" / "projects").exists())
        self.assertEqual(three.take(self.step, "--origin", APP, cwd=three.home)[0], 0)

    def test_a_step_only_this_computer_holds_is_not_taken_up_by_address(self) -> None:
        self.leave("work")
        private = json.loads(self.one.ok("--json", "add", "Not pushed", cwd=self.app))["outcome"]["id"]
        code, taken = self.one.take(private, "--origin", APP, cwd=self.one.home)
        self.assertEqual((code, taken["ok"], taken["tree"]), (3, False, "local-only"), taken)


class NewerStateWins(unittest.TestCase):
    """Two computers that each made a statement end with the later one, whole."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name).resolve()
        origin = root / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        env = mock.patch.dict(os.environ, {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                                           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"})
        env.start()
        self.addCleanup(env.stop)
        self.registry = WorktreeRegistry(root / "registry.json")
        self.worktrees = root / "worktrees"
        self.trees = []
        for name in ("one", "two"):
            repo = root / name
            subprocess.run(["git", "clone", "-q", str(origin), str(repo)], check=True, capture_output=True)
            if not self.trees:
                (repo / "code").write_text("v1", encoding="utf-8")
                for args in (["add", "-A"], ["commit", "-q", "-m", "first"], ["push", "-q", "origin", "main"]):
                    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
            tree = start(repo, home=root / f"home-{name}")[1]
            self.trees.append(tree)
            if name == "one":
                self.step = OutcomeStore(tree).create_outcome("Shared step")["outcome"]["id"]
                share(tree, publish=True)

    def say(self, tree: Path, when: str, stands: str, blocker: str = "") -> None:
        with mock.patch.object(stateofplay, "utc_now", return_value=when):
            stateofplay.record(OutcomeStore(tree), self.step, stands=stands, next_step="next", blocker=blocker,
                               registry=self.registry, worktrees_root=self.worktrees)

    def state(self, tree: Path) -> Dict[str, Any]:
        return OutcomeStore(tree).get_node(self.step)["stateOfPlay"]

    def test_the_later_statement_wins_from_either_side(self) -> None:
        one, two = self.trees
        newer = {"stands": "newer", "next": "next", "work": [], "at": "2030-01-02T00:00:00Z"}
        for label, first, last in (("the other copy is newer", one, two), ("this copy is newer", two, one)):
            with self.subTest(label):
                self.say(first, "2030-01-01T00:00:00Z", "older", blocker="something")
                self.say(last, "2030-01-02T00:00:00Z", "newer")
                share(first)
                share(last)
                share(first, push=False)
                # Whole: the older statement's blocker does not survive into the newer one.
                self.assertEqual((self.state(one), self.state(two)), (newer, newer))
                for tree in self.trees:
                    store = OutcomeStore(tree)
                    with store.exclusive():
                        node = store.get_node(self.step)
                        del node["stateOfPlay"]
                        store._write_node(self.step, node, "reset", store.revision())
                share(one)
                share(two)
                share(one)

    def test_the_pack_says_how_old_the_statement_is_now(self) -> None:
        one = self.trees[0]
        self.say(one, "2020-01-01T00:00:00Z", "long ago", blocker="a decision")
        pack = OutcomeStore(one).read_pack(self.step)
        self.assertIn("**Waits on:** a decision", pack)
        self.assertRegex(pack, r"\*\*Recorded:\*\* \d{4} days ago \(2020-01-01T00:00:00Z\)")

    def test_a_statement_made_after_seeing_another_wins_although_this_clock_is_behind(self) -> None:
        one, two = self.trees
        self.say(one, "2030-01-02T00:00:00Z", "first")
        share(one)
        share(two)
        self.say(two, "2030-01-01T00:00:00Z", "second")
        share(two)
        share(one)
        self.assertEqual((self.state(one)["stands"], self.state(two)["stands"]), ("second", "second"))


if __name__ == "__main__":
    unittest.main()
