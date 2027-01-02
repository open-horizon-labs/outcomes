#!/usr/bin/env python3
"""Headless Outcome CLI (JSON & text) for scripts, the Tern plugin, and the omp plugin.

Interactive UI lives natively in Tern (`tern-plugin/`, Luau block) and inside `omp`
(`omp-extension/`, `@oh-my-pi/pi-tui` JSX overlay & widget) — never in a curses app.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from outcomes_core import (  # noqa: E402
    HydrationError,
    OutcomeError,
    OutcomeStore,
    SessionRegistry,
    TetherClient,
    WorktreeRegistry,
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
    inspect_tern_activity,
    is_omp_plugin_linked,
)
from outcomes_core import chat_workflow  # noqa: E402
from outcomes_core import flow  # noqa: E402
from outcomes_core import machines  # noqa: E402
from outcomes_core import readers  # noqa: E402
from outcomes_core import stateofplay  # noqa: E402
from outcomes_core.store import unrecorded_repos  # noqa: E402
from outcomes_core import record as step_record  # noqa: E402
from outcomes_core import refs as step_refs  # noqa: E402
from outcomes_core.hydration import OUTCOMES_PANE_PROGRAM  # noqa: E402
from outcomes_core.memory import earlier_decisions  # noqa: E402
from outcomes_core.install import install, run_local  # noqa: E402
from outcomes_core.copies import saved_copy  # noqa: E402
from outcomes_core.project import TREE_REF, ProjectError, adopt_machine_store, project_store, repository_id  # noqa: E402
from outcomes_core.project import preview as preview_project  # noqa: E402
from outcomes_core.project import share as share_project  # noqa: E402
from outcomes_core.project import start as start_project  # noqa: E402
from outcomes_core.tether_client import (  # noqa: E402
    ASK_FOR_TETHER, GET_TETHER, NOT_SET_UP, WHY_TETHER, local_peer_name, tether_enabled,
)
from outcomes_core.store import OH_ADVERSARIAL_KINDS, OH_STAGE_ORDER, ValidationError, _ID_RE, age_of, state_of_play_lines  # noqa: E402


def machine_store_dir() -> Path:
    """The tree this machine shares with the user's other machines. Kept as written, not
    resolved: it may be a link to the tree of the project that took it over."""
    return Path("~/.outcomes/store").expanduser()


def private_store_dir() -> Path:
    """The tree for work in no project: this machine's own, unless a project took that
    over. Then it is a separate one, because a project's tree can be public."""
    machine = machine_store_dir()
    return machine.with_name("private") if (machine / ".git").is_file() else machine


# Commands that work in a repository without a tree: they find or set up trees.
_NEEDS_NO_TREE = {"project", "install", "match-cwd", "match-pane", "session-release", "showing"}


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


def _is_computer_tree(path: Path) -> bool:
    """Whether the resolved tree at `path` is the one this computer's workers report to."""
    return path == Path(os.environ.get("OUTCOMES_STORE") or machine_store_dir()).expanduser().resolve()


def _folder_of(store: Path) -> str:
    """A folder from which `store_for` finds `store` again: the main checkout of its
    repository, else the tree itself, else the home folder, which finds the private tree.
    The tree's own path when none does, as for one only `--store` names."""
    common = Path(repository_id(store))
    checkout = [common.parent] if common.name == ".git" else []
    for folder in (*checkout, store, Path.home()):
        try:
            if store_for(folder) == store:
                return str(folder)
        except ProjectError:
            pass
    return str(store)


def _chat_links(chat_id: str, named: Optional[str]) -> Dict[str, Any]:
    """Every tree known here with its steps that point at a chat; changes nothing.

    `--store`, else OUTCOMES_STORE, names the only tree to ask. A tree that cannot be
    read fails the lookup, which would otherwise pass for one with no link."""
    ref = step_refs.normalise(f"chat:{chat_id}")
    bound_tree, bound_step, _ = chat_workflow.binding(SessionRegistry(default_sessions_path()), chat_id)
    if named is None:
        named = os.environ.get("OUTCOMES_STORE") or None
    if named is None:
        known = [*sorted(Path("~/.outcomes/projects").expanduser().glob("*")), machine_store_dir(), private_store_dir()]
        paths = [p for p in dict.fromkeys(k.resolve() for k in known) if (p / ".revision").is_file()]
    elif named:
        paths = [Path(named).expanduser().resolve()]
    else:
        raise ValidationError("This folder has no outcomes tree.")
    trees = []
    for path in paths:
        try:
            steps = step_refs.steps_for(OutcomeStore(path, initialize=False), ref)
            steps = [{"id": n["id"], "title": n.get("title", ""), "status": n.get("status", ""),
                      "stage": n.get("ohStage") or ""} for n in steps]
        except (OutcomeError, OSError, ValueError) as e:
            raise OutcomeError(f"Could not read the outcomes in {path}: {e}") from e
        computer = _is_computer_tree(path)
        name = "this computer" if computer and path.parent.name != "projects" else path.name
        trees.append({"key": hashlib.sha256(str(path).encode()).hexdigest(), "name": name, "path": str(path),
                      "folder": _folder_of(path), "computer": computer, "repository": path.parent.name == "projects",
                      "boundStep": bound_step if str(path) == bound_tree else "", "steps": steps})
    return {"trees": trees}


def _beside(pane_id: str) -> Tuple[Optional[Path], str]:
    """A plain block has no launch context. Use only a unique same-tab conversation."""
    panes = inspect_tern_panes()
    mine = panes.get(pane_id)
    if not mine or mine.get("tabNumber") is None:
        return None, ""
    place = ("windowKey", "ternSession", "tabNumber")
    near = [p for p in panes.values() if p is not mine and p.get("live") and p.get("cwd")
            and p.get("program") != OUTCOMES_PANE_PROGRAM and all(p.get(k) == mine.get(k) for k in place)]
    agents = [p for p in near if p.get("sessionId")]
    folders = {repository_id(Path(p["cwd"])) or p["cwd"]: Path(p["cwd"]) for p in agents or near}
    folder = next(iter(folders.values())) if len(folders) == 1 else None
    return folder, agents[0]["sessionId"] if len(agents) == 1 else ""


def _bound_step(session: str) -> Tuple[Optional[Path], Optional[str]]:
    # Window pane IDs can be host-tagged or reused. The host's session registry
    # identifies the actual conversation, including after it changes worktrees.
    if not session:
        return None, None
    step, tree = SessionRegistry(default_sessions_path()).conversation_step("", session)
    if not step:
        return None, None
    tree = tree or _match_step(step, None)
    if not tree or not Path(tree).is_absolute():
        return None, None
    path = Path(tree).resolve()
    override = os.environ.get("OUTCOMES_STORE")
    if override and path != Path(override).expanduser().resolve():
        return None, None
    try:
        node = OutcomeStore(path, initialize=False).get_node(step)
    except OutcomeError:
        return None, None
    if node.get("id") != step or node.get("status") == "archived":
        return None, None
    return path, step


def _project_cmd(args: argparse.Namespace) -> int:
    """`outcomes project [status|init|push|pull]`: the outcomes of the repository this is run in."""
    here = Path.cwd()
    action = args.project_cmd or "status"
    if action == "where":
        nearby, session = _beside(args.beside) if args.beside else (None, args.session_id)
        folder = nearby or Path(args.path).expanduser().resolve()
        bound, step = _bound_step(session)
        path = bound or store_for(folder)
        if args.json:
            result = {"path": str(path), "folder": _folder_of(path) if bound else str(folder),
                      "computer": _is_computer_tree(path),
                      "name": path.name if path.parent.name == "projects" or path.name == "private" else ""}
            if step:
                result["outcomeId"] = step
            print(json.dumps(result))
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


def _match_step(step: str, preferred: Optional[str]) -> str:
    """A helper's cwd and inherited pane need not belong to its assignment.
    Only an unambiguous local step is evidence. Do not open or initialize a tree.
    """
    if not _ID_RE.fullmatch(step):
        return ""
    machine = machine_store_dir()
    roots = [machine, private_store_dir(), *(machine.parent / "projects").glob("*")]
    named = preferred or os.environ.get("OUTCOMES_STORE")
    if named:
        roots.append(Path(named).expanduser())
    found = ""
    for root in roots:
        node = root / "nodes" / f"{step}.json"
        if not node.is_file() or not (root / ".revision").is_file():
            continue
        path = str(root.resolve())
        if found:
            if path != found:
                return ""
            continue
        try:
            if json.loads(node.read_bytes())["id"] != step:
                return ""
        except (OSError, KeyError, TypeError, ValueError):
            return ""
        found = path
    return found


def default_registry_path() -> Path:
    return Path(os.environ.get("OUTCOMES_REGISTRY", "~/.outcomes/worktrees.json")).expanduser().resolve()


def default_sessions_path() -> Path:
    return Path(os.environ.get("OUTCOMES_SESSIONS", "~/.outcomes/sessions.json")).expanduser().resolve()


def default_worktrees_root() -> Path:
    return Path(os.environ.get("OUTCOMES_WORKTREES", "~/.outcomes/worktrees")).expanduser().resolve()


def default_repos_root() -> Path:
    return Path(os.environ.get("OUTCOMES_REPOS_ROOT", str(REPO_ROOT.parent))).expanduser().resolve()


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


_CHECK_INTENT = {
    "simulate": (
        "Play out the current proposal or change through concrete handoffs, timing, partial knowledge, "
        "retries, and scale to see what becomes possible or breaks before committing."
    ),
    "dissent": (
        "Seek independent contrary evidence before this choice feels settled. Separate what holds from "
        "what would make us reconsider, and name the evidence or test that decides."
    ),
    "review": (
        "Check the actual change against the step's goal and ancestor lineage, including guarantees it "
        "misses and legitimate choices its own rules rule out."
    ),
    "salvage": (
        "Rescue useful work, evidence, and confirmed boundaries from this attempt without letting a "
        "failed framing stay in charge, and separate what survives from what to drop or restart."
    ),
}


def _adversarial_prompt(node: Dict[str, Any], kind: str, pack_path: Path) -> str:
    stage = node.get("ohStage") or "aim"
    title = node.get("title") or node["id"]
    intent = _CHECK_INTENT.get(kind, "Evaluate this step with the skill and report what changes the decision.")
    return (
        f"/skill:{kind} Run {kind} on S&T step '{title}' ({node['id']}) "
        f"currently at stage '{stage}'. Read its Context Pack at {pack_path} first. {intent}"
    )


def _step_checkouts() -> Dict[str, Any]:
    """Where `take` and a launch find and keep a step's checkouts."""
    return {"registry": WorktreeRegistry(default_registry_path()), "worktrees_root": default_worktrees_root()}


def _step_pack(store: OutcomeStore, outcome_id: str) -> str:
    """The context pack with what only this computer knows: whether its code is where the
    state of play says, and what is in the way of getting it there."""
    pack = store.read_pack(outcome_id)
    checkouts = _step_checkouts()
    node = store.get_node(outcome_id)
    line = stateofplay.code_line(node, **checkouts)
    if line:
        pack = pack.replace("## State of play\n", f"## State of play\n{line}\n", 1)
    # Looked at now, so that what has been sorted out is no longer listed. A repository with no
    # checkout at all matters to the agent this step was opened for, not to someone reading.
    problems = stateofplay.check(store, node, repos_root=default_repos_root(), fetch=False,
                                 everything=os.environ.get("OUTCOMES_ACTIVE_ID") == outcome_id, **checkouts)
    if problems:
        said = "\n".join(f"- {p}" for p in problems)
        pack = f"## This computer is not ready for the step\nSort these out before relying on the code:\n{said}\n\n{pack}"
    return pack


def _state_cmd(args: argparse.Namespace, store: OutcomeStore) -> int:
    """`outcomes state STEP [--stands TEXT --next TEXT] [--blocker TEXT]`."""
    notes: List[str] = []
    if args.stands is None and args.next_step is None and args.blocker is None:
        state = store.get_node(args.id).get("stateOfPlay")
    else:
        if args.stands is None and args.next_step is None:
            state = stateofplay.set_blocker(store, args.id, args.blocker, args.expected_revision)
        else:
            state, notes = stateofplay.record(store, args.id, stands=args.stands or "", next_step=args.next_step or "",
                                              blocker=args.blocker or "", expected_revision=args.expected_revision,
                                              **_step_checkouts())
        if (store.root / ".git").is_file():
            notes.append("`outcomes project push` sends this to the project's remote.")
    if args.json:
        print(json.dumps({"outcomeId": args.id, "stateOfPlay": state, "notes": notes}, indent=2))
    else:
        print("\n".join(state_of_play_lines(state) if state else ["No state of play is recorded for this step."]))
        for note in notes:
            print(note)
    return 0


def _take_cmd(args: argparse.Namespace, store: Optional[OutcomeStore] = None) -> int:
    """`outcomes take STEP [--origin URL]`; `store` is the folder's tree, unused with `--origin`."""
    checkouts = {**_step_checkouts(), "repos_root": default_repos_root()}
    if args.check:
        node = store.get_node(args.id)
        problems = stateofplay.check(store, node, **checkouts)
        missing = unrecorded_repos(node)
        if args.json:
            result = {"ok": not problems, "problems": problems}
            if missing:
                result["unrecorded"] = missing
            print(json.dumps(result, indent=2))
        else:
            if problems:
                print("\n".join(f"- {p}" for p in problems))
            elif not missing:
                print("Nothing is in the way of taking the step.")
            if missing:
                print(f"No recorded commit: {', '.join(missing)}. Confirm revisions before resuming a handoff.")
        return 3 if problems else 0
    if args.origin:
        result, notes = stateofplay.take_from(args.origin, args.id, cwd=Path.cwd(),
                                              store_dir=Path(args.store) if args.store else None, **checkouts)
    else:
        result, notes = stateofplay.take(store, args.id, **checkouts)
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print("This computer is ready for the step." if result["ok"] else "This computer is not ready for the step:")
        for problem in result["problems"]:
            print(f"- {problem}")
        for repo in result["repos"]:
            if repo["path"] and repo["state"] in ("ready", "ahead"):
                past = ", with more work after the recorded commit" if repo["state"] == "ahead" else ""
                on = f" on {repo['branch']}" if repo["branch"] else ""
                at = f" at {repo['commit'][:12]}" if repo["commit"] else ""
                print(f"{repo['name']}: {repo['path']}{on}{at}{past}")
        for note in notes:
            print(note)
        if result["tree"] == "local-only":
            print("These outcomes are kept only on this computer.")
    return 0 if result["ok"] else 3


class _NotReady(Exception):
    def __init__(self, result: Dict[str, Any]) -> None:
        super().__init__("not ready")
        self.result = result


def _prepare_step(store: OutcomeStore, outcome_id: str, *, anyway: bool = False) -> List[str]:
    """What happens before anything is opened on a step: `take`. Returns the lines to say,
    and raises `_NotReady` when something is in the way, unless `anyway`."""
    result, notes = stateofplay.take(store, outcome_id, repos_root=default_repos_root(), **_step_checkouts())
    if not result["ok"] and not anyway:
        raise _NotReady(result)
    return result["problems"] + notes


def _say_not_ready(result: Dict[str, Any], emit_json: bool, hint: str = "") -> int:
    if emit_json:
        print(json.dumps(result))
    said = "\n".join(f"- {p}" for p in result["problems"])
    print(f"Nothing was opened. This computer is not ready for the step:\n{said}{hint}", file=sys.stderr)
    return 3


def _machine_line(machine: Dict[str, Any]) -> str:
    work = f"work on {machine['model']}" if machine.get("model") else "the work"
    said = [f"{machine['name']}{' (this computer)' if machine['here'] else ''}:",
            f"can take {work}." if machine["canTake"] else f"cannot take {work}."]
    if machine["reason"]:
        said.append(machine["reason"])
    if "workerVia" in machine:
        said.append(f"Work-only via {machine['workerVia']}.")
        return " ".join(said)
    if machine["reachable"]:
        signed, left = machine["signedIn"], machine["remaining"]
        if signed is None:
            said.append("Which providers are signed in is not known.")
        elif signed:
            said.append("Signed in to " + ", ".join(
                f"{p} ({left[p]:.0%} left)" if p in left else f"{p} (quota not known)" for p in signed) + ".")
        working = machine["working"]
        said.append(f"Chats working: {'not known' if working is None else working}.")
        if machine["restartPending"] is None:
            said.append("Whether a restart is waiting is not known.")
    return " ".join(said)


def _machines_cmd(args: argparse.Namespace) -> int:
    """`outcomes machines [NAME [--model PROVIDER/ID] | --names]`."""
    if args.model is not None and not args.name:
        print("error: name one computer with machines MACHINE --model PROVIDER/ID", file=sys.stderr)
        return 1
    if args.names:
        names = machines.other_names()
        print(json.dumps(names) if args.json else "\n".join(names))
        return 0
    listed = [machines.machine(args.name, args.model)] if args.name else machines.machines()
    if args.json:
        print(json.dumps(listed, indent=2))
    else:
        print("\n".join([*map(_machine_line, listed), *sorted({m["help"] for m in listed if m.get("help")})]))
    return 0


def _launch_on(args: argparse.Namespace, store: OutcomeStore) -> int:
    """`outcomes launch STEP --on MACHINE`: a new agent on the step, on that computer."""
    if args.mode != "auto" or args.open_existing or args.force_new or args.dry_run or args.anyway or args.tern:
        print("error: --on starts a new agent on another computer; only --model can accompany it.", file=sys.stderr)
        return 1
    result = machines.launch_on(store, args.id, args.on, model=args.model,
                                repos_root=default_repos_root(), **_step_checkouts())
    if args.json:
        print(json.dumps(result, indent=2))
    if result["ok"]:
        if not args.json:
            if result.get("note"):
                print(result["note"])
            print(f"Started a new agent on {result['machine']}, chat {result['chat']}. The step now points at it; "
                  "`outcomes project push` publishes that.")
        return 0
    said = "\n".join(f"- {p}" for p in result["problems"])
    opening = {True: f"A chat was started ({result['chat']}), but:", False: "No agent was started:",
               None: f"It is not known whether an agent was started on {result['machine']}:"}[result["started"]]
    print(f"{opening}\n{said}", file=sys.stderr)
    return 3


def _add_machine_parsers(sub: Any, launch: argparse.ArgumentParser) -> None:
    launch.add_argument("--on", metavar="MACHINE",
                        help="Start a new agent on this one of your computers (see `outcomes machines`)")
    launch.add_argument("--model", metavar="PROVIDER/ID",
                        help="With --on, require this exact Tether model before sending the step")
    listing = sub.add_parser("machines", help="Your computers as Tether lists them, and whether each could take work now")
    listing.add_argument("--model", metavar="PROVIDER/ID",
                         help="Check this exact model on the named computer without starting an agent")
    which = listing.add_mutually_exclusive_group()
    which.add_argument("name", nargs="?", help="Ask only this one of your other computers")
    which.add_argument("--names", action="store_true", help="Only name your other computers, without asking them")


def _prepare_launch(
    store: OutcomeStore,
    outcome_id: str,
    *,
    mode: str = "auto",
    skip_tern_inspect: bool = False,
    prepare: Optional[Callable[[], List[str]]] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """`prepare` runs before the checkouts are made, and only when an agent is about to
    start; what it returns joins the warnings. A `dry_run` changes no checkout: it names
    the folder the agent would start in."""
    node = store.get_node(outcome_id)
    pack_path = store.root / "packs" / outcome_id / "general.md"
    wt_reg = WorktreeRegistry(default_registry_path())
    sess_reg = SessionRegistry(default_sessions_path())

    skip_tern = skip_tern_inspect or os.environ.get("OUTCOMES_SKIP_TERN", "").strip() in ("1", "true", "yes")
    live_panes = {} if skip_tern else inspect_tern_panes()
    checkpoints = store.list_checkpoints(outcome_id, limit=8)
    session_state = resolve_session_state(
        outcome_id,
        session_entries=sess_reg.for_outcome(outcome_id, store=store.root),
        checkpoints=checkpoints,
        live_panes=live_panes,
        pane_owners=sess_reg.pane_owners(store=store.root, panes=live_panes),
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

    warnings: List[str] = []
    if prepare and effective_mode != "focus_pane":
        warnings.extend(prepare())
        node = store.get_node(outcome_id)  # the remote may have had a newer one
    if node.get("repos") and dry_run:
        repo = next((r for r in node["repos"] if r.get("role") == "primary"), node["repos"][0])
        cwd = (stateofplay.checkout_of(wt_reg, default_worktrees_root(), outcome_id, repo["name"])
               or default_worktrees_root() / outcome_id / repo["name"])
    elif node.get("repos"):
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
            warnings.append(f"{exc} No repository of this step is checked out here, so the agent starts in the "
                            f"fallback folder {cwd}.")
    else:
        cwd = default_workspace_dir(default_repos_root())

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
    anyway: bool = False,
) -> int:
    try:
        prepare = None if dry_run else lambda: _prepare_step(store, outcome_id, anyway=anyway)
        info = _prepare_launch(store, outcome_id, mode=mode, prepare=prepare, dry_run=dry_run)
    except _NotReady as exc:
        return _say_not_ready(exc.result, emit_json or in_tern,
                              f"\n`outcomes launch {outcome_id} --anyway` starts an agent regardless.")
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

    sess_reg.record(outcome_id, session_id=info.get("sessionId"), cwd=info["cwd"], store=store.root)
    return subprocess.call(info["cmd"], cwd=info["cwd"], env={**os.environ, **info["env"]})


def _pane_session_matches(registry: SessionRegistry, pane: str, session: str) -> bool:
    """Helpers can inherit TERN_PANE and report a UI. A different session id
    is a real replacement only if Tern now shows that conversation in the tab."""
    if not pane or not session:
        return True
    sessions = registry.all()
    owner = registry.pane_owners(sessions).get(pane)
    recorded = next((e.get("sessionId") for e in sessions.get(owner, []) if e.get("paneId") == pane), None)
    if recorded == session:
        return True
    live = inspect_tern_panes().get(pane)
    # During startup Tern may not have the new session file yet. Never let
    # an inherited pane id supersede a known conversation, even on first bind.
    if not recorded and (not live or not live.get("sessionId")):
        return True
    return bool(live and live["live"] and live.get("sessionId") == session)


def _worker_owners(root: Path, panes: Dict[str, Dict[str, Any]]) -> Dict[str, str]:
    """Only a live pane running the conversation registered in this tree is a worker."""
    owners = SessionRegistry(default_sessions_path()).pane_owners(store=root, panes=panes)
    return {pid: oid for pid, oid in owners.items()
            if oid and _ID_RE.fullmatch(oid) and (root / "nodes" / f"{oid}.json").is_file()}


def _workers(root: Path) -> Dict[str, Any]:
    panes, coverage = inspect_tern_activity()
    workers: Dict[str, List[Dict[str, Any]]] = {}
    try:
        owners = _worker_owners(root, panes)
    except HydrationError:
        coverage, owners = "unavailable", {}
    for pane_id, owner in sorted(owners.items()):
        p = panes[pane_id]
        if p["working"] is None:
            coverage = "partial"
        workers.setdefault(owner, []).append({
            "outcomeId": owner,
            "paneId": pane_id,
            "sessionId": p["sessionId"],
            "title": p.get("tabName") or p["title"],
            "tab": p.get("tabNumber"),
            "windowKey": p.get("windowKey") or "",
            "working": p["working"],
        })
    return {"coverage": coverage, "workers": workers, "helpers": _helper_activity(root)}


def _helper_activity(root: Path) -> Dict[str, List[Dict[str, Any]]]:
    """Local child turns, never session bindings. A missed stop must not stay green."""
    directory = Path(str(default_sessions_path()) + ".helpers")
    helpers: Dict[str, List[Dict[str, Any]]] = {}
    if not directory.is_dir():
        return helpers
    now = time.time()
    for file in sorted(directory.glob("*.json")):
        try:
            age = now - file.stat().st_mtime
            record = json.loads(file.read_text(encoding="utf-8"))
            if not isinstance(record, dict) or record.get("store") != str(root):
                continue
            step, name, pid = record.get("step"), record.get("name"), record.get("pid")
            if (not isinstance(step, str) or not _ID_RE.fullmatch(step) or not (root / "nodes" / f"{step}.json").is_file()
                    or not isinstance(name, str) or not name.strip() or type(pid) is not int or pid <= 0):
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


def _live_worker(root: Path, outcome_id: str, pane_id: str, session_id: str) -> Dict[str, Any]:
    panes = inspect_tern_panes()
    if _worker_owners(root, panes).get(pane_id) != outcome_id or panes[pane_id]["sessionId"] != session_id:
        raise OutcomeError("That agent closed or changed steps. Pick a worker that is still open.")
    return panes[pane_id]


def _focus_worker(root: Path, outcome_id: str, pane_id: str, session_id: str) -> None:
    tern_bin = resolve_tern_bin()
    if not tern_bin:
        raise OutcomeError("Tern is unavailable.")
    pane = _live_worker(root, outcome_id, pane_id, session_id)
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
    owners = _worker_owners(store.root, panes)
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
    live_panes = inspect_tern_panes()
    owners = sess_reg.pane_owners(store=store.root, panes=live_panes)
    state = resolve_session_state(
        outcome_id,
        session_entries=sess_reg.for_outcome(outcome_id, store=store.root),
        checkpoints=store.list_checkpoints(outcome_id, limit=8),
        live_panes=live_panes,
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


def _attach_agent_tab(store: OutcomeStore, outcome_id: str, pane_id: str) -> Dict[str, Any]:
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
    owners = sess_reg.pane_owners(store=store.root, panes=panes)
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
            tab["outcomeId"] == outcome_id and assignment.get("paneId") == pane_id
            and (assignment.get("takenBy") or assignment.get("sessionId")) == tab["sessionId"]
            and not assignment.get("failedAt") and not assignment.get("unconfirmedAt")
        )
        sess_reg.record(outcome_id, pane_id=pane_id, session_id=tab["sessionId"], cwd=tab["cwd"],
                        exclusive=True, store=store.root, window_key=pane.get("windowKey"))
        if moved_from and _step_title(store, moved_from):
            store.cancel_assignment(moved_from, pane_id=pane_id)
        if not same_assignment:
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
    sess_reg = SessionRegistry(default_sessions_path())
    all_sessions = sess_reg.all()

    skip_tern = fast or os.environ.get("OUTCOMES_SKIP_TERN", "").strip() in ("1", "true", "yes")
    skip_tether = (
        fast
        or os.environ.get("OUTCOMES_SKIP_TETHER", "").strip() in ("1", "true", "yes")
        or not tether_enabled()
    )

    live_panes = {} if skip_tern else inspect_tern_panes(timeout=1.0)
    pane_owners = sess_reg.pane_owners(all_sessions, store=store.root, panes=live_panes)
    tether_st = (
        {"online": False, "url": "", "here": local_peer_name(), "chats": [], "error": None}
        if skip_tether
        else TetherClient(timeout=0.6).status(timeout=0.6)
    )
    here = tether_st.get("here") or local_peer_name()

    for n in snap["nodes"]:
        oid = n["id"]
        cps = store.list_checkpoints(oid, limit=5)
        sess_state = resolve_session_state(
            oid,
            session_entries=[e for e in all_sessions.get(oid, []) if e.get("store") == str(store.root)],
            checkpoints=cps,
            live_panes=live_panes,
            tether_chats=tether_st.get("chats"),
            pane_owners=pane_owners,
        )
        n["session"] = sess_state
        n["peer"] = sess_state.get("peer") or here

    snap["here"] = here
    snap["tetherOnline"] = bool(tether_st.get("online", False))
    snap["tetherUrl"] = tether_st.get("url") or ""
    # For the pane, which lists no machines without Tether: its lines, none where Tether is set up.
    snap["tetherHelp"] = [] if tether_enabled() else [WHY_TETHER, ASK_FOR_TETHER]
    return snap


def _step_agent(store: OutcomeStore, outcome_id: str) -> Dict[str, Any]:
    """The agent working on a step now, as `resolve_session_state` sees it through Tern."""
    sess_reg = SessionRegistry(default_sessions_path())
    panes = inspect_tern_panes()
    return resolve_session_state(
        outcome_id,
        session_entries=sess_reg.for_outcome(outcome_id, store=store.root),
        checkpoints=[],
        live_panes=panes,
        pane_owners=sess_reg.pane_owners(store=store.root, panes=panes),
    )


def _stage_target(store: OutcomeStore, node: Dict[str, Any]) -> Tuple[str, str]:
    """Use the selected conversation, not a shell or the first worker that polls."""
    panes = inspect_tern_panes()
    owners = _worker_owners(store.root, panes)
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
    """`outcomes next STEP`, `outcomes update STEP` and `outcomes wrap-up STEP`: ask the step's agent to run something.

    Nothing is written when no agent is working on the step. `--here` is the agent itself
    asking (the `/next` chat command), which needs no lookup of who is working.
    """
    node = store.get_node(args.id)
    if args.cmd == "wrap-up" and args.close:
        return _wrap_up_close(store, node, args.json)
    if args.cmd == "next":
        if node["status"] in ("done", "archived") or node["disposition"] in ("candidate", "deferred", "rejected"):
            raise OutcomeError("Open or accept this step before asking an agent to run a stage.")
        pane, session = (args.pane_id, args.session_id) if args.here else _stage_target(store, node)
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
        if args.cmd == "update":
            res = flow.request_update(store, args.id, source=args.source)
            asked = f"Asked the agent to bring the tree up to date with what its session did on \u201c{node['title']}\u201d."
        else:
            res = flow.request_wrap_up(store, args.id, source=args.source)
            asked = f"Asked the agent to wrap up \u201c{node['title']}\u201d."
        said = asked if res["created"] else "That is already asked. The agent has not picked it up yet."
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
    ok, reason = flow.may_close_tab(node, dirty, working=agent["working"] is not False)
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


# -- What a step points at ----------------------------------------------------


def _add_ref_parsers(sub: Any) -> None:
    p_ref = sub.add_parser("ref", help="Point a step at a wm³ concept, a Tether chat or a GitHub issue")
    p_ref.add_argument("id")
    p_ref.add_argument("refs", nargs="*", help="concept:KEY, chat:ID, owner/repo#12, an issue's address, or #12")
    p_ref.add_argument("--remove", nargs="+", action="extend", default=[], metavar="REF", help="Stop pointing at these")
    p_refs = sub.add_parser("refs", help="What a step points at, as each owner says now; or the steps that name one")
    p_refs.add_argument("id", nargs="?")
    p_refs.add_argument("--for", dest="for_ref", metavar="REF", help="List the steps that name this reference")
    p_refs.add_argument("--only", action="append", choices=("concept", "chat", "issue"), help="Ask only these owners")
    p_loose = sub.add_parser("unaligned", help="Chats and open GitHub issues that no step points at")
    p_loose.add_argument("--only", choices=("chat", "issue"), help="Look at chats alone or issues alone")
    p_loose.add_argument("--with-linked", action="store_true",
                         help="In JSON, also show active and waiting chat references in this tree")


def _run_ref(store: OutcomeStore, args: argparse.Namespace) -> int:
    if bool(args.refs) == bool(args.remove):
        raise ValidationError("Name the references to add, or give --remove and the ones to take away.")
    change, named = (step_refs.remove, args.remove) if args.remove else (step_refs.add, args.refs)
    now = change(store, args.id, named)
    if args.json:
        print(json.dumps({"id": args.id, "refs": now}, indent=2))
    else:
        print(f"{args.id} now points at {', '.join(now)}." if now else f"{args.id} now points at nothing.")
    return 0


def _ref_line(entry: Dict[str, Any]) -> str:
    said = f"not read: {entry['error']}" if entry["error"] else entry["state"]
    if entry.get("pull"):
        said = f"pull request, {said}"
    where = f" on {entry['where']}" if entry["where"] else ""
    title = f"  {entry['title']}" if entry["title"] else ""
    return f"- {entry['ref']}  ({said}{where}){title}"


def _run_refs(store: OutcomeStore, args: argparse.Namespace) -> int:
    if bool(args.id) == bool(args.for_ref):
        raise ValidationError("Name one step, or give --for and one reference.")
    if args.for_ref:
        steps = [{"id": n["id"], "title": n["title"], "status": n.get("status")}
                 for n in step_refs.steps_for(store, args.for_ref)]
        if args.json:
            print(json.dumps({"ref": step_refs.normalise(args.for_ref), "steps": steps}, indent=2))
        else:
            print("\n".join(f"- {s['id']}  ({s['status']})  {s['title']}" for s in steps) or "No step names it.")
        return 0
    named = store.get_node(args.id).get("refs") or []
    entries = readers.read([ref for ref in named if not args.only or ref.partition(":")[0] in args.only])
    if args.json:
        print(json.dumps({"refs": entries}, indent=2))
    else:
        lines = list(map(_ref_line, entries))
        if any(NOT_SET_UP in (entry["error"] or "") for entry in entries):
            lines.append(GET_TETHER)
        print("\n".join(lines) or f"{args.id} points at nothing.")
    return 0


def _run_unaligned(store: OutcomeStore, args: argparse.Namespace) -> int:
    found = readers.unaligned(store, default_sessions_path(), args.only, with_linked=args.json and args.with_linked)
    if args.json:
        print(json.dumps(found, indent=2))
        return 0
    coverage = found["coverage"]
    lines: List[str] = []
    for title, entries in (("Chats no step points at:", found["chats"]), ("Open issues no step points at:", found["issues"])):
        if entries:
            lines += [title, *map(_ref_line, entries)]
    missing = [f"- {c['member']} did not answer, so its chats may be missing." for c in coverage["chats"] if not c["answered"]]
    missing += [f"- {r['repo']}: {r['reason']}" for r in coverage["issues"] if r["reason"]]
    if "note" in coverage:
        missing.append(f"- {coverage['note']}")
    if args.only != "issue" and not coverage["chats"]:
        missing.append(f"- Tether is not set up on this computer, so no chats were listed.\n  {GET_TETHER}")
    if missing:
        lines += ["Not everything was read:", *missing]
    print("\n".join(lines) or "Every chat and open issue that was found is pointed at by a step.")
    return 0


def _board_entry(message: dict) -> str:
    source = message["fromStep"]
    if message["sender"]:
        source += f" ({message['sender']})"
    header = f"{message['createdAt']}  {source} → {message['toStep'] or 'whole tree'}  [{message['id']}]"
    if message.get("toWorker"):
        header += f"  for {message['toWorker']}"
    if message["replyTo"]:
        header += f"  reply to {message['replyTo']}"
    if message["expiresAt"]:
        header += f"  expires {message['expiresAt']}"
    return header + "\n  " + message["text"].replace("\n", "\n  ")


def _run_board(args: argparse.Namespace) -> int:
    from outcomes_core import board

    try:
        store = OutcomeStore(args.store, initialize=False)
        if args.sync or args.local:
            from outcomes_core.board_sync import exchange
            if any(value is not None for value in (args.id, args.worker, args.post, args.to, args.to_worker,
                                                    args.reply_to, args.ttl, args.sender)):
                raise ValidationError("Sync the whole board separately from reading or posting.")
            result = exchange(store, enable=args.sync, local=args.local)
            print(json.dumps(result) if args.json else
                  f"Project board: {result['shared']} current shared messages." if result["enabled"] else
                  "Local board only.")
        elif args.post is None:
            if any(value is not None for value in (args.to, args.to_worker, args.reply_to, args.ttl, args.sender)):
                raise ValidationError("--to, --to-worker, --reply-to, --ttl and --sender require --post.")
            messages = board.read(store, args.id, worker=args.worker, cached=args.cached)
            print(json.dumps({"messages": messages}) if args.json else
                  "\n\n".join(map(_board_entry, messages)) or "No current messages.")
        else:
            if args.cached:
                raise ValidationError("--cached is for reading only.")
            if args.id is None:
                raise ValidationError("Give the sending step ID before --post.")
            target = None
            if args.to_worker is not None:
                if not args.to:
                    raise ValidationError("--to-worker needs --to STEP.")
                target = board.recipient(_workers(store.root.resolve()), args.to, args.to_worker)
            message = board.post(store, args.id, args.post, to=args.to, reply_to=args.reply_to,
                                 ttl=args.ttl, sender=args.sender, worker=args.worker, to_worker=target)
            print(json.dumps({"message": message}) if args.json else _board_entry(message))
    except (OutcomeError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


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
    source = p_pwhere.add_mutually_exclusive_group()
    source.add_argument("--beside", default="", metavar="PANE", help="Use a unique agent sharing this Tern tab, then its folder")
    source.add_argument("--session-id", default="", help="Prefer this conversation’s bound tree and step over its folder")
    p_ppush = project_sub.add_parser("push", help="Merge in what the repository's remote has of the outcomes, then push them")
    p_ppush.add_argument("--preview", action="store_true", help="Print the text a push would newly show to readers, and push nothing")
    p_ppush.add_argument("--publish", action="store_true", help="Allow the first push to a remote that has no outcomes yet")
    p_ppush.add_argument("--replace-history", action="store_true",
                         help="Leave only the current outcomes on the remote, without their earlier versions")
    project_sub.add_parser("pull", help="Merge in what the repository's remote has of the outcomes")
    p_list = sub.add_parser("list", help="List S&T steps")
    p_list.add_argument("--all", action="store_true", help="Include archived steps")
    p_list.add_argument("--fast", action="store_true", help="Skip asking what is running now")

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
    p_steer.add_argument("--answer", action="store_true", help="Resolve the current question without lifting a pause (steer only)")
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

    p_state = sub.add_parser("state", help="Record where a step's work stands and what comes next, or print it")
    p_state.add_argument("id")
    p_state.add_argument("--stands", default=None, help="Where the work stands, for a reader who was not there")
    p_state.add_argument("--next", dest="next_step", default=None, help="The next action")
    p_state.add_argument("--blocker", default=None, help='Alone, update only the waiting reason; "" clears it')
    p_state.add_argument("--expected-revision", type=int, default=None, help="Reject edits if the tree changed")

    p_take = sub.add_parser("take", help="Bring this computer to a step: its notes, its repositories and the recorded commit")
    p_take.add_argument("id")
    p_take_how = p_take.add_mutually_exclusive_group()
    p_take_how.add_argument("--origin", default="",
                            help="The project's repository URL, to take the step from a folder that is not its checkout")
    p_take_how.add_argument("--check", action="store_true",
                            help="Only say what would be in the way; change no file, branch or folder")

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
    p_launch.add_argument("--anyway", action="store_true",
                          help="Start an agent although this computer is not ready for the step; its context pack says what is missing")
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
    p_update = sub.add_parser("update", help="Ask the agent working on a step to bring the tree up to date with what its session did")
    p_update.add_argument("id")
    p_update.add_argument("--here", action="store_true", help="The agent on the step is the one asking (no lookup of who is working)")
    p_update.add_argument("--source", default="cli", help="Who asked, for the record")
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

    p_board = sub.add_parser("board", help="Read, post or sync messages on this project's board")
    mode = p_board.add_mutually_exclusive_group()
    mode.add_argument("--sync", action="store_true", help="Sync refs/outcomes/board and opt in future posts to the project's Git audience")
    mode.add_argument("--cached", action="store_true", help="Read only the local board cache without contacting Git")
    mode.add_argument("--local", action="store_true", help="Stop sharing new messages; does not erase Git history")
    p_board.add_argument("id", nargs="?", metavar="STEP_ID", help="Read messages to or from this step and tree-wide posts, or post from it")
    p_board.add_argument("--post", metavar="TEXT", help="Post to the whole tree unless addressed")
    address = p_board.add_mutually_exclusive_group()
    address.add_argument("--to", metavar="STEP", help="Address one exact step")
    address.add_argument("--reply-to", metavar="MESSAGE_ID", help="Reply to its sender step, no later expiry than the original")
    p_board.add_argument("--ttl", metavar="DURATION", help="Expire after e.g. 30s, 10m, 2h or 1d (default: no expiry)")
    p_board.add_argument("--sender", metavar="LABEL", help="Optional attribution, not a verified identity")
    p_board.add_argument("--to-worker", metavar="TARGET",
                         help="With --to, pin to the sole current local worker (current), session:ID or run:ID")
    p_board.add_argument("--worker", metavar="IDENTITY", help="Read or reply as session:ID or run:ID on this step")

    sub.add_parser("workers", help="Show this tree's live agent tabs and delegated helpers")
    match = sub.add_parser("match-step", help="Find a tagged helper's unique local tree without changing it")
    match.add_argument("id")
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

    p_links = sub.add_parser("chat-links", help="Find the steps that point at a chat, in every tree known here; changes nothing")
    p_links.add_argument("chat_id", help="The chat's 12-character Tether id")
    p_chat = sub.add_parser("chat-workflow", help="Run an Outcomes stage in an existing local wm³ conversation")
    p_chat.add_argument("chat_id")
    p_chat.add_argument("action", choices=("bind", "next", "play", "pause"))
    p_chat.add_argument("id", metavar="STEP")
    p_chat.add_argument("--stage", choices=OH_STAGE_ORDER, default=None, help="Explicit stage for next")

    _add_ref_parsers(sub)
    _add_machine_parsers(sub, p_launch)

    args = parser.parse_args(argv)
    if args.cmd == "match-step":
        tree = _match_step(args.id, args.store)
        print(json.dumps({"outcomeId": args.id if tree else None, "store": tree}) if args.json else tree)
        return 0
    if args.cmd == "chat-links":
        try:
            links = _chat_links(args.chat_id, args.store)
        except (OutcomeError, HydrationError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(links))
        else:
            for tree in links["trees"]:
                for step in tree["steps"]:
                    print(f"{tree['name']}\t{step['id']}\t{step['status']}\t{step['title']}")
        return 0
    if args.cmd == "machines":
        return _machines_cmd(args)  # about computers, not about any tree
    if args.cmd == "take" and args.origin:
        # The project's tree is found by the address, not by the folder this runs in.
        try:
            return _take_cmd(args)
        except (OutcomeError, HydrationError) as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
    folder = Path.cwd()
    if args.cmd == "showing":
        # Resolve the panel before looking up its title. The caller may have
        # changed repositories, and two projects can have identically named steps.
        panes = inspect_tern_panes()
        if args.store is None:
            nearest = step_showing(panes, (), args.pane_id.strip())
            directory = panes.get(nearest["paneId"], {}).get("cwd")
            if directory and Path(directory).is_absolute() and Path(directory).is_dir():
                folder = Path(directory)
    if args.store is None:
        try:
            args.store = str(store_for(folder))
        except ProjectError as exc:
            if args.cmd not in _NEEDS_NO_TREE:
                print(f"error: {exc}", file=sys.stderr)
                return 1
            args.store = str(machine_store_dir().resolve())
    elif not args.store:
        # A pane whose folder has no tree. "" would otherwise mean the current directory.
        print("error: This folder has no outcomes tree.", file=sys.stderr)
        return 1
    if args.cmd == "chat-workflow":
        if args.stage and args.action != "next":
            parser.error("--stage requires chat-workflow CHAT next STEP")
        try:
            # A stage can resume a saved runtime (60s launch plus RPC).
            timeout = 90 if args.action in ("next", "play") else 6
            workflow = chat_workflow.ChatWorkflow(OutcomeStore(args.store, initialize=False),
                                                   SessionRegistry(default_sessions_path()), args.chat_id,
                                                   args.id, TetherClient(timeout=timeout))
            result = workflow.run(args.action, args.stage or "")
            print(json.dumps(result) if args.json else result["message"])
            return 0
        except (OutcomeError, HydrationError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    if args.cmd == "board":
        return _run_board(args)
    if args.cmd == "workers":
        report = _workers(Path(args.store).expanduser().resolve())
        if args.json:
            print(json.dumps(report))
        else:
            for oid, bound in report["workers"].items():
                for worker in bound:
                    state = {True: "working", False: "open", None: "unknown"}[worker["working"]]
                    print(f"{oid}\t{worker['paneId']}\t{state}")
            for oid, helpers in report["helpers"].items():
                for helper in helpers:
                    print(f"{oid}\thelper:{helper['name']}\t{'working' if helper['working'] else 'unknown'}")
            if report["coverage"] != "complete":
                print(f"Worker inspection: {report['coverage']}", file=sys.stderr)
        return 0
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
                for n in snap["nodes"]:
                    if n.get("stateOfPlay"):
                        n["stateOfPlay"]["age"] = age_of(str(n["stateOfPlay"].get("at") or ""))
                snap["now"] = time.time()
                if not fast:
                    snap["copyProblem"] = store.save_copy()
                print(json.dumps(snap, indent=2))
            else:
                print("\n".join(_format_tree_lines(snap)))
            return 0

        if args.cmd == "ref":
            return _run_ref(store, args)
        if args.cmd == "refs":
            return _run_refs(store, args)
        if args.cmd == "unaligned":
            return _run_unaligned(store, args)

        if args.cmd == "detail":
            view = store.step_view(args.id, include_archived=False)
            payload = {
                "revision": view["revision"],
                "outcome": view["node"],
                "ancestors": view["ancestors"],
                "children": view["children"],
                "sufficiencyGroups": view["sufficiencyGroups"],
                "pack": _step_pack(store, args.id),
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
            if sess_reg.pane_owners(store=store.root).get(args.pane_id, args.id) == args.id:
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

        if args.cmd == "state":
            return _state_cmd(args, store)

        if args.cmd == "take":
            return _take_cmd(args, store)

        if args.cmd == "pack":
            pack = _step_pack(store, args.id)
            earlier = earlier_decisions(store, args.id)
            print(f"{pack.rstrip()}\n\n{earlier}\n" if earlier else pack, end="")
            return 0

        if args.cmd == "record":
            folders = [e.get("cwd") for e in SessionRegistry(default_sessions_path()).for_outcome(args.id, store=store.root)]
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
            # The same preparation a launch makes, so a stale branch is not quietly built on.
            said = _prepare_step(store, args.id) if args.backend == "git-worktree" else []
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
                "warnings": said + res.preflight_warnings,
            }
            if not args.json:
                for warning in payload["warnings"]:
                    print(f"[preflight] {warning}", file=sys.stderr)
            print(json.dumps(payload, indent=2) if args.json else str(res.primary_path))
            return 0

        if args.cmd == "launch":
            if args.on is not None:
                return _launch_on(args, store)
            if args.model is not None:
                print("error: --model requires --on MACHINE", file=sys.stderr)
                return 1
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
                anyway=args.anyway,
            )

        if args.cmd == "stage":
            res = store.set_oh_stage(
                args.id,
                args.stage,
                expected_revision=args.expected_revision,
            )
            # A coordinator can advance several delegated steps from one tab.
            # Only an explicit assignment or binding transfers that conversation.
            if args.json:
                print(json.dumps(res, indent=2))
            else:
                print(f"{args.id} -> stage:{res['ohStage']} (rev {res['revision']})")
            return 0

        if args.cmd in ("next", "wrap-up", "update"):
            return _ask_cmd(store, args)

        if args.cmd == "autopilot":
            if args.state == "play":
                with store.exclusive():
                    pane, session = _stage_target(store, store.get_node(args.id))
                    run = flow.play(store, args.id, pane_id=pane, session_id=session)
                said = f"Autopilot on. Queued {flow.stage_words(run['stage'])}."
                print(json.dumps({**run, "autopilot": True, "message": said}) if args.json else said)
                return 0
            res = store.set_autopilot(args.id, args.state == "on")
            title = res["outcome"]["title"]
            said = (
                f"Autopilot is on for \u201c{title}\u201d. It moves through Aim, Problem, Solution, and Build as the "
                "agent records progress, pauses if framing reopens or you are needed, and never ships by itself."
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
            owner = sess_reg.pane_owners(store=store.root).get(args.pane_id.strip()) if args.pane_id else None
            if owner is not None and owner != args.id:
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
            if args.worker:
                pane, session = args.worker
                # Attached sessions need not have a CLI on PATH or run in this project.
                record = shlex.join([sys.executable, str(Path(__file__).resolve()), "--store", str(store.root.resolve()),
                                     "adversarial", args.id, args.kind])
                intent = _CHECK_INTENT.get(args.kind, "")
                text = (
                    f"Read skill://{args.kind} and run it in this conversation for step {args.id} "
                    f"at its current stage. Read the context pack at {pack_path}. {intent} "
                    "Do not advance the stage or start other work. Record the result with this command, "
                    f"substituting your actual verdict and summary:\n{record} --verdict 'VERDICT' --summary 'SUMMARY'"
                )
                if args.dry_run:
                    print(json.dumps({"outcomeId": args.id, "kind": args.kind, "prompt": text,
                                      "paneId": pane, "sessionId": session}))
                    return 0
                with store.exclusive():
                    _live_worker(store.root, args.id, pane, session)
                    queued = store.request_run(args.id, kind=args.kind, text=text, source="tern",
                                               pane_id=pane, session_id=session, autopilot=False)
                said = f"Queued {args.kind} in the selected session."
                print(json.dumps({"requestId": queued["request"]["id"], "message": said}) if args.json else said)
                return 0
            prompt = _adversarial_prompt(node, args.kind, pack_path)
            if args.dry_run:
                prep = _prepare_launch(store, args.id, mode="new", skip_tern_inspect=True, dry_run=True)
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
            # Before anything is recorded: a tab that will not open was never launched.
            said = _prepare_step(store, args.id) if args.tern else []
            rec = store.record_adversarial_check(
                args.id,
                args.kind,
                verdict=args.verdict,
                summary=args.summary,
                # The preparation may have brought in the remote's tree.
                expected_revision=None if args.tern else args.expected_revision,
            )
            if args.tern:
                prep = _prepare_launch(store, args.id, mode="new", skip_tern_inspect=True)
                said += prep["warnings"]
                for warning in said:
                    print(f"[preflight] {warning}", file=sys.stderr)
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
                    "warnings": said,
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

        if args.cmd == "focus-worker":
            store.get_node(args.id)
            _focus_worker(store.root, args.id, args.pane_id, args.session_id)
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
            payload = _attach_agent_tab(store, args.id, args.pane_id.strip())
            print(
                json.dumps(payload, indent=2)
                if args.json
                else f"{payload['paneTitle'] or 'The agent in that tab'} now works on {payload['title']}"
            )
            return 0

        if args.cmd == "showing":
            shown = step_showing(panes, store.list_nodes(include_archived=True), args.pane_id.strip())
            steps = [{"id": n["id"], "title": n.get("title"), "status": n.get("status"), "stage": n.get("ohStage")}
                     for n in shown["steps"]]
            if args.json:
                print(json.dumps({"where": shown["where"], "paneId": shown["paneId"], "steps": steps,
                                  "store": str(store.root.resolve()) if steps else None}))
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

    except _NotReady as e:
        return _say_not_ready(e.result, args.json)
    except (OutcomeError, HydrationError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
