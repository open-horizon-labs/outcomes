"""Running a step's workflow through its agent: Next, Autopilot and Wrap-up (outcomes_core.flow)."""
from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any, Dict
from unittest.mock import patch

from outcomes_core import ConflictError, OutcomeStore, ValidationError, WorktreeRegistry, flow, stateofplay
from outcomes_core.hydration import dirty_worktrees_for_outcome

from tests.test_outcomes import _init_git_repo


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
        self.assertEqual(res["stage"], "solution-space")
        # A second click while it waits does not skip a stage.
        again = flow.request_next(self.store, self.step, source="test")
        self.assertFalse(again["created"])
        self.assertEqual(flow.pending_request(self.node())["stage"], "solution-space")

        first = flow.due(self.store, self.step, taken_by="a")
        self.assertTrue(first["due"])
        self.assertEqual(first["text"], flow.stage_request_text("solution-space"))
        self.assertIn("skill://simulate", first["text"])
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

    def test_exact_stage_runs_without_marking_progress_and_only_for_its_target(self) -> None:
        self.store.set_oh_stage(self.step, "solution-space")
        for stage in ("solution-space", "aim", "ship"):
            with self.subTest(stage=stage):
                args = dict(source="tern", stage=stage, pane_id="p", session_id="s")
                res = flow.request_next(self.store, self.step, **args)
                self.assertTrue(res["created"])
                self.assertFalse(flow.request_next(self.store, self.step, **args)["created"])
                self.assertEqual(self.node()["ohStage"], "solution-space")
                for pane, session in (("", ""), ("", "s"), ("p", ""), ("q", "s"), ("p", "other")):
                    self.assertFalse(flow.due(self.store, self.step, pane_id=pane, taken_by=session, turn_end=True)["due"])
                self.assertIsNone(self.store.take_request(self.step, "s"))
                delivery = flow.due(self.store, self.step, pane_id="p", taken_by="s")
                self.assertEqual(delivery["kind"], "next")
                self.assertEqual(delivery["requestId"], res["requestId"])
                self.assertEqual(delivery["text"], flow.stage_request_text(stage))
                self.assertEqual(self.node()["ohStage"], "solution-space")

    def test_invalid_stage_and_competing_pending_requests_do_not_displace_work(self) -> None:
        with self.assertRaises(ValidationError):
            flow.request_next(self.store, self.step, source="tern", stage="solution")
        flow.request_next(self.store, self.step, source="tern", stage="execute", pane_id="p")
        first = self.node()["request"]
        for stage, pane in (("ship", "p"), ("execute", "q")):
            with self.assertRaises(ConflictError):
                flow.request_next(self.store, self.step, source="tern", stage=stage, pane_id=pane)
        with self.assertRaises(ConflictError):
            flow.request_wrap_up(self.store, self.step, source="test")
        self.assertEqual(self.node()["request"], first)

    def claim(self, pane: str = "p", session: str = "s", **kw: Any) -> Dict[str, Any]:
        return flow.due(self.store, self.step, pane_id=pane, taken_by=session, accept_assignment=True, **kw)

    def finish(self, assignment_id: str, session: str = "s", success: bool = True) -> bool:
        return self.store.finish_assignment(self.step, assignment_id=assignment_id, session_id=session, success=success)

    def test_ack_is_a_single_owner_only_reply_before_the_requested_skill(self) -> None:
        self.store.request_assignment(self.step, pane_id="p", session_id="s")
        assignment_id = self.node()["assignment"]["id"]
        self.assertFalse(self.finish(assignment_id))
        stage = flow.request_next(self.store, self.step, source="tern", stage="solution-space")
        request = self.node()["request"]
        self.assertFalse(flow.due(self.store, self.step, pane_id="other", taken_by="s")["due"])
        self.assertFalse(self.claim("other", "s")["due"])
        self.assertFalse(self.claim("p", "other")["due"])
        ack = self.claim()
        self.assertEqual(ack["kind"], "ack")
        self.assertEqual(ack["requestId"], assignment_id)
        self.assertIn("Do not start work", ack["text"])
        self.assertNotIn("stage", ack)
        self.assertFalse(self.finish(assignment_id, "other"))
        self.assertFalse(flow.due(self.store, self.step, pane_id="p", taken_by="s", turn_end=True)["due"])
        self.assertFalse(self.claim(turn_end=True)["due"])
        self.assertIsNone(self.store.take_request(self.step, "s", pane_id="p"))
        self.assertEqual(self.node()["request"], request)
        self.assertTrue(self.finish(assignment_id))
        self.assertFalse(self.finish(assignment_id, success=False))
        self.assertTrue(self.node()["assignment"]["answeredAt"])
        self.assertFalse(self.claim("p", "other")["due"])
        self.assertEqual(self.claim()["requestId"], stage["requestId"])
        self.assertFalse(self.claim()["due"])

    def test_idle_request_watcher_gets_assignment_without_a_stage(self) -> None:
        self.store.request_assignment(self.step, pane_id="p", session_id="s")
        # A running extension only polls on revision changes with an untaken request.
        self.assertFalse(self.node()["request"].get("takenAt"))
        self.assertIsNone(flow.pending_request(self.node()))
        self.assertFalse(flow.due(self.store, self.step, pane_id="p", taken_by="other")["due"])
        self.assertEqual(flow.due(self.store, self.step, pane_id="p", taken_by="s")["kind"], "ack")
        self.assertNotIn("request", self.node())
        self.assertFalse(flow.due(self.store, self.step, pane_id="p", taken_by="s", turn_end=True)["due"])
        self.assertIn("unconfirmedAt", self.node()["assignment"])
        self.assertNotIn("answeredAt", self.node()["assignment"])
        self.store.request_assignment(self.step, pane_id="p", session_id="s")
        self.assertTrue(self.store.cancel_assignment(self.step, pane_id="p"))
        self.assertNotIn("request", self.node())

    def test_busy_request_watcher_replies_before_solution_and_never_replays(self) -> None:
        sid = "018a0000-0000-7000-8000-000000000000"
        with patch.dict(os.environ, OMP_SESSIONS_DIR=str(self.root)):
            for response, result in (("On it", "answeredAt"), ("", "failedAt"), ("unrelated", "unconfirmedAt")):
                with self.subTest(response=response):
                    self.store.request_assignment(self.step, pane_id="p", session_id=sid)
                    stage = flow.request_next(self.store, self.step, source="tern", stage="solution-space")
                    ack = flow.due(self.store, self.step, pane_id="p", taken_by=sid, turn_end=True)
                    self.assertEqual(ack["kind"], "ack")
                    self.assertFalse(flow.due(self.store, self.step, pane_id="p", taken_by=sid)["due"])
                    self.assertFalse(flow.due(self.store, self.step, pane_id="q", taken_by=sid, turn_end=True)["due"])
                    prompt = ack["text"] if response != "unrelated" else "Another conversation"
                    (self.root / f"test_{sid}.jsonl").write_text("\n".join(json.dumps(row) for row in (
                        {"type": "message", "message": {"role": "user", "content": prompt}},
                        {"type": "message", "message": {"role": "assistant", "stopReason": "stop",
                                                        "content": [{"type": "text", "text": response}]}},
                    )))
                    run = flow.due(self.store, self.step, pane_id="p", taken_by=sid, turn_end=True)
                    self.assertIn(result, self.node()["assignment"])
                    self.assertEqual(run["requestId"], stage["requestId"])
                    self.assertIn("skill://solution-space", run["text"])
                    self.assertFalse(flow.due(self.store, self.step, pane_id="p", taken_by=sid)["due"])

    def test_new_launch_binds_the_claiming_session_and_failed_ack_releases_next(self) -> None:
        self.store.request_assignment(self.step, pane_id="p")
        flow.request_next(self.store, self.step, source="tern", pane_id="p")
        self.assertFalse(self.claim("p", "")["due"])
        ack = self.claim()
        self.assertEqual(self.node()["assignment"]["takenBy"], "s")
        self.assertTrue(self.finish(ack["requestId"], success=False))
        self.assertTrue(self.node()["assignment"]["failedAt"])
        self.assertNotIn("answeredAt", self.node()["assignment"])
        self.assertFalse(self.finish(ack["requestId"]))
        self.assertFalse(self.claim("p", "replacement")["due"])
        self.assertEqual(self.claim()["stage"], "problem-space")

    def test_reassignment_and_move_make_old_completions_harmless(self) -> None:
        self.store.request_assignment(self.step, pane_id="p", session_id="s")
        old = self.claim()
        self.store.request_assignment(self.step, pane_id="p", session_id="s")
        fresh = self.claim()
        self.assertFalse(self.finish(old["requestId"]))
        flow.request_next(self.store, self.step, source="tern", pane_id="q", session_id="other")
        self.assertFalse(self.store.cancel_assignment(self.step, pane_id="unrelated"))
        self.assertTrue(self.store.cancel_assignment(self.step, pane_id="p"))
        self.assertFalse(self.store.cancel_assignment(self.step, pane_id="p"))
        self.assertFalse(self.finish(fresh["requestId"]))
        self.assertNotIn("assignment", self.node())
        self.assertEqual(self.claim("q", "other")["stage"], "problem-space")

    def test_move_cancels_only_untaken_work_for_the_departing_pane(self) -> None:
        self.store.request_assignment(self.step, pane_id="p")
        self.assertTrue(self.finish(self.claim()["requestId"]))
        flow.request_next(self.store, self.step, source="tern", pane_id="p")
        self.assertTrue(self.store.cancel_assignment(self.step, pane_id="p"))
        self.assertNotIn("request", self.node())
        self.assertTrue(self.node()["assignment"]["answeredAt"])
        flow.request_next(self.store, self.step, source="tern", pane_id="p")
        self.assertTrue(self.claim()["due"])
        self.assertFalse(self.store.cancel_assignment(self.step, pane_id="p"))
        self.assertEqual(self.node()["request"]["takenBy"], "s")

    def test_proposals_and_closed_steps_do_not_dispatch(self) -> None:
        self.store.request_assignment(self.step, pane_id="p")
        flow.request_next(self.store, self.step, source="tern")
        self.store.archive_outcome(self.step, status="done")
        self.assertFalse(self.claim()["due"])
        for disposition in ("candidate", "rejected"):
            step = self.store.create_outcome("Not selected", disposition=disposition)["outcome"]["id"]
            with self.assertRaises(ValidationError):
                self.store.request_assignment(step, pane_id="p")
            with self.assertRaises(ValidationError):
                flow.request_next(self.store, step, source="tern", stage="aim")

    def test_ack_does_not_advance_or_replace_a_prior_autopilot_request(self) -> None:
        self.start_autopilot("aim")
        self.store.set_oh_stage(self.step, "problem-space")
        previous = self.node()["request"]
        self.store.request_assignment(self.step, pane_id="p", session_id="s")
        self.assertFalse(self.claim("other", "agent", turn_end=True)["due"])
        ack = self.claim(turn_end=True)
        self.assertEqual(ack["kind"], "ack")
        self.assertFalse(self.claim(turn_end=True)["due"])
        self.assertTrue(self.finish(ack["requestId"]))
        self.assertFalse(self.claim(turn_end=False)["due"])
        self.assertEqual(self.node()["request"], previous)
        self.assertEqual(self.node()["ohStage"], "problem-space")

    # -- Autopilot ----------------------------------------------------------------

    def test_play_during_assignment_starts_aim_then_continues_on_the_same_worker(self) -> None:
        self.store.request_assignment(self.step, pane_id="p", session_id="s")
        play = flow.play(self.store, self.step, pane_id="p", session_id="s")
        self.assertEqual(play["stage"], "aim")
        self.assertTrue(self.node()["autopilot"])
        ack = self.claim()
        self.assertEqual(ack["kind"], "ack")
        self.assertTrue(self.finish(ack["requestId"]))
        self.assertFalse(self.claim("q", "other")["due"])
        self.assertEqual(self.claim()["requestId"], play["requestId"])
        self.assertFalse(self.claim("q", "other", turn_end=True)["due"])
        scheduled = self.claim(turn_end=True)
        self.assertFalse(scheduled["due"])
        self.assertEqual(scheduled["stage"], "problem-space")
        with patch("time.time", return_value=scheduled["wakeAt"]):
            self.assertFalse(self.claim("q", "other")["due"])
            self.assertEqual(self.claim()["stage"], "problem-space")
        self.store.set_oh_stage(self.step, "problem-space")
        self.store.set_autopilot(self.step, False)
        self.assertFalse(self.claim(turn_end=True)["due"])
        self.assertEqual(flow.play(self.store, self.step, pane_id="p", session_id="s")["stage"], "solution-space")

    def test_pause_before_pickup_leaves_only_the_assignment(self) -> None:
        self.store.request_assignment(self.step, pane_id="p", session_id="s")
        flow.play(self.store, self.step, pane_id="p", session_id="s")
        self.store.set_autopilot(self.step, False)
        self.assertEqual(self.node()["request"]["kind"], "ack")
        ack = self.claim()
        self.assertTrue(self.finish(ack["requestId"]))
        self.assertFalse(self.claim(turn_end=True)["due"])

    def test_play_respects_stops_at_click_and_pickup(self) -> None:
        self.store.set_oh_stage(self.step, "ship")
        with self.assertRaisesRegex(ValidationError, "Ship"):
            flow.play(self.store, self.step, pane_id="p", session_id="s")
        self.store.set_oh_stage(self.step, "execute")
        self.checkpoint("Which host?")
        with self.assertRaisesRegex(ValidationError, "Which host"):
            flow.play(self.store, self.step, pane_id="p", session_id="s")
        self.assertFalse(self.node().get("autopilot"))
        self.checkpoint()
        flow.play(self.store, self.step, pane_id="p", session_id="s")
        self.checkpoint("Who owns this?")
        self.assertFalse(self.claim()["due"])
        self.assertIn("Who owns", self.node()["autopilotWait"])
        self.checkpoint()
        self.assertEqual(self.claim()["stage"], "execute")
        self.assertEqual(self.claim(turn_end=True)["waiting"], flow.READY_TO_SHIP)

    def start_autopilot(self, stage_from: str) -> None:
        """Autopilot on, the step at `stage_from`, and the user's Next taken by the agent."""
        self.store.set_oh_stage(self.step, stage_from)
        self.store.set_autopilot(self.step, True)
        flow.request_next(self.store, self.step, source="test")
        self.assertTrue(flow.due(self.store, self.step, taken_by="agent")["due"])

    def checkpoint(self, blocker: str = "", **kw: Any) -> None:
        # Checkpoints are named by the millisecond; keep two of them from sharing one.
        time.sleep(0.003)
        self.store.record_checkpoint(self.step, session_id="s", host_id="h", open_blocker=blocker, **kw)

    def test_a_turn_that_ended_without_the_requested_stage_recorded_does_not_advance(self) -> None:
        self.start_autopilot("aim")  # asked for problem-space
        # The turn ends, the agent never recorded the stage.
        res = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.assertFalse(res["due"])
        self.assertIn("problem space", res["waiting"])
        self.assertIn("problem space", self.node()["autopilotWait"])
        self.assertEqual(self.node()["request"]["stage"], "problem-space")  # nothing newer was asked
        self.assertEqual(self.node()["ohStage"], "aim")

    def test_automatic_advance_waits_five_seconds_and_can_only_be_taken_once(self) -> None:
        self.start_autopilot("aim")
        self.store.set_oh_stage(self.step, "problem-space")
        with patch("time.time", return_value=100):
            res = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.assertEqual(res, {"due": False, "stage": "solution-space", "wakeAt": 105})
        with patch("time.time", return_value=104.999):
            self.assertFalse(flow.due(self.store, self.step, turn_end=True, taken_by="agent")["due"])
            self.assertIsNone(self.store.take_request(self.step, "agent"))
        with patch("time.time", return_value=105):
            self.assertFalse(flow.due(self.store, self.step, taken_by="other")["due"])
            delivery = flow.due(self.store, self.step, taken_by="agent")
            self.assertEqual(delivery["text"], flow.stage_request_text("solution-space"))
            self.assertFalse(flow.due(self.store, self.step, taken_by="agent")["due"])
            self.store.set_oh_stage(self.step, "solution-space")
            second = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
            self.assertEqual(second, {"due": False, "stage": "execute", "wakeAt": 110})

    def test_autopilot_follows_forward_skip_and_pauses_when_framing_reopens(self) -> None:
        # Skipping ahead past an already-crisp problem milestone advances from where the agent landed.
        self.start_autopilot("aim")  # requested problem-space
        self.store.set_oh_stage(self.step, "solution-space")
        with patch("time.time", return_value=200):
            skipped = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.assertEqual(skipped, {"due": False, "stage": "execute", "wakeAt": 205})

        # Taking execute and reopening an earlier stage pauses Autopilot with a framing notice.
        with patch("time.time", return_value=205):
            taken = flow.due(self.store, self.step, taken_by="agent")
        self.assertEqual(taken["stage"], "execute")
        self.store.set_oh_stage(self.step, "problem-statement")
        reopened = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.assertFalse(reopened["due"])
        self.assertIn("Framing reopened", reopened["waiting"])
        self.assertIn("problem statement", reopened["waiting"])

    def test_pause_during_countdown_cancels_wake_and_preserves_resume_point(self) -> None:
        self.start_autopilot("aim")
        self.store.set_oh_stage(self.step, "problem-space")
        scheduled = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.store.set_autopilot(self.step, False)
        with patch("time.time", return_value=scheduled["wakeAt"]):
            self.assertFalse(flow.due(self.store, self.step, taken_by="agent")["due"])
        self.assertEqual(flow.play(self.store, self.step, pane_id="p", session_id="agent")["stage"], "solution-space")

    def test_autopilot_waits_for_a_replacement_state_without_local_checkpoints(self) -> None:
        registry = WorktreeRegistry(self.root / "worktrees.json")
        stateofplay.record(self.store, self.step, stands="Routes proposed", next_step="Build the route",
                           blocker="Which route?", registry=registry, worktrees_root=self.root)
        with self.assertRaisesRegex(ValidationError, "Which route"):
            flow.play(self.store, self.step, pane_id="p", session_id="s")

        self.start_autopilot("aim")  # Manual Next still works.
        self.store.set_oh_stage(self.step, "problem-space")
        waiting = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.assertEqual(waiting["waiting"], "Waiting for you: Which route?")

        stateofplay.record(self.store, self.step, stands="Route chosen", next_step="Build the route",
                           registry=registry, worktrees_root=self.root)
        scheduled = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.assertEqual(scheduled["stage"], "solution-space")

    def test_a_new_blocker_stops_pickup_and_manual_choice_replaces_countdown(self) -> None:
        self.start_autopilot("aim")
        self.store.set_oh_stage(self.step, "problem-space")
        scheduled = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.checkpoint("Review the route?")
        with patch("time.time", return_value=scheduled["wakeAt"]):
            self.assertIn("Review the route?", flow.due(self.store, self.step, taken_by="agent")["waiting"])
        flow.request_next(self.store, self.step, stage="solution-space", source="tern", autopilot=False)
        self.assertEqual(flow.due(self.store, self.step, taken_by="agent")["stage"], "solution-space")
        self.assertFalse(self.node().get("autopilot"))
        self.assertFalse(flow.due(self.store, self.step, turn_end=True, taken_by="agent")["due"])

    def test_c_an_open_blocker_stops_it(self) -> None:
        self.start_autopilot("aim")
        self.store.set_oh_stage(self.step, "problem-space")
        self.checkpoint("Which repo is this for?")
        res = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.assertFalse(res["due"])
        self.assertEqual(res["waiting"], "Waiting for you: Which repo is this for?")
        # The plugin's own end-of-turn checkpoint does not close the question the agent raised.
        self.checkpoint(keep_blocker=True)
        self.assertFalse(flow.due(self.store, self.step, turn_end=True, taken_by="agent")["due"])
        # An answered question is cleared by a checkpoint that does not carry it.
        self.checkpoint()
        scheduled = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.assertFalse(scheduled["due"])
        self.assertEqual(scheduled["stage"], "solution-space")
        with patch("time.time", return_value=scheduled["wakeAt"]):
            self.assertTrue(flow.due(self.store, self.step, taken_by="agent")["due"])

    def test_only_an_explicit_answer_resolves_the_current_question(self) -> None:
        question = "Should we retain the cache?"
        with patch("time.time", return_value=1700000000):
            self.checkpoint(question, next_step="Update the cache policy")
            self.store.capture_or_steer(self.step, "steer", "Keep the tests fast")
            self.assertEqual(flow.open_blocker(self.store, self.step), question)
            rev = self.store.revision()
            self.store.capture_or_steer(self.step, "steer", "Keep it", answer=True, expected_revision=rev)
        self.assertEqual(self.store.revision(), rev + 1)
        self.assertEqual(flow.open_blocker(self.store, self.step), "")
        asked, answered = self.store.list_checkpoints(self.step)
        self.assertEqual(asked["openBlocker"], question)
        self.assertEqual(answered["lastDecision"], "Keep it")
        self.assertEqual(answered["nextStep"], "Update the cache policy")
        self.checkpoint("How long?")
        with self.assertRaises(ConflictError):
            self.store.capture_or_steer(self.step, "steer", "Keep it", answer=True, expected_revision=rev)
        self.assertEqual(flow.open_blocker(self.store, self.step), "How long?")

    def test_answer_does_not_resume_a_paused_assignment(self) -> None:
        self.start_autopilot("aim")
        self.store.set_oh_stage(self.step, "problem-space")
        self.store.capture_or_steer(self.step, "pause", "Wait for Monday")
        self.checkpoint("Which route?")
        self.store.capture_or_steer(self.step, "steer", "Use SSH", answer=True)
        self.assertEqual(flow.open_blocker(self.store, self.step), "")
        self.assertEqual(self.node()["status"], "paused")
        waiting = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.assertFalse(waiting["due"])
        self.assertEqual(waiting["waiting"], "The step is paused.")
        self.store.capture_or_steer(self.step, "steer", "Resume now")
        self.assertEqual(self.node()["status"], "active")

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

    # -- Update -------------------------------------------------------------------

    def test_an_update_is_asked_once_and_tells_the_agent_what_to_record(self) -> None:
        self.assertTrue(flow.request_update(self.store, self.step, source="tern")["created"])
        self.assertFalse(flow.request_update(self.store, self.step, source="tern")["created"])
        with self.assertRaises(ConflictError):
            flow.request_next(self.store, self.step, source="tern", stage="execute")
        told = flow.due(self.store, self.step, taken_by="agent")
        self.assertEqual(told["kind"], "update")
        self.assertIn("read skill://outcomes first", told["text"])
        # The section it names is one the skill has.
        skill = Path(__file__).resolve().parent.parent / "omp-extension" / "skills" / "outcomes" / "SKILL.md"
        self.assertIn("## 8. Bring the tree up to date from this session", skill.read_text(encoding="utf-8"))
        self.assertIn("\u201cBring the tree up to date from this session\u201d", told["text"])
        self.assertFalse(flow.due(self.store, self.step, taken_by="agent")["due"])

    def test_an_update_between_two_stages_leaves_autopilot_where_it_was(self) -> None:
        self.start_autopilot("aim")  # problem-space is running
        flow.request_update(self.store, self.step, source="tern")
        # The stage's turn ends: the update is what the agent is told next, not another stage.
        self.assertEqual(flow.due(self.store, self.step, turn_end=True, taken_by="agent")["kind"], "update")
        self.assertEqual((self.node()["request"]["kind"], self.node()["request"]["stage"]), ("next", "problem-space"))
        self.assertTrue(self.node()["autopilot"])
        # Recording the stage the agent forgot is what an update is for.
        self.store.set_oh_stage(self.step, "problem-space")
        with patch("time.time", return_value=100):
            res = flow.due(self.store, self.step, turn_end=True, taken_by="agent")
        self.assertEqual(res, {"due": False, "stage": "solution-space", "wakeAt": 105})

    def test_an_update_during_a_wrap_up_does_not_keep_its_tab_open(self) -> None:
        flow.request_wrap_up(self.store, self.step, source="test")
        flow.due(self.store, self.step, taken_by="agent")
        flow.request_update(self.store, self.step, source="tern")
        self.assertEqual(flow.due(self.store, self.step, taken_by="agent")["kind"], "update")
        self.store.archive_outcome(self.step, status="done")
        self.assertEqual(flow.may_close_tab(self.node(), []), (True, ""))

    # -- Wrap-up ------------------------------------------------------------------

    def wrapped_up_and_done(self) -> Dict[str, Any]:
        flow.request_wrap_up(self.store, self.step, source="test")
        text = flow.due(self.store, self.step, taken_by="agent")["text"]
        self.assertIn("outcomes project push", text)
        self.store.archive_outcome(self.step, status="done")
        return self.node()

    def test_tab_may_not_close_while_a_worktree_is_dirty_even_when_the_step_is_done(self) -> None:
        node = self.wrapped_up_and_done()
        self.assertEqual(node["status"], "done")
        repo = self.root / "wt"
        _init_git_repo(repo)
        registry = WorktreeRegistry(self.root / "worktrees.json")
        registry.bind(self.step, "h", "repo", repo)

        (repo / "scratch.txt").write_text("not committed\n", encoding="utf-8")
        dirty = dirty_worktrees_for_outcome(registry, self.step, host_id="h")
        ok, reason = flow.may_close_tab(node, dirty)
        self.assertFalse(ok)
        self.assertIn(str(repo), reason)

        (repo / "scratch.txt").unlink()
        self.assertEqual(flow.may_close_tab(node, dirty_worktrees_for_outcome(registry, self.step, host_id="h")), (True, ""))

    def test_tab_stays_open_until_the_step_is_done_and_the_agent_idle(self) -> None:
        flow.request_wrap_up(self.store, self.step, source="test")
        flow.due(self.store, self.step, taken_by="agent")
        self.assertFalse(flow.may_close_tab(self.node(), [])[0])  # not done yet
        self.store.archive_outcome(self.step, status="done")
        self.assertFalse(flow.may_close_tab(self.node(), [], working=True)[0])
        self.assertTrue(flow.may_close_tab(self.node(), [])[0])

    def test_reopening_the_step_ends_the_wrap_up(self) -> None:
        node = self.wrapped_up_and_done()
        self.assertTrue(flow.may_close_tab(node, [])[0])
        self.store.promote_or_update(self.step, status="active")
        self.store.archive_outcome(self.step, status="done")
        self.assertFalse(flow.may_close_tab(self.node(), [])[0])


if __name__ == "__main__":
    unittest.main()
