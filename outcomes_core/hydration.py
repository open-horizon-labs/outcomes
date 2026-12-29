"""Worktree registry and lightweight declarative hydration (git worktree + mise/venv/skills, optional ovnfs)."""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import wraps
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .copies import is_checkout_of
from .store import plain_name

try:
    import fcntl
except ImportError:  # pragma: no cover - host lacks POSIX advisory locks
    fcntl = None

_SESSION_FILE_ID_RE = re.compile(r"_([0-9a-fA-F-]{8,})\.jsonl$")
# Icon-font glyphs omp puts in front of a title; a menu drawn in another font shows them as boxes.
_PRIVATE_USE_RE = re.compile("[\ue000-\uf8ff\U000f0000-\U0010fffd]")


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class HydrationError(Exception):
    """Raised when a workspace cannot be resolved or hydrated safely."""


@dataclass
class HydrationResult:
    outcome_id: str
    host_id: str
    primary_path: Path
    reach_paths: Dict[str, Path] = field(default_factory=dict)
    backend: str = "git-worktree"
    preflight_warnings: List[str] = field(default_factory=list)
    skills_linked: List[str] = field(default_factory=list)


def default_host_id() -> str:
    return os.environ.get("OUTCOMES_HOST_ID") or socket.gethostname()


def default_workspace_dir(repos_root: Optional[str | Path] = None) -> Path:
    """Resolve a sensible fallback working directory when an outcome declares no repos."""
    candidates: List[Path] = []
    env_root = os.environ.get("OUTCOMES_REPOS_ROOT", "").strip()
    if env_root:
        candidates.append(Path(env_root).expanduser())
    if repos_root is not None:
        candidates.append(Path(repos_root).expanduser())
    candidates.append(Path("~/src/open-horizon-labs").expanduser())
    candidates.append(Path.home())
    for c in candidates:
        if c.is_dir():
            return c.resolve()
    return Path.cwd().resolve()


def _is_executable(path: Path) -> bool:
    try:
        return path.is_file() and os.access(str(path), os.X_OK)
    except OSError:
        return False


def resolve_omp_bin(env: Optional[Dict[str, str]] = None, *, strict: bool = False) -> str:
    """Locate the absolute `omp` binary even under a restricted daemon PATH."""
    e = env if env is not None else os.environ
    path_var = e.get("PATH")
    override = (e.get("OMP_BIN") or "").strip()
    if override:
        p = Path(override).expanduser()
        if _is_executable(p):
            return os.path.abspath(str(p))
        found = shutil.which(override, path=path_var)
        if found:
            return os.path.abspath(found)

    which_hit = shutil.which("omp", path=path_var)
    if which_hit:
        return os.path.abspath(which_hit)

    home = Path(e.get("HOME") or str(Path.home())).expanduser()
    for candidate in (
        home / ".local" / "share" / "tern" / "omp" / "bin" / "omp",
        home / ".local" / "bin" / "omp",
        home / ".bun" / "bin" / "omp",
    ):
        if _is_executable(candidate):
            return os.path.abspath(str(candidate))

    if strict:
        raise HydrationError(
            "Could not find `omp` binary. Checked OMP_BIN, PATH, "
            "~/.local/share/tern/omp/bin/omp, ~/.local/bin/omp, and ~/.bun/bin/omp."
        )
    return "omp"


def resolve_tern_bin(env: Optional[Dict[str, str]] = None) -> Optional[str]:
    """Locate the absolute `tern` binary even under a restricted daemon PATH."""
    e = env if env is not None else os.environ
    path_var = e.get("PATH")
    override = (e.get("TERN_BIN") or "").strip()
    if override:
        p = Path(override).expanduser()
        if _is_executable(p):
            return os.path.abspath(str(p))
        found = shutil.which(override, path=path_var)
        if found:
            return os.path.abspath(found)

    which_hit = shutil.which("tern", path=path_var)
    if which_hit:
        return os.path.abspath(which_hit)

    home = Path(e.get("HOME") or str(Path.home())).expanduser()
    for candidate in (
        home / ".local" / "bin" / "tern",
        Path("/usr/local/bin/tern"),
    ):
        if _is_executable(candidate):
            return os.path.abspath(str(candidate))
    return None


def is_omp_plugin_linked(
    plugin_name: str = "@open-horizon-labs/outcomes-omp",
    env: Optional[Dict[str, str]] = None,
) -> bool:
    """Return True if the outcomes omp plugin is already enabled in ~/.omp/plugins."""
    e = env if env is not None else os.environ
    home = Path(e.get("HOME") or str(Path.home())).expanduser()
    lock_path = home / ".omp" / "plugins" / "omp-plugins.lock.json"
    if not lock_path.is_file():
        return False
    try:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
        entry = (data.get("plugins") or {}).get(plugin_name)
        return isinstance(entry, dict) and bool(entry.get("enabled", False))
    except (OSError, ValueError):
        return False


def _registry_write(change):
    """Different projects and processes update one file; atomic rename alone loses writes."""
    @wraps(change)
    def locked(self, *args, **kwargs):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if fcntl is None:
            return change(self, *args, **kwargs)
        with self.path.with_name(self.path.name + ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return change(self, *args, **kwargs)
    return locked


class SessionRegistry:
    """Host-local registry mapping outcome IDs to live Tern panes, omp session IDs, and Tether chats."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser().resolve()

    def _load(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"sessions": {}}
        except (OSError, ValueError) as exc:
            raise HydrationError("Could not read the session registry.") from exc
        if not (isinstance(data, dict) and isinstance(data.get("sessions"), dict)
                and all(isinstance(entries, list) and all(isinstance(e, dict) for e in entries)
                        for entries in data["sessions"].values())):
            raise HydrationError("Invalid session registry.")
        return data

    def _save(self, data: Dict[str, Any]) -> None:
        tmp = self.path.with_suffix(f".tmp.{os.getpid()}")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    @_registry_write
    def record(
        self,
        outcome_id: str,
        *,
        pane_id: Optional[str] = None,
        session_id: Optional[str] = None,
        cwd: str = "",
        host_id: Optional[str] = None,
        tether_chat_id: Optional[str] = None,
        peer: Optional[str] = None,
        exclusive: bool = False,
        store: Optional[Path] = None,
        window_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Record a pane, session or chat on a step.

        `exclusive` makes the pane and the session serve this step only: their ids
        leave every other step's entries first (a session serves one step at a time).
        """
        data = self._load()
        sessions: Dict[str, Any] = data.setdefault("sessions", {})
        now = _utc_now()
        host = host_id or default_host_id()
        pane_str = str(pane_id).strip() if pane_id is not None and str(pane_id).strip() else None
        sid_str = str(session_id).strip() if session_id is not None and str(session_id).strip() else None
        chat_str = str(tether_chat_id).strip() if tether_chat_id is not None and str(tether_chat_id).strip() else None

        root = str(store.resolve()) if store is not None else None
        if exclusive and (pane_str or sid_str):
            for other_id in list(sessions):
                kept: List[Dict[str, Any]] = []
                for e in sessions[other_id] or []:
                    if other_id == outcome_id and e.get("store") == root:
                        kept.append(e)
                        continue
                    if pane_str and e.get("paneId") == pane_str:
                        e = {**e, "paneId": None}
                    if sid_str and e.get("sessionId") == sid_str:
                        e = {**e, "sessionId": None}
                    if chat_str and e.get("tetherChatId") == chat_str:
                        e = {**e, "tetherChatId": None}
                    if e.get("paneId") or e.get("sessionId") or e.get("tetherChatId"):
                        kept.append(e)
                if kept:
                    sessions[other_id] = kept
                else:
                    del sessions[other_id]

        entries = sessions.get(outcome_id) or []
        match_idx: Optional[int] = None
        for idx, e in enumerate(entries):
            if e.get("store") != root:
                continue
            if pane_str and e.get("paneId") == pane_str:
                match_idx = idx
                break
            if sid_str and e.get("sessionId") == sid_str:
                match_idx = idx
                break
            if chat_str and e.get("tetherChatId") == chat_str:
                match_idx = idx
                break

        if match_idx is not None:
            entry = dict(entries.pop(match_idx))
            if pane_str:
                entry["paneId"] = pane_str
            if sid_str:
                entry["sessionId"] = sid_str
            if cwd:
                entry["cwd"] = cwd
            if chat_str:
                entry["tetherChatId"] = chat_str
            if peer:
                entry["peer"] = peer
            entry["hostId"] = host
            entry["updatedAt"] = now
        else:
            entry = {
                "paneId": pane_str,
                "sessionId": sid_str,
                "cwd": cwd,
                "hostId": host,
                "tetherChatId": chat_str,
                "peer": peer,
                "startedAt": now,
                "updatedAt": now,
            }

        if root is not None:
            entry["store"] = root
        if pane_str and root is not None:
            entry["windowKey"] = window_key if window_key is not None else os.environ.get("TERN_WINDOW_KEY", "")
        entries.insert(0, entry)
        # Limit saved history, never live assignments or an unrelated tree's entries.
        history = 0
        kept = []
        for e in entries:
            if e.get("store") == root and not e.get("paneId"):
                history += 1
                if history > 10:
                    continue
            kept.append(e)
        sessions[outcome_id] = kept
        self._save(data)
        return entry

    def pane_owners(
        self, sessions: Optional[Dict[str, List[Dict[str, Any]]]] = None,
        *, store: Optional[Path] = None, panes: Optional[Dict[str, Dict[str, Any]]] = None,
    ) -> Dict[str, str]:
        """Pane id -> the step it is recorded on (`sessions`: an `all()` already read).

        Registries written before panes were exclusive can name a pane twice; the
        entry updated last wins. A tab claimed elsewhere or no longer running
        that conversation is reserved ("") but is not this tree's worker.
        """
        owners: Dict[str, str] = {}
        stamps: Dict[str, str] = {}
        for oid, entries in (self.all() if sessions is None else sessions).items():
            for e in entries:
                pid = e.get("paneId")
                if not pid:
                    continue
                stamp = str(e.get("updatedAt") or "")
                if str(pid) not in owners or stamp > stamps[str(pid)]:
                    ours = store is None or e.get("store") == str(store)
                    if panes is not None:
                        pane = panes.get(str(pid))
                        ours = ours and bool(pane and pane["live"] and pane.get("sessionId")
                                             and pane["sessionId"] == e.get("sessionId"))
                    owners[str(pid)] = oid if ours else ""
                    stamps[str(pid)] = stamp
        return owners

    def conversation_step(self, pane_id: str, session_id: str = "") -> Tuple[Optional[str], str]:
        """The step a conversation serves and the tree it is in ("" when not recorded).

        A tab is only where a conversation happens to be: what an earlier conversation in
        it served says nothing about this one. Without `session_id` the tab decides.
        """
        found = [(str(e.get("updatedAt") or ""), oid, e) for oid, entries in self.all().items() for e in entries]
        found.sort(key=lambda f: f[0], reverse=True)
        here = next((f for f in found if pane_id and str(f[2].get("paneId") or "") == pane_id), None)
        if session_id and (here is None or here[2].get("sessionId") not in (None, "", session_id)):
            here = next((f for f in found if f[2].get("sessionId") == session_id), None)
        return (here[1], str(here[2].get("store") or "")) if here else (None, "")

    @_registry_write
    def release_pane(self, pane_id: str, session_id: str) -> None:
        """Another conversation runs in this tab now: earlier ones keep their step, not the tab."""
        data = self._load()
        changed = False
        for entries in (data.get("sessions") or {}).values():
            for e in entries:
                if str(e.get("paneId") or "") == pane_id and e.get("sessionId") not in (None, "", session_id):
                    e["paneId"] = None
                    changed = True
        if changed:
            self._save(data)

    def for_outcome(self, outcome_id: str, *, store: Optional[Path] = None) -> List[Dict[str, Any]]:
        entries = self._load().get("sessions", {}).get(outcome_id) or []
        return [e for e in entries if store is None or e.get("store") == str(store)]

    def all(self) -> Dict[str, List[Dict[str, Any]]]:
        return self._load()["sessions"]


def _parse_tern_inspect_payload(data: Dict[str, Any], panes: Dict[str, Dict[str, Any]], window_key: Optional[str]) -> None:
    for p in data.get("panes") or []:
        if not isinstance(p, dict) or p.get("pane") is None:
            continue
        pid = str(p["pane"])
        omp_file = str(p.get("omp_session_file") or "")
        m = _SESSION_FILE_ID_RE.search(omp_file) if omp_file else None
        panes[pid] = {
            "paneId": pid,
            "windowKey": window_key,
            "program": str(p.get("program") or ""),
            "title": str(p.get("title") or ""),
            "cwd": str(p.get("cwd") or ""),
            "exited": p.get("exited"),
            "live": p.get("exited") is None,
            "working": p.get("working") if isinstance(p.get("working"), bool) else None,
            "quietMs": p.get("quiet_ms"),
            "ompSessionFile": omp_file or None,
            "sessionId": m.group(1) if m else None,
        }
    for sess in data.get("sessions") or []:
        for tab in sess.get("tabs") or []:
            for blk in tab.get("blocks") or []:
                if not isinstance(blk, dict) or blk.get("id") is None:
                    continue
                pid = str(blk["id"])
                if pid not in panes:
                    panes[pid] = {
                        "paneId": pid,
                        "windowKey": window_key,
                        "program": str(blk.get("program") or ""),
                        "title": str(blk.get("title") or ""),
                        "cwd": str(blk.get("cwd") or ""),
                        "exited": blk.get("exited"),
                        "live": bool(blk.get("live", blk.get("exited") is None)),
                        "working": None,
                        "quietMs": None,
                        "ompSessionFile": None,
                        "sessionId": None,
                    }
                panes[pid].update(
                    ternSession=sess.get("id"),
                    tabNumber=tab.get("number"),
                    tabName=str(tab.get("name") or ""),
                    onScreen=bool(sess.get("shown")) and bool(tab.get("shown")),
                    focused=bool(blk.get("focused")),
                )


OUTCOMES_PANE_PROGRAM = "outcomes.tree"
_OUTCOMES_PANE_TITLE = "Outcomes · "  # then the title of the step the pane is open on


def step_showing(
    live_panes: Dict[str, Dict[str, Any]],
    nodes: Sequence[Dict[str, Any]],
    pane_id: str = "",
) -> Dict[str, Any]:
    """The step the user has open in their Outcomes pane: what they mean by "this one".

    Takes the Outcomes pane nearest to `pane_id` (the asking agent's own pane): in
    the same tab, else the same window, else on screen anywhere, else any. The pane
    says which step it is open on in its title, so the step is found by title; steps
    that are not archived win when several share it.

    Returns `where` (`beside`, `window`, `elsewhere`, or `none` when no Outcomes
    pane is open), the pane's id, and `steps`: one when it is clear, none when the
    pane is not open on a step, several when the title is not unique.
    """
    mine = live_panes.get(str(pane_id)) if pane_id else None

    def nearness(p: Dict[str, Any]) -> int:
        if mine and (p.get("windowKey") or "") == (mine.get("windowKey") or ""):
            return 0 if p.get("tabNumber") == mine.get("tabNumber") else 1
        return 2

    found = [p for p in live_panes.values() if p.get("live") and p.get("program") == OUTCOMES_PANE_PROGRAM]
    if not found:
        return {"where": "none", "paneId": None, "steps": []}

    def steps_of(p: Dict[str, Any]) -> List[Dict[str, Any]]:
        title = p.get("title") or ""
        wanted = title[len(_OUTCOMES_PANE_TITLE):].strip() if title.startswith(_OUTCOMES_PANE_TITLE) else ""
        return [n for n in nodes if wanted and (n.get("title") or "").strip() == wanted]

    # Panes can show different trees: of equally near ones, take one open on a step of this tree.
    found.sort(key=lambda p: (nearness(p), not steps_of(p), not p.get("onScreen"), not p.get("focused")))
    pane = found[0]
    steps = steps_of(pane)
    live = [n for n in steps if n.get("status") != "archived"]
    return {
        "where": ("beside", "window", "elsewhere")[nearness(pane)],
        "paneId": pane["paneId"],
        "steps": live or steps,
    }


def window_agent_tabs(
    live_panes: Dict[str, Dict[str, Any]],
    window_key: str,
    pane_owners: Optional[Dict[str, str]] = None,
) -> List[Dict[str, Any]]:
    """The omp agents open in one Tern window, each with the step it serves (`outcomeId`, or None).

    Named as their tab is: the tab's own name when it has one, else the agent's title.
    Tern reports no focus history, so the order is the nearest it gives: the tab on
    screen first, then the block each other tab would focus, then the most recently active.
    """
    owners = pane_owners or {}
    found = [
        p
        for p in live_panes.values()
        if p.get("live") and p.get("sessionId") and (p.get("windowKey") or "") == window_key
    ]
    found.sort(
        key=lambda p: (
            not p.get("onScreen"),
            not p.get("focused"),
            p["quietMs"] if isinstance(p.get("quietMs"), (int, float)) else float("inf"),
        )
    )
    return [
        {
            "paneId": p["paneId"],
            "title": p.get("tabName") or _PRIVATE_USE_RE.sub("", p.get("title") or "").strip(),
            "tab": p.get("tabNumber"),
            "working": p.get("working"),
            "onScreen": bool(p.get("onScreen")),
            "sessionId": p["sessionId"],
            "cwd": p.get("cwd") or "",
            "outcomeId": owners.get(p["paneId"]),
        }
        for p in found
    ]


def repo_name_for_dir(cwd: str) -> str:
    """The last path component of the repo a directory is in (a worktree counts as its main repo).

    A directory outside any repo is named by its own last component; "" for no directory."""
    if not cwd:
        return ""
    try:
        res = subprocess.run(
            ["git", "-C", cwd, "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True,
            text=True,
            timeout=3,
        )
    except (OSError, subprocess.SubprocessError):
        res = None
    if res is not None and res.returncode == 0 and res.stdout.strip():
        common = Path(res.stdout.strip())
        root = common.parent if common.name == ".git" else common
        return root.name.removesuffix(".git") or root.name
    return Path(cwd).name


def group_tabs_by_repo(tabs: List[Dict[str, Any]], repo_of: Any = repo_name_for_dir) -> List[Dict[str, Any]]:
    """Agent tabs (each with `cwd` and `outcomeTitle`) grouped by repo, then by the step they serve."""
    repos: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
    for t in tabs:
        repo = repo_of(t.get("cwd") or "")
        repos.setdefault(repo, {}).setdefault(t["outcomeTitle"], []).append(t)
    return [
        {"repo": repo, "steps": [{"title": title, "tabs": ts} for title, ts in steps.items()]}
        for repo, steps in sorted(repos.items(), key=lambda kv: kv[0].lower())
    ]


def inspect_tern_window(tbin: str, win_key: Optional[str], timeout: float) -> Optional[Dict[str, Any]]:
    """Keep a failed inspection distinct from a successful empty window."""
    cmd = [tbin, "inspect", "--json"]
    if win_key is not None:
        cmd.extend(["--window", win_key])
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        if res.returncode == 0:
            parsed = json.loads(res.stdout)
            if isinstance(parsed, dict):
                return parsed
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def inspect_tern_panes(tern_bin: Optional[str] = None, timeout: float = 1.5) -> Dict[str, Dict[str, Any]]:
    """Query `tern inspect --json` across all connected windows and return pane_id -> metadata."""
    return inspect_tern_activity(tern_bin, timeout)[0]


def inspect_tern_activity(
    tern_bin: Optional[str] = None, timeout: float = 1.5,
) -> Tuple[Dict[str, Dict[str, Any]], str]:
    """Distinguish an inspected empty window from an unreachable one."""
    tbin = tern_bin or resolve_tern_bin()
    if not tbin:
        return {}, "unavailable"

    first = inspect_tern_window(tbin, None, timeout)
    if not first or not isinstance(first.get("panes"), list):
        return {}, "unavailable"

    panes: Dict[str, Dict[str, Any]] = {}
    # Without TERN_WINDOW_KEY (run by the Tern daemon) `tern inspect` reads the
    # first window, whose key is "".
    default_win = os.environ.get("TERN_WINDOW_KEY", "")
    _parse_tern_inspect_payload(first, panes, default_win)

    # When invoked from tern-daemon (TERN_WINDOW_KEY unset), `tern inspect` inspects window ""
    # which may be empty while real panes live in numbered windows listed under `clients[].window`.
    extra_windows: List[str] = []
    seen = {default_win}
    client_windows = [
        str(client.get("window") or "") for client in first.get("clients") or [] if isinstance(client, dict)
    ]
    # The first window ("") keeps its sessions even with no client attached.
    for w in ["", *client_windows]:
        if w not in seen:
            seen.add(w)
            extra_windows.append(w)

    coverage = "complete"
    for w in extra_windows:
        wdata = inspect_tern_window(tbin, w, timeout)
        if wdata and isinstance(wdata.get("panes"), list):
            _parse_tern_inspect_payload(wdata, panes, w)
        else:
            coverage = "partial"

    return panes, coverage


_UUID_RE = None


def default_omp_sessions_dir() -> Path:
    override = (os.environ.get("OMP_SESSIONS_DIR") or "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".omp" / "agent" / "sessions"


def find_omp_session_file(sid: Optional[str], sessions_dir: Optional[Path] = None) -> Optional[Path]:
    """Return the real on-disk omp session .jsonl file for a session UUID, or None."""
    if not sid:
        return None
    s = sid.strip()
    if not s:
        return None
    import re
    global _UUID_RE
    if _UUID_RE is None:
        _UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)
    if not _UUID_RE.match(s):
        return None
    root = sessions_dir or default_omp_sessions_dir()
    if not root.is_dir():
        return None
    matches = sorted(root.glob(f"*/*_{s}.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    if matches:
        return matches[0]
    direct = sorted(root.glob(f"*_{s}.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    return direct[0] if direct else None


def _is_resumable_session_id(sid: Optional[str], sessions_dir: Optional[Path] = None) -> bool:
    """Only treat a sessionId as resumable when its real omp .jsonl journal exists on disk."""
    return find_omp_session_file(sid, sessions_dir=sessions_dir) is not None


def resolve_session_state(
    outcome_id: str,
    *,
    session_entries: List[Dict[str, Any]],
    checkpoints: List[Dict[str, Any]],
    live_panes: Dict[str, Dict[str, Any]],
    tether_chats: Optional[List[Dict[str, Any]]] = None,
    pane_owners: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Summarize live Tern pane, saved omp session, and Tether chat state for one step.

    `pane_owners` (`SessionRegistry.pane_owners()`) keeps a tab that serves another step
    out of this one: neither its pane nor the session running in it counts here.
    """
    # Panes recorded on another step, and the sessions running in them right now.
    elsewhere = {pid for pid, oid in (pane_owners or {}).items() if oid != outcome_id}
    busy_sessions = {
        pinfo["sessionId"]
        for pid, pinfo in live_panes.items()
        if pid in elsewhere and pinfo.get("live") and pinfo.get("sessionId")
    }

    def resumable(sid: Any) -> bool:
        return sid not in busy_sessions and _is_resumable_session_id(sid)
    live_pane_id: Optional[str] = None
    live_pane_title: Optional[str] = None
    live_window_key: Optional[str] = None
    working = False
    saved_session_id: Optional[str] = None
    saved_cwd: Optional[str] = None
    tether_chat_id: Optional[str] = None
    peer: Optional[str] = None

    for entry in session_entries:
        pid = entry.get("paneId")
        pinfo = live_panes.get(str(pid)) if pid and str(pid) not in elsewhere else None
        if pinfo and pinfo.get("live") and pinfo.get("sessionId") and pinfo["sessionId"] == entry.get("sessionId"):
            if live_pane_id is None:
                live_pane_id = str(pid)
                live_pane_title = pinfo.get("title") or None
                live_window_key = pinfo.get("windowKey")
                working = pinfo.get("working")
            if not saved_session_id and _is_resumable_session_id(pinfo.get("sessionId")):
                saved_session_id = pinfo.get("sessionId")
            if not saved_cwd and pinfo.get("cwd"):
                saved_cwd = pinfo.get("cwd")
        if not saved_session_id and resumable(entry.get("sessionId")):
            saved_session_id = str(entry["sessionId"]).strip()
        if not saved_cwd and entry.get("cwd"):
            saved_cwd = str(entry["cwd"])
        if not tether_chat_id and entry.get("tetherChatId"):
            tether_chat_id = str(entry["tetherChatId"])
        if not peer and entry.get("peer"):
            peer = str(entry["peer"])

    # A cwd can outlive a binding or belong to a shell. Only resume a saved
    # conversation from a checkpoint, never claim a live tab by its directory.
    for cp in reversed(checkpoints or []):
        if not saved_session_id and resumable(cp.get("sessionId")):
            saved_session_id = str(cp["sessionId"]).strip()
        if not saved_cwd and cp.get("cwd"):
            saved_cwd = str(cp["cwd"])

    # Reconcile peer from live Tether chats when chat ID is known
    if tether_chat_id and tether_chats:
        for chat in tether_chats:
            if chat.get("id") == tether_chat_id and chat.get("peer"):
                peer = str(chat["peer"])
                break

    saved_session_file = find_omp_session_file(saved_session_id) if saved_session_id else None
    has_live = live_pane_id is not None
    has_existing = has_live or (saved_session_file is not None)
    if has_live:
        summary = "Working in Tern" if working else "Live Tern pane"
    elif saved_session_file is not None:
        summary = "Saved session"
    elif tether_chat_id:
        summary = f"Tether chat ({peer})" if peer else "Tether chat"
    else:
        summary = "No session yet"

    return {
        "hasExisting": has_existing,
        "hasLivePane": has_live,
        "livePaneId": live_pane_id,
        "liveWindowKey": live_window_key,
        "livePaneTitle": live_pane_title,
        "working": working,
        "savedSessionId": saved_session_id if saved_session_file is not None else None,
        "savedSessionFile": str(saved_session_file) if saved_session_file is not None else None,
        "savedCwd": saved_cwd,
        "tetherChatId": tether_chat_id,
        "peer": peer,
        "summary": summary,
    }


class WorktreeRegistry:
    """Host-local mapping from (outcome_id, host_id, repo_name) -> local worktree path.

    Prevents cross-OS absolute path leakage (macOS vs Linux) and eliminates
    Tether's `home_for` fallback to `neutral` when multiple worktrees exist.
    """

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> Dict[str, Any]:
        if not self.path.is_file():
            return {"bindings": {}}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"bindings": {}}

    def _save(self, data: Dict[str, Any]) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def bind(self, outcome_id: str, host_id: str, repo_name: str, local_path: str | Path) -> str:
        data = self._load()
        key = f"{outcome_id}::{host_id}::{repo_name}"
        resolved = str(Path(local_path).expanduser().resolve())
        data.setdefault("bindings", {})[key] = resolved
        self._save(data)
        return resolved

    def resolve(self, outcome_id: str, host_id: str, repo_name: str) -> Optional[Path]:
        data = self._load()
        val = data.get("bindings", {}).get(f"{outcome_id}::{host_id}::{repo_name}")
        return Path(val) if val else None

    def outcome_paths(self, outcome_id: str, host_id: Optional[str] = None) -> List[Path]:
        host = host_id or default_host_id()
        data = self._load()
        prefix = f"{outcome_id}::{host}::"
        return [Path(v) for k, v in data.get("bindings", {}).items() if k.startswith(prefix)]

    def match_outcome_for_cwd(self, cwd: str | Path, host_id: Optional[str] = None) -> Optional[str]:
        """Auto-match an active shell cwd to its bound outcome (used for orphan reconciliation)."""
        host = host_id or default_host_id()
        target = Path(cwd).expanduser().resolve()
        data = self._load()
        best: Optional[tuple[int, str]] = None
        for key, raw_path in data.get("bindings", {}).items():
            parts = key.split("::", 2)
            if len(parts) != 3 or parts[1] != host:
                continue
            oid = parts[0]
            bound = Path(raw_path).expanduser().resolve()
            if target == bound or bound in target.parents:
                score = len(str(bound))
                if best is None or score > best[0]:
                    best = (score, oid)
        return best[1] if best else None


def is_git_dirty(repo_path: str | Path) -> bool:
    p = Path(repo_path)
    if not p.is_dir():
        return False
    res = subprocess.run(
        ["git", "-C", str(p), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=False,
    )
    return res.returncode == 0 and bool(res.stdout.strip())


def dirty_worktrees_for_outcome(
    registry: WorktreeRegistry,
    outcome_id: str,
    host_id: Optional[str] = None,
) -> List[str]:
    return [str(p) for p in registry.outcome_paths(outcome_id, host_id=host_id) if is_git_dirty(p)]


def _has_git_head(repo: Path) -> bool:
    res = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    return res.returncode == 0


def recorded_work(outcome: Dict[str, Any], repo_name: str) -> Tuple[str, str]:
    """The branch and commit the step's state of play names for a repository, "" for
    what it does not name. The tree can come from someone else's push, so neither is
    handed to git without looking like what it claims to be."""
    for entry in (outcome.get("stateOfPlay") or {}).get("work") or []:
        if entry.get("repo") != repo_name:
            continue
        branch, commit = str(entry.get("branch") or ""), str(entry.get("commit") or "")
        if commit and not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit):
            raise HydrationError(f"{repo_name}: what was recorded as its commit is not a commit id.")
        if branch and (branch.startswith("-") or subprocess.run(
                ["git", "check-ref-format", f"refs/heads/{branch}"], capture_output=True, check=False).returncode):
            raise HydrationError(f"{repo_name}: what was recorded as its branch is not a branch name.")
        return branch, commit
    return "", ""


def _ensure_worktree(
    base_repo: Path,
    target_dir: Path,
    branch_name: str,
    backend: str = "git-worktree",
    commit: str = "",
) -> Tuple[Path, Optional[str]]:
    """A worktree of `base_repo` on `branch_name`. A branch that has to be made starts
    at `commit` when one is recorded, never somewhere else under the same name."""
    if target_dir.exists() and (target_dir / ".git").exists():
        return target_dir, None
    if not base_repo.is_dir():
        raise HydrationError(f"Base repo directory not found at '{base_repo}'.")
    if not (base_repo / ".git").exists():
        return (
            base_repo,
            f"'{base_repo.name}' is not a git repository; using '{base_repo}' directly.",
        )

    # Safely handle unborn repos (git init with zero commits yet)
    if not commit and not _has_git_head(base_repo):
        return (
            base_repo,
            f"Repo '{base_repo.name}' has no commits yet; using '{base_repo}' directly instead of a git worktree.",
        )

    target_dir.parent.mkdir(parents=True, exist_ok=True)

    if backend == "ovnfs":
        ovnfs = shutil.which("ovnfs")
        if not ovnfs:
            raise HydrationError("Backend 'ovnfs' requested but `ovnfs` binary is not on PATH.")
        res = subprocess.run(
            [ovnfs, "new", "--name", branch_name],
            cwd=str(base_repo),
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            raise HydrationError(f"ovnfs new failed: {res.stderr.strip() or res.stdout.strip()}")
        return Path(res.stdout.strip()), None

    # Standard portable git worktree: reuse the branch, else make it at the recorded
    # commit, or from HEAD when none is recorded.
    has_branch = subprocess.run(
        ["git", "-C", str(base_repo), "show-ref", "--verify", "--quiet", f"refs/heads/{branch_name}"],
        check=False,
    ).returncode == 0
    warning = None
    add = ["git", "-C", str(base_repo), "-c", "submodule.recurse=false", "worktree", "add"]
    if has_branch:
        cmd = [*add, str(target_dir), branch_name]
    elif not commit:
        # Name the start: `worktree.guessRemote` would otherwise choose another.
        cmd = [*add, "-b", branch_name, str(target_dir), "HEAD"]
    elif subprocess.run(["git", "-C", str(base_repo), "cat-file", "-e", f"{commit}^{{commit}}"],
                        capture_output=True, check=False).returncode == 0:
        cmd = [*add, "-b", branch_name, str(target_dir), commit]
    else:
        cmd = [*add, "--detach", str(target_dir)]
        warning = (f"{base_repo.name}: the recorded commit {commit[:12]} is not here, so {target_dir} "
                   f"holds the current commit on no branch. {branch_name} was not made.")
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise HydrationError(f"git worktree add failed for {base_repo}: {res.stderr.strip()}")
    return target_dir, warning


def _link_skills(worktree: Path, skill_names: List[str], skills_root: Path) -> tuple[List[str], List[str]]:
    linked: List[str] = []
    warnings: List[str] = []
    if not skill_names:
        return linked, warnings
    dest_root = worktree / ".agents" / "skills"
    dest_root.mkdir(parents=True, exist_ok=True)
    for name in skill_names:
        if not plain_name(name):
            warnings.append(f"skill not linked: {name!r} is not a plain folder name")
            continue
        src = (skills_root / name).resolve()
        if not src.exists():
            warnings.append(f"skill not found: {name} (expected under {skills_root})")
            continue
        dst = dest_root / name
        if dst.is_symlink() or dst.exists():
            linked.append(name)
            continue
        os.symlink(src, dst)
        linked.append(name)
    return linked, warnings


def _preflight_env(worktree: Path, run_mise: bool = True) -> List[str]:
    warnings: List[str] = []
    if run_mise and (worktree / "mise.toml").is_file():
        mise = shutil.which("mise")
        if mise:
            res = subprocess.run(
                [mise, "exec", "--", "true"],
                cwd=str(worktree),
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode != 0:
                warnings.append(f"mise check failed in {worktree.name}: {res.stderr.strip()[:120]}")
        else:
            warnings.append("mise.toml present but `mise` not on PATH")
    if (worktree / "pyproject.toml").is_file() and not (worktree / ".venv").exists():
        warnings.append(f"python .venv missing in {worktree.name} (run uv sync / venv bootstrap)")
    if (worktree / "package.json").is_file() and not (worktree / "node_modules").exists():
        warnings.append(f"node_modules missing in {worktree.name} (run pnpm/bun install)")
    return warnings


def hydrate_outcome(
    outcome: Dict[str, Any],
    *,
    registry: WorktreeRegistry,
    worktrees_root: str | Path,
    repos_root: str | Path,
    skills_root: str | Path = "~/.agents/skills",
    host_id: Optional[str] = None,
    backend: str = "git-worktree",
    run_hydrate_cmds: bool = False,
    allow_empty_repos: bool = False,
) -> HydrationResult:
    """Resolve and hydrate all repos declared on an outcome into isolated worktrees."""
    host = host_id or default_host_id()
    oid = outcome["id"]
    wt_root = Path(worktrees_root).expanduser().resolve()
    r_root = Path(repos_root).expanduser().resolve()
    s_root = Path(skills_root).expanduser().resolve()

    repos = outcome.get("repos") or []
    if not repos:
        if allow_empty_repos:
            return HydrationResult(
                outcome_id=oid,
                host_id=host,
                primary_path=default_workspace_dir(r_root),
                backend="workspace",
            )
        raise HydrationError(f"Outcome '{oid}' has no declared repos to hydrate.")

    primary_path: Optional[Path] = None
    reach_paths: Dict[str, Path] = {}
    warnings: List[str] = []
    skills_linked: List[str] = []
    failed: List[str] = []
    primary_failed = ""

    for repo in repos:
        name = repo["name"]
        role = repo.get("role", "reach")
        # One repository that cannot be had does not stop the others being made ready.
        try:
            if not plain_name(name):
                raise HydrationError(f"{name!r} cannot be the name of a repository's folder.")
            recorded_branch, commit = recorded_work(outcome, name)
            branch = recorded_branch or (not commit and repo.get("branch")) or f"outcome/{oid}"
            existing = registry.resolve(oid, host, name)
            if existing and existing.is_dir():
                wt_path = existing
            else:
                base = Path(repo["localPath"]).expanduser().resolve() if repo.get("localPath") else (r_root / name)
                target = wt_root / oid / name
                origin = str(repo.get("origin") or "")
                if origin and (base / ".git").exists() and not is_checkout_of(base, origin):
                    raise HydrationError(f"{base} is a checkout of a different repository than the step names.")
                wt_path, wt_warning = _ensure_worktree(base, target, branch, backend=backend, commit=commit)
                if wt_warning:
                    warnings.append(wt_warning)
                # Only bind dedicated worktrees (or existing repo paths) so orphan matching works
                if wt_path != base or _has_git_head(base):
                    registry.bind(oid, host, name, wt_path)
        except HydrationError as exc:
            failed.append(f"{name}: {exc}")
            if role == "primary":
                primary_failed = name
            continue

        linked, sw = _link_skills(wt_path, repo.get("skills") or [], s_root)
        skills_linked.extend(linked)
        warnings.extend(sw)
        warnings.extend(_preflight_env(wt_path))

        if run_hydrate_cmds and repo.get("hydrateCmd"):
            res = subprocess.run(
                ["/bin/sh", "-c", repo["hydrateCmd"]],
                cwd=str(wt_path),
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode != 0:
                warnings.append(f"hydrateCmd failed in {name}: {res.stderr.strip()[:160]}")

        if role == "primary" and primary_path is None:
            primary_path = wt_path
        else:
            reach_paths[name] = wt_path

    if primary_path is None:
        if not reach_paths:
            raise HydrationError(" ".join(failed))
        first_name = next(iter(reach_paths))
        primary_path = reach_paths.pop(first_name)
        if primary_failed:
            warnings.append(f"{primary_failed} could not be checked out here, so the agent starts in {primary_path} instead.")
    warnings = failed + warnings

    return HydrationResult(
        outcome_id=oid,
        host_id=host,
        primary_path=primary_path,
        reach_paths=reach_paths,
        backend=backend,
        preflight_warnings=warnings,
        skills_linked=sorted(set(skills_linked)),
    )
