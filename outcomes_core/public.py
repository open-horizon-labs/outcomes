"""What readers of a published tree get: what was written for them.

The tree on this computer also records how agents ran: checkpoints with reply lines,
folders and session ids, compiled context packs, pane requests. The owner's own
machines need those to resume work; readers of the repository do not. Fields are
published by name, so one added later stays private until it is listed here.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

_STEP_FIELDS = {
    "adversarialChecks", "capabilityTags", "completedStages", "conceptRefs", "createdAt", "depth", "disposition", "id",
    "invalidationSignal", "necessity", "notes", "ohStage", "owner", "parallelAssumption", "parentId", "repos",
    "reviewTrigger", "status", "strategy", "sufficiency", "sufficiencyGroup", "tactic", "title", "updatedAt",
}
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
    step = {k: v for k, v in step.items() if k in _STEP_FIELDS}
    step["notes"] = [n for n in step.get("notes") or [] if n.get("source") not in _MACHINE_NOTES]
    step["repos"] = [_public_repo(r) for r in step.get("repos") or []]
    return (json.dumps(step, indent=2, sort_keys=True) + "\n").encode("utf-8")


def new_text(old: Optional[bytes], new: bytes) -> List[str]:
    """What readers would see in a published step that they do not see now, a line each."""
    was = json.loads(old.decode("utf-8")) if old else {}
    step = json.loads(new.decode("utf-8"))
    lines: List[str] = []
    for field in ("title", "strategy", "tactic", "necessity", "parallelAssumption", "invalidationSignal", "reviewTrigger",
                  "sufficiency", "owner", "status", "disposition", "ohStage"):
        if step.get(field) and step[field] != was.get(field):
            lines.append(f"  {field}: {step[field]}")
    for field, label, text in (("notes", "note", "text"), ("adversarialChecks", "check", "summary"), ("repos", "repo", "name")):
        lines += [f"  {label}: {item.get(text)}" for item in step.get(field) or [] if item not in (was.get(field) or [])]
    return [f"{'changed' if old else 'new'}: {step.get('title')}", *lines] if lines else []
