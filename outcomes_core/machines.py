"""The owner's computers, as Tether lists them, and starting an agent on one.

Each fact is asked of the computer itself when it is wanted and kept nowhere. A fact
that was not answered is "not known" (None, or absent from `remaining`): it is neither
counted as fine nor held against the computer. A computer that is enrolled and not
connected now is listed as unreachable. No chat is moved: a launch starts a new one,
which takes the step up from the published tree.
"""

from __future__ import annotations

import threading
import time
from functools import partial
from pathlib import Path
from typing import Any, Callable, Dict, Hashable, List, Optional, Tuple, TypeVar
from urllib.parse import urlsplit

from . import refs
from .hydration import WorktreeRegistry
from .project import unpublished_steps, written_origin
from .readers import member_url, not_connected, swarm_members, sync_peers
from .stateofplay import bring_tree, handoff_hold, not_on_remote
from .store import OutcomeError, OutcomeStore, _scrub_secret_url
from .tether_client import GET_TETHER, NOT_SET_UP, TetherClient, TetherError, local_peer_name, tether_enabled

# However many computers hang or trickle, the list is done by these; a later answer is not known.
LIST_TIMEOUT = 1.0
_NOT_CONNECTED = "Not connected to this Tether swarm."
LIST_DEADLINE = 3.0
# Tether gives omp 60 seconds to be ready before it answers a start, and then has more to do.
START_TIMEOUT = 120.0
CHATS_TIMEOUT = 10.0
# The sentence after the step's title in the message that starts the chat. Longer than the
# 60 characters Tether titles a chat with, so no title shows the mark that follows it.
TAKE_UP = "take up this step from its context pack and its state of play, on this computer."
_METERED = ("anthropic", "openai-codex")  # the providers Tether reports an allowance for
_PATHS = ("/control", "/accounts", "/restart", *(f"/usage?provider={name}" for name in _METERED))
_T = TypeVar("_T")

Facts = Dict[str, Optional[Dict[str, Any]]]  # path -> what the computer answered, None when it did not


def _by(deadline: float, asks: Dict[Hashable, Callable[[], _T]]) -> Dict[Hashable, Optional[_T]]:
    """Every ask side by side, and no longer than until `deadline`: what has not answered by
    then is None. A socket timeout bounds one read, not an answer that trickles in."""
    answers: Dict[Hashable, _T] = {}

    def run(key: Hashable, ask: Callable[[], _T]) -> None:
        answers[key] = ask()

    threads = [threading.Thread(target=run, args=item, daemon=True) for item in asks.items()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    return {key: answers.get(key) for key in asks}


def _get(url: str, path: str, timeout: float) -> Optional[Dict[str, Any]]:
    try:
        data = TetherClient(url, timeout=timeout).get_json(path)
    except TetherError:
        return None
    return data if isinstance(data, dict) and data else None


def _ask(urls: Dict[str, str], paths: tuple, deadline: float) -> Dict[str, Facts]:
    """What each computer answers to each path."""
    limit = max(0.1, deadline - time.monotonic())
    said = _by(deadline, {(name, path): partial(_get, url, path, limit)
                          for name, url in urls.items() for path in paths})
    return {name: {path: said[name, path] for path in paths} for name in urls}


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
    report = facts.get("/accounts") or {}
    accounts = report.get("accounts")
    gateways = report.get("gatewayProviders") or []
    signed = None if accounts is None else [
        a["provider"] for a in accounts
        if a.get("state") in ("local", "broker") and a["provider"] not in gateways
    ]
    remaining = {provider: left for provider in signed or []
                 if (left := _left(facts.get(f"/usage?provider={provider}"))) is not None}
    restart = facts.get("/restart") or {}
    pending = restart.get("pending")
    working = restart.get("chats")

    reasons = [why] if why else []
    if not why and not reachable:
        reasons.append("It did not answer.")
    if signed == []:
        if gateways:
            reasons.append("A model gateway is configured, but placement cannot verify its access and quota.")
        else:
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


def _swarm_listed(url: str, deadline: float) -> Optional[Dict[str, str]]:
    """The computers connected now as the Tether at `url` lists them; None when it does not answer."""
    client = TetherClient(url, timeout=LIST_TIMEOUT)

    def listing() -> Optional[Dict[str, Any]]:
        try:
            return client.listing()
        except TetherError:
            return None

    listed = _by(min(deadline, time.monotonic() + LIST_TIMEOUT), {url: listing})[url]
    return None if listed is None else swarm_members(listed)


def _survey(paths: tuple, deadline: float) -> Optional[Tuple[str, str, Dict[str, str], Dict[str, Facts], List[str]]]:
    """The one reading of who is enrolled: this computer's name and Tether address, the
    computers connected now, what each answers to `paths`, and those enrolled that are not
    connected. None when the Tether here does not answer."""
    first = TetherClient().base_url
    urls = _swarm_listed(first, deadline)
    if urls is None:
        return None
    alone = not urls
    asked = {"": first} if alone else urls
    answers = _ask(asked, paths, deadline)
    here = next((name for name, url in asked.items() if url == first and name), None)
    if here is None:  # no swarm, or this Tether is reached by another address than it knows it by
        own = answers[""] if alone else _ask({"": first}, ("/control",), deadline)[""]
        here = str((own.get("/accounts") or {}).get("peer") or (own.get("/control") or {}).get("host")
                   or local_peer_name())
        if alone:
            urls, answers = {here: first}, {here: own}
    off = not_connected((sync_peers(facts["/control"]) for facts in answers.values()), urls)
    return here, first, urls, answers, [name for name in off if name != here]


def other_names() -> List[str]:
    """The owner's other computers, asked nothing but who they keep copies with."""
    if not tether_enabled():
        return []
    found = _survey(("/control",), time.monotonic() + LIST_DEADLINE)
    if not found:
        return []
    here, _, urls, _, off = found
    return sorted({*urls, *off} - {here})


def _without_tether(name: str, *, here: bool) -> Dict[str, Any]:
    """A computer where Tether is not set up here: `help` says why to want Tether and whom to ask."""
    return {**_record(name, "", here=here, why=NOT_SET_UP), "help": GET_TETHER}


def machine(name: str) -> Dict[str, Any]:
    """One of the other computers, and what it says now."""
    if not tether_enabled():
        return _without_tether(name, here=False)
    deadline = time.monotonic() + LIST_DEADLINE
    urls = _swarm_listed(TetherClient().base_url, deadline)
    if urls is None:
        return _record(name, "", here=False, why="Tether on this computer did not answer.")
    url = urls.get(name)
    if not url:
        return _record(name, "", here=False, why=_NOT_CONNECTED)
    return _record(name, url, here=False, facts=_ask({name: url}, _PATHS, deadline)[name])


def machines() -> List[Dict[str, Any]]:
    """Every enrolled computer with what it says now, this one first. Without a swarm, or
    without Tether here, this computer alone, its `reason` saying why it is alone."""
    if not tether_enabled():
        return [_without_tether(local_peer_name(), here=True)]
    found = _survey(_PATHS, time.monotonic() + LIST_DEADLINE)
    if not found:
        url = TetherClient().base_url
        return [_record(local_peer_name(), url, here=True, why=f"Tether on this computer did not answer at {url}.")]
    here, first, urls, answers, off = found
    records = [_record(name, url, here=name == here, facts=answers[name]) for name, url in urls.items()]
    records += [_record(name, "", here=False, why=_NOT_CONNECTED) for name in off]
    if len(records) == 1 and urls == {here: first}:
        alone = "Tether here knows of no other computer: no swarm is set up."
        records[0]["reason"] = f"{records[0]['reason']} {alone}".strip()
    return sorted(records, key=lambda record: (not record["here"], record["name"]))


def _chats(url: str, machine: str) -> Optional[Dict[str, str]]:
    """The titles of the chats `machine` holds, by id; None when it does not say."""
    listed = _by(time.monotonic() + CHATS_TIMEOUT, {url: partial(_get, url, "/chats", CHATS_TIMEOUT)})[url]
    if not listed or not isinstance(listed.get("chats"), list):
        return None
    return {str(c.get("id")): str(c.get("title") or "") for c in listed["chats"] if (c.get("peer") or machine) == machine}


def for_model(computer: Dict[str, Any], model: str) -> Dict[str, Any]:
    """Refine general machine readiness without creating a chat or reserving capacity."""
    reason = computer["reason"]
    provider, _, model_id = model.partition("/")
    if not provider or not model_id or any(c.isspace() for c in model):
        reason = "Use --model PROVIDER/ID with the exact Tether provider and model id."
    elif computer["canTake"]:
        try:
            _require_route(computer["name"], provider, model_id)
        except TetherError as exc:
            reason = f"Tether {exc}"
        else:
            return {**computer, "model": model}
    return {**computer, "model": model, "canTake": False, "reason": reason}


def _require_route(machine: str, provider: str, model: str) -> None:
    """Only the local Tether makes placement decisions; this is not a reservation."""
    demand = {"target": "agent", "provider": provider, "model": model}
    answer = TetherClient(timeout=30).post_json("/fleet/choose", {**demand, "constraints": {"hosts": [machine]}})
    route = answer.get("route")
    if not isinstance(route, dict) or any(route.get(k) != v for k, v in {**demand, "host": machine}.items()):
        refusals = answer.get("refusals")
        reason = refusals.get(machine) if isinstance(refusals, dict) else None
        raise TetherError(f"did not select {provider}/{model} on {machine}: {reason or 'no matching route'}.")


def _prepare_chat(client: TetherClient, machine: str, before: Dict[str, str], provider: str, model: str) -> str:
    """A model field on POST /chats is ignored. Configure only a fresh, empty chat."""
    blank = client.post_json("/chats", {"kind": "blank", "runtime": "omp"})
    chat = str(blank.get("id") or "")
    if (not refs._CHAT_ID.fullmatch(chat) or chat in before or blank.get("peer") != machine
            or blank.get("runtime") != "omp" or blank.get("kind") != "blank"):
        raise TetherError(f"did not confirm a new blank omp chat on {machine}. Check its chats before retrying.")
    try:
        selected = client.post_json(f"/chats/{chat}/model", {"provider": provider, "id": model})
        if selected.get("id") != chat or selected.get("peer") != machine or selected.get("runtime") != "omp":
            raise TetherError("did not confirm the selected chat.")
        # Summary.model is a display name. The picker identifies the actual model.
        picker = client.get_json(f"/chats/{chat}/models")
        rows = picker.get("rows") if isinstance(picker, dict) else None
        current = [(row.get("provider"), row.get("id")) for row in rows
                   if isinstance(row, dict) and row.get("current") is True] if isinstance(rows, list) else []
        if current != [(provider, model)]:
            raise TetherError(f"did not confirm {provider}/{model} as current.")
    except TetherError as exc:
        raise TetherError(f"created chat {chat} but {exc} No step was sent.") from exc
    return chat


def launch_on(store: OutcomeStore, step_id: str, machine: str, *, registry: WorktreeRegistry,
              worktrees_root: Path, repos_root: Path, model: Optional[str] = None) -> Dict[str, Any]:
    """Start a new agent on the step on `machine`, and point the step at its chat.

    Nothing is sent unless that computer would find what is here: the step as the remote
    publishes it and the commits its state of play names. The tree is never pushed here."""
    def result(problems: List[str], chat: Optional[str] = None, where: str = machine,
               started: Optional[bool] = False, note: str = "") -> Dict[str, Any]:
        return {"ok": not problems, "chat": chat, "machine": where, "problems": problems, "started": started,
                **({"note": note} if note else {})}

    # Asked first: without Tether no other reason matters, and nothing here needs fetching to say so.
    if not tether_enabled():
        return result([f"Starting an agent on another computer needs Tether. {NOT_SET_UP}", GET_TETHER])
    tree, why, revision = bring_tree(store)
    if tree == "unreachable":
        return result([why])
    if tree == "local-only":
        return result(["This step is in outcomes kept only on this computer, so another one cannot get it. "
                       "A project's outcomes are published with `outcomes project push`."])
    node = store.get_node(step_id)
    problems: List[str] = []
    for changed, title in unpublished_steps(store, step_id, revision).items():
        what = "This step" if changed == step_id else f"“{title}” ({changed})"
        problems.append(f"{what} has changes the other computer would not see. Review `outcomes project push --preview` "
                        "and, only if sharing is appropriate, run `outcomes project push` before trying again.")
    if hold := handoff_hold(store, node):
        return result([*problems, hold])
    if problems:
        return result(problems)
    problems += not_on_remote(store, node, registry=registry, worktrees_root=worktrees_root, repos_root=repos_root)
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
    if model is not None:
        chosen = for_model(chosen, model)
    if not chosen["canTake"]:
        return result([f"{machine} cannot take the work. {chosen['reason']}"])

    title = " ".join(str(node.get("title") or step_id).split())
    # Tether titles the chat with the first 60 characters of its message, lines joined, so the
    # step's title leads and the sentence after it is longer than that cut; the mark the
    # receiving extension acts on is the last line.
    text = f"{title}: {TAKE_UP}\n[outcome:{step_id} {origin}]"
    url = member_url(chosen["address"], chosen["port"] or 80)
    before = _chats(url, machine)
    where, note, failed = machine, "", ""
    client = TetherClient(url, timeout=START_TIMEOUT)
    chat = None
    if model is not None:
        if before is None:
            return result([f"Cannot verify which chats already exist on {machine}. No step was sent."])
        try:
            chat = _prepare_chat(client, machine, before, *model.split("/", 1))
            # Creating a chat can outlast the offer. Never spend a stale
            # allowance or change providers to complete the handoff.
            _require_route(machine, *model.split("/", 1))
        except TetherError as exc:
            return result([f"{machine} {exc}"], chat)
    # Preparation can take minutes. A pause during that wait must win, even
    # when only a local checkpoint changed and the public tree is identical.
    if hold := handoff_hold(store, store.get_node(step_id)):
        return result([hold], chat)
    if changed := unpublished_steps(store, step_id, revision):
        return result([f"Assignment changed while preparing the agent: {', '.join(changed)}. "
                       "Check the context packs before retrying. No step was sent."], chat)
    if chat is not None:
        try:
            reply = client.post_json(f"/chats/{chat}/say", {"text": text})
        except TetherError as exc:
            return result([f"{machine} {exc} Check chat {chat} before retrying."], chat, started=exc.started)
        if reply.get("id") != chat or reply.get("peer") != machine:
            return result([f"Check chat {chat} on {machine} before retrying. Its receipt did not match."],
                          chat, started=None)
        note = f"Tether confirmed {model} on {machine} before sending the step."
    else:
        try:
            reply = client.start_chat(text)
        except TetherError as exc:
            if exc.started is False:
                return result([f"{machine} {exc}"])
            chat, failed = "", f"{machine} {exc}"
        else:
            chat = str(reply.get("id") or "")
            where = str(reply.get("peer") or machine)
            failed = "" if chat else f"{machine} did not name the chat it started."
    if failed:
        # It may have been started all the same: a new chat there, titled as this one would be.
        begins = " ".join(f"{title}: {TAKE_UP}".split())[:60].rstrip()
        after = None if before is None else _chats(url, machine)
        new = [cid for cid, said in (after or {}).items() if cid not in before and said.startswith(begins)]
        if len(new) != 1:
            return result([failed, f"Look at the chats on {machine} before trying again."], started=None)
        chat = new[0]
        note = f"{machine} answered late or not properly; its list of chats shows that the agent was started."
    problems = [] if where == machine else [f"The chat was started on {where}, not on {machine}."]
    try:
        refs.add(store, step_id, [f"chat:{chat}"])
    except OutcomeError as exc:
        problems.append(f"The step could not be pointed at chat {chat}: {exc}")
    return result(problems, chat, where, started=True, note=note)
