"""A project's outcomes live in its own repository.

The tree is kept on a branch of the repository called `outcomes`. It is committed
like anything else in the repository and pushed and cloned with it, so "commit and
push" covers it and another machine or person gets it from the same remote.

It is a branch of its own, not files beside the code, because a step's state must
be the same whichever code branch is checked out: files on code branches would
give every branch its own version of the tree and fill code commits with status
edits. Its working files are a linked worktree of the repository under
`~/.outcomes/projects/`, so no code checkout ever sees them, and every checkout
of the repository finds the same tree through the repository itself.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List, Optional, Tuple

from .remote import StepFailed, _git, _git_ok, _save_uncommitted, merge_store
from .store import OutcomeStore

BRANCH = "outcomes"
_REMOTE_REF = "refs/outcomes/remote"


class ProjectError(Exception):
    """The repository's outcomes could not be set up or shared; the message says why."""


def project_store(path: Path) -> Optional[Path]:
    """The folder holding the outcomes of the project `path` is in: the worktree of
    its repository that has the `outcomes` branch checked out. The repository knows
    it, so every checkout of it answers the same. None when the project keeps no
    outcomes of its own, or `path` is in no repository."""
    if not path.is_dir():
        return None
    listed = _git(path, "worktree", "list", "--porcelain", check=False)
    folder: Optional[str] = None
    for line in listed.splitlines():
        if line.startswith("worktree "):
            folder = line[len("worktree "):]
        elif line == f"branch refs/heads/{BRANCH}" and folder and Path(folder).is_dir():
            return Path(folder)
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


def start(path: Path, *, home: Optional[Path] = None, adopt: Optional[Path] = None) -> Tuple[str, Path]:
    """Make the repository `path` is in keep its own outcomes. Returns how and where:

    - `already`: it does.
    - `attached`: the branch was there without its working files (a fresh clone that
      fetched every branch, or the folder was removed).
    - `cloned`: the branch was on the remote; this machine now has it.
    - `adopted`: the tree at `adopt` was brought in with its history.
    - `new`: an empty tree was started.
    """
    home = home or Path.home()
    existing = project_store(path)
    if existing:
        return "already", existing
    repo = _repository(path)
    dest = _new_folder(home, repo.name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        _git(repo, "worktree", "prune")
        how = "attached"
        if not _git_ok(repo, "show-ref", "--verify", "-q", f"refs/heads/{BRANCH}"):
            if adopt is not None:
                _git(repo, "fetch", "-q", str(adopt), f"HEAD:refs/heads/{BRANCH}")
                how = "adopted"
            elif _git_ok(repo, "fetch", "-q", "origin", f"refs/heads/{BRANCH}:refs/heads/{BRANCH}"):
                how = "cloned"
            else:
                _git(repo, "worktree", "add", "-q", "--orphan", "-b", BRANCH, str(dest))
                OutcomeStore(dest)  # lays the store out; the first commit is ours to make
                _git(dest, "add", "-A")
                _git(dest, "commit", "-q", "-m", "Initialize outcomes store")
                return "new", dest
        _git(repo, "worktree", "add", "-q", str(dest), BRANCH)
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
        _save_uncommitted(store_dir)
        store = OutcomeStore(store_dir)
        before = _git(store_dir, "rev-parse", "HEAD")
        theirs = ""
        if _git_ok(store_dir, "fetch", "-q", remote, f"+refs/heads/{BRANCH}:{_REMOTE_REF}"):
            theirs = _git(store_dir, "rev-parse", _REMOTE_REF)
            merge_store(store, _REMOTE_REF, "the remote")
        head = _git(store_dir, "rev-parse", "HEAD")
        count = len(store.list_nodes(include_archived=True))
        steps = f"{count} step{'' if count == 1 else 's'}"
        took = "brought in what the remote had; " if head != before else ""
        if not push:
            return ("done" if head != before else "skipped"), (f"{took}{steps} here" if theirs else f"the remote has no outcomes yet; {steps} here")
        if head == theirs:
            return ("done" if head != before else "skipped"), f"{took}the remote has the same {steps}"
        pushed = _git_ok(store_dir, "push", "-q", remote, f"{head}:refs/heads/{BRANCH}")
        if not pushed:
            raise ProjectError(f"Could not push the outcomes to {remote}. If someone pushed in between, run this again.")
        return "done", f"{took}pushed {steps} to {remote}, branch {BRANCH}"
    except StepFailed as exc:
        raise ProjectError(str(exc)) from exc
