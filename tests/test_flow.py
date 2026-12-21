"""Running a step's workflow through its agent: Next and Autopilot (outcomes_core.flow)."""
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

    # -- Autopilot ----------------------------------------------------------------

    def start_autopilot(self, stage_from: str) -> None:
        """Autopilot on, the step at `stage_from`, and the user's Next taken by the agent."""
        self.store.set_oh_stage(self.step, stage_from)
        self.store.set_autopilot(self.step, True)
        flow.request_next(self.store, self.step, source="test")
        self.assertTrue(flow.due(self.store, self.step, taken_by="agent")["due"])

    def checkpoint(self, blocker: str = "") -> None:
        self.store.record_checkpoint(self.step, session_id="s", host_id="h", open_blocker=blocker)

    def test_a_turn_that_ended_without_the_requested_stage_recorded_does_not_advance(self) -> None:
        self.start_autopilot("aim")  # asked for problem-space
        # The turn ends, the agent never recorded the stage.
        res = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.assertFalse(res["due"])
        self.assertIn("problem space", res["waiting"])
        self.assertIn("problem space", self.node()["autopilotWait"])
        self.assertEqual(self.node()["request"]["stage"], "problem-space")  # nothing newer was asked
        self.assertEqual(self.node()["ohStage"], "aim")

    def test_b_a_turn_that_recorded_the_stage_with_no_blocker_advances(self) -> None:
        self.start_autopilot("aim")
        self.store.set_oh_stage(self.step, "problem-space")
        self.checkpoint()
        res = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.assertTrue(res["due"])
        self.assertEqual(res["stage"], "problem-statement")
        self.assertEqual(res["text"], "Run the problem-statement skill for this step (read skill://problem-statement first).")
        # It went out with the same call: nothing is left waiting, and nothing is "waiting on the user".
        self.assertIsNone(flow.pending_request(self.node()))
        self.assertNotIn("autopilotWait", self.node())
        # The next turn that records its stage carries on again, without any input.
        self.store.set_oh_stage(self.step, "problem-statement")
        self.assertEqual(flow.due(self.store, self.step, turn_end=True, taken_by="agent")["stage"], "problem-weave")

    def test_c_an_open_blocker_stops_it(self) -> None:
        self.start_autopilot("aim")
        self.store.set_oh_stage(self.step, "problem-space")
        self.checkpoint("Which repo is this for?")
        res = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.assertFalse(res["due"])
        self.assertEqual(res["waiting"], "Waiting for you: Which repo is this for?")
        # The plugin's own end-of-turn checkpoint does not close the question the agent raised.
        self.store.record_checkpoint(self.step, session_id="s", host_id="h", keep_blocker=True)
        self.assertFalse(flow.due(self.store, self.step, turn_end=True, taken_by="agent")["due"])
        # An answered question is cleared by a checkpoint that does not carry it.
        self.checkpoint()
        self.assertTrue(flow.due(self.store, self.step, turn_end=True, taken_by="agent")["due"])

    def test_d_when_the_next_stage_is_ship_it_stops_and_never_sends_ship(self) -> None:
        self.start_autopilot("solution-space")  # asked for execute
        self.store.set_oh_stage(self.step, "execute")
        res = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.assertFalse(res["due"])
        self.assertEqual(res["waiting"], flow.READY_TO_SHIP)
        self.assertIsNone(flow.pending_request(self.node()))
        self.assertEqual(self.node()["request"]["stage"], "execute")

    def test_autopilot_off_or_a_turn_nobody_asked_for_does_nothing(self) -> None:
        self.store.set_oh_stage(self.step, "aim")
        self.assertEqual(flow.due(self.store, self.step, turn_end=True), {"due": False, "waiting": ""})
        self.store.set_autopilot(self.step, True)
        self.assertEqual(flow.due(self.store, self.step, turn_end=True), {"due": False, "waiting": ""})

    def test_a_paused_step_stops_autopilot(self) -> None:
        self.start_autopilot("aim")
        self.store.set_oh_stage(self.step, "problem-space")
        self.store.capture_or_steer(self.step, "pause", "")
        res = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.assertFalse(res["due"])
        self.assertEqual(res["waiting"], "The step is paused.")


if __name__ == "__main__":
    unittest.main()
