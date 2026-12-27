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

    def sync(self, store, flag="--sync"):
        result = subprocess.run([sys.executable, CLI, "--store", store.root, "--json", "board", flag],
                                cwd=store.root, text=True, capture_output=True, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        json.loads(result.stdout)

    def test_direct_reply_broadcast_and_separate_git_history(self):
        self.code.write_text("staged")
        git(self.repo, "update-index", "code.txt")
        staged = git(self.repo, "write-tree")
        self.code.write_text("unfinished")
        tree = git(self.origin, "rev-parse", TREE_REF)

        self.sync(self.a)
        direct = board.post(self.a, "one", "Can I use the tablet?", to="two", ttl="1h")
        public = board.post(self.a, "one", "New build ready")
        self.sync(self.a)
        self.sync(self.b)
        self.assertCountEqual(board.read(self.b, "two"), [direct, public])
        self.assertEqual(board.read(self.b, "root"), [public])
        reply = board.post(self.b, "two", "Yes", reply_to=direct["id"])
        self.sync(self.b)
        self.sync(self.a)
        self.assertCountEqual(board.read(self.a, "one"), [direct, public, reply])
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
        old = board.post(self.a, "one", "private history")
        self.sync(self.a)
        worker = board.post(self.a, "one", "private task", to="two", to_worker="run:first")
        answer = board.post(self.a, "two", "private answer", worker="run:first", reply_to=worker["id"])
        followup = board.post(self.a, "two", "private followup", reply_to=old["id"])
        self.sync(self.a)
        self.sync(self.a, "--local")
        paused = board.post(self.a, "one", "private while paused")
        self.sync(self.a)
        visible = board.post(self.a, "one", "shared after resuming")
        with patch.object(board, "_now", return_value=datetime.now(timezone.utc) - timedelta(minutes=5)):
            board.post(self.a, "one", "private expired", ttl="1m")
        self.sync(self.a)
        self.sync(self.b)
        self.assertCountEqual(board.read(self.a), [old, worker, answer, followup, paused, visible])
        self.assertEqual(board.read(self.b), [visible])
        history = git(self.origin, "log", "-p", BOARD)
        self.assertIn(visible["text"], history)
        self.assertNotIn("private ", history)

    def test_scheduled_sync_and_forwarding_through_project_checkout(self):
        self.sync(self.a, "--sync-if-enabled")
        private = board.post(self.a, "one", "not yet enabled")
        self.sync(self.a)
        git(self.repo, "config", "outcomes.boardForward", "true")
        git(self.b.root, "remote", "add", "coordinator", self.repo)
        git(self.b.root, "config", "outcomes.boardRemote", "coordinator")
        self.sync(self.b)
        post = board.post(self.b, "two", "worker post", to="one")
        self.sync(self.b, "--sync-if-enabled")
        self.sync(self.a, "--sync-if-enabled")
        self.assertCountEqual(board.read(self.a), [private, post])
        observer = self.clone("observer")
        self.sync(observer)
        self.assertEqual(board.read(observer), [post])
        reply = board.post(observer, "one", "received", reply_to=post["id"])
        self.sync(observer)
        self.sync(self.a)
        self.sync(self.b)
        self.assertEqual(board.read(self.b), [post, reply])
        self.sync(self.b, "--local")
        board.post(self.b, "two", "local only")
        self.sync(self.b, "--sync-if-enabled")
        self.sync(self.a)
        self.assertCountEqual(board.read(self.a), [private, post, reply])

    def test_redirected_remote_does_not_receive_queued_posts(self):
        self.sync(self.a)
        pending = board.post(self.a, "one", "queued")
        other = self.home / "other.git"
        git(self.home, "init", "--bare", other)
        git(self.repo, "remote", "set-url", "origin", other)
        result = subprocess.run([sys.executable, CLI, "--store", self.a.root, "board", "--sync-if-enabled"],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("destination changed", result.stderr)
        self.assertEqual(git(other, "for-each-ref"), "")
        git(self.repo, "remote", "set-url", "origin", self.origin)
        self.sync(self.a)
        self.sync(self.b)
        self.assertEqual(board.read(self.b), [pending])

    def test_concurrent_publishers_converge_without_duplicates(self):
        self.sync(self.a)
        self.sync(self.b)
        posts = [board.post(self.a, "one", "First"), board.post(self.b, "two", "Second")]
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(self.sync, (self.a, self.b)))
        # Check origin before either publisher gets another chance to repair a lost push.
        observer = self.clone("observer")
        for store in (observer, self.a, self.b):
            self.sync(store)
            self.assertCountEqual(board.read(store), posts)
