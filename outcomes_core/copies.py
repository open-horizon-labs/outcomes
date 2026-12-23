"""A second copy of each project's tree, kept outside every checkout.

A project's tree lives in the project's repository, so deleting that checkout deletes
it. After every commit the tree's whole history is also fetched into a bare repository
in ~/.outcomes/copies, named after the project's address, where any later checkout of
the project can find it. The copy is only ever added to: when it holds history the
tree does not have, it is left alone and the difference is reported.
"""

from __future__ import annotations

import contextlib
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterator, Optional
from urllib.parse import quote

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]

TREE_REF = "refs/outcomes/tree"


def _run(repo: Path, *args: str) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False,
                          env={**os.environ, "LC_ALL": "C"})  # save_copy reads what git answers


def _ask(repo: Path, *args: str) -> str:
    res = _run(repo, *args)
    return res.stdout.strip() if res.returncode == 0 else ""


def origin_address(path: Path) -> str:
    """Where a checkout's project lives, the same for its SSH and HTTPS addresses."""
    url = _ask(path, "remote", "get-url", "origin")
    if not url or url.startswith("."):
        return ""  # a relative address means something else in every checkout
    if url.startswith("/"):
        return url.rstrip("/")
    address = re.sub(r"^([a-z+]+://)?([^@/]+@)?", "", url, flags=re.IGNORECASE)
    return re.sub(r"[:/](\d+/)?", "/", address, count=1).casefold().rstrip("/").removesuffix(".git")


def _copy_path(checkout: Path, outcomes_home: Path) -> Path:
    # Without an address the repository is only known by its place on this computer.
    name = origin_address(checkout) or "local:" + _ask(checkout, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return outcomes_home / "copies" / f"{quote(name, safe='')}.git"


def saved_copy(checkout: Path, outcomes_home: Path) -> Optional[Path]:
    """The copy kept for the project `checkout` is of, if there is one."""
    copy = _copy_path(checkout, outcomes_home)
    return copy if copy.is_dir() and _ask(copy, "rev-parse", "-q", "--verify", TREE_REF) else None


@contextlib.contextmanager
def _locked(copy: Path) -> Iterator[None]:
    with open(copy.with_suffix(".lock"), "w", encoding="utf-8") as handle:
        if fcntl is not None:
            fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def save_copy(root: Path) -> str:
    """Bring the copy of the tree at `root` up to date. Returns "" when it is, else why not.
    A tree that is a repository of its own is in no checkout and needs no copy."""
    if root.parent.name != "projects" or not (root / ".git").is_file():
        return ""
    copy = _copy_path(root, root.parent.parent)
    head = _ask(root, "rev-parse", "HEAD")
    if head and copy.is_dir() and _ask(copy, "rev-parse", "-q", "--verify", TREE_REF) == head:
        return ""
    try:
        copy.parent.mkdir(parents=True, exist_ok=True)
        with _locked(copy):
            res = _run(copy.parent, "init", "-q", "--bare", str(copy)) if not (copy / "HEAD").exists() else None
            if res is None or res.returncode == 0:
                # Fetched from the copy's side: a push would run the project's own push hooks.
                res = _run(copy, "fetch", "--no-tags", "--no-write-fetch-head", str(root), f"HEAD:{TREE_REF}")
        why = "" if res.returncode == 0 else (res.stderr or res.stdout).strip()
        if "non-fast-forward" in why:
            why = "it holds steps this tree does not have"
        failed = res.returncode != 0
    except OSError as exc:
        failed, why = True, str(exc)
    return f"The second copy of this tree is not up to date ({copy}): {why}" if failed else ""


def keep_copy(root: Path) -> None:
    """After a commit. The change itself is recorded, so a failed copy is a warning."""
    problem = save_copy(root)
    if problem:
        print(f"warning: {problem}", file=sys.stderr)
