"""What a step points at: a wm³ concept, a Tether chat, a GitHub issue.

The step keeps only the reference, as `concept:KEY`, `chat:ID` or `issue:owner/repo#N`.
What each one says now is asked of the system that owns it (`readers`).
"""

from __future__ import annotations

import json
import re
from typing import Any, Dict, Iterable, List, Optional

from .store import OutcomeStore, ValidationError, _atomic_write, utc_now

_OWNER_REPO = r"([A-Za-z0-9][A-Za-z0-9_-]*)/([A-Za-z0-9._-]+)"
_ISSUE_URL = re.compile(rf"https?://(?:www\.)?github\.com/{_OWNER_REPO}/issues/([1-9][0-9]*)/?(?:[?#]\S*)?")
_ISSUE_SHORT = re.compile(rf"{_OWNER_REPO}#([1-9][0-9]*)")
_ISSUE_HERE = re.compile(r"#([1-9][0-9]*)")
_CHAT_ID = re.compile(r"[0-9a-f]{12}")  # as Tether makes them
_GITHUB_ORIGIN = re.compile(
    rf"(?:https?://(?:[^/@\s]+@)?github\.com/|ssh://git@(?:ssh\.)?github\.com(?::[0-9]+)?/|git@github\.com:){_OWNER_REPO}/?"
)


def github_repo(origin: Optional[str]) -> Optional[str]:
    """`owner/repo`, lower-cased, of a repository address on GitHub; None for any other."""
    match = _GITHUB_ORIGIN.fullmatch(str(origin or "").strip())
    return _repository(match[1], match[2]) if match else None


def _repository(owner: str, name: str) -> Optional[str]:
    name = name.lower().removesuffix(".git")
    return None if name in ("", ".", "..") else f"{owner.lower()}/{name}"


def normalise(ref: str, node: Optional[Dict[str, Any]] = None) -> str:
    """The one spelling of a reference. `node` is the step it is for: `#12` is an issue of
    that step's primary repository."""
    text = str(ref or "").strip()
    kind, colon, body = text.partition(":")
    if colon and kind in ("concept", "chat"):
        body = body.strip()
        if (body and body.isprintable()) if kind == "concept" else _CHAT_ID.fullmatch(body):
            return f"{kind}:{body}"
        if kind == "chat":
            raise ValidationError(f"'{ref}' is not a chat reference. A chat id is the 12 characters Tether gives "
                                  "a chat, each 0-9 or a-f, as in chat:0123456789ab. `outcomes unaligned` lists "
                                  "chats with their ids.")
    else:
        if colon and kind == "issue":
            text = body.strip()
        match = _ISSUE_URL.fullmatch(text) or _ISSUE_SHORT.fullmatch(text)
        repo = _repository(match[1], match[2]) if match else None
        if repo:
            return f"issue:{repo}#{match[3]}"
        match = _ISSUE_HERE.fullmatch(text)
        if match:
            primary = next((r for r in (node or {}).get("repos") or [] if r.get("role") == "primary"), {})
            repo = github_repo(primary.get("origin"))
            if repo:
                return f"issue:{repo}#{match[1]}"
            raise ValidationError(f"'{ref}' does not say which repository, and there is no step with a GitHub "
                                  "repository to take it from. Write it as owner/repo#12.")
    raise ValidationError(f"'{ref}' is not a reference. Write concept:KEY, chat:ID, or an issue as owner/repo#12, "
                          "its https://github.com/… address, or #12.")


def of_kind(node: Dict[str, Any], kind: str) -> List[str]:
    """The step's references of one kind, without the kind: concept keys, chat ids, `owner/repo#N`."""
    prefix = f"{kind}:"
    return [ref[len(prefix):] for ref in node.get("refs") or [] if ref.startswith(prefix)]


def upgrade(node: Dict[str, Any]) -> bool:
    """Turn a step written with `conceptRefs` into one with `refs`. Says whether it changed."""
    if "conceptRefs" not in node:
        return False
    keys = (str(key).strip() for key in node.pop("conceptRefs") or [])
    node["refs"] = sorted({*(node.get("refs") or []), *(f"concept:{key}" for key in keys if key)})
    return True


def complete(node: Dict[str, Any], earlier: Iterable[Dict[str, Any]]) -> List[str]:
    """Bring a step to the current shape; returns what was restored to it.

    This release always writes `refs`, so a step without it was last written by an older one,
    which drops what it does not know. Its references and state of play come back from
    `earlier` versions of the step, newest first. Where it has `conceptRefs`, those are its concepts."""
    if "refs" in node:
        upgrade(node)
        return []
    concepts: Optional[List[str]] = [] if "conceptRefs" in node else None
    others: Optional[List[str]] = None
    state = node.get("stateOfPlay")
    upgrade(node)
    have = set(node.get("refs") or [])
    for old in earlier:
        had_refs = "refs" in old
        if had_refs or "conceptRefs" in old:
            upgrade(old)
            if concepts is None:
                concepts = [ref for ref in old["refs"] if ref.startswith("concept:")]
            if others is None and had_refs:
                others = [ref for ref in old["refs"] if not ref.startswith("concept:")]
        state = state or old.get("stateOfPlay")
        if concepts is not None and others is not None and state:
            break
    node["refs"] = sorted(have.union(concepts or [], others or []))
    restored = [ref for ref in node["refs"] if ref not in have]
    if state and not node.get("stateOfPlay"):
        node["stateOfPlay"] = state
        restored.append("state of play")
    return restored


def upgraded(path: str, content: Optional[bytes]) -> Optional[bytes]:
    """A file of a tree as it is written now, for a copy that has not been upgraded."""
    if content is None or not path.startswith("nodes/") or b'"conceptRefs"' not in content:
        return content
    try:
        node = json.loads(content.decode("utf-8"))
    except ValueError:
        return content
    upgrade(node)
    return (json.dumps(node, indent=2, sort_keys=True) + "\n").encode("utf-8")


def incoming(path: str, content: Optional[bytes], base: Optional[bytes]) -> Optional[bytes]:
    """A file of another copy as it merges here; `base` is what both started from, upgraded.

    A step with no `refs` was written by a release that knows neither them nor the state of
    play, so what it could not carry it did not remove. Only its `conceptRefs` speak, and only
    for concepts."""
    if content is None or not path.startswith("nodes/"):
        return content
    try:
        node = json.loads(content)
        before = json.loads(base) if base else {}
    except ValueError:
        return content
    if "refs" in node:
        return upgraded(path, content)
    says_concepts = "conceptRefs" in node
    carried = [ref for ref in before.get("refs") or [] if not (says_concepts and ref.startswith("concept:"))]
    keeps_state = bool(before.get("stateOfPlay")) and not node.get("stateOfPlay")
    if keeps_state:
        node["stateOfPlay"] = before["stateOfPlay"]
    if upgrade(node) or carried:
        node["refs"] = sorted({*(node.get("refs") or []), *carried})
    elif not keeps_state:
        return content
    return (json.dumps(node, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _save(store: OutcomeStore, node: Dict[str, Any], refs: set) -> List[str]:
    """Inside `store.exclusive()`."""
    ordered = sorted(refs)
    if ordered != node.get("refs"):
        node["refs"] = ordered
        node["updatedAt"] = utc_now()
        path = store._node_path(node["id"])
        _atomic_write(path, json.dumps(node, indent=2, sort_keys=True) + "\n")
        store._bump_revision(store.revision(), f"outcome: references of {node['id']}",
                             [path, store._write_pack(node["id"])])
    return ordered


def add(store: OutcomeStore, step_id: str, refs: List[str]) -> List[str]:
    """Point a step at these too; returns all it points at. Nothing is added if one is malformed."""
    with store.exclusive():
        node = store.get_node(step_id)
        wanted = [normalise(ref, node) for ref in refs]
        return _save(store, node, {*(node.get("refs") or []), *wanted})


def remove(store: OutcomeStore, step_id: str, refs: List[str]) -> List[str]:
    """Stop pointing at these; returns what is left. Nothing is removed if one is not there."""
    with store.exclusive():
        node = store.get_node(step_id)
        have = set(node.get("refs") or [])
        wanted = {ref if ref in have else normalise(ref, node) for ref in refs}
        absent = sorted(wanted - have)
        if absent:
            raise ValidationError(f"{step_id} does not point at {', '.join(absent)}; nothing was removed.")
        return _save(store, node, have - wanted)


def steps_for(store: OutcomeStore, ref: str) -> List[Dict[str, Any]]:
    """The steps that name a reference."""
    wanted = normalise(ref)
    return [node for node in store.list_nodes() if wanted in (node.get("refs") or [])]
