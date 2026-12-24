"""A step keeps references; what each one says now is asked of the system that owns it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from outcomes_core import public, refs  # noqa: E402
from outcomes_core.hydration import SessionRegistry  # noqa: E402
from outcomes_core.project import adopt_machine_store, preview, share, start  # noqa: E402
from outcomes_core.store import OutcomeStore, ValidationError  # noqa: E402
from outcomes_core.treemerge import merge_store  # noqa: E402

CLI = ROOT / "cli" / "outcomes.py"
REPO = [{"name": "app", "origin": "git@github.com:Acme/App.git", "role": "primary"}]


def git(where: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(where), *args], check=True, capture_output=True, text=True).stdout.strip()


def identify(repo: Path) -> None:
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@t")


def as_written_before(store: OutcomeStore, step: str, *keys: str) -> None:
    """The step as the previous release wrote it: concept keys in `conceptRefs`."""
    path = store.root / "nodes" / f"{step}.json"
    node = json.loads(path.read_text(encoding="utf-8"))
    node.pop("refs", None)
    node["conceptRefs"] = list(keys)
    path.write_text(json.dumps(node, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    git(store.root, "add", "-A")
    git(store.root, "commit", "-q", "--allow-empty", "-m", "written by the previous release")


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = OutcomeStore(self.root / "store")

    def step(self, title: str, **fields: object) -> str:
        return self.store.create_outcome(title, **fields)["outcome"]["id"]


class Recording(Case):
    def test_every_spelling_of_an_issue_is_one_reference(self) -> None:
        step = self.step("Sleep", repos=REPO)
        for spelling in ("Acme/App#12", "https://github.com/acme/app/issues/12#issuecomment-4", "#12"):
            self.assertEqual(refs.add(self.store, step, [spelling]), ["issue:acme/app#12"], spelling)

    def test_a_malformed_reference_is_refused_and_nothing_is_recorded(self) -> None:
        step = self.step("Sleep")
        for bad in ("acme/app", "acme/app#0", "#12", "https://github.com/acme/app/pull/3", "outcomes", "chat:a b",
                    "concept:"):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                refs.add(self.store, step, ["concept:good", bad])
        self.assertEqual(self.store.get_node(step)["refs"], [])

    def test_issues_and_steps_are_many_to_many(self) -> None:
        one, two = self.step("Sleep"), self.step("Wake")
        refs.add(self.store, one, ["acme/app#1", "acme/app#2"])
        refs.add(self.store, two, ["acme/app#1"])
        self.assertEqual(self.store.get_node(one)["refs"], ["issue:acme/app#1", "issue:acme/app#2"])
        self.assertEqual({n["id"] for n in refs.steps_for(self.store, "Acme/App#1")}, {one, two})
        refs.remove(self.store, one, ["acme/app#1"])
        self.assertEqual([n["id"] for n in refs.steps_for(self.store, "acme/app#1")], [two])

    def test_removing_what_is_not_there_says_so(self) -> None:
        step = self.step("Sleep")
        refs.add(self.store, step, ["chat:abc"])
        with self.assertRaises(ValidationError):
            refs.remove(self.store, step, ["chat:abc", "chat:abd"])
        self.assertEqual(self.store.get_node(step)["refs"], ["chat:abc"])


class OldTrees(Case):
    def test_opening_an_old_tree_keeps_its_concepts_and_the_brief_finds_them(self) -> None:
        step = self.step("Sleep")
        as_written_before(self.store, step, "sleep", "laptop")
        reopened = OutcomeStore(self.store.root)
        node = reopened.get_node(step)
        self.assertEqual(node["refs"], ["concept:laptop", "concept:sleep"])
        self.assertNotIn("conceptRefs", node)
        self.assertEqual(git(self.store.root, "status", "--porcelain"), "")
        tool = self.root / "wm-here"
        tool.write_text('#!/bin/sh\necho "## asked: $*"\n', encoding="utf-8")
        tool.chmod(0o755)
        done = subprocess.run([sys.executable, str(CLI), "--store", str(self.store.root), "pack", step],
                              capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "HOME": str(self.root),
                                                                   "OUTCOMES_WM_HERE": str(tool)})
        self.assertIn("asked: brief laptop sleep", done.stdout, done.stderr)

    def test_a_removed_reference_does_not_come_back_from_a_copy_not_yet_upgraded(self) -> None:
        step = self.step("Sleep")
        as_written_before(self.store, step, "a", "b")
        identify(self.store.root)
        other = self.root / "other"
        subprocess.run(["git", "clone", "-q", str(self.store.root), str(other)], check=True)
        identify(other)
        here = OutcomeStore(self.store.root)
        refs.remove(here, step, ["concept:b"])
        # The other machine still runs the previous release and adds a concept.
        path = other / "nodes" / f"{step}.json"
        node = json.loads(path.read_text(encoding="utf-8"))
        node["conceptRefs"] = ["a", "b", "c"]
        path.write_text(json.dumps(node), encoding="utf-8")
        git(other, "commit", "-qam", "added c")
        git(here.root, "fetch", "-q", str(other), "HEAD")
        merge_store(here, "FETCH_HEAD", "the other machine")
        merged = here.get_node(step)
        self.assertEqual(merged["refs"], ["concept:a", "concept:c"])
        self.assertNotIn("conceptRefs", merged)

    def test_a_copy_written_by_a_release_without_references_removes_none(self) -> None:
        step = self.step("Sleep")
        refs.add(self.store, step, ["concept:sleep", "chat:abc", "acme/app#1"])
        identify(self.store.root)
        other = self.root / "other"
        subprocess.run(["git", "clone", "-q", str(self.store.root), str(other)], check=True)
        identify(other)
        path = other / "nodes" / f"{step}.json"
        node = json.loads(path.read_text(encoding="utf-8"))
        del node["refs"]  # what it publishes of a step: the fields it knows
        node["title"] = "Sleep well"
        path.write_text(json.dumps(node), encoding="utf-8")
        git(other, "commit", "-qam", "renamed")
        refs.remove(self.store, step, ["chat:abc"])
        git(self.store.root, "fetch", "-q", str(other), "HEAD")
        merge_store(self.store, "FETCH_HEAD", "the other machine", public.public_file)
        self.assertEqual(self.store.get_node(step)["refs"], ["concept:sleep", "issue:acme/app#1"])

    def test_an_old_machine_tree_can_still_be_taken_into_a_repository(self) -> None:
        step = self.step("Sleep")
        as_written_before(self.store, step, "sleep")
        repo = self.root / "app"
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        identify(repo)
        git(repo, "commit", "-q", "--allow-empty", "-m", "code")
        _, tree = adopt_machine_store(repo, self.store.root, home=self.root / "home")
        self.assertEqual(OutcomeStore(tree).get_node(step)["refs"], ["concept:sleep"])


class ContextPack(Case):
    def test_the_pack_lists_references_by_kind_and_says_how_to_read_them(self) -> None:
        step = self.step("Sleep")
        refs.add(self.store, step, ["acme/app#7", "chat:abc", "concept:sleep"])
        pack = self.store.read_pack(step)
        for line in ("concepts: sleep", "chats: abc", "issues: acme/app#7", f"`outcomes refs {step}`"):
            self.assertIn(line, pack)


class Publishing(Case):
    def test_readers_get_the_references_and_the_preview_prints_a_new_one(self) -> None:
        remote, repo, home = self.root / "remote.git", self.root / "app", self.root / "home"
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        identify(repo)
        git(repo, "commit", "-q", "--allow-empty", "-m", "code")
        git(repo, "remote", "add", "origin", str(remote))
        _, tree = start(repo, home=home)
        store = OutcomeStore(tree)
        step = store.create_outcome("Sleep")["outcome"]["id"]
        refs.add(store, step, ["concept:sleep"])
        share(tree, publish=True)
        refs.add(store, step, ["acme/app#7"])
        shown = preview(tree)
        self.assertIn("issue:acme/app#7", shown)
        self.assertNotIn("concept:sleep", shown)  # readers already have it
        share(tree)
        published = json.loads(git(remote, "show", f"refs/outcomes/tree:nodes/{step}.json"))
        self.assertEqual(published["refs"], ["concept:sleep", "issue:acme/app#7"])

    def test_concepts_an_older_release_published_are_not_dropped(self) -> None:
        old = json.dumps({"id": "s", "title": "Step", "conceptRefs": ["sleep"]}).encode()
        self.assertEqual(json.loads(public.public_file("nodes/s.json", old))["refs"], ["concept:sleep"])


FAKE_GH = """#!/bin/sh
if [ -n "$GH_SIGNED_OUT" ]; then
  echo "To get started with GitHub CLI, please run:  gh auth login" >&2; exit 4
fi
case "$*" in
  "api repos/acme/app/issues/1") echo '{"title":"Crashes on wake","state":"closed","html_url":"https://github.com/acme/app/issues/1"}';;
  "issue list --repo acme/app "*) echo '[{"number":2,"title":"Pointed at","url":"u2"},{"number":3,"title":"Nobody","url":"u3"}]';;
  *) echo "gh: Not Found (HTTP 404)" >&2; exit 1;;
esac
"""


def serve(test: unittest.TestCase) -> tuple:
    """A Tether that answers `GET /chats` with `listing`, set by the test."""
    class Handler(BaseHTTPRequestHandler):
        listing: dict = {}

        def do_GET(self) -> None:
            body = json.dumps(self.listing).encode()
            self.send_response(200 if self.path == "/chats" else 404)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: object) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    test.addCleanup(server.server_close)
    test.addCleanup(server.shutdown)
    return Handler, server.server_address[1]


def chat(cid: str, peer: str, **more: object) -> dict:
    return {"id": cid, "peer": peer, "title": f"Chat {cid}", "state": "working", "kind": "blank", "archived": None, **more}


class Reading(Case):
    """Through the CLI, with a local Tether and a `gh` of our own."""

    def setUp(self) -> None:
        super().setUp()
        self.tether, self.port = serve(self)
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text(FAKE_GH, encoding="utf-8")
        (bin_dir / "gh").chmod(0o755)
        self.sessions = self.root / "sessions.json"
        self.env = {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "OUTCOMES_WM_HERE": "",
                    "OUTCOMES_SESSIONS": str(self.sessions), "WMMM_TETHER": f"http://127.0.0.1:{self.port}",
                    "no_proxy": "127.0.0.1", "GH_SIGNED_OUT": ""}

    def cli(self, *args: str, **env: str) -> dict:
        done = subprocess.run([sys.executable, str(CLI), "--store", str(self.store.root), "--json", *args],
                              capture_output=True, text=True, env={**self.env, **env}, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def read(self, step: str, **env: str) -> dict:
        return {entry["ref"]: entry for entry in self.cli("refs", step, **env)["refs"]}

    def test_a_chat_is_read_from_the_member_that_holds_it(self) -> None:
        other, port = serve(self)
        self.tether.listing = {
            "chats": [chat("a", "there", state="ended")],  # a stale account of a peer's chat
            "swarm": [{"name": "here", "address": "127.0.0.1", "port": self.port},
                      {"name": "there", "address": "127.0.0.1", "port": port}],
        }
        other.listing = {"chats": [chat("a", "there", state="question")]}
        step = self.step("Sleep")
        self.cli("ref", step, "chat:a")
        entry = self.read(step)["chat:a"]
        self.assertEqual((entry["state"], entry["where"], entry["title"]), ("question", "there", "Chat a"))
        self.assertEqual([s["id"] for s in self.cli("refs", "--for", "chat:a")["steps"]], [step])

    def test_a_tether_that_does_not_answer_gives_no_state(self) -> None:
        step = self.step("Sleep")
        self.cli("ref", step, "chat:a")
        entry = self.read(step, WMMM_TETHER="http://127.0.0.1:1")["chat:a"]
        self.assertNotIn("state", entry)
        self.assertIn("did not answer", entry["error"])

    def test_a_member_that_is_away_is_not_reported_from_another_members_copy(self) -> None:
        self.tether.listing = {
            "chats": [chat("a", "there", state="ended")],
            "swarm": [{"name": "here", "address": "127.0.0.1", "port": self.port},
                      {"name": "there", "address": "127.0.0.1", "port": 1}],
        }
        step = self.step("Sleep")
        self.cli("ref", step, "chat:a")
        entry = self.read(step)["chat:a"]
        self.assertNotIn("state", entry)
        self.assertEqual(entry["where"], "there")

    def test_github_signed_out_fails_only_the_issues(self) -> None:
        self.tether.listing = {"chats": [chat("a", "here")]}
        step = self.step("Sleep")
        self.cli("ref", step, "chat:a", "acme/app#1")
        found = self.read(step, GH_SIGNED_OUT="1")
        self.assertIn("gh auth login", found["issue:acme/app#1"]["error"])
        self.assertNotIn("state", found["issue:acme/app#1"])
        self.assertEqual((found["chat:a"]["state"], found["chat:a"]["error"]), ("working", None))

    def test_a_closed_issue_reads_closed(self) -> None:
        step = self.step("Sleep")
        self.cli("ref", step, "acme/app#1", "acme/app#404")
        found = self.read(step)
        self.assertEqual(found["issue:acme/app#1"]["state"], "closed")
        self.assertNotIn("state", found["issue:acme/app#404"])

    def test_each_owner_can_be_asked_alone(self) -> None:
        self.tether.listing = {"chats": [chat("a", "here")]}
        step = self.step("Sleep", repos=REPO)
        refs.add(self.store, step, ["chat:b", "#1"])
        self.assertEqual([e["ref"] for e in self.cli("refs", step, "--only", "chat")["refs"]], ["chat:b"])
        chats = self.cli("unaligned", "--only", "chat")
        self.assertEqual(([c["ref"] for c in chats["chats"]], chats["issues"], chats["coverage"]["issues"]),
                         (["chat:a"], [], []))
        issues = self.cli("unaligned", "--only", "issue")
        self.assertEqual((issues["chats"], issues["coverage"]["chats"]), ([], []))
        self.assertEqual([i["ref"] for i in issues["issues"]], ["issue:acme/app#2", "issue:acme/app#3"])

    def test_a_computer_without_tether_says_so_instead_of_listing_no_chats(self) -> None:
        step = self.step("Sleep")
        refs.add(self.store, step, ["chat:a"])
        unset = {"WMMM_TETHER": "", "HOME": str(self.root)}
        self.assertIn("not set up", self.read(step, **unset)["chat:a"]["error"])
        found = self.cli("unaligned", **unset)
        self.assertEqual((found["chats"], found["coverage"]["chats"]), ([], []))

    def test_concepts_are_known_or_not(self) -> None:
        tool = self.root / "wm-here"
        tool.write_text("#!/bin/sh\nprintf '## Sleep (wm³ concept `sleep`)\\n\\n## nope\\n\\nnope: not on this map.\\n'\n",
                        encoding="utf-8")
        tool.chmod(0o755)
        step = self.step("Sleep")
        self.cli("ref", step, "concept:sleep", "concept:nope")
        found = self.read(step, OUTCOMES_WM_HERE=str(tool))
        self.assertEqual((found["concept:sleep"]["state"], found["concept:sleep"]["title"]), ("known", "Sleep"))
        self.assertEqual(found["concept:nope"]["state"], "unknown")

    def test_unaligned_lists_what_no_step_points_at_and_says_who_did_not_answer(self) -> None:
        self.tether.listing = {
            "chats": [chat("named", "here"), chat("bound", "here"), chat("loose", "here"),
                      chat("put-away", "here", archived=True), chat("lib", "here", kind="librarian")],
            "swarm": [{"name": "here", "address": "127.0.0.1", "port": self.port},
                      {"name": "asleep", "address": "127.0.0.1", "port": 1}],
        }
        step = self.step("Sleep", repos=REPO)
        refs.add(self.store, step, ["chat:named", "#2"])
        SessionRegistry(self.sessions).record(step, tether_chat_id="bound")
        found = self.cli("unaligned")
        self.assertEqual([c["ref"] for c in found["chats"]], ["chat:loose"])
        self.assertEqual([i["ref"] for i in found["issues"]], ["issue:acme/app#3"])
        self.assertEqual(found["coverage"]["chats"],
                         [{"member": "here", "answered": True}, {"member": "asleep", "answered": False}])
        self.assertEqual(found["coverage"]["issues"], [{"repo": "acme/app", "answered": True, "reason": None}])

    def test_unaligned_does_not_pass_off_an_unread_repository_as_clean(self) -> None:
        self.step("Sleep", repos=REPO)
        found = self.cli("unaligned", GH_SIGNED_OUT="1", WMMM_TETHER="http://127.0.0.1:1")
        self.assertEqual(found["issues"], [])
        self.assertFalse(found["coverage"]["issues"][0]["answered"])
        self.assertEqual([c["answered"] for c in found["coverage"]["chats"]], [False])


if __name__ == "__main__":
    unittest.main()
