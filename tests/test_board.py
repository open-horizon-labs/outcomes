"""A local message can reach another step without changing the work on either step."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from outcomes_core import OutcomeError, OutcomeStore, ValidationError, board

CLI = Path(__file__).resolve().parents[1] / "cli" / "outcomes.py"
START = datetime(2026, 3, 14, 23, 59, 50, 250000, tzinfo=timezone.utc)


class BoardTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "tree"
        self.git = self.root / ".git"
        self.git.mkdir(parents=True)
        self.store = OutcomeStore(self.root, git_commit=False)
        self.store.create_outcome("Coordinator", outcome_id="root")
        self.store.create_outcome("First worker", outcome_id="one", parent_id="root")
        self.store.create_outcome("Second worker", outcome_id="two", parent_id="root")
        self.path = self.git / "outcomes-board.json"

    def cli(self, *args: str, root: Path | None = None, text: bool = False, fail: bool = False):
        command = [sys.executable, str(CLI), "--store", str(root or self.root)]
        if not text:
            command.append("--json")
        done = subprocess.run([*command, "board", *args], capture_output=True, text=True, timeout=10)
        if fail:
            self.assertNotEqual(done.returncode, 0, args)
            self.assertNotIn("Traceback", done.stderr)
            self.assertNotIn("\x1b", done.stderr)
            return done.stderr
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout if text else json.loads(done.stdout)

    def test_cli_read_and_post_do_not_create_upgrade_or_publish_a_tree(self) -> None:
        missing = self.root.parent / "missing"
        self.cli(root=missing, fail=True)
        self.assertFalse(missing.exists())
        old = self.root / "nodes/one.json"
        node = json.loads(old.read_text())
        node.pop("refs")
        old.write_text(json.dumps(node))

        def shared_files() -> dict:
            return {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file() and self.git not in p.parents}

        before = shared_files()
        self.assertEqual(self.cli("one"), {"messages": []})
        self.assertFalse(self.path.exists())
        sent = self.cli("one", "--post", "Schema changed\nSee v2", "--sender", "Reviewer", "--to", "two")["message"]
        self.assertEqual(self.cli("two"), {"messages": [sent]})
        answer = self.cli("two", "--post", "Already acted", "--reply-to", sent["id"], "--ttl", "2h")["message"]
        self.assertEqual((answer["fromStep"], answer["toStep"], answer["replyTo"]), ("two", "one", sent["id"]))
        shown = self.cli("one", text=True)
        for part in ("Reviewer", "Schema changed", "See v2", sent["id"], "Already acted", answer["expiresAt"]):
            self.assertIn(part, shown)
        self.assertEqual(shared_files(), before)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_explicit_addresses_never_degrade_to_broadcasts(self) -> None:
        for args in (("--post", "hi"), ("one", "--sender", "me"), ("one", "--ttl", "1h"),
                     ("one", "--to", "two"), ("one", "--post", "hi", "--to", ""),
                     ("one", "--post", "hi", "--reply-to", ""), ("one", "--post", "hi", "--to", "absent"),
                     ("one", "--post", "hi", "--to", "two", "--reply-to", "abc"),
                     ("absent", "--post", "hi"), ("absent",), ("one\x1b[2J",)):
            with self.subTest(args=args):
                self.cli(*args, fail=True)
        self.assertFalse(self.path.exists())

    def test_exact_worker_requires_live_unambiguous_local_evidence(self) -> None:
        session = {"sessionId": "a", "working": True}
        helper = {"run": "b", "name": "Build", "working": True}
        report = {"coverage": "complete", "workers": {"one": [session]}, "helpers": {"two": [helper]}}
        self.assertEqual(board.recipient(report, "one", "current"), "session:a")
        self.assertEqual(board.recipient(report, "two", "current"), "run:b")
        for target in ("session:a", "run:expired", "Build", ""):
            with self.assertRaises(ValidationError):
                board.recipient(report, "two", target)
        report["helpers"]["one"] = [dict(helper, run="other")]
        with self.assertRaisesRegex(ValidationError, "Multiple workers"):
            board.recipient(report, "one", "current")
        self.assertEqual(board.recipient(report, "one", "run:other"), "run:other")
        session["working"] = False
        with self.assertRaises(ValidationError):
            board.recipient(report, "one", "session:a")
        for coverage in ("unavailable", "partial"):
            with self.assertRaisesRegex(ValidationError, "incomplete"):
                board.recipient(dict(report, coverage=coverage), "two", "run:b")

    def test_replacement_helper_does_not_inherit_a_predecessors_post_or_reply(self) -> None:
        msg = board.post(self.store, "one", "Use v2", to="two", to_worker="run:first")
        self.assertEqual(self.cli("two")["messages"], [])
        self.assertEqual(self.cli("two", "--worker", "run:replacement")["messages"], [])
        self.assertEqual(self.cli("two", "--worker", "run:first")["messages"], [msg])
        self.cli("two", "--worker", "run:replacement", "--reply-to", msg["id"], "--post", "wrong", fail=True)
        answer = self.cli("two", "--worker", "run:first", "--reply-to", msg["id"], "--post", "ok")["message"]
        self.assertEqual(self.cli("one")["messages"], [msg, answer])
        same = board.post(self.store, "one", "internal", to="one", to_worker="session:a")
        self.assertNotIn(same, board.read(self.store, "one", worker="session:b"))
        self.assertIn(same, board.read(self.store, "one", worker="session:a"))
        self.cli("one", "--post", "never broadcast", "--to-worker", "current", fail=True)
        self.assertEqual(board.read(self.store), [msg, answer, same])

    def test_visibility_is_exact_and_replies_go_only_to_the_author_step(self) -> None:
        public = board.post(self.store, "one", "Use v2")
        direct = board.post(self.store, "one", "Please check v2", to="two")
        with self.assertRaises(ValidationError):
            board.post(self.store, "root", "Not my message", reply_to=direct["id"])
        answer = board.post(self.store, "two", "Disagree: still need v1", reply_to=public["id"])
        self.assertEqual(answer["toStep"], "one")
        self.assertEqual(board.read(self.store, "root"), [public])
        for step in (None, "one", "two"):
            self.assertEqual(board.read(self.store, step), [public, direct, answer])

    def test_expiry_is_exclusive_inherited_and_only_pruned_on_the_next_write(self) -> None:
        with patch.object(board, "_now", return_value=START) as clock:
            keep = board.post(self.store, "root", "Permanent")
            parent = board.post(self.store, "one", "Temporary", ttl="30s")
            clock.return_value = START + timedelta(seconds=10)
            inherited = board.post(self.store, "two", "Adopted", reply_to=parent["id"])
            capped = board.post(self.store, "two", "Challenge", reply_to=parent["id"], ttl="1d")
            shorter = board.post(self.store, "one", "Noted", reply_to=capped["id"], ttl="2s")
            self.assertEqual(inherited["expiresAt"], parent["expiresAt"])
            self.assertEqual(capped["expiresAt"], parent["expiresAt"])
            self.assertEqual(shorter["toStep"], "two")
            untouched = self.path.read_bytes()
            clock.return_value = START + timedelta(milliseconds=29999)
            self.assertEqual(board.read(self.store), [keep, parent, inherited, capped])
            clock.return_value = START + timedelta(seconds=30)
            self.assertEqual(board.read(self.store), [keep])
            with self.assertRaisesRegex(ValidationError, "expired"):
                board.post(self.store, "two", "Too late", reply_to=parent["id"])
            self.assertEqual(self.path.read_bytes(), untouched)
            with self.path.open() as prior:
                fresh = board.post(self.store, "two", "New", ttl="10m")
                self.assertIn("Temporary", prior.read())  # Replacement, not an in-place truncate.
            self.assertNotIn("Temporary", self.path.read_text())
            self.assertEqual(board.read(self.store), [keep, fresh])
            clock.return_value += timedelta(days=3650)
            self.assertEqual(board.read(self.store), [keep])

    def test_same_steps_on_a_different_tree_have_a_separate_worktree_board(self) -> None:
        other = self.root.parent / "other"
        private = self.root.parent / "metadata"
        private.mkdir()
        other.mkdir()
        (other / ".git").write_text("gitdir: ../metadata\n")
        second = OutcomeStore(other, git_commit=False)
        second.create_outcome("Same ID", outcome_id="one")
        original = board.post(self.store, "one", "First store")
        self.assertEqual(self.cli(root=other), {"messages": []})
        self.cli("one", "--post", "Not here", "--reply-to", original["id"], root=other, fail=True)
        posted = self.cli("one", "--post", "Other store", root=other)["message"]
        self.assertTrue((private / self.path.name).is_file())
        self.assertEqual(board.read(second), [posted])
        self.assertEqual(board.read(self.store), [original])

    def test_reject_bad_ttls_empty_text_and_terminal_controls(self) -> None:
        for ttl in ("0s", "-1m", "3", "1.5h", "2h3m", "", "1d\n", "9" * 100 + "d"):
            with self.subTest(ttl=ttl), self.assertRaisesRegex(ValidationError, "--ttl"):
                board.post(self.store, "one", "hi", ttl=ttl)
        for text in (" \t\n", "\x1b[2Jerase", "\x9b2J", "a\rb", "a\u202eb", "x" * 4097):
            with self.subTest(text=text), self.assertRaises(ValidationError):
                board.post(self.store, "one", text)
        for sender in ("", "   ", "fake\nheader", "\x1b[2J", "x" * 129):
            with self.subTest(sender=sender), self.assertRaises(ValidationError):
                board.post(self.store, "one", "hi", sender=sender)
        self.assertFalse(self.path.exists())

    def test_corrupt_board_is_not_displayed_or_overwritten(self) -> None:
        sent = board.post(self.store, "one", "safe")
        sent["text"] = "\x1b[2J"
        corrupt = json.dumps({"messages": [sent]})
        self.path.write_text(corrupt)
        self.cli(text=True, fail=True)
        with self.assertRaises(OutcomeError):
            board.post(self.store, "two", "New")
        self.assertEqual(self.path.read_text(), corrupt)

    def test_concurrent_publishers_on_independent_store_handles_keep_every_post(self) -> None:
        ready = threading.Barrier(8, timeout=5)

        def publish(index: int) -> dict:
            store = OutcomeStore(self.root, initialize=False)
            ready.wait()
            return board.post(store, "one", f"Message {index}")

        with ThreadPoolExecutor(max_workers=8) as pool:
            sent = list(pool.map(publish, range(8)))
        self.assertEqual(len({m["id"] for m in sent}), 8)
        self.assertCountEqual(board.read(self.store), sent)
