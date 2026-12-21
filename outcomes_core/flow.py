"""Running a step's workflow through its own agent: Next and Autopilot.

A *request* is written on a step in the store. The omp extension in the session bound to
that step asks `due` what is waiting, delivers the text it gets back to its agent as a
user message, and the request counts as taken. The pane, the CLI and the `/next` chat
command all write the same request. Every decision is made here, so it can be tested
without an agent: the extension only forwards text.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from .store import OH_STAGE_ORDER, OutcomeStore

NEXT = "next"

# Why autopilot waits when the next stage is ship.
READY_TO_SHIP = "Ready to ship. Autopilot never ships by itself: press Next when you want to."

NO_AGENT = "No agent is working on this step. Open one first, then ask again."


def stage_words(stage: str) -> str:
    return (stage or "").replace("-", " ")


def current_stage(node: Dict[str, Any]) -> str:
    return (node.get("ohStage") or "aim").strip()


def next_stage_after(stage: str) -> Optional[str]:
    """The stage that follows `stage` (the first, when it is not one of them); None after the last."""
    if stage in OH_STAGE_ORDER:
        idx = OH_STAGE_ORDER.index(stage) + 1
        return OH_STAGE_ORDER[idx] if idx < len(OH_STAGE_ORDER) else None
    return OH_STAGE_ORDER[0]


def stage_request_text(stage: str) -> str:
    return f"Run the {stage} skill for this step (read skill://{stage} first)."


def pending_request(node: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    req = node.get("request")
    return req if req and not req.get("takenAt") else None


def open_blocker(store: OutcomeStore, outcome_id: str) -> str:
    """The question the step's latest checkpoint leaves open, or ""."""
    latest = store.list_checkpoints(outcome_id, limit=1)
    return str(latest[-1].get("openBlocker") or "").strip() if latest else ""


def autopilot_decision(node: Dict[str, Any], blocker: str = "") -> Dict[str, str]:
    """What autopilot does at the end of a turn on this step.

    `{"action": "advance", "stage": S}`  ask for the skill of stage S;
    `{"action": "stop", "reason": R}`    wait for the user, and say why;
    `{"action": "none"}`                 nothing to decide (off, done, or nothing in flight).

    It advances only when the stage it last asked for left its mark (the step's recorded
    stage is that stage) and no blocker is open; a turn that ends otherwise changes nothing.
    It never asks for `ship`.
    """
    if not node.get("autopilot"):
        return {"action": "none"}
    status = node.get("status") or "active"
    if status in ("done", "archived"):
        return {"action": "none"}
    if status == "paused":
        return {"action": "stop", "reason": "The step is paused."}
    if status in ("blocked", "needs_judgment"):
        return {"action": "stop", "reason": "The step needs your decision."}
    req = node.get("request")
    if not req or req.get("kind") != NEXT or not req.get("takenAt") or not req.get("stage"):
        return {"action": "none"}
    requested = req["stage"]
    if blocker:
        return {"action": "stop", "reason": f"Waiting for you: {blocker}"}
    if current_stage(node) != requested:
        return {
            "action": "stop",
            "reason": f"The agent has not recorded the {stage_words(requested)} stage on the step yet.",
        }
    nxt = next_stage_after(requested)
    if nxt is None:
        return {"action": "stop", "reason": "Every stage has been run."}
    if nxt == "ship":
        return {"action": "stop", "reason": READY_TO_SHIP}
    return {"action": "advance", "stage": nxt}


def request_next(store: OutcomeStore, outcome_id: str, *, source: str) -> Dict[str, Any]:
    """Ask the step's agent to run the skill of the stage after the step's current one."""
    node = store.get_node(outcome_id)
    stage = next_stage_after(current_stage(node))
    if stage is None:
        return {"requested": False, "message": "This step is already at its last stage."}
    res = store.request_run(outcome_id, kind=NEXT, stage=stage, text=stage_request_text(stage), source=source)
    return {"requested": True, "stage": stage, "created": res["created"], "requestId": res["request"]["id"]}


def _delivery(req: Dict[str, Any]) -> Dict[str, Any]:
    return {"due": True, "kind": req["kind"], "stage": req.get("stage") or "", "text": req["text"], "requestId": req["id"]}


def due(store: OutcomeStore, outcome_id: str, *, turn_end: bool = False, taken_by: str = "") -> Dict[str, Any]:
    """What the agent on this step is to be told now, taking it so nobody else is told it.

    A waiting request is delivered whenever asked. At the end of a turn (`turn_end`) with
    autopilot on, the next stage is asked for as well when `autopilot_decision` says so;
    when it says to stop, the reason is written on the step.
    """
    with store.exclusive():
        taken = store.take_request(outcome_id, taken_by)
        if taken:
            return _delivery(taken)
        if not turn_end:
            return {"due": False}
        node = store.get_node(outcome_id)
        decision = autopilot_decision(node, open_blocker(store, outcome_id))
        if decision["action"] == "advance":
            stage = decision["stage"]
            res = store.request_run(
                outcome_id, kind=NEXT, stage=stage, text=stage_request_text(stage),
                source="autopilot", taken_by=taken_by,
            )
            return _delivery(res["request"])
        waiting = decision.get("reason", "") if decision["action"] == "stop" else ""
        store.set_autopilot_wait(outcome_id, waiting)
        return {"due": False, "waiting": waiting}
