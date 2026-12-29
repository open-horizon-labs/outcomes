"""Project trees share Git history without sharing the code branch namespace."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from outcomes_core.copies import saved_copy  # noqa: E402
from outcomes_core import public  # noqa: E402
from outcomes_core.project import TREE_REF, ProjectError, adopt_machine_store, preview, project_store, share, start  # noqa: E402
from outcomes_core.hydration import SessionRegistry, default_host_id  # noqa: E402
from outcomes_core.store import OutcomeStore  # noqa: E402

GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=GIT_ENV).stdout.strip()


class PreviewShowsEveryPublishedField(unittest.TestCase):
    """A field readers get must be printed before it is pushed, whatever its shape."""

    def test_a_change_to_any_published_field_is_shown(self) -> None:
        old = json.dumps({"id": "s", "title": "Step"}).encode()
        for field in sorted(public.STEP_FIELDS - public.BOOKKEEPING):
            for value in (f"new-{field}", [f"new-{field}"], [{"text": f"new-{field}", "summary": f"new-{field}", "name": f"new-{field}"}],
                          {"next": f"new-{field}"}):
                with self.subTest(field=field, shape=type(value).__name__):
                    step = json.dumps({"id": "s", "title": "Step", field: value}).encode()
                    self.assertIn(f"new-{field}", "\n".join(public.new_text(old, step)))


class ProjectStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.origin = self.root / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True, env=GIT_ENV)
        self.repo = self.clone("app")
        (self.repo / "code.txt").write_text("v1\n", encoding="utf-8")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", "first")
        git(self.repo, "push", "-q", "origin", "main")

    def clone(self, name: str) -> Path:
        path = self.root / name
        subprocess.run(["git", "clone", "-q", str(self.origin), str(path)], check=True, env=GIT_ENV, capture_output=True)
        return path

    def titles(self, store_dir: Path):
        return sorted(n["title"] for n in OutcomeStore(store_dir).list_nodes(include_archived=True))

    def test_the_tree_is_in_the_repository_and_never_touches_the_code(self) -> None:
        how, store_dir = start(self.repo, home=self.home)
        self.assertEqual(how, "new")
        self.assertEqual(store_dir, self.home / ".outcomes" / "projects" / "app")
        code_head = git(self.repo, "rev-parse", "main")

        OutcomeStore(store_dir).create_outcome("Ship the thing")
        self.assertEqual(self.titles(store_dir), ["Ship the thing"])
        self.assertGreaterEqual(int(git(self.repo, "rev-list", "--count", TREE_REF)), 2)
        self.assertEqual(git(self.repo, "for-each-ref", "--format=%(refname)", "refs/heads"), "refs/heads/main")
        # The code branch and its checkout know nothing of it.
        self.assertEqual(git(self.repo, "rev-parse", "main"), code_head)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        self.assertEqual(sorted(p.name for p in self.repo.iterdir()), [".git", "code.txt"])
        self.assertEqual(start(self.repo, home=self.home), ("already", store_dir))

    def test_missing_data_directory_can_be_reattached_with_unpublished_history(self) -> None:
        _, data = start(self.repo, home=self.home)
        OutcomeStore(data).create_outcome("Never pushed")
        tip = git(data, "rev-parse", "HEAD")
        shutil.rmtree(data)
        git(self.repo, "worktree", "prune")
        how, recovered = start(self.repo, home=self.home)
        self.assertEqual(how, "attached")
        self.assertEqual(git(recovered, "rev-parse", "HEAD"), tip)
        self.assertEqual(self.titles(recovered), ["Never pushed"])
        git(self.repo, "fsck", "--strict", "--no-dangling")

    def test_intermediate_direct_head_is_repaired_without_rewriting_history(self) -> None:
        data = self.root / "data"
        git(self.repo, "worktree", "add", "--orphan", "-b", "outcomes", str(data))
        OutcomeStore(data).create_outcome("Existing step")
        tip = git(data, "rev-parse", "HEAD")
        git(data, "update-ref", TREE_REF, tip)
        git(data, "symbolic-ref", "HEAD", TREE_REF)
        git(data, "update-ref", "-d", "refs/heads/outcomes", tip)
        self.assertEqual(start(self.repo, home=self.home), ("already", data))
        self.assertEqual(git(data, "rev-parse", "HEAD"), tip)
        self.assertEqual(git(data, "branch", "--show-current"), "")
        git(self.repo, "fsck", "--strict", "--no-dangling")

    def test_every_checkout_of_the_repository_has_the_same_tree(self) -> None:
        _, store_dir = start(self.repo, home=self.home)
        feature = self.root / "app-feature"
        git(self.repo, "worktree", "add", "-q", "-b", "feature", str(feature))
        # A step closed while one code branch is checked out is closed for the other checkout too.
        step = OutcomeStore(project_store(self.repo)).create_outcome("Ship the thing")["outcome"]["id"]
        OutcomeStore(project_store(feature)).archive_outcome(step, status="done")
        self.assertEqual(project_store(feature), store_dir)
        self.assertEqual(OutcomeStore(project_store(self.repo)).get_node(step)["status"], "done")
        self.assertIsNone(project_store(self.root))  # a folder in no repository has no project tree

    def test_work_in_a_repository_without_a_tree_never_lands_in_another(self) -> None:
        machine = self.home / ".outcomes" / "store"
        step = OutcomeStore(machine).create_outcome("Other work")["outcome"]["id"]
        bound = self.root / "app-bound"
        git(self.repo, "worktree", "add", "-q", "-b", "bound", str(bound))
        (self.home / ".outcomes" / "worktrees.json").write_text(
            json.dumps({"bindings": {f"{step}::{default_host_id()}::app": str(bound)}}), encoding="utf-8")
        env = {k: v for k, v in GIT_ENV.items() if not k.startswith("OUTCOMES_") or k == "OUTCOMES_HOST_ID"}
        env["HOME"] = str(self.home)
        tool = Path(__file__).resolve().parent.parent / "cli" / "outcomes.py"

        def cli(folder: Path, *args: str) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, str(tool), *args], cwd=folder, env=env, capture_output=True, text=True)

        refused = cli(self.repo, "add", "Power work")
        self.assertEqual(refused.returncode, 1)
        self.assertIn("project init", refused.stderr)
        self.assertEqual(self.titles(machine), ["Other work"])
        self.assertEqual(cli(self.root, "project", "where").stdout.strip(), str(machine))

        self.assertEqual(cli(self.repo, "project", "init").returncode, 0)
        added = cli(self.repo, "add", "Power work")
        self.assertEqual(added.returncode, 0, added.stderr)
        self.assertEqual(self.titles(project_store(self.repo)), ["Power work"])
        self.assertEqual(self.titles(machine), ["Other work"])
        # A worktree opened for a step stays with the tree that holds the step.
        self.assertEqual(cli(self.repo, "project", "where", str(bound)).stdout.strip(), str(machine))

    def cli(self, folder: Path, *args: str, **extra: str) -> subprocess.CompletedProcess:
        env = {k: v for k, v in GIT_ENV.items() if not k.startswith("OUTCOMES_")}
        env.update(extra, HOME=str(self.home))
        tool = Path(__file__).resolve().parent.parent / "cli" / "outcomes.py"
        return subprocess.run([sys.executable, str(tool), *args], cwd=folder, env=env, capture_output=True, text=True)

    def test_showing_resolves_the_panel_project_not_the_callers_identically_named_step(self) -> None:
        self.assertEqual(self.cli(self.repo, "project", "init").returncode, 0)
        tree = project_store(self.repo)
        other = self.home / ".outcomes" / "store"
        title = "Verify live work"
        target = OutcomeStore(tree).create_outcome(title)["outcome"]
        twin = OutcomeStore(other).create_outcome(title)["outcome"]
        inspector = self.root / "tern"
        payload = {"panes": [{"pane": 1, "program": "omp", "cwd": str(self.root)},
                             {"pane": 2, "program": "outcomes.tree", "cwd": str(self.repo),
                              "title": f"Outcomes · {title}"}],
                   "sessions": [{"id": "local", "tabs": [{"number": 1, "blocks": [{"id": 1}, {"id": 2}]}]}]}
        inspector.write_text("#!/bin/sh\ncat <<'EOF'\n" + json.dumps(payload) + "\nEOF\n")
        inspector.chmod(0o700)
        for flags, expected, path in [((), target, tree), (("--store", str(other)), twin, other)]:
            result = self.cli(self.root, *flags, "--json", "showing", "1", TERN_BIN=str(inspector), TERN_WINDOW_KEY="")
            self.assertEqual(result.returncode, 0, result.stderr)
            shown = json.loads(result.stdout)
            self.assertEqual(shown["store"], str(path.resolve()))
            self.assertEqual([step["id"] for step in shown["steps"]], [expected["id"]])

    def bound_elsewhere(self) -> tuple:
        """The focused folder's tree, and a step in another project's tree with the sessions registry."""
        _, here = start(self.repo, home=self.home)
        repo = self.root / "other"
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, env=GIT_ENV)
        git(repo, "commit", "-q", "--allow-empty", "-m", "first")
        _, other = start(repo, home=self.home)
        step = OutcomeStore(other).create_outcome("Served step")["outcome"]["id"]
        return here, other, step, SessionRegistry(self.home / ".outcomes" / "sessions.json")

    def where(self, *args: str, **extra: str) -> dict:
        extra = {"OUTCOMES_HOST_ID": default_host_id(), "TERN_WINDOW_KEY": "", **extra}
        result = self.cli(self.root, "--json", "project", "where", *args, **extra)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_a_conversations_binding_opens_its_step_unless_stale_or_unrelated(self) -> None:
        here, other, step, registry = self.bound_elsewhere()
        store = OutcomeStore(other)
        archived = store.create_outcome("Retired step")["outcome"]["id"]
        store.archive_outcome(archived)
        for session, bound in (("live", step), ("retired", archived), ("gone", "missing-step-000000")):
            registry.record(bound, session_id=session, store=other)

        answer = self.where(str(self.repo), "--session-id", "live")
        self.assertEqual((answer["path"], answer.get("outcomeId")), (str(other.resolve()), step))
        for session in ("retired", "gone", "unrelated"):
            with self.subTest(session=session):
                answer = self.where(str(self.repo), "--session-id", session)
                self.assertEqual((answer["path"], answer.get("outcomeId")), (str(here.resolve()), None))

    def test_a_pane_beside_one_agent_opens_its_step_and_never_guesses_between_two(self) -> None:
        here, other, step, registry = self.bound_elsewhere()
        twin = OutcomeStore(here).create_outcome("Second agent's step")["outcome"]["id"]
        first, second, away = (f"00000000-0000-0000-0000-00000000000{n}" for n in (1, 2, 3))
        registry.record(step, session_id=first, store=other)
        registry.record(twin, session_id=second, store=here)
        registry.record(twin, session_id=away, store=here)

        def agent(pane: int, session: str) -> dict:
            return {"pane": pane, "program": "omp", "cwd": str(self.repo), "omp_session_file": f"/s/x_{session}.jsonl"}

        inspector = self.root / "tern"

        def beside(*agents: dict) -> tuple:
            panes = [{"pane": 1, "program": "outcomes.tree", "cwd": str(self.root)}, *agents, agent(9, away)]
            tabs = [{"number": 1, "blocks": [{"id": p["pane"]} for p in panes[:-1]]},
                    {"number": 2, "blocks": [{"id": 9}]}]
            payload = {"panes": panes, "sessions": [{"id": "local", "tabs": tabs}]}
            inspector.write_text("#!/bin/sh\ncat <<'EOF'\n" + json.dumps(payload) + "\nEOF\n")
            inspector.chmod(0o700)
            answer = self.where(str(self.root), "--beside", "1", TERN_BIN=str(inspector))
            return answer["path"], answer.get("outcomeId")

        self.assertEqual(beside(agent(2, first)), (str(other.resolve()), step))
        self.assertEqual(beside(agent(2, first), agent(3, second)), (str(here.resolve()), None))

    def test_a_deleted_checkout_gets_its_unpublished_steps_back(self) -> None:
        self.assertEqual(self.cli(self.repo, "project", "init").returncode, 0)
        self.assertEqual(self.cli(self.repo, "add", "Never pushed").returncode, 0)
        shutil.rmtree(self.repo)  # the data folder stays behind, without a repository
        again = self.clone("app")
        told = self.cli(again, "add", "Too early")
        self.assertEqual(told.returncode, 1)
        self.assertIn("has a copy", told.stderr)
        self.assertIn("Brought", self.cli(again, "project", "init").stdout)
        self.assertEqual(self.cli(again, "add", "Made after").stderr, "")
        restored = project_store(again, self.home)
        self.assertEqual(self.titles(restored), ["Made after", "Never pushed"])
        copy = saved_copy(again, self.home / ".outcomes")
        self.assertEqual(git(copy, "rev-parse", TREE_REF), git(restored, "rev-parse", "HEAD"))

    def test_a_copy_that_fails_is_reported_and_catches_up(self) -> None:
        self.cli(self.repo, "project", "init")
        copies = self.home / ".outcomes" / "copies"
        aside = copies.with_name("aside")
        copies.rename(aside)
        copies.write_text("in the way", encoding="utf-8")
        added = self.cli(self.repo, "add", "Recorded anyway")
        self.assertEqual(added.returncode, 0)
        self.assertIn("not up to date", added.stderr)
        self.assertIn("not up to date", json.loads(self.cli(self.repo, "--json", "list").stdout)["copyProblem"])
        self.assertEqual(self.cli(self.repo, "project").returncode, 1)
        copies.unlink()
        aside.rename(copies)
        self.assertEqual(json.loads(self.cli(self.repo, "--json", "list").stdout)["copyProblem"], "")
        tree = project_store(self.repo)
        self.assertEqual(self.titles(tree), ["Recorded anyway"])
        self.assertEqual(git(saved_copy(self.repo, copies.parent), "rev-parse", TREE_REF), git(tree, "rev-parse", "HEAD"))

    def test_agents_writing_at_the_same_moment_all_get_recorded_and_copied(self) -> None:
        _, tree = start(self.repo, home=self.home)
        temps = [self.root / f"tmp{n}" for n in range(12)]  # agents need not share a TMPDIR
        for temp in temps:
            temp.mkdir()
        with ThreadPoolExecutor(12) as pool:
            done = list(pool.map(lambda n: self.cli(self.repo, "add", f"Step {n:02}", TMPDIR=str(temps[n])), range(12)))
        self.assertEqual([(r.returncode, r.stderr) for r in done], [(0, "")] * 12)
        self.assertEqual(self.titles(tree), [f"Step {n:02}" for n in range(12)])
        self.assertEqual(OutcomeStore(tree).revision(), 12)
        self.assertEqual(git(tree, "status", "--porcelain"), "")
        copy = saved_copy(self.repo, self.home / ".outcomes")
        self.assertEqual(git(copy, "rev-parse", TREE_REF), git(tree, "rev-parse", "HEAD"))

    def test_a_copy_never_loses_steps_the_tree_does_not_have(self) -> None:
        _, tree = start(self.repo, home=self.home)
        older = git(tree, "rev-parse", "HEAD")
        OutcomeStore(tree).create_outcome("Only in the copy")
        copy = saved_copy(self.repo, self.home / ".outcomes")
        tip = git(copy, "rev-parse", TREE_REF)
        git(tree, "reset", "-q", "--hard", older)
        self.assertIn("holds steps this tree does not have", OutcomeStore(tree).save_copy())
        self.assertEqual(git(copy, "rev-parse", TREE_REF), tip)
        # Checking the tree out again brings in what only the copy had.
        shutil.rmtree(tree)
        how, tree = start(self.repo, home=self.home)
        self.assertEqual((how, self.titles(tree), OutcomeStore(tree).save_copy()), ("attached", ["Only in the copy"], ""))

    def test_another_repository_at_the_same_path_does_not_get_the_old_notes(self) -> None:
        git(self.repo, "remote", "remove", "origin")
        _, tree = start(self.repo, home=self.home)
        OutcomeStore(tree).create_outcome("Old project")
        shutil.rmtree(self.repo)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True, env=GIT_ENV)
        with self.assertRaisesRegex(ProjectError, "same project"):
            start(self.repo, home=self.home)
        copy = saved_copy(self.repo, self.home / ".outcomes")
        git(self.repo, "fetch", "-q", str(copy), f"{TREE_REF}:{TREE_REF}")  # as the message says
        self.assertEqual(self.titles(start(self.repo, home=self.home)[1]), ["Old project"])

    def test_work_outside_a_project_is_private_once_a_project_took_the_computers_tree(self) -> None:
        machine = self.home / ".outcomes" / "store"
        OutcomeStore(machine).create_outcome("Was here first")
        self.assertEqual(self.cli(self.repo, "project", "init", "--adopt").returncode, 0)
        self.assertEqual(self.cli(self.root, "add", "Personal").returncode, 0)
        self.assertEqual(self.titles(project_store(self.repo)), ["Was here first"])
        self.assertEqual(self.titles(self.home / ".outcomes" / "private"), ["Personal"])
        self.assertEqual(self.cli(self.root, "project", "push", "--publish").returncode, 1)

    def test_a_separate_clone_finds_the_projects_tree(self) -> None:
        _, store_dir = start(self.repo, home=self.home)
        other = self.clone("app-second-checkout")
        self.assertEqual(project_store(other, self.home), store_dir)
        self.assertEqual(start(other, home=self.home), ("already", store_dir))  # never a second tree
        # The same project under its SSH and HTTPS addresses; another project is not matched.
        git(self.repo, "remote", "set-url", "origin", "https://github.com/Acme/App.git")
        for url in ("git@github.com:acme/app", "ssh://git@github.com:22/acme/app.git"):
            git(other, "remote", "set-url", "origin", url)
            self.assertEqual(project_store(other, self.home), store_dir, url)
        git(other, "remote", "set-url", "origin", "git@github.com:acme/app-two.git")
        self.assertIsNone(project_store(other, self.home))

    def test_a_clone_gets_the_outcomes_from_the_remote(self) -> None:
        _, store_dir = start(self.repo, home=self.home)
        OutcomeStore(store_dir).create_outcome("Ship the thing")
        with self.assertRaisesRegex(ProjectError, "--publish"):
            share(store_dir)  # the remote may be someone else's repository
        self.assertEqual(git(self.origin, "for-each-ref", "refs/outcomes"), "")
        self.assertEqual(share(store_dir, publish=True)[0], "done")
        self.assertEqual(share(store_dir)[0], "skipped")  # nothing new: nothing to push

        self.assertEqual(git(self.origin, "for-each-ref", "--format=%(refname)", "refs/heads"), "refs/heads/main")
        elsewhere = self.clone("app-on-another-machine")
        other_home = self.root / "other-home"
        how, other_store = start(elsewhere, home=other_home)
        self.assertEqual(how, "cloned")
        self.assertEqual(self.titles(other_store), ["Ship the thing"])

    def with_traces(self, store_dir: Path) -> str:
        store = OutcomeStore(store_dir)
        step = store.create_outcome("Ship it", strategy="Written for readers",
                                    repos=[{"name": "app", "origin": str(self.origin), "localPath": "/secret/folder"}])["outcome"]["id"]
        store.capture_or_steer(step, "note", "A note for readers", source="pc-plugin")
        store.capture_or_steer(step, "note", "Continued on secret-host", source="outcomes-continue")
        store.record_checkpoint(step, session_id="secret-session", host_id="secret-host", cwd="/secret/folder",
                                last_decision="secret reply line")
        store.request_assignment(step, pane_id="secret-pane", session_id="secret-session")
        return step

    def published(self) -> str:
        """Everything reachable on the remote: every version of every file, and the commit messages."""
        revs = git(self.origin, "rev-list", "--objects", TREE_REF).split("\n")
        return "\n".join(git(self.origin, "cat-file", "-p", line.split(" ")[0]) for line in revs)

    def test_readers_get_what_was_written_and_no_traces_of_how_agents_ran(self) -> None:
        _, here = start(self.repo, home=self.home)
        step = self.with_traces(here)
        shown = preview(here)
        self.assertIn("A note for readers", shown)
        self.assertNotIn("secret", shown)
        self.assertEqual(git(self.origin, "for-each-ref", "refs/outcomes"), "")
        share(here, publish=True)
        self.assertIn("A note for readers", self.published())
        self.assertNotIn("secret", self.published())
        self.assertIn("nothing new", preview(here))
        # A checkpoint is no news to readers.
        OutcomeStore(here).record_checkpoint(step, session_id="secret-session", host_id="secret-host")
        self.assertEqual(share(here)[0], "skipped")

        _, there = start(self.clone("app-there"), home=self.root / "there-home")
        OutcomeStore(there).capture_or_steer(step, "note", "Added there", source="pc-plugin")
        self.assertIn("Added there", preview(there))
        share(there)
        share(here)
        mine = OutcomeStore(here)
        self.assertEqual([n["text"] for n in mine.get_node(step)["notes"]],
                         ["A note for readers", "Continued on secret-host", "Added there"])
        self.assertEqual(mine.get_node(step)["repos"][0]["localPath"], "/secret/folder")
        self.assertEqual(mine.get_node(step)["assignment"]["paneId"], "secret-pane")
        self.assertEqual(len(mine.list_checkpoints(step)), 2)
        self.assertNotIn("secret", self.published())

    def test_traces_published_before_can_be_retired_without_losing_them_here(self) -> None:
        _, here = start(self.repo, home=self.home)
        step = self.with_traces(here)
        git(here, "push", "-q", "origin", f"HEAD:{TREE_REF}")  # as version 0.6.1 did
        _, there = start(self.clone("app-there"), home=self.root / "there-home")
        self.assertEqual(len(OutcomeStore(there).list_checkpoints(step)), 1)
        share(here)
        self.assertIn("secret", self.published())  # the earlier versions still have them
        share(there, push=False)
        self.assertEqual(share(here, replace_history=True)[0], "done")
        self.assertNotIn("secret", self.published())
        OutcomeStore(there).capture_or_steer(step, "note", "Added there", source="pc-plugin")
        share(there)
        share(here, push=False)
        for tree in (here, there):
            store = OutcomeStore(tree)
            self.assertEqual(len(store.list_checkpoints(step)), 1)
            # A folder that arrived with a fetched tree is someone else's: never used there.
            self.assertEqual(store.get_node(step)["repos"][0].get("localPath"), "/secret/folder" if tree == here else None)
            self.assertEqual(store.get_node(step)["notes"][-1]["text"], "Added there")
        self.assertNotIn("secret", self.published())

    def test_two_machines_changing_the_tree_both_keep_their_steps(self) -> None:
        _, here = start(self.repo, home=self.home)
        OutcomeStore(here).create_outcome("Common ground")
        share(here, publish=True)
        _, there = start(self.clone("app-there"), home=self.root / "there-home")

        OutcomeStore(here).create_outcome("Made here")
        OutcomeStore(there).create_outcome("Made there")
        share(here)
        status, detail = share(there)  # the remote moved since: merged step by step, then pushed
        self.assertEqual(status, "done", detail)
        self.assertEqual(self.titles(there), ["Common ground", "Made here", "Made there"])
        self.assertEqual(share(here, push=False)[0], "done")
        self.assertEqual(self.titles(here), ["Common ground", "Made here", "Made there"])

    def test_existing_branch_migrates_in_place_with_unpublished_and_divergent_edits(self) -> None:
        old = self.home / ".outcomes" / "projects" / "app"
        git(self.repo, "worktree", "add", "--orphan", "-b", "outcomes", str(old))
        store = OutcomeStore(old)
        store.create_outcome("Shared")
        git(old, "push", "origin", "HEAD:refs/heads/outcomes")
        published = git(old, "rev-parse", "HEAD")
        _, other = start(self.clone("other"), home=self.root / "elsewhere")
        self.assertEqual(git(other, "rev-parse", "HEAD"), published)
        OutcomeStore(other).create_outcome("New client")
        share(other)
        store.create_outcome("Old client")
        git(old, "push", "origin", "HEAD:refs/heads/outcomes")
        last_old = git(old, "rev-parse", "HEAD")
        _, fresh = start(self.clone("during-transition"), home=self.root / "fresh")
        self.assertEqual(self.titles(fresh), ["New client", "Old client", "Shared"])
        store.create_outcome("Unpublished")
        local = git(old, "rev-parse", "HEAD")
        self.assertEqual(project_store(self.repo), old)
        self.assertEqual(start(self.repo, home=self.home), ("already", old))
        self.assertEqual(git(old, "rev-parse", "HEAD"), local)
        self.assertEqual(git(old, "branch", "--show-current"), "")
        self.assertEqual(git(self.repo, "rev-parse", TREE_REF), local)
        git(self.repo, "fsck", "--strict", "--no-dangling")
        self.assertEqual(git(self.repo, "for-each-ref", "refs/heads/outcomes"), "")
        share(old)
        self.assertEqual(git(self.origin, "rev-parse", "refs/heads/outcomes"), last_old)
        self.assertEqual(self.titles(old), ["New client", "Old client", "Shared", "Unpublished"])
        git(self.origin, "update-ref", "-d", "refs/heads/outcomes", last_old)
        share(other, push=False)
        self.assertEqual(self.titles(other), self.titles(old))
        OutcomeStore(other).create_outcome("After retirement")
        share(other)
        self.assertEqual(git(self.origin, "for-each-ref", "refs/heads/outcomes"), "")

    def test_code_branch_named_outcomes_is_not_a_store(self) -> None:
        git(self.repo, "switch", "-c", "outcomes")
        git(self.repo, "push", "origin", "outcomes")
        head = git(self.repo, "rev-parse", "HEAD")
        self.assertIsNone(project_store(self.repo))
        _, data = start(self.repo, home=self.home)
        OutcomeStore(data).create_outcome("Own tree")
        share(data, publish=True)
        self.assertEqual(git(self.origin, "rev-parse", "refs/heads/outcomes"), head)
        self.assertEqual(git(self.repo, "status", "--porcelain"), "")
        self.assertFalse((data / "code.txt").exists())

    def test_invalid_remote_ref_does_not_replace_or_seed_a_tree(self) -> None:
        _, here = start(self.repo, home=self.home)
        OutcomeStore(here).create_outcome("Local")
        git(self.origin, "update-ref", TREE_REF, "main")
        with self.assertRaises(ProjectError):
            share(here)
        self.assertEqual(self.titles(here), ["Local"])
        elsewhere = self.clone("elsewhere")
        with self.assertRaises(ProjectError):
            start(elsewhere, home=self.root / "elsewhere-home")
        self.assertIsNone(project_store(elsewhere))
        self.assertEqual(git(self.origin, "rev-parse", TREE_REF), git(self.origin, "rev-parse", "main"))

    def test_unreachable_remote_is_not_an_empty_project(self) -> None:
        git(self.repo, "remote", "set-url", "origin", str(self.root / "missing"))
        with self.assertRaises(ProjectError):
            start(self.repo, home=self.home)
        self.assertIsNone(project_store(self.repo))
        git(self.repo, "remote", "remove", "origin")
        _, data = start(self.repo, home=self.home)
        git(self.repo, "remote", "add", "origin", str(self.root / "missing"))
        with self.assertRaises(ProjectError):
            share(data, push=False)
        with self.assertRaises(ProjectError):
            share(data)

    def test_this_machines_tree_moves_into_the_repository_with_its_history(self) -> None:
        machine = self.home / ".outcomes" / "store"
        old = OutcomeStore(machine)
        old.create_outcome("Made before the move")
        commits = int(git(machine, "rev-list", "--count", "HEAD"))

        how, store_dir = adopt_machine_store(self.repo, machine, home=self.home)
        self.assertEqual(how, "adopted")
        self.assertEqual(self.titles(store_dir), ["Made before the move"])
        self.assertEqual(int(git(self.repo, "rev-list", "--count", TREE_REF)), commits)
        # The old place still works for everything that knows it, and writes land in the repository.
        self.assertTrue(machine.is_symlink())
        OutcomeStore(machine).create_outcome("Made after the move")
        self.assertEqual(self.titles(project_store(self.repo)), ["Made after the move", "Made before the move"])
        self.assertEqual(int(git(self.repo, "rev-list", "--count", TREE_REF)), commits + 1)
        # The old folder is kept, and a second run is a no-op.
        self.assertTrue((self.home / ".outcomes" / "store.before-app" / "nodes").is_dir())
        self.assertEqual(adopt_machine_store(self.repo, machine, home=self.home), ("already", store_dir))

    def test_a_repository_with_outcomes_of_its_own_is_not_overwritten(self) -> None:
        start(self.repo, home=self.home)
        machine = self.home / ".outcomes" / "store"
        OutcomeStore(machine).create_outcome("Machine tree")
        with self.assertRaises(ProjectError):
            adopt_machine_store(self.repo, machine, home=self.home)
        self.assertFalse(machine.is_symlink())


if __name__ == "__main__":
    unittest.main()
