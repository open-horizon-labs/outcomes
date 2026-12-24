"""Where a step's work stands, and bringing this computer to it.

A step carries one statement, `stateOfPlay`: where the work stands, what comes next and
the commit each repository is on. It is published with the step, so it names no
computer, folder or session. `record` writes it; `take` brings a computer to it.
Nothing local is reset or deleted here: when this computer and the statement disagree,
that is said and left as it is.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from .copies import TREE_REF, address, origin_address
from .hydration import HydrationError, WorktreeRegistry, _ensure_worktree, default_host_id, recorded_work
from .project import ProjectError, _repository, project_store, repository_id, share, start
from .store import OutcomeStore, ValidationError, _scrub_secret_url, utc_now

_FETCH_SECONDS = 120
_CLONE_SECONDS = 900


def _git(repo: Path, *args: str, timeout: Optional[int] = None) -> "subprocess.CompletedProcess[str]":
    """git that fails, and never waits at a password prompt nobody sees."""
    try:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, stdin=subprocess.DEVNULL, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(args, 124, "", f"git {args[0]} did not finish in {timeout} seconds")


def _why(res: "subprocess.CompletedProcess[str]") -> str:
    lines = [line.strip() for line in res.stderr.splitlines() if line.strip()]
    said = next((line for line in lines if line.startswith(("fatal:", "error:"))), lines[0] if lines else "git failed")
    return _scrub_secret_url(said.removeprefix("fatal: ").removeprefix("error: ")).rstrip(".")


def _rev(repo: Path, ref: str) -> str:
    res = _git(repo, "rev-parse", "-q", "--verify", f"{ref}^{{commit}}")
    return res.stdout.strip() if res.returncode == 0 else ""


def _within(repo: Path, older: str, newer: str) -> bool:
    return _git(repo, "merge-base", "--is-ancestor", older, newer).returncode == 0


def _on_branch(checkout: Path) -> str:
    """"" when no branch is checked out."""
    return _git(checkout, "symbolic-ref", "-q", "--short", "HEAD").stdout.strip()


def _has_origin(repo: Path) -> bool:
    return _git(repo, "remote", "get-url", "origin").returncode == 0


def _dirty(checkout: Path, repo: Dict[str, Any]) -> bool:
    # The skills linked into a checkout for its agent are not the user's work.
    linked = [f":(exclude,literal).agents/skills/{skill}" for skill in repo.get("skills") or []]
    return bool(_git(checkout, "status", "--porcelain", "-uall", "--", ".", *linked).stdout.strip())


def checkout_of(registry: WorktreeRegistry, worktrees_root: Path, step_id: str, name: str) -> Optional[Path]:
    """This step's own checkout of a repository on this computer, if there is one."""
    for path in (registry.resolve(step_id, default_host_id(), name), worktrees_root / step_id / name):
        if path and (path / ".git").exists():
            return path
    return None


# -- Recording -------------------------------------------------------------------


def _not_elsewhere(name: str, checkout: Path, branch: str, commit: str, repo: Dict[str, Any]) -> List[str]:
    """What another computer will not get from this checkout."""
    said = []
    if _dirty(checkout, repo):
        said.append(f"{name}: the uncommitted changes in {checkout} stay on this computer. Commit and push them to pass them on.")
    if not _has_origin(checkout):
        said.append(f"{name}: it has no `origin` remote, so commit {commit[:12]} cannot reach another computer.")
        return said
    fetched = _git(checkout, "fetch", "-q", "origin", timeout=_FETCH_SECONDS)
    listed = _git(checkout, "ls-remote", "--heads", "origin", timeout=_FETCH_SECONDS)
    if fetched.returncode or listed.returncode:
        said.append(f"{name}: the remote could not be reached, so it is not known whether it has commit {commit[:12]} "
                    f"({_why(fetched if fetched.returncode else listed)}).")
        return said
    tips = [tip for tip in (line.split("\t")[0] for line in listed.stdout.splitlines()) if _rev(checkout, tip)]
    if not any(_within(checkout, commit, tip) for tip in tips):
        said.append(f"{name}: commit {commit[:12]} is not on the remote. Run `git -C {checkout} push origin {branch}` "
                    "so another computer can get it.")
    return said


def _after(stamp: str) -> str:
    moment = datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ") + timedelta(seconds=1)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def record(store: OutcomeStore, step_id: str, *, stands: str, next_step: str, blocker: str = "",
           registry: WorktreeRegistry, worktrees_root: Path) -> Tuple[Dict[str, Any], List[str]]:
    """Replace the step's state of play, filling `work` from this step's checkouts here.
    Returns it with a line for each thing another computer will not get."""
    stands, next_step, blocker = stands.strip(), next_step.strip(), blocker.strip()
    if not stands or not next_step:
        raise ValidationError("A state of play needs both where the work stands and what comes next.")
    node = store.get_node(step_id)
    here: Dict[str, Dict[str, str]] = {}
    notes: List[str] = []
    unread: Dict[str, str] = {}
    for repo in node.get("repos") or []:
        name = repo["name"]
        checkout = checkout_of(registry, worktrees_root, step_id, name)
        commit = _rev(checkout, "HEAD") if checkout else ""
        branch = _on_branch(checkout) if checkout else ""
        if not commit:
            unread[name] = f"{name}: this step has no checkout of it here"
        elif not branch:
            unread[name] = f"{name}: {checkout} is on no branch"
        else:
            here[name] = {"repo": name, "branch": branch, "commit": commit}
            notes += _not_elsewhere(name, checkout, branch, commit, repo)
    with store.exclusive():
        node = store.get_node(step_id)
        previous = node.get("stateOfPlay") or {}
        # What this computer cannot see has not changed because it cannot see it.
        earlier = {entry.get("repo"): entry for entry in previous.get("work") or []}
        work = [here.get(r["name"]) or earlier.get(r["name"]) for r in node.get("repos") or []]
        at = utc_now()
        if previous.get("at") and at <= previous["at"]:
            at = _after(previous["at"])
        state: Dict[str, Any] = {"stands": stands, "next": next_step, "work": [w for w in work if w], "at": at}
        if blocker:
            state["blocker"] = blocker
        node["stateOfPlay"] = state
        store._write_node(step_id, node, f"outcome: state of play {step_id}", store.revision())
    for name, why in unread.items():
        kept = earlier.get(name)
        notes.append(f"{why}, so " + (f"the earlier recorded commit {kept['commit'][:12]} is kept."
                                      if kept else "no commit of it was recorded."))
    return state, notes


def code_line(node: Dict[str, Any], registry: WorktreeRegistry, worktrees_root: Path) -> str:
    """One line when this computer's code is not at the recorded commit, else ""."""
    apart = []
    for entry in (node.get("stateOfPlay") or {}).get("work") or []:
        name, commit = entry.get("repo"), str(entry.get("commit") or "")
        checkout = checkout_of(registry, worktrees_root, node["id"], str(name))
        head = _rev(checkout, "HEAD") if checkout else ""
        if head != commit:
            past = ", past it" if head and _within(checkout, commit, head) else ""
            apart.append(f"{name} is at {head[:12]}{past}" if head else f"{name} has no checkout here")
    if not apart:
        return ""
    return (f"This machine's code is not at the recorded commit: {', '.join(apart)}. "
            f"`outcomes take {node['id']}` says what to do.")


# -- Taking a step up ---------------------------------------------------------------


def _addresses(url: str) -> Set[str]:
    """The URL as written and as this computer's git rewrites it (`url.*.insteadOf`)."""
    rewritten = _git(Path("/"), "ls-remote", "--get-url", "--", url).stdout.strip()
    return {a for a in (address(url), address(rewritten)) if a}


def _is_of(checkout: Path, wanted: Set[str]) -> bool:
    written = _git(checkout, "config", "--get", "remote.origin.url").stdout.strip()
    return bool(wanted & {address(written), origin_address(checkout)})


def find_checkout(url: str, repos_root: Path, home: Path) -> Optional[Path]:
    """This computer's checkout of the repository at `url`: the one that keeps its
    outcomes tree, else one among the repositories folder."""
    wanted = _addresses(url)
    for tree in sorted((home / ".outcomes" / "projects").glob("*")):
        if (tree / ".revision").is_file() and _is_of(tree, wanted):
            return _repository(tree)
    if repos_root.is_dir():
        for folder in sorted(repos_root.iterdir()):
            if not folder.name.startswith(".") and (folder / ".git").exists() and _is_of(folder, wanted):
                return folder
    return None


def _clone(url: str, repos_root: Path, name: str) -> Tuple[Optional[Path], str]:
    """Clone beside the other repositories, appearing there only once it is whole."""
    if Path(name).name != name or name in ("", ".", ".."):
        return None, f"'{name}' cannot be used as a folder name"
    repos_root.mkdir(parents=True, exist_ok=True)
    dest, n = repos_root / name, 1
    while dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        n += 1
        dest = repos_root / f"{name}-{n}"
    with tempfile.TemporaryDirectory(dir=repos_root, prefix=f".{name}-clone-") as scratch:
        made = Path(scratch) / name
        res = _git(repos_root, "clone", "-q", "--", url, str(made), timeout=_CLONE_SECONDS)
        if res.returncode:
            return None, _why(res)
        os.replace(made, dest)
    return dest, ""


def _base_checkout(repo: Dict[str, Any], repos_root: Path, known: Optional[Path], home: Path) -> Tuple[Optional[Path], str]:
    """The checkout a step's worktree of this repository is made from, cloned if missing."""
    name, url = repo["name"], str(repo.get("origin") or "")
    local = Path(repo["localPath"]).expanduser() if repo.get("localPath") else None
    if local and local.is_dir():
        return local.resolve(), ""
    if known and url and _is_of(known, _addresses(url)):
        return known, ""
    named = repos_root / name
    if (named / ".git").exists() or (not url and named.is_dir()):
        return named, ""
    if not url:
        return None, (f"{name}: this computer has no checkout of it, and the step names no origin to clone it from. "
                      f"Put a checkout at {named}, then take the step again.")
    found = find_checkout(url, repos_root, home)
    if found:
        return found, ""
    made, why = _clone(url, repos_root, name)
    return made, "" if made else f"{name}: it could not be cloned from {_scrub_secret_url(url)} ({why})."


def _checked_out_at(repo: Path, branch: str) -> str:
    for block in _git(repo, "worktree", "list", "--porcelain").stdout.split("\n\n"):
        fields = block.splitlines()
        if f"branch refs/heads/{branch}" in fields and not any(f.startswith("prunable") for f in fields):
            return fields[0].removeprefix("worktree ")
    return ""


def _relation(repo: Path, commit: str, tip: str) -> str:
    """How a local commit stands to the recorded one: `ready`, `ahead`, `behind` or `diverged`."""
    if tip == commit:
        return "ready"
    if _within(repo, commit, tip):
        return "ahead"
    return "behind" if _within(repo, tip, commit) else "diverged"


def _apart(name: str, branch: str, commit: str, where: Path) -> str:
    return (f"{name}: {branch} in {where} and the recorded commit {commit[:12]} have gone different ways. "
            "Nothing was changed. Bring the two together there, then take the step again.")


def _fast_forward(checkout: Path, name: str, commit: str) -> Tuple[str, str]:
    res = _git(checkout, "merge", "-q", "--ff-only", commit)
    if res.returncode:
        return "diverged", (f"{name}: {checkout} could not be moved to the recorded commit {commit[:12]} ({_why(res)}). "
                            "Commit or set aside what is there, then take the step again.")
    return "ready", ""


def _move_checkout(checkout: Path, repo: Dict[str, Any], branch: str, commit: str) -> Tuple[str, str]:
    """Bring the step's existing checkout to the recorded commit if that loses nothing.
    Returns the state and, when it could not, why."""
    name = repo["name"]
    current, head = _on_branch(checkout), _rev(checkout, "HEAD")
    if current != branch:
        tip = _rev(checkout, f"refs/heads/{branch}")
        # Switching loses nothing when all that is checked out here leads to the recorded commit.
        if (_within(checkout, head, commit) and not _dirty(checkout, repo)
                and (not tip or _relation(checkout, commit, tip) != "diverged")):
            res = _git(checkout, "switch", "-q", branch) if tip else _git(checkout, "switch", "-q", "-c", branch, commit)
            if res.returncode:
                return "diverged", f"{name}: {checkout} could not be switched to {branch} ({_why(res)})."
            current, head = branch, _rev(checkout, "HEAD")
        elif _within(checkout, commit, head):
            return ("ready" if head == commit else "ahead"), ""
        else:
            return "diverged", (f"{name}: {checkout} is on {current or 'no branch'}, without the recorded commit {commit[:12]}. "
                                f"Commit or set aside what is there, switch it to {branch} and take the step again.")
    relation = _relation(checkout, commit, head)
    if relation == "behind":
        return _fast_forward(checkout, name, commit)
    if relation == "diverged":
        return "diverged", _apart(name, branch, commit, checkout)
    return relation, ""


def _add_checkout(base: Path, target: Path, name: str, branch: str, commit: str) -> Tuple[Optional[Path], str, str]:
    """Make the step's checkout at the recorded commit, which `base` has. Returns where
    (None when none was made), the state and why not."""
    tip = _rev(base, f"refs/heads/{branch}")
    relation = _relation(base, commit, tip) if tip else "ready"
    if relation == "diverged":
        return None, relation, _apart(name, branch, commit, base)
    holder = _checked_out_at(base, branch)
    if holder:
        return None, ("diverged" if relation == "behind" else relation), (
            f"{name}: {branch} is already checked out in {holder}, so the step got no checkout of its own. "
            "Switch that folder to another branch, then take the step again.")
    try:
        path, _ = _ensure_worktree(base, target, branch, commit=commit)
    except HydrationError as exc:
        return None, "diverged", f"{name}: {exc}"
    if not tip and _rev(base, f"refs/remotes/origin/{branch}"):
        _git(base, "branch", "-q", f"--set-upstream-to=origin/{branch}", branch)
    if relation == "behind":
        return (path, *_fast_forward(path, name, commit))
    return path, relation, ""


def _take_repo(step_id: str, node: Dict[str, Any], repo: Dict[str, Any], *, registry: WorktreeRegistry,
               worktrees_root: Path, repos_root: Path, known: Optional[Path], home: Path,
               must_reach: bool) -> Tuple[Dict[str, Any], List[str], List[str]]:
    name = repo["name"]
    entry: Dict[str, Any] = {"name": name, "path": None, "branch": None, "commit": None, "state": "ready"}
    notes: List[str] = []
    try:
        recorded_branch, commit = recorded_work(node, name)
    except HydrationError as exc:
        return {**entry, "state": "missing-commit"}, [str(exc)], notes
    branch = recorded_branch or repo.get("branch") or f"outcome/{step_id}"
    entry.update(branch=branch, commit=commit or None)

    checkout = checkout_of(registry, worktrees_root, step_id, name)
    source = checkout
    if not source:
        source, why = _base_checkout(repo, repos_root, known, home)
        if not source:
            return {**entry, "state": "no-origin"}, [why], notes
    if not (source / ".git").exists():
        entry["path"] = str(source)
        if not commit:
            return entry, [], notes
        return {**entry, "state": "no-origin"}, [
            f"{name}: {source} is not a git checkout, so commit {commit[:12]} cannot be checked out there."], notes

    problems: List[str] = []
    origin = _has_origin(source)
    unreached = ""
    if origin:
        res = _git(source, "fetch", "-q", "origin", timeout=_FETCH_SECONDS)
        if res.returncode:
            unreached = _why(res)
        elif commit and not _rev(source, commit):
            # A clone of one branch does not fetch the others by itself.
            _git(source, "fetch", "-q", "origin", f"+refs/heads/{branch}:refs/remotes/origin/{branch}", timeout=_FETCH_SECONDS)
    if unreached:
        said = f"{name}: its remote could not be reached, so this may be out of date ({unreached})."
        (problems if commit or must_reach else notes).append(said)

    if commit and not _rev(source, commit):
        entry["path"] = str(checkout) if checkout else None
        entry["state"] = "missing-commit" if origin else "no-origin"
        if unreached:
            problems.append(f"{name}: commit {commit[:12]} is not on this computer and could not be fetched.")
        elif origin:
            problems.append(f"{name}: commit {commit[:12]} is not on this computer and the remote does not have it. "
                            f"Where the work was done, run `git push origin {branch}`, then take the step again.")
        else:
            problems.append(f"{name}: commit {commit[:12]} is not here, and {source} has no `origin` remote to fetch it from.")
        return entry, problems, notes

    path: Optional[Path] = checkout
    if not commit:
        if not checkout:
            try:
                path, warning = _ensure_worktree(source, worktrees_root / step_id / name, branch)
            except HydrationError as exc:
                return {**entry, "state": "diverged"}, [*problems, f"{name}: {exc}"], notes
            if warning:
                notes.append(warning)
        entry["branch"] = _on_branch(path) or None
        entry["commit"] = _rev(path, "HEAD") or None
    elif checkout:
        entry["state"], why = _move_checkout(checkout, repo, branch, commit)
        problems += [why] if why else []
        entry["branch"] = _on_branch(checkout) or None
    else:
        path, entry["state"], why = _add_checkout(source, worktrees_root / step_id / name, name, branch, commit)
        problems += [why] if why else []

    if path:
        entry["path"] = str(path)
        if path != source or _rev(path, "HEAD"):
            registry.bind(step_id, default_host_id(), name, path)
    if commit and origin and not unreached:
        more = _git(source, "rev-list", "--count", f"{commit}..refs/remotes/origin/{branch}").stdout.strip()
        if more not in ("", "0"):
            notes.append(f"{name}: the remote's {branch} has commits after the recorded one ({more}).")
    return entry, problems, notes


def _bring_tree(store: OutcomeStore) -> Tuple[str, str]:
    """Merge in what the remote has of the tree. Returns `current`, `unreachable` or
    `local-only`, and what went wrong."""
    root = store.root
    # Only a repository's own tree is shared; the tree of a computer is not.
    if not (root / ".git").is_file() or not _has_origin(root):
        return "local-only", ""
    listed = _git(root, "ls-remote", "--refs", "origin", TREE_REF, "refs/heads/outcomes", timeout=_FETCH_SECONDS)
    if listed.returncode:
        return "unreachable", f"The remote that shares these outcomes could not be reached, so they may be out of date ({_why(listed)})."
    if not listed.stdout.strip():
        return "local-only", ""
    try:
        share(root, push=False)
    except ProjectError as exc:
        return "unreachable", f"What the remote has of these outcomes could not be brought in: {exc}"
    return "current", ""


def _published(store: OutcomeStore, step_id: str) -> bool:
    return any(_git(store.root, "cat-file", "-e", f"{ref}:nodes/{step_id}.json").returncode == 0
               for ref in ("refs/outcomes/remote", "refs/outcomes/remote-legacy"))


def _result(store: Optional[Path], tree: str, repos: List[Dict[str, Any]], folder: Optional[str],
            problems: List[str]) -> Dict[str, Any]:
    return {"ok": not problems, "folder": folder, "tree": tree, "store": str(store) if store else None,
            "repos": repos, "problems": problems}


def take(store: OutcomeStore, step_id: str, *, registry: WorktreeRegistry, worktrees_root: Path, repos_root: Path,
         home: Optional[Path] = None, known: Optional[Path] = None,
         shared: bool = False) -> Tuple[Dict[str, Any], List[str]]:
    """Bring this computer to the step: the remote's tree, then each repository's checkout
    at the recorded commit. Returns the result and lines worth saying that stop nothing.

    `known` is a checkout already found for the project. With `shared` the step has to come
    from the remote: one only this computer holds is not taken up."""
    home = home or Path.home()
    tree, why = _bring_tree(store)
    try:
        node = store.get_node(step_id)
    except ValidationError as exc:
        if not shared:
            raise
        return _result(store.root, tree, [], None, [line for line in (why, str(exc)) if line]), []
    recorded = bool(node.get("stateOfPlay"))
    problems: List[str] = []
    notes: List[str] = []
    if why:
        (problems if recorded or shared else notes).append(why)
    if shared and tree != "unreachable" and (tree == "local-only" or not _published(store, step_id)):
        tree = "local-only"
        problems.append("This step is only in the outcomes kept on this computer, so another one cannot get it. "
                        "Run `outcomes project push` on the computer that wrote it.")

    repos: List[Dict[str, Any]] = []
    folder = None
    for repo in node.get("repos") or []:
        entry, more_problems, more_notes = _take_repo(
            step_id, node, repo, registry=registry, worktrees_root=worktrees_root, repos_root=repos_root,
            known=known, home=home, must_reach=shared)
        repos.append(entry)
        problems += more_problems
        notes += more_notes
        if entry["path"] and (folder is None or repo.get("role") == "primary"):
            folder = entry["path"]
    return _result(store.root, tree, repos, folder, problems), notes


def take_from(url: str, step_id: str, *, registry: WorktreeRegistry, worktrees_root: Path, repos_root: Path,
              cwd: Path, store_dir: Optional[Path] = None,
              home: Optional[Path] = None) -> Tuple[Dict[str, Any], List[str]]:
    """`take` from any folder, for the project whose repository is at `url`: its checkout
    is found or cloned, and its outcomes tree started there as `project init` does."""
    home = home or Path.home()
    shown = _scrub_secret_url(url)
    if url.startswith("-") or not address(url):
        return _result(None, "unreachable", [], None, [f"'{shown}' is not the address of a repository."]), []
    try:
        here = bool(repository_id(cwd)) and _is_of(cwd, _addresses(url))
        checkout = _repository(cwd) if here else find_checkout(url, repos_root, home)
        store_dir = store_dir or (project_store(checkout, home) if checkout else None)
        if not store_dir:
            # Ask before making anything: `start` would otherwise begin an empty tree.
            listed = _git(checkout or Path("/"), "ls-remote", "--refs", "--", "origin" if checkout else url,
                          TREE_REF, "refs/heads/outcomes", timeout=_FETCH_SECONDS)
            if listed.returncode:
                return _result(None, "unreachable", [], None,
                               [f"{shown} could not be reached ({_why(listed)}). Check the address and your access to it."]), []
            if not listed.stdout.strip():
                return _result(None, "local-only", [], None, [
                    f"{shown} has no outcomes, so a step kept on the computer that wrote it cannot be taken up here. "
                    "Run `outcomes project push` there."]), []
            if not checkout:
                folder = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1].removesuffix(".git")
                checkout, why = _clone(url, repos_root, folder)
                if not checkout:
                    return _result(None, "unreachable", [], None, [f"{shown} could not be cloned ({why})."]), []
            store_dir = start(checkout, home=home)[1]
        store = OutcomeStore(store_dir)
        return take(store, step_id, registry=registry, worktrees_root=worktrees_root, repos_root=repos_root,
                    home=home, known=checkout, shared=True)
    except ProjectError as exc:
        return _result(store_dir, "unreachable", [], None, [str(exc)]), []
