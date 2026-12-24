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
from typing import Any, Dict, List, Optional, Tuple

from .hydration import SessionRegistry
from .memory import wm_here
from .refs import github_repo
from .store import OutcomeStore
from .tether_client import TetherClient, TetherError, tether_enabled

TETHER_TIMEOUT = 3.0
GITHUB_TIMEOUT = 10.0
WM_TIMEOUT = 10.0
ISSUE_LIMIT = 1000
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


def _listing(client: TetherClient) -> Tuple[Optional[Dict[str, Any]], str]:
    try:
        return client.listing(), ""
    except TetherError:
        return None, f"Tether at {client.base_url} did not answer."


def _swarm() -> Tuple[Chats, Dict[str, bool], str]:
    """The chats of every swarm member, which members answered, and why one did not.
    Without a swarm the one Tether is the only member; a computer not set up for Tether has none."""
    if not tether_enabled():
        return {}, {}, "Tether is not set up on this computer."
    first = TetherClient(timeout=TETHER_TIMEOUT)
    data, reason = _listing(first)
    urls: Dict[str, str] = {}
    for member in (data or {}).get("swarm") or []:
        address, port = str(member.get("address") or ""), member.get("port")
        if address and port:
            host = f"[{address}]" if ":" in address else address
            urls[str(member.get("name") or address)] = f"http://{host}:{port}"
    if urls:
        def ask(url: str) -> Tuple[Optional[Dict[str, Any]], str]:
            return (data, reason) if url == first.base_url else _listing(TetherClient(url, timeout=TETHER_TIMEOUT))

        with ThreadPoolExecutor(max_workers=len(urls)) as pool:
            answers = dict(zip(urls, pool.map(ask, urls.values())))
    else:
        answers = {first.base_url: (data, reason)}
    chats: Chats = {}
    for member, (listed, _) in answers.items():
        for chat in (listed or {}).get("chats") or []:
            cid = str(chat.get("id") or "")
            # A member also lists its peers' chats; the one holding a chat is believed about it.
            if cid and (cid not in chats or chat.get("peer") == member):
                chats[cid] = (chat, member)
    answered = {member: listed is not None for member, (listed, _) in answers.items()}
    return chats, answered, " ".join(why for _, why in answers.values() if why)


def _chat(cid: str, chats: Chats, answered: Dict[str, bool], reason: str) -> Dict[str, Any]:
    ref = f"chat:{cid}"
    if cid not in chats:
        return _entry(ref, error=reason or "No Tether holds this chat.")
    chat, member = chats[cid]
    where = str(chat.get("peer") or member)
    title = chat.get("title") or None
    if answered.get(where) is False:
        return _entry(ref, title=title, where=where, error=f"{where} did not answer, so what this chat is doing is not known.")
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
    return _entry(ref, title=data.get("title"), state=data.get("state"), url=data.get("html_url"),
                  error=None if data.get("state") else "GitHub did not say whether this issue is open.")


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


def unaligned(store: OutcomeStore, sessions_path: Path, only: Optional[str] = None) -> Dict[str, Any]:
    """The chats of the swarm and the open issues of the tree's repositories that no step points at.

    `coverage` says who was asked and who answered: a list is only complete where they did.
    `only` ("chat" or "issue") asks that owner alone and leaves the other list empty."""
    steps = store.list_nodes()
    pointed = {ref for step in steps for ref in step.get("refs") or []}
    archived = {node["id"] for node in store.list_nodes(include_archived=True) if node.get("status") == "archived"}
    pointed.update(f"chat:{entry['tetherChatId']}"
                   for step, entries in SessionRegistry(sessions_path).all().items() if step not in archived
                   for entry in entries if entry.get("tetherChatId"))
    repos = [] if only == "chat" else sorted(
        {repo for step in steps for r in step.get("repos") or [] if (repo := github_repo(r.get("origin")))})
    with ThreadPoolExecutor(max_workers=8) as pool:
        swarm = pool.submit(_swarm) if only != "issue" else None
        listed = list(pool.map(_open_issues, repos))
    chats, answered, reason = swarm.result() if swarm else ({}, {}, "")
    loose = [_chat(cid, chats, answered, reason) for cid, (chat, _) in chats.items()
             if not chat.get("archived") and chat.get("kind") not in _TETHER_OWN_KINDS and f"chat:{cid}" not in pointed]
    return {
        "chats": loose,
        "issues": [issue for issues, _ in listed for issue in issues if issue["ref"] not in pointed],
        "coverage": {
            "chats": [{"member": member, "answered": ok} for member, ok in answered.items()],
            "issues": [coverage for _, coverage in listed],
        },
    }
