"""Running a step's workflow through its own agent: Next, Autopilot and Wrap-up.

A *request* is written on a step in the store. The omp extension in the session bound to
that step asks `due` what is waiting, delivers the text it gets back to its agent as a
user message, and the request counts as taken. The pane, the CLI and the `/next` chat
command all write the same request. Every decision is made here, so it can be tested
without an agent: the extension only forwards text.
"""
from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional, Tuple

from .hydration import find_omp_session_file
from .store import (
    AUTOPILOT_STAGE_ORDER,
    OH_STAGE_ORDER,
    OutcomeStore,
    ValidationError,
    can_receive_work,
    pending_assignment,
    request_matches,
)

NEXT = "next"
WRAP_UP = "wrap-up"
UPDATE = "update"
AUTOPILOT_DELAY = 5

# Why autopilot waits when the next stage is ship.
READY_TO_SHIP = "Ready to ship. Autopilot never ships by itself. Choose Ship when you’re ready."

NO_AGENT = "No agent is working on this step. Open one first, then ask again."


def stage_words(stage: str) -> str:
    return (stage or "").replace("-", " ")


def current_stage(node: Dict[str, Any]) -> str:
    return (node.get("ohStage") or "aim").strip()


_STAGE_INTENT = {
    "aim": (
        "Clarify what counts as improvement and why, and what would show we are optimizing the wrong thing. "
        "Skip ceremony if the aim is already crisp."
    ),
    "problem-space": (
        "Discover what this decision turns on, separate real obligations from self-imposed rules, and pull in "
        "skill://problem-statement or skill://problem-weave only if reframing, rival explanations, or colliding "
        "perspectives actually change the choice."
    ),
    "problem-statement": (
        "Reframe the problem, compare rival explanations, or design an informative test that separates them."
    ),
    "problem-weave": (
        "Elicit independent accounts where perspectives or commitments collide, preserving dissent as evidence "
        "rather than forcing consensus."
    ),
    "solution-space": (
        "Find the smallest arrangement that meets the need, weigh which choices to keep open vs. commit now, "
        "and use skill://simulate or skill://dissent if handoffs, timing, scale, or hard-to-reverse choices are in play."
    ),
    "execute": (
        "Carry the authorized change through its real uses and verify it there. If late constraints or new rules "
        "emerge while building, test them with skill://problem-space or skill://review before locking them in."
    ),
    "ship": (
        "Audit the delivery path without changing it, or carry an explicitly authorized release to its named "
        "destination and verify it there."
    ),
}


def next_stage_after(stage: str) -> Optional[str]:
    """The next milestone after `stage` along `AUTOPILOT_STAGE_ORDER`; None after the last.

    `problem-statement` and `problem-weave` lead to `solution-space` so Autopilot and `next`
    do not force a mechanical three-step problem sequence on every step.
    """
    if stage in ("problem-space", "problem-statement", "problem-weave"):
        return "solution-space"
    if stage in AUTOPILOT_STAGE_ORDER:
        idx = AUTOPILOT_STAGE_ORDER.index(stage) + 1
        return AUTOPILOT_STAGE_ORDER[idx] if idx < len(AUTOPILOT_STAGE_ORDER) else None
    return AUTOPILOT_STAGE_ORDER[0]


def stage_request_text(stage: str) -> str:
    head = f"Run the {stage} skill for this step (read skill://{stage} first)."
    intent = _STAGE_INTENT.get(stage, "")
    return f"{head} {intent}" if intent else head


def wrap_up_text(outcome_id: str, title: str) -> str:
    return (
        f"Wrap up this step (\u201c{title}\u201d, {outcome_id}). Do these in order and say when each is done:\n"
        "1. Add a note to the step saying what was learned (outcome_tree steer, stance note).\n"
        "2. Commit the work and push it.\n"
        "3. Share the tree only where it is already shared: read `outcomes project push --preview`, ask me first if it "
        "shows anything private, then run `outcomes project push`. If that is refused because the remote has no outcomes "
        "yet, leave them on this computer; publishing them is my decision.\n"
        "4. Mark the step done (outcome_tree done): closing the step is the last act of shipping "
        "(the ship rule in skill://outcomes, section 4). "
        "If something still has to happen first, leave the step open and record where it stands and what comes next "
        f"with `outcomes state {outcome_id} --stands TEXT --next TEXT`."
    )


def update_text(outcome_id: str, title: str) -> str:
    """What `/outcomes update` says in the chat, asked from outside it."""
    return (
        "Use the outcomes skill (read skill://outcomes first) for this request about the Outcomes tree:\n\n"
        "Bring the tree up to date with what this session did, as the skill's section \u201cBring the tree up to date "
        "from this session\u201d describes: the outcomes the session pursued, the decisions made, the stages run and "
        f"the work finished. I asked for this from the Outcomes pane, on the step \u201c{title}\u201d ({outcome_id}). "
        "Change only the tree, then show me the part you wrote."
    )


def pending_request(node: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    req = node.get("request")
    return req if req and req.get("kind") != "ack" and not req.get("takenAt") else None


def open_blocker(store: OutcomeStore, outcome_id: str) -> str:
    """The question the step's latest checkpoint leaves open, or ""."""
    latest = store.list_checkpoints(outcome_id, limit=1)
    return str(latest[-1].get("openBlocker") or "").strip() if latest else ""


def _autopilot_stop(node: Dict[str, Any], blocker: str) -> str:
    status = node.get("status")
    if status == "paused":
        return "The step is paused."
    if status in ("blocked", "needs_judgment"):
        return "The step needs your decision."
    # Checkpoints stay local. An empty one doesn't clear a published question.
    blocker = blocker or (node.get("stateOfPlay") or {}).get("blocker")
    if blocker:
        return f"Waiting for you: {blocker}"
    return ""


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
    reason = _autopilot_stop(node, blocker)
    if reason:
        return {"action": "stop", "reason": reason}
    req = node.get("request")
    if not req or req.get("kind") != NEXT or not req.get("takenAt") or not req.get("stage"):
        return {"action": "none"}
    requested = req["stage"]
    cur = current_stage(node)
    if cur != requested:
        req_idx = OH_STAGE_ORDER.index(requested) if requested in OH_STAGE_ORDER else -1
        cur_idx = OH_STAGE_ORDER.index(cur) if cur in OH_STAGE_ORDER else -1
        from_stage = (req.get("fromStage") or "").strip()
        if cur_idx > req_idx >= 0:
            # The agent intentionally skipped ahead past the requested milestone.
            nxt = next_stage_after(cur)
            if nxt is None:
                return {"action": "stop", "reason": "Every stage has been run."}
            if nxt == "ship":
                return {"action": "stop", "reason": READY_TO_SHIP}
            return {"action": "advance", "stage": nxt}
        if from_stage and cur != from_stage and 0 <= cur_idx < req_idx:
            return {
                "action": "stop",
                "reason": (
                    f"Framing reopened (step moved to {stage_words(cur)}). "
                    "Review the change before resuming Autopilot."
                ),
            }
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


def play(store: OutcomeStore, outcome_id: str, *, pane_id: str, session_id: str) -> Dict[str, Any]:
    """Start at the recorded stage, or continue after a stage this worker already took."""
    with store.exclusive():
        node = store.get_node(outcome_id)
        if not can_receive_work(node) or node.get("disposition") == "deferred":
            raise ValidationError("Open or accept this step before starting Autopilot.")
        reason = _autopilot_stop(node, open_blocker(store, outcome_id))
        if reason:
            raise ValidationError(reason)
        if pending_request(node):
            raise ValidationError("The agent already has a queued request.")
        stage = current_stage(node)
        prior = node.get("request") or {}
        if prior.get("kind") == "ack":
            prior = prior.get("previous") or {}
        if (prior.get("kind") == NEXT and prior.get("takenAt") and prior.get("stage") == stage
                and prior.get("takenBy") == session_id and request_matches(prior, pane_id, session_id)):
            stage = next_stage_after(stage)
        if not stage or stage == "ship":
            raise ValidationError("Autopilot stops before Ship. Choose Ship explicitly.")
        return request_next(store, outcome_id, source="autopilot", stage=stage,
                            pane_id=pane_id, session_id=session_id, autopilot=True)


def request_next(
    store: OutcomeStore, outcome_id: str, *, source: str, stage: str = "", pane_id: str = "", session_id: str = "",
    autopilot: Optional[bool] = None,
) -> Dict[str, Any]:
    """Request an exact skill (even the current one), or the following stage when omitted."""
    if stage and stage not in OH_STAGE_ORDER:
        raise ValidationError(f"Invalid OH stage '{stage}'. Choose one of: {', '.join(OH_STAGE_ORDER)}.")
    if not stage:
        following = next_stage_after(current_stage(store.get_node(outcome_id)))
        if following is None:
            return {"requested": False, "message": "This step is already at its last stage."}
        stage = following
    res = store.request_run(
        outcome_id, kind=NEXT, stage=stage, text=stage_request_text(stage), source=source,
        pane_id=pane_id, session_id=session_id, autopilot=autopilot,
    )
    return {"requested": True, "stage": stage, "created": res["created"], "requestId": res["request"]["id"]}


def _delivery(req: Dict[str, Any]) -> Dict[str, Any]:
    return {"due": True, "kind": req["kind"], "stage": req.get("stage") or "", "text": req["text"], "requestId": req["id"]}


def request_wrap_up(store: OutcomeStore, outcome_id: str, *, source: str) -> Dict[str, Any]:
    node = store.get_node(outcome_id)
    res = store.request_run(
        outcome_id, kind=WRAP_UP, text=wrap_up_text(outcome_id, node.get("title") or outcome_id), source=source
    )
    return {"requested": True, "created": res["created"], "requestId": res["request"]["id"]}


def request_update(store: OutcomeStore, outcome_id: str, *, source: str) -> Dict[str, Any]:
    """Ask the step's agent to bring the tree up to date with what its session did.

    It travels as every request does, and is an errand: no stage, and nothing the workflow waits for."""
    node = store.get_node(outcome_id)
    res = store.request_run(
        outcome_id, kind=UPDATE, text=update_text(outcome_id, node.get("title") or outcome_id), source=source, errand=True
    )
    return {"requested": True, "created": res["created"], "requestId": res["request"]["id"]}


def may_close_tab(
    node: Dict[str, Any],
    dirty_worktrees: List[str],
    *,
    working: bool = False,
) -> Tuple[bool, str]:
    """Whether a wrapped-up step's agent tab may be closed now, and if not, why.

    All of: the step was wrapped up (a taken wrap-up request, not yet seen through), it is
    done, none of its worktrees has uncommitted changes, and its agent is not mid-turn.
    A step that is merely done is not enough: closing the tab then would leave the work
    that was never committed with nobody looking at it.
    """
    req = node.get("request")
    if not req or req.get("kind") != WRAP_UP or not req.get("takenAt") or req.get("finishedAt"):
        return False, "This step is not being wrapped up."
    if node.get("status") != "done":
        return False, "The step is not marked done yet."
    if dirty_worktrees:
        return False, "There are changes that are not committed in " + ", ".join(dirty_worktrees) + "."
    if working:
        return False, "The agent is still working."
    return True, ""


def _journal_reply(session_id: str, assignment_id: str) -> Optional[bool]:
    """For workers that only signal turn-end, verify the actual response in
    that session. Never infer success from a poll, an unrelated turn or a claim."""
    path = find_omp_session_file(session_id)
    if not path:
        return None
    try:
        with path.open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 65536))
            lines = stream.read().splitlines()
    except OSError:
        return None
    answer = None
    for line in reversed(lines):
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # The first record may be partial.
        if entry.get("type") != "message":
            continue
        message = entry["message"]
        role = message.get("role")
        if role not in ("assistant", "user"):
            continue
        content = message.get("content", [])
        text = content if isinstance(content, str) else "".join(p["text"] for p in content if p.get("type") == "text")
        if role == "user":
            return answer if text.rstrip().endswith(f"Assignment reference: {assignment_id}") else None
        if answer is None:
            answer = message.get("stopReason") == "stop" and bool(text.strip())
    return None


def due(
    store: OutcomeStore, outcome_id: str, *, turn_end: bool = False, taken_by: str = "",
    pane_id: str = "", accept_assignment: bool = False,
) -> Dict[str, Any]:
    """What the agent on this step is to be told now, taking it so nobody else is told it.

    Acknowledgement takes precedence until answered or failed. Only a workflow turn
    ending (`turn_end`), never the acknowledgement turn, can advance autopilot.
    """
    with store.exclusive():
        node = store.get_node(outcome_id)
        if not can_receive_work(node):
            return {"due": False}
        assignment = pending_assignment(node)
        if (assignment and assignment.get("replyViaJournal") and turn_end and taken_by
                and assignment.get("takenBy") == taken_by and assignment["paneId"] == pane_id):
            # A running extension may report only agent_end. Release queued work
            # at that boundary without treating the acknowledgement as a stage.
            store.finish_assignment(outcome_id, assignment_id=assignment["id"], session_id=taken_by,
                                    success=_journal_reply(taken_by, assignment["id"]))
            turn_end = False
            assignment = None
        if assignment:
            assignment = store.take_assignment(outcome_id, pane_id=pane_id, session_id=taken_by,
                                               reports_reply=accept_assignment)
            if not assignment:
                return {"due": False}
            return {
                "due": True, "kind": "ack", "requestId": assignment["id"],
                "text": (
                    f"You've been assigned this step ({outcome_id}). Goal: {node['strategy']}\n"
                    "In one short reply, acknowledge the goal and say what you would do next. "
                    "Do not start work, use tools, edit anything, run a skill or change the stage. Stop and wait."
                    + ("" if accept_assignment else f"\nAssignment reference: {assignment['id']}")
                ),
            }
        pending = pending_request(node)
        if pending:
            if pending.get("source") == "autopilot":
                if not request_matches(pending, pane_id, taken_by):
                    return {"due": False}
                reason = _autopilot_stop(node, open_blocker(store, outcome_id))
                if pending.get("notBefore") and next_stage_after(current_stage(node)) != pending["stage"]:
                    reason = "The stage changed. Pause Autopilot or choose a stage."
                if reason:
                    store.set_autopilot_wait(outcome_id, reason)
                    return {"due": False, "waiting": reason}
            taken = store.take_request(outcome_id, taken_by, pane_id=pane_id)
            return _delivery(taken) if taken else {"due": False}
        req = node.get("request") or {}
        if not turn_end or not request_matches(req, pane_id, taken_by):
            return {"due": False}
        decision = autopilot_decision(node, open_blocker(store, outcome_id))
        if decision["action"] == "advance":
            stage = decision["stage"]
            deadline = time.time() + AUTOPILOT_DELAY
            store.request_run(
                outcome_id, kind=NEXT, stage=stage, text=stage_request_text(stage),
                source="autopilot", not_before=deadline,
                pane_id=pane_id, session_id=taken_by,
            )
            return {"due": False, "stage": stage, "wakeAt": deadline}
        waiting = decision.get("reason", "") if decision["action"] == "stop" else ""
        store.set_autopilot_wait(outcome_id, waiting)
        return {"due": False, "waiting": waiting}
