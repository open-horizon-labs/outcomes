#!/usr/bin/env python3
"""Headless Outcome CLI (JSON & text) for scripts, the Tern plugin, and the omp plugin.

Interactive UI lives natively in Tern (`tern-plugin/`, Luau block) and inside `omp`
(`omp-extension/`, `@oh-my-pi/pi-tui` JSX overlay & widget) — never in a curses app.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from outcomes_core import (  # noqa: E402
    HydrationError,
    OutcomeError,
    OutcomeStore,
    SessionRegistry,
    TetherClient,
    TetherError,
    WorktreeRegistry,
    build_dispatch_plan,
    discover_hosts,
    hydrate_outcome,
    inspect_tern_panes,
    step_showing,
    resolve_omp_bin,
    resolve_session_state,
    resolve_tern_bin,
    window_agent_tabs,
)
from outcomes_core.hydration import (  # noqa: E402
    default_host_id,
    default_workspace_dir,
    dirty_worktrees_for_outcome,
    group_tabs_by_repo,
    is_omp_plugin_linked,
)
from outcomes_core import flow  # noqa: E402
from outcomes_core import record as step_record  # noqa: E402
from outcomes_core.hydration import OUTCOMES_PANE_PROGRAM  # noqa: E402
from outcomes_core.memory import earlier_decisions  # noqa: E402
from outcomes_core.install import install  # noqa: E402
from outcomes_core.copies import saved_copy  # noqa: E402
from outcomes_core.project import TREE_REF, ProjectError, adopt_machine_store, project_store, repository_id  # noqa: E402
from outcomes_core.project import preview as preview_project  # noqa: E402
from outcomes_core.project import share as share_project  # noqa: E402
from outcomes_core.project import start as start_project  # noqa: E402
from outcomes_core.remote import (  # noqa: E402
    HostContext,
    SshTransport,
    add_host,
    continue_on,
    list_machines,
    list_tern_hosts,
    pair_phone,
    paired_phone_keys,
    run_local,
)
from outcomes_core.signin import (  # noqa: E402
    NAMES,
    SignInState,
    needed_sign_ins,
    run_sign_ins,
    summary,
    waiting_on_user,
)
from outcomes_core.tether_client import local_peer_name  # noqa: E402
from outcomes_core.store import OH_ADVERSARIAL_KINDS, OH_STAGE_ORDER  # noqa: E402


def machine_store_dir() -> Path:
    """The tree this machine shares with the user's other machines. Kept as written, not
    resolved: it may be a link to the tree of the project that took it over."""
    return Path("~/.outcomes/store").expanduser()


def private_store_dir() -> Path:
    """The tree for work in no project: this machine's own, unless a project took that
    over. Then it is a separate one, because a project's tree can be public."""
    machine = machine_store_dir()
    return machine.with_name("private") if (machine / ".git").is_file() else machine


# Commands that work in a repository without a tree: they find or set up trees, or name a machine.
_NEEDS_NO_TREE = {"project", "install", "match-cwd", "match-pane", "session-release", "showing", "swarm", "continue"}


def store_for(folder: Path) -> Path:
    """The tree for work in `folder`: the place OUTCOMES_STORE names, else the tree
    holding the step this worktree is bound to, else the repository's own, else, in no
    repository, the private one. A repository without a tree is an error: its work
    belongs neither in another project's tree nor among the private notes."""
    named = os.environ.get("OUTCOMES_STORE")
    if named:
        return Path(named).expanduser().resolve()
    project, machine = project_store(folder), machine_store_dir()
    bound = WorktreeRegistry(default_registry_path()).match_outcome_for_cwd(folder)
    if bound:
        for store in (project, machine, private_store_dir()):
            if store and (store / "nodes" / f"{bound}.json").is_file():
                return store.resolve()
    if project:
        return project.resolve()
    if repository_id(folder):
        saved = saved_copy(folder, machine.parent)
        if saved:
            raise ProjectError(f"The outcomes of the repository at {folder} are missing from it, but this computer has a copy "
                               f"in {saved}. `outcomes project init` brings them back.")
        raise ProjectError(f"The repository at {folder} keeps no outcomes yet. `outcomes project init` starts a tree for it, "
                           "kept on this computer until you publish it.")
    return private_store_dir().resolve()


def folder_beside(pane_id: str) -> Optional[Path]:
    """The folder of the agent that shares a tab with this Outcomes pane, else of the
    shells there. None when they are in different repositories: then nothing is meant."""
    panes = inspect_tern_panes()
    mine = panes.get(pane_id)
    if not mine or mine.get("tabNumber") is None:
        return None
    place = ("windowKey", "ternSession", "tabNumber")
    near = [p for p in panes.values() if p is not mine and p.get("live") and p.get("cwd")
            and p.get("program") != OUTCOMES_PANE_PROGRAM and all(p.get(k) == mine.get(k) for k in place)]
    for group in ([p for p in near if p.get("sessionId")], near):
        folders = {repository_id(Path(p["cwd"])) or p["cwd"]: Path(p["cwd"]) for p in group}
        if group:
            return next(iter(folders.values())) if len(folders) == 1 else None
    return None


def _project_cmd(args: argparse.Namespace) -> int:
    """`outcomes project [status|init|push|pull]`: the outcomes of the repository this is run in."""
    here = Path.cwd()
    action = args.project_cmd or "status"
    if action == "where":
        folder = (args.beside and folder_beside(args.beside)) or Path(args.path).expanduser().resolve()
        path = store_for(folder)
        if args.json:
            machine = Path(os.environ.get("OUTCOMES_STORE") or machine_store_dir()).expanduser().resolve()
            print(json.dumps({"path": str(path), "folder": str(folder), "computer": path == machine,
                              "name": path.name if path.parent.name == "projects" or path.name == "private" else ""}))
        else:
            print(path)
        return 0
    store_dir = project_store(here)
    if action == "init":
        how, store_dir = (adopt_machine_store(here, machine_store_dir()) if args.adopt else start_project(here))
        said = {
            "already": "This repository already keeps its own outcomes",
            "attached": "This repository's outcomes tree is checked out again",
            "restored": "Brought this repository's outcomes back from their copy on this computer "
                        "(`outcomes project pull` adds anything newer on the remote)",
            "cloned": "Fetched this repository's outcomes from its remote",
            "adopted": f"Moved this computer's tree into this repository, history included; {machine_store_dir()} now leads here",
            "new": "This repository now keeps its own outcomes (none yet)",
        }[how]
        print(f"{said}: {TREE_REF}, files in {store_dir}")
        return 0
    if store_dir is None:
        try:
            print(f"This folder's repository keeps no outcomes of its own; commands here use {store_for(here)}.")
        except ProjectError as exc:
            print(exc)
        return 0 if action == "status" else 1
    if action == "status":
        store = OutcomeStore(store_dir)
        count = len(store.list_nodes(include_archived=True))
        print(f"This repository keeps its own outcomes: {count} step{'' if count == 1 else 's'} in {store_dir}. "
              f"`outcomes project push` shares them through {TREE_REF} on its remote.")
        problem = store.save_copy()
        print(problem or f"A second copy is up to date in {saved_copy(store_dir, store_dir.parent.parent)}.")
        return 1 if problem else 0
    if getattr(args, "preview", False):
        print(preview_project(store_dir))
        return 0
    status, detail = share_project(store_dir, push=action == "push", publish=getattr(args, "publish", False),
                                   replace_history=getattr(args, "replace_history", False))
    print(f"{action}: {status} - {detail}")
    return 0


def default_registry_path() -> Path:
    return Path(os.environ.get("OUTCOMES_REGISTRY", "~/.outcomes/worktrees.json")).expanduser().resolve()


def default_sessions_path() -> Path:
    return Path(os.environ.get("OUTCOMES_SESSIONS", "~/.outcomes/sessions.json")).expanduser().resolve()


def default_worktrees_root() -> Path:
    return Path(os.environ.get("OUTCOMES_WORKTREES", "~/.outcomes/worktrees")).expanduser().resolve()


def default_repos_root() -> Path:
    return Path(os.environ.get("OUTCOMES_REPOS_ROOT", str(REPO_ROOT.parent))).expanduser().resolve()


def default_hosts_config() -> Path:
    return Path(os.environ.get("OUTCOMES_HOSTS", "~/.outcomes/hosts.json")).expanduser().resolve()


def extension_path() -> Path:
    return REPO_ROOT / "omp-extension" / "outcomes-plugin.tsx"


def _flatten_tree(snapshot: Dict[str, Any]) -> List[Dict[str, Any]]:
    by_parent: Dict[Optional[str], List[Dict[str, Any]]] = {}
    for n in snapshot["nodes"]:
        by_parent.setdefault(n.get("parentId"), []).append(n)
    ordered: List[Dict[str, Any]] = []

    def walk(pid: Optional[str]) -> None:
        for child in by_parent.get(pid, []):
            ordered.append(child)
            walk(child["id"])

    walk(None)
    return ordered


def _status_badge(node: Dict[str, Any]) -> str:
    coh = node.get("coherence") or {}
    if node.get("status") == "blocked":
        return "BLOCKED"
    if node.get("status") == "needs_judgment":
        return "DECISION NEEDED"
    if coh.get("blockedSteps"):
        return f"{len(coh['blockedSteps'])} BLOCKED BELOW"
    if coh.get("pendingDecisions"):
        return f"{len(coh['pendingDecisions'])} DECISION BELOW"
    return str(node.get("status", "active")).upper()


def _format_tree_lines(snapshot: Dict[str, Any]) -> List[str]:
    ordered = _flatten_tree(snapshot)
    lines = [f"Outcomes ({len(ordered)})"]
    if not ordered:
        lines.append("  (no active outcomes — run `outcomes add \"<title>\"` or open `/outcomes` in omp / Tern)")
        return lines
    for n in ordered:
        indent = "  " * int(n.get("depth", 0))
        coh = n.get("coherence") or {}
        gaps = f" [gaps:{len(coh.get('stGaps', []))}]" if coh.get("stGaps") else ""
        sess = n.get("session") or {}
        sess_tag = " [live]" if sess.get("hasLivePane") else (" [saved]" if sess.get("savedSessionId") else "")
        stage = n.get("ohStage") or "aim"
        lines.append(
            f"{indent}L{n.get('depth', 0)} [{_status_badge(n)}] {n['title']} ({n['id']}) · {n['disposition']} · {stage}{sess_tag}{gaps}"
        )
    return lines


def _extract_tern_pane_id(stdout: str) -> Optional[str]:
    text = (stdout or "").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        m = re.search(r"\b(\d{8,})\b", text)
        return m.group(1) if m else None
    if isinstance(data, dict):
        for key in ("block", "pane", "block_id", "blockId", "pane_id", "paneId", "id"):
            val = data.get(key)
            if isinstance(val, (int, str)) and str(val).strip():
                return str(val).strip()
        blk = data.get("block")
        if isinstance(blk, dict) and blk.get("id") is not None:
            return str(blk["id"])
        for container_key in ("tab", "result"):
            sub = data.get(container_key)
            if isinstance(sub, dict):
                blks = sub.get("blocks")
                if isinstance(blks, list) and blks and isinstance(blks[0], dict) and blks[0].get("id") is not None:
                    return str(blks[0]["id"])
    return None


def _build_omp_cmd(
    omp_bin: str,
    cwd: str,
    *,
    resume_session_id: Optional[str] = None,
    initial_prompt: Optional[str] = None,
) -> List[str]:
    cmd: List[str] = [omp_bin]
    if resume_session_id:
        cmd.extend(["--resume", resume_session_id])
    cmd.extend(["--cwd", cwd])
    force_ext = os.environ.get("OUTCOMES_FORCE_EXT", "").strip().lower() in ("1", "true", "yes")
    if force_ext or not is_omp_plugin_linked():
        cmd.extend(["-e", str(extension_path())])
    if initial_prompt:
        cmd.append(initial_prompt)
    return cmd


def _adversarial_prompt(node: Dict[str, Any], kind: str, pack_path: Path) -> str:
    stage = node.get("ohStage") or "aim"
    title = node.get("title") or node["id"]
    if kind == "dissent":
        return (
            f"/skill:dissent Run an adversarial dissent on S&T step '{title}' ({node['id']}) "
            f"currently at OH stage '{stage}'. Read its Context Pack at {pack_path} first. "
            "Steel-man the current Strategy & Tactic, seek contrary evidence, pre-mortem failure modes, "
            "challenge Necessity / Tactic Justification / Sufficiency and hidden assumptions, and give a PROCEED / ADJUST / RECONSIDER verdict."
        )
    if kind == "review":
        return (
            f"/skill:review Run an adversarial alignment review on S&T step '{title}' ({node['id']}) "
            f"currently at OH stage '{stage}'. Read its Context Pack at {pack_path} first. "
            "Check alignment up the entire ancestor S&T spine back to root, detect aim/scope/constraint drift, "
            "audit weak evidence or missing sufficiency links, and name concrete corrective moves."
        )
    return (
        f"/skill:salvage Evaluate whether S&T step '{title}' ({node['id']}) at OH stage '{stage}' "
        f"should be salvaged. Read {pack_path} and extract learnings, frame shifts, and guardrails."
    )


def _prepare_launch(
    store: OutcomeStore,
    outcome_id: str,
    *,
    mode: str = "auto",
    skip_tern_inspect: bool = False,
) -> Dict[str, Any]:
    node = store.get_node(outcome_id)
    pack_path = store.root / "packs" / outcome_id / "general.md"
    store.read_pack(outcome_id)
    wt_reg = WorktreeRegistry(default_registry_path())
    sess_reg = SessionRegistry(default_sessions_path())

    warnings: List[str] = []
    if node.get("repos"):
        try:
            res = hydrate_outcome(
                node,
                registry=wt_reg,
                worktrees_root=default_worktrees_root(),
                repos_root=default_repos_root(),
                allow_empty_repos=True,
            )
            cwd = res.primary_path
            warnings.extend(res.preflight_warnings)
        except HydrationError as exc:
            cwd = default_workspace_dir(default_repos_root())
            warnings.append(f"{exc} Falling back to workspace directory {cwd}.")
    else:
        cwd = default_workspace_dir(default_repos_root())

    skip_tern = skip_tern_inspect or os.environ.get("OUTCOMES_SKIP_TERN", "").strip() in ("1", "true", "yes")
    live_panes = {} if skip_tern else inspect_tern_panes()
    checkpoints = store.list_checkpoints(outcome_id, limit=8)
    session_state = resolve_session_state(
        outcome_id,
        session_entries=sess_reg.for_outcome(outcome_id),
        checkpoints=checkpoints,
        live_panes=live_panes,
        worktree_paths=wt_reg.outcome_paths(outcome_id),
        pane_owners=sess_reg.pane_owners(),
    )

    omp_bin = resolve_omp_bin()
    tern_bin = resolve_tern_bin()

    effective_mode = mode
    if mode == "auto":
        if session_state["hasLivePane"]:
            effective_mode = "focus_pane"
        elif session_state["savedSessionId"]:
            effective_mode = "resume_session"
        else:
            effective_mode = "new_session"
    elif mode == "open":
        if session_state["hasLivePane"]:
            effective_mode = "focus_pane"
        elif session_state["savedSessionId"]:
            effective_mode = "resume_session"
        else:
            raise OutcomeError(
                f"No existing session for '{node['title']}'. Choose 'Start new session' to launch one."
            )
    elif mode == "new":
        effective_mode = "new_session"
    else:
        raise OutcomeError(f"Unknown launch mode '{mode}'.")

    resume_sid: Optional[str] = None
    resume_target: Optional[str] = None
    launch_cwd = str(cwd)
    if effective_mode == "resume_session":
        resume_sid = session_state["savedSessionId"]
        resume_target = session_state.get("savedSessionFile") or resume_sid
        if session_state.get("savedCwd") and os.path.isdir(session_state["savedCwd"]):
            launch_cwd = str(session_state["savedCwd"])

    if effective_mode == "focus_pane":
        cmd = [
            tern_bin or "tern",
            "focus",
            *_tern_window_args(session_state.get("liveWindowKey")),
            str(session_state["livePaneId"]),
        ]
    else:
        cmd = _build_omp_cmd(omp_bin, launch_cwd, resume_session_id=resume_target)

    env_extra = {
        "OUTCOMES_ACTIVE_ID": outcome_id,
        "OUTCOMES_STORE": str(store.root),
        "OUTCOMES_PACK_PATH": str(pack_path),
        "OUTCOMES_CLI": str(Path(__file__).resolve()),
        "OUTCOMES_HOST_ID": default_host_id(),
        "OUTCOMES_SESSIONS": str(default_sessions_path()),
        "OUTCOMES_REGISTRY": str(default_registry_path()),
    }
    return {
        "outcomeId": outcome_id,
        "title": node["title"],
        "sessionMode": effective_mode,
        "paneId": session_state["livePaneId"] if effective_mode == "focus_pane" else None,
        "sessionId": resume_sid,
        "existingSession": session_state,
        "cwd": launch_cwd,
        "pack": str(pack_path),
        "ompBin": omp_bin,
        "ternBin": tern_bin,
        "cmd": cmd,
        "env": env_extra,
        "warnings": warnings,
    }


_REPO_SPEC = re.compile(r"^(?P<origin>.*?)(?::(?P<role>primary|reach|)(?::(?P<local>.*))?)?$")


def _parse_repo_specs(specs: List[str]) -> List[Dict[str, str]]:
    """Parse `name[:origin[:role[:localPath]]]`. The origin may itself contain colons
    (`https://…`, `git@host:org/repo`); the first repo is primary unless a role says otherwise."""
    repos: List[Dict[str, str]] = []
    for spec in specs:
        name, _, rest = spec.partition(":")
        match = _REPO_SPEC.match(rest)
        repos.append(
            {
                "name": name,
                "origin": match["origin"],
                "role": match["role"] or ("primary" if not repos else "reach"),
                "localPath": match["local"] or "",
            }
        )
    return repos


def _tern_window_args(window_key: Optional[str]) -> List[str]:
    """`--window KEY` for a tern command. "" is a real key: Tern's first window."""
    return [] if window_key is None else ["--window", str(window_key)]


def _launch_omp(
    store: OutcomeStore,
    outcome_id: str,
    *,
    mode: str = "auto",
    dry_run: bool = False,
    in_tern: bool = False,
    emit_json: bool = False,
    window_key: Optional[str] = None,
    session_name: Optional[str] = None,
) -> int:
    info = _prepare_launch(store, outcome_id, mode=mode)
    for w in info["warnings"]:
        print(f"[preflight] {w}", file=sys.stderr)
    if dry_run:
        print(json.dumps(info, indent=2))
        return 0

    sess_reg = SessionRegistry(default_sessions_path())
    session_mode = info["sessionMode"]

    if session_mode == "focus_pane":
        tern_bin = info["ternBin"]
        if not tern_bin:
            raise OutcomeError("Cannot focus Tern pane because `tern` binary was not found on PATH or ~/.local/bin.")
        pane_id = str(info["paneId"])
        live_win = (info.get("existingSession") or {}).get("liveWindowKey")
        live_win = None if live_win is None else str(live_win)
        # Focus happens in the window that asked. An agent living in another Tern
        # window is brought over first: its block moves into a new tab there and
        # keeps its id, so the same pane is then focused.
        moved_from = None
        if window_key is not None and live_win is not None and live_win != window_key:
            move_cmd = [tern_bin, "move", "--window", live_win, pane_id, "window", window_key]
            mv = subprocess.run(move_cmd, capture_output=True, text=True, check=False)
            if mv.returncode != 0:
                raise OutcomeError(
                    f"Could not bring the agent over from Tern window {live_win!r}: "
                    f"{mv.stderr.strip() or mv.stdout.strip()}"
                )
            moved_from = live_win
        target_win = live_win if window_key is None else window_key
        focus_cmd = [tern_bin, "focus", *_tern_window_args(target_win), pane_id]
        res = subprocess.run(focus_cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise OutcomeError(
                f"Could not focus Tern pane {pane_id}: {res.stderr.strip() or res.stdout.strip()}"
            )
        payload = {
            "outcomeId": outcome_id,
            "title": info["title"],
            "sessionMode": "focus_pane",
            "paneId": info["paneId"],
            "movedFromWindow": moved_from,
            "cwd": info["cwd"],
            "warnings": info["warnings"],
        }
        print(json.dumps(payload) if (emit_json or in_tern) else f"Focused pane {info['paneId']} for {info['title']}")
        return 0

    omp_bin = info["ompBin"]
    if not (os.path.isabs(omp_bin) and os.access(omp_bin, os.X_OK)):
        # Re-check strictly before spawning
        omp_bin = resolve_omp_bin(strict=True)
        info["cmd"][0] = omp_bin

    if in_tern:
        tern_bin = info["ternBin"]
        if not tern_bin:
            raise OutcomeError(
                "Cannot open a Tern tab because `tern` was not found (checked TERN_BIN, PATH, ~/.local/bin/tern)."
            )
        env_args = [f"{k}={v}" for k, v in info["env"].items()]
        # A tab joins the session a window shows; a machine nobody sits at gets a session of its own.
        new_what = ["session", session_name] if session_name else ["tab"]
        tern_cmd = [
            tern_bin,
            "new",
            *new_what,
            *_tern_window_args(window_key),
            "--json",
            "--cwd",
            info["cwd"],
            *(["--keep-open"] if session_name else []),
            "--",
            "env",
            *env_args,
            *info["cmd"],
        ]
        res = subprocess.run(tern_cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            detail = res.stderr.strip() or res.stdout.strip() or f"exit {res.returncode}"
            raise OutcomeError(f"Could not open Tern {new_what[0]} for '{info['title']}': {detail}")
        pane_id = _extract_tern_pane_id(res.stdout)
        if not pane_id:
            raise OutcomeError("Tern opened a tab but returned no pane id. Select its agent to request acknowledgement.")
        sess_reg.record(
            outcome_id,
            pane_id=pane_id,
            session_id=info.get("sessionId"),
            cwd=info["cwd"],
            exclusive=True,
            store=store.root,
            window_key=window_key,
        )
        store.request_assignment(outcome_id, pane_id=pane_id, session_id=info.get("sessionId") or "")
        payload = {
            "outcomeId": outcome_id,
            "title": info["title"],
            "sessionMode": session_mode,
            "paneId": pane_id,
            "sessionId": info.get("sessionId"),
            "cwd": info["cwd"],
            "warnings": info["warnings"],
        }
        print(json.dumps(payload))
        return 0

    sess_reg.record(outcome_id, session_id=info.get("sessionId"), cwd=info["cwd"])
    return subprocess.call(info["cmd"], cwd=info["cwd"], env={**os.environ, **info["env"]})


def _pane_session_matches(registry: SessionRegistry, pane: str, session: str) -> bool:
    """Helpers can inherit TERN_PANE and report a UI. A different session id
    is a real replacement only if Tern now shows that conversation in the tab."""
    if not pane or not session:
        return True
    sessions = registry.all()
    owner = registry.pane_owners(sessions).get(pane)
    if not owner:
        return True
    recorded = next((e.get("sessionId") for e in sessions[owner] if e.get("paneId") == pane), None)
    if not recorded or recorded == session:
        return True
    live = inspect_tern_panes().get(pane)
    return bool(live and live["live"] and live.get("sessionId") == session)


def _worker_owners(panes: Dict[str, Dict[str, Any]]) -> Dict[str, str]:
    """Only a live, registered pane still running the registered conversation is a worker."""
    registry = SessionRegistry(default_sessions_path())
    sessions = registry.all()
    owners = registry.pane_owners(sessions)
    return {
        pane_id: owner
        for pane_id, owner in owners.items()
        if (pane := panes.get(pane_id)) and pane["live"] and (sid := pane.get("sessionId"))
        and any(e.get("paneId") == pane_id and e.get("sessionId") == sid for e in sessions[owner])
    }


def _workers() -> Dict[str, List[Dict[str, Any]]]:
    panes = inspect_tern_panes()
    workers: Dict[str, List[Dict[str, Any]]] = {}
    for pane_id, owner in sorted(_worker_owners(panes).items()):
        p = panes[pane_id]
        workers.setdefault(owner, []).append({
            "outcomeId": owner,
            "paneId": pane_id,
            "sessionId": p["sessionId"],
            "title": p.get("tabName") or p["title"],
            "tab": p.get("tabNumber"),
            "windowKey": p.get("windowKey") or "",
            "working": p["working"],
        })
    return workers


def _helper_activity(store: OutcomeStore) -> Dict[str, List[Dict[str, Any]]]:
    """Local child turns, never session bindings. A missed stop must not stay green."""
    directory = Path(str(default_sessions_path()) + ".helpers")
    helpers: Dict[str, List[Dict[str, Any]]] = {}
    if not directory.is_dir():
        return helpers
    root = str(store.root.resolve())
    now = time.time()
    for file in sorted(directory.glob("*.json")):
        try:
            age = now - file.stat().st_mtime
            record = json.loads(file.read_text(encoding="utf-8"))
            if not isinstance(record, dict) or record.get("store") != root:
                continue
            step, name, pid = record.get("step"), record.get("name"), record.get("pid")
            if not isinstance(step, str) or not isinstance(name, str) or not isinstance(pid, int) or pid <= 0:
                continue
            # The child refreshes every 1.5s. Loss of the observer is not proof of completion.
            working = 0 <= age < 5
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                working = False
                if age >= 60:
                    file.unlink(missing_ok=True)
            if age < 60:
                helpers.setdefault(step, []).append({"run": file.stem, "name": name, "working": working})
        except (OSError, ValueError, OverflowError):
            # Starts, exits and reads can race independently for each helper.
            continue
    return helpers


def _live_worker(outcome_id: str, pane_id: str, session_id: str) -> Dict[str, Any]:
    panes = inspect_tern_panes()
    if _worker_owners(panes).get(pane_id) != outcome_id or panes[pane_id]["sessionId"] != session_id:
        raise OutcomeError("That agent closed or changed steps. Pick a worker that is still open.")
    return panes[pane_id]


def _focus_worker(outcome_id: str, pane_id: str, session_id: str) -> None:
    tern_bin = resolve_tern_bin()
    if not tern_bin:
        raise OutcomeError("Tern is unavailable.")
    pane = _live_worker(outcome_id, pane_id, session_id)
    cmd = [tern_bin, "focus", *_tern_window_args(pane.get("windowKey")), pane_id]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        raise OutcomeError(res.stderr.strip() or "That agent's pane is no longer available.")


def _step_tabs(store: OutcomeStore, outcome_id: str, window_key: Optional[str]) -> Dict[str, Any]:
    """The agent tabs open in a window that serve a step or any step beneath it, by repo then step."""
    node = store.get_node(outcome_id)
    root_title = str(node.get("title") or outcome_id)
    titles = {}
    if node["disposition"] != "rejected":
        titles[outcome_id] = root_title
        for d in store.descendants_of(outcome_id):
            if d["disposition"] != "rejected" and d["parentId"] in titles:
                titles[d["id"]] = str(d.get("title") or d["id"])
    panes = inspect_tern_panes()
    owners = _worker_owners(panes)
    win = os.environ.get("TERN_WINDOW_KEY", "") if window_key is None else window_key
    tabs = []
    for t in window_agent_tabs(panes, win, owners):
        if t["outcomeId"] in titles:
            t["outcomeTitle"] = titles[t["outcomeId"]]
            tabs.append(t)
    return {"outcomeId": outcome_id, "title": root_title, "repos": group_tabs_by_repo(tabs)}


def _step_title(store: OutcomeStore, outcome_id: Optional[str]) -> str:
    """A step's title for a label; "" when there is no such step (any more)."""
    if not outcome_id:
        return ""
    try:
        return str(store.get_node(outcome_id).get("title") or outcome_id)
    except OutcomeError:
        return ""


def _agent_tabs(store: OutcomeStore, outcome_id: str, window_key: Optional[str]) -> Dict[str, Any]:
    """What a step's agent action has to choose from: whether the step has a live agent
    of its own, and the agent tabs open in the window that asked."""
    node = store.get_node(outcome_id)
    sess_reg = SessionRegistry(default_sessions_path())
    owners = sess_reg.pane_owners()
    live_panes = inspect_tern_panes()
    state = resolve_session_state(
        outcome_id,
        session_entries=sess_reg.for_outcome(outcome_id),
        checkpoints=store.list_checkpoints(outcome_id, limit=8),
        live_panes=live_panes,
        worktree_paths=WorktreeRegistry(default_registry_path()).outcome_paths(outcome_id),
        pane_owners=owners,
    )
    # Run by the Tern daemon there is no TERN_WINDOW_KEY: tern then means the first window ("").
    win = os.environ.get("TERN_WINDOW_KEY", "") if window_key is None else window_key
    tabs = [t for t in window_agent_tabs(live_panes, win, owners) if t["paneId"] != state["livePaneId"]]
    for t in tabs:
        t["outcomeTitle"] = _step_title(store, t["outcomeId"] if t["outcomeId"] != outcome_id else None)
    return {
        "outcomeId": outcome_id,
        "title": node["title"],
        "hasLivePane": state["hasLivePane"],
        "agentTabs": tabs,
    }


def _attach_agent_tab(store: OutcomeStore, outcome_id: str, pane_id: str, *, acknowledge: bool) -> Dict[str, Any]:
    """Hand an agent tab that is already open to a step, taking it from the step it served.

    Nothing is typed into the tab, so a turn in progress is left alone: the session
    registry now names this step for the pane, and the omp extension running there
    follows it (`match-pane`) before its next model call and its next checkpoint.
    """
    node = store.get_node(outcome_id)
    panes = inspect_tern_panes()
    if not panes:
        raise OutcomeError("Could not read Tern's tabs. Try again.")
    pane = panes.get(pane_id)
    if not pane or not pane.get("live"):
        raise OutcomeError("That tab is closed. Choose another tab or start a new agent.")
    sess_reg = SessionRegistry(default_sessions_path())
    owners = sess_reg.pane_owners()
    tab = next(
        (t for t in window_agent_tabs(panes, pane.get("windowKey") or "", owners) if t["paneId"] == pane_id),
        None,
    )
    if tab is None:
        raise OutcomeError("No agent is running in that tab now. Choose another tab or start a new agent.")
    moved_from = tab["outcomeId"] if tab["outcomeId"] != outcome_id else None
    with store.exclusive():
        assignment = store.get_node(outcome_id).get("assignment") or {}
        same_assignment = (
            not moved_from and assignment.get("paneId") == pane_id
            and (assignment.get("takenBy") or assignment.get("sessionId")) == tab["sessionId"]
            and not assignment.get("failedAt") and not assignment.get("unconfirmedAt")
        )
        sess_reg.record(outcome_id, pane_id=pane_id, session_id=tab["sessionId"], cwd=tab["cwd"],
                        exclusive=True, store=store.root, window_key=pane.get("windowKey"))
        # An agent recording its own Build stage is not a user assigning work.
        if moved_from and _step_title(store, moved_from):
            store.cancel_assignment(moved_from, pane_id=pane_id)
        if acknowledge and not same_assignment:
            store.request_assignment(outcome_id, pane_id=pane_id, session_id=tab["sessionId"])
    return {
        "outcomeId": outcome_id,
        "title": node["title"],
        "paneId": pane_id,
        "paneTitle": tab["title"],
        "sessionId": tab["sessionId"],
        "working": tab["working"],
        "movedFromId": moved_from or "",
        "movedFromTitle": _step_title(store, moved_from),
    }


def _enrich_snapshot(
    store: OutcomeStore,
    snap: Dict[str, Any],
    *,
    fast: bool = False,
) -> Dict[str, Any]:
    wt_reg = WorktreeRegistry(default_registry_path())
    sess_reg = SessionRegistry(default_sessions_path())
    all_sessions = sess_reg.all()
    pane_owners = sess_reg.pane_owners(all_sessions)

    skip_tern = fast or os.environ.get("OUTCOMES_SKIP_TERN", "").strip() in ("1", "true", "yes")
    skip_tether = fast or os.environ.get("OUTCOMES_SKIP_TETHER", "").strip() in ("1", "true", "yes")

    live_panes = {} if skip_tern else inspect_tern_panes(timeout=1.0)
    tether_st = (
        {"online": False, "url": "", "here": local_peer_name(), "swarm": [], "chats": [], "error": None}
        if skip_tether
        else TetherClient(timeout=0.6).status(timeout=0.6)
    )
    here = tether_st.get("here") or local_peer_name()

    for n in snap["nodes"]:
        oid = n["id"]
        cps = store.list_checkpoints(oid, limit=5)
        sess_state = resolve_session_state(
            oid,
            session_entries=all_sessions.get(oid, []),
            checkpoints=cps,
            live_panes=live_panes,
            worktree_paths=wt_reg.outcome_paths(oid),
            tether_chats=tether_st.get("chats"),
            pane_owners=pane_owners,
        )
        n["session"] = sess_state
        n["peer"] = sess_state.get("peer") or here

    snap["here"] = here
    snap["tetherOnline"] = bool(tether_st.get("online", False))
    snap["tetherUrl"] = tether_st.get("url") or ""
    snap["swarmPeers"] = tether_st.get("swarm") or []
    return snap


def _step_printer(as_json: bool):
    """One plain line per step as it happens; on stderr when stdout carries the JSON report."""
    if as_json:
        return lambda line: print(line, file=sys.stderr, flush=True)
    return lambda line: print(line, flush=True)


def _finish_report(report: Dict[str, Any], as_json: bool) -> int:
    if as_json:
        print(json.dumps(report, indent=2))
    failed = report["failedStep"]
    if failed:
        print(f"Stopped at '{failed['step']}': {failed['detail']}", file=sys.stderr)
        return 1
    return 0


def _continue_tab_cmd(store: OutcomeStore, step_id: str, host: str, *, tern_bin: str,
                      window_key: Optional[str]) -> List[str]:
    """The tern command that opens a tab running `swarm continue STEP --on HOST`: each
    step shows there as it happens, the tab closes by itself when the move worked and
    stays open with the reason when it did not. The tab does not run where the caller
    does, so the interpreter, this file and the store are absolute."""
    return [
        tern_bin,
        "new",
        "tab",
        *_tern_window_args(window_key),
        "--",
        sys.executable,
        str(Path(__file__).resolve()),
        "--store",
        str(store.root),
        "swarm",
        "continue",
        step_id,
        "--on",
        host,
    ]


def _continue_in_tern(store: OutcomeStore, args: argparse.Namespace, as_json: bool) -> int:
    title = store.get_node(args.id)["title"]
    tern_bin = resolve_tern_bin()
    cmd = _continue_tab_cmd(store, args.id, args.host, tern_bin=tern_bin or "tern", window_key=args.window_key)
    payload = {"outcomeId": args.id, "title": title, "host": args.host, "cmd": cmd}
    if args.dry_run:
        print(json.dumps(payload, indent=2))
        return 0
    if not tern_bin:
        raise OutcomeError(
            "Cannot open a Tern tab because `tern` was not found (checked TERN_BIN, PATH, ~/.local/bin/tern)."
        )
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        detail = res.stderr.strip() or res.stdout.strip() or f"exit {res.returncode}"
        raise OutcomeError(f"Could not open a Tern tab to continue '{title}' on {args.host}: {detail}")
    print(json.dumps(payload) if as_json else f"Continuing '{title}' on {args.host} in a new Tern tab")
    return 0


def _ssh_for(host: str) -> SshTransport:
    """The connection to a machine named on the command line. A machine Tern knows is
    reached at the address Tern stores for it (`user@fqdn`), so it needs no ssh config
    entry; any other name is used as given."""
    if "@" not in host:
        for known in list_tern_hosts():
            if known["name"] == host and known["address"]:
                return SshTransport(known["address"])
    return SshTransport(host)


def _sign_in_state(host: str) -> SignInState:
    return SignInState(Path(os.environ.get("OUTCOMES_SIGN_INS", "~/.outcomes/sign-in")).expanduser(), host)


# How long a command a person watches waits for their approvals before it carries
# on. The sign-ins keep waiting in the background either way.
_WATCHED_WAIT = 180.0


def _sign_ins(transport, ctx, emit, *, targets: Sequence[str] = (), wait: Optional[float] = None) -> Tuple[str, str]:
    """The sign-in step: have the machine sign in by itself to what it lacks, say what
    a person has to approve (`ask:` lines with the links), and report.

    The sign-ins run in a process of their own, so this never waits on a person it
    cannot reach. Run by an agent it returns as soon as the asks are known, for the
    agent to pass them on in its reply; a later `swarm sign-in HOST` says how they
    went. At a terminal the person is reading the lines, so it waits a while for them."""
    host = ctx.host
    state = _sign_in_state(host)
    resumed = state.running()
    if not resumed and not state.over():
        needed, have = needed_sign_ins(transport, ctx, providers=targets)
        if not needed:
            state.clear()
            return "skipped", have
        state.begin(needed)
        helper = subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "swarm", "sign-in", host, "--run"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
        )
        state.set_pid(helper.pid)
    if wait is None:
        wait = _WATCHED_WAIT if sys.stdout.isatty() and not resumed else 0.0
    if resumed and wait:
        state.wait(state.over, wait)
    state.wait(state.settled, 60)
    asks = state.open_asks()
    for ask in asks:
        emit(f"ask: {ask.line()}")
    if asks and wait and not resumed:
        answered = waiting_on_user(f"Approve {len(asks)} sign-in{'s' if len(asks) != 1 else ''} for {host}: links in this tab")
        try:
            state.wait(state.over, wait)
        finally:
            answered()
    if state.over() or not state.running():
        results = state.results()
        state.clear()
        if not results:
            return "skipped", f"warning: the sign-ins for {host} stopped before they could ask; run `outcomes swarm sign-in {host}`"
        return summary(host, results)
    waiting = ", ".join(NAMES.get(ask.id, ask.id) for ask in state.open_asks())
    return "asked", (f"{host} waits for you to approve {waiting} at the links above, and carries on meanwhile; "
                     f"`outcomes swarm sign-in {host}` says how it went")


def _sign_in_cmd(args: argparse.Namespace) -> int:
    """`outcomes swarm sign-in HOST [WHAT ...] [--answer WHAT=TEXT]`: begin what the
    machine lacks, or pass an answer on and say how the ones under way went."""
    state = _sign_in_state(args.host)
    transport = _ssh_for(args.host)
    ctx = HostContext(host=args.host)
    if args.run:  # the process the sign-ins live in; started by `_sign_ins`
        state.set_pid(os.getpid())
        run_sign_ins(transport, ctx, state.needed(), announce=state.announce, pasted=state.pasted, finished=state.finished)
        return 0
    for item in args.answer or []:
        what, given, text = item.partition("=")
        if not given or not text.strip():
            raise OutcomeError(f"--answer takes WHAT=TEXT, for example --answer {what or 'openai-codex'}=THE_ADDRESS")
        if not state.running():
            raise OutcomeError(f"No sign-in is under way for {args.host}. Run `outcomes swarm sign-in {args.host}` for new links.")
        state.answer(what, text)
    wait = args.wait if args.wait is not None else (90.0 if args.answer else None)
    status, detail = _sign_ins(transport, ctx, _step_printer(False), targets=args.targets, wait=wait)
    print(f"sign-in: {status} - {detail}", flush=True)
    return 1 if detail.startswith("warning:") else 0


def _continue_cmd(store: OutcomeStore, args: argparse.Namespace) -> int:
    as_json = args.json or args.cmd_json
    if args.tern:
        return _continue_in_tern(store, args, as_json)
    report = continue_on(
        store,
        args.id,
        args.host,
        _ssh_for(args.host),
        source_repo=REPO_ROOT,
        worktrees=WorktreeRegistry(default_registry_path()),
        sessions=SessionRegistry(default_sessions_path()),
        phone_keys=paired_phone_keys(),
        sign_in=lambda transport, ctx: _sign_ins(transport, ctx, _step_printer(as_json)),
        join_trees=args.join,
        dry_run=args.dry_run,
        emit=_step_printer(as_json),
    )
    return _finish_report(report, as_json)


def _step_agent(store: OutcomeStore, outcome_id: str) -> Dict[str, Any]:
    """The agent working on a step now, as `resolve_session_state` sees it through Tern."""
    sess_reg = SessionRegistry(default_sessions_path())
    return resolve_session_state(
        outcome_id,
        session_entries=sess_reg.for_outcome(outcome_id),
        checkpoints=[],
        live_panes=inspect_tern_panes(),
        worktree_paths=WorktreeRegistry(default_registry_path()).outcome_paths(outcome_id),
        pane_owners=sess_reg.pane_owners(),
    )


def _stage_target(node: Dict[str, Any]) -> Tuple[str, str]:
    """Use the selected conversation, not a shell or the first worker that polls."""
    panes = inspect_tern_panes()
    owners = _worker_owners(panes)
    assignment = node.get("assignment") or {}
    selected = assignment.get("paneId")
    if selected and owners.get(selected) == node["id"]:
        sid = panes[selected]["sessionId"]
        expected = assignment.get("takenBy") or assignment.get("sessionId")
        if not expected or sid == expected:
            return selected, sid
    if selected and flow.pending_assignment(node):
        raise OutcomeError("The selected agent is no longer available. Select an agent again.")
    workers = [pid for pid, oid in owners.items() if oid == node["id"]]
    if not workers:
        raise OutcomeError(flow.NO_AGENT)
    if len(workers) != 1:
        raise OutcomeError("Several agents are on this step. Use /next in the one you want or select an agent first.")
    return workers[0], panes[workers[0]]["sessionId"]


def _ask_cmd(store: OutcomeStore, args: argparse.Namespace) -> int:
    """`outcomes next STEP` and `outcomes wrap-up STEP`: ask the step's agent to run something.

    Nothing is written when no agent is working on the step. `--here` is the agent itself
    asking (the `/next` chat command), which needs no lookup of who is working.
    """
    node = store.get_node(args.id)
    if args.cmd == "wrap-up" and args.close:
        return _wrap_up_close(store, node, args.json)
    if args.cmd == "next":
        if node["status"] in ("done", "archived") or node["disposition"] in ("candidate", "deferred", "rejected"):
            raise OutcomeError("Open or accept this step before asking an agent to run a stage.")
        pane, session = (args.pane_id, args.session_id) if args.here else _stage_target(node)
        res = flow.request_next(store, args.id, source=args.source, stage=args.stage, pane_id=pane, session_id=session,
                                autopilot=False if args.source == "tern" and args.stage else None)
        if not res["requested"]:
            raise OutcomeError(res["message"])
        said = (
            f"Queued {flow.stage_words(res['stage'])}. Waiting for the agent to pick it up."
            if res["created"]
            else "Already queued. The agent has not picked it up yet."
        )
    else:
        if not args.here and not _step_agent(store, args.id)["hasLivePane"]:
            raise OutcomeError(flow.NO_AGENT)
        res = flow.request_wrap_up(store, args.id, source=args.source)
        said = (
            f"Asked the agent to wrap up \u201c{node['title']}\u201d."
            if res["created"]
            else "That is already asked. The agent has not picked it up yet."
        )
    print(json.dumps({**res, "message": said}) if args.json else said)
    return 0


def _wrap_up_close(store: OutcomeStore, node: Dict[str, Any], as_json: bool) -> int:
    """`outcomes wrap-up STEP --close`: close the step's agent tab once the wrap-up is done.

    Says what it did, and when not why: the pane asks again later. The tab is closed only
    when `flow.may_close_tab` says so (done, nothing uncommitted, the agent idle).
    """
    outcome_id = node["id"]
    dirty = dirty_worktrees_for_outcome(WorktreeRegistry(default_registry_path()), outcome_id)
    agent = _step_agent(store, outcome_id)
    ok, reason = flow.may_close_tab(node, dirty, working=bool(agent["working"]))
    out: Dict[str, Any] = {
        "outcomeId": outcome_id, "title": node["title"], "closed": False, "reason": reason,
        "dirty": dirty, "final": False,
    }
    if ok and not agent["hasLivePane"]:
        store.finish_request(outcome_id)
        out.update(reason="No agent tab is open.", final=True)
    elif ok:
        tern_bin = resolve_tern_bin()
        if not tern_bin:
            raise OutcomeError("Cannot close the agent's tab because `tern` was not found.")
        res = subprocess.run(
            [tern_bin, "close", str(agent["livePaneId"]), "--window", agent["liveWindowKey"] or ""],
            capture_output=True, text=True, check=False,
        )
        if res.returncode != 0:
            raise OutcomeError(f"Could not close the agent's tab: {(res.stderr or res.stdout).strip() or res.returncode}")
        store.finish_request(outcome_id)
        out.update(closed=True, final=True)
    print(json.dumps(out) if as_json else (f"Closed the agent's tab for \u201c{node['title']}\u201d." if out["closed"] else out["reason"]))
    return 0


def _wake_workers_at(store: OutcomeStore, deadline: float) -> None:
    """Wake idle revision watchers without holding the agent's synchronous CLI call.
    Only the store can release work; a late wake after Pause cannot dispatch it."""
    subprocess.Popen(
        [sys.executable, "-c",
         "import os,sys,time; time.sleep(max(0,float(sys.argv[1])-time.time())); os.utime(sys.argv[2])",
         str(deadline), str(store.root / ".revision")],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
    )


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(prog="outcomes", description="Headless Outcome S&T tree CLI")
    parser.add_argument("--store", help="Path to Git-backed Outcome Store (default: the tree of the repository you are in)")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    sub = parser.add_subparsers(dest="cmd")

    p_install = sub.add_parser(
        "install",
        help="Install Outcomes from this checkout: the omp plugin, the Tern pane, ~/.local/bin/outcomes, and skills",
    )
    p_install.add_argument(
        "--skip-tern",
        action="store_true",
        help="Skip linking the Tern pane (used when already installed via `tern plugin install`)",
    )
    p_project = sub.add_parser("project", help="The outcomes of the repository you are in: where they are kept, start keeping them, push and pull them")
    project_sub = p_project.add_subparsers(dest="project_cmd")
    project_sub.add_parser("status", help="Say where this repository's outcomes are kept (the default)")
    p_pinit = project_sub.add_parser("init", help=f"Keep this repository's outcomes at {TREE_REF}, outside code branches")
    p_pinit.add_argument("--adopt", action="store_true", help="Move this computer's own tree into this repository, history included")
    p_pwhere = project_sub.add_parser("where", help="Print the path of the tree that work in a folder uses")
    p_pwhere.add_argument("path", nargs="?", default=".")
    p_pwhere.add_argument("--beside", default="", metavar="PANE", help="Prefer the folder of the agent sharing a tab with this Tern pane")
    p_ppush = project_sub.add_parser("push", help="Merge in what the repository's remote has of the outcomes, then push them")
    p_ppush.add_argument("--preview", action="store_true", help="Print the text a push would newly show to readers, and push nothing")
    p_ppush.add_argument("--publish", action="store_true", help="Allow the first push to a remote that has no outcomes yet")
    p_ppush.add_argument("--replace-history", action="store_true",
                         help="Leave only the current outcomes on the remote, without their earlier versions")
    project_sub.add_parser("pull", help="Merge in what the repository's remote has of the outcomes")
    p_list = sub.add_parser("list", help="List S&T steps")
    p_list.add_argument("--all", action="store_true", help="Include archived steps")
    p_list.add_argument("--fast", action="store_true", help="Skip live Tern/Tether probes")

    p_detail = sub.add_parser("detail", help="Show one S&T step with ancestor spine, children, notes, and pack")
    p_detail.add_argument("id")

    p_add = sub.add_parser("add", help="Create a root or nested S&T step")
    p_add.add_argument("title")
    p_add.add_argument("--parent", default=None)
    p_add.add_argument("--strategy", default="")
    p_add.add_argument("--tactic", default="")
    p_add.add_argument("--disposition", default="provisional")
    p_add.add_argument("--necessity", default="")
    p_add.add_argument("--pa", "--tactic-justification", dest="pa", default="", help="Tactic justification / parallel assumption")
    p_add.add_argument("--sufficiency", default="", help="How child steps collectively cover this step's strategy")
    p_add.add_argument("--invalidation", default="")
    p_add.add_argument(
        "--repo",
        action="append",
        default=[],
        help="Repo spec name[:origin[:role[:localPath]]]; role is primary or reach; repeatable",
    )
    p_add.add_argument("--cap", action="append", default=[], help="Hardware capability tag")
    p_add.add_argument("--concept", action="append", default=[], help="Linked wm3 concept key")
    p_add.add_argument("--expected-revision", type=int, default=None)

    p_edit = sub.add_parser("edit", help="Edit S&T fields on any step at any depth")
    p_edit.add_argument("id")
    p_edit.add_argument("--title", default=None)
    p_edit.add_argument("--parent", default=None, help="Move the step, with everything below it, under this step (\"\" makes it top-level)")
    p_edit.add_argument("--strategy", default=None)
    p_edit.add_argument("--tactic", default=None)
    p_edit.add_argument("--necessity", default=None)
    p_edit.add_argument("--pa", "--tactic-justification", dest="pa", default=None)
    p_edit.add_argument("--sufficiency", default=None)
    p_edit.add_argument("--invalidation", default=None)
    p_edit.add_argument("--status", default=None)
    p_edit.add_argument("--disposition", default=None)
    p_edit.add_argument(
        "--concept", action="append", default=None,
        help="wm3 concept key this step is about; repeat for more, replaces the list (\"\" clears it)",
    )
    p_edit.add_argument(
        "--repo",
        action="append",
        default=None,
        help="Replace the step's repos: name[:origin[:role[:localPath]]]; repeatable",
    )
    p_edit.add_argument("--expected-revision", type=int, default=None)

    p_steer = sub.add_parser("steer", help="Fast stance-explicit capture/steer/split/pause")
    p_steer.add_argument("id")
    p_steer.add_argument("stance", choices=["note", "hypothesize", "steer", "split", "pause", "interrupt"])
    p_steer.add_argument("text", nargs="?", default="")
    p_steer.add_argument("--source", default="pc-plugin")
    p_steer.add_argument("--answer", action="store_true", help="Also resolve the current question (steer only)")
    p_steer.add_argument("--expected-revision", type=int, default=None)

    p_promote = sub.add_parser("promote", help="Update S&T fields or promote disposition")
    p_promote.add_argument("id")
    p_promote.add_argument("--title", default=None)
    p_promote.add_argument("--disposition", default=None)
    p_promote.add_argument("--status", default=None)
    p_promote.add_argument("--strategy", default=None)
    p_promote.add_argument("--tactic", default=None)
    p_promote.add_argument("--necessity", default=None)
    p_promote.add_argument("--pa", "--tactic-justification", dest="pa", default=None)
    p_promote.add_argument("--sufficiency", default=None)
    p_promote.add_argument("--group", default=None)
    p_promote.add_argument("--invalidation", default=None)
    p_promote.add_argument("--expected-revision", type=int, default=None)

    p_suf = sub.add_parser("sufficiency", help="Record a collective sufficiency group for child steps")
    p_suf.add_argument("parent_id")
    p_suf.add_argument("group_id")
    p_suf.add_argument("children", nargs="+")
    p_suf.add_argument("--claim", required=True)
    p_suf.add_argument("--mode", default="all_required")
    p_suf.add_argument("--gap", default="")
    p_suf.add_argument("--expected-revision", type=int, default=None)

    p_cp = sub.add_parser("checkpoint", help="Record an append-only boundary checkpoint")
    p_cp.add_argument("id")
    p_cp.add_argument("--session-id", required=True)
    p_cp.add_argument("--host-id", default=default_host_id())
    p_cp.add_argument("--pane-id", default=os.environ.get("TERN_PANE", ""))
    p_cp.add_argument("--oh-stage", default="")
    p_cp.add_argument("--cwd", default=os.getcwd())
    p_cp.add_argument("--repo", default="")
    p_cp.add_argument("--branch", default="")
    p_cp.add_argument("--head", default="")
    p_cp.add_argument("--dirty", action="store_true")
    p_cp.add_argument("--decision", default="")
    p_cp.add_argument("--blocker", default="")
    p_cp.add_argument("--keep-blocker", action="store_true", help="With no --blocker, keep the question the last checkpoint left open")
    p_cp.add_argument("--next", dest="next_step", default="")
    p_cp.add_argument("--surface", default="pc-omp-plugin")

    p_srec = sub.add_parser("session-record", help="Bind a live Tern pane or omp session ID to a step")
    p_srec.add_argument("id")
    p_srec.add_argument("--session-id", default="")
    p_srec.add_argument("--pane-id", default=os.environ.get("TERN_PANE", ""))
    p_srec.add_argument("--cwd", default=os.getcwd())
    p_srec.add_argument("--tether-chat-id", default="")
    p_srec.add_argument("--peer", default="")

    p_pack = sub.add_parser("pack", help="Print compiled Context Pack markdown")
    p_pack.add_argument("id")

    p_record = sub.add_parser("record", help="Print one document with a step's whole story: its reasoning, notes, challenges, checkpoints, sub-steps and the .oh notes of its agents")
    p_record.add_argument("id")
    p_record.add_argument("--write", action="store_true", help="Write it to ~/.cache/outcomes/records/ID.md (outside the tree) and print only that path")

    p_hyd = sub.add_parser("hydrate", help="Hydrate outcome worktrees")
    p_hyd.add_argument("id")
    p_hyd.add_argument("--backend", default="git-worktree", choices=["git-worktree", "ovnfs"])
    p_hyd.add_argument("--run-cmds", action="store_true")

    p_launch = sub.add_parser("launch", help="Open existing or start new omp session for an S&T step")
    p_launch.add_argument("id")
    p_launch.add_argument("--mode", choices=["auto", "open", "new"], default="auto")
    p_launch.add_argument("--open", dest="open_existing", action="store_true", help="Open existing live pane or saved session")
    p_launch.add_argument("--new", dest="force_new", action="store_true", help="Always start a fresh omp session")
    p_launch.add_argument("--dry-run", action="store_true")
    p_launch.add_argument("--tern", action="store_true", help="Open or focus the session inside Tern")
    p_launch.add_argument(
        "--window",
        dest="window_key",
        default=None,
        help='Tern window key to open or focus in (the window that asked; "" is the first window)',
    )
    p_launch.add_argument(
        "--session-name",
        default=None,
        help="With --tern: open the agent in a new Tern session of this name instead of a tab",
    )

    def add_continue_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("id")
        p.add_argument("--on", dest="host", required=True, help="[user@]HOST[:PORT] as your ssh knows it")
        p.add_argument("--join", action="store_true", help="Combine this tree with the one that machine started on its own")
        p.add_argument("--dry-run", action="store_true", help="Print the steps it would take; change nothing")
        p.add_argument("--json", dest="cmd_json", action="store_true", help="Print the report as JSON")
        p.add_argument("--tern", action="store_true", help="Run it in a new Tern tab that shows each step as it happens")
        p.add_argument(
            "--window",
            dest="window_key",
            default=None,
            help='With --tern: Tern window key to open the tab in (the window that asked; "" is the first window)',
        )

    add_continue_args(sub.add_parser("continue", help="Short for `swarm continue`: keep going on a step on another machine"))

    p_stage = sub.add_parser("stage", help="Set or advance a step's Open Horizons workflow stage (aim -> ... -> ship)")
    p_stage.add_argument("id")
    p_stage.add_argument("stage", choices=[*OH_STAGE_ORDER, "next"])
    p_stage.add_argument("--expected-revision", type=int, default=None)

    p_next = sub.add_parser("next", help="Ask the assigned agent to run the next stage or a specific skill")
    p_next.add_argument("id")
    p_next.add_argument("--stage", choices=OH_STAGE_ORDER, default="", help="Run exactly this stage, even if already current")
    p_next.add_argument("--pane-id", default="")
    p_next.add_argument("--session-id", default="")
    p_next.add_argument("--here", action="store_true", help="The agent on the step is the one asking (no lookup of who is working)")
    p_next.add_argument("--source", default="cli", help="Who asked, for the record")
    p_wrap = sub.add_parser("wrap-up", help="Ask the agent working on a step to note what was learned, push the work and mark the step done")
    p_wrap.add_argument("id")
    p_wrap.add_argument("--here", action="store_true", help="The agent on the step is the one asking (no lookup of who is working)")
    p_wrap.add_argument("--source", default="cli", help="Who asked, for the record")
    p_wrap.add_argument("--close", action="store_true", help="Close the step's agent tab once it is done with nothing uncommitted (the pane asks this)")
    p_auto = sub.add_parser("autopilot", help="Let a step's agent run each stage after the one before, stopping where you are needed")
    p_auto.add_argument("id")
    p_auto.add_argument("state", choices=["on", "off", "play"], help="play starts the workflow now; on arms it for the next request")
    p_due = sub.add_parser("due", help="What the agent on a step is to be told now (used by the omp plugin); it counts as taken")
    p_due.add_argument("id")
    p_due.add_argument("--turn-end", action="store_true", help="A turn just ended: autopilot may ask for the next stage")
    p_due.add_argument("--session-id", default="")
    p_due.add_argument("--pane-id", default="")
    p_due.add_argument("--accept-assignment", action="store_true", help="This extension can report an assignment reply")
    p_reply = sub.add_parser("assignment-reply", help="Report the result of the selected agent's acknowledgement turn")
    p_reply.add_argument("id")
    p_reply.add_argument("assignment_id")
    p_reply.add_argument("--session-id", required=True)
    p_reply.add_argument("--failed", action="store_true")

    p_adv = sub.add_parser("adversarial", help="Run or record adversarial dissent / alignment review at any OH stage")
    p_adv.add_argument("id")
    p_adv.add_argument("kind", choices=list(OH_ADVERSARIAL_KINDS))
    adv_target = p_adv.add_mutually_exclusive_group()
    adv_target.add_argument("--tern", action="store_true", help="Open an omp session in Tern seeded with the adversarial skill")
    adv_target.add_argument("--worker", nargs=2, metavar=("PANE", "SESSION"), help="Run the check in this existing conversation")
    p_adv.add_argument("--window", dest="window_key", default=None, help="Tern window key to open the tab in")
    p_adv.add_argument("--dry-run", action="store_true")
    p_adv.add_argument("--verdict", default="launched")
    p_adv.add_argument("--summary", default="")
    p_adv.add_argument("--expected-revision", type=int, default=None)

    p_arch = sub.add_parser("archive", help="Archive or complete a step (dirty-worktree gated)")
    p_arch.add_argument("id")
    p_arch.add_argument("--status", default="archived", choices=["archived", "done"])
    p_arch.add_argument("--force", action="store_true")
    p_arch.add_argument("--expected-revision", type=int, default=None)

    p_tabs = sub.add_parser("agent-tabs", help="List the agent tabs open in a Tern window that a step could use")
    p_tabs.add_argument("id")
    p_tabs.add_argument(
        "--window",
        dest="window_key",
        default=None,
        help='Tern window key to look in (the window that asked; "" is the first window)',
    )

    p_stabs = sub.add_parser("step-tabs", help="List the open agent tabs serving a step or the steps under it, by repo")
    p_stabs.add_argument("id")
    p_stabs.add_argument("--window", dest="window_key", default=None, help='Tern window key to look in ("" is the first window)')

    sub.add_parser("workers", help="Show live registered workers and whether they are working")
    sub.add_parser("worker-scope", help="Identify the shared tree for a read-only worker check")
    sub.add_parser("worker-observation", help="Check this host's registered workers for a scope on stdin")
    p_worker = sub.add_parser("focus-worker", help="Focus an exact existing worker without moving or starting it")
    p_worker.add_argument("id")
    p_worker.add_argument("pane_id")
    p_worker.add_argument("session_id")

    p_attach = sub.add_parser("attach", help="Hand an agent tab that is already open to a step")
    p_attach.add_argument("id")
    p_attach.add_argument("--pane-id", required=True, help="Tern pane the agent runs in (see `agent-tabs`)")

    p_show = sub.add_parser("showing", help="The step open in the user's Outcomes pane: what they mean by \"this one\"")
    p_show.add_argument("pane_id", nargs="?", default=os.environ.get("TERN_PANE", ""),
                        help="The asking agent's own Tern pane (default: $TERN_PANE); the Outcomes pane nearest to it is read")
    p_mpane = sub.add_parser("match-pane", help="Resolve the step a Tern pane's agent serves")
    p_mpane.add_argument("pane_id", nargs="?", default=os.environ.get("TERN_PANE", ""))
    p_mpane.add_argument("--session-id", default="", help="The conversation asking: a step an earlier one in this tab served is not its step")

    p_srel = sub.add_parser("session-release", help="Take a tab away from the earlier conversations recorded in it")
    p_srel.add_argument("pane_id")
    p_srel.add_argument("--session-id", required=True, help="The conversation running there now")

    p_match = sub.add_parser("match-cwd", help="Resolve bound outcome id for a cwd (orphan detection)")
    p_match.add_argument("cwd", nargs="?", default=os.getcwd())

    p_disp = sub.add_parser("dispatch-plan", help="Plan local vs Tailnet SSH execution for capability tags")
    p_disp.add_argument("id")
    p_disp.add_argument("remote_cmd")
    p_disp.add_argument("--local-cap", action="append", default=[])
    p_disp.add_argument("--fallback", default=None)

    p_swarm = sub.add_parser("swarm", help="Your machines: list them, add one, continue a step on one, pair a phone")
    swarm_sub = p_swarm.add_subparsers(dest="swarm_cmd")
    swarm_sub.add_parser("peers", help="List Tether Swarm peers and the machines Tern knows")
    swarm_sub.add_parser("machines", help="List the machines a step can continue on: ready ones, then your other computers")
    p_sw_add = swarm_sub.add_parser("add", help="Make a machine your ssh reaches ready to continue steps on")
    p_sw_add.add_argument("host", help="[user@]HOST[:PORT] as your ssh knows it")
    p_sw_add.add_argument("--dry-run", action="store_true", help="Print the steps it would take; change nothing")
    p_sw_add.add_argument("--json", dest="cmd_json", action="store_true", help="Print the report as JSON")
    add_continue_args(swarm_sub.add_parser("continue", help="Keep going on a step on another machine: add it, then move the step there"))
    p_sw_signin = swarm_sub.add_parser("sign-in", help="Have a machine sign in by itself to what this computer uses (omp's providers, GitHub) and say which links to open to approve; nothing is copied")
    p_sw_signin.add_argument("host", help="[user@]HOST[:PORT] as your ssh knows it")
    p_sw_signin.add_argument("targets", nargs="*", metavar="WHAT", help="Only these providers (default: everything this computer is signed in to and the machine is not)")
    p_sw_signin.add_argument("--answer", action="append", metavar="WHAT=TEXT", help="Pass on what a sign-in's last page gave you: its address, or the code it showed")
    p_sw_signin.add_argument("--wait", type=float, metavar="SECONDS", help="Wait this long for the approvals before reporting")
    p_sw_signin.add_argument("--run", action="store_true", help=argparse.SUPPRESS)
    p_sw_pair = swarm_sub.add_parser("pair", help="Show a code that pairs a phone with a machine (works once, for 10 minutes)")
    p_sw_pair.add_argument("host", help="[user@]HOST[:PORT] as your ssh knows it")
    p_sw_move = swarm_sub.add_parser("move", help="Move an outcome's Tether chat to another Swarm peer")
    p_sw_move.add_argument("id")
    p_sw_move.add_argument("to", help="Target Tether Swarm peer name")
    p_sw_move.add_argument("--chat-id", default="", help="Explicit Tether chat ID (auto-creates if omitted)")

    args = parser.parse_args(argv)
    if args.store is None:
        try:
            args.store = str(store_for(Path.cwd()))
        except ProjectError as exc:
            if args.cmd not in _NEEDS_NO_TREE:
                print(f"error: {exc}", file=sys.stderr)
                return 1
            args.store = str(machine_store_dir().resolve())
    elif not args.store:
        # A pane whose folder has no tree. "" would otherwise mean the current directory.
        print("error: This folder has no outcomes tree.", file=sys.stderr)
        return 1
    # Observation must not initialize a missing store or registry.
    if args.cmd in ("worker-scope", "worker-observation"):
        from outcomes_core.observation import observe_workers, worker_scope

        root = Path(args.store).expanduser().resolve()
        if args.cmd == "worker-scope":
            result = worker_scope(root)
        else:
            result = observe_workers(root, default_sessions_path(), sys.stdin.read(262145))
        print(json.dumps(result))
        return 0

    store = OutcomeStore(args.store)

    try:
        if args.cmd is None or args.cmd == "list":
            include_all = bool(getattr(args, "all", False))
            fast = bool(getattr(args, "fast", False))
            snap = store.snapshot(include_archived=include_all)
            _enrich_snapshot(store, snap, fast=fast)
            if args.json:
                snap["now"] = time.time()
                if not fast:
                    snap["copyProblem"] = store.save_copy()
                print(json.dumps(snap, indent=2))
            else:
                print("\n".join(_format_tree_lines(snap)))
            return 0

        if args.cmd == "detail":
            view = store.step_view(args.id, include_archived=False)
            payload = {
                "revision": view["revision"],
                "outcome": view["node"],
                "ancestors": view["ancestors"],
                "children": view["children"],
                "sufficiencyGroups": view["sufficiencyGroups"],
                "pack": store.read_pack(args.id),
            }
            print(json.dumps(payload, indent=2) if args.json else payload["pack"])
            return 0

        if args.cmd == "add":
            repos = _parse_repo_specs(args.repo)
            res = store.create_outcome(
                args.title,
                parent_id=args.parent,
                strategy=args.strategy,
                tactic=args.tactic,
                disposition=args.disposition,
                necessity=args.necessity,
                parallel_assumption=args.pa,
                sufficiency=args.sufficiency,
                invalidation_signal=args.invalidation,
                repos=repos,
                capability_tags=args.cap,
                concept_refs=args.concept,
                expected_revision=args.expected_revision,
            )
            res["tree"] = str(store.root)
            print(json.dumps(res, indent=2) if args.json
                  else f"Created {res['outcome']['id']} in the tree at {store.root} (rev {res['revision']})")
            return 0

        if args.cmd == "edit":
            res = store.edit_step(
                args.id,
                title=args.title,
                strategy=args.strategy,
                tactic=args.tactic,
                necessity=args.necessity,
                tactic_justification=args.pa,
                sufficiency=args.sufficiency,
                invalidation_signal=args.invalidation,
                status=args.status,
                disposition=args.disposition,
                repos=None if args.repo is None else _parse_repo_specs(args.repo),
                concept_refs=args.concept,
                parent_id=args.parent,
                expected_revision=args.expected_revision,
            )
            print(json.dumps(res, indent=2) if args.json else f"Edited {args.id} (rev {res['revision']})")
            return 0

        if args.cmd == "steer":
            res = store.capture_or_steer(
                args.id,
                args.stance,
                args.text,
                source=args.source,
                answer=args.answer,
                expected_revision=args.expected_revision,
            )
            print(json.dumps(res, indent=2) if args.json else f"Recorded {args.stance} on {args.id} (rev {res['revision']})")
            return 0

        if args.cmd == "promote":
            res = store.promote_or_update(
                args.id,
                title=args.title,
                disposition=args.disposition,
                status=args.status,
                strategy=args.strategy,
                tactic=args.tactic,
                necessity=args.necessity,
                parallel_assumption=args.pa,
                sufficiency=args.sufficiency,
                sufficiency_group=args.group,
                invalidation_signal=args.invalidation,
                expected_revision=args.expected_revision,
            )
            print(json.dumps(res, indent=2) if args.json else f"Updated {args.id} (rev {res['revision']})")
            return 0

        if args.cmd == "sufficiency":
            res = store.set_sufficiency_group(
                args.parent_id,
                args.group_id,
                args.children,
                args.claim,
                mode=args.mode,
                known_gap=args.gap,
                expected_revision=args.expected_revision,
            )
            print(json.dumps(res, indent=2) if args.json else f"Updated sufficiency {args.parent_id}/{args.group_id}")
            return 0

        if args.cmd in ("checkpoint", "session-record", "due"):
            sess_reg = SessionRegistry(default_sessions_path())
            if not _pane_session_matches(sess_reg, args.pane_id, args.session_id):
                if args.json:
                    print(json.dumps({"due": False} if args.cmd == "due" else {"recorded": False}))
                return 0

        if args.cmd == "checkpoint":
            res = store.record_checkpoint(
                args.id,
                session_id=args.session_id,
                host_id=args.host_id,
                oh_stage=args.oh_stage,
                cwd=args.cwd,
                repo=args.repo,
                branch=args.branch,
                head=args.head,
                dirty=args.dirty,
                last_decision=args.decision,
                open_blocker=args.blocker,
                keep_blocker=args.keep_blocker,
                next_step=args.next_step,
                surface=args.surface,
            )
            # A checkpoint never moves a tab between steps; only binding or attaching does.
            if sess_reg.pane_owners().get(args.pane_id, args.id) == args.id:
                sess_reg.record(
                    args.id,
                    pane_id=args.pane_id or None,
                    session_id=args.session_id or None,
                    cwd=args.cwd,
                    host_id=args.host_id,
                    store=store.root,
                )
            print(json.dumps(res, indent=2) if args.json else f"Checkpoint {res['checkpoint']['id']} (rev {res['revision']})")
            return 0

        if args.cmd == "session-record":
            store.get_node(args.id)
            entry = sess_reg.record(
                args.id,
                pane_id=args.pane_id or None,
                session_id=args.session_id or None,
                cwd=args.cwd,
                tether_chat_id=args.tether_chat_id or None,
                peer=args.peer or None,
                exclusive=True,
                store=store.root,
            )
            print(json.dumps(entry, indent=2) if args.json else f"Recorded session for {args.id}")
            return 0

        if args.cmd == "pack":
            pack = store.read_pack(args.id)
            earlier = earlier_decisions(store, args.id)
            print(f"{pack.rstrip()}\n\n{earlier}\n" if earlier else pack, end="")
            return 0

        if args.cmd == "record":
            folders = [e.get("cwd") for e in SessionRegistry(default_sessions_path()).for_outcome(args.id)]
            folders += WorktreeRegistry(default_registry_path()).outcome_paths(args.id)
            markdown = step_record.render_record(store, args.id, step_record.session_note_files(folders))
            earlier = earlier_decisions(store, args.id, hint=False)
            if earlier:
                markdown = f"{markdown.rstrip()}\n\n{earlier}\n"
            path = str(step_record.write_record(store, args.id, markdown)) if args.write else None
            if args.json:
                print(json.dumps({"path": path, "markdown": markdown}, indent=2))
            elif path:
                print(path)
            else:
                print(markdown, end="")
            return 0

        if args.cmd == "project":
            try:
                return _project_cmd(args)
            except ProjectError as exc:
                raise OutcomeError(str(exc)) from exc

        if args.cmd == "install":
            steps = install(
                REPO_ROOT,
                run=run_local,
                omp_bin=resolve_omp_bin(),
                tern_bin=resolve_tern_bin(),
                skip_tern=bool(getattr(args, "skip_tern", False)),
            )
            for name, status, detail in steps:
                print(f"{name}: {status} - {detail}")
            return 1 if any(status == "failed" for _, status, _ in steps) else 0

        if args.cmd == "hydrate":
            node = store.get_node(args.id)
            reg = WorktreeRegistry(default_registry_path())
            res = hydrate_outcome(
                node,
                registry=reg,
                worktrees_root=default_worktrees_root(),
                repos_root=default_repos_root(),
                backend=args.backend,
                run_hydrate_cmds=args.run_cmds,
                allow_empty_repos=True,
            )
            payload = {
                "outcomeId": res.outcome_id,
                "primaryPath": str(res.primary_path),
                "reachPaths": {k: str(v) for k, v in res.reach_paths.items()},
                "skillsLinked": res.skills_linked,
                "warnings": res.preflight_warnings,
            }
            print(json.dumps(payload, indent=2) if args.json else str(res.primary_path))
            return 0

        if args.cmd == "launch":
            mode = "new" if args.force_new else ("open" if args.open_existing else args.mode)
            return _launch_omp(
                store,
                args.id,
                mode=mode,
                dry_run=args.dry_run,
                in_tern=args.tern,
                emit_json=args.json,
                window_key=args.window_key,
                session_name=args.session_name,
            )

        if args.cmd == "continue":
            return _continue_cmd(store, args)

        if args.cmd == "stage":
            res = store.set_oh_stage(
                args.id,
                args.stage,
                expected_revision=args.expected_revision,
            )
            # An agent that starts building a step is working on it: bind its tab, so the
            # tree marks the step and the session's checkpoints go there.
            agent_pane = os.environ.get("TERN_PANE", "").strip()
            bound = None
            if res["ohStage"] == "execute" and agent_pane:
                try:
                    bound = _attach_agent_tab(store, args.id, agent_pane, acknowledge=False)
                except OutcomeError:
                    pass  # a shell, or Tern cannot be read: the stage is set all the same
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                print(f"{args.id} -> stage:{res['ohStage']} (rev {res['revision']})")
                if bound:
                    print(f"This agent now works on {bound['title']}")
            return 0

        if args.cmd in ("next", "wrap-up"):
            return _ask_cmd(store, args)

        if args.cmd == "autopilot":
            if args.state == "play":
                with store.exclusive():
                    pane, session = _stage_target(store.get_node(args.id))
                    run = flow.play(store, args.id, pane_id=pane, session_id=session)
                said = f"Autopilot on. Queued {flow.stage_words(run['stage'])}."
                print(json.dumps({**run, "autopilot": True, "message": said}) if args.json else said)
                return 0
            res = store.set_autopilot(args.id, args.state == "on")
            title = res["outcome"]["title"]
            said = (
                f"Autopilot is on for \u201c{title}\u201d. After each stage the agent records, it runs the next one, "
                "and stops where you are needed. It never ships by itself."
                if args.state == "on"
                else f"Autopilot is off for \u201c{title}\u201d."
            )
            print(json.dumps({"autopilot": args.state == "on", "message": said}) if args.json else said)
            return 0

        if args.cmd == "assignment-reply":
            recorded = store.finish_assignment(args.id, assignment_id=args.assignment_id,
                                               session_id=args.session_id, success=not args.failed)
            if args.json:
                print(json.dumps({"recorded": recorded}))
            return 0

        if args.cmd == "due":
            store.get_node(args.id)
            owner = sess_reg.pane_owners().get(args.pane_id.strip()) if args.pane_id else None
            if owner and owner != args.id:
                res = {"due": False}
            else:
                res = flow.due(store, args.id, turn_end=args.turn_end, taken_by=args.session_id,
                               pane_id=args.pane_id, accept_assignment=args.accept_assignment)
                if "wakeAt" in res:
                    _wake_workers_at(store, res["wakeAt"])
            if args.json:
                print(json.dumps(res))
            elif res["due"]:
                print(res["text"])
            return 0

        if args.cmd == "adversarial":
            node = store.get_node(args.id)
            pack_path = store.root / "packs" / args.id / "general.md"
            store.read_pack(args.id)
            if args.worker:
                pane, session = args.worker
                # Attached sessions need not have a CLI on PATH or run in this project.
                record = shlex.join([sys.executable, str(Path(__file__).resolve()), "--store", str(store.root.resolve()),
                                     "adversarial", args.id, args.kind])
                text = (
                    f"Read skill://{args.kind} and run it in this conversation for step {args.id} "
                    f"at its current stage. Read the context pack at {pack_path}. "
                    "Do not advance the stage or start other work. Record your verdict with this command, "
                    f"substituting your actual verdict and summary:\n{record} --verdict 'VERDICT' --summary 'SUMMARY'"
                )
                if args.dry_run:
                    print(json.dumps({"outcomeId": args.id, "kind": args.kind, "prompt": text,
                                      "paneId": pane, "sessionId": session}))
                    return 0
                with store.exclusive():
                    _live_worker(args.id, pane, session)
                    queued = store.request_run(args.id, kind=args.kind, text=text, source="tern",
                                               pane_id=pane, session_id=session, autopilot=False)
                said = f"Queued {args.kind} in the selected session."
                print(json.dumps({"requestId": queued["request"]["id"], "message": said}) if args.json else said)
                return 0
            prompt = _adversarial_prompt(node, args.kind, pack_path)
            if args.dry_run:
                prep = _prepare_launch(store, args.id, mode="new", skip_tern_inspect=True)
                cmd = _build_omp_cmd(prep["ompBin"], prep["cwd"], initial_prompt=prompt)
                print(json.dumps({
                    "outcomeId": args.id,
                    "kind": args.kind,
                    "ohStage": node.get("ohStage") or "aim",
                    "cwd": prep["cwd"],
                    "pack": str(pack_path),
                    "prompt": prompt,
                    "cmd": cmd,
                }, indent=2))
                return 0
            rec = store.record_adversarial_check(
                args.id,
                args.kind,
                verdict=args.verdict,
                summary=args.summary,
                expected_revision=args.expected_revision,
            )
            if args.tern:
                prep = _prepare_launch(store, args.id, mode="new", skip_tern_inspect=True)
                omp_bin = prep["ompBin"]
                if not (os.path.isabs(omp_bin) and os.access(omp_bin, os.X_OK)):
                    omp_bin = resolve_omp_bin(strict=True)
                tern_bin = prep["ternBin"]
                if not tern_bin:
                    raise OutcomeError("Cannot open Tern tab because `tern` binary was not found.")
                cmd = _build_omp_cmd(omp_bin, prep["cwd"], initial_prompt=prompt)
                env_args = [f"{k}={v}" for k, v in prep["env"].items()]
                tern_cmd = [
                    tern_bin,
                    "new",
                    "tab",
                    *_tern_window_args(args.window_key),
                    "--json",
                    "--cwd",
                    prep["cwd"],
                    "--",
                    "env",
                    *env_args,
                    *cmd,
                ]
                res = subprocess.run(tern_cmd, capture_output=True, text=True, check=False)
                if res.returncode != 0:
                    detail = res.stderr.strip() or res.stdout.strip() or f"exit {res.returncode}"
                    raise OutcomeError(f"Could not open adversarial {args.kind} tab: {detail}")
                pane_id = _extract_tern_pane_id(res.stdout)
                print(json.dumps({
                    "outcomeId": args.id,
                    "kind": args.kind,
                    "ohStage": rec["check"]["stage"],
                    "paneId": pane_id,
                    "revision": rec["revision"],
                    "check": rec["check"],
                }))
                return 0
            print(json.dumps(rec, indent=2) if args.json else f"Recorded {args.kind} on {args.id} @ {rec['check']['stage']} (rev {rec['revision']})")
            return 0

        if args.cmd == "archive":
            reg = WorktreeRegistry(default_registry_path())
            res = store.archive_outcome(
                args.id,
                status=args.status,
                dirty_checker=lambda oid: dirty_worktrees_for_outcome(reg, oid),
                force=args.force,
                expected_revision=args.expected_revision,
            )
            print(json.dumps(res, indent=2) if args.json else f"{args.status} {args.id} (rev {res['revision']})")
            return 0

        if args.cmd == "workers":
            workers = _workers()
            if args.json:
                print(json.dumps({"workers": workers, "helpers": _helper_activity(store)}))
            else:
                for oid, bound in workers.items():
                    for worker in bound:
                        print(f"{oid}\t{worker['paneId']}\t{'working' if worker['working'] else 'open'}")
            return 0

        if args.cmd == "focus-worker":
            store.get_node(args.id)
            _focus_worker(args.id, args.pane_id, args.session_id)
            return 0

        if args.cmd == "step-tabs":
            payload = _step_tabs(store, args.id, args.window_key)
            if args.json:
                print(json.dumps(payload, indent=2))
            else:
                for g in payload["repos"]:
                    print(g["repo"] or "(no repo)")
                    for st in g["steps"]:
                        print(f"  {st['title']}")
                        for t in st["tabs"]:
                            print(f"    {t['title'] or 'tab ' + str(t['tab'])}  [{t['paneId']}]")
            return 0

        if args.cmd == "agent-tabs":
            payload = _agent_tabs(store, args.id, args.window_key)
            if args.json:
                print(json.dumps(payload, indent=2))
            else:
                for t in payload["agentTabs"]:
                    on = f"  (now on {t['outcomeTitle']})" if t["outcomeTitle"] else ""
                    print(f"{t['paneId']}  {t['title'] or 'tab ' + str(t['tab'])}{on}")
            return 0

        if args.cmd == "attach":
            payload = _attach_agent_tab(store, args.id, args.pane_id.strip(), acknowledge=True)
            print(
                json.dumps(payload, indent=2)
                if args.json
                else f"{payload['paneTitle'] or 'The agent in that tab'} now works on {payload['title']}"
            )
            return 0

        if args.cmd == "showing":
            shown = step_showing(inspect_tern_panes(), store.list_nodes(include_archived=True), args.pane_id.strip())
            steps = [{"id": n["id"], "title": n.get("title"), "status": n.get("status"), "stage": n.get("ohStage")}
                     for n in shown["steps"]]
            if args.json:
                print(json.dumps({"where": shown["where"], "paneId": shown["paneId"], "steps": steps}))
                return 0 if len(steps) == 1 else 1
            place = {"beside": "the Outcomes pane beside this agent", "window": "the Outcomes pane in this window",
                     "elsewhere": "an Outcomes pane in another window"}.get(shown["where"])
            if place is None:
                print("No Outcomes pane is open in Tern, so there is no step to call \"this one\".", file=sys.stderr)
                return 1
            if not steps:
                print(f"{place[0].upper()}{place[1:]} is not open on a step.", file=sys.stderr)
                return 1
            for step in steps:
                print(f"{step['id']}\t{step['title']}\t{step['status']}, {step['stage']}")
            if len(steps) > 1:
                print(f"{place[0].upper()}{place[1:]} is open on a title that {len(steps)} steps share; ask which.", file=sys.stderr)
                return 1
            print(f"open in {place}", file=sys.stderr)
            return 0

        if args.cmd == "match-pane":
            oid, tree = SessionRegistry(default_sessions_path()).conversation_step(args.pane_id.strip(), args.session_id.strip())
            print(json.dumps({"outcomeId": oid, "store": tree}) if args.json else (oid or ""))
            return 0

        if args.cmd == "session-release":
            SessionRegistry(default_sessions_path()).release_pane(args.pane_id.strip(), args.session_id.strip())
            return 0

        if args.cmd == "match-cwd":
            reg = WorktreeRegistry(default_registry_path())
            oid = reg.match_outcome_for_cwd(args.cwd)
            print(json.dumps({"outcomeId": oid}) if args.json else (oid or ""))
            return 0

        if args.cmd == "dispatch-plan":
            node = store.get_node(args.id)
            hosts = discover_hosts(default_hosts_config())
            plan = build_dispatch_plan(
                node.get("capabilityTags", []),
                args.remote_cmd,
                hosts,
                local_capabilities=args.local_cap,
                fallback_cmd=args.fallback,
            )
            payload = {
                "mode": plan.mode,
                "requiredTags": plan.required_tags,
                "host": plan.host.name if plan.host else None,
                "command": plan.command,
                "note": plan.note,
            }
            print(json.dumps(payload, indent=2) if args.json else f"[{plan.mode}] {plan.note}")
            return 0

        if args.cmd == "swarm":
            if args.swarm_cmd == "continue":
                return _continue_cmd(store, args)
            if args.swarm_cmd == "add":
                as_json = args.json or args.cmd_json
                report = add_host(args.host, _ssh_for(args.host), source_repo=REPO_ROOT,
                                  phone_keys=paired_phone_keys(),
                                  sign_in=lambda transport, ctx: _sign_ins(transport, ctx, _step_printer(as_json)),
                                  dry_run=args.dry_run, emit=_step_printer(as_json))
                return _finish_report(report, as_json)
            if args.swarm_cmd == "sign-in":
                return _sign_in_cmd(args)
            if args.swarm_cmd == "pair":
                return pair_phone(_ssh_for(args.host))
            if args.swarm_cmd == "machines":
                machines = list_machines()
                if args.json:
                    print(json.dumps({"machines": machines}, indent=2))
                    return 0
                for m in machines:
                    state = "ready" if m["state"] == "ready" else "new, set up on first use"
                    reach = {True: "online", False: "offline", None: ""}[m["online"]]
                    print(f"{m['name']:28s} {state:25s} {reach:8s} {m['os'] or ''}".rstrip())
                return 0
            client = TetherClient()
            if args.swarm_cmd == "peers" or args.swarm_cmd is None:
                info = client.list_peers()
                tern_hosts = list_tern_hosts()
                if args.json:
                    print(json.dumps({**info, "ternHosts": tern_hosts}, indent=2))
                    return 0
                if not info["online"]:
                    print(f"Tether offline ({info['url']}). Local sessions still work; start wm3/tether for Swarm peers.")
                elif not info["peers"]:
                    print(f"Tether online at {info['url']} (here: {info['here']}), no remote Swarm peers configured.")
                else:
                    for p in info["peers"]:
                        name = p.get("name") or "?"
                        addr = p.get("address") or ""
                        port = p.get("port") or ""
                        print(f"{name:28s} {addr}:{port}")
                if tern_hosts:
                    print("Machines Tern knows:")
                    for h in tern_hosts:
                        print(f"{h['name'] or h['address']:28s} {h['address']}")
                return 0

            if args.swarm_cmd == "move":
                node = store.get_node(args.id)
                st = client.status(timeout=2.0)
                if not st["online"]:
                    raise OutcomeError(
                        f"Tether is offline at {st['url']}. Start wm3/tether or set WMMM_TETHER before moving a session."
                    )
                sess_reg = SessionRegistry(default_sessions_path())
                chat_id = (args.chat_id or "").strip()
                if not chat_id:
                    for entry in sess_reg.for_outcome(args.id):
                        if entry.get("tetherChatId"):
                            chat_id = str(entry["tetherChatId"])
                            break
                if not chat_id:
                    # Start a Tether chat scoped to this step's folder so the move carries real context
                    prep = _prepare_launch(store, args.id, mode="new", skip_tern_inspect=True)
                    chat = client.start_chat(node["title"], folder=prep["cwd"])
                    chat_id = str(chat["id"])
                moved = client.move_chat(chat_id, args.to)
                sess_reg.record(args.id, tether_chat_id=chat_id, peer=args.to)
                if args.json:
                    print(json.dumps({"outcomeId": args.id, **moved}, indent=2))
                else:
                    print(f"Queued Tether Swarm move for '{node['title']}' (chat {chat_id}) -> {args.to}")
                return 0

    except (OutcomeError, HydrationError, TetherError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
