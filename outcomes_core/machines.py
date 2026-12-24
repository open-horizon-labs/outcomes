"""The owner's computers, as Tether lists them, and starting an agent on one.

Each fact is asked of the computer itself when it is wanted and kept nowhere. A fact
that was not answered is "not known" (None, or absent from `remaining`): it is neither
counted as fine nor held against the computer. A computer that is enrolled and not
connected now is listed as unreachable. No chat is moved: a launch starts a new one,
which takes the step up from the published tree.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from . import refs
from .hydration import WorktreeRegistry
from .project import step_is_published, written_origin
from .readers import ask_each, member_url, not_connected, swarm_members, sync_peers
from .stateofplay import bring_tree, not_on_remote
from .store import OutcomeError, OutcomeStore, _scrub_secret_url
from .tether_client import TetherClient, TetherError, local_peer_name, tether_enabled

# Together they bound `machines()` at about three seconds, however many computers hang.
LIST_TIMEOUT = 1.0
FACT_TIMEOUT = 2.0
START_TIMEOUT = 30.0
# The sentence after the step's title in the message that starts the chat. Longer than the
# 60 characters Tether titles a chat with, so no title shows the mark that follows it.
TAKE_UP = "take up this step from its context pack and its state of play, on this computer."
_METERED = ("anthropic", "openai-codex")  # the providers Tether reports an allowance for
_PATHS = ("/control", "/accounts", "/restart", *(f"/usage?provider={name}" for name in _METERED))

Facts = Dict[str, Optional[Dict[str, Any]]]  # path -> what the computer answered, None when it did not


def _facts(url: str) -> Facts:
    client = TetherClient(url, timeout=FACT_TIMEOUT)

    def ask(path: str) -> Optional[Dict[str, Any]]:
        try:
            data = client.get_json(path)
        except TetherError:
            return None
        return data if isinstance(data, dict) and data else None

    return ask_each({path: path for path in _PATHS}, ask)


def _left(usage: Optional[Dict[str, Any]]) -> Optional[float]:
    """The share of a provider's allowance still usable, None when not known.

    An account is as free as its tightest limit, leaving out a limit on one model alone
    ("Claude 7 Day (Fable)"). Paid credit can be spent past a limit, so an account with
    some is not known to be out."""
    accounts: List[Optional[float]] = []
    for account in (usage or {}).get("accounts") or []:
        windows = [w for w in account.get("windows") or [] if isinstance(w.get("remaining"), (int, float))]
        general = [w for w in windows if not str(w.get("label") or "").endswith(")")] or windows
        left = min((float(w["remaining"]) for w in general), default=None)
        if left is not None and left <= 0 and (account.get("credits") or 0) > 0:
            left = None
        accounts.append(left)
    known = [left for left in accounts if left is not None]
    if any(left > 0 for left in known):
        return max(known)
    return 0.0 if known and len(known) == len(accounts) else None


def _record(name: str, url: str, *, here: bool, facts: Optional[Facts] = None, why: str = "") -> Dict[str, Any]:
    """One computer. `why` is said when there was nothing to ask it."""
    facts = facts or {}
    address = urlsplit(url)
    reachable = any(answer is not None for answer in facts.values())
    accounts = (facts.get("/accounts") or {}).get("accounts")
    signed = None if accounts is None else [a["provider"] for a in accounts if a.get("state") in ("local", "broker")]
    remaining = {provider: left for provider in signed or []
                 if (left := _left(facts.get(f"/usage?provider={provider}"))) is not None}
    restart = facts.get("/restart") or {}
    pending = restart.get("pending")
    working = restart.get("chats")

    reasons = [why] if why else []
    if not why and not reachable:
        reasons.append("It did not answer.")
    if signed == []:
        reasons.append("No model provider is signed in there.")
    elif signed and all(remaining.get(provider) == 0 for provider in signed):
        reasons.append(f"No quota is left there on {' or '.join(signed)}.")
    if pending is True:
        reasons.append("Its Tether is waiting to restart. Try again once it has.")
    return {"name": name, "here": here, "address": address.hostname or "", "port": address.port,
            "reachable": reachable, "signedIn": signed, "remaining": remaining,
            "working": working if isinstance(working, int) else None,
            "restartPending": pending if isinstance(pending, bool) else None,
            "canTake": not reasons, "reason": " ".join(reasons)}


def _swarm_here(first: TetherClient) -> Dict[str, str]:
    """The computers connected now as the Tether here lists them; none when it does not answer."""
    try:
        return swarm_members(first.listing())
    except TetherError:
        return {}


def other_names() -> List[str]:
    """The owner's other computers, as the Tether here alone knows them: none of them is asked."""
    if not tether_enabled():
        return []
    first = TetherClient(timeout=LIST_TIMEOUT)
    urls = _swarm_here(first)
    try:
        status = first.control()
    except TetherError:
        status = {}
    here = next((name for name, url in urls.items() if url == first.base_url), None) or status.get("host")
    return sorted({*urls, *(sync_peers(status) or ())} - {here})


def machine(name: str) -> Dict[str, Any]:
    """One of the other computers, and what it says now."""
    url = _swarm_here(TetherClient(timeout=LIST_TIMEOUT)).get(name) if tether_enabled() else None
    if not url:
        return _record(name, "", here=False, why="Tether cannot reach it now.")
    return _record(name, url, here=False, facts=_facts(url))


def machines() -> List[Dict[str, Any]]:
    """Every enrolled computer with what it says now, this one first. Without a swarm, or
    without Tether here, this computer alone, its `reason` saying why it is alone."""
    if not tether_enabled():
        return [_record(local_peer_name(), "", here=True, why="Tether is not set up on this computer.")]
    first = TetherClient(timeout=LIST_TIMEOUT)
    try:
        listed = first.listing()
    except TetherError:
        return [_record(local_peer_name(), first.base_url, here=True,
                        why=f"Tether on this computer did not answer at {first.base_url}.")]
    urls = swarm_members(listed)
    if urls:
        answers = ask_each(urls, _facts)
        here = next((name for name, url in urls.items() if url == first.base_url), None)
        if here is None:  # this Tether is reached by another address than the swarm knows it by
            try:
                here = first.control().get("host")
            except TetherError:
                pass
    else:
        facts = _facts(first.base_url)
        here = str((facts["/accounts"] or {}).get("peer") or (facts["/control"] or {}).get("host")
                   or local_peer_name())
        urls, answers = {here: first.base_url}, {here: facts}
    records = [_record(name, url, here=name == here, facts=answers[name]) for name, url in urls.items()]
    records += [_record(name, "", here=False, why="Tether cannot reach it now.")
                for name in not_connected((sync_peers(facts["/control"]) for facts in answers.values()), urls)
                if name != here]
    if len(records) == 1 and not swarm_members(listed):
        alone = "Tether here knows of no other computer: no swarm is set up."
        records[0]["reason"] = f"{records[0]['reason']} {alone}".strip()
    return sorted(records, key=lambda record: (not record["here"], record["name"]))


def launch_on(store: OutcomeStore, step_id: str, machine: str, *, registry: WorktreeRegistry,
              worktrees_root: Path, repos_root: Path) -> Dict[str, Any]:
    """Start a new agent on the step on `machine`, and point the step at its chat.

    Nothing is sent unless that computer would find what is here: the step as the remote
    publishes it and the commits its state of play names. The tree is never pushed here."""
    def result(problems: List[str], chat: Optional[str] = None, where: str = machine) -> Dict[str, Any]:
        return {"ok": not problems, "chat": chat, "machine": where, "problems": problems}

    tree, why = bring_tree(store)
    if tree == "unreachable":
        return result([why])
    if tree == "local-only":
        return result(["This step is in outcomes kept only on this computer, so another one cannot get it. "
                       "A project's outcomes are published with `outcomes project push`."])
    node = store.get_node(step_id)
    problems: List[str] = []
    if not step_is_published(store.root, step_id):
        problems.append("This step has changes here that the remote does not have, so the other computer would not "
                        "see them. Run `outcomes project push`, then try again.")
    problems += not_on_remote(node, registry=registry, worktrees_root=worktrees_root, repos_root=repos_root)
    origin = _scrub_secret_url(written_origin(store.root))
    if origin.startswith(("/", "~", ".", "file:")) or any(c.isspace() for c in origin):
        problems.append(f"The remote that shares these outcomes is '{origin}', which another computer cannot use.")
    if problems:
        return result(problems)

    listed = machines()
    chosen = next((m for m in listed if m["name"] == machine), None)
    if not chosen:
        alone = f" {listed[0]['reason']}" if len(listed) == 1 and listed[0]["reason"] else ""
        return result([f"Tether lists no computer called {machine}. It lists {', '.join(m['name'] for m in listed)}."
                       f"{alone}"])
    if not chosen["canTake"]:
        return result([f"{machine} cannot take the work. {chosen['reason']}"])

    title = " ".join(str(node.get("title") or step_id).split())
    # Tether titles the chat with the first 60 characters of its message, lines joined, so the
    # step's title leads and the sentence after it is longer than that cut; the mark the
    # receiving extension acts on is the last line.
    text = f"{title}: {TAKE_UP}\n[outcome:{step_id} {origin}]"
    member = TetherClient(member_url(chosen["address"], chosen["port"] or 80), timeout=START_TIMEOUT)
    try:
        reply = member.start_chat(text)
    except TetherError as exc:
        return result([f"{machine} {exc}"])
    chat = str(reply.get("id") or "")
    if not chat:
        return result([f"{machine} did not name the chat it started, so look there before trying again."])
    where = str(reply.get("peer") or machine)
    problems = [] if where == machine else [f"The chat was started on {where}, not on {machine}."]
    try:
        refs.add(store, step_id, [f"chat:{chat}"])
    except OutcomeError as exc:
        problems.append(f"The step could not be pointed at chat {chat}: {exc}")
    return result(problems, chat, where)
