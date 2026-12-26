"""The project's shared tree is a commit history, not a code branch.

The local ref follows the data worktree's detached HEAD, not vice versa:
Git requires a symbolic HEAD to point to a branch. The remote ref is an
ordinary commit pointer. Ordinary clones need an explicit fetch.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .copies import TREE_REF, origin_address, saved_copy
from .public import new_text, public_file
from .store import OutcomeStore
from .treemerge import StepFailed, _blob, _different_work, _git, _git_env, _git_ok, _save_uncommitted, merge_store

_LEGACY = "refs/heads/outcomes"
_REMOTE_REF = "refs/outcomes/remote"
_COPY_REF = "refs/outcomes/copy"


class ProjectError(Exception):
    """The repository's outcomes could not be set up or shared; the message says why."""


def project_store(path: Path, home: Optional[Path] = None) -> Optional[Path]:
    """Find the project's tree: the shared data worktree of this checkout's repository,
    including installations awaiting migration, else the tree another checkout of the
    same project keeps on this computer."""
    if not path.is_dir():
        return None
    listed = _git(path, "worktree", "list", "--porcelain", "-z", check=False)
    legacy = None
    for record in listed.split("\0\0"):
        fields = record.split("\0")
        if not fields[0].startswith("worktree "):
            continue
        root = Path(fields[0][len("worktree "):])
        if not (root / ".git").is_file() or not (root / ".revision").is_file():
            continue
        if "detached" in fields:
            if _git(root, "symbolic-ref", "-q", TREE_REF, check=False) == _worktree_head(root):
                return root
        elif f"branch {TREE_REF}" in fields:
            return root
        elif f"branch {_LEGACY}" in fields and _is_tree(root, "HEAD"):
            legacy = root
    origin = "" if legacy else origin_address(path)
    if not origin:
        return legacy
    trees = sorted(((home or Path.home()) / ".outcomes" / "projects").glob("*"))
    found = [tree for tree in trees if (tree / ".revision").is_file() and origin_address(tree) == origin]
    if len(found) > 1:
        raise ProjectError(f"{origin} has more than one outcomes tree on this computer: {', '.join(map(str, found))}. "
                           "Set OUTCOMES_STORE to the one you mean.")
    return found[0] if found else None


def repository_id(path: Path) -> str:
    """The same for every checkout of a repository; "" outside one."""
    if not path.is_dir():
        return ""
    return _git(path, "rev-parse", "--path-format=absolute", "--git-common-dir", check=False)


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


def _worktree_head(root: Path) -> str:
    admin = Path(_git(root, "rev-parse", "--absolute-git-dir"))
    if admin.parent.name != "worktrees":
        raise ProjectError(f"{root} is not a linked Outcomes worktree.")
    return f"worktrees/{admin.name}/HEAD"


def _link(root: Path) -> None:
    # The ref follows every commit, including those made by other processes.
    # Keep Git from pruning its target if the data directory is temporarily absent.
    target = _worktree_head(root)
    if not Path(_git(root, "rev-parse", "--path-format=absolute", "--git-path", "locked")).exists():
        _git(root, "worktree", "lock", "--reason", "Active Outcomes tree", str(root))
    _git(root, "symbolic-ref", TREE_REF, target)


def _migrate(store: OutcomeStore) -> None:
    """Detach the existing worktree without changing its index, files or history."""
    root = store.root
    ref = _git(root, "symbolic-ref", "-q", "HEAD", check=False)
    if not ref and _git(root, "symbolic-ref", "-q", TREE_REF, check=False) == _worktree_head(root):
        return
    if ref not in (_LEGACY, TREE_REF) or not _is_tree(root, ref):
        raise ProjectError(f"{root} is not an Outcomes project worktree.")
    head = _git(root, "rev-parse", "HEAD")
    existing = _git(root, "rev-parse", "--verify", TREE_REF, check=False)
    if existing and existing != head:
        raise ProjectError(f"{TREE_REF} and {_LEGACY} differ locally. Reconcile the two histories before migrating.")
    _git(root, "update-ref", "--no-deref", "HEAD", head)
    _link(root)
    if ref == _LEGACY:
        _git(root, "update-ref", "-d", _LEGACY, head)


def start(path: Path, *, home: Optional[Path] = None, adopt: Optional[Path] = None) -> Tuple[str, Path]:
    """Make the repository `path` is in keep its own outcomes. Returns how and where:

    - `already`: it does.
    - `attached`: the tree was there without its working files.
    - `restored`: the tree was gone from the repository; its copy on this computer was brought back.
    - `cloned`: the tree was on the remote; this machine now has it.
    - `adopted`: the tree at `adopt` was brought in with its history.
    - `new`: an empty tree was started.
    """
    home = home or Path.home()
    existing = project_store(path, home)
    try:
        if existing:
            store = OutcomeStore(existing)
            with store.exclusive():
                _migrate(store)
            return "already", existing
        repo = _repository(path)
        dest = _new_folder(home, repo.name)
        saved = saved_copy(repo, home / ".outcomes")
        dest.parent.mkdir(parents=True, exist_ok=True)
        # If the data folder disappeared, first pin the last commit directly.
        # Pruning the former worktree must not remove the only copy of its HEAD.
        target = _git(repo, "symbolic-ref", "-q", "--no-recurse", TREE_REF, check=False)
        if target:
            if not target.startswith("worktrees/") or not target.endswith("/HEAD"):
                raise ProjectError(f"Unexpected target for {TREE_REF}: {target}")
            pointer = Path(_git(repo, "rev-parse", "--path-format=absolute", "--git-path", target[:-4] + "gitdir"))
            old = Path(pointer.read_text(encoding="utf-8").rstrip("\n")).parent
            if old.exists():
                raise ProjectError(f"Inspect the existing Outcomes worktree in {old} before reattaching it.")
            _git(repo, "update-ref", "--no-deref", TREE_REF, _git(repo, "rev-parse", TREE_REF))
            _git(repo, "worktree", "unlock", str(old))
        _git(repo, "worktree", "prune")
        how = "attached"
        legacy = ""
        if _git_ok(repo, "show-ref", "--verify", "-q", TREE_REF):
            if not _is_tree(repo, TREE_REF):
                raise ProjectError(f"{TREE_REF} is not an Outcomes tree.")
        elif _is_tree(repo, _LEGACY):
            _git(repo, "worktree", "add", "-q", str(dest), "outcomes")
            store = OutcomeStore(dest)
            _migrate(store)
            store.keep_copy()
            return how, dest
        elif saved and not origin_address(repo):
            raise ProjectError(f"A repository that was at {repo} before kept outcomes, and their copy is in {saved}. This one has "
                               "no `origin` to tell whether it is the same project. If it is, run "
                               f"`git fetch '{saved}' {TREE_REF}:{TREE_REF}` and then `outcomes project init`. "
                               "If not, move that copy away first.")
        elif saved:
            _git(repo, "fetch", "-q", "--no-tags", str(saved), f"{TREE_REF}:{TREE_REF}")
            how = "restored"
        elif adopt is not None:
            _git(repo, "fetch", "-q", "--no-tags", str(adopt), f"HEAD:{TREE_REF}")
            how = "adopted"
        else:
            tree = ""
            if _git_ok(repo, "remote", "get-url", "origin"):
                tree, legacy = _fetch_trees(repo, "origin")
            if not tree and not legacy:
                _git(repo, "worktree", "add", "-q", "--orphan", "-b", "outcomes-init", str(dest))
                OutcomeStore(dest)
                _git(dest, "add", "-A")
                first = _git(dest, "commit-tree", _git(dest, "write-tree"), "-m", "Initialize outcomes store")
                _git(dest, "update-ref", "--no-deref", "HEAD", first)
                _link(dest)
                OutcomeStore(dest).keep_copy()
                return "new", dest
            _git(repo, "update-ref", TREE_REF, tree or legacy, "")
            how = "cloned"
        _git(repo, "worktree", "add", "-q", "--detach", str(dest), TREE_REF)
        _link(dest)
        if legacy and legacy != _git(repo, "rev-parse", TREE_REF):
            merge_store(OutcomeStore(dest), legacy, "the legacy branch")
        if how == "cloned":
            _forget_their_computer(OutcomeStore(dest))
        if saved and how == "attached":
            # An older duplicate of the repository can hold an older tree than the copy.
            _git(repo, "fetch", "-q", "--no-tags", str(saved), f"+{TREE_REF}:{_COPY_REF}")
            if not _different_work(dest, _COPY_REF):
                merge_store(OutcomeStore(dest), _COPY_REF, "the saved copy")
            _git(repo, "update-ref", "-d", _COPY_REF)
        OutcomeStore(dest).keep_copy()
    except StepFailed as exc:
        raise ProjectError(str(exc)) from exc
    return how, dest


def _forget_their_computer(store: OutcomeStore) -> None:
    """A tree fetched as the remote has it says nothing about this computer: a folder or a
    command someone else's step carries (publishing leaves both out) is never used here."""
    written = []
    for path in sorted((store.root / "nodes").glob("*.json")):
        node = json.loads(path.read_text(encoding="utf-8"))
        repos = node.get("repos") or []
        clean = [{k: v for k, v in repo.items() if k not in ("localPath", "hydrateCmd")} for repo in repos]
        if clean != repos:
            node["repos"] = clean
            path.write_text(json.dumps(node, indent=2, sort_keys=True) + "\n", encoding="utf-8")
            written.append(path)
    if written:
        store._bump_revision(store.revision(), "outcomes: leave another computer's folders behind", written)


def adopt_machine_store(path: Path, machine_store: Path, *, home: Optional[Path] = None) -> Tuple[str, Path]:
    """Move the tree this machine kept at `machine_store` into the repository `path`
    is in, history included. `machine_store` then becomes a link to the repository's
    tree, so everything that knew the old place (the pane, the omp plugin, other
    machines) keeps working; the old folder is kept beside it, untouched."""
    store = project_store(path, home)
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
        OutcomeStore(machine_store)  # upgraded before the copy, which is then compared with it
        how, dest = start(path, home=home, adopt=machine_store)
        if how == "restored":
            raise ProjectError(f"This repository's own outcomes were brought back from their saved copy, into {dest}; the tree "
                               f"at {machine_store} was not merged into them.")
        if how != "adopted" or _git(dest, "rev-parse", "HEAD^{tree}") != _git(machine_store, "rev-parse", "HEAD^{tree}"):
            raise ProjectError(f"The tree in {dest} does not match {machine_store}; {machine_store} was left in place.")
    except StepFailed as exc:
        raise ProjectError(str(exc)) from exc
    kept = next(c for c in [machine_store.with_name(f"{machine_store.name}.before-{_repository(path).name}{s}")
                            for s in ("", *(f"-{n}" for n in range(2, 100)))] if not c.exists())
    os.rename(machine_store, kept)
    os.symlink(dest, machine_store)
    return "adopted", dest


def _public_files(store_dir: Path) -> Dict[str, bytes]:
    listed = _git(store_dir, "ls-files", "-z").split("\0")
    seen = ((path, public_file(path, (store_dir / path).read_bytes())) for path in listed if path)
    return {path: content for path, content in seen if content is not None}


def _public_tree(store_dir: Path) -> str:
    """Write what readers get of the tree as a git tree and return its id."""
    with tempfile.TemporaryDirectory() as tmp:
        files = Path(tmp) / "files"
        for path, content in _public_files(store_dir).items():
            (files / path).parent.mkdir(parents=True, exist_ok=True)
            (files / path).write_bytes(content)
        env = {**_git_env(), "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        _git(store_dir, f"--work-tree={files}", "add", "-A", "-f", ".", env=env)
        return _git(store_dir, "write-tree", env=env)


def _remote_url(store_dir: Path, remote: str) -> str:
    url = _git(store_dir, "remote", "get-url", remote, check=False)
    if not url:
        raise ProjectError(f"The repository has no remote called {remote} to share its outcomes with.")
    return url


def written_origin(store_dir: Path) -> str:
    """The `origin` address as configured, before this computer's git rewrites it."""
    return _git(store_dir, "config", "--get", "remote.origin.url", check=False)


def _step_content(path: str, content: bytes) -> Dict[str, Any]:
    """A step as published, without which chats it points at: what someone taking it up needs."""
    step = json.loads(public_file(path, content) or b"{}")
    step.pop("updatedAt", None)  # pointing at a chat moves it too
    step["refs"] = [ref for ref in step.get("refs") or [] if not ref.startswith("chat:")]
    return step


def unpublished_steps(store: OutcomeStore, step_id: str, revision: str) -> Dict[str, str]:
    """Public differences in the assignment's lineage or anywhere under it.

    A child can have moved *out* of the local branch, so walking local children
    alone misses a worker the other computer would still see.
    """
    root = store.root
    branch = {step_id}
    branch.update(n["id"] for n in store.descendants_of(step_id, include_archived=True))
    scope = branch.union(n["id"] for n in store.ancestors(step_id))
    changed = _git(root, "diff", "--no-renames", "--name-only", "-z", revision, "--", "nodes/")
    missing = {}
    for path in changed.split("\0"):
        if not path.endswith(".json"):
            continue
        name = Path(path).stem
        before = _blob(root, revision, path)
        published = _step_content(path, before) if before is not None else {}
        if name not in scope and published.get("parentId") not in branch:
            continue
        local = root / path
        current = _step_content(path, local.read_bytes()) if local.is_file() else {}
        if published != current:
            missing[name] = current.get("title") or published.get("title") or name
    return missing


def preview(store_dir: Path, *, remote: str = "origin") -> str:
    """The text a push would show to readers of the remote who do not see it now."""
    try:
        url = _remote_url(store_dir, remote)
        theirs, legacy = _fetch_trees(store_dir, remote)
        found = [new_text(public_file(path, _blob(store_dir, theirs or legacy, path)), content)
                 for path, content in _public_files(store_dir).items() if path.startswith("nodes/")]
    except StepFailed as exc:
        raise ProjectError(str(exc)) from exc
    steps = [lines for lines in found if lines]
    if not steps:
        return f"A push would show readers of {url} nothing new."
    body = "\n".join(line for lines in steps for line in lines)
    return f"A push would show everyone who can read {url} this, in {len(steps)} step{'' if len(steps) == 1 else 's'}:\n{body}"


def share(store_dir: Path, *, push: bool = True, publish: bool = False, replace_history: bool = False,
          remote: str = "origin") -> Tuple[str, str]:
    """Bring in what the repository's remote has of the tree, merging step by step so
    nothing either side recorded is lost, and (with `push`) publish the result: what
    `public_file` lets readers have, in a history of its own. A remote without a tree gets
    its first one only with `publish`: it may be someone else's repository. With
    `replace_history` the remote keeps no earlier version. Returns a status (`done`,
    `skipped`) and a line."""
    try:
        url = _remote_url(store_dir, remote)
        theirs, legacy = _fetch_trees(store_dir, remote)
        if push and not publish and not theirs and not legacy:
            raise ProjectError(f"{url} has no outcomes yet, so nothing was pushed. Pushing shows these notes to everyone "
                               "who can read that repository; `outcomes project push --preview` prints them. If its owner "
                               "decides to publish them, run `outcomes project push --publish` once; otherwise keep them on this computer.")
        store = OutcomeStore(store_dir)
        with store.exclusive():
            _migrate(store)
            _save_uncommitted(store_dir)
            store.keep_copy()
            before = _git(store_dir, "rev-parse", "HEAD")
            if theirs:
                merge_store(store, theirs, "the remote", public_file)
            if legacy and legacy != theirs:
                merge_store(store, legacy, "the legacy branch", public_file)
            head = _git(store_dir, "rev-parse", "HEAD")
            count = len(store.list_nodes(include_archived=True))
            tree = _public_tree(store_dir) if push else ""
        steps = f"{count} step{'' if count == 1 else 's'}"
        took = "brought in what the remote had; " if head != before else ""
        if not push:
            return ("done" if head != before else "skipped"), (f"{took}{steps} here" if theirs or legacy else f"the remote has no outcomes yet; {steps} here")
        # The revision also counts changes readers do not get, so it alone is no news to them.
        if theirs and not replace_history and _git_ok(store_dir, "diff", "--quiet", theirs, tree, "--", ".", ":(exclude).revision"):
            return ("done" if head != before else "skipped"), f"{took}the remote has the same {steps}"
        parent = ["-p", theirs] if theirs and not replace_history else []
        published = _git(store_dir, "commit-tree", tree, *parent, "-m", f"Publish {steps}")
        # The lease is on what was merged above: a push made in between is never overwritten.
        if not _git_ok(store_dir, "push", "-q", f"--force-with-lease={TREE_REF}:{theirs}", remote, f"{published}:{TREE_REF}"):
            raise ProjectError(f"Could not push the outcomes to {remote}. If someone pushed in between, run this again.")
        with store.exclusive():
            # The next merge compares with what was published here.
            _git(store_dir, "merge", "-q", "-s", "ours", "--no-ff", "--allow-unrelated-histories",
                 "-m", "outcomes: published", published)
            store.keep_copy()
        return "done", f"{took}pushed {steps} to {remote} at {TREE_REF}" + (", replacing its history" if replace_history else "")
    except StepFailed as exc:
        raise ProjectError(str(exc)) from exc
