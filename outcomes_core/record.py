"""One readable document with a step's whole story (`outcomes record STEP`).

A step's story is spread over its fields, notes, checkpoints, challenges and the
`.oh/*.md` files the stage skills write where its agents worked. `render_record`
gathers it into one complete Markdown document for a person, oldest first. Context
packs are trimmed for agents; this is not.

Pure functions: they read the store and the folders they are given, and write
nothing except `write_record`.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from .store import OH_STAGE_ORDER, OutcomeError, OutcomeStore

_STATUS_WORDS = {
    "active": "in progress",
    "paused": "paused",
    "blocked": "blocked",
    "needs_judgment": "waiting for your decision",
    "done": "done",
    "archived": "archived",
}
_DISPOSITION_WORDS = {
    "provisional": "not decided yet",
    "candidate": "proposed",
    "selected": "chosen",
    "rejected": "not chosen",
    "deferred": "for later",
}
_MODE_WORDS = {
    "all_required": "all of these are needed",
    "alternatives": "any one of these is enough",
    "conditional": "which one applies depends on conditions",
}
# Who or what recorded a note. `steer ... --source` names it; these are the values the
# pane, the omp plugin and the flow code use. Anything else is shown as written.
_SOURCES = {
    "tern": ("the pane", True),
    "omp-overlay": ("the omp panel", True),
    "omp-agent": ("the agent", False),
    "autopilot": ("autopilot", False),
    "outcomes-continue": ("Continue on another machine", False),
    "mobile": ("the phone", True),
    "pc-plugin": ("the omp plugin", True),
    "chat": ("chat", True),
    "cli": ("the command line", True),
}
_CHALLENGE_WORDS = {"simulate": "Simulate", "dissent": "Dissent", "review": "Review", "salvage": "Salvage"}


def _words(stage: str) -> str:
    return (stage or "").replace("-", " ")


def _when(iso: Any) -> str:
    text = str(iso or "").strip()
    if not text:
        return "an unknown date"
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).strftime("%Y-%m-%d %H:%M UTC")
    except ValueError:
        return text


def _when_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _indent(text: str, pad: str = "  ") -> str:
    """Continuation lines of a list item line up under it."""
    return ("\n" + pad).join(str(text).strip().splitlines())


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _note_line(note: Dict[str, Any]) -> str:
    source = _clean(note.get("source"))
    label, human = _SOURCES.get(source, (source or "someone", True))
    text = _clean(note.get("text"))
    stance = _clean(note.get("stance")) or "note"
    if stance == "steer":
        said = "You decided:" if human else "The agent steered:"
    elif stance == "interrupt":
        said = "You interrupted:" if human else "The agent interrupted:"
    elif stance == "hypothesize":
        said = "A guess:"
    elif stance == "pause":
        said = "Paused." if text in ("", "Paused by user") else "Paused:"
        text = "" if said == "Paused." else text
    else:
        said = "Note:"
    body = f" {_indent(text)}" if text else ""
    return f"- {_when(note.get('at'))} · from {label} · **{said}**{body}"


def _reason(child: Dict[str, Any], parent: Dict[str, Any]) -> str:
    """Why a sub-step was chosen or set aside: a decision on it, else what it says for itself
    (a set-aside option's latest note, a chosen one's "why this way"), else a decision on its
    parent that names it."""
    notes = [n for n in child.get("notes") or [] if _clean(n.get("text"))]
    for note in reversed(notes):
        if note.get("stance") == "steer":
            return _clean(note["text"])
    if child.get("disposition") in ("rejected", "deferred") and notes:
        return _clean(notes[-1]["text"])
    if child.get("disposition") == "selected" and _clean(child.get("parallelAssumption")):
        return _clean(child["parallelAssumption"])
    names = [n for n in (child["id"], _clean(child.get("title"))) if n]
    for note in reversed(parent.get("notes") or []):
        text = _clean(note.get("text"))
        if note.get("stance") == "steer" and any(name in text for name in names):
            return text
    return ""


def _nested(text: str) -> str:
    """A session file's text with its headings three levels down (never past six), so they
    sit under the file's own heading. Lines inside code fences are left alone."""
    out: List[str] = []
    fenced = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        hashes = len(line) - len(line.lstrip("#"))
        if not fenced and 0 < hashes <= 6 and line[hashes : hashes + 1] == " ":
            line = "#" * min(hashes + 3, 6) + line[hashes:]
        out.append(line)
    return "\n".join(out)


def session_note_files(folders: Iterable[Any]) -> List[Dict[str, Any]]:
    """Every `.oh/*.md` in these folders (each once), newest first."""
    found: List[Dict[str, Any]] = []
    seen = set()
    for folder in folders:
        text = _clean(folder)
        if not text:
            continue
        oh = Path(text).expanduser() / ".oh"
        try:
            files = sorted(oh.glob("*.md"))
        except OSError:
            continue
        for f in files:
            try:
                key = f.resolve()
                if key in seen or not f.is_file():
                    continue
                seen.add(key)
                found.append({
                    "name": f.name,
                    "folder": str(oh),
                    "mtime": f.stat().st_mtime,
                    "text": f.read_text(encoding="utf-8", errors="replace"),
                })
            except OSError:
                continue
    found.sort(key=lambda e: (e["mtime"], e["name"]), reverse=True)
    return found


def render_record(store: OutcomeStore, step_id: str, note_files: Sequence[Dict[str, Any]] = ()) -> str:
    """The step's whole story as Markdown. `note_files`: `session_note_files` output."""
    node = store.get_node(step_id)
    ancestors = store.ancestors(step_id)
    title = _clean(node.get("title")) or step_id
    out: List[str] = [f"# {title}", ""]

    out.append("- Where it sits: " + (" › ".join([_clean(a.get("title")) or a["id"] for a in ancestors] + [title])
                                      if ancestors else "at the top of the tree"))
    status = _clean(node.get("status"))
    disposition = _clean(node.get("disposition"))
    state = _STATUS_WORDS.get(status, status)
    if disposition and disposition != "provisional":
        state += f", {_DISPOSITION_WORDS.get(disposition, disposition)}"
    out.append(f"- State: {state}")
    stage = _clean(node.get("ohStage")) or OH_STAGE_ORDER[0]
    out.append(f"- Stage: {_words(stage)}")
    done = [s for s in OH_STAGE_ORDER if s in (node.get("completedStages") or [])]
    if done:
        out.append("- Stages already completed: " + ", ".join(_words(s) for s in done))
    out.append(f"- Started: {_when(node.get('createdAt'))}. Last changed: {_when(node.get('updatedAt'))}.")
    out.append("")

    def section(heading: str, text: Any) -> None:
        body = _clean(text)
        if body:
            out.extend([f"## {heading}", "", body, ""])

    strategy = _clean(node.get("strategy"))
    section("What and why", strategy if strategy != title else "")
    tactic = _clean(node.get("tactic"))
    section("How", tactic if tactic != title else "")
    section("Why needed", node.get("necessity"))
    section("Why this way", node.get("parallelAssumption"))
    section("What would prove it wrong", node.get("invalidationSignal"))

    # Chosen sub-steps first, set-aside ones last; a reader never sees an id where a title exists.
    rank = {"selected": 0, "deferred": 2, "rejected": 3}
    kids = sorted(store.children(step_id, include_archived=True), key=lambda k: rank.get(k.get("disposition"), 1))
    titles = {k["id"]: _clean(k.get("title")) or k["id"] for k in kids}

    cover: List[str] = []
    if _clean(node.get("sufficiency")):
        cover.append(_clean(node["sufficiency"]))
        cover.append("")
    for g in store.get_sufficiency_groups(step_id):
        mode = _MODE_WORDS.get(g.get("mode"), _clean(g.get("mode")))
        named = "; ".join(titles.get(c, c) for c in g.get("childIds") or [])
        claim = f" — {_clean(g.get('coverageClaim'))}" if _clean(g.get("coverageClaim")) else ""
        cover.append(f"- {mode.capitalize()}: {named}{claim}")
    if cover:
        out.extend(["## How the sub-steps cover it", ""] + cover + [""])

    notes = sorted(node.get("notes") or [], key=lambda n: str(n.get("at") or ""))
    if notes:
        out.extend(["## The story", ""] + [_note_line(n) for n in notes] + [""])

    checks = sorted(node.get("adversarialChecks") or [], key=lambda c: str(c.get("at") or ""))
    if checks:
        out.extend(["## Challenges", ""])
        for c in checks:
            kind = _CHALLENGE_WORDS.get(c.get("kind"), _clean(c.get("kind")).capitalize())
            verdict = _clean(c.get("verdict"))
            verdict = "started, no verdict yet" if verdict in ("", "launched") else verdict
            out.append(
                f"- **{kind}**, {_words(_clean(c.get('stage')) or stage)} stage, {_when(c.get('at'))}. Verdict: {verdict}."
            )
            if _clean(c.get("summary")):
                out.append(f"  {_indent(c['summary'])}")
        out.append("")

    checkpoints = store.list_checkpoints(step_id, limit=0)
    if checkpoints:
        out.extend(["## Checkpoints", ""])
        for cp in checkpoints:
            head = f"- {_when(cp.get('recordedAt'))}, {_words(_clean(cp.get('ohStage')))} stage"
            if _clean(cp.get("branch")):
                head += f", branch {_clean(cp['branch'])}"
            out.append(head + (":" if _clean(cp.get("lastDecision")) else "."))
            if _clean(cp.get("lastDecision")):
                out.append(f"  {_indent(cp['lastDecision'])}")
            if _clean(cp.get("openBlocker")):
                out.append(f"  Open question: {_indent(cp['openBlocker'])}")
            if _clean(cp.get("nextStep")):
                out.append(f"  Next: {_indent(cp['nextStep'])}")
        out.append("")

    if kids:
        out.extend(["## Sub-steps", ""])
        for k in kids:
            disp = _clean(k.get("disposition"))
            line = f"- **{titles[k['id']]}**: {_DISPOSITION_WORDS.get(disp, disp)}"
            if disp not in ("rejected", "deferred"):  # a set-aside option has no state or stage worth reading
                line += (
                    f", {_STATUS_WORDS.get(_clean(k.get('status')), _clean(k.get('status')))}, "
                    f"{_words(_clean(k.get('ohStage')) or OH_STAGE_ORDER[0])} stage"
                )
            out.append(line)
            why = _reason(k, node) if disp in ("selected", "rejected", "deferred") else ""
            if why:
                out.append(f"  Why: {_indent(why)}")
        out.append("")

    out.extend(["## Session notes", ""])
    if not note_files:
        out.append("No `.oh` notes were found in the folders where this step's agents worked.")
        out.append("")
    for f in note_files:
        out.extend([
            f"### {f['name']}",
            "",
            f"Folder: {f['folder']}. Last changed: {_when_ts(f['mtime'])}.",
            "",
            _nested(f["text"].rstrip()),
            "",
            "---",
            "",
        ])
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out) + "\n"


def record_path(step_id: str, env: Optional[Dict[str, str]] = None) -> Path:
    """Where `--write` puts a step's document: `$XDG_CACHE_HOME/outcomes/records/ID.md`."""
    e = os.environ if env is None else env
    cache = Path(e.get("XDG_CACHE_HOME") or "~/.cache").expanduser()
    return (cache / "outcomes" / "records" / f"{step_id}.md").resolve()


def write_record(store: OutcomeStore, step_id: str, markdown: str, env: Optional[Dict[str, str]] = None) -> Path:
    """Write the document outside the tree's folder (the tree is a git checkout that commits itself)."""
    path = record_path(step_id, env)
    root = Path(store.root).resolve()
    if path == root or root in path.parents:
        raise OutcomeError(f"The notes would land inside the tree's folder ({root}). Point XDG_CACHE_HOME somewhere else.")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(markdown, encoding="utf-8")
    os.replace(tmp, path)
    return path
