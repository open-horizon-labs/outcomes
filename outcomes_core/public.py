"""What readers of a published tree get: what was written for them.

The tree on this computer also records how agents ran: checkpoints with reply lines,
folders and session ids, compiled context packs, pane requests. The owner's own
machines need those to resume work; readers of the repository do not. Fields are
published by name, so one added later stays private until it is listed here.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .refs import upgrade

STEP_FIELDS = {
    "adversarialChecks", "capabilityTags", "completedStages", "createdAt", "depth", "disposition", "id",
    "invalidationSignal", "necessity", "notes", "ohStage", "owner", "parallelAssumption", "parentId", "refs", "repos",
    "reviewTrigger", "stateOfPlay", "status", "strategy", "sufficiency", "sufficiencyGroup", "tactic", "title", "updatedAt",
}
# Published, but no news to a reader: they say which step it is and when it was touched.
BOOKKEEPING = {"createdAt", "depth", "id", "updatedAt"}
# The order a reader meets a step's text in; every other published field follows by name.
_FIRST = ("title", "strategy", "tactic", "necessity", "parallelAssumption", "invalidationSignal", "reviewTrigger",
          "sufficiency", "owner", "status", "disposition", "ohStage")
# Lists of records are shown by the one field a reader would quote.
_QUOTED = {"notes": ("note", "text"), "adversarialChecks": ("check", "summary"), "repos": ("repo", "name")}
_REPO_FIELDS = {"branch", "name", "origin", "role", "skills"}
_MACHINE_NOTES = {"outcomes-continue"}  # "Continued on MACHINE"


def _public_repo(repo: Dict[str, Any]) -> Dict[str, Any]:
    local = str(repo.get("origin") or "").startswith(("/", "~", ".", "file:"))
    return {k: v for k, v in repo.items() if k in _REPO_FIELDS and not (k == "origin" and local)}


def public_file(path: str, content: Optional[bytes]) -> Optional[bytes]:
    """The published form of a file of the tree; None when readers do not get it."""
    if content is None or path in (".gitignore", ".revision") or path.startswith("sufficiency/"):
        return content
    if not path.startswith("nodes/"):
        return None
    try:
        step = json.loads(content.decode("utf-8"))
    except ValueError:
        return None
    upgrade(step)  # what a copy not yet upgraded published is read as it is written now
    step = {k: v for k, v in step.items() if k in STEP_FIELDS}
    step["notes"] = [n for n in step.get("notes") or [] if n.get("source") not in _MACHINE_NOTES]
    step["repos"] = [_public_repo(r) for r in step.get("repos") or []]
    return (json.dumps(step, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _line(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, sort_keys=True, ensure_ascii=False)


def new_text(old: Optional[bytes], new: bytes) -> List[str]:
    """What readers would see in a published step that they do not see now, a line each.

    Every published field is covered, so one added to `STEP_FIELDS` is printed here
    before it is first pushed."""
    was = json.loads(old.decode("utf-8")) if old else {}
    step = json.loads(new.decode("utf-8"))
    lines: List[str] = []
    for field in (*_FIRST, *sorted(STEP_FIELDS - BOOKKEEPING - set(_FIRST))):
        value, before = step.get(field), was.get(field)
        if not value or value == before:
            continue
        if not isinstance(value, list):
            lines.append(f"  {field}: {_line(value)}")
            continue
        label, quoted = _QUOTED.get(field, (field, None))
        added = [item for item in value if item not in (before if isinstance(before, list) else [])]
        if added and not any(isinstance(item, (dict, list)) for item in added):
            lines.append(f"  {label}: {', '.join(map(str, added))}")
        else:
            lines += [f"  {label}: {_line(item.get(quoted) if quoted and isinstance(item, dict) else item)}" for item in added]
    return [f"{'changed' if old else 'new'}: {step.get('title')}", *lines] if lines else []
