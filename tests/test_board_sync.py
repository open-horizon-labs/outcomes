"""Two project checkouts exchange new board posts, not their private history."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from outcomes_core import OutcomeStore, board
from outcomes_core.project import TREE_REF, start
from outcomes_core.store import OutcomeError

CLI = Path(__file__).resolve().parents[1] / "cli" / "outcomes.py"
BOARD = "refs/outcomes/board"


def git(repo, *args):
    return subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True, text=True).stdout.strip()


class BoardSyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = patch.dict(os.environ, HOME=str(self.home), GIT_CONFIG_GLOBAL=os.devnull,
                         GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.org",
                         GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.org")
        env.start()
        self.addCleanup(env.stop)
        self.origin = self.home / "origin.git"
        git(self.home, "init", "--bare", "-b", "main", self.origin)
        self.a = self.clone("a")
        self.repo = self.home / "a"
        self.code = self.repo / "code.txt"
        self.code.write_text("initial")
        git(self.repo, "update-index", "--add", "code.txt")
        self.head = git(self.repo, "commit-tree", git(self.repo, "write-tree"), "-m", "code")
        git(self.repo, "update-ref", "HEAD", self.head)
        for step in ("root", "one", "two"):
            self.a.create_outcome(step, outcome_id=step, parent_id=None if step == "root" else "root")
        git(self.repo, "push", "origin", "main", f"{git(self.repo, 'rev-parse', TREE_REF)}:{TREE_REF}")
        self.b = self.clone("b")

    def clone(self, name):
        repo = self.home / name
        git(self.home, "clone", "-q", self.origin, repo)
        _, path = start(repo, home=self.home / f"{name}-home")
        return OutcomeStore(path)

    def cli(self, store, *args):
        result = subprocess.run([sys.executable, CLI, "--store", store.root, "--json", "board", *args],
                                cwd=store.root, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        return json.loads(result.stdout)

    def test_direct_reply_broadcast_and_separate_git_history(self):
        self.code.write_text("staged")
        git(self.repo, "update-index", "code.txt")
        staged = git(self.repo, "write-tree")
        self.code.write_text("unfinished")
        tree = git(self.origin, "rev-parse", TREE_REF)

        self.cli(self.a, "--sync")
        self.cli(self.b, "--sync")
        direct = self.cli(self.a, "one", "--to", "two", "--post", "Can I use the tablet?", "--ttl", "1h")["message"]
        self.assertEqual(self.cli(self.b, "two", "--cached")["messages"], [])
        self.assertEqual(self.cli(self.b, "two")["messages"], [direct])
        public = self.cli(self.a, "one", "--post", "New build ready")["message"]
        self.assertCountEqual(self.cli(self.b, "two")["messages"], [direct, public])
        self.assertEqual(board.read(self.b, "root"), [public])
        reply = self.cli(self.b, "two", "--reply-to", direct["id"], "--post", "Yes")["message"]
        self.assertCountEqual(self.cli(self.a, "one")["messages"], [direct, public, reply])
        self.assertEqual(board.read(self.a, "root"), [public])
        self.assertEqual(reply["expiresAt"], direct["expiresAt"])
        with patch.object(board, "_now", return_value=datetime.now(timezone.utc) + timedelta(hours=2)):
            self.assertEqual(board.read(self.a), [public])

        for path in (self.repo, self.home / "b", self.origin):
            self.assertEqual(git(path, "rev-parse", "main"), self.head)
            self.assertEqual(git(path, "rev-parse", TREE_REF), tree)
        self.assertEqual(git(self.repo, "write-tree"), staged)
        self.assertEqual(self.code.read_text(), "unfinished")
        self.assertEqual(git(self.a.root, "status", "--porcelain"), "")

    def test_local_threads_and_expired_posts_never_reach_origin(self):
        offline = self.origin.rename(self.home / "offline.git")
        old = board.post(self.a, "one", "private history")
        self.assertEqual(board.read(self.a), [old])
        offline.rename(self.origin)
        self.cli(self.a, "--sync")
        self.cli(self.b, "--sync")
        self.origin.rename(offline)
        worker = board.post(self.a, "one", "private task", to="two", to_worker="run:first")
        answer = board.post(self.a, "two", "private answer", worker="run:first", reply_to=worker["id"])
        followup = board.post(self.a, "two", "private followup", reply_to=old["id"])
        self.cli(self.a, "--local")
        paused = board.post(self.a, "one", "private while paused")
        self.assertCountEqual(board.read(self.a), [old, worker, answer, followup, paused])
        offline.rename(self.origin)
        self.cli(self.a, "--sync")
        visible = board.post(self.a, "one", "shared after resuming")
        self.origin.rename(offline)
        with patch.object(board, "_now", return_value=datetime.now(timezone.utc) - timedelta(minutes=5)):
            with self.assertRaisesRegex(OutcomeError, "saved|queued"):
                board.post(self.a, "one", "private expired", ttl="1m")
        offline.rename(self.origin)
        self.assertCountEqual(board.read(self.a), [old, worker, answer, followup, paused, visible])
        self.assertEqual(board.read(self.b), [visible])
        history = git(self.origin, "log", "-p", BOARD)
        self.assertIn(visible["text"], history)
        self.assertNotIn("private ", history)

    def test_read_forwards_through_project_checkout(self):
        private = board.post(self.a, "one", "not yet enabled")
        self.cli(self.a, "--sync")
        observer = self.clone("observer")
        self.cli(observer, "--sync")
        git(self.repo, "config", "outcomes.boardForward", "true")
        git(self.b.root, "remote", "add", "coordinator", self.repo)
        git(self.b.root, "config", "outcomes.boardRemote", "coordinator")
        self.cli(self.b, "--sync")
        post = board.post(self.b, "two", "worker post", to="one")
        self.assertEqual(board.read(observer), [])
        self.assertCountEqual(board.read(self.a), [private, post])
        self.assertEqual(board.read(observer), [post])
        reply = board.post(observer, "one", "received", reply_to=post["id"])
        self.assertCountEqual(board.read(self.a), [private, post, reply])
        self.assertEqual(board.read(self.b), [post, reply])
        self.cli(self.b, "--local")
        board.post(self.b, "two", "local only")
        self.assertCountEqual(board.read(self.a), [private, post, reply])

    def test_read_retries_queued_post_only_at_original_destination(self):
        self.cli(self.a, "--sync")
        self.cli(self.b, "--sync")
        offline = self.origin.rename(self.home / "offline.git")
        with self.assertRaisesRegex(OutcomeError, "saved|queued"):
            board.post(self.a, "one", "sent while offline")
        saved, = self.cli(self.a, "one", "--cached")["messages"]
        self.assertEqual(saved["text"], "sent while offline")
        offline.rename(self.origin)
        other = self.home / "other.git"
        git(self.home, "init", "--bare", other)
        git(self.repo, "remote", "set-url", "origin", other)
        with self.assertRaisesRegex(OutcomeError, "destination changed"):
            board.read(self.a)
        self.assertEqual(git(other, "for-each-ref"), "")
        git(self.repo, "remote", "set-url", "origin", self.origin)
        self.assertEqual(board.read(self.b), [])
        pending, = board.read(self.a)
        self.assertEqual(pending["text"], "sent while offline")
        self.assertEqual(board.read(self.b), [pending])

    def test_concurrent_publishers_converge_without_duplicates(self):
        observer = self.clone("observer")
        for store in (observer, self.a, self.b):
            self.cli(store, "--sync")
        with ThreadPoolExecutor(max_workers=2) as pool:
            posts = list(pool.map(board.post, (self.a, self.b), ("one", "two"), ("First", "Second")))
        # Check origin before either publisher gets another chance to repair a lost push.
        for store in (observer, self.a, self.b):
            self.assertCountEqual(board.read(store), posts)
