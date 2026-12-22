"""The project's shared tree is a commit history, not a code branch.

The linked data worktree's HEAD names refs/outcomes/tree directly. This keeps
normal commits, merges and the store path intact without putting the tree in
branch listings or `git push --all`. Ordinary clones need an explicit fetch.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional, Tuple

from .remote import StepFailed, _git, _git_ok, _save_uncommitted, merge_store
from .store import OutcomeStore

TREE_REF = "refs/outcomes/tree"
_LEGACY = "refs/heads/outcomes"
_REMOTE_REF = "refs/outcomes/remote"


class ProjectError(Exception):
    """The repository's outcomes could not be set up or shared; the message says why."""


def project_store(path: Path) -> Optional[Path]:
    """Find the shared data worktree, including installations awaiting migration."""
    if not path.is_dir():
        return None
    listed = _git(path, "worktree", "list", "--porcelain", check=False)
    folder: Optional[str] = None
    for line in listed.splitlines():
        if line.startswith("worktree "):
            folder = line[len("worktree "):]
        elif folder and line in (f"branch {TREE_REF}", f"branch {_LEGACY}"):
            root = Path(folder)
            if (root / ".revision").is_file() and (line == f"branch {TREE_REF}" or _is_tree(root, "HEAD")):
                return root
    return None


def _repository(path: Path) -> Path:
    common = _git(path, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False)
    if not common:
        raise ProjectError(f"{path} is not in a git repository, so it has no repository to keep outcomes in.")
    folder = Path(common)
    return folder.parent if folder.name == ".git" else folder


def _new_folder(home: Path, name: str) -> Path:
    base = home / ".outcomes" / "projects"
    candidates: List[Path] = [base / name] + [base / f"{name}-{n}" for n in range(2, 100)]
    return next(c for c in candidates if not c.exists() or not any(c.iterdir()))


def _is_tree(repo: Path, ref: str) -> bool:
    # A code branch is allowed to be called "outcomes". Never adopt it on name alone.
    return _git(repo, "show", f"{ref}:.revision", check=False).isdigit() and set(
        _git(repo, "ls-tree", "--name-only", ref).splitlines()
    ) <= {".revision", ".gitignore", "nodes", "checkpoints", "packs", "sufficiency"}


def _fetch_trees(repo: Path, remote: str) -> Tuple[str, str]:
    """Return the advertised project and legacy tips. Transport failure is not absence."""
    listed = _git(repo, "ls-remote", "--refs", remote, TREE_REF, _LEGACY)
    names = {line.split("\t")[1] for line in listed.splitlines()}
    pairs = [(TREE_REF, _REMOTE_REF), (_LEGACY, _REMOTE_REF + "-legacy")]
    specs = [f"+{src}:{dst}" for src, dst in pairs if src in names]
    if specs:
        _git(repo, "fetch", "-q", "--no-tags", remote, *specs)
    tree = legacy = ""
    if TREE_REF in names:
        if not _is_tree(repo, _REMOTE_REF):
            raise ProjectError(f"{remote} has an invalid Outcomes tree at {TREE_REF}.")
        tree = _git(repo, "rev-parse", _REMOTE_REF)
    if _LEGACY in names and _is_tree(repo, _REMOTE_REF + "-legacy"):
        legacy = _git(repo, "rev-parse", _REMOTE_REF + "-legacy")
    return tree, legacy


def _migrate(store: OutcomeStore) -> None:
    """Move the symbolic HEAD in place, without checking out files over local edits."""
    root = store.root
    ref = _git(root, "symbolic-ref", "HEAD")
    if ref == TREE_REF:
        return
    if ref != _LEGACY or not _is_tree(root, ref):
        raise ProjectError(f"{root} is not an Outcomes project worktree.")
    head = _git(root, "rev-parse", "HEAD")
    existing = _git(root, "rev-parse", "--verify", TREE_REF, check=False)
    if existing and existing != head:
        raise ProjectError(f"{TREE_REF} and {_LEGACY} differ locally. Reconcile the two histories before migrating.")
    if not existing:
        _git(root, "update-ref", TREE_REF, head, "")
    _git(root, "symbolic-ref", "HEAD", TREE_REF)
    _git(root, "update-ref", "-d", _LEGACY, head)


def start(path: Path, *, home: Optional[Path] = None, adopt: Optional[Path] = None) -> Tuple[str, Path]:
    """Make the repository `path` is in keep its own outcomes. Returns how and where:

    - `already`: it does.
    - `attached`: the tree was there without its working files.
    - `cloned`: the tree was on the remote; this machine now has it.
    - `adopted`: the tree at `adopt` was brought in with its history.
    - `new`: an empty tree was started.
    """
    home = home or Path.home()
    existing = project_store(path)
    try:
        if existing:
            store = OutcomeStore(existing)
            with store.exclusive():
                _migrate(store)
            return "already", existing
        repo = _repository(path)
        dest = _new_folder(home, repo.name)
        dest.parent.mkdir(parents=True, exist_ok=True)
        _git(repo, "worktree", "prune")
        how = "attached"
        legacy = ""
        if _git_ok(repo, "show-ref", "--verify", "-q", TREE_REF):
            if not _is_tree(repo, TREE_REF):
                raise ProjectError(f"{TREE_REF} is not an Outcomes tree.")
        elif _is_tree(repo, _LEGACY):
            _git(repo, "worktree", "add", "-q", str(dest), "outcomes")
            _migrate(OutcomeStore(dest))
            return how, dest
        elif adopt is not None:
            _git(repo, "fetch", "-q", "--no-tags", str(adopt), f"HEAD:{TREE_REF}")
            how = "adopted"
        else:
            tree = ""
            if _git_ok(repo, "remote", "get-url", "origin"):
                tree, legacy = _fetch_trees(repo, "origin")
            if not tree and not legacy:
                # Switch the unborn HEAD before the first commit: no branch is created.
                _git(repo, "worktree", "add", "-q", "--orphan", "-b", "outcomes-init", str(dest))
                _git(dest, "symbolic-ref", "HEAD", TREE_REF)
                OutcomeStore(dest)
                _git(dest, "add", "-A")
                _git(dest, "commit", "-q", "-m", "Initialize outcomes store")
                return "new", dest
            _git(repo, "update-ref", TREE_REF, tree or legacy, "")
            how = "cloned"
        _git(repo, "worktree", "add", "-q", "--detach", str(dest), TREE_REF)
        _git(dest, "symbolic-ref", "HEAD", TREE_REF)
        if legacy and legacy != _git(repo, "rev-parse", TREE_REF):
            merge_store(OutcomeStore(dest), legacy, "the legacy branch")
    except StepFailed as exc:
        raise ProjectError(str(exc)) from exc
    return how, dest


def adopt_machine_store(path: Path, machine_store: Path, *, home: Optional[Path] = None) -> Tuple[str, Path]:
    """Move the tree this machine kept at `machine_store` into the repository `path`
    is in, history included. `machine_store` then becomes a link to the repository's
    tree, so everything that knew the old place (the pane, the omp plugin, other
    machines) keeps working; the old folder is kept beside it, untouched."""
    store = project_store(path)
    if machine_store.is_symlink():
        if store and machine_store.resolve() == store.resolve():
            return "already", store
        raise ProjectError(f"{machine_store} already points at another project's outcomes ({machine_store.resolve()}).")
    if store:
        raise ProjectError(f"This repository already keeps outcomes of its own in {store}; the tree at "
                           f"{machine_store} was not merged into it.")
    if not (machine_store / ".git").is_dir():
        raise ProjectError(f"There is no tree at {machine_store} to bring in.")
    try:
        _save_uncommitted(machine_store)
        how, dest = start(path, home=home, adopt=machine_store)
        if how != "adopted" or _git(dest, "rev-parse", "HEAD^{tree}") != _git(machine_store, "rev-parse", "HEAD^{tree}"):
            raise ProjectError(f"The tree in {dest} does not match {machine_store}; {machine_store} was left in place.")
    except StepFailed as exc:
        raise ProjectError(str(exc)) from exc
    kept = next(c for c in [machine_store.with_name(f"{machine_store.name}.before-{_repository(path).name}{s}")
                            for s in ("", *(f"-{n}" for n in range(2, 100)))] if not c.exists())
    os.rename(machine_store, kept)
    os.symlink(dest, machine_store)
    return "adopted", dest


def share(store_dir: Path, *, push: bool = True, remote: str = "origin") -> Tuple[str, str]:
    """Bring in what the repository's remote has of the tree, merging step by step so
    nothing either side recorded is lost, and (with `push`) send the result. Returns a
    status (`done`, `skipped`) and a line."""
    try:
        if not _git(store_dir, "remote", "get-url", remote, check=False):
            raise ProjectError(f"The repository has no remote called {remote} to share its outcomes with.")
        theirs, legacy = _fetch_trees(store_dir, remote)
        store = OutcomeStore(store_dir)
        with store.exclusive():
            _migrate(store)
            _save_uncommitted(store_dir)
            before = _git(store_dir, "rev-parse", "HEAD")
            if theirs:
                merge_store(store, theirs, "the remote")
            if legacy and legacy != theirs:
                merge_store(store, legacy, "the legacy branch")
            head = _git(store_dir, "rev-parse", "HEAD")
            count = len(store.list_nodes(include_archived=True))
        steps = f"{count} step{'' if count == 1 else 's'}"
        took = "brought in what the remote had; " if head != before else ""
        if not push:
            return ("done" if head != before else "skipped"), (f"{took}{steps} here" if theirs or legacy else f"the remote has no outcomes yet; {steps} here")
        if head == theirs:
            return ("done" if head != before else "skipped"), f"{took}the remote has the same {steps}"
        pushed = _git_ok(store_dir, "push", "-q", remote, f"{head}:{TREE_REF}")
        if not pushed:
            raise ProjectError(f"Could not push the outcomes to {remote}. If someone pushed in between, run this again.")
        return "done", f"{took}pushed {steps} to {remote} at {TREE_REF}"
    except StepFailed as exc:
        raise ProjectError(str(exc)) from exc
