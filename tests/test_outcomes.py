"""Adversarial unit tests for N-level S&T Outcome Core, Hydration, Sessions, Tether, and CLI.

Covers:
- Arbitrary N-level S&T recursion (depth 0..N), ancestor spine, children_of, edit_step, recursive Context Packs
- Dual-speed capture; 'selected' is never refused, missing reasons show as gaps
- Optimistic CAS revision conflict rejection
- Append-only deterministic boundary checkpoints + Context Pack freshness
- Parallel worktree hydration + unborn git repo fallback + empty-repos workspace fallback + dirty-worktree archive guard
- SessionRegistry, live Tern pane resolution, and absolute `omp` binary discovery under restricted daemon PATH
- Agent tabs of a Tern window from `tern inspect`, and handing one to a step (attach, move, checkpoint guard)
- Direct Tether HTTP client (swarm peers, chat start, move) + graceful offline degradation
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Tuple
from unittest import mock

from outcomes_core import (
    ConflictError,
    DirtyWorktreeError,
    OutcomeStore,
    SessionRegistry,
    TetherClient,
    ValidationError,
    WorktreeRegistry,
    hydrate_outcome,
    inspect_tern_panes,
    step_showing,
    resolve_omp_bin,
    resolve_session_state,
    window_agent_tabs,
)
from outcomes_core.hydration import dirty_worktrees_for_outcome
from outcomes_core.store import OutcomeError


def _init_git_repo(path: Path, *, commit: bool = True) -> None:
    path.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@local",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@local",
    }
    subprocess.run(["git", "-C", str(path), "init", "-b", "main"], check=True, capture_output=True, env=env)
    if commit:
        (path / "README.md").write_text("# demo\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(path), "add", "README.md"], check=True, capture_output=True, env=env)
        subprocess.run(["git", "-C", str(path), "commit", "-m", "init"], check=True, capture_output=True, env=env)


class OutcomeCoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = OutcomeStore(self.root / "store")

    def test_unlimited_roots_and_archiving(self) -> None:
        ids = []
        for i in range(6):
            res = self.store.create_outcome(f"Root {i + 1}")
            ids.append(res["outcome"]["id"])
        self.assertEqual(len(self.store.active_roots()), 6)
        self.store.archive_outcome(ids[0])
        self.assertEqual(len(self.store.active_roots()), 5)

    def test_a_step_stays_with_its_conversation_not_its_tab(self) -> None:
        reg = SessionRegistry(self.store.root.parent / "conversations.json")
        reg.record("step-a", pane_id="7", session_id="first", exclusive=True, store=self.store.root)
        tree = str(self.store.root.resolve())
        self.assertEqual(reg.conversation_step("7", "first"), ("step-a", tree))
        self.assertEqual(reg.conversation_step("7", "second"), (None, ""))  # a new one in the reused tab
        self.assertEqual(reg.conversation_step("9", "first"), ("step-a", tree))  # resumed in another tab
        self.assertEqual(reg.conversation_step("7"), ("step-a", tree))  # a helper asks for its tab

        reg.release_pane("7", "second")
        self.assertEqual(reg.pane_owners(), {})
        self.assertEqual(reg.conversation_step("7", "first"), ("step-a", tree))
        # A step handed to the tab before its conversation is known belongs to whoever is there.
        reg.record("step-b", pane_id="7", exclusive=True, store=self.store.root)
        self.assertEqual(reg.conversation_step("7", "second")[0], "step-b")

    def test_moving_a_step_takes_its_branch_and_leaves_its_old_group(self) -> None:
        def add(title: str, parent: str | None = None) -> str:
            return self.store.create_outcome(title, parent_id=parent)["outcome"]["id"]

        wrong, right = add("Wrong place"), add("Right place")
        home = add("Home", right)
        step, stays = add("Step", wrong), add("Stays", wrong)
        below = add("Below", step)
        hidden = add("Hidden", below)
        self.store.archive_outcome(hidden)
        self.store.set_sufficiency_group(wrong, "both", [step, stays], "Together they cover it")

        self.store.edit_step(step, parent_id=home)
        self.assertEqual([a["id"] for a in self.store.ancestors(hidden)], [right, home, step, below])
        self.assertEqual([self.store.get_node(i)["depth"] for i in (step, below, hidden)], [2, 3, 4])
        self.assertEqual(self.store.get_node(step)["sufficiencyGroup"], "")
        self.assertEqual(self.store.get_sufficiency_groups(wrong)[0]["childIds"], [stays])
        self.assertIn("Right place", (self.store.root / "packs" / below / "general.md").read_text(encoding="utf-8"))

        for target in (step, hidden, "no-such-step"):
            with self.assertRaises(OutcomeError):
                self.store.edit_step(step, parent_id=target)
        self.assertEqual(self.store.get_node(step)["parentId"], home)

        self.store.edit_step(step, parent_id="")
        self.assertIsNone(self.store.get_node(step)["parentId"])
        self.assertEqual([self.store.get_node(i)["depth"] for i in (step, below, hidden)], [0, 1, 2])
        self.store.edit_step(step, title="Renamed")  # an ordinary edit leaves the place alone
        self.assertIsNone(self.store.get_node(step)["parentId"])

    def test_n_level_st_hierarchy_ancestor_spine_and_edit_step(self) -> None:
        # Build a 4-level S&T tree (depth 0 -> 1 -> 2 -> 3) plus a sibling at depth 1
        d0 = self.store.create_outcome(
            "Ship Outcomes S&T",
            strategy="Give every session explicit strategic lineage",
            tactic="Embed zoomable S&T steps natively in Tern and omp",
            sufficiency="Three core surfaces cover capture, navigation, and execution",
        )["outcome"]
        d1_a = self.store.create_outcome(
            "Tern Zoomable S&T Block",
            parent_id=d0["id"],
            strategy="Local fidelity without losing higher-level why",
            tactic="Zoom into Step X with compressed ancestor spine",
            sufficiency="Spine + local card + leaf nesting cover full tree traversal",
        )["outcome"]
        d1_sib = self.store.create_outcome(
            "Sibling Strategy Branch",
            parent_id=d0["id"],
            strategy="Unrelated sibling that must NOT appear in d1_a's child ancestor spine",
        )["outcome"]
        d2 = self.store.create_outcome(
            "Inline S&T Step Editor",
            parent_id=d1_a["id"],
            strategy="Progressive elaboration without leaving Tern",
            tactic="Dock field switcher editing S/T/N/TJ/Su",
        )["outcome"]
        d3_leaf = self.store.create_outcome(
            "Sufficiency Field Sync",
            parent_id=d2["id"],
            strategy="Keep step sufficiency aligned with child coverage",
            tactic="Store sufficiency text on step and render in pack",
        )["outcome"]

        self.assertEqual(d0["depth"], 0)
        self.assertEqual(d1_a["depth"], 1)
        self.assertEqual(d2["depth"], 2)
        self.assertEqual(d3_leaf["depth"], 3)

        # Ancestor spine for depth 3 must be exact direct path [d0, d1_a, d2] — NO d1_sib!
        spine_ids = [a["id"] for a in self.store.ancestor_chain(d3_leaf["id"])]
        self.assertEqual(spine_ids, [d0["id"], d1_a["id"], d2["id"]])
        self.assertNotIn(d1_sib["id"], spine_ids)

        # Direct children vs recursive descendants
        self.assertEqual({c["id"] for c in self.store.children_of(d0["id"])}, {d1_a["id"], d1_sib["id"]})
        self.assertEqual(len(self.store.descendants_of(d0["id"])), 4)
        self.assertEqual(self.store.children_of(d3_leaf["id"]), [])

        # edit_step works on ANY depth (including root depth 0 and leaf depth 3)
        edited_leaf = self.store.edit_step(
            d3_leaf["id"],
            necessity="Without sufficiency text, parent reviews miss gaps",
            tactic_justification="Single string field allows fast progressive elaboration before formal groups",
            sufficiency="Leaf — add nested steps when protocol splits",
        )["outcome"]
        self.assertEqual(edited_leaf["necessity"], "Without sufficiency text, parent reviews miss gaps")
        self.assertEqual(
            edited_leaf["parallelAssumption"],
            "Single string field allows fast progressive elaboration before formal groups",
        )
        self.assertEqual(edited_leaf["sufficiency"], "Leaf — add nested steps when protocol splits")

        # Recursive Context Pack includes full ancestor spine, parent tactic, and step fields
        pack = self.store.read_pack(d3_leaf["id"])
        self.assertIn("depth: 3", pack)
        self.assertIn(d0["id"], pack)
        self.assertIn(d1_a["id"], pack)
        self.assertIn(d2["id"], pack)
        self.assertNotIn(d1_sib["id"], pack)
        self.assertIn("**Parent Tactic:** Dock field switcher editing S/T/N/TJ/Su", pack)
        self.assertIn("**Sufficiency (children):** Leaf — add nested steps when protocol splits", pack)

        # step_view returns focused step + ancestors + direct children
        view = self.store.step_view(d1_a["id"])
        self.assertEqual([a["id"] for a in view["ancestors"]], [d0["id"]])
        self.assertEqual([c["id"] for c in view["children"]], [d2["id"]])

    def test_selecting_is_never_refused_and_missing_reasons_show_as_gaps(self) -> None:
        root = self.store.create_outcome("Ship outcome layer", tactic="Native Tern + omp S&T layer")["outcome"]
        split = self.store.capture_or_steer(root["id"], "split", "Build Android Outcomes tab", source="mobile")
        child = split["createdChild"]
        self.assertEqual(child["disposition"], "provisional")
        self.assertEqual(child["depth"], 1)

        chosen = self.store.promote_or_update(child["id"], disposition="selected")
        self.assertEqual(chosen["outcome"]["disposition"], "selected")
        early = next(n for n in self.store.snapshot()["nodes"] if n["id"] == child["id"])
        self.assertIn("missing_necessity", early["coherence"]["stGaps"])
        self.assertIn("missing_sufficiency_group", early["coherence"]["stGaps"])

        self.store.set_sufficiency_group(
            root["id"],
            "g1",
            [child["id"]],
            coverage_claim="Android tab covers mobile glance & steer in v1",
            mode="all_required",
        )
        promoted = self.store.promote_or_update(
            child["id"],
            tactic="Add opt-in Outcomes tab in wm3/android",
            necessity="Phone is the primary away-from-desk steering surface",
            parallel_assumption="Additive wm3.schema.json avoids double mobile churn",
            invalidation_signal="User ignores Outcomes tab and reverts to Chats list",
            disposition="selected",
        )
        self.assertEqual(promoted["outcome"]["disposition"], "selected")
        snap = self.store.snapshot()
        node = next(n for n in snap["nodes"] if n["id"] == child["id"])
        self.assertEqual(node["coherence"]["stGaps"], [])

    def test_cas_revision_conflict_rejected(self) -> None:
        r1 = self.store.create_outcome("Root A")
        stale_rev = r1["revision"]
        self.store.capture_or_steer(r1["outcome"]["id"], "note", "first note", expected_revision=stale_rev)
        with self.assertRaises(ConflictError):
            self.store.capture_or_steer(r1["outcome"]["id"], "steer", "raced steer", expected_revision=stale_rev)

    def test_append_only_checkpoints_and_context_pack_freshness(self) -> None:
        root = self.store.create_outcome("Coherence across PC and phone", capability_tags=["macos-arm64"])["outcome"]
        t0 = time.monotonic()
        self.store.record_checkpoint(
            root["id"],
            session_id="pc-sess-1",
            host_id="linux-ws",
            oh_stage="execute",
            cwd="/tmp/worktree-a",
            branch="outcome/test",
            head="abc1234",
            dirty=True,
            last_decision="Used additive wm3.schema.json routes",
            open_blocker="",
            next_step="Wire Android OutcomesScreen",
        )
        self.store.record_checkpoint(
            root["id"],
            session_id="phone-sess-2",
            host_id="mac-seed",
            oh_stage="review",
            last_decision="Confirmed <5s glance card layout",
            surface="mobile-tether",
        )
        elapsed_ms = (time.monotonic() - t0) * 1000
        self.assertLess(elapsed_ms, 2000)

        cps = self.store.list_checkpoints(root["id"])
        self.assertEqual(len(cps), 2)
        pack = self.store.read_pack(root["id"])
        self.assertIn("# Context pack: Coherence across PC and phone", pack)
        # Review annotates Build; it isn't the next workflow stage.
        self.assertIn("oh-stage: execute", pack)
        self.assertIn("Used additive wm3.schema.json routes", pack)
        self.assertIn("Confirmed <5s glance card layout", pack)
        self.assertIn("capabilities: macos-arm64", pack)

    def test_parallel_worktree_hydration_and_dirty_archive_guard(self) -> None:
        base_repo = self.root / "repos" / "demo"
        _init_git_repo(base_repo)
        skills_root = self.root / "skills"
        (skills_root / "aim").mkdir(parents=True)
        (skills_root / "aim" / "SKILL.md").write_text("# aim\n", encoding="utf-8")

        o1 = self.store.create_outcome(
            "Outcome One",
            repos=[{"name": "demo", "role": "primary", "skills": ["aim"]}],
        )["outcome"]
        o2 = self.store.create_outcome(
            "Outcome Two",
            repos=[{"name": "demo", "role": "primary", "skills": ["aim"]}],
        )["outcome"]

        reg = WorktreeRegistry(self.root / "registry.json")
        h1 = hydrate_outcome(
            o1,
            registry=reg,
            worktrees_root=self.root / "worktrees",
            repos_root=self.root / "repos",
            skills_root=skills_root,
            host_id="test-host",
        )
        h2 = hydrate_outcome(
            o2,
            registry=reg,
            worktrees_root=self.root / "worktrees",
            repos_root=self.root / "repos",
            skills_root=skills_root,
            host_id="test-host",
        )
        self.assertNotEqual(h1.primary_path, h2.primary_path)
        self.assertTrue((h1.primary_path / ".agents" / "skills" / "aim").is_symlink())
        self.assertEqual(reg.match_outcome_for_cwd(h1.primary_path, host_id="test-host"), o1["id"])
        self.assertEqual(reg.match_outcome_for_cwd(h2.primary_path, host_id="test-host"), o2["id"])

        (h1.primary_path / "WIP.txt").write_text("uncommitted work\n", encoding="utf-8")
        with self.assertRaises(DirtyWorktreeError):
            self.store.archive_outcome(
                o1["id"],
                dirty_checker=lambda oid: dirty_worktrees_for_outcome(reg, oid, host_id="test-host"),
            )
        archived = self.store.archive_outcome(
            o1["id"],
            dirty_checker=lambda oid: dirty_worktrees_for_outcome(reg, oid, host_id="test-host"),
            force=True,
        )
        self.assertEqual(archived["outcome"]["status"], "archived")
        self.assertTrue(archived["outcome"].get("parkedDirty"))

    def test_unborn_git_repo_and_empty_repos_fallback(self) -> None:
        unborn_repo = self.root / "repos" / "unborn-outcomes"
        _init_git_repo(unborn_repo, commit=False)
        o_unborn = self.store.create_outcome(
            "Unborn Repo Step",
            repos=[{"name": "unborn-outcomes", "role": "primary"}],
        )["outcome"]
        reg = WorktreeRegistry(self.root / "registry.json")
        res = hydrate_outcome(
            o_unborn,
            registry=reg,
            worktrees_root=self.root / "worktrees",
            repos_root=self.root / "repos",
            host_id="test-host",
        )
        self.assertEqual(res.primary_path, unborn_repo.resolve())
        self.assertTrue(any("no commits yet" in w for w in res.preflight_warnings))

        o_empty = self.store.create_outcome("Strategic Review (No Repos)")["outcome"]
        res_empty = hydrate_outcome(
            o_empty,
            registry=reg,
            worktrees_root=self.root / "worktrees",
            repos_root=self.root / "repos",
            host_id="test-host",
            allow_empty_repos=True,
        )
        self.assertTrue(res_empty.primary_path.is_dir())

    def test_session_registry_and_daemon_path_omp_resolution(self) -> None:
        # Simulate Tern daemon PATH missing omp while ~/.local/share/tern/omp/bin/omp exists
        fake_home = self.root / "fake-home"
        fake_omp = fake_home / ".local" / "share" / "tern" / "omp" / "bin" / "omp"
        fake_omp.parent.mkdir(parents=True, exist_ok=True)
        fake_omp.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake_omp.chmod(fake_omp.stat().st_mode | stat.S_IXUSR)

        resolved = resolve_omp_bin(env={"HOME": str(fake_home), "PATH": "/usr/bin:/bin"}, strict=True)
        self.assertEqual(resolved, str(fake_omp))

        # Create a real on-disk omp session journal in a temporary OMP_SESSIONS_DIR
        sess_dir = self.root / "omp-sessions" / "-tmp-step-1"
        sess_dir.mkdir(parents=True, exist_ok=True)
        real_sid = "01a29099-05e8-70f5-82ed-72dc3d951471"
        real_journal = sess_dir / f"2026-12-20T08-00-00Z_{real_sid}.jsonl"
        real_journal.write_text('{"type":"session"}\n', encoding="utf-8")
        prev_sess_env = os.environ.get("OMP_SESSIONS_DIR")
        os.environ["OMP_SESSIONS_DIR"] = str(self.root / "omp-sessions")
        self.addCleanup(
            lambda: os.environ.__setitem__("OMP_SESSIONS_DIR", prev_sess_env)
            if prev_sess_env is not None
            else os.environ.pop("OMP_SESSIONS_DIR", None)
        )

        # Session registry + live pane vs saved session resolution
        sreg = SessionRegistry(self.root / "sessions.json")
        sreg.record("step-1", pane_id="999001", session_id=real_sid, cwd="/tmp/step-1")
        live_panes = {
            "999001": {
                "paneId": "999001",
                "title": "omp: step-1",
                "cwd": "/tmp/step-1",
                "exited": None,
                "live": True,
                "working": True,
                "ompSessionFile": "/tmp/2026-12-20T08-00-00Z_01a29099-05e8-70f5-82ed-72dc3d951471.jsonl",
                "sessionId": "01a29099-05e8-70f5-82ed-72dc3d951471",
            }
        }
        st_live = resolve_session_state(
            "step-1",
            session_entries=sreg.for_outcome("step-1"),
            checkpoints=[],
            live_panes=live_panes,
        )
        self.assertTrue(st_live["hasExisting"])
        self.assertTrue(st_live["hasLivePane"])
        self.assertEqual(st_live["livePaneId"], "999001")
        self.assertEqual(st_live["savedSessionId"], "01a29099-05e8-70f5-82ed-72dc3d951471")
        self.assertEqual(st_live["summary"], "Working in Tern")

        # After pane closes, saved session ID remains resumable
        sreg.record("step-1", session_id="01a29099-05e8-70f5-82ed-72dc3d951471", cwd="/tmp/step-1")
        st_saved = resolve_session_state(
            "step-1",
            session_entries=sreg.for_outcome("step-1"),
            checkpoints=[],
            live_panes={},
        )
        self.assertTrue(st_saved["hasExisting"])
        self.assertFalse(st_saved["hasLivePane"])
        self.assertEqual(st_saved["savedSessionId"], "01a29099-05e8-70f5-82ed-72dc3d951471")
        self.assertEqual(st_saved["summary"], "Saved session")

        # Fake or nonexistent session IDs in checkpoints must NEVER claim hasExisting
        st_fake = resolve_session_state(
            "step-fake",
            session_entries=[],
            checkpoints=[{"sessionId": "today-session", "cwd": "/tmp/step-1"}],
            live_panes={},
        )
        self.assertFalse(st_fake["hasExisting"])
        self.assertIsNone(st_fake["savedSessionId"])
        self.assertEqual(st_fake["summary"], "No session yet")

        # Step with no session
        st_none = resolve_session_state("step-empty", session_entries=[], checkpoints=[], live_panes={})
        self.assertFalse(st_none["hasExisting"])
        self.assertEqual(st_none["summary"], "No session yet")

    @staticmethod
    def _pane_session_id(pane_id: int) -> str:
        return f"01a29099-05e8-70f5-82ed-72dc3d95{pane_id:04d}"

    def _fake_tern(self) -> Path:
        """A stand-in `tern` that answers `inspect --json [--window KEY]` from canned payloads.

        First window (""): agents in panes 101, 102 (on screen, working) and 104 (in a tab the
        user named "Scratch"), the Outcomes pane 103, a shell 105 and an agent that exited, 106.
        Window "2": one agent, pane 201.
        """

        def pane(pid: int, title: str, *, agent: bool = True, quiet: int = 0, working: bool = False, exited: Any = None) -> Dict[str, Any]:
            return {
                "pane": pid,
                "title": title,
                "cwd": f"/tmp/pane-{pid}",
                "exited": exited,
                "working": working,
                "quiet_ms": quiet,
                "omp_session_file": f"/tmp/omp/2026-12-20T08-00-00Z_{self._pane_session_id(pid)}.jsonl" if agent else None,
            }

        def tab(number: int, shown: bool, blocks: List[Tuple[int, bool]], name: Any = None) -> Dict[str, Any]:
            return {
                "number": number,
                "name": name,
                "shown": shown,
                "blocks": [{"id": pid, "focused": focused} for pid, focused in blocks],
            }

        clients = [{"window": "", "kind": "window"}, {"window": "2", "kind": "window"}]
        first = {
            "sessions": [
                {
                    "name": "Default",
                    "shown": True,
                    "tabs": [
                        tab(1, False, [(101, True)]),
                        tab(2, True, [(102, True), (103, False)]),
                        tab(3, False, [(104, True), (105, False)], name="Scratch"),
                        tab(4, False, [(106, True)]),
                    ],
                }
            ],
            "panes": [
                pane(101, "\U000f0567 API: draft the client", quiet=900),
                pane(102, "\U000f06a5 PLUGIN: wire the menu", quiet=5, working=True),
                pane(103, "Outcomes", agent=False),
                pane(104, "omp", quiet=50),
                pane(105, "zsh", agent=False),
                pane(106, "omp", exited=0),
            ],
            "clients": clients,
        }
        second = {
            "sessions": [{"name": "Default", "shown": True, "tabs": [tab(1, True, [(201, True)])]}],
            "panes": [pane(201, "DOCS: tidy the README")],
            "clients": clients,
        }
        bin_dir = self.root / "fake-tern"
        bin_dir.mkdir()
        (bin_dir / "inspect-first.json").write_text(json.dumps(first), encoding="utf-8")
        (bin_dir / "inspect-2.json").write_text(json.dumps(second), encoding="utf-8")
        fake = bin_dir / "tern"
        fake.write_text(
            "#!/bin/sh\n"
            'if [ "$1" != inspect ]; then printf "%s\\n" "$@" >> "$(dirname "$0")/commands"; [ "$1" = focus ]; exit; fi\n'
            "win=first\n"
            'while [ $# -gt 0 ]; do [ "$1" = --window ] && win="${2:-first}"; shift; done\n'
            'cat "$(dirname "$0")/inspect-$win.json"\n',
            encoding="utf-8",
        )
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        return fake

    def test_helper_turns_never_become_panes_or_clear_a_same_name_retry(self) -> None:
        step = self.store.create_outcome("Delegated work")["outcome"]["id"]
        sessions = self.root / "worker-sessions.json"
        directory = self.root / "worker-sessions.json.helpers"
        directory.mkdir()
        env = dict(os.environ, OUTCOMES_STORE=str(self.store.root), OUTCOMES_SESSIONS=str(sessions),
                   TERN_BIN=str(self._fake_tern()))
        cli = Path(__file__).resolve().parents[1] / "cli" / "outcomes.py"

        def snapshot() -> Dict[str, bool]:
            result = json.loads(subprocess.check_output(["python3", str(cli), "--json", "workers"], env=env))
            self.assertNotIn(step, result["workers"])
            self.assertNotIn("deleted", result["helpers"])
            return {h["run"]: h["working"] for h in result["helpers"].get(step, [])}

        observation = dict(step=step, store=str(self.store.root.resolve()), name="Builder", pid=os.getpid())
        old, new = directory / "old.json", directory / "new.json"
        old.write_text(json.dumps(observation))
        new.write_text(json.dumps(observation))
        (directory / "other.json").write_text(json.dumps(dict(observation, store="/another/tree")))
        (directory / "missing.json").write_text(json.dumps(dict(observation, step="deleted")))
        (directory / "partial.json").write_text("{")
        self.assertEqual(snapshot(), {"old": True, "new": True})
        text = subprocess.check_output(["python3", str(cli), "workers"], env=env, text=True)
        self.assertIn(f"{step}\thelper:Builder\tworking", text)
        old.unlink()
        self.assertEqual(snapshot(), {"new": True})
        # A stalled observer still has a live process; PID presence alone is not activity.
        past = time.time() - 10
        os.utime(new, (past, past))
        self.assertEqual(snapshot(), {"new": False})
        # A fresh observation cannot survive a process death either.
        child = subprocess.Popen(["true"])
        child.wait()
        new.write_text(json.dumps(dict(observation, pid=child.pid)))
        self.assertEqual(snapshot(), {"new": False})
        past = time.time() - 70
        os.utime(new, (past, past))
        self.assertEqual(snapshot(), {})
        self.assertFalse(new.exists())
        self.assertFalse(sessions.exists())

    def test_worker_observation_keeps_detached_sightings_but_never_invents_idle(self) -> None:
        from outcomes_core.observation import observe_workers, worker_scope

        fake = self._fake_tern()
        step = self.store.create_outcome("Shared work")["outcome"]["id"]
        registry = SessionRegistry(self.root / "workers.json")
        scope = worker_scope(self.store.root)
        first = fake.with_name("inspect-first.json")
        second = fake.with_name("inspect-2.json")
        data = json.loads(first.read_text())
        data["clients"] = [{"window": ""}]
        first.write_text(json.dumps(data))
        remote = json.loads(second.read_text())
        remote["panes"][0]["working"] = True
        second.write_text(json.dumps(remote))

        def observe(*panes: str) -> dict:
            payload = json.dumps({"request": scope, "panes": panes})
            with mock.patch.dict(os.environ, TERN_BIN=str(fake)):
                return observe_workers(self.store.root, registry.path, payload)

        self.assertEqual(observe()["coverage"], "unavailable")
        self.assertFalse(registry.path.exists())
        for pid, key in ((102, ""), (201, "2")):
            registry.record(step, pane_id=str(pid), session_id=self._pane_session_id(pid),
                            store=self.store.root, window_key=key)
        before = registry.path.read_bytes()
        report = observe("102", "201")
        self.assertEqual(report["coverage"], "complete")
        self.assertEqual({w["paneId"] for w in report["workers"] if w["working"]}, {"102", "201"})
        self.assertNotIn("/tmp/", json.dumps(report))
        self.assertEqual(registry.path.read_bytes(), before)
        remote["panes"][0]["working"] = False
        second.write_text(json.dumps(remote))
        self.assertIs(observe("201")["workers"][0]["working"], False)
        del remote["panes"][0]["working"]
        second.write_text(json.dumps(remote))
        missing = observe("201")
        self.assertEqual(missing["coverage"], "partial")
        self.assertIsNone(missing["workers"][0]["working"])
        second.unlink()
        partial = observe("102", "201")
        self.assertEqual(partial["coverage"], "partial")
        self.assertEqual([w["paneId"] for w in partial["workers"]], ["102"])
        self.assertEqual(observe()["workers"], [])
        first.unlink()
        self.assertEqual(observe("102")["coverage"], "unavailable")
        self.assertFalse(fake.with_name("commands").exists())

    def test_worker_observation_refuses_cross_project_and_reused_panes(self) -> None:
        from outcomes_core.observation import observe_workers, worker_scope

        fake = self._fake_tern()
        step = self.store.create_outcome("Shared name")["outcome"]["id"]
        other = OutcomeStore(self.root / "other")
        other.create_outcome("Unrelated project", outcome_id=step)
        scope = worker_scope(self.store.root)
        registry = SessionRegistry(self.root / "sessions.json")

        def observe(request: dict) -> dict:
            payload = json.dumps({"request": request, "panes": ["102"]})
            with mock.patch.dict(os.environ, TERN_BIN=str(fake)):
                return observe_workers(self.store.root, registry.path, payload)

        sid = self._pane_session_id(102)
        registry.record(step, pane_id="102", session_id=sid, store=self.store.root, window_key="")
        self.assertEqual(observe(scope)["workers"][0]["outcomeId"], step)
        node = self.store.root / "nodes" / f"{step}.json"
        original = node.read_bytes()
        node.write_text(json.dumps({**json.loads(original), "createdAt": "2001-01-01T00:00:00Z"}))
        self.assertEqual(observe(scope)["workers"], [])  # same project and id, different step
        node.write_bytes(original)
        for bad in (worker_scope(other.root), {**scope, "argv": ["focus", "102"]},
                    {**scope, "op": "focus_worker"}, {**scope, "store": str(other.root)}):
            self.assertEqual(observe(bad)["coverage"], "unavailable")
        registry.record(step, pane_id="102", session_id=sid, store=other.root, window_key="")
        self.assertEqual(observe(scope)["workers"], [])
        registry.record(step, pane_id="102", session_id=self._pane_session_id(999),
                        store=self.store.root, window_key="")
        reused = observe(scope)
        self.assertEqual(reused["coverage"], "partial")
        self.assertEqual(reused["workers"], [])
        new_step = self.store.create_outcome("Rebound")["outcome"]["id"]
        registry.record(new_step, pane_id="102", session_id=sid, store=self.store.root, window_key="", exclusive=True)
        self.assertEqual(observe(scope)["workers"], [])
        self.assertEqual(observe(worker_scope(self.store.root))["workers"][0]["outcomeId"], new_step)
        registry.record(step, pane_id="102", session_id=sid, store=self.store.root, window_key="")
        ambiguous = observe(worker_scope(self.store.root))
        self.assertEqual(ambiguous["coverage"], "partial")
        self.assertEqual(ambiguous["workers"], [])
        registry.path.write_text("not JSON")
        self.assertEqual(observe(scope)["coverage"], "unavailable")
        self.assertFalse(fake.with_name("commands").exists())

    def test_board_pins_the_active_sibling_and_rejects_an_idle_or_reassigned_tab(self) -> None:
        fake = self._fake_tern()
        a = self.store.create_outcome("Coordinator")["outcome"]["id"]
        b = self.store.create_outcome("Receiver")["outcome"]["id"]
        registry = SessionRegistry(self.root / "board-sessions.json")
        for pid in (101, 102):
            registry.record(b, pane_id=str(pid), session_id=self._pane_session_id(pid), store=self.store.root)
        env = dict(os.environ, OUTCOMES_STORE=str(self.store.root), OUTCOMES_SESSIONS=str(registry.path),
                   TERN_BIN=str(fake), TERN_WINDOW_KEY="")
        cli = Path(__file__).resolve().parents[1] / "cli" / "outcomes.py"

        def post(target: str):
            return subprocess.run(["python3", str(cli), "--json", "board", a, "--post", "Use v2", "--to", b,
                                   "--to-worker", target], env=env, capture_output=True, text=True)

        sent = post("current")
        self.assertEqual(sent.returncode, 0, sent.stderr)
        identity = "session:" + self._pane_session_id(102)
        self.assertEqual(json.loads(sent.stdout)["message"]["toWorker"], identity)
        self.assertIn("No matching worker", post("session:" + self._pane_session_id(101)).stderr)
        registry.record(a, pane_id="102", session_id=self._pane_session_id(102), exclusive=True, store=self.store.root)
        self.assertIn("No matching worker", post(identity).stderr)
        self.assertFalse(fake.with_name("commands").exists())

    def test_worker_activity_and_focus_follow_the_exact_bound_conversation(self) -> None:
        fake = self._fake_tern()
        a = self.store.create_outcome("Worker A")["outcome"]["id"]
        b = self.store.create_outcome("Worker B")["outcome"]["id"]
        registry = SessionRegistry(self.root / "worker-sessions.json")
        for pid in (101, 102, 105, 106, 201):
            registry.record(a, pane_id=str(pid), session_id=self._pane_session_id(pid), store=self.store.root)
        registry.record(b, pane_id="104", session_id=self._pane_session_id(999), store=self.store.root)
        cli = Path(__file__).resolve().parents[1] / "cli" / "outcomes.py"
        env = {k: v for k, v in os.environ.items() if k not in ("TERN_PANE", "TERN_WINDOW_KEY")}
        env.update(OUTCOMES_STORE=str(self.store.root), OUTCOMES_SESSIONS=str(registry.path), TERN_BIN=str(fake))

        def run(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(["python3", str(cli), "--json", *args], env=env,
                                  capture_output=True, text=True)

        def snapshot() -> Dict[str, Any]:
            result = run("workers")
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)["workers"]

        self.assertEqual({k: [(t["paneId"], t["working"]) for t in v] for k, v in snapshot().items()},
                         {a: [("101", False), ("102", True), ("201", False)]})
        saved = fake.with_name("inspect-first.json")
        data = json.loads(saved.read_text(encoding="utf-8"))
        next(p for p in data["panes"] if p["pane"] == 102)["working"] = False
        saved.write_text(json.dumps(data), encoding="utf-8")
        self.assertFalse(any(t["working"] for t in snapshot()[a]))

        focused = run("focus-worker", a, "201", self._pane_session_id(201))
        self.assertEqual(focused.returncode, 0, focused.stderr)
        self.assertEqual(fake.with_name("commands").read_text(encoding="utf-8").splitlines(),
                         ["focus", "--window", "2", "201"])

        for stage, kind in (("aim", "dissent"), ("problem-weave", "salvage"), ("solution-space", "simulate"), ("ship", "review")):
            with self.subTest(stage=stage, kind=kind):
                self.store.set_oh_stage(a, stage)
                self.store.set_autopilot(a, True)
                sid = self._pane_session_id(201)
                result = run("adversarial", a, kind, "--worker", "201", sid)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(json.loads(run("due", a, "--pane-id", "101", "--session-id",
                                                self._pane_session_id(101)).stdout)["due"])
                owner = ("due", a, "--pane-id", "201", "--session-id", sid)
                delivery = json.loads(run(*owner).stdout)
                self.assertEqual(delivery["requestId"], json.loads(result.stdout)["requestId"])
                self.assertIn("skill://" + kind, delivery["text"])
                self.assertFalse(json.loads(run(*owner, "--turn-end").stdout)["due"])
                self.assertFalse(self.store.get_node(a).get("autopilot"))
                self.assertEqual(self.store.get_node(a)["ohStage"], stage)
                self.assertFalse(self.store.get_node(a).get("adversarialChecks"))

        registry.record(b, pane_id="102", session_id=self._pane_session_id(102), exclusive=True, store=self.store.root)
        for oid, pid, sid in ((a, 102, 102), (b, 102, 999), (a, 105, 105), (a, 106, 106)):
            refused = run("adversarial", oid, "review", "--worker", str(pid), self._pane_session_id(sid))
            self.assertNotEqual(refused.returncode, 0)
            self.assertIn("closed or changed steps", refused.stderr)
            stale = run("focus-worker", oid, str(pid), self._pane_session_id(sid))
            self.assertNotEqual(stale.returncode, 0)
            self.assertIn("closed or changed steps", stale.stderr)
        self.assertEqual(fake.with_name("commands").read_text(encoding="utf-8").splitlines(),
                         ["focus", "--window", "2", "201"])

    def test_accepting_a_proposed_step_accepts_the_proposals_above_it_only(self) -> None:
        def add(title: str, parent: str | None, disposition: str) -> str:
            made = self.store.create_outcome(title, parent_id=parent, disposition=disposition)
            return made["outcome"]["id"]

        def disposition(oid: str) -> str:
            return self.store.get_node(oid)["disposition"]

        set_aside = add("Put off", None, "deferred")
        parent = add("Proposed parent", set_aside, "candidate")
        child = add("Proposed child", parent, "candidate")
        sibling = add("Proposed sibling", parent, "candidate")

        self.store.promote_or_update(child, disposition="deferred")
        self.assertEqual(disposition(parent), "candidate")

        self.store.promote_or_update(child, disposition="selected")
        self.assertEqual(
            [disposition(i) for i in (set_aside, parent, child, sibling)],
            ["deferred", "selected", "selected", "candidate"],
        )

    def test_a_tagged_step_resolves_across_projects_only_when_unambiguous(self) -> None:
        home = self.root / ".outcomes"
        other = OutcomeStore(home / "projects" / "other")
        step = other.create_outcome("Build elsewhere")["outcome"]["id"]
        (home / "store").symlink_to(other.root)
        env = dict(os.environ, HOME=str(self.root), OUTCOMES_STORE=str(self.store.root))
        cli = Path(__file__).resolve().parents[1] / "cli" / "outcomes.py"

        def match(oid: str) -> dict:
            return json.loads(subprocess.check_output(["python3", str(cli), "--json", "match-step", oid], env=env))

        self.assertEqual(match(step), {"outcomeId": step, "store": str(other.root)})
        self.assertFalse((home / "sessions.json").exists())
        self.assertEqual(match("missing"), {"outcomeId": None, "store": ""})
        self.assertEqual(match("../nodes/" + step), {"outcomeId": None, "store": ""})
        self.store.create_outcome("Duplicate", outcome_id=step)
        self.assertEqual(match(step), {"outcomeId": None, "store": ""})

    def test_live_workers_survive_saved_history_and_another_trees_same_id(self) -> None:
        registry = SessionRegistry(self.root / "sessions.json")
        step = "shared-step"
        registry.record(step, pane_id="1", session_id="active", store=self.store.root)
        for n in range(12):
            registry.record(step, session_id=f"past-{n}", store=self.store.root)
        registry.record(step, pane_id="2", session_id="other", store=self.root / "other")
        self.assertEqual(registry.conversation_step("1"), (step, str(self.store.root)))
        self.assertEqual(registry.conversation_step("2"), (step, str(self.root / "other")))

    def test_worker_actions_require_this_tree_and_live_session_even_on_a_shared_id(self) -> None:
        fake = self._fake_tern()
        other = OutcomeStore(self.root / "other")
        step = self.store.create_outcome("Shared ID")["outcome"]["id"]
        other.create_outcome("Different work", outcome_id=step)
        registry = SessionRegistry(self.root / "sessions.json")
        sid = self._pane_session_id(102)
        registry.record(step, pane_id="102", session_id=sid, store=other.root, exclusive=True)
        registry.record(step, pane_id="101", session_id=self._pane_session_id(999), store=self.store.root)
        registry.record(step, pane_id="104", session_id=self._pane_session_id(104))  # old, unscoped
        cli = Path(__file__).resolve().parents[1] / "cli" / "outcomes.py"
        env = dict(os.environ, OUTCOMES_SESSIONS=str(registry.path), TERN_BIN=str(fake), TERN_WINDOW_KEY="")

        def run(store: OutcomeStore, *args: str, ok: bool = True) -> Any:
            result = subprocess.run(["python3", str(cli), "--store", str(store.root), "--json", *args],
                                    env=env, text=True, capture_output=True)
            self.assertEqual(result.returncode == 0, ok, result.stderr or result.stdout)
            return json.loads(result.stdout) if ok else result.stderr

        self.assertEqual(run(self.store, "workers")["workers"], {})
        self.assertFalse(run(self.store, "agent-tabs", step)["hasLivePane"])
        self.assertEqual(run(other, "workers")["workers"][step][0]["paneId"], "102")
        self.assertIn("closed or changed", run(self.store, "focus-worker", step, "102", sid, ok=False))
        self.assertIn("No agent", run(self.store, "next", step, ok=False))
        self.assertFalse(fake.with_name("commands").exists())
        run(self.store, "checkpoint", step, "--pane-id", "102", "--session-id", sid)
        self.assertEqual(run(self.store, "match-pane", "102")["store"], str(other.root))
        run(self.store, "attach", step, "--pane-id", "102")
        self.assertEqual(run(other, "workers")["workers"], {})
        self.assertEqual(run(self.store, "workers")["workers"][step][0]["sessionId"], sid)

    def test_local_worker_inspection_distinguishes_unknown_from_idle(self) -> None:
        fake = self._fake_tern()
        step = self.store.create_outcome("Inspect me")["outcome"]["id"]
        reg = SessionRegistry(self.root / "sessions.json")
        reg.record(step, pane_id="102", session_id=self._pane_session_id(102), store=self.store.root)
        cli = Path(__file__).resolve().parents[1] / "cli" / "outcomes.py"
        env = dict(os.environ, OUTCOMES_STORE=str(self.store.root), OUTCOMES_SESSIONS=str(reg.path),
                   TERN_BIN=str(fake), TERN_WINDOW_KEY="")

        def report() -> dict:
            return json.loads(subprocess.check_output(["python3", str(cli), "--json", "workers"], env=env))

        self.assertEqual(report()["coverage"], "complete")
        saved = reg.path.read_bytes()
        reg.path.write_text("not JSON")
        self.assertEqual(report()["coverage"], "unavailable")
        reg.path.write_bytes(saved)
        first = fake.with_name("inspect-first.json")
        data = json.loads(first.read_text())
        del next(p for p in data["panes"] if p["pane"] == 102)["working"]
        first.write_text(json.dumps(data))
        unknown = report()
        self.assertEqual(unknown["coverage"], "partial")
        self.assertIsNone(unknown["workers"][step][0]["working"])
        fake.with_name("inspect-2.json").unlink()
        data["panes"] = []
        first.write_text(json.dumps(data))
        self.assertEqual(report()["coverage"], "partial")
        first.unlink()
        self.assertEqual(report()["coverage"], "unavailable")

    def test_recording_build_progress_does_not_transfer_the_coordinators_tab(self) -> None:
        fake = self._fake_tern()
        step = self.store.create_outcome("Build me")["outcome"]["id"]
        registry = SessionRegistry(self.root / "bound.json")
        cli = Path(__file__).resolve().parents[1] / "cli" / "outcomes.py"

        def stage(name: str, pane: str) -> None:
            env = dict(os.environ, OUTCOMES_STORE=str(self.store.root), OUTCOMES_SESSIONS=str(registry.path),
                       TERN_BIN=str(fake), TERN_PANE=pane)
            done = subprocess.run(["python3", str(cli), "stage", step, name], env=env,
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)

        stage("execute", "101")
        self.assertEqual(registry.pane_owners(), {})
        parent = self.store.create_outcome("Coordinator")["outcome"]["id"]
        registry.record(parent, pane_id="101", session_id=self._pane_session_id(101), store=self.store.root)
        stage("aim", "101")
        stage("execute", "101")
        self.assertEqual(self.store.get_node(step)["ohStage"], "execute")
        self.assertEqual(registry.pane_owners(), {"101": parent})
        self.assertNotIn("assignment", self.store.get_node(step))

    def test_window_agent_tabs_from_tern_inspect(self) -> None:
        fake = self._fake_tern()
        with mock.patch.dict(os.environ, {"TERN_WINDOW_KEY": ""}):
            panes = inspect_tern_panes(str(fake))

        # Only live agents of the asked window: the tab on screen first, then the most recently
        # active; named by the tab's own name when it has one, else the title without its icon.
        tabs = window_agent_tabs(panes, "", {"104": "step-x"})
        self.assertEqual([t["paneId"] for t in tabs], ["102", "104", "101"])
        self.assertEqual([t["title"] for t in tabs], ["PLUGIN: wire the menu", "Scratch", "API: draft the client"])
        self.assertEqual([t["tab"] for t in tabs], [2, 3, 1])
        self.assertEqual([t["outcomeId"] for t in tabs], [None, "step-x", None])
        self.assertEqual([t["working"] for t in tabs], [True, False, False])
        self.assertEqual([t["onScreen"] for t in tabs], [True, False, False])
        self.assertEqual(tabs[0]["sessionId"], self._pane_session_id(102))
        self.assertEqual(tabs[0]["cwd"], "/tmp/pane-102")

        self.assertEqual([t["paneId"] for t in window_agent_tabs(panes, "2")], ["201"])
        self.assertEqual(window_agent_tabs(panes, "7"), [])

    def test_step_showing_is_the_one_open_in_the_pane_nearest_the_agent(self) -> None:
        def pane(pid, program, title, window="", tab=1, on_screen=True):
            return {"paneId": pid, "windowKey": window, "program": program, "title": title, "live": True,
                    "tabNumber": tab, "onScreen": on_screen, "focused": False}

        nodes = [
            {"id": "daily", "title": "Test daily flow", "status": "active"},
            {"id": "other", "title": "Ship the thing", "status": "active"},
            {"id": "old-twin", "title": "Test daily flow", "status": "archived"},
        ]
        panes = {
            "1": pane("1", "omp", "AGENT: work", tab=2),
            "2": pane("2", "outcomes.tree", "Outcomes · Test daily flow", tab=2),
            "3": pane("3", "outcomes.tree", "Outcomes · Ship the thing", window="9"),
        }
        # The pane in the agent's own tab wins over one in another window; an archived twin is ignored.
        shown = step_showing(panes, nodes, "1")
        self.assertEqual((shown["where"], shown["paneId"], [n["id"] for n in shown["steps"]]), ("beside", "2", ["daily"]))
        # Asked from another window's agent, that window's pane is the one meant.
        panes["4"] = pane("4", "omp", "AGENT: other", window="9", tab=5)
        shown = step_showing(panes, nodes, "4")
        self.assertEqual((shown["where"], [n["id"] for n in shown["steps"]]), ("window", ["other"]))
        # A pane on the tree's top level is open on no step; with no pane there is nothing to mean.
        panes["2"]["title"] = "Outcomes"
        self.assertEqual(step_showing(panes, nodes, "1")["steps"], [])
        self.assertEqual(step_showing({"1": panes["1"]}, nodes, "1")["where"], "none")

    def test_step_tabs_lists_agents_under_a_step_grouped_by_repo(self) -> None:
        repos = {}
        for name in ("alpha", "beta"):
            repos[name] = self.root / name
            repos[name].mkdir()
            subprocess.run(["git", "init", "-q", str(repos[name])], check=True)

        def pane(pid: int, cwd: Path) -> Dict[str, Any]:
            return {
                "pane": pid, "title": f"AGENT {pid}", "cwd": str(cwd), "exited": None, "working": False,
                "quiet_ms": pid, "omp_session_file": f"/tmp/omp/2026-12-20T08-00-00Z_{self._pane_session_id(pid)}.jsonl",
            }

        payload = {
            "sessions": [{"name": "Default", "shown": True, "tabs": [
                {"number": n, "name": None, "shown": n == 1, "blocks": [{"id": 300 + n, "focused": True}]} for n in range(1, 6)
            ]}],
            "panes": [pane(301, repos["alpha"]), pane(302, repos["beta"]), pane(303, repos["alpha"]),
                      pane(304, repos["alpha"]), pane(305, repos["alpha"])],
            "clients": [{"window": "", "kind": "window"}],
        }
        bin_dir = self.root / "fake-tern-steps"
        bin_dir.mkdir()
        (bin_dir / "payload.json").write_text(json.dumps(payload), encoding="utf-8")
        fake = bin_dir / "tern"
        fake.write_text('#!/bin/sh\ncat "$(dirname "$0")/payload.json"\n', encoding="utf-8")
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)

        root = self.store.create_outcome("Root")["outcome"]["id"]
        zoomed = self.store.create_outcome("Zoomed", parent_id=root)["outcome"]["id"]
        mid = self.store.create_outcome("Middle", parent_id=zoomed)["outcome"]["id"]
        deep = self.store.create_outcome("Deep", parent_id=mid)["outcome"]["id"]
        sibling = self.store.create_outcome("Sibling", parent_id=root)["outcome"]["id"]
        rejected = self.store.create_outcome("Abandoned", parent_id=zoomed, disposition="rejected")["outcome"]["id"]
        hidden = self.store.create_outcome("Under abandoned", parent_id=rejected)["outcome"]["id"]
        sreg = SessionRegistry(self.root / "sessions.json")
        for step, pid in ((deep, 301), (zoomed, 302), (sibling, 303), (hidden, 304)):
            sreg.record(step, pane_id=str(pid), session_id=self._pane_session_id(pid), cwd="/tmp", store=self.store.root)
        # 305 is not recorded at all.

        cli_path = Path(__file__).resolve().parents[1] / "cli" / "outcomes.py"
        env = {k: v for k, v in os.environ.items() if k not in ("TERN_WINDOW_KEY", "TERN_PANE")}
        env.update(OUTCOMES_STORE=str(self.store.root), OUTCOMES_SESSIONS=str(self.root / "sessions.json"),
                   OUTCOMES_REGISTRY=str(self.root / "worktrees.json"), OMP_SESSIONS_DIR=str(self.root / "omp-sessions"),
                   TERN_BIN=str(fake))
        res = subprocess.run(["python3", str(cli_path), "--json", "step-tabs", zoomed, "--window", ""],
                             capture_output=True, text=True, env=env)
        self.assertEqual(res.returncode, 0, res.stderr)
        groups = json.loads(res.stdout)["repos"]
        got = [(g["repo"], [(s["title"], [t["paneId"] for t in s["tabs"]]) for s in g["steps"]]) for g in groups]
        # Only the two scoped active workers: sibling, abandoned branch, and unbound tab are out.
        self.assertEqual(got, [("alpha", [("Deep", ["301"])]), ("beta", [("Zoomed", ["302"])])])

    def test_session_registry_moves_a_tab_between_steps(self) -> None:
        sid = self._pane_session_id(501)
        sess_dir = self.root / "omp-sessions" / "-tmp-a"
        sess_dir.mkdir(parents=True)
        (sess_dir / f"2026-12-20T08-00-00Z_{sid}.jsonl").write_text('{"type":"session"}\n', encoding="utf-8")
        worktree = self.root / "worktrees" / "step-a"
        worktree.mkdir(parents=True)

        sreg = SessionRegistry(self.root / "sessions.json")
        sreg.record("step-a", pane_id="501", session_id=sid, cwd=str(worktree), tether_chat_id="chat-1", peer="mini")
        self.assertEqual(sreg.pane_owners(), {"501": "step-a"})

        # Attaching the tab to another step takes its pane and session from the first one,
        # which keeps what is still its own (the Tether chat).
        sreg.record("step-b", pane_id="501", session_id=sid, cwd=str(worktree), exclusive=True)
        self.assertEqual(sreg.pane_owners(), {"501": "step-b"})
        (left,) = sreg.for_outcome("step-a")
        self.assertIsNone(left["paneId"])
        self.assertIsNone(left["sessionId"])
        self.assertEqual(left["tetherChatId"], "chat-1")

        live_panes = {
            "501": {"paneId": "501", "title": "omp", "cwd": str(worktree), "live": True, "working": False, "sessionId": sid}
        }
        with mock.patch.dict(os.environ, {"OMP_SESSIONS_DIR": str(self.root / "omp-sessions")}):
            # The step it left shows no agent: not through the worktree the tab still sits in,
            # and not as a session to resume while that session runs for the other step.
            st_a = resolve_session_state(
                "step-a",
                session_entries=sreg.for_outcome("step-a"),
                checkpoints=[{"sessionId": sid, "cwd": str(worktree)}],
                live_panes=live_panes,
                pane_owners=sreg.pane_owners(),
            )
            st_b = resolve_session_state(
                "step-b",
                session_entries=sreg.for_outcome("step-b"),
                checkpoints=[],
                live_panes=live_panes,
                pane_owners=sreg.pane_owners(),
            )
            # Once the tab is closed the session is free again for the step that checkpointed in it.
            st_a_closed = resolve_session_state(
                "step-a",
                session_entries=sreg.for_outcome("step-a"),
                checkpoints=[{"sessionId": sid, "cwd": str(worktree)}],
                live_panes={},
                pane_owners=sreg.pane_owners(),
            )
        self.assertFalse(st_a["hasLivePane"])
        self.assertIsNone(st_a["savedSessionId"])
        self.assertTrue(st_b["hasLivePane"])
        self.assertEqual(st_b["livePaneId"], "501")
        self.assertEqual(st_a_closed["savedSessionId"], sid)

        # A step left with nothing of its own drops out of the registry.
        sreg.record("step-c", pane_id="501", session_id=sid, exclusive=True)
        self.assertNotIn("step-b", sreg.all())
        self.assertEqual(sreg.pane_owners(), {"501": "step-c"})

    def test_cli_attaches_an_open_agent_tab_and_moves_it(self) -> None:
        fake = self._fake_tern()
        step_a = self.store.create_outcome("Step A")["outcome"]["id"]
        step_b = self.store.create_outcome("Step B")["outcome"]["id"]
        cli_path = Path(__file__).resolve().parents[1] / "cli" / "outcomes.py"
        env = {k: v for k, v in os.environ.items() if k not in ("TERN_WINDOW_KEY", "TERN_PANE")}
        env.update(
            OUTCOMES_STORE=str(self.store.root),
            OUTCOMES_SESSIONS=str(self.root / "sessions.json"),
            OUTCOMES_REGISTRY=str(self.root / "worktrees.json"),
            OMP_SESSIONS_DIR=str(self.root / "omp-sessions"),
            TERN_BIN=str(fake),
        )

        def cli(*args: str, ok: bool = True) -> Any:
            res = subprocess.run(["python3", str(cli_path), "--json", *args], capture_output=True, text=True, env=env)
            self.assertEqual(res.returncode == 0, ok, res.stderr or res.stdout)
            return json.loads(res.stdout) if ok else res.stderr

        self.assertIn("No agent", cli("next", step_a, "--stage", "solution-space", ok=False))
        self.assertIn("No agent", cli("autopilot", step_a, "play", ok=False))
        self.assertFalse(self.store.get_node(step_a).get("autopilot"))
        self.assertEqual(self.store.get_node(step_a)["ohStage"], "aim")
        # A helper can be first to register, before its parent was ever bound.
        result = cli("session-record", step_a, "--pane-id", "102", "--session-id", self._pane_session_id(999))
        self.assertFalse(result["recorded"])
        self.assertIsNone(cli("match-pane", "102")["outcomeId"])
        # A passive registration does not mean this agent has received an assignment.
        cli("session-record", step_a, "--pane-id", "102", "--session-id", self._pane_session_id(102))
        attached = cli("attach", step_a, "--pane-id", "102")
        self.assertEqual(attached["paneTitle"], "PLUGIN: wire the menu")
        self.assertEqual(attached["sessionId"], self._pane_session_id(102))
        self.assertTrue(attached["working"])
        self.assertEqual(attached["movedFromId"], "")
        tree = str(self.store.root.resolve())
        self.assertEqual(cli("match-pane", "102"), {"outcomeId": step_a, "store": tree})
        self.assertTrue(cli("agent-tabs", step_a, "--window", "")["hasLivePane"])

        # Selection is a distinct request. A stage click while the agent is busy
        # waits behind the acknowledgement; another worker cannot take either.
        sid = attached["sessionId"]
        owner = ("--session-id", sid, "--pane-id", "102", "--accept-assignment")
        other = ("--session-id", self._pane_session_id(101), "--pane-id", "101", "--accept-assignment")
        assignment = self.store.get_node(step_a)["assignment"]
        cli("attach", step_a, "--pane-id", "102")
        self.assertEqual(self.store.get_node(step_a)["assignment"], assignment)
        request = cli("next", step_a, "--source", "tern", "--stage", "solution-space")
        self.assertEqual(request["stage"], "solution-space")
        self.assertIn("Queued", request["message"])
        self.assertEqual(self.store.get_node(step_a)["ohStage"], "aim")
        self.assertFalse(cli("due", step_a, *other)["due"])
        # A helper inherits the tab's pane id but is not its live conversation.
        helper = ("--pane-id", "102", "--session-id", self._pane_session_id(999))
        cli("session-record", step_a, *helper)
        cli("checkpoint", step_a, *helper, "--cwd", "/tmp/pane-102")
        self.assertFalse(cli("due", step_a, *helper, "--accept-assignment")["due"])
        self.assertEqual(cli("workers")["workers"][step_a][0]["sessionId"], sid)
        ack = cli("due", step_a, *owner)
        self.assertEqual((ack["kind"], ack["requestId"]), ("ack", assignment["id"]))
        self.assertFalse(cli("due", step_a, *owner)["due"])
        self.assertTrue(cli("assignment-reply", step_a, ack["requestId"], "--session-id", sid)["recorded"])
        self.assertFalse(cli("due", step_a, *other)["due"])
        run = cli("due", step_a, *owner)
        self.assertEqual(run["requestId"], request["requestId"])
        self.assertIn("skill://solution-space", run["text"])
        self.assertFalse(cli("due", step_a, *owner)["due"])
        # The highlighted stage is runnable too; recording progress isn't a click.
        cli("stage", step_a, "solution-space")
        self.assertFalse(cli("due", step_a, *owner)["due"])
        cli("next", step_a, "--stage", "solution-space")
        self.assertEqual(cli("due", step_a, *owner)["stage"], "solution-space")

        play = cli("autopilot", step_a, "play")
        self.assertEqual(play["stage"], "execute")
        self.assertEqual(cli("due", step_a, *owner)["requestId"], play["requestId"])
        cli("next", step_a, "--source", "tern", "--stage", "aim")
        self.assertFalse(self.store.get_node(step_a).get("autopilot"))
        self.assertEqual(cli("due", step_a, *owner)["stage"], "aim")
        self.assertFalse(cli("due", step_a, *owner, "--turn-end")["due"])

        # What another step is offered in each window: Step A's agent says whose it is.
        offer = cli("agent-tabs", step_b, "--window", "")
        self.assertFalse(offer["hasLivePane"])
        self.assertEqual(
            [(t["paneId"], t["outcomeTitle"]) for t in offer["agentTabs"]],
            [("102", "Step A"), ("104", ""), ("101", "")],
        )
        self.assertEqual([t["paneId"] for t in cli("agent-tabs", step_b, "--window", "2")["agentTabs"]], ["201"])

        # Taking it for Step B moves it: one step at a time.
        moved = cli("attach", step_b, "--pane-id", "102")
        self.assertEqual((moved["movedFromId"], moved["movedFromTitle"]), (step_a, "Step A"))
        self.assertFalse(cli("due", step_a, *owner)["due"])
        self.assertEqual(cli("due", step_b, *owner)["kind"], "ack")
        self.assertEqual(cli("match-pane", "102"), {"outcomeId": step_b, "store": tree})
        self.assertFalse(cli("agent-tabs", step_a, "--window", "")["hasLivePane"])
        self.assertTrue(cli("agent-tabs", step_b, "--window", "")["hasLivePane"])

        # A checkpoint from a session that still reports to Step A does not take the tab back.
        cli("checkpoint", step_a, "--session-id", attached["sessionId"], "--pane-id", "102", "--cwd", "/tmp/pane-102")
        self.assertEqual(cli("match-pane", "102"), {"outcomeId": step_b, "store": tree})

        self.assertIn("That tab is closed", cli("attach", step_b, "--pane-id", "106", ok=False))
        self.assertIn("That tab is closed", cli("attach", step_b, "--pane-id", "999", ok=False))
        self.assertIn("No agent is running in that tab", cli("attach", step_b, "--pane-id", "105", ok=False))
        self.assertEqual(cli("match-pane", "105"), {"outcomeId": None, "store": ""})

    def test_tether_client_live_http_and_offline_degradation(self) -> None:
        class MockTetherHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                if self.path == "/chats":
                    body = json.dumps({
                        "chats": [{"id": "c-101", "title": "Step", "peer": "muness-mbp", "state": "ended"}],
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(404)
                self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), MockTetherHandler)
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(srv.shutdown)
        self.addCleanup(srv.server_close)

        client = TetherClient(base_url=f"http://127.0.0.1:{port}")
        st = client.status()
        self.assertTrue(st["online"])
        self.assertEqual(st["chats"][0]["id"], "c-101")

        # Where Tether is not set up nothing asks for it; where it is, the listing says so.
        cli = Path(__file__).resolve().parent.parent / "cli" / "outcomes.py"
        home = self.root / "tether-home"
        home.mkdir()
        env = {k: v for k, v in os.environ.items() if k not in ("WMMM_TETHER", "OUTCOMES_SKIP_TETHER")}
        env.update({"HOME": str(home), "OUTCOMES_STORE": str(self.root / "tether-store"), "OUTCOMES_SKIP_TERN": "1"})

        def run(*argv: str, **extra: str) -> subprocess.CompletedProcess:
            return subprocess.run([sys.executable, str(cli), *argv], capture_output=True, text=True, env={**env, **extra})

        there = {"WMMM_TETHER": f"http://127.0.0.1:{port}"}
        run("--json", "add", "A step")
        self.assertEqual(json.loads(run("--json", "list").stdout)["tetherUrl"], "")
        self.assertTrue(json.loads(run("--json", "list", **there).stdout)["tetherOnline"])
        # The pane is told how to get Tether only where there is none.
        help_lines = json.loads(run("--json", "list", "--fast").stdout)["tetherHelp"]
        self.assertEqual(len(help_lines), 2)
        self.assertIn("DM Muness on LinkedIn", help_lines[1])
        self.assertEqual(json.loads(run("--json", "list", **there).stdout)["tetherHelp"], [])
        said = run("unaligned", "--only", "chat").stdout
        self.assertIn("so no chats were listed.\n  With Tether", said)

        # An offline Tether degrades cleanly: status() does not raise.
        offline = TetherClient(base_url="http://127.0.0.1:1", timeout=0.3).status()
        self.assertFalse(offline["online"])
        self.assertEqual(offline["chats"], [])

    def test_cli_repo_specs_keep_origins_that_contain_colons(self) -> None:
        cli = Path(__file__).resolve().parent.parent / "cli" / "outcomes.py"
        env = {
            **os.environ,
            "OUTCOMES_STORE": str(self.root / "repo-spec-store"),
            "OUTCOMES_SKIP_TERN": "1",
            "OUTCOMES_SKIP_TETHER": "1",
            "TERN_PANE": "",
        }

        def run(*args: str) -> dict:
            res = subprocess.run(
                ["python3", str(cli), "--json", *args], capture_output=True, text=True, env=env, check=True
            )
            return json.loads(res.stdout)

        oid = run(
            "add",
            "Repo spec step",
            "--repo",
            "app:https://github.com/acme/app.git:primary:/srv/app",
            "--repo",
            "lib:git@github.com:acme/lib.git",
        )["outcome"]["id"]
        repos = run("detail", oid)["outcome"]["repos"]
        self.assertEqual(
            [(r["name"], r["origin"], r["role"], r.get("localPath", "")) for r in repos],
            [
                ("app", "https://github.com/acme/app.git", "primary", "/srv/app"),
                ("lib", "git@github.com:acme/lib.git", "reach", ""),
            ],
        )

        # `edit --repo` replaces the list; an empty role still takes a local path.
        run("edit", oid, "--repo", "solo:ssh://git@host:2222/acme/solo.git::/srv/solo")
        repos = run("detail", oid)["outcome"]["repos"]
        self.assertEqual(
            [(r["name"], r["origin"], r["role"], r.get("localPath", "")) for r in repos],
            [("solo", "ssh://git@host:2222/acme/solo.git", "primary", "/srv/solo")],
        )

    def test_cli_roundtrip_edit_and_dry_run_launch_modes(self) -> None:
        cli = Path(__file__).resolve().parent.parent / "cli" / "outcomes.py"
        cli_sess_dir = self.root / "cli-omp-sessions" / "-bucket"
        cli_sess_dir.mkdir(parents=True, exist_ok=True)
        (cli_sess_dir / "2026-12-20T08-00-00Z_01a29099-05e8-70f5-82ed-72dc3d951471.jsonl").write_text(
            '{"type":"session"}\n', encoding="utf-8"
        )
        env = {
            **os.environ,
            "OUTCOMES_STORE": str(self.root / "cli-store"),
            "OUTCOMES_REGISTRY": str(self.root / "cli-reg.json"),
            "OUTCOMES_SESSIONS": str(self.root / "cli-sessions.json"),
            "OUTCOMES_REPOS_ROOT": str(self.root),
            "OMP_SESSIONS_DIR": str(self.root / "cli-omp-sessions"),
            "OUTCOMES_SKIP_TERN": "1",
            "OUTCOMES_SKIP_TETHER": "1",
            "TERN_PANE": "",
        }
        add = subprocess.run(
            ["python3", str(cli), "--json", "add", "CLI Root Step", "--tactic", "Launch omp per step"],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        oid = json.loads(add.stdout)["outcome"]["id"]

        # Edit S&T fields via CLI
        subprocess.run(
            [
                "python3",
                str(cli),
                "--json",
                "edit",
                oid,
                "--necessity",
                "Needed to keep work anchored",
                "--sufficiency",
                "Single root step sufficient for smoke test",
            ],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )

        # Dry-run --new launch resolves absolute omp path & configured workspace cwd
        launch_new = subprocess.run(
            ["python3", str(cli), "launch", oid, "--new", "--dry-run"],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        info = json.loads(launch_new.stdout)
        self.assertEqual(info["outcomeId"], oid)
        self.assertEqual(info["sessionMode"], "new_session")
        self.assertEqual(Path(info["cwd"]).resolve(), self.root.resolve())
        self.assertTrue(Path(info["pack"]).is_file())

        # Record a saved session -> --open --dry-run plans resume_session with --resume
        subprocess.run(
            [
                "python3",
                str(cli),
                "session-record",
                oid,
                "--session-id",
                "01a29099-05e8-70f5-82ed-72dc3d951471",
                "--cwd",
                str(self.root),
            ],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        launch_open = subprocess.run(
            ["python3", str(cli), "launch", oid, "--open", "--dry-run"],
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        open_info = json.loads(launch_open.stdout)
        self.assertEqual(open_info["sessionMode"], "resume_session")
        self.assertIn("--resume", open_info["cmd"])
        self.assertTrue(any("01a29099-05e8-70f5-82ed-72dc3d951471.jsonl" in arg for arg in open_info["cmd"]))

    def test_oh_workflow_stage_progression_and_adversarial_dissent_review(self):
        root = self.store.create_outcome(
            "Pipeline step",
            strategy="Deliver clean OH stage tracking",
            tactic="Track aim -> ... -> ship + dissent/review at any stage",
        )["outcome"]
        oid = root["id"]
        self.assertEqual(root["ohStage"], "aim")

        # Advance via 'next' and jump directly to execute
        r1 = self.store.set_oh_stage(oid, "next")
        self.assertEqual(r1["ohStage"], "problem-space")
        self.assertIn("aim", r1["outcome"]["completedStages"])

        r2 = self.store.set_oh_stage(oid, "execute")
        self.assertEqual(r2["ohStage"], "execute")
        # Jumping past solution-space records what actually ran, never fabricating skipped stages.
        self.assertIn("problem-space", r2["outcome"]["completedStages"])
        self.assertNotIn("solution-space", r2["outcome"]["completedStages"])

        # Checks & simulations at any stage (simulate, dissent, review, salvage)
        self.store.record_adversarial_check(oid, "simulate", verdict="risk-found", summary="Retry collides with edit")
        self.store.record_adversarial_check(oid, "dissent", verdict="adjust", summary="Added cross-tree lenses")
        self.store.record_adversarial_check(oid, "review", verdict="aligned", summary="Matches root aim")
        pack = self.store.read_pack(oid)
        self.assertIn("Open Horizons Position", pack)
        self.assertIn("[*execute*]", pack)
        self.assertIn("not a required sequence", pack)
        self.assertIn("Checks & Simulations", pack)
        self.assertIn("simulate", pack)
        self.assertIn("dissent", pack)
        self.assertIn("review", pack)

        # CLI stage + adversarial --dry-run (v2 intent prompts, including simulate)
        cli = Path(__file__).resolve().parents[1] / "cli" / "outcomes.py"
        env = {**os.environ, "OUTCOMES_STORE": str(self.store.root), "OUTCOMES_REPOS_ROOT": str(self.root)}
        for kind in ("dissent", "simulate"):
            adv = subprocess.run(
                ["python3", str(cli), "adversarial", oid, kind, "--dry-run"],
                capture_output=True,
                text=True,
                env=env,
                check=True,
            )
            adv_info = json.loads(adv.stdout)
            self.assertEqual(adv_info["kind"], kind)
            self.assertEqual(adv_info["ohStage"], "execute")
            self.assertIn(f"/skill:{kind}", adv_info["prompt"])
            self.assertNotIn("PROCEED / ADJUST / RECONSIDER", adv_info["prompt"])
            self.assertNotIn("Steel-man", adv_info["prompt"])

        salv = subprocess.run(
            ["python3", str(cli), "--json", "adversarial", oid, "salvage", "--dry-run"],
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        salv_info = json.loads(salv.stdout)
        self.assertEqual(salv_info["kind"], "salvage")
        self.assertEqual(salv_info["ohStage"], "execute")
        self.assertIn("/skill:salvage", salv_info["prompt"])


if __name__ == "__main__":
    unittest.main()
