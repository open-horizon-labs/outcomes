"""Running a step's workflow through its agent: Next (outcomes_core.flow)."""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, Dict

from outcomes_core import OutcomeStore, flow


class FlowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = OutcomeStore(self.root / "store", git_commit=False)
        self.step = self.store.create_outcome("Ship the flow", strategy="s")["outcome"]["id"]

    def node(self) -> Dict[str, Any]:
        return self.store.get_node(self.step)

    def test_next_asks_for_the_stage_after_the_current_one_and_is_taken_once(self) -> None:
        self.store.set_oh_stage(self.step, "problem-statement")
        res = flow.request_next(self.store, self.step, source="test")
        self.assertEqual(res["stage"], "problem-weave")
        # A second click while it waits does not skip a stage.
        again = flow.request_next(self.store, self.step, source="test")
        self.assertFalse(again["created"])
        self.assertEqual(flow.pending_request(self.node())["stage"], "problem-weave")

        first = flow.due(self.store, self.step, taken_by="a")
        self.assertTrue(first["due"])
        self.assertEqual(first["text"], "Run the problem-weave skill for this step (read skill://problem-weave first).")
        self.assertEqual(flow.due(self.store, self.step, taken_by="b"), {"due": False})
        self.assertIsNone(flow.pending_request(self.node()))

    def test_two_sessions_asking_at_once_take_the_request_once(self) -> None:
        flow.request_next(self.store, self.step, source="test")
        got = []

        def ask(who: str) -> None:
            # Another process has its own store object; the lock is on the tree, not the object.
            got.append(flow.due(OutcomeStore(self.root / "store", git_commit=False), self.step, taken_by=who))

        threads = [threading.Thread(target=ask, args=(f"s{i}",)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sum(1 for g in got if g["due"]), 1)

    def test_last_stage_has_no_next(self) -> None:
        self.store.set_oh_stage(self.step, "ship")
        self.assertFalse(flow.request_next(self.store, self.step, source="test")["requested"])
        self.assertIsNone(flow.pending_request(self.node()))


if __name__ == "__main__":
    unittest.main()
