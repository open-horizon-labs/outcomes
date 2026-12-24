"""What was already decided about a step's subject, from wm3.

A step names its subject with `concept:KEY` references to wm3. wm3's `wm-here brief`
says what is known about them; it is read when a context pack is asked for, never when
the tree is written, so the tree does not depend on wm3 being up.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from typing import List, Optional

from outcomes_core.record import _nested
from outcomes_core.refs import of_kind
from outcomes_core.store import OutcomeStore

TITLE = "## Earlier decisions (from wm³)"


def wm_here() -> Optional[str]:
    """The `wm-here` command, or None where wm3 is not installed. `OUTCOMES_WM_HERE`
    overrides it; set it empty to leave wm3 out."""
    chosen = os.environ.get("OUTCOMES_WM_HERE")
    if chosen is not None:
        return chosen or None
    local = Path.home() / ".local" / "bin" / "wm-here"
    return shutil.which("wm-here") or (str(local) if local.is_file() else None)


def concept_keys(store: OutcomeStore, step_id: str) -> List[str]:
    """The step's concepts, then those of the steps above it, nearest first."""
    chain = [store.get_node(step_id), *reversed(store.ancestors(step_id))]
    return list(dict.fromkeys(key for node in chain for key in of_kind(node, "concept")))


def earlier_decisions(store: OutcomeStore, step_id: str, *, hint: bool = True) -> str:
    """The section to put after a step's context pack, or "" when there is nothing to say.

    With `hint`, a step with no subject yet says how to give it one."""
    tool = wm_here()
    if not tool:
        return ""
    keys = concept_keys(store, step_id)
    if not keys:
        if not hint:
            return ""
        return (
            f"{TITLE}\n\nNo wm³ concept is linked to this step yet. Find its subject with "
            "`wm-here search '{\"query\": \"…\"}'`, then link it: "
            f"`outcomes ref {step_id} concept:KEY`. This and later sessions then start from it."
        )
    named = ", ".join(keys)
    try:
        done = subprocess.run([tool, "brief", *keys], capture_output=True, text=True, timeout=30)
        failure = "" if done.returncode == 0 else (done.stderr.strip().splitlines() or ["no reason given"])[-1]
    except (OSError, subprocess.TimeoutExpired) as error:
        failure = str(error)
    if failure:
        return f"{TITLE}\n\nwm³ could not be read for {named}: {failure}"
    return (
        f"{TITLE}\n\nWhat is already known about {named}. Do not propose again what was tried and "
        "dropped; check later work before relying on a note.\n\n" + _nested(done.stdout.strip())
    )
