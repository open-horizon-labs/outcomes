"""Read-only evidence for an attached Tern window. Never open a store or start a session."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Dict

from .hydration import _parse_tern_inspect_payload, inspect_tern_window, resolve_tern_bin
from .store import _ID_RE


def _unavailable(reason: str) -> dict:
    return {"coverage": "unavailable", "reason": reason, "workers": []}


def _project(root: Path) -> str:
    # A synced store can have different tips and multiple roots (merged machine
    # stores). Use the first commit with steps, not the generic empty init commit.
    if not (root / ".git").exists():
        return ""
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-list", "--first-parent", "--reverse", "HEAD", "--", "nodes"],
            capture_output=True, text=True, timeout=0.7, env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return result.stdout.partition("\n")[0] if result.returncode == 0 else ""


def _step_key(project: str, node: Path) -> str:
    # Avoid sending titles (embedded in ids). A recreated id is not the original step.
    data = json.loads(node.read_bytes())
    if data["id"] != node.stem or not data["createdAt"]:
        raise ValueError("inconsistent step")
    return hashlib.sha256(f"{project}:{node.stem}:{data['createdAt']}".encode()).hexdigest()


def worker_scope(root: Path) -> dict:
    project = _project(root)
    if not project:
        return _unavailable("unidentified project")
    try:
        steps = [_step_key(project, node) for node in (root / "nodes").glob("*.json")]
    except (OSError, KeyError, TypeError, ValueError):
        return _unavailable("unreadable steps")
    return {"op": "observe_workers", "project": project, "steps": steps}


def observe_workers(root: Path, registry: Path, payload: str) -> dict:
    # Only the local host plugin supplies the live pane inventory. Nothing from
    # the requesting window may select a command, path, window key or pane.
    try:
        envelope = json.loads(payload)
        request, live = envelope["request"], envelope["panes"]
        if (not isinstance(request, dict) or set(request) != {"op", "project", "steps"}
                or request["op"] != "observe_workers" or not isinstance(request["steps"], list)
                or not all(isinstance(k, str) for k in request["steps"])
                or not isinstance(live, list) or not all(isinstance(p, str) and p.isdigit() for p in live)):
            return _unavailable("invalid request")
    except (KeyError, TypeError, ValueError):
        return _unavailable("invalid request")
    project = _project(root)
    if not project or project != request["project"]:
        return _unavailable("project mismatch")
    wanted = set(request["steps"])
    live_ids = set(live)
    try:
        before = registry.read_bytes()
        sessions = json.loads(before)["sessions"]
        if not isinstance(sessions, dict):
            return _unavailable("invalid registry")
    except (OSError, KeyError, TypeError, ValueError):
        return _unavailable("registry unavailable")

    # A copied conversation or an older, unscoped binding is not ownership.
    claimed = set()
    bindings = {}
    partial = False
    for oid, records in sessions.items():
        if not _ID_RE.fullmatch(oid) or not isinstance(records, list):
            return _unavailable("invalid registry")
        for entry in records:
            if not isinstance(entry, dict):
                return _unavailable("invalid registry")
            pid = entry.get("paneId")
            if not isinstance(pid, str) or pid not in live_ids:
                continue
            if pid in claimed:
                bindings.pop(pid, None)
                partial = True
                continue
            claimed.add(pid)
            if not entry.get("store"):
                partial = True
                continue
            if entry["store"] != str(root):
                continue
            try:
                key = _step_key(project, root / "nodes" / f"{oid}.json")
            except (OSError, KeyError, TypeError, ValueError):
                partial = True
                continue
            if key not in wanted:
                continue
            if not entry.get("sessionId") or not isinstance(entry.get("windowKey"), str):
                partial = True
                continue
            bindings[pid] = (oid, entry["sessionId"], entry["windowKey"])

    report = _inspect_bindings(bindings, partial)
    try:
        if registry.read_bytes() != before:
            return _unavailable("bindings changed")
    except OSError:
        return _unavailable("registry unavailable")
    return report


def _inspect_bindings(bindings: dict, partial: bool) -> dict:
    # The default inspect lists connected clients, not every window with a live pane.
    windows = dict.fromkeys(key for _, _, key in bindings.values())
    tbin = resolve_tern_bin()
    if not tbin:
        return _unavailable("Tern unavailable")
    deadline = time.monotonic() + 1.5
    panes: Dict[str, Dict[str, Any]] = {}
    activity = {}
    ambiguous = set()
    inspected = False
    for key in windows or [""]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            partial = True
            break
        data = inspect_tern_window(tbin, key, min(remaining, 0.6))
        if (not data or not isinstance(data.get("panes"), list)
                or not all(isinstance(row, dict) and "pane" in row for row in data["panes"])):
            partial = True
            continue
        inspected = True
        _parse_tern_inspect_payload(data, panes, key)
        for row in data["panes"]:
            pid = str(row.get("pane"))
            if pid in activity:
                ambiguous.add(pid)
            activity[pid] = row.get("working") if isinstance(row.get("working"), bool) else None
    if not inspected:
        return _unavailable("inspection failed")
    workers = []
    for pid, (oid, sid, key) in bindings.items():
        pane = panes.get(pid)
        if (not pane or pid in ambiguous or pane["windowKey"] != key
                or not pane["live"] or pane.get("sessionId") != sid):
            partial = True
            continue
        if activity.get(pid) is None:
            partial = True
        workers.append({"outcomeId": oid, "paneId": pid, "sessionId": sid, "windowKey": pane["windowKey"],
                        "title": (pane.get("tabName") or pane["title"])[:160], "working": activity.get(pid)})
    return {"coverage": "partial" if partial else "complete", "workers": workers}
