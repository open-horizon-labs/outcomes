"""Exchange only explicitly shared board records. No checkout, index or tree push."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Iterable

from . import board
from .copies import address
from .store import OutcomeError, OutcomeStore, ValidationError
from .treemerge import StepFailed, _git, _git_env, _git_ok

REF = "refs/outcomes/board"
_FIELDS = {"id", "fromStep", "toStep", "replyTo", "text", "sender", "createdAt", "expiresAt"}


def _merge(records: dict, messages: Iterable[dict]) -> None:
    for message in messages:
        if records.setdefault(message["id"], message) != message:
            raise OutcomeError("Conflicting board messages with the same ID. Nothing was overwritten.")


def _snapshot(repo: Path, tip: str) -> dict:
    if not tip:
        return {}
    try:
        if _git(repo, "ls-tree", "--name-only", tip) != "board.json":
            raise ValueError
        messages = json.loads(_git(repo, "cat-file", "blob", f"{tip}:board.json"))["messages"]
        if not isinstance(messages, list):
            raise ValueError
        for message in messages:
            if not isinstance(message, dict) or message.keys() != _FIELDS:
                raise ValueError
            board._validate_record(message)
        result = {}
        _merge(result, messages)
        return result
    except (ValueError, KeyError, TypeError, ValidationError) as exc:
        raise OutcomeError(f"Invalid message data in {REF}.") from exc


def _commit(repo: Path, parent: str, records: dict) -> str:
    def feed(command: str, data: str, *args: str) -> str:
        result = subprocess.run(["git", "-C", repo, command, *args], input=data, capture_output=True,
                                text=True, env=_git_env())
        if result.returncode:
            raise OutcomeError(f"git {command} failed: {result.stderr.strip()}")
        return result.stdout.strip()

    messages = sorted(records.values(), key=lambda m: (m["createdAt"], m["id"]))
    blob = feed("hash-object", json.dumps({"messages": messages}, indent=2) + "\n", "-w", "--stdin")
    tree = feed("mktree", f"100644 blob {blob}\tboard.json\n")
    # Never attach local code, the outcomes tree, or a forwarding peer's history.
    parents = ["-p", parent] if parent else []
    return _git(repo, "commit-tree", tree, *parents, "-m", "Sync project board")


def _tip(repo: Path, remote: str) -> str:
    return _git(repo, "ls-remote", "--refs", remote, REF).partition("\t")[0]


def _exchange(repo: Path, remote: str, outgoing: list[dict], *, forward: bool) -> dict:
    for _ in range(5):
        local = _git(repo, "rev-parse", "--verify", "-q", REF, check=False)
        parent = _tip(repo, remote)
        if parent and not _git_ok(repo, "cat-file", "-e", f"{parent}^{{commit}}"):
            _git(repo, "fetch", "--no-tags", "--no-write-fetch-head", "--no-recurse-submodules", remote, parent)
        original = _snapshot(repo, parent)
        records = original.copy()
        # A trusted project checkout may itself accept Git pushes from workers.
        if forward and local and local != parent:
            _merge(records, _snapshot(repo, local).values())
        _merge(records, outgoing)
        now = board._stamp(board._now())
        records = {key: m for key, m in records.items() if not m["expiresAt"] or m["expiresAt"] > now}
        tip = parent
        if records != original:
            tip = _commit(repo, parent, records)
            try:
                _git(repo, "push", "--no-follow-tags", "--recurse-submodules=no", remote, f"{tip}:{REF}")
            except StepFailed:
                if _tip(repo, remote) != parent:
                    continue  # A concurrent publisher won. Merge its posts before retrying.
                raise
        if tip and tip != local:
            try:
                _git(repo, "update-ref", "--no-deref", REF, tip, local)
            except StepFailed:
                if _git(repo, "rev-parse", "--verify", "-q", REF, check=False) != local:
                    continue
                raise
        return records
    raise OutcomeError("The board kept changing. New posts are still queued; sync again.")


def exchange(store: OutcomeStore, *, enable: bool = False, local: bool = False) -> dict:
    """Ordinary reads and posts exchange data only after explicit opt-in."""
    path = board._path(store)
    repo = store.root
    with store.exclusive():
        messages, sync = board._load(path, board._now())
        if local or (not enable and sync is None):
            if sync is not None:
                board._save(path, messages)
            return {"enabled": False, "shared": 0}
    # Never hold the outcomes lock across network operations. Re-read before saving.
    try:
        remote = _git(repo, "config", "--get", "outcomes.boardRemote", check=False) or "origin"
        target = address(_git(repo, "remote", "get-url", remote))
        push = _git(repo, "remote", "get-url", "--push", "--all", remote).splitlines()
        if not target or len(push) != 1 or address(push[0]) != target:
            raise OutcomeError("The project board needs a single matching Git fetch and push destination.")
        if sync is not None and sync["remote"] != target:
            raise OutcomeError("Board destination changed. Use --local before opting into another destination.")
        ids = set(sync["ids"]) if sync else set()
        forward = sync is not None and _git(repo, "config", "--bool", "outcomes.boardForward", check=False) == "true"
        shared = _exchange(repo, remote, [m for m in messages if m["id"] in ids], forward=forward)
    except StepFailed as exc:
        raise OutcomeError(str(exc)) from exc
    with store.exclusive():
        messages, current = board._load(path, board._now())
        if (current is None) != (sync is None) or (current and current["remote"] != target):
            raise OutcomeError("Board settings changed during sync. Run again.")
        merged = {m["id"]: m for m in messages}
        _merge(merged, shared.values())
        ids = set(current["ids"]) if current else set()
        ids.update(shared)
        settings = {"remote": target, "ids": sorted(ids)}
        if settings != current or len(merged) != len(messages):
            board._save(path, list(merged.values()), settings)
    return {"enabled": True, "shared": len(shared)}
