"""Where a step's work stands, and bringing this computer to it.

A step carries one statement, `stateOfPlay`: where the work stands, what comes next and
the commit each repository is on. It is published with the step, so it names no
computer, folder or session. `record` writes it; `take` brings a computer to it.

Nothing local is reset, deleted or written over here, whatever the user's git settings
say: when this computer and the statement disagree, that is said and left as it is.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterator, List, NamedTuple, Optional, Tuple

from .copies import TREE_REF, address, is_checkout_of
from .flow import open_blocker
from .hydration import HydrationError, WorktreeRegistry, _ensure_worktree, default_host_id, recorded_work
from .project import ProjectError, _repository, project_store, repository_id, share, start, unpublished_steps
from .store import OutcomeStore, ValidationError, _scrub_secret_url, plain_name, unrecorded_repos, utc_now

try:  # POSIX; elsewhere two takes of one repository are not kept apart
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None

# The whole preparation ends itself before the pane and the omp extension give up on it (30 minutes).
_PREPARE_SECONDS = 1500
_FETCH_SECONDS = 120
_CLONE_SECONDS = 900
# Settings that would let a user's configuration change what happens to their files.
_SAFE = ("-c", "submodule.recurse=false", "-c", "merge.autoStash=false")
_deadline: Optional[float] = None


def _spell(seconds: int) -> str:
    count, unit = (seconds // 60, "minute") if seconds >= 120 else (seconds, "second")
    return f"{count} {unit}{'' if count == 1 else 's'}"


def _stop(proc: "subprocess.Popen[str]", group: bool) -> None:
    """End a git call, with its helpers (ssh, index-pack) when it has a group of its own."""
    for sign in (signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)):
        try:
            os.killpg(proc.pid, sign) if group else proc.send_signal(sign)
            proc.communicate(timeout=5)
            return
        except subprocess.TimeoutExpired:
            continue
        except ProcessLookupError:
            break
    proc.wait()


def _git(repo: Path, *args: str, timeout: Optional[int] = None) -> "subprocess.CompletedProcess[str]":
    """git that fails, and never waits at a password prompt nobody sees. `timeout` marks a
    call that goes over the network; it also ends when the preparation's time is up."""
    group = False
    if timeout is not None:
        if _deadline is not None:
            timeout = max(1, min(timeout, int(_deadline - time.monotonic())))
        # With nobody at a terminal, a group of its own lets every helper be ended together.
        group = os.name == "posix" and not sys.stderr.isatty()
    proc = subprocess.Popen(["git", "-C", str(repo), *_SAFE, *args], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, env={**os.environ, "GIT_TERMINAL_PROMPT": "0"}, stdin=subprocess.DEVNULL,
                            start_new_session=group)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        _stop(proc, group)
        return subprocess.CompletedProcess(args, 124, "",
                                           f"git {args[0]} did not finish in {_spell(timeout or 0)} and was stopped")
    except BaseException:
        _stop(proc, group)
        raise
    return subprocess.CompletedProcess(args, proc.returncode, out, err)


@contextlib.contextmanager
def stoppable() -> Iterator[None]:
    """A caller that gives up (SIGTERM, a closed terminal) unwinds through here, so that
    git is ended and a half-made clone removed."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def stop(signum: int, _frame: Any) -> None:
        raise SystemExit(128 + signum)

    before = {s: signal.signal(s, stop) for s in (signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM))}
    try:
        yield
    finally:
        for sign, handler in before.items():
            signal.signal(sign, handler)


@contextlib.contextmanager
def _budget() -> Iterator[None]:
    global _deadline
    if _deadline is not None:
        yield
        return
    with stoppable():
        _deadline = time.monotonic() + _PREPARE_SECONDS
        try:
            yield
        finally:
            _deadline = None


class _Busy(Exception):
    pass


@contextlib.contextmanager
def _held(home: Path, what: Path) -> Iterator[None]:
    """One take at a time works on `what`; another waits, then finds it done."""
    if fcntl is None:
        yield
        return
    folder = home / ".outcomes" / "locks"
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder / hashlib.sha1(str(what).encode()).hexdigest(), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if _deadline is not None and time.monotonic() >= _deadline:
                    raise _Busy(f"Another take is still working on {what.name}, after {_spell(_PREPARE_SECONDS)}.") from None
                time.sleep(0.1)
        yield
    finally:
        os.close(fd)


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


def _fetch(repo: Path) -> "subprocess.CompletedProcess[str]":
    """Update `refs/remotes/origin/*` and nothing else: a configured refspec or pruning
    setting could otherwise move or delete local branches and tags."""
    return _git(repo, "fetch", "-q", "--refmap=", "--no-prune", "--no-prune-tags", "--no-tags",
                "--no-recurse-submodules", "origin", "+refs/heads/*:refs/remotes/origin/*", timeout=_FETCH_SECONDS)


def _on_remote(repo: Path, commit: str) -> bool:
    listed = _git(repo, "ls-remote", "--heads", "origin", timeout=_FETCH_SECONDS)
    tips = (line.split("\t")[0] for line in listed.stdout.splitlines())
    return any(_rev(repo, tip) and _within(repo, commit, tip) for tip in tips)


def _remote_holds(repo: Path, commit: str) -> Tuple[Optional[bool], str]:
    """Whether a branch of `origin` holds the commit, asked now; None, and why, when it could not be."""
    fetched = _fetch(repo)
    if fetched.returncode:
        return None, _why(fetched)
    return _on_remote(repo, commit), ""


def _unknown_remote(name: str, commit: str, why: str) -> str:
    return f"{name}: the remote could not be reached, so it is not known whether it has commit {commit[:12]} ({why})."


def _default_branch(repo: Path) -> str:
    """The remote's default branch; "" when it cannot be read."""
    for line in _git(repo, "ls-remote", "--symref", "origin", "HEAD", timeout=_FETCH_SECONDS).stdout.splitlines():
        if line.startswith("ref: refs/heads/"):
            return line.removeprefix("ref: refs/heads/").split("\t")[0]
    return ""


def _dirty(checkout: Path, repo: Dict[str, Any]) -> bool:
    # The skills linked into a checkout for its agent are not the user's work.
    linked = [f":(exclude,literal).agents/skills/{skill}" for skill in repo.get("skills") or [] if plain_name(skill)]
    return bool(_git(checkout, "status", "--porcelain", "-uall", "--", ".", *linked).stdout.strip())


def checkout_of(registry: WorktreeRegistry, worktrees_root: Path, step_id: str, name: str) -> Optional[Path]:
    """This step's own checkout of a repository on this computer, if there is one."""
    if not plain_name(name):
        return None
    for path in (registry.resolve(step_id, default_host_id(), name), worktrees_root / step_id / name):
        if path and (path / ".git").exists():
            return path
    return None


# -- Recording -------------------------------------------------------------------


def _not_elsewhere(name: str, step_id: str, checkout: Path, branch: str, commit: str,
                   repo: Dict[str, Any]) -> List[str]:
    """What another computer will not get from this checkout."""
    said = []
    if _dirty(checkout, repo):
        said.append(f"{name}: the uncommitted changes in {checkout} stay on this computer. Commit and push them to pass them on.")
    if not _has_origin(checkout):
        said.append(f"{name}: it has no `origin` remote, so commit {commit[:12]} cannot reach another computer.")
        return said
    there, why = _remote_holds(checkout, commit)
    if there is None:
        said.append(_unknown_remote(name, commit, why))
        return said
    if not there:
        refspec = branch or f"HEAD:refs/heads/outcome/{step_id}"
        said.append(f"{name}: commit {commit[:12]} is not on the remote. Run `git -C {checkout} push origin {refspec}` "
                    "so another computer can get it.")
    if branch and branch == _default_branch(checkout):
        said.append(f"{name}: {branch} is the remote's default branch, which another computer usually has checked out in "
                    "its main clone; git gives a branch one checkout, so the step cannot have its own there. To avoid "
                    f"that, run `git -C {checkout} switch -c outcome/{step_id}`, push it and record the state of play again.")
    return said


def _save_state(store: OutcomeStore, node: Dict[str, Any], state: Dict[str, Any],
                blocker: str, expected_revision: Optional[int]) -> Dict[str, Any]:
    """Caller holds the store lock. Advance the same portable statement for either kind of edit."""
    current = store._check_cas(expected_revision)
    seq = (node.get("stateOfPlay") or {}).get("seq")
    state.update(seq=(seq if isinstance(seq, int) else 0) + 1, at=utc_now())
    if blocker:
        state["blocker"] = blocker
    else:
        state.pop("blocker", None)
    node["stateOfPlay"] = state
    store._write_node(node["id"], node, f"outcome: state of play {node['id']}", current)
    return state


def set_blocker(store: OutcomeStore, step_id: str, blocker: str,
                expected_revision: Optional[int] = None) -> Dict[str, Any]:
    """Correct only the waiting reason, without recording the observer's checkouts."""
    if blocker and not blocker.strip():
        raise ValidationError('Supply a waiting reason, or use --blocker "" to clear it.')
    with store.exclusive():
        node = store.get_node(step_id)
        state = node.get("stateOfPlay")
        if not state:
            raise ValidationError("Record --stands and --next before changing only the blocker.")
        return _save_state(store, node, state, blocker.strip(), expected_revision)


def record(store: OutcomeStore, step_id: str, *, stands: str, next_step: str, blocker: str = "",
           registry: WorktreeRegistry, worktrees_root: Path,
           expected_revision: Optional[int] = None) -> Tuple[Dict[str, Any], List[str]]:
    """Replace the step's state of play, filling `work` from this step's checkouts here.
    Returns it with what was recorded of each repository and what will not reach others."""
    stands, next_step, blocker = stands.strip(), next_step.strip(), blocker.strip()
    if not stands or not next_step:
        raise ValidationError("A state of play needs both where the work stands and what comes next.")
    node = store.get_node(step_id)
    recorded = {row["repo"] for row in (node.get("stateOfPlay") or {}).get("work") or []
                if row.get("repo") and row.get("commit")}
    work: List[Dict[str, str]] = []
    said: List[str] = []
    for repo in node.get("repos") or []:
        name = repo["name"]
        checkout = checkout_of(registry, worktrees_root, step_id, name)
        if checkout and repo.get("origin") and not is_checkout_of(checkout, repo["origin"]):
            raise ValidationError(f"{name}: the checkout does not match the step's repository. "
                                  "Check its origin before recording the state of play.")
        commit = _rev(checkout, "HEAD") if checkout else ""
        if not commit and name in recorded:
            raise ValidationError(f"{name}: replacing the state of play here would lose its recorded commit. "
                                  f"Run `outcomes take {step_id}` first or leave a note instead.")
        if not checkout:
            said.append(f"{name}: this step has no checkout of it here, so no code was recorded for it.")
        elif not commit:
            said.append(f"{name}: {checkout} has no commit, so no code was recorded for it.")
        else:
            branch = _on_branch(checkout)
            work.append({"repo": name, "commit": commit, **({"branch": branch} if branch else {})})
            said.append(f"{name}: recorded {branch} at {commit[:12]}." if branch else
                        f"{name}: {checkout} is on no branch, so commit {commit[:12]} was recorded without one; "
                        f"another computer puts outcome/{step_id} on it.")
            said += _not_elsewhere(name, step_id, checkout, branch, commit, repo)
    with store.exclusive():
        # Keep network I/O outside the lock, but don't overwrite another
        # coordinator's decision or attach evidence to a changed assignment.
        if store.get_node(step_id) != node:
            raise ValidationError(f"Step {step_id} changed while checking its repositories. "
                                  "Read its current context pack before recording again.")
        state = _save_state(store, node, {"stands": stands, "next": next_step, "work": work},
                            blocker, expected_revision)
    return state, said


def code_line(node: Dict[str, Any], registry: WorktreeRegistry, worktrees_root: Path) -> str:
    """One line when this computer's code is not at the recorded commit, else ""."""
    apart = []
    for entry in (node.get("stateOfPlay") or {}).get("work") or []:
        name, commit = str(entry.get("repo")), str(entry.get("commit") or "")
        checkout = checkout_of(registry, worktrees_root, node["id"], name)
        head = _rev(checkout, "HEAD") if checkout else ""
        if head != commit:
            past = ", past it" if head and _within(checkout, commit, head) else ""
            apart.append(f"{name} is at {head[:12]}{past}" if head else f"{name} has no checkout here")
    if not apart:
        return ""
    return (f"This machine's code is not at the recorded commit: {', '.join(apart)}. "
            f"`outcomes take {node['id']}` says what to do.")


# -- Taking a step up ---------------------------------------------------------------


def find_checkout(url: str, repos_root: Path, home: Path) -> Optional[Path]:
    """This computer's checkout of the repository at `url`: the one that keeps its
    outcomes tree, else one among the repositories folder."""
    for tree in sorted((home / ".outcomes" / "projects").glob("*")):
        if (tree / ".revision").is_file() and is_checkout_of(tree, url):
            return _repository(tree)
    if repos_root.is_dir():
        for folder in sorted(repos_root.iterdir()):
            if not folder.name.startswith(".") and (folder / ".git").exists() and is_checkout_of(folder, url):
                return folder
    return None


def _clone(url: str, repos_root: Path, name: str) -> Tuple[Optional[Path], str]:
    """Clone beside the other repositories, appearing there only once it is whole."""
    repos_root.mkdir(parents=True, exist_ok=True)
    dest, n = repos_root / name, 1
    while dest.exists() and (not dest.is_dir() or any(dest.iterdir())):
        n += 1
        dest = repos_root / f"{name}-{n}"
    # A scratch folder a killed run left behind is hidden and never reused, so it is in nobody's way.
    with tempfile.TemporaryDirectory(dir=repos_root, prefix=f".{name}-clone-") as scratch:
        made = Path(scratch) / name
        res = _git(repos_root, "clone", "-q", "--origin", "origin", "--", url, str(made), timeout=_CLONE_SECONDS)
        if res.returncode:
            return None, _why(res)
        try:
            os.replace(made, dest)
        except OSError as exc:
            return None, f"{dest} could not be filled: {exc.strerror}"
    return dest, ""


class _Step(NamedTuple):
    step_id: str
    node: Dict[str, Any]
    registry: WorktreeRegistry
    worktrees_root: Path
    repos_root: Path
    home: Path
    known: Optional[Path] = None  # a checkout already found for the project
    must_reach: bool = False  # the step has to come from the remote
    act: bool = True  # False: only find what would be in the way; change no file, branch or folder
    fetch: bool = True  # False: ask no remote


def _base_checkout(step: _Step, repo: Dict[str, Any]) -> Tuple[Optional[Path], str, str]:
    """The checkout a step's worktree of this repository is made from, cloned if missing.
    Returns it, else why there is none, and a line worth saying. When the step names an
    origin, only a checkout of that repository will do, whatever a folder is called."""
    name, url = repo["name"], str(repo.get("origin") or "")

    def will_do(folder: Path) -> bool:
        return (folder / ".git").exists() and is_checkout_of(folder, url) if url else folder.is_dir()

    local = Path(repo["localPath"]).expanduser() if repo.get("localPath") else None
    if local and local.is_dir() and will_do(local):
        return local.resolve(), "", ""
    if step.known and url and is_checkout_of(step.known, url):
        return step.known, "", ""
    named = step.repos_root / name
    if will_do(named):
        return named, "", ""
    if not url:
        return None, (f"{name}: this computer has no checkout of it, and the step names no origin to clone it from. "
                      f"Put a checkout at {named}, then take the step again."), ""
    other = named if named.is_dir() and any(named.iterdir()) else None
    found = find_checkout(url, step.repos_root, step.home)
    if found:
        return found, "", f"{name}: {other} is not a checkout of it, so {found} is used." if other else ""
    shown = _scrub_secret_url(url)
    if not step.act:
        if not step.fetch:
            return None, f"{name}: this computer has no checkout of it yet. `outcomes take {step.step_id}` clones it.", ""
        listed = _git(Path("/"), "ls-remote", "--heads", "--", url, timeout=_FETCH_SECONDS)
        return None, f"{name}: it could not be cloned from {shown} ({_why(listed)})." if listed.returncode else "", ""
    made, why = _clone(url, step.repos_root, name)
    if not made:
        return None, f"{name}: it could not be cloned from {shown} ({why}).", ""
    return made, "", f"{name}: {other} is not a checkout of it, so it was cloned to {made}." if other else ""


def _checked_out_at(repo: Path, branch: str) -> str:
    for block in _git(repo, "worktree", "list", "--porcelain").stdout.split("\n\n"):
        fields = block.splitlines()
        if f"branch refs/heads/{branch}" in fields and not any(f.startswith("prunable") for f in fields):
            return fields[0].removeprefix("worktree ")
    return ""


def _held_elsewhere(step: _Step, repo: Path, name: str, branch: str, holder: str) -> str:
    said = (f"{name}: {branch} is checked out in {holder}, and git gives a branch one checkout, so this step has none "
            f"of its own. Run `git -C {holder} switch --detach` there (its files stay as they are), then take the step again.")
    if step.fetch and branch == _default_branch(repo):
        said += (f" {branch} is the remote's default branch: committing the work on outcome/{step.step_id} where it was "
                 "done, and recording the state of play again, avoids this.")
    return said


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


def _overwrites(name: str, checkout: Path, files: List[str]) -> str:
    return (f"{name}: {checkout} has files of its own that would be written over: {', '.join(files)}. "
            "Nothing was changed. Move them aside or commit them, then take the step again.")


def _refused(name: str, checkout: Path, res: "subprocess.CompletedProcess[str]", doing: str) -> str:
    # git lists the files in the way on lines of their own, each indented by a tab.
    files = [line.strip() for line in res.stderr.splitlines() if line.startswith("\t")]
    if files:
        return _overwrites(name, checkout, files)
    return f"{name}: {checkout} could not be {doing} ({_why(res)}). Nothing was changed."


def _would_overwrite(checkout: Path, commit: str) -> List[str]:
    """Local files, changed or not in git at all (ignored ones too), that `commit` would write."""
    changed = _git(checkout, "diff", "-z", "--name-only", "--no-renames", "--diff-filter=AM", "HEAD", commit)
    local = (_git(checkout, "ls-files", "-z", "--others").stdout
             + _git(checkout, "diff", "-z", "--name-only", "HEAD").stdout)
    return sorted(set(filter(None, changed.stdout.split("\0"))) & set(local.split("\0")))


def _fast_forward(step: _Step, checkout: Path, name: str, commit: str) -> Tuple[str, str]:
    if not step.act:
        files = _would_overwrite(checkout, commit)
        return ("diverged", _overwrites(name, checkout, files)) if files else ("ready", "")
    res = _git(checkout, "merge", "-q", "--ff-only", "--no-autostash", "--no-overwrite-ignore", commit)
    if res.returncode:
        return "diverged", _refused(name, checkout, res, f"moved to {commit[:12]}")
    return "ready", ""


def _move_checkout(step: _Step, checkout: Path, repo: Dict[str, Any], branch: str, commit: str,
                   goal: str = "the recorded commit") -> Tuple[str, str]:
    """Bring the step's existing checkout to `commit` on `branch` if that loses nothing.
    Returns the state and, when it could not, why."""
    name = repo["name"]
    current, head = _on_branch(checkout), _rev(checkout, "HEAD")
    if current != branch:
        tip = _rev(checkout, f"refs/heads/{branch}")
        # Leaving a commit loses nothing when it leads to the target, or, with no branch
        # checked out, when a branch or tag still holds it.
        keeps_all = _within(checkout, head, commit) or (not current and bool(_git(
            checkout, "for-each-ref", "--count=1", "--contains", head, "refs/heads", "refs/remotes", "refs/tags").stdout))
        if keeps_all and not _dirty(checkout, repo) and (not tip or _relation(checkout, commit, tip) != "diverged"):
            holder = _checked_out_at(checkout, branch)
            if holder:
                return "diverged", _held_elsewhere(step, checkout, name, branch, holder)
            if not step.act:
                files = _would_overwrite(checkout, commit)
                return ("diverged", _overwrites(name, checkout, files)) if files else ("ready", "")
            to = (branch, "--") if tip else ("-b", branch, commit)
            res = _git(checkout, "checkout", "-q", "--no-overwrite-ignore", *to)
            if res.returncode:
                return "diverged", _refused(name, checkout, res, f"switched to {branch}")
            head = _rev(checkout, "HEAD")
        elif _within(checkout, commit, head):
            return ("ready" if head == commit else "ahead"), ""
        else:
            return "diverged", (f"{name}: {checkout} is on {current or 'no branch'}, without {goal} {commit[:12]}. "
                                f"Commit or set aside what is there, switch it to {branch} and take the step again.")
    relation = _relation(checkout, commit, head)
    if relation == "behind":
        return _fast_forward(step, checkout, name, commit)
    if relation == "diverged":
        return "diverged", _apart(name, branch, commit, checkout)
    return relation, ""


def _add_checkout(step: _Step, base: Path, target: Path, name: str, branch: str,
                  commit: str) -> Tuple[Optional[Path], str, str]:
    """Make the step's checkout at `commit`, which `base` has. Returns where (None when
    none was made), the state and why not."""
    tip = _rev(base, f"refs/heads/{branch}")
    relation = _relation(base, commit, tip) if tip else "ready"
    if relation == "diverged":
        return None, relation, _apart(name, branch, commit, base)
    holder = _checked_out_at(base, branch)
    if holder:
        return None, ("diverged" if relation == "behind" else relation), _held_elsewhere(step, base, name, branch, holder)
    if not step.act:
        return None, ("ahead" if relation == "ahead" else "ready"), ""
    try:
        path, _ = _ensure_worktree(base, target, branch, commit=commit)
    except HydrationError as exc:
        return None, "diverged", f"{name}: {exc}"
    if not tip and _rev(base, f"refs/remotes/origin/{branch}"):
        _git(base, "branch", "-q", f"--set-upstream-to=origin/{branch}", branch)
    if relation == "behind":
        return (path, *_fast_forward(step, path, name, commit))
    return path, relation, ""


def _take_unrecorded(step: _Step, repo: Dict[str, Any], source: Path, checkout: Optional[Path], branch: str,
                     online: bool) -> Tuple[Optional[Path], str, str, str]:
    """A repository the state of play records no code for starts from the remote's default
    branch. Returns the checkout, its state, why not, and the line saying what was done."""
    name, target = repo["name"], step.worktrees_root / step.step_id / repo["name"]
    default = _default_branch(source) if online else ""
    start_at = _rev(source, f"refs/remotes/origin/{default}") if default else ""
    path = checkout
    if not start_at:
        if not path and step.act:
            path, _ = _ensure_worktree(source, target, branch)
        return path, "ready", "", (f"{name}: no code was recorded for it, and the remote's default branch could not be "
                                   "read, so it starts from what is on this computer.")
    if checkout:
        head = _rev(checkout, "HEAD")
        if (head != start_at or _on_branch(checkout) != branch) and _within(source, head, start_at):
            state, why = _move_checkout(step, checkout, repo, branch, start_at, f"the remote's {default}")
            if why:
                return checkout, state, why, ""
    else:
        path, state, why = _add_checkout(step, source, target, name, branch, start_at)
        if why and state != "diverged":
            return path, state, why, ""
        if state == "diverged" and step.act and not path:
            # The branch has work of its own: it is what the step's checkout holds.
            holder = _checked_out_at(source, branch)
            if holder:
                return None, state, _held_elsewhere(step, source, name, branch, holder), ""
            path, _ = _ensure_worktree(source, target, branch)
    if not step.act or not path:
        return path, "ready", "", ""
    head, on = _rev(path, "HEAD"), _on_branch(path) or "no branch"
    if head == start_at:
        state, said = "ready", f"{name}: no code was recorded for it, so it starts from the remote's {default} ({head[:12]})."
    else:
        state = "ahead" if _within(path, start_at, head) else "ready"
        said = f"{name}: no code was recorded for it. {path} keeps {on} at {head[:12]}, which is not the remote's {default}."
    theirs = _rev(path, f"refs/remotes/origin/{branch}")
    if theirs and not _within(path, theirs, head):
        said += f" The remote also has {branch}, with work that is not here."
    return path, state, "", said


def _take_repo(step: _Step, repo: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str], List[str]]:
    """One repository of the step: its entry in the result, what is in the way, and lines
    worth saying that stop nothing."""
    name = repo.get("name")
    entry: Dict[str, Any] = {"name": name, "path": None, "branch": None, "commit": None, "state": "ready"}
    problems: List[str] = []
    notes: List[str] = []

    def done(state: str = "", problem: str = "") -> Tuple[Dict[str, Any], List[str], List[str]]:
        if state:
            entry["state"] = state
        if problem:
            problems.append(problem)
        return entry, problems, notes

    if not plain_name(name):
        return done("no-origin", f"{name!r} cannot be the name of a repository's folder, so nothing was done with it.")
    try:
        recorded_branch, commit = recorded_work(step.node, name)
    except HydrationError as exc:
        return done("missing-commit", str(exc))
    unrecorded = bool(step.node.get("stateOfPlay")) and not commit
    fallback = f"outcome/{step.step_id}"
    branch = recorded_branch or (fallback if commit else str(repo.get("branch") or "") or fallback)
    entry.update(branch=branch, commit=commit or None)
    url = str(repo.get("origin") or "")

    checkout = checkout_of(step.registry, step.worktrees_root, step.step_id, name)
    if checkout and url and not is_checkout_of(checkout, url):
        return done("diverged", f"{name}: {checkout} is a checkout of a different repository than the step names. "
                                "Move it aside, then take the step again.")
    source = checkout
    if not source:
        source, why, said = _base_checkout(step, repo)
        notes += [said] if said else []
        if not source:
            return done("no-origin" if why else "", why)
    if not (source / ".git").exists():
        entry["path"] = str(source)
        if not commit:
            return done()
        return done("no-origin", f"{name}: {source} is not a git checkout, so commit {commit[:12]} cannot be checked out there.")

    origin = _has_origin(source)
    unreached = ""
    if origin and step.fetch:
        res = _fetch(source)
        unreached = _why(res) if res.returncode else ""
    if unreached:
        said = f"{name}: its remote could not be reached, so this may be out of date ({unreached})."
        (problems if commit or step.must_reach else notes).append(said)

    if commit:
        push = f"`git push origin {recorded_branch or f'{commit[:12]}:refs/heads/{branch}'}`"
        missing = not _rev(source, commit)
        # A commit recorded on no branch has to be one the remote can give to anyone.
        if missing or (not recorded_branch and step.fetch and not unreached and not (origin and _on_remote(source, commit))):
            entry["path"] = str(checkout) if checkout else None
            state = "missing-commit" if origin else "no-origin"
            if not origin:
                return done(state, f"{name}: commit {commit[:12]} is not on the remote, and {source} has no `origin` remote.")
            if unreached:
                return done(state, f"{name}: commit {commit[:12]} is not on this computer and could not be fetched.")
            if not step.fetch:
                return done(state, f"{name}: commit {commit[:12]} is not on this computer. "
                                   f"`outcomes take {step.step_id}` fetches it, or says what to push.")
            where = "on this computer and the remote does not have it" if missing else "on the remote"
            return done(state, f"{name}: commit {commit[:12]} is not {where}. Where the work was done, run {push}, "
                               "then take the step again.")

    path: Optional[Path] = checkout
    state = "ready"
    why = ""
    try:
        if unrecorded:
            path, state, why, said = _take_unrecorded(step, repo, source, checkout, branch,
                                                      origin and step.fetch and not unreached)
            notes += [said] if said else []
        elif not commit:
            if not checkout and step.act:
                path, warning = _ensure_worktree(source, step.worktrees_root / step.step_id / name, branch)
                notes += [warning] if warning else []
        elif checkout:
            state, why = _move_checkout(step, checkout, repo, branch, commit)
        else:
            path, state, why = _add_checkout(step, source, step.worktrees_root / step.step_id / name, name, branch, commit)
    except HydrationError as exc:
        state, why = "diverged", f"{name}: {exc}"

    if path:
        entry["path"] = str(path)
        entry["branch"] = _on_branch(path) or None
        if not commit:
            entry["commit"] = _rev(path, "HEAD") or None
        if step.act and (path != source or _rev(path, "HEAD")):
            step.registry.bind(step.step_id, default_host_id(), name, path)
    if commit and origin and step.act and not unreached:
        more = _git(source, "rev-list", "--count", f"{commit}..refs/remotes/origin/{branch}").stdout.strip()
        if more not in ("", "0"):
            notes.append(f"{name}: the remote's {branch} has commits after the recorded one ({more}).")
    return done(state, why)


def _inactive_reason(step: Dict[str, Any]) -> str:
    status = step.get("status", "active")
    if status != "active":
        return f"Step {step['id']} is {status}. Leave it and its assignments on hold."
    disposition = step.get("disposition")
    if disposition in ("candidate", "rejected", "deferred"):
        return f"Step {step['id']} is {disposition}. It has not been selected for work."
    return ""


def handoff_hold(store: OutcomeStore, node: Dict[str, Any]) -> str:
    """Publication alone is not permission to resume a step. A held child
    belongs in the coordinator's pack, not in its list of reasons to stop."""
    for step in [*store.ancestors(node["id"]), node]:
        if reason := _inactive_reason(step):
            return reason
    # A coordinator can report a constraint on one lane without pausing the
    # other lanes. Only the requested step's own question blocks its pickup.
    if (node.get("stateOfPlay") or {}).get("blocker") or open_blocker(store, node["id"]):
        return f"Step {node['id']} has an open blocker. Resolve it before resuming work."
    return ""


def not_on_remote(store: OutcomeStore, node: Dict[str, Any], *, registry: WorktreeRegistry,
                  worktrees_root: Path, repos_root: Path) -> List[str]:
    """Check the coordinator and each assignment that can resume, never a sibling tree."""
    problems: List[str] = []
    held = set()
    # descendants_of visits parents first. A paused branch travels as context
    # only; an active parent with a question can still have independent children.
    for item in [node, *store.descendants_of(node["id"])]:
        sid = item["id"]
        if item.get("parentId") in held or _inactive_reason(item):
            held.add(sid)
            continue
        if (item.get("stateOfPlay") or {}).get("blocker"):
            continue
        if sid != node["id"] and open_blocker(store, sid):
            problems.append(f"Step {sid} has a local question the other computer cannot see. "
                            "Resolve it or publish the hold before handing off.")
            continue
        step = _Step(sid, item, registry, worktrees_root, repos_root, Path.home(), act=False, fetch=False)
        for problem in _source_problems(step):
            problems.append(f"Step {sid}: {problem}" if sid != node["id"] else problem)
    return problems


def _source_problems(step: _Step) -> List[str]:
    node = step.node
    said: List[str] = []
    for repo in node.get("repos") or []:
        name, url = repo["name"], str(repo.get("origin") or "")
        try:
            branch, commit = recorded_work(node, name)
        except HydrationError as exc:
            said.append(str(exc))
            continue
        source = checkout_of(step.registry, step.worktrees_root, step.step_id, name)
        if not commit:
            # A new assignment can start from the default branch. A continuation
            # must not silently start there instead of picking up existing work.
            if source or node.get("stateOfPlay"):
                said.append(f"{name}: no recorded commit. Record the intended revision with "
                            f"`outcomes state {step.step_id}` before handing off.")
            continue
        if source:
            if url and not is_checkout_of(source, url):
                said.append(f"{name}: the step checkout does not match its repository.")
                continue
            if _dirty(source, repo) or _rev(source, "HEAD") != commit:
                said.append(f"{name}: the step checkout has uncommitted changes or differs from "
                            f"recorded commit {commit[:12]}. Reconcile it before handing off.")
                continue
        else:
            source = _base_checkout(step, repo)[0]
        if not source or not (source / ".git").exists():
            # Without a checkout only the tips of the remote's branches can be compared.
            listed = _git(Path("/"), "ls-remote", "--heads", "--", url, timeout=_FETCH_SECONDS) if url else None
            if not listed or listed.returncode or commit not in (l.split("\t")[0] for l in listed.stdout.splitlines()):
                said.append(f"{name}: this computer has no checkout of it, so it is not known whether the remote has "
                            f"commit {commit[:12]}. Run `outcomes take {step.step_id}` here first.")
            continue
        if not _has_origin(source):
            said.append(f"{name}: {source} has no `origin` remote, so commit {commit[:12]} cannot reach another computer.")
            continue
        there, why = _remote_holds(source, commit)
        if there is None:
            said.append(_unknown_remote(name, commit, why))
        elif not there:
            if _rev(source, commit):
                # Work recorded on no branch is pushed as the step's own.
                push = f"Run `git -C {source} push origin {branch or f'{commit[:12]}:refs/heads/outcome/' + step.step_id}`"
            else:
                push = f"Push {branch or 'that commit'} from the computer where the work was done"
            said.append(f"{name}: commit {commit[:12]} is not on the remote. {push}, then try again.")
    return said


def bring_tree(store: OutcomeStore) -> Tuple[str, str, str]:
    """Return status, error and the advertised tree to compare at handoff."""
    root = store.root
    # Only a repository's own tree is shared; the tree of a computer is not.
    if not (root / ".git").is_file() or not _has_origin(root):
        return "local-only", "", ""
    listed = _git(root, "ls-remote", "--refs", "origin", TREE_REF, "refs/heads/outcomes", timeout=_FETCH_SECONDS)
    if listed.returncode:
        return "unreachable", f"The remote that shares these outcomes could not be reached, so they may be out of date ({_why(listed)}).", ""
    tips = {ref: oid for oid, ref in (line.split("\t") for line in listed.stdout.splitlines())}
    revision = tips.get(TREE_REF) or tips.get("refs/heads/outcomes")
    if not revision:
        return "local-only", "", ""
    try:
        share(root, push=False)
    except ProjectError as exc:
        return "unreachable", f"What the remote has of these outcomes could not be brought in: {exc}", ""
    # Never fall back to a cached ref from a previous publication.
    if _git(root, "cat-file", "-e", f"{revision}:.revision").returncode:
        return "unreachable", "The advertised Outcomes tree could not be verified. Check the project and try again.", ""
    return "current", "", revision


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
    with _budget():
        try:
            with _held(home, store.root):
                tree, why, revision = bring_tree(store)
        except _Busy as exc:
            tree, why, revision = "unreachable", str(exc), ""
        try:
            node = store.get_node(step_id)
        except ValidationError as exc:
            if not shared:
                raise
            return _result(store.root, tree, [], None, [line for line in (why, str(exc)) if line]), []
        problems: List[str] = []
        notes: List[str] = []
        if why:
            (problems if node.get("stateOfPlay") or shared else notes).append(why)
        if shared:
            if tree == "local-only" or (tree == "current" and
                    _git(store.root, "cat-file", "-e", f"{revision}:nodes/{step_id}.json").returncode):
                tree = "local-only"
                problems.append("This step is only in the outcomes kept on this computer, so another one cannot get it. "
                                "Run `outcomes project push` on the computer that wrote it.")
            elif tree == "current":
                for changed in unpublished_steps(store, step_id, revision):
                    problems.append(f"Step {changed} differs here from the published assignment. "
                                    "Reconcile its context pack before resuming work.")
                if hold := handoff_hold(store, node):
                    problems.append(hold)
            if problems:
                return _result(store.root, tree, [], None, problems), []

        step = _Step(step_id, node, registry, worktrees_root, repos_root, home, known, must_reach=shared)
        repos: List[Dict[str, Any]] = []
        folder = None
        for repo in node.get("repos") or []:
            try:
                # One take at a time per repository: the next finds the clone and checkout whole.
                with _held(home, repos_root / str(repo.get("name"))):
                    entry, more_problems, more_notes = _take_repo(step, repo)
            except _Busy as exc:
                entry = {"name": repo.get("name"), "path": None, "branch": None, "commit": None, "state": "diverged"}
                more_problems, more_notes = [str(exc)], []
            repos.append(entry)
            problems += more_problems
            notes += more_notes
            if entry["path"] and (folder is None or repo.get("role") == "primary"):
                folder = entry["path"]
        result = _result(store.root, tree, repos, folder, problems)
        # repos[].commit can be the destination's HEAD, not a revision sent by the source.
        if missing := unrecorded_repos(node):
            result["unrecorded"] = missing
        return result, notes


def check(store: OutcomeStore, node: Dict[str, Any], *, registry: WorktreeRegistry, worktrees_root: Path, repos_root: Path,
          home: Optional[Path] = None, everything: bool = True, fetch: bool = True) -> List[str]:
    """What would be in the way of `take` right now, changing no file, branch or folder.
    With `fetch` the remotes are asked, which updates only what is known of them; without
    it, only what this computer already has is read. Without `everything`, repositories
    the step has no checkout of here are left out."""
    step_id = node["id"]
    home = home or Path.home()
    step = _Step(step_id, node, registry, worktrees_root, repos_root, home, act=False, fetch=fetch)
    problems: List[str] = []
    with _budget():
        root = store.root
        if fetch and node.get("stateOfPlay") and (root / ".git").is_file() and _has_origin(root):
            listed = _git(root, "ls-remote", "--refs", "origin", TREE_REF, timeout=_FETCH_SECONDS)
            if listed.returncode:
                problems.append("The remote that shares these outcomes could not be reached, so they may be out of date "
                                f"({_why(listed)}).")
        for repo in node.get("repos") or []:
            has = checkout_of(registry, worktrees_root, step_id, str(repo.get("name")))
            if not has and not everything:
                continue
            # Asking the remote writes what is known of it, which a take may be doing too.
            try:
                with _held(home, repos_root / str(repo.get("name"))) if fetch else contextlib.nullcontext():
                    entry, more, _ = _take_repo(step, repo)
            except _Busy as exc:
                problems.append(str(exc))
                continue
            problems += more
            if not fetch and not has and not more:
                problems.append(f"{entry['name']}: the step has no checkout of it here. `outcomes take {step_id}` makes one.")
    return problems


def take_from(url: str, step_id: str, *, registry: WorktreeRegistry, worktrees_root: Path, repos_root: Path,
              cwd: Path, store_dir: Optional[Path] = None,
              home: Optional[Path] = None) -> Tuple[Dict[str, Any], List[str]]:
    """`take` from any folder, for the project whose repository is at `url`: its checkout
    is found or cloned, and its outcomes tree started there as `project init` does."""
    home = home or Path.home()
    shown = _scrub_secret_url(url)

    def refused(tree: str, why: str) -> Tuple[Dict[str, Any], List[str]]:
        return _result(store_dir, tree, [], None, [why]), []

    folder = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1].removesuffix(".git")
    if url.startswith("-") or not address(url) or not plain_name(folder):
        return refused("unreachable", f"'{shown}' is not the address of a repository.")
    with _budget():
        try:
            with _held(home, repos_root / folder):
                here = bool(repository_id(cwd)) and is_checkout_of(cwd, url)
                checkout = _repository(cwd) if here else find_checkout(url, repos_root, home)
                store_dir = store_dir or (project_store(checkout, home) if checkout else None)
                if not store_dir:
                    # Ask before making anything: `start` would otherwise begin an empty tree.
                    listed = _git(checkout or Path("/"), "ls-remote", "--refs", "--", "origin" if checkout else url,
                                  TREE_REF, "refs/heads/outcomes", timeout=_FETCH_SECONDS)
                    if listed.returncode:
                        return refused("unreachable", f"{shown} could not be reached ({_why(listed)}). "
                                                      "Check the address and your access to it.")
                    if not listed.stdout.strip():
                        return refused("local-only", f"{shown} has no outcomes, so a step kept on the computer that "
                                                     "wrote it cannot be taken up here. Run `outcomes project push` there.")
                    if not checkout:
                        checkout, why = _clone(url, repos_root, folder)
                        if not checkout:
                            return refused("unreachable", f"{shown} could not be cloned ({why}).")
                    store_dir = start(checkout, home=home)[1]
            return take(OutcomeStore(store_dir), step_id, registry=registry, worktrees_root=worktrees_root,
                        repos_root=repos_root, home=home, known=checkout, shared=True)
        except (ProjectError, _Busy) as exc:
            return refused("unreachable", str(exc))
