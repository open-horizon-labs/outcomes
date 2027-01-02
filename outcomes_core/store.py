"""Git-backed Operational S&T Outcome Store, checkpoints, and Context Packs.

Storage layout inside the Outcome Store repo:
  nodes/<id>.json               One JSON document per outcome/tactic node
  checkpoints/<id>/<ts>-<sid>.json
                                Append-only deterministic boundary checkpoints
  packs/<id>/general.md         Compiled Context Pack (wm3-compatible header + S&T lineage)
  sufficiency/<parent_id>.json  Sufficiency groups for sibling tactics under a parent
  .revision                     Monotonic integer store revision (guarded by CAS + lock)
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple

from .copies import copy_is_current, save_copy

try:  # POSIX; the lock that keeps two processes from taking one request is skipped elsewhere
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]

VALID_STATUSES = ("active", "paused", "blocked", "needs_judgment", "done", "archived")
VALID_DISPOSITIONS = ("provisional", "candidate", "selected", "rejected", "deferred")
VALID_STANCES = ("note", "hypothesize", "steer", "split", "pause", "interrupt")
VALID_SUFFICIENCY_MODES = ("all_required", "alternatives", "conditional")
OH_STAGE_ORDER = (
    "aim",
    "problem-space",
    "problem-statement",
    "problem-weave",
    "solution-space",
    "execute",
    "ship",
)
# Milestones Autopilot and `next` step through by default. `problem-statement` and
# `problem-weave` remain first-class skills and stages when needed, not forced turns.
AUTOPILOT_STAGE_ORDER = (
    "aim",
    "problem-space",
    "solution-space",
    "execute",
    "ship",
)
OH_ADVERSARIAL_KINDS = ("simulate", "dissent", "review", "salvage")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
_SLUG_CLEAN = re.compile(r"[^a-z0-9]+")


class OutcomeError(Exception):
    """Base error for Outcome Core operations."""


class ValidationError(OutcomeError):
    """Raised when an S&T invariant or payload check fails."""


class ConflictError(OutcomeError):
    """Raised on optimistic CAS revision mismatch."""


class DirtyWorktreeError(OutcomeError):
    """Raised when archiving an outcome with dirty worktrees or active jobs without force."""


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def slugify(text: str, prefix: str = "out") -> str:
    base = _SLUG_CLEAN.sub("-", (text or "").strip().lower()).strip("-")[:36]
    suffix = uuid.uuid4().hex[:6]
    return f"{base}-{suffix}" if base else f"{prefix}-{suffix}"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}.{uuid.uuid4().hex[:6]}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": os.environ.get("GIT_AUTHOR_NAME", "outcomes"),
        "GIT_AUTHOR_EMAIL": os.environ.get("GIT_AUTHOR_EMAIL", "outcomes@local"),
        "GIT_COMMITTER_NAME": os.environ.get("GIT_COMMITTER_NAME", "outcomes"),
        "GIT_COMMITTER_EMAIL": os.environ.get("GIT_COMMITTER_EMAIL", "outcomes@local"),
    }
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        env=env,
        check=check,
    )


def _scrub_secret_url(url: str) -> str:
    """The URLs in `url` without their secrets: a password, or the lone token a web address
    carries as its user. A plain `git@` user stays."""
    def scrub(found: "re.Match[str]") -> str:
        scheme, who = found[1], found[2]
        user, password, _ = who.partition(":")
        if scheme.lower() in ("http://", "https://") or not user:
            return scheme
        return f"{scheme}{user}@"

    return re.sub(r"(?i)\b([a-z][a-z0-9+.-]*://)([^/\s?#]*)@", scrub, url or "")


def plain_name(name: Any) -> bool:
    """One ordinary path component: a repository's or skill's name is used to build paths."""
    return isinstance(name, str) and name not in ("", ".", "..") and not any(c in name for c in "/\\\0")


def _clean_repos(repos: Optional[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for raw in repos or []:
        if not isinstance(raw, dict):
            raise ValidationError("Each repo entry must be an object.")
        name = str(raw.get("name") or "").strip()
        origin = _scrub_secret_url(str(raw.get("origin") or "").strip())
        if not name:
            raise ValidationError("Repo entry requires a non-empty 'name'.")
        if not plain_name(name):
            raise ValidationError(f"Repo name '{name}' must be a plain folder name, without '/' or '..'.")
        role = str(raw.get("role") or ("primary" if not out else "reach")).strip()
        if role not in ("primary", "reach"):
            raise ValidationError(f"Invalid repo role '{role}'; expected 'primary' or 'reach'.")
        entry: Dict[str, Any] = {
            "name": name,
            "origin": origin,
            "branch": str(raw.get("branch") or "").strip(),
            "role": role,
        }
        if raw.get("localPath"):
            entry["localPath"] = str(raw["localPath"]).strip()
        if raw.get("hydrateCmd"):
            entry["hydrateCmd"] = str(raw["hydrateCmd"]).strip()
        if raw.get("skills"):
            entry["skills"] = [str(s).strip() for s in raw["skills"] if str(s).strip()]
            if not all(plain_name(s) for s in entry["skills"]):
                raise ValidationError(f"Skill names of repo '{name}' must be plain folder names.")
        out.append(entry)
    return out


def unrecorded_repos(node: Dict[str, Any]) -> List[str]:
    """A repository binding identifies a project, not the code another machine will get."""
    repos = node.get("repos")
    if not repos or node.get("status") == "done":
        return []
    recorded = {item["repo"] for item in (node.get("stateOfPlay") or {}).get("work") or []
                if item.get("repo") and item.get("commit")}
    return [repo["name"] for repo in repos if repo["name"] not in recorded]


def _unrecorded_code(node: Dict[str, Any]) -> str:
    missing = ", ".join(f"`{name}`" for name in unrecorded_repos(node))
    return f"**No recorded commit:** {missing}." if missing else ""


def state_of_play_lines(state: Dict[str, Any]) -> List[str]:
    """A step's state of play as lines for a reader, in the context pack and on the command line."""
    lines = [f"- **Where it stands:** {state.get('stands', '')}", f"- **Next:** {state.get('next', '')}"]
    if state.get("blocker"):
        lines.append(f"- **Waits on:** {state['blocker']}")
    for w in state.get("work") or []:
        on = f" on `{w['branch']}`" if w.get("branch") else ""
        lines.append(f"- **Code:** `{w.get('repo')}`{on} at `{str(w.get('commit') or '')[:12]}`")
    at = str(state.get("at") or "")
    age = age_of(at)
    lines.append(f"- **Recorded:** {age} ({at})" if age else f"- **Recorded:** {at}")
    return lines


def age_of(stamp: str) -> str:
    """How long ago a `utc_now` stamp was, in words; "" when it is not one."""
    try:
        then = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return ""
    seconds = (datetime.now(timezone.utc) - then).total_seconds()
    if seconds < -60:  # more than clocks drift apart: the writer's was wrong
        return "dated in the future"
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            count = int(seconds // size)
            return f"{count} {unit}{'' if count == 1 else 's'} ago"
    return "just now"


def can_receive_work(node: Dict[str, Any]) -> bool:
    return node.get("status") not in ("done", "archived") and node.get("disposition") not in ("candidate", "rejected")


def pending_assignment(node: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    assignment = node.get("assignment")
    if assignment and not any(assignment.get(k) for k in ("answeredAt", "failedAt", "unconfirmedAt")):
        return assignment
    return None


def _remove_assignment_request(node: Dict[str, Any]) -> None:
    """Restore the prior workflow receipt unless new work replaced the assignment."""
    if (node.get("request") or {}).get("kind") == "ack":
        previous = node.pop("request").get("previous")
        if previous:
            node["request"] = previous


def _wake_for_assignment(node: Dict[str, Any]) -> None:
    """Idle workers watch for untaken requests, including after a queued run is cancelled."""
    assignment = pending_assignment(node)
    prior = node.get("request")
    if not assignment or assignment.get("takenAt") or (prior and not prior.get("takenAt")):
        return
    node["request"] = {
        "kind": "ack", "id": assignment["id"], "at": assignment["at"],
        "targetPane": assignment["paneId"], "targetSession": assignment["sessionId"],
    }
    if prior:
        node["request"]["previous"] = prior


def request_matches(req: Dict[str, Any], pane_id: str, session_id: str) -> bool:
    """An omitted caller identity never matches a specified target."""
    return (not req.get("targetPane") or req["targetPane"] == pane_id) and (
        not req.get("targetSession") or req["targetSession"] == session_id
    )


class OutcomeStore:
    """Single-writer Git-backed Operational S&T Outcome Store.

    All mutations serialize under an in-process lock, verify an optional
    `expected_revision` (CAS), write partitioned files, and commit to Git.
    """

    def __init__(self, root: str | Path, git_commit: bool = True, *, initialize: bool = True) -> None:
        self.root = Path(root).expanduser().resolve()
        self.git_commit = git_commit
        self._lock = threading.RLock()
        if initialize:
            self._init_repo()
            self.upgrade()
        elif not (self.root / ".revision").is_file():
            raise OutcomeError("No existing Outcomes tree at this location.")

    def upgrade(self) -> None:
        """Bring steps written by an older release to the current shape (see `refs.complete`)."""
        from . import refs  # imports this module

        def stale() -> List[Path]:
            return [p for p in (self.root / "nodes").glob("*.json")
                    if b'"refs"' not in (text := p.read_bytes()) or b'"conceptRefs"' in text]

        if not stale():
            return
        with self.exclusive():
            steps = {path: json.loads(path.read_text(encoding="utf-8")) for path in stale()}
            earlier = self._earlier_versions([path for path, node in steps.items() if "refs" not in node])
            written: List[Path] = []
            restored: List[str] = []
            for path, node in steps.items():
                if "refs" in node and "conceptRefs" not in node:
                    continue
                back = refs.complete(node, earlier.get(path, []))
                if back:
                    restored.append(f"- {node['id']}: {', '.join(back)}")
                _atomic_write(path, json.dumps(node, indent=2, sort_keys=True) + "\n")
                written.append(path)
            if written:
                message = "outcomes: bring steps to the current shape"
                if restored:
                    message += "\n\nRestored what an older release had dropped:\n" + "\n".join(sorted(restored))
                self._bump_revision(self.revision(), message, written)

    def _earlier_versions(self, paths: List[Path]) -> Dict[Path, List[Dict[str, Any]]]:
        """Every version of these files in the tree's history, newest first."""
        if not paths or not self.git_commit:
            return {}
        names = {path.relative_to(self.root).as_posix(): path for path in paths}
        log = _git(self.root, "log", "--date-order", "--full-history", "-m", "--raw", "--no-abbrev",
                   "--no-renames", "--format=", "HEAD", "--", *names, check=False).stdout
        blobs: Dict[Tuple[Path, str], None] = {}
        for line in log.splitlines():
            meta, _, name = line.partition("\t")
            if name in names and meta.split()[3].strip("0"):
                blobs[names[name], meta.split()[3]] = None
        if not blobs:
            return {}
        out = subprocess.run(["git", "-C", str(self.root), "cat-file", "--batch"], capture_output=True,
                             check=True, input="".join(f"{blob}\n" for _, blob in blobs).encode()).stdout
        found: Dict[Path, List[Dict[str, Any]]] = {}
        at = 0
        for path, _ in blobs:
            start = out.index(b"\n", at) + 1
            end = start + int(out[at:start].split()[2])
            with contextlib.suppress(ValueError):
                found.setdefault(path, []).append(json.loads(out[start:end]))
            at = end + 1
        return found

    def _init_repo(self) -> None:
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            for sub in ("nodes", "checkpoints", "packs", "sufficiency"):
                (self.root / sub).mkdir(exist_ok=True)
            rev_file = self.root / ".revision"
            if not rev_file.exists():
                _atomic_write(rev_file, "0\n")
            if self.git_commit and not (self.root / ".git").exists():
                _git(self.root, "init", "-b", "main", check=False)
                if not (self.root / ".git" / "HEAD").exists():
                    _git(self.root, "init")
                gitignore = self.root / ".gitignore"
                if not gitignore.exists():
                    _atomic_write(gitignore, "*.tmp.*\n__pycache__/\n")
                _git(self.root, "add", ".revision", ".gitignore")
                _git(self.root, "commit", "-m", "Initialize outcomes store", check=False)

    # -- Revision & Git helpers -------------------------------------------------

    @contextlib.contextmanager
    def exclusive(self) -> Iterator[None]:
        """Hold the store against every other process (and thread) until the block ends.

        Re-entrant. For a decision that reads the tree and then writes it, such as taking
        a request, which must happen once however many processes ask at the same moment.
        """
        with self._lock:
            depth = getattr(self, "_exclusive_depth", 0)
            fd = None
            if depth == 0 and fcntl is not None:
                path = self._lock_path()
                try:
                    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
                except FileNotFoundError as exc:
                    raise OutcomeError(f"The repository that holds the tree at {self.root} is gone ({path.parent}). Run "
                                       "`outcomes project init` in a checkout of the project to bring its copy back.") from exc
                fcntl.flock(fd, fcntl.LOCK_EX)
            self._exclusive_depth = depth + 1
            try:
                yield
            finally:
                self._exclusive_depth = depth
                if fd is not None:
                    os.close(fd)

    def _lock_path(self) -> Path:
        """In the tree's git directory: the same file for every process whatever its
        environment, and never part of the tree, which is shared."""
        git = self.root / ".git"
        if git.is_file():  # a linked worktree: "gitdir: PATH"
            git = self.root / git.read_text(encoding="utf-8").removeprefix("gitdir:").strip()
        return (git if git != self.root / ".git" or git.is_dir() else self.root) / "outcomes.lock"

    def save_copy(self) -> str:
        """Bring the tree's second copy up to date. Returns "" when it is, else why not.
        Waits for other writers only when there is something to copy."""
        if copy_is_current(self.root):
            return ""
        with self.exclusive():
            return save_copy(self.root)

    def keep_copy(self) -> None:
        """After a commit. The change itself is recorded, so a failed copy is a warning."""
        problem = self.save_copy()
        if problem:
            print(f"warning: {problem}", file=sys.stderr)

    def revision(self) -> int:
        with self._lock:
            try:
                return int((self.root / ".revision").read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                return 0

    def _check_cas(self, expected_revision: Optional[int]) -> int:
        current = self.revision()
        if expected_revision is not None and int(expected_revision) != current:
            raise ConflictError(
                f"Outcome store revision conflict: expected {expected_revision}, current is {current}."
            )
        return current

    def _bump_revision(self, current: int, message: str, paths: Iterable[Path]) -> int:
        nxt = current + 1
        rev_file = self.root / ".revision"
        _atomic_write(rev_file, f"{nxt}\n")
        if self.git_commit:
            rel_paths = [str(p.relative_to(self.root)) for p in paths if p.exists()]
            rel_paths.append(".revision")
            _git(self.root, "add", *rel_paths)
            status = _git(self.root, "status", "--porcelain", check=False).stdout.strip()
            if status:
                _git(self.root, "commit", "-m", message, check=False)
            self.keep_copy()
        return nxt

    # -- Read helpers -----------------------------------------------------------

    def _node_path(self, outcome_id: str) -> Path:
        if not _ID_RE.match(outcome_id or ""):
            raise ValidationError(f"Invalid outcome id '{outcome_id}'.")
        return self.root / "nodes" / f"{outcome_id}.json"

    def _read_node(self, outcome_id: str) -> Dict[str, Any]:
        p = self._node_path(outcome_id)
        if not p.is_file():
            raise ValidationError(f"No such outcome: '{outcome_id}'.")
        return json.loads(p.read_text(encoding="utf-8"))

    def list_nodes(self, include_archived: bool = False) -> List[Dict[str, Any]]:
        with self._lock:
            nodes: List[Dict[str, Any]] = []
            for p in sorted((self.root / "nodes").glob("*.json")):
                data = json.loads(p.read_text(encoding="utf-8"))
                if include_archived or data.get("status") != "archived":
                    nodes.append(data)
            nodes.sort(key=lambda n: (n.get("depth", 0), n.get("createdAt", ""), n.get("id", "")))
            return nodes

    def get_node(self, outcome_id: str) -> Dict[str, Any]:
        with self._lock:
            return self._read_node(outcome_id)

    def ancestors(self, outcome_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            chain: List[Dict[str, Any]] = []
            cur = self._read_node(outcome_id)
            seen = {cur["id"]}
            while cur.get("parentId"):
                pid = cur["parentId"]
                if pid in seen:
                    break
                seen.add(pid)
                parent = self._read_node(pid)
                chain.append(parent)
                cur = parent
            chain.reverse()
            return chain

    def ancestor_chain(self, outcome_id: str) -> List[Dict[str, Any]]:
        """Ordered path from root (depth 0) down to immediate parent (depth d-1)."""
        return self.ancestors(outcome_id)

    def children(self, parent_id: Optional[str], include_archived: bool = False) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                n for n in self.list_nodes(include_archived=include_archived)
                if n.get("parentId") == parent_id
            ]

    def children_of(self, parent_id: Optional[str], include_archived: bool = False) -> List[Dict[str, Any]]:
        """Direct child S&T steps under `parent_id` (or top-level roots when None)."""
        return self.children(parent_id, include_archived=include_archived)

    def descendants_of(self, outcome_id: str, include_archived: bool = False) -> List[Dict[str, Any]]:
        """All descendant S&T steps beneath `outcome_id` at arbitrary depth."""
        with self._lock:
            nodes = self.list_nodes(include_archived=include_archived)
            by_parent: Dict[Optional[str], List[Dict[str, Any]]] = {}
            for n in nodes:
                by_parent.setdefault(n.get("parentId"), []).append(n)
            out: List[Dict[str, Any]] = []
            seen = {outcome_id}

            def walk(pid: str) -> None:
                for child in by_parent.get(pid, []):
                    cid = child["id"]
                    if cid in seen:
                        continue
                    seen.add(cid)
                    out.append(child)
                    walk(cid)

            walk(outcome_id)
            return out

    def step_view(self, outcome_id: str, include_archived: bool = False) -> Dict[str, Any]:
        """Zoomed view for one S&T step: ancestor spine + local step + direct children."""
        with self._lock:
            node = dict(self._read_node(outcome_id))
            node["coherence"] = self._compute_coherence(node)
            node["sufficiencyGroups"] = self.get_sufficiency_groups(outcome_id)
            ancs = []
            for anc in self.ancestor_chain(outcome_id):
                a = dict(anc)
                a["coherence"] = self._compute_coherence(a)
                a["sufficiencyGroups"] = self.get_sufficiency_groups(a["id"])
                ancs.append(a)
            kids = []
            for child in self.children_of(outcome_id, include_archived=include_archived):
                c = dict(child)
                c["coherence"] = self._compute_coherence(c)
                c["sufficiencyGroups"] = self.get_sufficiency_groups(c["id"])
                kids.append(c)
            return {
                "revision": self.revision(),
                "node": node,
                "ancestors": ancs,
                "children": kids,
                "sufficiencyGroups": node["sufficiencyGroups"],
            }

    def active_roots(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [
                n for n in self.list_nodes(include_archived=False)
                if n.get("parentId") is None and n.get("status") != "done"
            ]

    def get_sufficiency_groups(self, parent_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            p = self.root / "sufficiency" / f"{parent_id}.json"
            if not p.is_file():
                return []
            return json.loads(p.read_text(encoding="utf-8"))

    def list_checkpoints(self, outcome_id: str, limit: int = 20) -> List[Dict[str, Any]]:
        with self._lock:
            self._read_node(outcome_id)
            cdir = self.root / "checkpoints" / outcome_id
            if not cdir.is_dir():
                return []
            files = sorted(cdir.glob("*.json"))
            if limit > 0:
                files = files[-limit:]
            return [json.loads(f.read_text(encoding="utf-8")) for f in files]

    def read_pack(self, outcome_id: str) -> str:
        with self._lock:
            # A child's assignment or blocker can change without a write to its parent.
            return self._render_pack_markdown(outcome_id)

    # -- S&T validation & tree snapshot ----------------------------------------

    def _check_st_completeness(self, node: Dict[str, Any], groups: List[Dict[str, Any]]) -> List[str]:
        """Return unmet S&T rigor cues for a Step at any level (empty when proven)."""
        warnings: List[str] = []
        if not str(node.get("strategy") or "").strip():
            warnings.append("missing_strategy")
        if not str(node.get("tactic") or "").strip():
            warnings.append("missing_tactic")
        if node.get("parentId") is not None:
            if not str(node.get("necessity") or "").strip():
                warnings.append("missing_necessity")
            if not str(node.get("parallelAssumption") or "").strip():
                warnings.append("missing_tactic_justification")
            if not str(node.get("invalidationSignal") or "").strip():
                warnings.append("missing_invalidation_signal")
            if not str(node.get("sufficiencyGroup") or "").strip():
                warnings.append("missing_sufficiency_group")
            else:
                gid = node["sufficiencyGroup"]
                if not any(g.get("id") == gid and node["id"] in g.get("childIds", []) for g in groups):
                    warnings.append("unlinked_sufficiency_group")
        return warnings

    def _sufficiency_summary(self, node: Dict[str, Any]) -> str:
        direct = str(node.get("sufficiency") or "").strip()
        if direct:
            return direct
        own_groups = self.get_sufficiency_groups(node["id"])
        claims = [str(g.get("coverageClaim") or "").strip() for g in own_groups if str(g.get("coverageClaim") or "").strip()]
        return " ; ".join(claims)

    def _compute_coherence(self, node: Dict[str, Any]) -> Dict[str, Any]:
        """Compute glanceable cues for phone/TUI (<5s coherence scan)."""
        parent_id = node.get("parentId")
        parent_groups = self.get_sufficiency_groups(parent_id) if parent_id else []
        st_gaps = self._check_st_completeness(node, parent_groups)
        cps = self.list_checkpoints(node["id"], limit=5)
        latest = cps[-1] if cps else None
        kids = self.children(node["id"], include_archived=False)
        descendants = self.descendants_of(node["id"], include_archived=False)
        active_kids = [k for k in kids if k.get("status") in ("active", "blocked", "needs_judgment")]

        def _reason_for(step: Dict[str, Any], step_latest: Optional[Dict[str, Any]]) -> str:
            if step_latest:
                if step_latest.get("openBlocker"):
                    return str(step_latest["openBlocker"]).strip()
                if step_latest.get("nextStep"):
                    return str(step_latest["nextStep"]).strip()
            notes = step.get("notes") or []
            if notes and notes[-1].get("text"):
                return str(notes[-1]["text"]).strip()
            return ""

        decision_prompt = _reason_for(node, latest) if node.get("status") == "needs_judgment" else ""
        pending_decisions: List[Dict[str, str]] = []
        blocked_steps: List[Dict[str, str]] = []
        for d in descendants:
            d_status = d.get("status")
            if d_status == "needs_judgment":
                d_cps = self.list_checkpoints(d["id"], limit=1)
                pending_decisions.append({
                    "id": d["id"],
                    "title": d.get("title") or d["id"],
                    "question": _reason_for(d, d_cps[-1] if d_cps else None),
                })
            elif d_status == "blocked":
                d_cps = self.list_checkpoints(d["id"], limit=1)
                blocked_steps.append({
                    "id": d["id"],
                    "title": d.get("title") or d["id"],
                    "reason": _reason_for(d, d_cps[-1] if d_cps else None),
                })

        needs_judgment = node.get("status") == "needs_judgment" or bool(pending_decisions)
        blocked = node.get("status") == "blocked" or bool(blocked_steps)
        drift_flags: List[str] = []
        if node.get("disposition") == "selected" and st_gaps:
            drift_flags.append("selected_without_st_proof")
        if latest and latest.get("openBlocker"):
            drift_flags.append("open_blocker")
        if node.get("disposition") == "provisional" and len(cps) >= 3:
            drift_flags.append("provisional_multi_session")
        return {
            "directChildren": len(kids),
            "descendantCount": len(descendants),
            "activeChildren": len(active_kids),
            "needsJudgment": needs_judgment,
            "decisionPrompt": decision_prompt,
            "pendingDecisions": pending_decisions,
            "blocked": blocked,
            "blockedSteps": blocked_steps,
            "stGaps": st_gaps,
            "driftFlags": drift_flags,
            "sufficiencySummary": self._sufficiency_summary(node),
            "checkpointCount": len(cps),
            "latestCheckpoint": latest,
        }

    def snapshot(self, include_archived: bool = False) -> Dict[str, Any]:
        """Full tree snapshot with glanceable coherence cues for TUI and mobile."""
        with self._lock:
            nodes = self.list_nodes(include_archived=include_archived)
            enriched: List[Dict[str, Any]] = []
            for n in nodes:
                item = dict(n)
                item.setdefault("sufficiency", "")
                item["sufficiencyGroups"] = self.get_sufficiency_groups(n["id"])
                item["coherence"] = self._compute_coherence(n)
                enriched.append(item)
            roots = [n for n in enriched if n.get("parentId") is None]
            return {
                "revision": self.revision(),
                "activeRootCount": len(self.active_roots()),
                "roots": roots,
                "nodes": enriched,
            }

    # -- Mutations (all CAS-guarded) --------------------------------------------

    def create_outcome(
        self,
        title: str,
        *,
        strategy: str = "",
        tactic: str = "",
        parent_id: Optional[str] = None,
        disposition: str = "provisional",
        status: str = "active",
        necessity: str = "",
        parallel_assumption: str = "",
        tactic_justification: str = "",
        sufficiency: str = "",
        sufficiency_group: str = "",
        invalidation_signal: str = "",
        review_trigger: str = "",
        owner: str = "muness",
        repos: Optional[List[Dict[str, Any]]] = None,
        capability_tags: Optional[List[str]] = None,
        outcome_id: Optional[str] = None,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        with self.exclusive():
            current_rev = self._check_cas(expected_revision)
            clean_title = (title or "").strip()
            if not clean_title:
                raise ValidationError("Outcome title must be non-empty.")
            if status not in VALID_STATUSES:
                raise ValidationError(f"Invalid status '{status}'.")
            if disposition not in VALID_DISPOSITIONS:
                raise ValidationError(f"Invalid disposition '{disposition}'.")

            depth = 0
            if parent_id is not None:
                parent = self._read_node(parent_id)
                depth = int(parent.get("depth", 0)) + 1

            oid = outcome_id or slugify(clean_title)
            if not _ID_RE.match(oid):
                raise ValidationError(f"Invalid outcome id '{oid}'.")
            path = self._node_path(oid)
            if path.exists():
                raise ValidationError(f"Outcome '{oid}' already exists.")

            now = utc_now()
            node: Dict[str, Any] = {
                "id": oid,
                "title": clean_title,
                "parentId": parent_id,
                "depth": depth,
                "strategy": (strategy or clean_title).strip(),
                "tactic": (tactic or "").strip(),
                "disposition": disposition,
                "status": status,
                "necessity": (necessity or "").strip(),
                "parallelAssumption": (tactic_justification or parallel_assumption or "").strip(),
                "sufficiency": (sufficiency or "").strip(),
                "sufficiencyGroup": (sufficiency_group or "").strip(),
                "invalidationSignal": (invalidation_signal or "").strip(),
                "reviewTrigger": (review_trigger or "").strip(),
                "owner": (owner or "muness").strip(),
                "repos": _clean_repos(repos),
                "capabilityTags": sorted({str(t).strip() for t in (capability_tags or []) if str(t).strip()}),
                "refs": [],
                "ohStage": "aim",
                "notes": [],
                "createdAt": now,
                "updatedAt": now,
            }

            if disposition == "selected":
                parent_groups = self.get_sufficiency_groups(parent_id) if parent_id else []
                gaps = self._check_st_completeness(node, parent_groups)
                if gaps:
                    raise ValidationError(
                        f"Cannot create as 'selected' without S&T proof: {', '.join(gaps)}."
                    )

            _atomic_write(path, json.dumps(node, indent=2, sort_keys=True) + "\n")
            pack_path = self._write_pack(oid)
            rev = self._bump_revision(current_rev, f"outcome: create {oid}", [path, pack_path])
            return {"revision": rev, "outcome": node}

    def set_sufficiency_group(
        self,
        parent_id: str,
        group_id: str,
        child_ids: List[str],
        coverage_claim: str,
        *,
        mode: str = "all_required",
        known_gap: str = "",
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        with self.exclusive():
            current_rev = self._check_cas(expected_revision)
            self._read_node(parent_id)
            if not _ID_RE.match(group_id or ""):
                raise ValidationError(f"Invalid sufficiency group id '{group_id}'.")
            if mode not in VALID_SUFFICIENCY_MODES:
                raise ValidationError(f"Invalid sufficiency mode '{mode}'.")
            if not child_ids:
                raise ValidationError("Sufficiency group requires at least one child step id.")
            if not (coverage_claim or "").strip():
                raise ValidationError("Sufficiency group requires a non-empty coverageClaim.")

            changed_paths: List[Path] = []
            for cid in child_ids:
                child = self._read_node(cid)
                if child.get("parentId") != parent_id:
                    raise ValidationError(f"Child '{cid}' does not belong to parent '{parent_id}'.")
                if child.get("sufficiencyGroup") != group_id:
                    child["sufficiencyGroup"] = group_id
                    child["updatedAt"] = utc_now()
                    cp = self._node_path(cid)
                    _atomic_write(cp, json.dumps(child, indent=2, sort_keys=True) + "\n")
                    changed_paths.append(cp)

            groups = [g for g in self.get_sufficiency_groups(parent_id) if g.get("id") != group_id]
            entry = {
                "id": group_id,
                "parentId": parent_id,
                "childIds": list(dict.fromkeys(child_ids)),
                "mode": mode,
                "coverageClaim": coverage_claim.strip(),
                "knownGap": (known_gap or "").strip(),
                "updatedAt": utc_now(),
            }
            groups.append(entry)
            gpath = self.root / "sufficiency" / f"{parent_id}.json"
            _atomic_write(gpath, json.dumps(groups, indent=2, sort_keys=True) + "\n")
            changed_paths.append(gpath)
            pack_path = self._write_pack(parent_id)
            changed_paths.append(pack_path)
            rev = self._bump_revision(
                current_rev, f"sufficiency: update {parent_id}/{group_id}", changed_paths
            )
            return {"revision": rev, "group": entry}

    def promote_or_update(
        self,
        outcome_id: str,
        *,
        title: Optional[str] = None,
        strategy: Optional[str] = None,
        tactic: Optional[str] = None,
        disposition: Optional[str] = None,
        status: Optional[str] = None,
        necessity: Optional[str] = None,
        parallel_assumption: Optional[str] = None,
        tactic_justification: Optional[str] = None,
        sufficiency: Optional[str] = None,
        sufficiency_group: Optional[str] = None,
        invalidation_signal: Optional[str] = None,
        review_trigger: Optional[str] = None,
        oh_stage: Optional[str] = None,
        repos: Optional[List[Dict[str, Any]]] = None,
        capability_tags: Optional[List[str]] = None,
        parent_id: Optional[str] = None,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Update S&T fields or set the disposition. Nothing is refused for missing reasons:
        what a step still lacks is reported as `coherence.stGaps`. `parent_id` moves the step
        with everything below it ("" makes it a top-level step)."""
        with self.exclusive():
            current_rev = self._check_cas(expected_revision)
            node = self._read_node(outcome_id)
            old_status = node.get("status")
            if status == "active" and old_status == "done":
                # Reopening a step ends the wrap-up that closed it: its tab is not closed again.
                req = node.get("request")
                if req and req.get("kind") == "wrap-up" and not req.get("finishedAt"):
                    req["finishedAt"] = utc_now()

            if title is not None:
                if not title.strip():
                    raise ValidationError("Outcome title must be non-empty.")
                node["title"] = title.strip()
            if strategy is not None:
                node["strategy"] = strategy.strip()
            if tactic is not None:
                node["tactic"] = tactic.strip()
            if necessity is not None:
                node["necessity"] = necessity.strip()
            if tactic_justification is not None:
                node["parallelAssumption"] = tactic_justification.strip()
            elif parallel_assumption is not None:
                node["parallelAssumption"] = parallel_assumption.strip()
            if sufficiency is not None:
                node["sufficiency"] = sufficiency.strip()
            if sufficiency_group is not None:
                node["sufficiencyGroup"] = sufficiency_group.strip()
            if invalidation_signal is not None:
                node["invalidationSignal"] = invalidation_signal.strip()
            if review_trigger is not None:
                node["reviewTrigger"] = review_trigger.strip()
            if oh_stage is not None:
                node["ohStage"] = oh_stage.strip()
            if repos is not None:
                node["repos"] = _clean_repos(repos)
            if capability_tags is not None:
                node["capabilityTags"] = sorted({str(t).strip() for t in capability_tags if str(t).strip()})

            if status is not None:
                if status not in VALID_STATUSES:
                    raise ValidationError(f"Invalid status '{status}'.")
                node["status"] = status

            if disposition is not None:
                if disposition not in VALID_DISPOSITIONS:
                    raise ValidationError(f"Invalid disposition '{disposition}'.")
                node["disposition"] = disposition

            old_parent = node.get("parentId")
            moved = parent_id is not None and (parent_id or None) != old_parent
            if moved:
                depth = 0
                if parent_id:
                    depth = int(self._read_node(parent_id).get("depth", 0)) + 1
                    if parent_id == outcome_id or any(a["id"] == outcome_id for a in self.ancestors(parent_id)):
                        raise ValidationError("A step cannot be moved under itself or a step below it.")
                shift = depth - int(node.get("depth", 0))
                node.update(parentId=parent_id or None, depth=depth)
                if sufficiency_group is None:
                    node["sufficiencyGroup"] = ""  # it named a group of the old parent

            node["updatedAt"] = utc_now()
            path = self._node_path(outcome_id)
            _atomic_write(path, json.dumps(node, indent=2, sort_keys=True) + "\n")
            written = [path]
            if moved:
                written += self._finish_move(node, old_parent, shift)
            # Accepting a step accepts the proposals it sits under: work cannot be
            # chosen inside something still waiting for a yes.
            if disposition == "selected":
                for parent in self.ancestors(outcome_id):
                    if parent.get("disposition") == "candidate":
                        parent["disposition"] = "selected"
                        parent["updatedAt"] = node["updatedAt"]
                        parent_path = self._node_path(parent["id"])
                        _atomic_write(parent_path, json.dumps(parent, indent=2, sort_keys=True) + "\n")
                        written.append(parent_path)
            written.append(self._write_pack(outcome_id))
            rev = self._bump_revision(current_rev, f"outcome: update {outcome_id}", written)
            return {"revision": rev, "outcome": node}

    def _finish_move(self, node: Dict[str, Any], old_parent: Optional[str], shift: int) -> List[Path]:
        """Bring what depended on a step's old place in line; the step itself is already written."""
        written: List[Path] = []
        groups = self.get_sufficiency_groups(old_parent) if old_parent else []
        if any(node["id"] in g["childIds"] for g in groups):
            for g in groups:
                g["childIds"] = [c for c in g["childIds"] if c != node["id"]]
            path = self.root / "sufficiency" / f"{old_parent}.json"
            _atomic_write(path, json.dumps([g for g in groups if g["childIds"]], indent=2, sort_keys=True) + "\n")
            written.append(path)
        below = self.descendants_of(node["id"], include_archived=True)
        for child in below if shift else []:
            child["depth"] = int(child.get("depth", 0)) + shift
            path = self._node_path(child["id"])
            _atomic_write(path, json.dumps(child, indent=2, sort_keys=True) + "\n")
            written.append(path)
        for oid in [old_parent, node.get("parentId"), *(c["id"] for c in below)]:
            if oid:
                written.append(self._write_pack(oid))
        return written

    def edit_step(
        self,
        outcome_id: str,
        *,
        title: Optional[str] = None,
        strategy: Optional[str] = None,
        tactic: Optional[str] = None,
        necessity: Optional[str] = None,
        tactic_justification: Optional[str] = None,
        parallel_assumption: Optional[str] = None,
        sufficiency: Optional[str] = None,
        invalidation_signal: Optional[str] = None,
        review_trigger: Optional[str] = None,
        status: Optional[str] = None,
        disposition: Optional[str] = None,
        oh_stage: Optional[str] = None,
        repos: Optional[List[Dict[str, Any]]] = None,
        parent_id: Optional[str] = None,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Edit any S&T Step fields (S, T, N, Tactic Justification, Sufficiency, OH stage, repos) at any depth."""
        return self.promote_or_update(
            outcome_id,
            title=title,
            strategy=strategy,
            tactic=tactic,
            necessity=necessity,
            tactic_justification=tactic_justification,
            parallel_assumption=parallel_assumption,
            sufficiency=sufficiency,
            invalidation_signal=invalidation_signal,
            review_trigger=review_trigger,
            status=status,
            disposition=disposition,
            oh_stage=oh_stage,
            repos=repos,
            parent_id=parent_id,
            expected_revision=expected_revision,
        )

    def set_oh_stage(
        self,
        outcome_id: str,
        stage: str,
        *,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Set or advance a step's Open Horizons workflow stage (aim -> ... -> ship)."""
        with self.exclusive():
            current_rev = self._check_cas(expected_revision)
            node = self._read_node(outcome_id)
            cur_stage = (node.get("ohStage") or "aim").strip()
            target = (stage or "").strip().lower()
            if target == "next":
                if cur_stage in ("problem-space", "problem-statement", "problem-weave"):
                    target = "solution-space"
                elif cur_stage in AUTOPILOT_STAGE_ORDER:
                    idx = AUTOPILOT_STAGE_ORDER.index(cur_stage)
                    target = AUTOPILOT_STAGE_ORDER[min(idx + 1, len(AUTOPILOT_STAGE_ORDER) - 1)]
                else:
                    target = AUTOPILOT_STAGE_ORDER[0]
            if target not in OH_STAGE_ORDER:
                raise ValidationError(
                    f"Invalid OH stage '{stage}'. Choose one of: {', '.join(OH_STAGE_ORDER)} (or 'next')."
                )
            completed = list(node.get("completedStages") or [])
            if cur_stage in OH_STAGE_ORDER and target in OH_STAGE_ORDER:
                cur_idx = OH_STAGE_ORDER.index(cur_stage)
                tgt_idx = OH_STAGE_ORDER.index(target)
                if tgt_idx > cur_idx and cur_stage not in completed:
                    completed.append(cur_stage)
            node["ohStage"] = target
            node["completedStages"] = completed
            node["updatedAt"] = utc_now()
            path = self._node_path(outcome_id)
            _atomic_write(path, json.dumps(node, indent=2, sort_keys=True) + "\n")
            pack_path = self._write_pack(outcome_id)
            rev = self._bump_revision(current_rev, f"outcome: stage {outcome_id} -> {target}", [path, pack_path])
            return {"revision": rev, "outcome": node, "ohStage": target}

    # -- Requests to a step's agent, and autopilot -------------------------------

    def _write_node(self, outcome_id: str, node: Dict[str, Any], message: str, current_rev: int) -> int:
        node["updatedAt"] = utc_now()
        path = self._node_path(outcome_id)
        _atomic_write(path, json.dumps(node, indent=2, sort_keys=True) + "\n")
        pack_path = self._write_pack(outcome_id)
        return self._bump_revision(current_rev, message, [path, pack_path])

    def request_assignment(self, outcome_id: str, *, pane_id: str, session_id: str = "") -> Dict[str, Any]:
        """An explicit selection supersedes the previous acknowledgement, not the workflow."""
        if not pane_id.strip():
            raise ValidationError("Choose an agent pane to acknowledge this step.")
        with self.exclusive():
            node = self._read_node(outcome_id)
            if not can_receive_work(node):
                raise ValidationError("Choose an open, accepted step first.")
            assignment = {"id": uuid.uuid4().hex, "paneId": pane_id, "sessionId": session_id, "at": utc_now()}
            node["assignment"] = assignment
            _remove_assignment_request(node)
            _wake_for_assignment(node)
            self._write_node(outcome_id, node, f"outcome: assign agent {outcome_id}", self.revision())
            return assignment

    def take_assignment(self, outcome_id: str, *, pane_id: str, session_id: str, reports_reply: bool) -> Optional[Dict[str, Any]]:
        """A newly launched pane has no session until its first claim."""
        with self.exclusive():
            node = self._read_node(outcome_id)
            assignment = pending_assignment(node)
            if (
                not assignment or assignment.get("takenAt") or not can_receive_work(node)
                or assignment["paneId"] != pane_id or not session_id
                or (assignment["sessionId"] and assignment["sessionId"] != session_id)
            ):
                return None
            assignment["takenAt"] = utc_now()
            assignment["takenBy"] = session_id
            if not reports_reply:
                assignment["replyViaJournal"] = True
            _remove_assignment_request(node)
            # A stage requested during launch belongs to this session, not a later occupant.
            req = node.get("request")
            if req and not req.get("takenAt") and req.get("targetPane") == pane_id and not req.get("targetSession"):
                req["targetSession"] = session_id
            self._write_node(outcome_id, node, f"outcome: take assignment {outcome_id}", self.revision())
            return assignment

    def finish_assignment(self, outcome_id: str, *, assignment_id: str, session_id: str, success: Optional[bool]) -> bool:
        """Only the claiming session can finish this particular assignment, once."""
        with self.exclusive():
            node = self._read_node(outcome_id)
            assignment = pending_assignment(node)
            if not assignment or assignment["id"] != assignment_id or not session_id or assignment.get("takenBy") != session_id:
                return False
            state = "unconfirmedAt" if success is None else "answeredAt" if success else "failedAt"
            assignment[state] = utc_now()
            self._write_node(outcome_id, node, f"outcome: finish assignment {outcome_id}", self.revision())
            return True

    def cancel_assignment(self, outcome_id: str, *, pane_id: str) -> bool:
        """A departing pane leaves no unfinished acknowledgement or queued work addressed to it."""
        with self.exclusive():
            node = self._read_node(outcome_id)
            assignment = pending_assignment(node)
            changed = False
            if assignment and assignment["paneId"] == pane_id:
                del node["assignment"]
                _remove_assignment_request(node)
                changed = True
            req = node.get("request")
            if req and not req.get("takenAt") and req.get("targetPane") == pane_id:
                if req.get("source") == "autopilot":
                    node.pop("autopilot", None)
                    node.pop("autopilotWait", None)
                del node["request"]
                changed = True
            if changed:
                self._write_node(outcome_id, node, f"outcome: unassign agent {outcome_id}", self.revision())
            return changed

    def request_run(
        self,
        outcome_id: str,
        *,
        kind: str,
        text: str,
        stage: str = "",
        source: str = "",
        pane_id: str = "",
        session_id: str = "",
        not_before: Optional[float] = None,
        autopilot: Optional[bool] = None,
        errand: bool = False,
    ) -> Dict[str, Any]:
        """Write a request on a step for the agent working on it: `text` is what that agent is told.

        One request lives on a step at a time. Asking again for what is still waiting (the
        same kind, stage and target) changes nothing. Different work must wait.
        A delayed advance retains the prior receipt until pickup so Pause can undo it.
        An `errand` is no part of the workflow: once it is picked up, the request it came
        after is the step's request again, so Autopilot and a wrap-up carry on from there.
        """
        with self.exclusive():
            current_rev = self._check_cas(None)
            node = self._read_node(outcome_id)
            if not can_receive_work(node):
                raise ValidationError("Choose an open, accepted step first.")
            assignment = pending_assignment(node)
            if assignment and kind == "next":
                if not pane_id and not session_id:
                    pane_id = assignment["paneId"]
                if pane_id == assignment["paneId"] and not session_id:
                    session_id = assignment["sessionId"] or assignment.get("takenBy", "")
            waiting = node.get("request")
            if autopilot is False and waiting and waiting.get("notBefore") and not waiting.get("takenAt"):
                # Choosing a particular skill replaces an automatic countdown.
                waiting = None
            if waiting and waiting.get("kind") != "ack" and not waiting.get("takenAt"):
                if (
                    waiting["kind"] == kind and (waiting.get("stage") or "") == stage
                    and waiting.get("targetPane", "") == pane_id and waiting.get("targetSession", "") == session_id
                ):
                    return {"created": False, "request": waiting, "revision": current_rev}
                work = waiting.get("stage") or waiting["kind"]
                raise ConflictError(f"The {work} request is still waiting for its agent. Try again after it is picked up.")
            now = utc_now()
            req: Dict[str, Any] = {
                "id": uuid.uuid4().hex[:10],
                "kind": kind,
                "stage": stage,
                "text": text,
                "source": source,
                "at": now,
            }
            if kind == "next":
                req["fromStage"] = (node.get("ohStage") or "aim").strip()
            if pane_id:
                req["targetPane"] = pane_id
            if session_id:
                req["targetSession"] = session_id
            if not_before is not None:
                req["notBefore"] = not_before
                req["previous"] = waiting
            if errand:
                prior = waiting.get("previous") if waiting and waiting.get("kind") == "ack" else waiting
                if prior and prior.get("takenAt"):
                    req["after"] = prior
            # Publish the mode and the request together: an idle watcher can
            # claim the first stage immediately after this write.
            if autopilot is True:
                node["autopilot"] = True
            elif autopilot is False:
                node.pop("autopilot", None)
            node["request"] = req
            node.pop("autopilotWait", None)
            rev = self._write_node(outcome_id, node, f"outcome: request {kind} {outcome_id}", current_rev)
            return {"created": True, "request": req, "revision": rev}

    def take_request(self, outcome_id: str, taken_by: str = "", *, pane_id: str = "") -> Optional[Dict[str, Any]]:
        """Hand out a waiting request once, only to its target and after acknowledgement."""
        with self.exclusive():
            current_rev = self._check_cas(None)
            node = self._read_node(outcome_id)
            req = node.get("request")
            if (
                not req or req.get("takenAt") or not can_receive_work(node)
                or pending_assignment(node) or not request_matches(req, pane_id, taken_by)
            ):
                return None
            if req.get("notBefore", 0) > time.time():
                return None
            req.pop("previous", None)
            req.pop("notBefore", None)
            after = req.pop("after", None)
            node.pop("autopilotWait", None)
            req["takenAt"] = utc_now()
            req["takenBy"] = taken_by
            if after:
                node["request"] = after  # an errand is handed out; the workflow's own request stands again
            self._write_node(outcome_id, node, f"outcome: take request {outcome_id}", current_rev)
            return dict(req)

    def withdraw_request(self, outcome_id: str, request_id: str, prior: Dict[str, Any]) -> None:
        """Undo an unconfirmed delivery, never a later request or a claimed turn."""
        with self.exclusive():
            node = self._read_node(outcome_id)
            req = node.get("request") or {}
            if req.get("id") != request_id or req.get("takenAt"):
                return
            for key in ("request", "autopilot", "autopilotWait"):
                if key in prior:
                    node[key] = prior[key]
                else:
                    node.pop(key, None)
            self._write_node(outcome_id, node, f"outcome: withdraw unconfirmed request {outcome_id}", self.revision())

    def finish_request(self, outcome_id: str) -> None:
        """Mark a taken request as seen through (a wrap-up whose tab was closed or reopened)."""
        with self.exclusive():
            current_rev = self._check_cas(None)
            node = self._read_node(outcome_id)
            req = node.get("request")
            if not req or req.get("finishedAt"):
                return
            req["finishedAt"] = utc_now()
            self._write_node(outcome_id, node, f"outcome: finish request {outcome_id}", current_rev)

    def set_autopilot(self, outcome_id: str, on: bool) -> Dict[str, Any]:
        with self.exclusive():
            current_rev = self._check_cas(None)
            node = self._read_node(outcome_id)
            if bool(node.get("autopilot")) == bool(on):
                return {"revision": current_rev, "outcome": node}
            if on:
                node["autopilot"] = True
            else:
                node.pop("autopilot", None)
                req = node.get("request") or {}
                if req.get("source") == "autopilot" and not req.get("takenAt"):
                    del node["request"]
                    if req.get("previous"):
                        node["request"] = req["previous"]
                    _wake_for_assignment(node)
            node.pop("autopilotWait", None)
            rev = self._write_node(outcome_id, node, f"outcome: autopilot {'on' if on else 'off'} {outcome_id}", current_rev)
            return {"revision": rev, "outcome": node}

    def set_autopilot_wait(self, outcome_id: str, reason: str) -> None:
        """Say why autopilot is waiting on the user ("" when it is not). Nothing is written when unchanged."""
        with self.exclusive():
            current_rev = self._check_cas(None)
            node = self._read_node(outcome_id)
            if (node.get("autopilotWait") or "") == reason:
                return
            if reason:
                node["autopilotWait"] = reason
            else:
                node.pop("autopilotWait", None)
            self._write_node(outcome_id, node, f"outcome: autopilot waiting {outcome_id}", current_rev)

    def record_adversarial_check(
        self,
        outcome_id: str,
        kind: str,
        *,
        verdict: str = "launched",
        summary: str = "",
        stage: str = "",
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Record an adversarial dissent, alignment review, or salvage check at any OH stage."""
        with self.exclusive():
            current_rev = self._check_cas(expected_revision)
            clean_kind = (kind or "").strip().lower()
            if clean_kind not in OH_ADVERSARIAL_KINDS:
                raise ValidationError(
                    f"Invalid adversarial check '{kind}'. Choose one of: {', '.join(OH_ADVERSARIAL_KINDS)}."
                )
            node = self._read_node(outcome_id)
            now = utc_now()
            entry = {
                "id": uuid.uuid4().hex[:8],
                "kind": clean_kind,
                "stage": (stage or node.get("ohStage") or "aim").strip(),
                "verdict": (verdict or "launched").strip(),
                "summary": (summary or "").strip(),
                "at": now,
            }
            checks = list(node.get("adversarialChecks") or [])
            checks.append(entry)
            node["adversarialChecks"] = checks[-20:]
            node["updatedAt"] = now
            path = self._node_path(outcome_id)
            _atomic_write(path, json.dumps(node, indent=2, sort_keys=True) + "\n")
            pack_path = self._write_pack(outcome_id)
            rev = self._bump_revision(current_rev, f"outcome: {clean_kind} {outcome_id}", [path, pack_path])
            return {"revision": rev, "outcome": node, "check": entry}

    def capture_or_steer(
        self,
        outcome_id: str,
        stance: str,
        text: str,
        *,
        source: str = "mobile",
        expected_revision: Optional[int] = None,
        answer: bool = False,
    ) -> Dict[str, Any]:
        """Record an intent. Only an explicit answer resolves a checkpoint question."""
        with self.exclusive():
            current_rev = self._check_cas(expected_revision)
            if stance not in VALID_STANCES:
                raise ValidationError(f"Invalid stance '{stance}'. Expected one of: {', '.join(VALID_STANCES)}.")
            if answer and stance != "steer":
                raise ValidationError("Only a steer can answer a question.")
            body = (text or "").strip()
            if stance != "pause" and not body:
                raise ValidationError(f"Stance '{stance}' requires non-empty intent text.")
            node = self._read_node(outcome_id)
            now = utc_now()

            if stance == "split":
                child_res = self.create_outcome(
                    title=body[:120],
                    strategy=body,
                    parent_id=outcome_id,
                    disposition="provisional",
                    status="active",
                    repos=node.get("repos"),
                    capability_tags=node.get("capabilityTags"),
                    expected_revision=current_rev,
                )
                return {
                    "revision": child_res["revision"],
                    "stance": stance,
                    "outcome": node,
                    "createdChild": child_res["outcome"],
                }

            note_entry = {
                "id": uuid.uuid4().hex[:10],
                "stance": stance,
                "text": body or "Paused by user",
                "source": source,
                "at": now,
            }
            node.setdefault("notes", []).append(note_entry)
            if stance == "pause":
                node["status"] = "paused"
            elif answer:
                # Answering a checkpoint is not permission to lift an independent pause.
                if node.get("status") in ("blocked", "needs_judgment"):
                    node["status"] = "active"
            elif stance in ("steer", "interrupt") and node.get("status") in ("paused", "needs_judgment"):
                node["status"] = "active"
            node["updatedAt"] = now

            path = self._node_path(outcome_id)
            changed = [path]
            if answer:
                latest = self.list_checkpoints(outcome_id, limit=1)
                if latest and latest[0].get("openBlocker"):
                    # Keep the question in history and carry forward the session's next step.
                    cp = latest[0]
                    cp.update(openBlocker="", lastDecision=body, surface=source, recordedAt=now,
                              ohStage=node.get("ohStage") or "aim")
                    changed.append(self._append_checkpoint(cp))
            _atomic_write(path, json.dumps(node, indent=2, sort_keys=True) + "\n")
            changed.append(self._write_pack(outcome_id))
            rev = self._bump_revision(current_rev, f"outcome: {stance} {outcome_id}", changed)
            return {"revision": rev, "stance": stance, "outcome": node, "entry": note_entry}

    def archive_outcome(
        self,
        outcome_id: str,
        *,
        status: str = "archived",
        dirty_checker: Optional[Callable[[str], List[str]]] = None,
        active_jobs: Optional[List[str]] = None,
        force: bool = False,
        expected_revision: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Safely archive/complete an outcome; blocks teardown if dirty worktrees or live jobs exist."""
        with self.exclusive():
            current_rev = self._check_cas(expected_revision)
            if status not in ("archived", "done"):
                raise ValidationError("Archive status must be 'archived' or 'done'.")
            node = self._read_node(outcome_id)
            blockers: List[str] = []
            if dirty_checker:
                for path in dirty_checker(outcome_id):
                    blockers.append(f"dirty worktree: {path}")
            for job in active_jobs or []:
                blockers.append(f"active job: {job}")
            if blockers and not force:
                raise DirtyWorktreeError(
                    f"Refusing to {status} '{outcome_id}' with in-flight work: {'; '.join(blockers)}. "
                    "Commit/stash/stop jobs first, or pass force=True to park-dirty."
                )

            node["status"] = status
            if blockers and force:
                node["parkedDirty"] = blockers
            node["updatedAt"] = utc_now()
            path = self._node_path(outcome_id)
            _atomic_write(path, json.dumps(node, indent=2, sort_keys=True) + "\n")
            pack_path = self._write_pack(outcome_id)
            rev = self._bump_revision(current_rev, f"outcome: {status} {outcome_id}", [path, pack_path])
            return {"revision": rev, "outcome": node}

    @staticmethod
    def _session_slug(session_id: str) -> str:
        return re.sub(r"[^a-zA-Z0-9_-]+", "-", session_id or "anon")[:32]

    def _append_checkpoint(self, cp: Dict[str, Any]) -> Path:
        safe_sid = self._session_slug(cp["sessionId"])
        stamp = int(time.time() * 1000)
        # A reply must sort after the question even with a skewed peer clock.
        if cp.get("id"):
            stamp = max(stamp, int(cp["id"].split("-", 1)[0]) + 1)
        cp["id"] = f"{stamp}-{safe_sid}-{uuid.uuid4().hex[:4]}"
        path = self.root / "checkpoints" / cp["outcomeId"] / f"{cp['id']}.json"
        _atomic_write(path, json.dumps(cp, indent=2, sort_keys=True) + "\n")
        return path

    def record_checkpoint(
        self,
        outcome_id: str,
        *,
        session_id: str,
        host_id: str,
        oh_stage: str = "",
        cwd: str = "",
        repo: str = "",
        branch: str = "",
        head: str = "",
        dirty: bool = False,
        last_decision: str = "",
        open_blocker: str = "",
        next_step: str = "",
        surface: str = "pc-tui",
        expected_revision: Optional[int] = None,
        keep_blocker: bool = False,
    ) -> Dict[str, Any]:
        """Append-only deterministic boundary checkpoint (<50ms, no LLM call).

        `keep_blocker`: when no blocker is given, the question the latest checkpoint left
        open stays open. The omp plugin's own end-of-turn checkpoint says nothing about
        blockers; without this it would close every one the agent had just raised.
        """
        with self.exclusive():
            current_rev = self._check_cas(expected_revision)
            node = self._read_node(outcome_id)
            now = utc_now()
            # Session notes may contain a Review heading. Checks aren't workflow stages.
            if oh_stage in OH_ADVERSARIAL_KINDS:
                oh_stage = ""
            if keep_blocker and not (open_blocker or "").strip():
                before = self.list_checkpoints(outcome_id, limit=1)
                open_blocker = (before[-1].get("openBlocker") or "") if before else ""
            cp = {
                "outcomeId": outcome_id,
                "sessionId": session_id,
                "hostId": host_id,
                "surface": surface,
                "ohStage": oh_stage or node.get("ohStage") or "aim",
                "cwd": cwd,
                "repo": _scrub_secret_url(repo),
                "branch": branch,
                "head": head,
                "dirty": bool(dirty),
                "lastDecision": (last_decision or "").strip(),
                "openBlocker": (open_blocker or "").strip(),
                "nextStep": (next_step or "").strip(),
                "recordedAt": now,
            }
            changed = [self._append_checkpoint(cp)]
            if oh_stage and oh_stage != node.get("ohStage"):
                node["ohStage"] = oh_stage
                node["updatedAt"] = now
                npath = self._node_path(outcome_id)
                _atomic_write(npath, json.dumps(node, indent=2, sort_keys=True) + "\n")
                changed.append(npath)

            pack_path = self._write_pack(outcome_id)
            changed.append(pack_path)
            rev = self._bump_revision(current_rev, f"checkpoint: {outcome_id} ({self._session_slug(session_id)})", changed)
            return {"revision": rev, "checkpoint": cp}

    # -- Context Pack rendering (wm3 PROMPT-pack.md compatible header) ----------

    def _render_pack_markdown(self, outcome_id: str) -> str:
        from . import refs  # imports this module

        node = self._read_node(outcome_id)
        chain = self.ancestor_chain(outcome_id)
        kids = self.children_of(outcome_id, include_archived=False)
        siblings = self.children_of(node.get("parentId"), include_archived=False) if node.get("parentId") else []
        parent_groups = self.get_sufficiency_groups(node["parentId"]) if node.get("parentId") else []
        own_groups = self.get_sufficiency_groups(outcome_id)
        own_suf = self._sufficiency_summary(node)
        cps = self.list_checkpoints(outcome_id, limit=8)
        latest = cps[-1] if cps else None

        primary_repo = next((r for r in node.get("repos", []) if r.get("role") == "primary"), None)
        reach_repos = [r for r in node.get("repos", []) if r is not primary_repo]
        folder = (primary_repo or {}).get("localPath") or (latest or {}).get("cwd") or "none"
        repo_url = (primary_repo or {}).get("origin") or (latest or {}).get("repo") or "none"
        reach_str = ", ".join(r.get("localPath") or r.get("name", "") for r in reach_repos if r)

        lines = [
            f"# Context pack: {node['title']}",
            f"outcome: {node['id']}",
            f"depth: {node.get('depth', len(chain))}",
            "purpose: outcome",
            f"built: {utc_now()}",
            f"oh-stage: {node.get('ohStage') or 'aim'}",
            f"disposition: {node.get('disposition')}",
            f"status: {node.get('status')}",
            f"oh_stage: {node.get('ohStage') or 'aim'}",
            f"folder: {folder}",
            f"repo: {_scrub_secret_url(repo_url)}",
            f"reach: {reach_str}",
            f"capabilities: {', '.join(node.get('capabilityTags', []))}",
            *(f"{kind}s: {', '.join(refs.of_kind(node, kind))}" for kind in ("concept", "chat", "issue")),
            *([f"`outcomes refs {outcome_id}` says what each of these is now: an issue's title and whether it is "
               "open, a chat's state and machine, a concept's name."] if node.get("refs") else []),
            "",
            "## Strategy & Tactics Lineage (Ancestor Spine)",
        ]
        for idx, anc in enumerate(chain):
            indent = "  " * idx
            anc_title = anc.get("title") or anc["id"]
            anc_strat = anc.get("strategy") or anc_title
            label = anc_title if anc_strat == anc_title else f"{anc_title} — {anc_strat}"
            lines.append(f"{indent}- L{idx} [{anc['id']}] **Strategy:** {label} ({anc.get('status')})")
            is_immediate_parent = (idx == len(chain) - 1)
            if is_immediate_parent:
                if anc.get("tactic"):
                    lines.append(f"{indent}  - **Parent Tactic:** {anc['tactic']}")
                anc_suf = self._sufficiency_summary(anc)
                if anc_suf:
                    lines.append(f"{indent}  - **Parent Sufficiency:** {anc_suf}")
        indent = "  " * len(chain)
        lines.append(f"{indent}- **L{len(chain)} [{node['id']}] (CURRENT STEP) Strategy:** {node.get('strategy', node['title'])}")
        if node.get("tactic"):
            lines.append(f"{indent}  - **Tactic:** {node['tactic']}")
        if node.get("necessity"):
            lines.append(f"{indent}  - **Necessity:** {node['necessity']}")
        if node.get("parallelAssumption"):
            lines.append(f"{indent}  - **Tactic justification:** {node['parallelAssumption']}")
        if own_suf:
            lines.append(f"{indent}  - **Sufficiency (children):** {own_suf}")
        if node.get("invalidationSignal"):
            lines.append(f"{indent}  - **Invalidation signal:** {node['invalidationSignal']}")

        if node.get("stateOfPlay"):
            lines += ["", "## State of play", *state_of_play_lines(node["stateOfPlay"])]
        if missing := _unrecorded_code(node):
            lines.append(f"- {missing} Before resuming a handoff, confirm which revisions to use. "
                         "The remote default may not include the source machine’s work.")

        if kids:
            lines.append("")
            lines.append(f"## Nested S&T Steps (Direct Children: {len(kids)})")
            lines.append("Read `outcomes pack CHILD_ID` for each assignment, including its own children and code.")
            for k in kids:
                state = k.get("stateOfPlay") or {}
                progress = ", ".join(filter(None, (k.get("status"), k.get("disposition"), k.get("ohStage"))))
                lines.append(f"- L{len(chain) + 1} [{k['id']}] ({progress}) **{k['title']}**")
                if k.get("tactic"):
                    lines[-1] += f" — T: {k['tactic']}"
                if k.get("status") != "done":
                    if state.get("next"):
                        lines.append(f"  - **Next:** {state['next']}")
                    if state.get("blocker"):
                        lines.append(f"  - **Waits on:** {state['blocker']}")
                    if missing := _unrecorded_code(k):
                        lines.append(f"  - {missing}")

        if own_groups:
            lines.append("")
            lines.append("## Child Sufficiency Groups")
            for g in own_groups:
                lines.append(
                    f"- **{g['id']}** ({g['mode']}): steps `{', '.join(g['childIds'])}` — {g['coverageClaim']}"
                )

        cur_stage = node.get("ohStage") or "aim"
        recorded_stages = [st for st in OH_STAGE_ORDER if st in set(node.get("completedStages") or []) and st != cur_stage]
        lines.append("")
        lines.append("## Open Horizons Position")
        position = f"Current stage: [*{cur_stage}*]"
        if recorded_stages:
            position += " · Recorded earlier: " + ", ".join(f"✓ {st}" for st in recorded_stages)
        lines.append(position)
        lines.append(
            "Stages mark where this outcome stands, not a required sequence. Use whichever Open Horizons skill "
            "changes the next decision, and reopen an earlier stage if evidence breaks the framing."
        )
        adv_checks = node.get("adversarialChecks") or []
        if adv_checks:
            lines.append("")
            lines.append("## Checks & Simulations (Simulate / Dissent / Review / Salvage)")
            for chk in adv_checks[-5:]:
                summ = f" — {chk['summary']}" if chk.get("summary") else ""
                lines.append(f"- **{chk.get('kind')}** @ `{chk.get('stage')}` ({chk.get('verdict')}): {chk.get('at', '')}{summ}")

        if parent_groups:
            lines.append("")
            lines.append("## Sibling Sufficiency Groups (Under Parent)")
            for g in parent_groups:
                lines.append(
                    f"- **{g['id']}** ({g['mode']}): steps `{', '.join(g['childIds'])}` — {g['coverageClaim']}"
                )
        elif siblings:
            sib_names = ", ".join(f"{s['id']} ({s['status']})" for s in siblings if s["id"] != node["id"])
            if sib_names:
                lines.append(f"- Siblings (unproven sufficiency): {sib_names}")

        notes = node.get("notes", [])[-6:]
        if notes:
            lines.append("")
            lines.append("## Recent Stance Notes & Steers")
            for entry in notes:
                lines.append(f"- `{entry['at']}` [{entry['stance']}/{entry['source']}]: {entry['text']}")

        lines.append("")
        lines.append("## Deterministic Boundary Checkpoints (newest last)")
        if not cps:
            lines.append("- None recorded yet.")
        else:
            for cp in cps:
                dirty_tag = " DIRTY" if cp.get("dirty") else ""
                parts = [f"`{cp['recordedAt']}` host=`{cp['hostId']}` session=`{cp['sessionId']}` stage=`{cp['ohStage']}`"]
                if cp.get("branch"):
                    parts.append(f"branch=`{cp['branch']}`{dirty_tag}")
                if cp.get("lastDecision"):
                    parts.append(f"decision: {cp['lastDecision']}")
                if cp.get("openBlocker"):
                    parts.append(f"BLOCKER: {cp['openBlocker']}")
                if cp.get("nextStep"):
                    parts.append(f"next: {cp['nextStep']}")
                lines.append("- " + " · ".join(parts))

        return "\n".join(lines) + "\n"

    def _write_pack(self, outcome_id: str) -> Path:
        md = self._render_pack_markdown(outcome_id)
        pack_path = self.root / "packs" / outcome_id / "general.md"
        _atomic_write(pack_path, md)
        return pack_path
