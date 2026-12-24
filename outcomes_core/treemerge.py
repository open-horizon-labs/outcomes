"""Merging two copies of a tree: nothing either side added is lost.

A project's tree meets other copies of itself: what its remote has, its legacy branch,
the copy saved outside the checkout (`project.py`). Plain git and JSON on this
computer; nothing here reaches another machine.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .refs import incoming, upgraded
from .store import OutcomeStore


class StepFailed(Exception):
    """A git command or a merge could not finish; the message says what to do."""


def _git_env() -> Dict[str, str]:
    return {
        **os.environ,
        "GIT_AUTHOR_NAME": os.environ.get("GIT_AUTHOR_NAME", "outcomes"),
        "GIT_AUTHOR_EMAIL": os.environ.get("GIT_AUTHOR_EMAIL", "outcomes@local"),
        "GIT_COMMITTER_NAME": os.environ.get("GIT_COMMITTER_NAME", "outcomes"),
        "GIT_COMMITTER_EMAIL": os.environ.get("GIT_COMMITTER_EMAIL", "outcomes@local"),
    }


def _git(repo: Path, *args: str, env: Optional[Dict[str, str]] = None, check: bool = True) -> str:
    res = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                         env=env or _git_env(), check=False)
    if check and res.returncode != 0:
        raise StepFailed(f"git {' '.join(args[:2])} failed in {repo}: {(res.stderr or res.stdout).strip()}")
    return res.stdout.strip() if res.returncode == 0 else ""


def _git_ok(repo: Path, *args: str) -> bool:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False).returncode == 0


def _blob(repo: Path, rev: Optional[str], path: str) -> Optional[bytes]:
    if not rev:
        return None
    res = subprocess.run(["git", "-C", str(repo), "cat-file", "blob", f"{rev}:{path}"], capture_output=True, check=False)
    return res.stdout if res.returncode == 0 else None


_MISSING = object()


def _ordered_key(items: List[Any]) -> Optional[str]:
    if not items or not all(isinstance(i, dict) for i in items):
        return None
    for key in ("id", "name"):
        if all(key in i for i in items):
            return key
    return None


def _merge_json(base: Any, ours: Any, theirs: Any, prefer_theirs: bool = False) -> Any:
    """Three-way merge of store JSON: nothing either side added is lost.

    Lists of objects with an `id` (or `name`) are merged item by item; lists of
    plain values as sets; a value both sides changed differently goes to the side
    whose enclosing object has the newer `updatedAt` (ties: this machine).
    An item one side removed goes only when the other side left it unchanged.
    """
    if ours == theirs:
        return ours
    if base is not _MISSING and base == ours:
        return theirs
    if base is not _MISSING and base == theirs:
        return ours
    if isinstance(ours, dict) and isinstance(theirs, dict):
        b = base if isinstance(base, dict) else {}
        if "updatedAt" in ours and "updatedAt" in theirs:
            prefer_theirs = str(theirs["updatedAt"]) > str(ours["updatedAt"])
        out: Dict[str, Any] = {}
        for k in list(ours) + [k for k in theirs if k not in ours]:
            bv, ov, tv = b.get(k, _MISSING), ours.get(k, _MISSING), theirs.get(k, _MISSING)
            if ov is _MISSING:
                if bv is _MISSING or bv != tv:
                    out[k] = tv
                continue
            if tv is _MISSING:
                if bv is _MISSING or bv != ov:
                    out[k] = ov
                continue
            if k == "stateOfPlay" and isinstance(ov, dict) and isinstance(tv, dict):
                # One statement, never mixed: the one that replaced more (`seq`), whatever
                # the clocks say; between two that replaced the same one, the later.
                rank = lambda s: (s["seq"] if isinstance(s.get("seq"), int) else 0, str(s.get("at") or ""))
                out[k] = tv if rank(tv) > rank(ov) else ov
                continue
            out[k] = _merge_json(bv, ov, tv, prefer_theirs)
        return out
    if isinstance(ours, list) and isinstance(theirs, list):
        b = base if isinstance(base, list) else []
        key = _ordered_key(ours + theirs + b)
        if key:
            bmap = {i[key]: i for i in b}
            omap = {i[key]: i for i in ours}
            tmap = {i[key]: i for i in theirs}
            out_list: List[Any] = []
            for i in ours:
                k = i[key]
                if k in tmap:
                    out_list.append(_merge_json(bmap.get(k, _MISSING), i, tmap[k], prefer_theirs))
                elif not (k in bmap and bmap[k] == i):
                    out_list.append(i)
            for i in theirs:
                k = i[key]
                if k not in omap and not (k in bmap and bmap[k] == i):
                    out_list.append(i)
            stamps = [i.get("at") or i.get("recordedAt") for i in out_list]
            if all(isinstance(s, str) for s in stamps):
                out_list.sort(key=lambda i: str(i.get("at") or i.get("recordedAt")))
            return out_list
        if all(not isinstance(i, (dict, list)) for i in ours + theirs + b):
            kept = [i for i in ours if not (i in b and i not in theirs)]
            return kept + [i for i in theirs if i not in ours and i not in b]
    return theirs if prefer_theirs else ours


def _merge_file(path: str, base: Optional[bytes], ours: Optional[bytes], theirs: Optional[bytes]) -> Optional[bytes]:
    if ours is None:
        return theirs
    if theirs is None:
        return ours
    if path.endswith(".json"):
        try:
            b = json.loads(base.decode("utf-8")) if base is not None else _MISSING
            merged = _merge_json(b, json.loads(ours.decode("utf-8")), json.loads(theirs.decode("utf-8")))
            if isinstance(merged, dict) and isinstance(merged.get("refs"), list):
                merged["refs"] = sorted(merged["refs"])
            return (json.dumps(merged, indent=2, sort_keys=True) + "\n").encode("utf-8")
        except ValueError:
            return ours
    lines = ours.decode("utf-8", "replace").splitlines()
    extra = [ln for ln in theirs.decode("utf-8", "replace").splitlines() if ln not in lines]
    return ("\n".join(lines + extra) + "\n").encode("utf-8")


def _changed(root: Path, base: Optional[str], rev: str) -> List[str]:
    out = (
        _git(root, "diff", "--name-only", "-z", "--no-renames", base, rev)
        if base
        else _git(root, "ls-tree", "-r", "-z", "--name-only", rev)
    )
    return [p for p in out.split("\0") if p]


def _save_uncommitted(root: Path) -> None:
    if _git(root, "status", "--porcelain"):
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "outcomes: save before sync")


def merge_store(store: OutcomeStore, theirs_ref: str, host: str,
                view: Optional[Callable[[str, Optional[bytes]], Optional[bytes]]] = None) -> str:
    """Bring another copy's history (`theirs_ref`) into the local store; `host` names
    that copy in the result. Returns what happened.

    `view` gives the part of a file the other side is known to hold, None for nothing. What
    it leaves out is missing there by design, so its absence removes nothing here."""
    root = store.root
    ours = _git(root, "rev-parse", "HEAD")
    theirs = _git(root, "rev-parse", theirs_ref)
    if ours == theirs:
        return "same"
    if _git_ok(root, "merge-base", "--is-ancestor", theirs, ours):
        return "nothing new there"
    if view is None and _git_ok(root, "merge-base", "--is-ancestor", ours, theirs):
        _git(root, "merge", "-q", "--ff-only", theirs)
        store.upgrade()
        store.keep_copy()
        return f"brought in {host}'s changes"

    def read(rev: Optional[str], path: str) -> Optional[bytes]:
        # A copy not yet upgraded must compare like with like, or what one side removed comes back.
        return upgraded(path, _blob(root, rev, path))

    base = _git(root, "merge-base", ours, theirs, check=False) or None
    changed_ours = set(_changed(root, base, ours))
    changed_theirs = _changed(root, base, theirs)
    with store.exclusive():
        _git(root, "merge", "-q", "-s", "ours", "--no-ff", "--no-commit", "--allow-unrelated-histories", theirs)
        try:
            for path in changed_theirs:
                if path == ".revision" or path.startswith("packs/"):
                    continue
                tv = incoming(path, _blob(root, theirs, path), read(base, path))
                if view is not None:
                    tv = view(path, tv)
                    if tv is None:
                        continue
                    content = _merge_file(path, view(path, read(base, path)), read(ours, path), tv)
                else:
                    content = tv if path not in changed_ours else _merge_file(
                        path, read(base, path), read(ours, path), tv
                    )
                target = root / path
                if content is None:
                    if target.exists():
                        target.unlink()
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(content)

            def rev_of(rev: str) -> int:
                try:
                    return int((_blob(root, rev, ".revision") or b"0").decode().strip() or 0)
                except ValueError:
                    return 0

            (root / ".revision").write_text(f"{max(rev_of(ours), rev_of(theirs)) + 1}\n", encoding="utf-8")
            for node in store.list_nodes(include_archived=True):
                store._write_pack(node["id"])
            _git(root, "add", "-A")
            _git(root, "commit", "-q", "-m", f"outcomes: merge the tree from {host}")
        except BaseException:
            _git(root, "merge", "--abort", check=False)
            _git(root, "reset", "-q", "--hard", ours, check=False)
            raise
    store.keep_copy()
    return f"merged {host}'s changes with this machine's"


def _different_work(root: Path, theirs: str) -> bool:
    """Two trees that both hold steps and share none belong to different work. Their commits
    do not tell: a tree cloned from what was published has a history of its own."""
    def steps(rev: str) -> set:
        return set(_git(root, "ls-tree", "--name-only", rev, "nodes/", check=False).splitlines())

    mine, other = steps("HEAD"), steps(theirs)
    return bool(mine and other) and not mine & other
