"""`outcomes continue STEP --on HOST`, run against a temporary directory standing in
for the other machine's home (`LocalHomeTransport`). No ssh, tern or omp runs."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import Dict, List, Sequence
from unittest import mock

from outcomes_core import (
    LocalHomeTransport,
    OutcomeStore,
    RunResult,
    SessionRegistry,
    StepFailed,
    WorktreeRegistry,
    continue_on,
)
from outcomes_core.remote import (
    ADD_STEPS,
    CONTINUE_STEPS,
    OMP_ASSETS,
    HostContext,
    add_host,
    carry_conversation,
    ensure_tern_host,
    ensure_tools,
    list_machines,
    pair_phone,
    parse_tern_hosts,
    push_outcomes_code,
    sync_store,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@local",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@local",
}
HOST_TOOLS = (
    "sh", "git", "python3", "cat", "cp", "mv", "rm", "mkdir", "chmod", "ls", "grep", "cut", "head",
    "sha256sum", "uname", "ldd", "env", "sed", "tr", "wc", "dirname", "basename", "mktemp", "readlink",
    "tail", "sleep", "id",
)
FAKE_OMP = """#!/bin/sh
echo "$*" >> "$HOME/omp-calls.log"
case "$1" in
  --version) echo "omp/19.8.6" ;;
  plugin)
    mkdir -p "$HOME/.omp/plugins"
    printf '{"plugins": {"@open-horizon-labs/outcomes-omp": {"enabled": true, "path": "%s"}}}' "$3" \
      > "$HOME/.omp/plugins/omp-plugins.lock.json" ;;
esac
"""
FAKE_TERN = """#!/bin/sh
echo "$*" >> "$HOME/tern-calls.log"
case "$1 $2" in
  "plugin dir") echo "$HOME/.tern-plugins" ;;
  "plugin link") mkdir -p "$HOME/.tern-plugins"; echo "$3" > "$HOME/.tern-plugins/outcomes.path" ;;
  "new session") echo "$3" > "$HOME/.tern-session"; echo '{"block": 4242}' ;;
  "inspect --json")
    if [ -f "$HOME/.tern-session" ]; then
      printf '{"sessions": [{"name": "%s", "tabs": [{"blocks": [{"id": 4242, "live": true}]}]}]}\\n' "$(cat "$HOME/.tern-session")"
    else
      echo '{"sessions": []}'
    fi ;;
  "remote install") if [ -f "$HOME/.no-cron" ]; then echo "tern: crontab is not available" >&2; exit 1; fi ;;
  "remote pair") echo "QR-CODE https://pair.example/abc" ;;
esac
"""
FAKE_LOGINCTL = """#!/bin/sh
echo "$*" >> "$HOME/loginctl-calls.log"
case "$1" in
  show-user) if [ -f "$HOME/.linger" ]; then echo Linger=yes; else echo Linger=no; fi ;;
  enable-linger)
    if [ -f "$HOME/.no-linger" ]; then echo "Could not enable linger: Access denied" >&2; exit 1; fi
    : > "$HOME/.linger" ;;
esac
"""


def fake_uname(system: str, machine: str) -> str:
    return f'#!/bin/sh\ncase "$1" in -m) echo {machine} ;; *) echo {system} ;; esac\n'


def install_tool(bindir: str, name: str, body: str) -> None:
    path = Path(bindir) / name
    if path.is_symlink():
        path.unlink()
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=GIT_ENV).stdout.strip()


def make_host_bin(where: Path, without: Sequence[str] = ()) -> str:
    where.mkdir(parents=True, exist_ok=True)
    for tool in HOST_TOOLS:
        found = shutil.which(tool)
        if found and tool not in without:
            os.symlink(found, where / tool)
    return str(where)


def install_fake(home: Path, name: str, body: str) -> None:
    path = home / ".local" / "bin" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


def tree_state(repo: Path) -> Dict[str, object]:
    """Everything a carry must not change on this machine: files, index, stash, HEAD."""
    files = {}
    for p in sorted(repo.rglob("*")):
        rel = p.relative_to(repo)
        if rel.parts[0] != ".git" and p.is_file():
            files[str(rel)] = p.read_bytes()
    return {
        "files": files,
        "index": (repo / ".git" / "index").read_bytes(),
        "stash": git(repo, "stash", "list", "--format=%H %s"),
        "head": git(repo, "rev-parse", "HEAD"),
    }


class FakeRunner:
    """Stands in for local `tern` and `omp`."""

    def __init__(self, hosts: str = "") -> None:
        self.hosts = hosts
        self.calls: List[List[str]] = []

    def __call__(self, argv: Sequence[str], timeout: float) -> RunResult:
        argv = list(argv)
        self.calls.append(argv)
        if argv[1:] == ["--version"]:
            return RunResult(0, "omp/19.8.6\n")
        if argv[1:3] == ["remote", "hosts"]:
            return RunResult(0, self.hosts)
        if argv[1:3] == ["remote", "setup"]:
            self.hosts += f"me@{argv[3]}.tail.ts.net\t{argv[3]}\n"
            return RunResult(0)
        return RunResult(1, "", f"unexpected call {argv}")


class CountingTransport(LocalHomeTransport):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.calls: List[str] = []

    def run(self, script, timeout=120):
        self.calls.append("run")
        return super().run(script, timeout)

    def push(self, *args, **kwargs):
        self.calls.append("push")
        return super().push(*args, **kwargs)

    def fetch(self, *args, **kwargs):
        self.calls.append("fetch")
        return super().fetch(*args, **kwargs)

    def copy(self, *args, **kwargs):
        self.calls.append("copy")
        return super().copy(*args, **kwargs)


class RefusedTransport(CountingTransport):
    def run(self, script, timeout=120):
        self.calls.append("run")
        return RunResult(255, "", "ssh: connect to host z port 22: Connection refused")


def no_release(version: str) -> Dict[str, Dict[str, str]]:
    raise AssertionError("omp release metadata must not be read when omp is already there")


class ContinueTests(unittest.TestCase):
    source: Path
    _source_tmp: tempfile.TemporaryDirectory

    @classmethod
    def setUpClass(cls) -> None:
        # The host receives this checkout as it is now, committed in a scratch repository.
        cls._source_tmp = tempfile.TemporaryDirectory()
        cls.source = Path(cls._source_tmp.name) / "outcomes"
        for part in ("cli", "outcomes_core", "omp-extension", "tern-plugin"):
            shutil.copytree(REPO_ROOT / part, cls.source / part, ignore=shutil.ignore_patterns("__pycache__"))
        for file in (".gitignore", "plugin.toml"):
            shutil.copyfile(REPO_ROOT / file, cls.source / file)
        subprocess.run(["git", "init", "-q", "-b", "main", str(cls.source)], check=True, env=GIT_ENV)
        git(cls.source, "add", "-A")
        git(cls.source, "commit", "-q", "-m", "outcomes")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._source_tmp.cleanup()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)
        self.home = self.root / "host-home"
        self.host_path = make_host_bin(self.root / "host-bin")
        install_tool(self.host_path, "uname", fake_uname("Linux", "x86_64"))
        install_tool(self.host_path, "loginctl", FAKE_LOGINCTL)
        self.transport = CountingTransport(self.home, path=self.host_path, host="z")
        self.runner = FakeRunner()
        self.attached: List[List[str]] = []
        self.lines: List[str] = []

        local = self.root / "local"
        self.store = OutcomeStore(local / "store")
        self.wt = local / "wt" / "app"
        self.wt.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.wt)], check=True, env=GIT_ENV)
        (self.wt / ".gitignore").write_text("*.log\n", encoding="utf-8")
        (self.wt / "tracked.txt").write_text("v1\n", encoding="utf-8")
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", "first")
        self.step = self.store.create_outcome(
            "Ship the thing",
            repos=[{"name": "app", "origin": "git@example.com:me/app.git", "role": "primary"}],
        )["outcome"]["id"]
        self.worktrees = WorktreeRegistry(local / "worktrees.json")
        self.worktrees.bind(self.step, "laptop", "app", self.wt)
        self.sessions = SessionRegistry(local / "sessions.json")

        self.sessions_dir = local / "omp-sessions"
        env = mock.patch.dict(os.environ, {"OMP_SESSIONS_DIR": str(self.sessions_dir)})
        env.start()
        self.addCleanup(env.stop)

    # -- helpers -------------------------------------------------------------

    def run_continue(self, **kwargs):
        return continue_on(
            self.store, self.step, "z", self.transport,
            source_repo=self.source, worktrees=self.worktrees, sessions=self.sessions,
            local_host_id="laptop", runner=self.runner, tern_bin="tern", omp_bin="omp",
            attach_runner=lambda argv, timeout: self.attached.append(list(argv)) or 0,
            can_attach=kwargs.pop("can_attach", True),
            omp_release=kwargs.pop("omp_release", no_release), emit=self.lines.append, **kwargs,
        )

    def statuses(self, report) -> Dict[str, str]:
        return {s["step"]: s["status"] for s in report["steps"]}

    def make_dirty(self) -> None:
        """Committed work, a stash entry, an uncommitted edit, a staged new file, an untracked and an ignored file."""
        (self.wt / "tracked.txt").write_text("stashed\n", encoding="utf-8")
        git(self.wt, "stash", "-q")
        (self.wt / "tracked.txt").write_text("v2 uncommitted\n", encoding="utf-8")
        (self.wt / "staged.txt").write_text("staged\n", encoding="utf-8")
        git(self.wt, "add", "staged.txt")
        (self.wt / "untracked.txt").write_text("untracked\n", encoding="utf-8")
        (self.wt / "build.log").write_text("ignored\n", encoding="utf-8")

    def save_session(self) -> Path:
        sid = str(uuid.uuid4())
        path = self.sessions_dir / "--local-cwd--" / f"2026-12-20T00-00-00-000Z_{sid}.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text(
            json.dumps({"type": "session", "id": sid, "cwd": str(self.wt)}) + "\n"
            + json.dumps({"type": "message", "text": "hello"}) + "\n",
            encoding="utf-8",
        )
        self.sessions.record(self.step, session_id=sid, cwd=str(self.wt), host_id="laptop")
        return path

    def host_wt(self) -> Path:
        return self.home / ".outcomes" / "worktrees" / self.step / "app"

    # -- a. reach ------------------------------------------------------------

    def test_ssh_refused_stops_at_reach_with_one_sentence(self) -> None:
        transport = RefusedTransport(self.home, path=self.host_path, host="z")
        report = continue_on(
            self.store, self.step, "z", transport, source_repo=self.source, worktrees=self.worktrees,
            sessions=self.sessions, local_host_id="laptop", runner=self.runner, tern_bin="tern",
            omp_bin="omp", omp_release=no_release, emit=self.lines.append,
        )
        self.assertFalse(report["ok"])
        self.assertEqual([s["step"] for s in report["steps"]], ["reach"])
        detail = report["failedStep"]["detail"]
        self.assertTrue(detail.startswith("The only thing missing is that your SSH gets into z"), detail)
        self.assertIn("Connection refused", detail)
        self.assertEqual(transport.calls, ["run"])
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.lines, [f"reach: failed - {detail}"])

    # -- c. tools ------------------------------------------------------------

    def test_tools_names_missing_git_and_python3(self) -> None:
        path = make_host_bin(self.root / "bare-bin", without=("git", "python3"))
        transport = LocalHomeTransport(self.home, path=path, host="z")
        with self.assertRaises(StepFailed) as cm:
            ensure_tools(transport, HostContext("z"), runner=self.runner, omp_bin="omp", omp_release=no_release)
        self.assertIn("z needs git and python3", str(cm.exception))
        self.assertEqual(self.runner.calls, [])

    def test_tools_skip_omp_when_present(self) -> None:
        install_fake(self.home, "omp", FAKE_OMP)
        status, detail = ensure_tools(self.transport, HostContext("z"), runner=self.runner, omp_bin="omp", omp_release=no_release)
        self.assertEqual(status, "skipped")
        self.assertIn("omp/19.8.6", detail)

    def test_tools_refuse_an_omp_download_with_the_wrong_checksum(self) -> None:
        payload = self.root / "omp-download"
        payload.write_bytes(b"#!/bin/sh\necho omp/19.8.6\n")
        good = hashlib.sha256(payload.read_bytes()).hexdigest()

        def release(sha: str):
            return lambda version: {a: {"url": f"file://{payload}", "sha256": sha} for a in OMP_ASSETS}

        with self.assertRaises(StepFailed) as cm:
            ensure_tools(self.transport, HostContext("z"), runner=self.runner, omp_bin="omp", omp_release=release("0" * 64))
        self.assertIn("did not match its published checksum", str(cm.exception))
        installed = self.home / ".local" / "bin" / "omp"
        self.assertFalse(installed.exists())
        self.assertEqual(list((self.home / ".local" / "bin").iterdir()), [])

        with self.assertRaises(StepFailed) as cm:
            ensure_tools(self.transport, HostContext("z"), runner=self.runner, omp_bin="omp", omp_release=lambda v: {})
        self.assertIn("nothing unverified was installed", str(cm.exception))
        self.assertFalse(installed.exists())

        status, detail = ensure_tools(self.transport, HostContext("z"), runner=self.runner, omp_bin="omp", omp_release=release(good))
        self.assertEqual(status, "done", detail)
        self.assertIn("19.8.6", detail)
        self.assertEqual(installed.read_bytes(), payload.read_bytes())
        self.assertTrue(os.access(installed, os.X_OK))

    # -- d. outcomes code ----------------------------------------------------

    def test_outcomes_code_arrives_at_local_head_and_rerun_is_a_noop(self) -> None:
        install_fake(self.home, "omp", FAKE_OMP)
        ctx = HostContext("z", home=str(self.home))
        status, detail = push_outcomes_code(self.transport, ctx, source_repo=self.source)
        self.assertEqual(status, "done", detail)
        there = self.home / ".local" / "share" / "outcomes"
        self.assertEqual(git(there, "rev-parse", "HEAD"), git(self.source, "rev-parse", "HEAD"))
        self.assertEqual(git(there, "status", "--porcelain"), "")
        self.assertTrue((there / "cli" / "outcomes.py").is_file())
        self.assertIn("plugin link", (self.home / "omp-calls.log").read_text())
        # The skill comes with the plugin, for the agents that do not get it from omp.
        skill = self.home / ".agents" / "skills" / "outcomes"
        self.assertEqual(skill.resolve(), (there / "omp-extension" / "skills" / "outcomes").resolve())
        self.assertTrue((skill / "SKILL.md").is_file())
        self.assertIn("linked the skill", detail)

        status, detail = push_outcomes_code(self.transport, ctx, source_repo=self.source)
        self.assertEqual(status, "skipped", detail)
        self.assertEqual((self.home / "omp-calls.log").read_text().count("plugin link"), 1)

    def test_a_copy_installed_through_tern_is_sent_and_nothing_around_it(self) -> None:
        install_fake(self.home, "omp", FAKE_OMP)
        ctx = HostContext("z", home=str(self.home))
        there = self.home / ".local" / "share" / "outcomes"
        # The host already has a version that came from a checkout.
        push_outcomes_code(self.transport, ctx, source_repo=self.source)

        # Tern leaves plain files, here inside somebody's dotfiles repository.
        dotfiles = self.root / "dotfiles"
        installed = dotfiles / "tern" / "plugins" / "outcomes"
        shutil.copytree(self.source, installed, ignore=shutil.ignore_patterns(".git"))
        (installed / ".tern-origin.json").write_text("{}")
        (installed / "cli" / "new.py").write_text("# newer\n")
        (dotfiles / "secret").write_text("private\n")
        subprocess.run(["git", "init", "-q", "-b", "main", str(dotfiles)], check=True, env=GIT_ENV)
        git(dotfiles, "add", "-A")
        git(dotfiles, "commit", "-q", "-m", "dotfiles")

        status, detail = push_outcomes_code(self.transport, ctx, source_repo=installed)
        self.assertEqual(status, "done", detail)
        self.assertEqual(git(there, "status", "--porcelain"), "")
        sent = set(git(there, "ls-files").splitlines())
        self.assertEqual(sent, set(git(self.source, "ls-files").splitlines()) | {"cli/new.py"})

        status, detail = push_outcomes_code(self.transport, ctx, source_repo=installed)
        self.assertEqual(status, "skipped", detail)

    # -- e. the tree ---------------------------------------------------------

    def test_store_sync_keeps_work_from_both_sides(self) -> None:
        ctx = HostContext("z", home=str(self.home))
        status, detail = sync_store(self.store, self.transport, ctx)
        self.assertEqual(status, "done", detail)
        host_root = self.home / ".outcomes" / "store"
        host = OutcomeStore(host_root)
        self.assertEqual([n["id"] for n in host.list_nodes()], [n["id"] for n in self.store.list_nodes()])

        # Both sides change the same step meanwhile.
        cp = host.record_checkpoint(self.step, session_id="host-session", host_id="z", next_step="keep going on z")
        host.capture_or_steer(self.step, "note", "written on z")
        self.store.capture_or_steer(self.step, "note", "written on the laptop")

        status, detail = sync_store(self.store, self.transport, ctx)
        self.assertEqual(status, "done", detail)
        for side in (self.store, OutcomeStore(host_root)):
            notes = [n["text"] for n in side.get_node(self.step)["notes"]]
            self.assertIn("written on z", notes)
            self.assertIn("written on the laptop", notes)
            self.assertIn(cp["checkpoint"]["id"], [c["id"] for c in side.list_checkpoints(self.step)])
            self.assertIn("keep going on z", side.read_pack(self.step))
        self.assertEqual(git(self.store.root, "rev-parse", "HEAD"), git(host_root, "rev-parse", "HEAD"))
        self.assertEqual(git(host_root, "status", "--porcelain"), "")
        self.assertGreater(self.store.revision(), cp["revision"])

        status, _ = sync_store(self.store, self.transport, ctx)
        self.assertEqual(status, "skipped")

    def test_store_sync_joins_a_tree_the_host_started_on_its_own(self) -> None:
        own = OutcomeStore(self.home / ".outcomes" / "store")
        theirs = own.create_outcome("Started on z")["outcome"]["id"]
        # It may be other work: neither side takes the other's steps until the user says so.
        with self.assertRaisesRegex(StepFailed, "--join"):
            sync_store(self.store, self.transport, HostContext("z", home=str(self.home)))
        self.assertEqual([n["id"] for n in self.store.list_nodes()], [self.step])
        self.assertEqual([n["id"] for n in own.list_nodes()], [theirs])

        status, detail = sync_store(self.store, self.transport, HostContext("z", home=str(self.home), join_trees=True))
        self.assertEqual(status, "done", detail)
        for side in (self.store, OutcomeStore(self.home / ".outcomes" / "store")):
            self.assertEqual({n["id"] for n in side.list_nodes()}, {self.step, theirs})

    # -- g. the conversation -------------------------------------------------

    def test_session_file_goes_where_resume_looks_and_absent_is_skipped(self) -> None:
        install_fake(self.home, "omp", FAKE_OMP)
        ctx = HostContext("z", home=str(self.home))
        push_outcomes_code(self.transport, ctx, source_repo=self.source)
        ctx.cwd_rel = f".outcomes/worktrees/{self.step}/app"

        status, detail = carry_conversation(self.store, self.step, self.transport, ctx, sessions=self.sessions,
                                            worktrees=self.worktrees, local_host_id="laptop")
        self.assertEqual(status, "skipped")
        self.assertIn("starts fresh", detail)

        src = self.save_session()
        status, detail = carry_conversation(self.store, self.step, self.transport, ctx, sessions=self.sessions,
                                            worktrees=self.worktrees, local_host_id="laptop")
        self.assertEqual(status, "done", detail)
        there = self.home / ".omp" / "agent" / "sessions" / f"-.outcomes-worktrees-{self.step}-app" / src.name
        lines = there.read_text().splitlines()
        self.assertEqual(json.loads(lines[0])["cwd"], str(self.home / ctx.cwd_rel))
        self.assertEqual(lines[1:], src.read_text().splitlines()[1:])
        host_sessions = SessionRegistry(self.home / ".outcomes" / "sessions.json").for_outcome(self.step)
        self.assertEqual(host_sessions[0]["cwd"], str(self.home / ctx.cwd_rel))
        with mock.patch.dict(os.environ, {"OMP_SESSIONS_DIR": str(self.home / ".omp" / "agent" / "sessions")}):
            from outcomes_core.hydration import find_omp_session_file
            self.assertEqual(find_omp_session_file(host_sessions[0]["sessionId"]), there)

        # Resuming over there only added bookkeeping, and the conversation went on here: it is brought up to date.
        with there.open("a") as fh:
            fh.write(json.dumps({"type": "custom", "id": "z0", "data": {"resumed": True}}) + "\n")
            fh.write(json.dumps({"type": "message", "id": "z-cut", "message": {"role": "assistant", "content": [], "stopReason": "aborted"}}) + "\n")
        with src.open("a") as fh:
            fh.write(json.dumps({"type": "message", "id": "l1", "message": {"role": "user", "content": "said here"}}) + "\n")
        status, detail = carry_conversation(self.store, self.step, self.transport, ctx, sessions=self.sessions,
                                            worktrees=self.worktrees, local_host_id="laptop")
        self.assertEqual(status, "done", detail)
        self.assertIn("said here", there.read_text())

        # The conversation went on over there: a re-run keeps it.
        with there.open("a") as fh:
            fh.write(json.dumps({"type": "message", "id": "z1", "message": {"role": "user", "content": "said on z"}}) + "\n")
        with src.open("a") as fh:
            fh.write(json.dumps({"type": "message", "id": "l2", "message": {"role": "user", "content": "more here"}}) + "\n")
        status, detail = carry_conversation(self.store, self.step, self.transport, ctx, sessions=self.sessions,
                                            worktrees=self.worktrees, local_host_id="laptop")
        self.assertEqual(status, "skipped")
        self.assertIn("moved on", detail)
        self.assertIn("said on z", there.read_text())
        self.assertNotIn("more here", there.read_text())

    # -- the whole move ------------------------------------------------------

    def test_continue_carries_everything_and_reruns_safely(self) -> None:
        install_fake(self.home, "omp", FAKE_OMP)
        install_fake(self.home, "tern", FAKE_TERN)
        self.make_dirty()
        session = self.save_session()
        before = tree_state(self.wt)

        report = self.run_continue()
        self.assertTrue(report["ok"], self.lines)
        self.assertEqual(tuple(self.statuses(report)), CONTINUE_STEPS)
        self.assertEqual(self.statuses(report)["at-boot"], "done")
        self.assertEqual(len(self.lines), len(CONTINUE_STEPS))
        self.assertEqual(tree_state(self.wt), before)
        self.assertIn(["tern", "remote", "setup", "z"], self.runner.calls)
        self.assertEqual(self.attached, [["tern", "remote", "attach", "z"]])
        self.assertIn("enable-linger ", (self.home / "loginctl-calls.log").read_text())

        wt = self.host_wt()
        self.assertEqual((wt / "tracked.txt").read_text(), "v2 uncommitted\n")
        self.assertEqual((wt / "staged.txt").read_text(), "staged\n")
        self.assertEqual((wt / "untracked.txt").read_text(), "untracked\n")
        self.assertFalse((wt / "build.log").exists())
        self.assertEqual(git(wt, "rev-parse", "HEAD"), before["head"])
        self.assertEqual(git(wt, "symbolic-ref", "--short", "HEAD"), "main")
        self.assertEqual(git(wt, "remote", "get-url", "origin"), "git@example.com:me/app.git")

        host_reg = json.loads((self.home / ".outcomes" / "worktrees.json").read_text())["bindings"]
        self.assertEqual([v for k, v in host_reg.items() if k.startswith(f"{self.step}::")], [str(wt)])
        self.assertTrue((self.home / ".omp" / "agent" / "sessions" / f"-.outcomes-worktrees-{self.step}-app" / session.name).is_file())

        tern_calls = (self.home / "tern-calls.log").read_text()
        self.assertNotIn("remote install", tern_calls)
        self.assertLess(tern_calls.index("daemon --login"), tern_calls.index("new session"))
        # No Tern here has the host open: the agent goes to the host's first window (key "").
        self.assertIn(f"new session {self.step} --window  --json --cwd {wt} --keep-open -- env OUTCOMES_ACTIVE_ID={self.step}", tern_calls)
        self.assertIn(f"focus --window  {self.step}/omp", tern_calls)
        self.assertIn(f"OUTCOMES_STORE={self.home / '.outcomes' / 'store'}", tern_calls)
        self.assertIn(f"--resume {self.home / '.omp' / 'agent' / 'sessions'}", tern_calls)

        host_store = OutcomeStore(self.home / ".outcomes" / "store")
        for side in (self.store, host_store):
            self.assertEqual(side.get_node(self.step)["notes"][-1]["text"], "Continued on z")

        # Again, with nothing new: every step is a no-op except showing the agent.
        report = self.run_continue()
        self.assertTrue(report["ok"], self.lines)
        st = self.statuses(report)
        for step in ("tern-host", "at-boot", "tools", "outcomes", "tree", "work", "conversation", "note"):
            self.assertEqual(st[step], "skipped", (step, self.lines))
        self.assertEqual(tree_state(self.wt), before)
        self.assertEqual((self.home / "loginctl-calls.log").read_text().count("enable-linger"), 1)
        self.assertEqual((self.home / "tern-calls.log").read_text().count("new session"), 1)
        self.assertEqual(len(self.attached), 2)

        # A new local commit reaches the host on the next run.
        (self.wt / "tracked.txt").write_text("v3 committed\n", encoding="utf-8")
        git(self.wt, "commit", "-q", "-am", "second")
        report = self.run_continue()
        self.assertTrue(report["ok"], self.lines)
        self.assertEqual(self.statuses(report)["work"], "done")
        self.assertEqual(git(wt, "rev-parse", "HEAD"), git(self.wt, "rev-parse", "HEAD"))
        self.assertEqual((wt / "tracked.txt").read_text(), "v3 committed\n")
        self.assertEqual(git(wt, "status", "--porcelain"), git(self.wt, "status", "--porcelain"))
        self.assertEqual(git(wt, "status", "--porcelain"), "?? untracked.txt")
        self.assertFalse((wt / "build.log").exists())

    def test_add_readies_a_host_warns_when_it_cannot_start_at_boot_and_points_to_pair(self) -> None:
        install_fake(self.home, "omp", FAKE_OMP)
        install_fake(self.home, "tern", FAKE_TERN)
        (self.home / ".no-cron").write_text("")
        install_tool(self.host_path, "uname", fake_uname("Darwin", "arm64"))
        self.runner.hosts = "me@z.tail.ts.net\tz\n"
        report = add_host("z", self.transport, source_repo=self.source, runner=self.runner, tern_bin="tern",
                          omp_bin="omp", omp_release=no_release, emit=self.lines.append)
        self.assertTrue(report["ok"], self.lines)
        self.assertEqual(tuple(self.statuses(report)), ADD_STEPS)
        self.assertEqual(self.statuses(report)["tern-host"], "skipped")
        self.assertEqual(self.lines[ADD_STEPS.index("at-boot")],
                         "at-boot: skipped - warning: Tern on z will not start by itself after a reboot "
                         "(tern: crontab is not available)")
        self.assertEqual(self.lines[-1], "To pair another phone with z: outcomes swarm pair z")
        self.assertEqual(len(self.lines), len(ADD_STEPS) + 1)
        self.assertFalse((self.home / ".outcomes" / "store").exists())
        self.assertIn("remote install --user --at-boot", (self.home / "tern-calls.log").read_text())

    def test_paired_phones_are_let_into_the_host_once_and_nothing_else_is_touched(self) -> None:
        from outcomes_core.remote import paired_phone_keys, share_phones
        local = self.root / "local-authorized_keys"
        local.write_text(
            "ssh-ed25519 AAAAphone tern-paired 2026-12-05\n"
            "# a comment\n"
            "ssh-ed25519 AAAAlaptop me@elsewhere\n"
            "ssh-ed25519 AAAAtablet tern-paired 2026-12-09\n"
        )
        keys = paired_phone_keys(local)
        self.assertEqual(keys, ["ssh-ed25519 AAAAphone tern-paired 2026-12-05", "ssh-ed25519 AAAAtablet tern-paired 2026-12-09"])
        self.assertEqual(paired_phone_keys(self.root / "missing"), [])

        ctx = HostContext("z")
        host_file = self.home / ".ssh" / "authorized_keys"
        host_file.parent.mkdir(parents=True, exist_ok=True)
        host_file.write_text("ssh-ed25519 AAAAexisting tern@laptop\nssh-ed25519 AAAAphone tern-paired 2026-12-05\n")

        status, detail = share_phones(self.transport, ctx, keys)
        self.assertEqual(status, "done")
        self.assertIn("your 2 paired phones can now open z", detail)
        self.assertEqual(
            host_file.read_text().splitlines(),
            ["ssh-ed25519 AAAAexisting tern@laptop", "ssh-ed25519 AAAAphone tern-paired 2026-12-05",
             "ssh-ed25519 AAAAtablet tern-paired 2026-12-09"],
        )
        self.assertEqual(share_phones(self.transport, ctx, keys)[0], "skipped")
        self.assertEqual(len(host_file.read_text().splitlines()), 3)
        status, detail = share_phones(self.transport, ctx, [])
        self.assertEqual(status, "skipped")
        self.assertIn("no phone is paired with this computer yet", detail)

    def test_linux_host_lingers_or_warns(self) -> None:
        from outcomes_core.remote import ensure_at_boot
        ctx = HostContext("z")
        (self.home / ".no-linger").write_text("")
        status, detail = ensure_at_boot(self.transport, ctx)
        self.assertEqual((status, detail), ("skipped", "warning: Tern on z will not start by itself after a reboot "
                                                        "(Could not enable linger: Access denied)"))
        (self.home / ".no-linger").unlink()
        self.assertEqual(ensure_at_boot(self.transport, ctx)[0], "done")
        self.assertEqual(ensure_at_boot(self.transport, ctx)[0], "skipped")

    def test_without_a_terminal_the_attach_command_is_handed_to_the_user(self) -> None:
        install_fake(self.home, "omp", FAKE_OMP)
        install_fake(self.home, "tern", FAKE_TERN)
        report = self.run_continue(can_attach=False)
        self.assertTrue(report["ok"], self.lines)
        agent = next(s for s in report["steps"] if s["step"] == "agent")
        self.assertEqual(agent["status"], "done")
        self.assertTrue(agent["detail"].endswith("to see it here, run in Tern: tern remote attach z"), agent["detail"])
        self.assertEqual(self.attached, [])

    def test_tern_hosts_match_by_name_or_address(self) -> None:
        listing = "me@z.tail.ts.net\tz\nroot@10.0.0.5\tbox\n"
        self.assertEqual(parse_tern_hosts(listing), [{"address": "me@z.tail.ts.net", "name": "z"},
                                                     {"address": "root@10.0.0.5", "name": "box"}])
        for host in ("z", "me@z", "z.tail.ts.net", "me@z.tail.ts.net:22", "10.0.0.5"):
            self.assertEqual(ensure_tern_host(host, runner=FakeRunner(listing), tern_bin="tern")[0], "skipped", host)
        runner = FakeRunner(listing)
        self.assertEqual(ensure_tern_host("other", runner=runner, tern_bin="tern")[0], "done")
        self.assertIn(["tern", "remote", "setup", "other"], runner.calls)

    def test_pair_runs_tern_remote_pair_on_the_host(self) -> None:
        install_fake(self.home, "tern", FAKE_TERN)
        saved = [os.dup(1), os.dup(2)]
        with open(os.devnull, "w") as null:
            os.dup2(null.fileno(), 1)
            os.dup2(null.fileno(), 2)
            try:
                paired = pair_phone(self.transport)
                bare = pair_phone(LocalHomeTransport(self.root / "bare-home", path=self.host_path))
            finally:
                os.dup2(saved[0], 1)
                os.dup2(saved[1], 2)
                for fd in saved:
                    os.close(fd)
        self.assertEqual(paired, 0)
        self.assertIn("remote pair", (self.home / "tern-calls.log").read_text())
        self.assertNotEqual(bare, 0)

    def test_work_changed_on_the_host_is_never_overwritten(self) -> None:
        install_fake(self.home, "omp", FAKE_OMP)
        install_fake(self.home, "tern", FAKE_TERN)
        self.assertTrue(self.run_continue()["ok"], self.lines)
        (self.host_wt() / "tracked.txt").write_text("edited on z\n", encoding="utf-8")
        (self.wt / "tracked.txt").write_text("edited here\n", encoding="utf-8")

        report = self.run_continue()
        self.assertFalse(report["ok"])
        self.assertEqual(report["failedStep"]["step"], "work")
        self.assertIn("Nothing was changed there", report["failedStep"]["detail"])
        self.assertEqual((self.host_wt() / "tracked.txt").read_text(), "edited on z\n")

    def test_step_without_repositories_uses_the_host_home(self) -> None:
        install_fake(self.home, "omp", FAKE_OMP)
        install_fake(self.home, "tern", FAKE_TERN)
        self.step = self.store.create_outcome("Think it through")["outcome"]["id"]
        report = self.run_continue()
        self.assertTrue(report["ok"], self.lines)
        self.assertEqual(self.statuses(report)["work"], "skipped")
        self.assertFalse((self.home / ".outcomes" / "worktrees").exists())

    def save_workspace_session(self, folder: Path, worked_in: Dict[str, int]) -> Path:
        """A conversation running in `folder` whose agent's tool calls name each checkout that often."""
        sid = str(uuid.uuid4())
        path = self.sessions_dir / "--ws--" / f"2026-12-20T00-00-00-000Z_{sid}.jsonl"
        path.parent.mkdir(parents=True)
        lines = [{"type": "title", "title": "A chat"}, {"type": "session", "id": sid, "cwd": str(folder)}]
        for name, times in worked_in.items():
            call = {"type": "toolCall", "name": "bash", "arguments": {"command": f"cd {folder}/{name} && git status"}}
            lines += [{"type": "message", "message": {"role": "assistant", "content": [call]}}] * times
        listing = "\n".join(str(p) + "/" for p in sorted(folder.iterdir()))
        lines.append({"type": "message", "message": {"role": "toolResult", "content": [{"type": "text", "text": listing}]}})
        path.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
        self.sessions.record(self.step, session_id=sid, cwd=str(folder), host_id="laptop")
        return path

    def make_checkout(self, path: Path) -> Path:
        path.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True, env=GIT_ENV)
        (path / "file.txt").write_text("v1\n", encoding="utf-8")
        git(path, "add", "-A")
        git(path, "commit", "-q", "-m", "first")
        return path

    def test_step_without_repositories_brings_the_folder_its_conversation_works_in(self) -> None:
        install_fake(self.home, "omp", FAKE_OMP)
        install_fake(self.home, "tern", FAKE_TERN)
        local_home = self.root / "local"
        folder = local_home / "src" / "ws"
        worked = self.make_checkout(folder / "worked")
        (worked / "new.txt").write_text("not committed\n", encoding="utf-8")
        self.make_checkout(folder / "mentioned")
        self.make_checkout(folder / "untouched")
        self.step = self.store.create_outcome("Think it through")["outcome"]["id"]
        session = self.save_workspace_session(folder, {"worked": 6, "mentioned": 1})

        report = self.run_continue(local_home=local_home)
        self.assertTrue(report["ok"], self.lines)
        self.assertEqual(self.statuses(report)["work"], "done")
        there = self.home / "src" / "ws"
        self.assertEqual((there / "worked" / "new.txt").read_text(), "not committed\n")
        self.assertEqual(sorted(p.name for p in there.iterdir()), ["worked"])
        # The conversation is filed under the same folder on the host, and says so.
        copied = self.home / ".omp" / "agent" / "sessions" / "-src-ws" / session.name
        header = json.loads(copied.read_text().splitlines()[1])
        self.assertEqual(header["cwd"], str(there))

        again = self.run_continue(local_home=local_home)
        self.assertTrue(again["ok"], self.lines)
        self.assertEqual(self.statuses(again)["work"], "skipped")

    def test_folder_checkout_with_its_own_work_on_the_host_is_left_alone(self) -> None:
        install_fake(self.home, "omp", FAKE_OMP)
        install_fake(self.home, "tern", FAKE_TERN)
        local_home = self.root / "local"
        folder = local_home / "src" / "ws"
        self.make_checkout(folder / "worked")
        theirs = self.make_checkout(self.home / "src" / "ws" / "worked")
        (theirs / "file.txt").write_text("theirs\n", encoding="utf-8")
        self.step = self.store.create_outcome("Think it through")["outcome"]["id"]
        self.save_workspace_session(folder, {"worked": 6})

        report = self.run_continue(local_home=local_home)
        self.assertTrue(report["ok"], self.lines)
        work = next(s for s in report["steps"] if s["step"] == "work")
        self.assertIn("warning: left worked on z as it is", work["detail"])
        self.assertEqual((theirs / "file.txt").read_text(), "theirs\n")

    def test_dry_run_changes_nothing_anywhere(self) -> None:
        self.make_dirty()
        self.save_session()
        before = tree_state(self.wt)
        store_head = git(self.store.root, "rev-parse", "HEAD")
        store_files = sorted(str(p.relative_to(self.store.root)) for p in self.store.root.rglob("*"))

        report = self.run_continue(dry_run=True)
        self.assertTrue(report["ok"])
        self.assertEqual(tuple(s["step"] for s in report["steps"]), CONTINUE_STEPS)
        self.assertTrue(all(s["status"] == "skipped" and s["detail"].startswith("dry run: ") for s in report["steps"]))
        self.assertEqual(self.transport.calls, [])
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(list(self.home.iterdir()), [])
        self.assertEqual(tree_state(self.wt), before)
        self.assertEqual(git(self.store.root, "rev-parse", "HEAD"), store_head)
        self.assertEqual(sorted(str(p.relative_to(self.store.root)) for p in self.store.root.rglob("*")), store_files)


def tailnet_device(name: str, *, os: str = "linux", online: bool = True, user: int = 1,
                   tags: List[str] | None = None, dns: str | None = None) -> Dict[str, object]:
    return {
        "HostName": name,
        "DNSName": f"{name}.tail1.ts.net." if dns is None else dns,
        "OS": os,
        "Online": online,
        "UserID": user,
        "Tags": tags,
        "TailscaleIPs": ["100.64.0.9"],
    }


TERN_HOSTS = "me@studio.tail1.ts.net\tstudio\nci@runner.tail1.ts.net:2222\trunner\nroot@10.0.0.5\tbox\n"
TAILNET = {
    "Self": tailnet_device("laptop"),
    "Peer": {
        "k1": tailnet_device("mini", os="macOS"),
        "k2": tailnet_device("studio"),
        "k3": tailnet_device("runner", online=False, user=2, tags=["tag:ci"]),
        "k4": tailnet_device("attic", online=False),
        "k5": tailnet_device("My Phone", os="iOS", dns="my-phone.tail1.ts.net."),
        "k6": tailnet_device("tablet", os="android"),
        "k7": tailnet_device("server", tags=["tag:server"]),
        "k8": tailnet_device("colleague", user=2),
        "k9": tailnet_device("laptop"),
        "k10": tailnet_device("nas", dns=""),
    },
}


def machines_runner(tailscale: RunResult, tern: RunResult = RunResult(0, TERN_HOSTS)):
    def run(argv: Sequence[str], timeout: float) -> RunResult:
        if list(argv[1:]) == ["status", "--json"]:
            return tailscale
        if list(argv[1:]) == ["remote", "hosts"]:
            return tern
        raise AssertionError(f"unexpected call {list(argv)}")

    return run


class MachinesTests(unittest.TestCase):
    def machines(self, tailscale: RunResult, **kwargs):
        return list_machines(runner=machines_runner(tailscale, **kwargs), tern_bin="tern", tailscale_bin="tailscale")

    def test_ready_machines_first_then_the_users_other_computers(self) -> None:
        found = self.machines(RunResult(0, json.dumps(TAILNET)))
        self.assertEqual(found, [
            # Tern knows these: ready, also when tagged or not on the tailnet at all.
            {"name": "studio", "target": "studio", "state": "ready", "online": True, "os": "linux"},
            {"name": "runner", "target": "runner", "state": "ready", "online": False, "os": "linux"},
            {"name": "box", "target": "box", "state": "ready", "online": None, "os": None},
            # The user's other computers; no phone, tablet, tagged machine, somebody
            # else's machine, or this machine.
            {"name": "attic", "target": "attic", "state": "new", "online": False, "os": "linux"},
            {"name": "mini", "target": "mini", "state": "new", "online": True, "os": "macOS"},
            {"name": "nas", "target": "nas", "state": "new", "online": True, "os": "linux"},
        ])

    def test_without_tailscale_the_list_is_what_tern_knows(self) -> None:
        only_tern = [
            {"name": name, "target": name, "state": "ready", "online": None, "os": None}
            for name in ("studio", "runner", "box")
        ]
        for tailscale in (RunResult(127, "", "tailscale: not found"), RunResult(1, "", "Tailscale is stopped."),
                          RunResult(0, "not json"), RunResult(0, "[]")):
            self.assertEqual(self.machines(tailscale), only_tern, tailscale)

    def test_without_tern_the_users_computers_are_still_listed_as_new(self) -> None:
        found = self.machines(RunResult(0, json.dumps(TAILNET)), tern=RunResult(1, "", "no daemon"))
        self.assertEqual([(m["name"], m["state"]) for m in found],
                         [("attic", "new"), ("mini", "new"), ("nas", "new"), ("studio", "new")])


class ContinueTabTests(unittest.TestCase):
    def test_the_tab_runs_continue_by_absolute_paths_in_the_window_that_asked(self) -> None:
        cli = REPO_ROOT / "cli" / "outcomes.py"
        with tempfile.TemporaryDirectory() as tmp:
            store = OutcomeStore(Path(tmp).resolve() / "store")
            step = store.create_outcome("Ship the thing")["outcome"]["id"]
            before = git(store.root, "rev-parse", "HEAD")

            def tab_cmd(*window: str) -> List[str]:
                res = subprocess.run(
                    [sys.executable, str(cli), "--store", str(store.root), "--json",
                     "swarm", "continue", step, "--on", "studio", "--tern", *window, "--dry-run"],
                    capture_output=True, text=True, check=True,
                )
                return json.loads(res.stdout)["cmd"]

            cmd = tab_cmd("--window", "w7")
            run = [sys.executable, str(cli), "--store", str(store.root), "swarm", "continue", step, "--on", "studio"]
            self.assertEqual(cmd[1:], ["new", "tab", "--window", "w7", "--", *run])
            self.assertTrue(os.path.isabs(cmd[6]) and os.path.isabs(cmd[7]), cmd)
            # "" is a real key (Tern's first window); no key leaves the choice to Tern.
            self.assertEqual(tab_cmd("--window", "")[1:6], ["new", "tab", "--window", "", "--"])
            self.assertEqual(tab_cmd()[1:4], ["new", "tab", "--"])
            self.assertEqual(git(store.root, "rev-parse", "HEAD"), before)


if __name__ == "__main__":
    unittest.main()
