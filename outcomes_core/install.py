"""Install Outcomes from a checkout: the omp plugin, the Tern pane and the skill.

One call does all three, so the skill is never left behind. The same skill link
is made on every machine `outcomes swarm add` sets up.
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Optional, Tuple

from .hydration import is_omp_plugin_linked
from .remote import Runner

SKILL_REL = Path("omp-extension") / "skills" / "outcomes"
Step = Tuple[str, str, str]  # name, done|skipped|failed, detail


def skill_folders(home: Path) -> List[Path]:
    """Where agents look for skills: the folder agents share (`~/.agents/skills`, made
    if missing), and Claude Code's own when Claude Code is set up here, since it reads
    only that one. omp gets the skill with its plugin."""
    folders = [home / ".agents" / "skills"]
    if (home / ".claude").is_dir():
        folders.append(home / ".claude" / "skills")
    return folders


def link_skill(repo_root: Path, home: Optional[Path] = None) -> List[Tuple[Path, str]]:
    """Link this checkout's skill into each skills folder. Returns (folder, state):
    `linked`, `already`, or `kept` when something that is not a link is already there
    under that name (someone's own copy is never replaced)."""
    home = home or Path.home()
    source = (repo_root / SKILL_REL).resolve()
    states: List[Tuple[Path, str]] = []
    for folder in skill_folders(home):
        dest = folder / "outcomes"
        if dest.is_symlink():
            if dest.resolve() == source:
                states.append((folder, "already"))
                continue
            dest.unlink()  # a link to another checkout, or to one that is gone
        elif dest.exists():
            states.append((folder, "kept"))
            continue
        folder.mkdir(parents=True, exist_ok=True)
        dest.symlink_to(source, target_is_directory=True)
        states.append((folder, "linked"))
    return states


def _skill_step(repo_root: Path, home: Path) -> Step:
    states = link_skill(repo_root, home)

    def named(state: str) -> str:
        return ", ".join(f"~/{folder.relative_to(home)}" for folder, s in states if s == state)

    parts = []
    if named("linked"):
        parts.append(f"linked the skill into {named('linked')}")
    if named("already"):
        parts.append(f"already in {named('already')}")
    if named("kept"):
        parts.append(f"warning: left your own `outcomes` in {named('kept')} as it is")
    return "skill", ("done" if named("linked") else "skipped"), "; ".join(parts)


def install(repo_root: Path, *, run: Runner, omp_bin: Optional[str], tern_bin: Optional[str],
            home: Optional[Path] = None) -> List[Step]:
    """Link the omp plugin (overlay, tool and its copy of the skill), the Tern pane and
    the skill for every other agent. Safe to run again."""
    home = home or Path.home()
    steps: List[Step] = []

    if not omp_bin:
        steps.append(("omp", "skipped", "warning: omp was not found, so its plugin is not linked"))
    elif is_omp_plugin_linked():
        steps.append(("omp", "skipped", "the omp plugin is already linked"))
    else:
        res = run([omp_bin, "plugin", "link", str(repo_root / "omp-extension")], 120)
        steps.append(("omp", "done", "linked the omp plugin: overlay, tool and skill") if res.ok
                     else ("omp", "failed", f"could not link the omp plugin: {res.error}"))

    want = str(repo_root / "tern-plugin")
    if not tern_bin:
        steps.append(("tern", "skipped", "warning: Tern was not found, so its pane is not linked"))
    else:
        folder = run([tern_bin, "plugin", "dir"], 30)
        marker = Path(folder.stdout.strip()) / "outcomes.path" if folder.ok and folder.stdout.strip() else None
        if marker and marker.is_file() and marker.read_text(encoding="utf-8").strip() == want:
            steps.append(("tern", "skipped", "the Tern pane is already linked"))
        else:
            res = run([tern_bin, "plugin", "link", want], 120)
            steps.append(("tern", "done", "linked the Tern pane (command palette: Open Outcomes S&T Tree)") if res.ok
                         else ("tern", "failed", f"could not link the Tern pane: {res.error}"))

    steps.append(_skill_step(repo_root, home))
    return steps
