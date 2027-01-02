"""Install Outcomes from a checkout: the omp plugin, the Tern pane, the outcomes skill,
and any missing Open Horizons workflow skills.

One call sets up everything needed on this computer.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple

from .hydration import is_omp_plugin_linked


@dataclass
class RunResult:
    status: int
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.status == 0

    @property
    def error(self) -> str:
        """The most telling line of what went wrong."""
        text = (self.stderr or "").strip() or (self.stdout or "").strip()
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return lines[-1] if lines else f"exit status {self.status}"


Runner = Callable[[Sequence[str], float], RunResult]


def run_local(argv: Sequence[str], timeout: float) -> RunResult:
    """The default runner for the `tern`, `omp` and `git` calls an install makes."""
    try:
        res = subprocess.run(list(argv), capture_output=True, text=True, timeout=timeout,
                             stdin=subprocess.DEVNULL, check=False)
    except FileNotFoundError as exc:
        return RunResult(127, "", f"{argv[0]}: not found ({exc})")
    except subprocess.TimeoutExpired:
        return RunResult(124, "", f"{argv[0]}: no answer within {int(timeout)}s")
    return RunResult(res.returncode, res.stdout, res.stderr)

SKILL_REL = Path("omp-extension") / "skills" / "outcomes"
WORKFLOW_SKILLS = (
    "aim",
    "problem-space",
    "problem-statement",
    "problem-weave",
    "solution-space",
    "execute",
    "ship",
    "simulate",
    "dissent",
    "review",
    "salvage",
    "distill",
    "teach-oh",
)
WORKFLOW_SKILLS_REPO = "https://github.com/open-horizon-labs/skills.git"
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


def _missing_workflow_skills(folders: List[Path]) -> List[str]:
    """Workflow skills absent (or dangling symlinks) in at least one target folder."""
    missing: List[str] = []
    for skill in WORKFLOW_SKILLS:
        if any(not (folder / skill).exists() for folder in folders):
            missing.append(skill)
    return missing


def link_workflow_skills(skills_root: Path, home: Optional[Path] = None) -> List[Tuple[Path, str]]:
    """Link missing Open Horizons workflow skills from `skills_root` into each skills
    folder without overwriting any existing copy or valid symlink."""
    home = home or Path.home()
    states: List[Tuple[Path, str]] = []
    for folder in skill_folders(home):
        linked_any = False
        for skill in WORKFLOW_SKILLS:
            source = (skills_root / skill).resolve()
            if not source.is_dir():
                continue
            dest = folder / skill
            if dest.exists():
                continue
            if dest.is_symlink():
                dest.unlink()  # dangling symlink
            folder.mkdir(parents=True, exist_ok=True)
            dest.symlink_to(source, target_is_directory=True)
            linked_any = True
        states.append((folder, "linked" if linked_any else "already"))
    return states


def _workflow_skills_step(home: Path, *, run: Runner, skills_repo: str = WORKFLOW_SKILLS_REPO,
                          skills_dir: Optional[Path] = None) -> Step:
    folders = skill_folders(home)

    def fmt_folders(items: List[Path]) -> str:
        return ", ".join(f"~/{folder.relative_to(home)}" for folder in items)

    missing = _missing_workflow_skills(folders)
    if not missing:
        return "workflow-skills", "skipped", f"already in {fmt_folders(folders)}"

    # Keep the prior checkout intact: existing skill links may still point into it.
    official = skills_repo == WORKFLOW_SKILLS_REPO
    cache = "outcomes-skills-v2" if official else "outcomes-skills"
    checkout = skills_dir or (home / ".local" / "share" / cache)
    if any(not (checkout / skill).is_dir() for skill in missing):
        if checkout.exists() and not (checkout / ".git").exists():
            return ("workflow-skills", "failed",
                    f"expected Open Horizons skills checkout at {checkout}, but it is missing: {', '.join(missing)}")
        if not checkout.exists():
            checkout.parent.mkdir(parents=True, exist_ok=True)
            branch = ["--branch", "v2"] if official else []
            res = run(["git", "clone", "--depth", "1", *branch, skills_repo, str(checkout)], 120)
            if not res.ok:
                return ("workflow-skills", "failed",
                        f"could not clone Open Horizons workflow skills from {skills_repo}: {res.error}")

    states = link_workflow_skills(checkout, home)
    linked = [folder for folder, state in states if state == "linked"]
    still_missing = _missing_workflow_skills(folders)
    if still_missing:
        return ("workflow-skills", "failed",
                f"could not find workflow skills in {checkout}: {', '.join(still_missing)}")
    if linked:
        return "workflow-skills", "done", f"linked Open Horizons workflow skills into {fmt_folders(linked)}"
    return "workflow-skills", "skipped", f"already in {fmt_folders(folders)}"


def link_cli(repo_root: Path, home: Optional[Path] = None) -> Tuple[Path, str]:
    """Link `cli/outcomes.py` into `~/.local/bin/outcomes` so the CLI is directly runnable.
    Returns (dest, state): `linked`, `already`, or `kept` when a non-symlink file is there."""
    home = home or Path.home()
    source = (repo_root / "cli" / "outcomes.py").resolve()
    try:
        mode = source.stat().st_mode
        if not (mode & 0o111):
            source.chmod(mode | 0o755)
    except OSError:
        pass
    bindir = home / ".local" / "bin"
    dest = bindir / "outcomes"
    if dest.is_symlink():
        if dest.resolve() == source:
            return dest, "already"
        dest.unlink()
    elif dest.exists():
        return dest, "kept"
    bindir.mkdir(parents=True, exist_ok=True)
    dest.symlink_to(source)
    return dest, "linked"


def _cli_step(repo_root: Path, home: Path) -> Step:
    dest, state = link_cli(repo_root, home)
    shown = f"~/{dest.relative_to(home)}"
    if state == "linked":
        return "cli", "done", f"linked `outcomes` into {shown}"
    if state == "already":
        return "cli", "skipped", f"already in {shown}"
    return "cli", "skipped", f"warning: left your own `{dest.name}` in {shown} as it is"


def install(repo_root: Path, *, run: Runner, omp_bin: Optional[str], tern_bin: Optional[str],
            home: Optional[Path] = None, skills_repo: str = WORKFLOW_SKILLS_REPO,
            skills_dir: Optional[Path] = None, skip_tern: bool = False) -> List[Step]:
    """Link the omp plugin (overlay, tool and its copy of the skill), the Tern pane,
    `~/.local/bin/outcomes`, the outcomes skill, and any missing Open Horizons workflow
    skills. Safe to run again."""
    home = home or Path.home()
    resolved_root = repo_root.resolve()
    steps: List[Step] = []

    if not omp_bin:
        steps.append(("omp", "skipped", "warning: omp was not found, so its plugin is not linked"))
    elif is_omp_plugin_linked():
        steps.append(("omp", "skipped", "the omp plugin is already linked"))
    else:
        res = run([omp_bin, "plugin", "link", str(resolved_root / "omp-extension")], 120)
        steps.append(("omp", "done", "linked the omp plugin: overlay, tool and skill") if res.ok
                     else ("omp", "failed", f"could not link the omp plugin: {res.error}"))

    if not skip_tern:
        want = str(resolved_root)
        if not tern_bin:
            steps.append(("tern", "skipped", "warning: Tern was not found, so its pane is not linked"))
        else:
            folder = run([tern_bin, "plugin", "dir"], 30)
            plugin_dir = Path(folder.stdout.strip()) if folder.ok and folder.stdout.strip() else None
            marker = plugin_dir / "outcomes.path" if plugin_dir else None
            installed_copy = (plugin_dir / "outcomes").resolve() if plugin_dir and (plugin_dir / "outcomes").is_dir() else None
            if installed_copy and installed_copy == resolved_root:
                steps.append(("tern", "skipped", "the Tern pane is already installed"))
            elif marker and marker.is_file() and marker.read_text(encoding="utf-8").strip() == want:
                steps.append(("tern", "skipped", "the Tern pane is already linked"))
            else:
                res = run([tern_bin, "plugin", "link", want], 120)
                steps.append(("tern", "done", "linked the Tern pane (command palette: Open Outcomes S&T Tree)") if res.ok
                             else ("tern", "failed", f"could not link the Tern pane: {res.error}"))

    steps.append(_cli_step(resolved_root, home))
    steps.append(_skill_step(resolved_root, home))
    steps.append(_workflow_skills_step(home, run=run, skills_repo=skills_repo, skills_dir=skills_dir))
    return steps
