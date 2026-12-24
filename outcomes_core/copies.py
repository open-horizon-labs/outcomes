"""A second copy of each project's tree, kept outside every checkout.

A project's tree lives in the project's repository, so deleting that checkout deletes
it. After every commit the tree's whole history is also fetched into a bare repository
in ~/.outcomes/copies, named after the project's address, where any later checkout of
the project can find it. The copy is only ever added to: when it holds history the
tree does not have, it is left alone and the difference is reported.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Optional
from urllib.parse import quote

TREE_REF = "refs/outcomes/tree"


def _run(repo: Path, *args: str) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False,
                          env={**os.environ, "LC_ALL": "C"})  # save_copy reads what git answers


def _ask(repo: Path, *args: str) -> str:
    res = _run(repo, *args)
    return res.stdout.strip() if res.returncode == 0 else ""


def origin_address(path: Path) -> str:
    """Where a checkout's project lives, the same for its SSH and HTTPS addresses."""
    return address(_ask(path, "remote", "get-url", "origin"))


def address(url: str) -> str:
    """A repository URL in the one form its SSH and HTTPS spellings share."""
    if not url or url.startswith("."):
        return ""  # a relative address means something else in every checkout
    if url.startswith("/"):
        return url.rstrip("/")
    address = re.sub(r"^([a-z+]+://)?([^@/]+@)?", "", url, flags=re.IGNORECASE)
    return re.sub(r"[:/](\d+/)?", "/", address, count=1).casefold().rstrip("/").removesuffix(".git")


def is_checkout_of(checkout: Path, url: str) -> bool:
    """Whether `checkout`'s origin is the repository at `url`, each as written and as this
    computer's git rewrites it (`url.*.insteadOf`)."""
    wanted = {address(url), address(_ask(Path("/"), "ls-remote", "--get-url", "--", url))} - {""}
    return bool(wanted & {address(_ask(checkout, "config", "--get", "remote.origin.url")), origin_address(checkout)})


def _copy_path(checkout: Path, outcomes_home: Path) -> Path:
    # Without an address the repository is only known by its place on this computer.
    name = origin_address(checkout) or "local:" + _ask(checkout, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return outcomes_home / "copies" / f"{quote(name, safe='')}.git"


def saved_copy(checkout: Path, outcomes_home: Path) -> Optional[Path]:
    """The copy kept for the project `checkout` is of, if there is one."""
    copy = _copy_path(checkout, outcomes_home)
    return copy if copy.is_dir() and _ask(copy, "rev-parse", "-q", "--verify", TREE_REF) else None


def copy_is_current(root: Path) -> bool:
    """A tree that is a repository of its own is in no checkout and needs no copy."""
    if root.parent.name != "projects" or not (root / ".git").is_file():
        return True
    copy, head = _copy_path(root, root.parent.parent), _ask(root, "rev-parse", "HEAD")
    return bool(head) and copy.is_dir() and _ask(copy, "rev-parse", "-q", "--verify", TREE_REF) == head


def save_copy(root: Path) -> str:
    """Fetch the tree at `root` into its copy. Returns "" or why that failed. Called by
    `OutcomeStore.save_copy`, whose lock keeps two of these from running at once."""
    copy = _copy_path(root, root.parent.parent)
    try:
        copy.parent.mkdir(parents=True, exist_ok=True)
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
