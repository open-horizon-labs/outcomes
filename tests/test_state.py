"""A step's state of play, and taking the step up on another computer.

Each computer is its own home folder with its own clones; the only thing they share is
the bare repositories that stand in for the remote.
"""

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, Dict, List, Tuple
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

    def launch(self, step: str, *extra: str, cwd: Path) -> "subprocess.CompletedProcess[str]":
        """A real launch, opening its tab in a stand-in Tern that only records what it was asked."""
        tern, omp = self.home / "tern", self.home / "omp"
        tern.write_text('#!/bin/sh\nif [ "$1" = new ]; then printf "%s\\n" "$*" >> "$HOME/opened"; echo \'{"block": 42}\'; exit 0; fi\nexit 1\n',
                        encoding="utf-8")
        omp.write_text("#!/bin/sh\n", encoding="utf-8")
        tern.chmod(0o755)
        omp.chmod(0o755)
        return self.run("launch", step, "--new", "--tern", *extra, cwd=cwd, TERN_BIN=str(tern), OMP_BIN=str(omp))

    def start(self, *args: str, cwd: Path, **env: str) -> "subprocess.Popen[str]":
        return subprocess.Popen([sys.executable, str(CLI), *args], cwd=cwd, env={**self.env, **env},
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def ssh(self, body: str) -> Dict[str, str]:
        """An `ssh` that does `body`, with the command git sent as "$last"."""
        script = self.home / "ssh"
        script.write_text(f'#!/bin/sh\nfor last; do :; done\n{body}\n', encoding="utf-8")
        script.chmod(0o755)
        return {"GIT_SSH_COMMAND": str(script), "GIT_SSH_VARIANT": "ssh"}

    def opened(self) -> str:
        log = self.home / "opened"
        return log.read_text(encoding="utf-8") if log.exists() else ""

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

    def change(self, file: str, content: str) -> str:
        """Machine one changes a file, records and publishes."""
        (self.work / file).write_text(content, encoding="utf-8")
        self.one.git(self.work, "add", "-A", "-f")
        self.one.git(self.work, "commit", "-q", "-m", f"change {file}")
        self.one.git(self.work, "push", "-q", "origin", self.branch)
        self.one.ok("state", self.step, "--stands", f"{file} changed", "--next", "carry on", cwd=self.app)
        self.one.ok("project", "push", "--publish", cwd=self.app)
        return self.one.git(self.work, "rev-parse", "HEAD")

    def advance_main(self, name: str) -> str:
        repo = self.one.src / name
        commit = self.one.commit(repo, "main-moves-on")
        self.one.git(repo, "push", "-q", "origin", "HEAD:main")
        return commit

    def add_step(self, title: str, *repos: str) -> str:
        args = [arg for repo in repos for arg in ("--repo", repo)]
        return json.loads(self.one.ok("--json", "add", title, *args, cwd=self.app))["outcome"]["id"]

    def publish_raw(self, step: str, change: Any) -> None:
        """What a release or a hand that does not publish properly leaves on the remote."""
        tree = self.one.home / ".outcomes" / "projects" / "app"
        path = tree / "nodes" / f"{step}.json"
        node = json.loads(path.read_text(encoding="utf-8"))
        change(node)
        path.write_text(json.dumps(node), encoding="utf-8")
        self.one.git(tree, "commit", "-q", "-am", "raw")
        self.one.git(tree, "push", "-q", "origin", "+HEAD:refs/outcomes/tree")

    # -- local work is never lost ---------------------------------------------------------

    def test_an_ignored_file_is_never_written_over(self) -> None:
        for how in ("moving the branch forward", "switching onto the branch"):
            with self.subTest(how):
                self.setUp()
                before = self.leave("work")
                two, app = self.second()
                checkout = Path(two.take(self.step, cwd=app)[1]["folder"])
                common = Path(two.git(checkout, "rev-parse", "--path-format=absolute", "--git-common-dir"))
                (common / "info" / "exclude").write_text(".env\n", encoding="utf-8")
                (checkout / ".env").write_text("my secret", encoding="utf-8")
                if how == "switching onto the branch":
                    two.git(checkout, "checkout", "-q", "--detach")
                    two.git(checkout, "branch", "-q", "-D", self.branch)
                self.change(".env", "the tracked one")
                code, taken = two.take(self.step, cwd=app)
                self.assertEqual((code, taken["ok"]), (3, False), taken)
                self.assertIn(".env", taken["problems"][0])
                self.assertEqual((checkout / ".env").read_text(encoding="utf-8"), "my secret")
                self.assertEqual(two.git(checkout, "rev-parse", "HEAD"), before)

    def test_a_git_setting_does_not_stash_an_uncommitted_edit(self) -> None:
        before = self.leave("work")
        two, app = self.second()
        checkout = Path(two.take(self.step, cwd=app)[1]["folder"])
        two.git(checkout, "config", "--global", "merge.autoStash", "true")
        (checkout / "work").write_text("my edit", encoding="utf-8")
        self.change("work", "their edit")
        code, taken = two.take(self.step, cwd=app)
        self.assertEqual((code, taken["ok"]), (3, False), taken)
        self.assertIn("work", taken["problems"][0])
        self.assertEqual((checkout / "work").read_text(encoding="utf-8"), "my edit")
        self.assertEqual((two.git(checkout, "stash", "list"), two.git(checkout, "rev-parse", "HEAD")), ("", before))

    # -- the right code -------------------------------------------------------------------

    def test_a_folder_of_the_right_name_that_is_another_repository_is_not_used(self) -> None:
        commit = self.leave("work")
        two, app = self.second()
        impostor = two.clone(APP, "lib")
        said = two.run("take", self.step, cwd=app)
        self.assertEqual(said.returncode, 0, said.stdout + said.stderr)
        self.assertIn(f"{impostor} is not a checkout of it, so it was cloned to {two.src / 'lib-2'}", said.stdout)
        checkout = Path(two.take(self.step, cwd=app)[1]["folder"])
        self.assertEqual(two.git(checkout, "rev-parse", "HEAD"), commit)
        self.assertEqual(two.git(impostor, "branch", "--list", self.branch), "")

    def test_a_repointed_checkout_cannot_replace_the_recorded_source(self) -> None:
        commit = self.leave("accepted")
        self.one.git(self.work, "remote", "set-url", "origin", APP)
        self.one.commit(self.work, "not-lib")
        result = self.one.run("state", self.step, "--stands", "Wrong project", "--next", "Go", cwd=self.app)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("does not match", result.stderr)
        saved = json.loads(self.one.ok("--json", "state", self.step, cwd=self.app))["stateOfPlay"]
        self.assertEqual((saved["work"][0]["commit"], saved["stands"]), (commit, "accepted done"))

    def test_an_observer_can_leave_a_note_but_cannot_erase_a_revision(self) -> None:
        commit = self.leave("accepted")
        two, app = self.second()
        result = two.run("state", self.step, "--stands", "No checkout", "--next", "Go", cwd=app)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("lose its recorded commit", result.stderr)
        two.ok("steer", self.step, "note", "Observation only", cwd=app)
        pack = two.ok("pack", self.step, cwd=app)
        self.assertIn("Observation only", pack)
        self.assertIn(commit[:12], pack)
        self.assertNotIn("No checkout", pack)
        self.assertEqual(two.take(self.step, cwd=app)[0], 0)
        two.ok("state", self.step, "--stands", "Reviewed", "--next", "Check device", cwd=app)
        state = json.loads(two.ok("--json", "state", self.step, cwd=app))["stateOfPlay"]
        self.assertEqual((state["stands"], state["work"][0]["commit"]), ("Reviewed", commit))

    def test_observer_corrects_only_the_hold_without_a_checkout(self) -> None:
        missing = self.one.run("state", self.step, "--blocker", "No device", cwd=self.app)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("--stands", missing.stderr)
        self.leave("accepted")
        two, app = self.second()
        two.ok("steer", self.step, "pause", "Awaiting review", cwd=app)
        detail = json.loads(two.ok("--json", "detail", self.step, cwd=app))
        before = detail["outcome"]["stateOfPlay"]
        rev = str(detail["revision"])
        two.ok("state", self.step, "--blocker", "Device in use", "--expected-revision", rev, cwd=app)
        stale = two.run("state", self.step, "--blocker", "", "--expected-revision", rev, cwd=app)
        self.assertNotEqual(stale.returncode, 0)
        self.assertNotEqual(two.run("state", self.step, "--blocker", "  ", cwd=app).returncode, 0)
        self.assertIn("Device in use", two.ok("pack", self.step, cwd=app))
        two.ok("state", self.step, "--blocker", "", cwd=app)
        after = json.loads(two.ok("--json", "detail", self.step, cwd=app))["outcome"]
        self.assertEqual(after["status"], "paused")
        self.assertEqual(after["stateOfPlay"], {**before, "seq": before["seq"] + 2,
                                                "at": after["stateOfPlay"]["at"]})
        self.assertNotIn("Device in use", two.ok("pack", self.step, cwd=app))

    def test_decision_during_source_check_wins_over_an_earlier_writer(self) -> None:
        self.leave("accepted")
        tree = Path(self.one.ok("project", "where", cwd=self.app).strip())
        store = OutcomeStore(tree)
        check = stateofplay._not_elsewhere

        def while_checking(*args):
            self.one.ok("state", self.step, "--stands", "In use", "--next", "Wait",
                        "--blocker", "Device reserved", cwd=self.app)
            return check(*args)

        with mock.patch.dict(os.environ, self.one.env, clear=True), \
                mock.patch.object(stateofplay, "_not_elsewhere", while_checking), \
                self.assertRaisesRegex(stateofplay.ValidationError, "changed while checking"):
            stateofplay.record(store, self.step, stands="Earlier view", next_step="Continue",
                               registry=WorktreeRegistry(self.root / "registry.json"),
                               worktrees_root=self.work.parent.parent)
        self.assertEqual(store.get_node(self.step)["stateOfPlay"]["blocker"], "Device reserved")

    def test_each_repository_is_recorded_as_it_is_and_taken_up_as_recorded(self) -> None:
        step = self.add_step("Two repositories", f"lib:{LIB}", f"app:{APP}:reach")
        branch = f"outcome/{step}"
        worktrees = self.one.home / ".outcomes" / "worktrees" / step
        self.assertEqual(self.one.take(step, cwd=self.app)[0], 0)
        self.one.ok("project", "push", "--publish", cwd=self.app)
        two, app = self.second()
        old = Path(two.take(step, cwd=app)[1]["repos"][1]["path"])

        self.one.git(self.app, "worktree", "remove", str(worktrees / "app"))
        self.one.git(worktrees / "lib", "checkout", "-q", "--detach")
        commit = self.one.commit(worktrees / "lib", "loose")
        said = self.one.ok("state", step, "--stands", "s", "--next", "n", cwd=self.app)
        self.assertIn(f"commit {commit[:12]} was recorded without one", said)
        self.assertIn("app: this step has no checkout of it here, so no code was recorded for it.", said)
        state = json.loads(self.one.ok("--json", "state", step, cwd=self.app))["stateOfPlay"]
        self.assertEqual(state["work"], [{"repo": "lib", "commit": commit}])
        pack = self.one.ok("pack", step, cwd=self.app)
        self.assertIn(f"`lib` at `{commit[:12]}`", pack)
        self.assertIn("**No recorded commit:** `app`.", pack)
        self.assertNotIn("**No recorded commit:** `lib`", pack)
        newest = self.advance_main("app")
        self.one.ok("project", "push", cwd=self.app)

        code, taken = two.take(step, cwd=app)
        self.assertEqual((code, taken["repos"][0]["state"]), (3, "missing-commit"), taken)
        self.assertEqual(taken["unrecorded"], ["app"])
        self.assertIn(f"git push origin {commit[:12]}:refs/heads/{branch}", taken["problems"][0])
        self.one.git(worktrees / "lib", "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        said = two.run("take", step, cwd=app)
        self.assertEqual(said.returncode, 0, said.stdout + said.stderr)
        self.assertIn(f"app: no code was recorded for it, so it starts from the remote's main ({newest[:12]}).", said.stdout)
        lib = two.home / ".outcomes" / "worktrees" / step / "lib"
        self.assertEqual((two.git(lib, "symbolic-ref", "--short", "HEAD"), two.git(lib, "rev-parse", "HEAD")), (branch, commit))
        self.assertEqual(two.git(old, "rev-parse", "HEAD"), newest)
        code, checked = two.take(step, "--check", cwd=app)
        self.assertEqual((code, checked["ok"], checked["unrecorded"]), (0, True, ["app"]))
        self.assertIn("No recorded commit: app.", two.ok("take", step, "--check", cwd=app))
        code, received = two.take(step, cwd=app)
        self.assertEqual((code, received["unrecorded"]), (0, ["app"]))
        self.assertEqual({r["name"]: r["commit"] for r in received["repos"]}, {"lib": commit, "app": newest})

    def test_a_folder_started_anyway_does_not_stand_in_the_way_later(self) -> None:
        commit = self.leave("work", push_branch=False)
        self.advance_main("lib")  # what the second computer starts from does not lead to the commit
        two, app = self.second()
        self.assertEqual(two.launch(self.step, "--anyway", cwd=app).returncode, 0)
        checkout = two.home / ".outcomes" / "worktrees" / self.step / "lib"
        header = "## This computer is not ready for the step"
        self.assertIn(header, two.run("pack", self.step, cwd=app, OUTCOMES_ACTIVE_ID=self.step).stdout)
        self.one.git(self.work, "push", "-q", "origin", self.branch)
        code, taken = two.take(self.step, cwd=app)
        self.assertEqual((code, taken["repos"][0]["state"]), (0, "ready"), taken)
        self.assertEqual((two.git(checkout, "symbolic-ref", "--short", "HEAD"), two.git(checkout, "rev-parse", "HEAD")),
                         (self.branch, commit))
        # What has been sorted out is no longer listed to the agent.
        self.assertNotIn(header, two.run("pack", self.step, cwd=app, OUTCOMES_ACTIVE_ID=self.step).stdout)

    def test_the_default_branch_is_warned_of_and_refused_with_the_way_out(self) -> None:
        self.one.git(self.one.src / "lib", "checkout", "-q", "--detach")
        self.one.git(self.work, "checkout", "-q", "main")
        commit = self.one.commit(self.work, "on-main")
        self.one.git(self.work, "push", "-q", "origin", "main")
        said = self.one.ok("state", self.step, "--stands", "s", "--next", "n", cwd=self.app)
        self.assertIn("main is the remote's default branch", said)
        self.one.ok("project", "push", "--publish", cwd=self.app)
        two, app = self.second()
        code, taken = two.take(self.step, cwd=app)
        lib = two.src / "lib"
        self.assertEqual((code, taken["ok"]), (3, False), taken)
        self.assertIn("main is the remote's default branch", taken["problems"][0])
        self.assertIn(f"git -C {lib} switch --detach", taken["problems"][0])
        two.git(lib, "switch", "-q", "--detach")
        code, taken = two.take(self.step, cwd=app)
        self.assertEqual((code, two.git(Path(taken["folder"]), "rev-parse", "HEAD")), (0, commit), taken)

    # -- what arrives from a remote ---------------------------------------------------------

    def test_a_repository_name_that_is_a_path_is_refused(self) -> None:
        refused = self.one.run("add", "Escape", "--repo", "../x", cwd=self.app)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("plain folder name", refused.stderr)
        self.one.ok("project", "push", "--publish", cwd=self.app)
        self.publish_raw(self.step, lambda node: node["repos"][0].update(name="../../../escaped"))
        three = Computer(self.root, "three")
        code, taken = three.take(self.step, "--origin", APP, cwd=three.home)
        self.assertEqual((code, taken["ok"]), (3, False), taken)
        self.assertEqual(list(self.root.rglob("escaped")), [])

    def test_a_folder_named_by_a_remote_step_is_never_used(self) -> None:
        for how in ("a tree fetched for the first time", "merged into a tree already here"):
            with self.subTest(how):
                self.setUp()
                self.leave("work")
                two = Computer(self.root, "two")
                app = two.clone(APP, "app")
                decoy = two.home / "decoy"
                two.git(two.home, "clone", "-q", LIB, str(decoy))
                if how == "merged into a tree already here":
                    two.ok("project", "init", cwd=app)
                self.publish_raw(self.step, lambda node: node["repos"][0].update(localPath=str(decoy)))
                two.ok("project", "init", cwd=app)
                code, taken = two.take(self.step, cwd=app)
                self.assertEqual(code, 0, taken)
                self.assertNotIn("localPath", (Path(taken["store"]) / "nodes" / f"{self.step}.json").read_text(encoding="utf-8"))
                self.assertEqual(two.git(decoy, "branch", "--list", self.branch), "")

    # -- half-done and simultaneous runs ----------------------------------------------------

    def slow_step(self) -> str:
        step = self.add_step("Far away", f"lib:ssh://git@slow.test{self.root}/lib.git")
        self.one.ok("project", "push", "--publish", cwd=self.app)
        return step

    def test_two_takes_at_once_clone_once_and_both_succeed(self) -> None:
        step = self.slow_step()
        two, app = self.second()
        env = two.ssh('sleep 1; eval "$last"')
        runs = [two.start("--json", "take", step, cwd=app, **env) for _ in range(2)]
        said = [run.communicate(timeout=60) for run in runs]
        self.assertEqual([run.returncode for run in runs], [0, 0], said)
        self.assertEqual(len({json.loads(out)["folder"] for out, _ in said}), 1)
        self.assertEqual(sorted(p.name for p in two.src.iterdir()), ["app", "lib"])

    def test_a_second_take_waits_for_a_checkout_still_being_made(self) -> None:
        lib = self.one.src / "lib"
        (lib / ".gitattributes").write_text("big filter=slow\n", encoding="utf-8")
        self.one.commit(lib, "big")
        self.one.git(lib, "push", "-q", "origin", "HEAD:main")
        step = self.add_step("Big", f"lib:{LIB}")
        self.one.ok("project", "push", "--publish", cwd=self.app)
        two, app = self.second()
        two.clone(LIB, "lib")
        two.git(two.home, "config", "--global", "filter.slow.smudge", "sleep 3; cat")
        checkout = two.home / ".outcomes" / "worktrees" / step / "lib"
        first = two.start("take", step, cwd=app)
        deadline = time.monotonic() + 30
        while not (checkout / ".git").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse((checkout / "big").exists(), "the first take finished before the second began")
        code, taken = two.take(step, cwd=app)
        self.assertEqual(code, 0, taken)
        self.assertTrue((checkout / "big").exists())
        first.communicate(timeout=60)

    def stuck(self, two: Computer) -> Tuple[Dict[str, str], Path]:
        """A clone that never ends, and where the process that hangs writes its id."""
        pid = two.home / "ssh.pid"
        self.addCleanup(lambda: pid.exists() and subprocess.run(["kill", "-9", pid.read_text().strip()], capture_output=True))
        return two.ssh(f'echo $$ > {pid}; exec sleep 40'), pid

    def gone(self, pid: Path) -> bool:
        state = Path(f"/proc/{pid.read_text().strip()}/stat")
        return not state.exists() or state.read_text().rsplit(")", 1)[1].split()[0] == "Z"

    def test_a_take_that_is_given_up_on_leaves_no_git_and_no_half_clone(self) -> None:
        step = self.slow_step()
        two, app = self.second()
        env, pid = self.stuck(two)
        run = two.start("take", step, cwd=app, **env)
        deadline = time.monotonic() + 30
        while not (pid.exists() and pid.read_text().strip()) and time.monotonic() < deadline:
            time.sleep(0.05)
        run.send_signal(signal.SIGTERM)
        run.communicate(timeout=30)
        time.sleep(0.2)
        self.assertTrue(self.gone(pid), "the clone's helper is still running")
        self.assertEqual(sorted(p.name for p in two.src.iterdir()), ["app"])
        # A run that was killed outright leaves its scratch folder; the next one is not troubled by it.
        (two.src / ".lib-clone-killed" / "lib").mkdir(parents=True)
        (two.src / ".lib-clone-killed" / "lib" / "half").write_text("x", encoding="utf-8")
        again = two.run("take", step, cwd=app, **two.ssh('eval "$last"'))
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)

    def test_a_clone_that_takes_too_long_is_ended_and_named(self) -> None:
        step = self.slow_step()
        two, app = self.second()
        env, pid = self.stuck(two)
        tree = two.home / ".outcomes" / "projects" / "app"
        with mock.patch.dict(os.environ, {**two.env, **env}, clear=True), mock.patch.object(stateofplay, "_CLONE_SECONDS", 2):
            began = time.monotonic()
            result, _ = stateofplay.take(OutcomeStore(tree), step, registry=WorktreeRegistry(two.home / "registry.json"),
                                         worktrees_root=two.home / "worktrees", repos_root=two.src, home=two.home)
        self.assertLess(time.monotonic() - began, 30)
        self.assertIn("git clone did not finish in 2 seconds and was stopped", result["problems"][0])
        self.assertTrue(self.gone(pid))
        self.assertEqual(sorted(p.name for p in two.src.iterdir()), ["app"])

    # -- the other ways in ------------------------------------------------------------------

    def test_a_dry_run_launch_changes_nothing(self) -> None:
        self.leave("work")
        two, app = self.second()
        self.leave("more")
        tree = two.home / ".outcomes" / "projects" / "app"
        head = two.git(tree, "rev-parse", "HEAD")
        res = two.run("launch", self.step, "--new", "--dry-run", cwd=app)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual((two.git(tree, "rev-parse", "HEAD"), sorted(p.name for p in two.src.iterdir())), (head, ["app"]))
        self.assertFalse((two.home / ".outcomes" / "worktrees").exists())

    def test_hydrate_brings_a_stale_branch_up_first(self) -> None:
        self.leave("work")
        two, app = self.second()
        checkout = Path(two.take(self.step, cwd=app)[1]["folder"])
        two.git(two.src / "lib", "worktree", "remove", str(checkout))
        later = self.leave("more")
        res = two.run("hydrate", self.step, cwd=app)
        self.assertEqual((res.returncode, two.git(checkout, "rev-parse", "HEAD")), (0, later), res.stderr)
        two.commit(checkout, "mine")
        self.leave("theirs")
        res = two.run("hydrate", self.step, cwd=app)
        self.assertEqual(res.returncode, 3, res.stdout)
        self.assertIn("different ways", res.stderr)

    def test_a_dissent_tab_is_not_opened_on_the_wrong_code(self) -> None:
        commit = self.leave("work", push_branch=False)
        two, app = self.second()
        two.launch(self.step, cwd=app)  # writes the stand-in Tern
        res = two.run("adversarial", self.step, "dissent", "--tern", cwd=app,
                      TERN_BIN=str(two.home / "tern"), OMP_BIN=str(two.home / "omp"))
        self.assertEqual((res.returncode, two.opened()), (3, ""), res.stdout)
        self.assertIn(commit[:12], res.stderr)
        self.assertNotIn("adversarialChecks\": [\n", (two.home / ".outcomes" / "projects" / "app" / "nodes" / f"{self.step}.json").read_text(encoding="utf-8"))

    def test_looking_for_problems_moves_nothing(self) -> None:
        before = self.leave("work")
        two, app = self.second()
        checkout = Path(two.take(self.step, cwd=app)[1]["folder"])
        self.leave("more")
        two.ok("project", "pull", cwd=app)
        res = two.run("--json", "take", self.step, "--check", cwd=app)
        self.assertEqual((res.returncode, json.loads(res.stdout)), (0, {"ok": True, "problems": []}), res.stderr)
        self.assertEqual(two.git(checkout, "rev-parse", "HEAD"), before)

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
        refused = two.launch(self.step, cwd=app)
        self.assertEqual((refused.returncode, two.opened()), (3, ""), refused.stdout)
        self.assertIn(commit[:12], refused.stderr)
        forced = two.launch(self.step, "--anyway", cwd=app)
        self.assertEqual(forced.returncode, 0, forced.stderr)
        self.assertIn(f"OUTCOMES_ACTIVE_ID={self.step}", two.opened())
        pack = two.run("pack", self.step, cwd=app, OUTCOMES_ACTIVE_ID=self.step).stdout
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
        pack = two.ok("pack", self.step, cwd=app)
        self.assertNotIn("not at the recorded commit", pack)
        self.assertNotIn("No recorded commit", pack)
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
        self.assertEqual((state["seq"], state["work"]), (1, [{"repo": "lib", "branch": self.branch, "commit": commit}]))
        for private in ("host-one", str(self.root), "session-private-1"):
            self.assertNotIn(private, published)

    def test_one_repository_that_cannot_be_had_stops_the_launch_but_not_the_others(self) -> None:
        step = json.loads(self.one.ok("--json", "add", "Two repositories", "--repo", "ghost", "--repo", f"lib:{LIB}",
                                      cwd=self.app))["outcome"]["id"]
        refused = self.one.launch(step, cwd=self.app)
        self.assertEqual((refused.returncode, self.one.opened()), (3, ""), refused.stdout)
        self.assertIn("ghost: this computer has no checkout of it", refused.stderr)
        lib = self.one.home / ".outcomes" / "worktrees" / step / "lib"
        self.assertTrue((lib / ".git").exists())

        forced = self.one.launch(step, "--anyway", cwd=self.app)
        self.assertEqual(forced.returncode, 0, forced.stderr)
        info = json.loads(forced.stdout)
        self.assertEqual(info["cwd"], str(lib))
        self.assertIn(f"ghost could not be checked out here, so the agent starts in {lib} instead.", info["warnings"])

    def test_a_fallback_folder_is_named(self) -> None:
        step = json.loads(self.one.ok("--json", "add", "No code", "--repo", "ghost", cwd=self.app))["outcome"]["id"]
        forced = self.one.launch(step, "--anyway", cwd=self.app)
        self.assertEqual(forced.returncode, 0, forced.stderr)
        info = json.loads(forced.stdout)
        self.assertIn(f"the agent starts in the fallback folder {info['cwd']}.", " ".join(info["warnings"]))

    # -- from any folder ----------------------------------------------------------------

    def test_coordinator_sees_current_assignments_and_waits_after_take(self) -> None:
        def under(parent: str, title: str) -> str:
            added = self.one.ok("--json", "add", title, "--parent", parent, cwd=self.app)
            return json.loads(added)["outcome"]["id"]

        coordinator = self.add_step("Coordinate release")
        build = under(coordinator, "Build")
        review = under(coordinator, "Review")
        check = under(build, "Check on hardware")
        self.one.ok("edit", build, "--repo", f"lib:{LIB}", cwd=self.app)
        self.one.ok("state", build, "--stands", "Built", "--next", "Test on device", cwd=self.app)
        self.one.ok("state", review, "--stands", "Draft", "--next", "Review changes",
                    "--blocker", "Await consent", cwd=self.app)
        self.one.ok("edit", review, "--status", "paused", cwd=self.app)
        self.one.ok("project", "push", "--publish", cwd=self.app)
        two, app = self.second()
        self.assertEqual(two.take(coordinator, cwd=app)[0], 0)
        pack = two.ok("pack", coordinator, cwd=app)
        self.assertIn(f"[{build}]", pack)
        self.assertIn("Test on device", pack)
        self.assertIn("**No recorded commit:** `lib`.", pack)
        self.assertIn(f"[{review}] (paused", pack)
        self.assertIn("Waits on:** Await consent", pack)
        child_pack = two.ok("pack", build, cwd=app)
        self.assertIn(f"[{check}]", child_pack)
        self.assertIn("**No recorded commit:** `lib`.", child_pack)
        self.assertNotIn("No recorded commit", two.ok("pack", check, cwd=app))

        # No write to the coordinator, and no state of play of its own.
        two.ok("state", review, "--stands", "Approved", "--next", "Send decision", cwd=app)
        updated = two.ok("pack", coordinator, cwd=app)
        self.assertNotIn("Await consent", updated)
        self.assertIn("Send decision", updated)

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

    def test_published_pause_and_open_question_survive_incoming_pickup(self) -> None:
        child = json.loads(self.one.ok("--json", "add", "Build", "--parent", self.step,
                                       "--repo", f"lib:{LIB}", cwd=self.app))["outcome"]["id"]
        self.one.ok("edit", self.step, "--status", "paused", cwd=self.app)
        self.one.ok("project", "push", "--publish", cwd=self.app)
        two, app = self.second()
        code, taken = two.take(child, "--origin", APP, cwd=two.home)
        self.assertEqual((code, taken["folder"], taken["repos"]), (3, None, []), taken)
        self.assertIn("paused", " ".join(taken["problems"]))
        self.one.ok("edit", self.step, "--status", "active", cwd=self.app)
        self.one.ok("state", child, "--stands", "Built", "--next", "Test", "--blocker", "Wait for device",
                    cwd=self.app)
        self.one.ok("project", "push", cwd=self.app)
        code, taken = two.take(child, "--origin", APP, cwd=two.home)
        self.assertEqual((code, taken["folder"], taken["repos"]), (3, None, []), taken)
        self.assertIn("open blocker", " ".join(taken["problems"]))
        self.assertFalse((two.src / "lib").exists())
        code, coordinator = two.take(self.step, "--origin", APP, cwd=two.home)
        self.assertEqual(code, 0, coordinator)
        self.assertIn("Wait for device", two.ok("pack", self.step, cwd=app))

    def test_incoming_work_does_not_override_a_local_hold_or_change_its_checkout(self) -> None:
        build = json.loads(self.one.ok("--json", "add", "Build", "--parent", self.step,
                                       cwd=self.app))["outcome"]["id"]
        verify = json.loads(self.one.ok("--json", "add", "Verify", "--parent", build,
                                        cwd=self.app))["outcome"]["id"]
        self.leave("work")
        two, app = self.second()
        two.ok("state", verify, "--stands", "Built", "--next", "Await owner",
               "--blocker", "Device in use", cwd=app)
        for step in (self.step, verify):
            code, taken = two.take(step, "--origin", APP, cwd=two.home)
            self.assertEqual((code, taken["ok"], taken["folder"], taken["repos"]), (3, False, None, []), taken)
            self.assertIn(verify, " ".join(taken["problems"]))
        self.assertFalse((two.src / "lib").exists())
        self.assertIn("Device in use", two.ok("pack", verify, cwd=app))
        # It is still possible to work locally or reconcile explicitly.
        self.assertEqual(two.take(self.step, cwd=app)[0], 0)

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
        newer = {"stands": "newer", "next": "next", "work": [], "seq": 1, "at": "2030-01-02T00:00:00Z"}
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

    def test_a_clock_far_ahead_neither_dates_later_statements_nor_beats_them(self) -> None:
        one, two = self.trees
        self.say(one, "2099-01-01T00:00:00Z", "from the fast clock")
        self.assertIn("**Recorded:** dated in the future (2099-01-01T00:00:00Z)", OutcomeStore(one).read_pack(self.step))
        self.say(two, "2030-01-01T00:00:00Z", "first here")
        self.say(two, "2030-01-02T00:00:00Z", "second here")  # replaced one more than the other computer's
        share(one)
        share(two)
        share(one)
        self.assertEqual((self.state(one)["stands"], self.state(two)["stands"]), ("second here", "second here"))
        self.say(one, "2030-01-01T00:00:00Z", "after the lot")
        self.assertEqual((self.state(one)["seq"], self.state(one)["at"]), (3, "2030-01-01T00:00:00Z"))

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
