"""Running a step's workflow through its own agent: Next.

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


def request_next(store: OutcomeStore, outcome_id: str, *, source: str) -> Dict[str, Any]:
    """Ask the step's agent to run the skill of the stage after the step's current one."""
    node = store.get_node(outcome_id)
    stage = next_stage_after(current_stage(node))
    if stage is None:
        return {"requested": False, "message": "This step is already at its last stage."}
    res = store.request_run(outcome_id, kind=NEXT, stage=stage, text=stage_request_text(stage), source=source)
    return {"requested": True, "stage": stage, "created": res["created"], "requestId": res["request"]["id"]}


def due(store: OutcomeStore, outcome_id: str, *, taken_by: str = "") -> Dict[str, Any]:
    """What the agent on this step is to be told now, taking it so nobody else is told it."""
    req = store.take_request(outcome_id, taken_by)
    if not req:
        return {"due": False}
    return {"due": True, "kind": req["kind"], "stage": req.get("stage") or "", "text": req["text"], "requestId": req["id"]}
