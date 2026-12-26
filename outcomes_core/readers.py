"""Ask the system that owns each reference what it says now: wm³, Tether, GitHub.

Every call only reads, has a short time limit and runs beside the others. Nothing is
kept on disk. An owner that could not be asked gives `error` and no `state`, so that
not answering is never shown as closed or idle.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple, TypeVar

from .hydration import SessionRegistry
from .memory import wm_here
from .refs import github_repo
from .store import OutcomeStore
from .tether_client import NOT_SET_UP, TetherClient, TetherError, tether_enabled

TETHER_TIMEOUT = 3.0
GITHUB_TIMEOUT = 10.0
WM_TIMEOUT = 10.0
ISSUE_LIMIT = 1000
ONLY_REACHABLE = "Only the machines Tether can reach now were asked."
# Standing and machine-run chats: none of them is work that could serve a step.
_TETHER_OWN_KINDS = {"crawl", "librarian", "watch"}


def _entry(ref: str, *, title: Optional[str] = None, state: Optional[str] = None, where: Optional[str] = None,
           url: Optional[str] = None, error: Optional[str] = None) -> Dict[str, Any]:
    entry = {"ref": ref, "kind": ref.partition(":")[0], "title": title, "state": state, "where": where,
             "url": url, "error": error}
    if state is None or error:
        del entry["state"]
    return entry


def _last_line(text: str) -> str:
    lines = text.strip().splitlines()
    return lines[-1] if lines else "no reason given"


# -- wm³ ----------------------------------------------------------------------


def _concepts(keys: List[str]) -> Dict[str, Dict[str, Any]]:
    """One `wm-here brief` of them all: it names each concept it knows, and says which it does not."""
    said = failure = ""
    tool = wm_here()
    if not tool:
        failure = "wm³ is not installed on this computer."
    else:
        try:
            done = subprocess.run([tool, "brief", *keys], capture_output=True, text=True, timeout=WM_TIMEOUT)
            said = done.stdout
            if done.returncode:
                failure = f"wm³ could not be read: {_last_line(done.stderr)}"
        except subprocess.TimeoutExpired:
            failure = f"wm³ did not answer within {WM_TIMEOUT:g} seconds."
        except OSError as error:
            failure = f"wm³ could not be read: {error}"
    found: Dict[str, Dict[str, Any]] = {}
    for key in keys:
        ref = f"concept:{key}"
        named = re.search(rf"^## (.+) \(wm³ concept `{re.escape(key)}`\)$", said, re.M)
        if failure:
            found[ref] = _entry(ref, error=failure)
        elif named:
            found[ref] = _entry(ref, title=named[1], state="known")
        elif f"{key}: not on this map." in said:
            found[ref] = _entry(ref, state="unknown")
        else:
            found[ref] = _entry(ref, error="wm³ said nothing about this concept.")
    return found


# -- Tether -------------------------------------------------------------------


Chats = Dict[str, Tuple[Dict[str, Any], str]]  # chat id -> what was said about it, and by which member
_T = TypeVar("_T")


def member_url(address: str, port: int) -> str:
    return f"http://[{address}]:{port}" if ":" in address else f"http://{address}:{port}"


def swarm_members(listed: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """The computers a `/chats` answer names as the swarm, each with its Tether's address."""
    urls: Dict[str, str] = {}
    for member in (listed or {}).get("swarm") or []:
        address, port = str(member.get("address") or ""), member.get("port")
        if address and port:
            urls[str(member.get("name") or address)] = member_url(address, port)
    return urls


def ask_each(asked: Dict[str, str], ask: Callable[[str], _T]) -> Dict[str, _T]:
    """`ask` of every value side by side, so what hangs delays only itself."""
    with ThreadPoolExecutor(max_workers=len(asked)) as pool:
        return dict(zip(asked, pool.map(ask, asked.values())))


def _listing(client: TetherClient) -> Tuple[Optional[Dict[str, Any]], str]:
    try:
        return client.listing(), ""
    except TetherError:
        return None, f"Tether at {client.base_url} did not answer."


def sync_peers(status: Optional[Dict[str, Any]]) -> Optional[Set[str]]:
    """The machines a `/control` answer keeps copies with, connected or not; None without an answer."""
    if status is None:
        return None
    return {str(row["peer"]) for row in status.get("sync") or [] if row.get("peer")}


def not_connected(told: Iterable[Optional[Set[str]]], connected: Iterable[str]) -> List[str]:
    """The machines that are enrolled and not connected now. `swarm` names only the connected,
    so these are the ones a member keeps copies with and does not name there."""
    return sorted(set().union(*(peers for peers in told if peers is not None)) - set(connected))


def _replicates_with(client: TetherClient) -> Optional[Set[str]]:
    try:
        return sync_peers(client.control())
    except TetherError:
        return None


def _swarm() -> Tuple[Chats, Dict[str, bool], str]:
    """The chats of every swarm member, which members answered, and why the account is not whole.
    Without a swarm the one Tether is the only member; a computer not set up for Tether has none.

    `swarm` lists only the members connected now, so those a member keeps copies with and
    cannot reach are added as not answering."""
    if not tether_enabled():
        return {}, {}, NOT_SET_UP
    first = TetherClient(timeout=TETHER_TIMEOUT)
    data, reason = _listing(first)
    urls = swarm_members(data) or {first.base_url: first.base_url}

    def ask(url: str) -> Tuple[Optional[Dict[str, Any]], str, Optional[Set[str]]]:
        client = first if url == first.base_url else TetherClient(url, timeout=TETHER_TIMEOUT)
        listed, why = (data, reason) if client is first else _listing(client)
        return listed, why, None if listed is None else _replicates_with(client)

    answers = ask_each(urls, ask)

    def rank(chat: Dict[str, Any], member: str) -> Tuple[bool, bool]:
        # A member also lists its peers' chats: the holder's own account beats another's, and
        # any account beats the read-only copy of a chat whose machine is away.
        return not chat.get("copied"), chat.get("peer") == member

    chats: Chats = {}
    for member, (listed, _, _) in answers.items():
        for chat in (listed or {}).get("chats") or []:
            cid = str(chat.get("id") or "")
            if cid and (cid not in chats or rank(chat, member) > rank(*chats[cid])):
                chats[cid] = (chat, member)
    answered = {member: listed is not None for member, (listed, _, _) in answers.items()}
    reasons = [why for _, why, _ in answers.values() if why]
    told = [peers for _, _, peers in answers.values() if peers is not None]
    for peer in not_connected(told, answered):
        answered[peer] = False
        reasons.append(f"{peer} could not be reached.")
    if not told and any(answered.values()):
        reasons.append(ONLY_REACHABLE)
    return chats, answered, " ".join(reasons)


def _chat(cid: str, chats: Chats, answered: Dict[str, bool], reason: str) -> Dict[str, Any]:
    ref = f"chat:{cid}"
    if cid not in chats:
        # Never that it is gone: a machine that was not asked may hold it.
        unheld = "No reachable Tether holds this chat."
        return _entry(ref, error=unheld if any(answered.values()) else reason or unheld)
    chat, member = chats[cid]
    title = chat.get("title") or None
    if chat.get("copied"):
        # `peer` names whoever holds the copy, and `state` is as old as the copy.
        return _entry(ref, title=title, error=str(
            chat.get("line") or "The machine this chat is on is away, so what it is doing is not known."))
    where = str(chat.get("peer") or member)
    if answered.get(where) is False:
        return _entry(ref, title=title, where=where, error=f"{where} did not answer, so what this chat is doing is not known.")
    # A reachable peer can still be repeating a chat the actual holder no
    # longer lists. A standalone Tether is indexed by its URL, not its name.
    if member != where and not member.startswith(("http://", "https://")):
        return _entry(ref, title=title, where=where, error=f"{where} did not confirm this chat.")
    if not chat.get("state"):
        return _entry(ref, title=title, where=where, error="Tether did not say what this chat is doing.")
    return _entry(ref, title=title, where=where, state=str(chat["state"]))


# -- GitHub, through `gh`, read-only ------------------------------------------


def _gh(*args: str) -> Tuple[Any, str]:
    """What `gh` answered, or why it could not."""
    if not shutil.which("gh"):
        return None, "The `gh` command is not installed, so GitHub was not asked."
    try:
        done = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=GITHUB_TIMEOUT,
                              env={**os.environ, "GH_PROMPT_DISABLED": "1"})
    except subprocess.TimeoutExpired:
        return None, f"GitHub did not answer within {GITHUB_TIMEOUT:g} seconds."
    except OSError as error:
        return None, f"`gh` could not be run: {error}"
    if done.returncode == 4 or "HTTP 401" in done.stderr:
        return None, "`gh` is not signed in to GitHub. Run `gh auth login`."
    if done.returncode:
        if "HTTP 404" in done.stderr:
            return None, "GitHub has no such issue, or this account cannot see it."
        return None, f"GitHub could not be read: {_last_line(done.stderr)}"
    try:
        return json.loads(done.stdout), ""
    except ValueError:
        return None, "`gh` gave an answer that could not be read."


def _issue(ref: str) -> Dict[str, Any]:
    repo, _, number = ref.removeprefix("issue:").partition("#")
    data, error = _gh("api", f"repos/{repo}/issues/{number}")
    if error:
        return _entry(ref, error=error)
    entry = _entry(ref, title=data.get("title"), state=data.get("state"), url=data.get("html_url"),
                   error=None if data.get("state") else "GitHub did not say whether this issue is open.")
    if "pull_request" in data:
        entry["pull"] = True
    return entry


def _open_issues(repo: str) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """A repository's open issues (not its pull requests), and whether they are all here."""
    data, error = _gh("issue", "list", "--repo", repo, "--state", "open", "--limit", str(ISSUE_LIMIT),
                      "--json", "number,title,url")
    issues = [_entry(f"issue:{repo}#{row['number']}", title=row.get("title"), state="open", url=row.get("url"))
              for row in data or []]
    if len(issues) >= ISSUE_LIMIT:
        error = f"Only the first {ISSUE_LIMIT} open issues were read."
        return issues, {"repo": repo, "answered": True, "reason": error}
    return issues, {"repo": repo, "answered": not error, "reason": error or None}


def _repositories(steps: List[Dict[str, Any]]) -> Tuple[List[str], List[Dict[str, Any]]]:
    """The GitHub repositories the steps name, and coverage for those that cannot be asked."""
    named = [repo for step in steps for repo in step.get("repos") or []]
    mapped = {repo.get("name"): github_repo(repo.get("origin")) for repo in named if github_repo(repo.get("origin"))}
    unread: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for repo in named:
        name, origin = str(repo.get("name") or ""), str(repo.get("origin") or "")
        if github_repo(origin) or (not origin and name in mapped):
            continue
        why = (f"Its origin {origin} is not a GitHub address that can be read" if origin
               else "The tree has no origin address for it")
        unread[name, origin] = {"repo": name, "answered": False, "reason": f"{why}, so its issues were not asked for."}
    return sorted({github_repo(repo.get("origin")) for repo in named} - {None}), list(unread.values())


# -- What the CLI and the pane ask for ----------------------------------------


def read(refs: List[str]) -> List[Dict[str, Any]]:
    """What the owner of each reference says now, in the order given."""
    of = {kind: [ref for ref in refs if ref.startswith(f"{kind}:")] for kind in ("concept", "chat", "issue")}
    found: Dict[str, Dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        concepts = pool.submit(_concepts, [ref.removeprefix("concept:") for ref in of["concept"]]) if of["concept"] else None
        swarm = pool.submit(_swarm) if of["chat"] else None
        found.update(zip(of["issue"], pool.map(_issue, of["issue"])))
    if concepts:
        found.update(concepts.result())
    if swarm:
        chats, answered, reason = swarm.result()
        found.update((ref, _chat(ref.removeprefix("chat:"), chats, answered, reason)) for ref in of["chat"])
    return [found.get(ref) or _entry(ref, error="This kind of reference is not known.") for ref in refs]


def unaligned(store: OutcomeStore, sessions_path: Path, only: Optional[str] = None, *,
              with_linked: bool = False) -> Dict[str, Any]:
    """The chats of the swarm and the open issues of the tree's repositories that no step points at.

    `coverage` says who was asked and who answered: a list is only complete where they did.
    `only` ("chat" or "issue") asks that owner alone and leaves the other list empty."""
    steps = store.list_nodes()
    pointed = {ref for step in steps for ref in step.get("refs") or []}
    linked = {ref for ref in pointed if ref.startswith("chat:")} if with_linked else set()
    archived = {node["id"] for node in store.list_nodes(include_archived=True) if node.get("status") == "archived"}
    pointed.update(f"chat:{entry['tetherChatId']}"
                   for step, entries in SessionRegistry(sessions_path).all().items() if step not in archived
                   for entry in entries if entry.get("tetherChatId"))
    repos, unread = ([], []) if only == "chat" else _repositories(steps)
    with ThreadPoolExecutor(max_workers=8) as pool:
        swarm = pool.submit(_swarm) if only != "issue" else None
        listed = list(pool.map(_open_issues, repos))
    chats, answered, reason = swarm.result() if swarm else ({}, {}, "")
    loose = [_chat(cid, chats, answered, reason) for cid, (chat, _) in chats.items()
             if not chat.get("archived") and chat.get("kind") not in _TETHER_OWN_KINDS and f"chat:{cid}" not in pointed]
    found = {
        "chats": loose,
        "issues": [issue for issues, _ in listed for issue in issues if issue["ref"] not in pointed],
        "coverage": {
            "chats": [{"member": member, "answered": ok} for member, ok in answered.items()],
            "issues": [coverage for _, coverage in listed] + unread,
        },
    }
    if with_linked:
        # Project references, not local session history. Return no chat text,
        # and never turn an old, archived or unconfirmed report into activity.
        active = {}
        for ref in sorted(linked):
            cid = ref.removeprefix("chat:")
            if cid not in chats:
                continue
            row, _ = chats[cid]
            if row.get("archived") or row.get("kind") in _TETHER_OWN_KINDS:
                continue
            entry = _chat(cid, chats, answered, reason)
            if entry.get("state") in ("working", "question"):
                active[ref] = {"state": entry["state"], "where": entry["where"]}
        found["linkedChats"] = active
    if ONLY_REACHABLE in reason:
        found["coverage"]["note"] = ONLY_REACHABLE
    return found
