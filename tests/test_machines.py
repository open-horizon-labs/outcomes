"""Which of the owner's computers can take a step, and starting an agent on one.

The computers are small HTTP servers that answer the way a Tether does; one of them
accepts connections and never answers.
"""

import contextlib
import importlib.util
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

from tests.test_state import APP, CLI, Computer

from outcomes_core import machines
from outcomes_core.store import OutcomeStore, _scrub_secret_url


def signed_in(**states: str) -> Dict[str, Any]:
    return {"accounts": [{"provider": name.replace("_", "-"), "state": state} for name, state in states.items()]}


def allowance(*remaining: float, label: str = "7 days", **account: Any) -> Dict[str, Any]:
    windows = [{"label": label, "remaining": value} for value in remaining]
    return {"accounts": [{"windows": windows, **account}], "fetchedAt": 1}


class Member:
    """A Tether: `answers` maps a path to what GET says there, anything else is a 404."""

    def __init__(self, case: unittest.TestCase, name: str, **given: Any) -> None:
        self.name = name
        self.requests: List[Tuple[str, str]] = []
        self.posted: List[Tuple[Dict[str, str], Any]] = []
        self.responses: Dict[str, Tuple[int, Any]] = {}
        self.starts: Tuple[int, Any] = (200, {"id": "0a1b2c3d4e5f", "peer": name})
        self.answers: Dict[str, Any] = {
            "/accounts": {"peer": name, **signed_in(anthropic="local", openai_codex="broker", minimax_code="missing")},
            "/restart": {"pending": False, "chats": 0, "blockers": []},
            "/usage?provider=anthropic": allowance(0.6),
            "/usage?provider=openai-codex": allowance(0.8),
            **given.get("answers", {}),
        }
        # How a start goes: seconds before the answer (None: never), and whether the chat is made.
        self.answers_after: Optional[float] = 0
        self.makes_chat = False
        released = threading.Event()
        member = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: Any) -> None:
                pass

            def reply(self, status: int, body: Any) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                member.requests.append(("GET", self.path))
                answer = member.answers.get(self.path)
                self.reply(200 if answer is not None else 404, answer if answer is not None else {"error": "no"})

            def do_POST(self) -> None:
                member.requests.append(("POST", self.path))
                body = self.rfile.read(int(self.headers["Content-Length"]))
                sent = json.loads(body)
                member.posted.append((dict(self.headers), sent))
                if self.path in member.responses:
                    self.reply(*member.responses[self.path])
                    return
                if member.makes_chat:  # titled the way Tether titles it
                    member.answers["/chats"] = {"chats": [{"id": "0a1b2c3d4e5f", "peer": member.name,
                                                           "title": " ".join(sent["text"].split())[:60]}]}
                if member.answers_after is None:
                    released.wait()
                    return
                time.sleep(member.answers_after)
                self.reply(*member.starts)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        case.addCleanup(server.server_close)
        case.addCleanup(server.shutdown)
        case.addCleanup(released.set)
        self.port = server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"


class Silent:
    """Accepts every connection and never says a word."""

    def __init__(self, case: unittest.TestCase, name: str) -> None:
        self.name = name
        listener = socket.create_server(("127.0.0.1", 0), backlog=64)
        held: List[socket.socket] = []

        def accept() -> None:
            while True:
                try:
                    held.append(listener.accept()[0])
                except OSError:
                    return

        threading.Thread(target=accept, daemon=True).start()
        case.addCleanup(lambda: [s.close() for s in (listener, *held)])
        self.port = listener.getsockname()[1]


def swarm(first: Member, *others: Any) -> None:
    """Make `first` list itself and `others` as the swarm."""
    first.answers["/chats"] = {"chats": [], "swarm": [
        {"name": m.name, "address": "127.0.0.1", "port": m.port} for m in (first, *others)]}


DEFAULT_MODEL = "openai-codex/gpt-6.3-astra"


def directory(case: unittest.TestCase, root: Path, peer: str) -> Member:
    hub = Member(case, peer)
    hub.answers["/workers"] = {"peer": peer, "workers": {"worker": DEFAULT_MODEL}}
    hub.responses["/inspect"] = (200, {"worker": "worker", "model": DEFAULT_MODEL, "ttl": 30})
    hub.responses["/take"] = (200, {"worker": "worker", "model": DEFAULT_MODEL, "chat": "012345abcdef"})
    (root / "worker-directory.json").write_text(json.dumps({"peer": peer, "port": hub.port}))
    return hub


class Workers(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.local = Member(self, "laptop")
        self.peer = Member(self, "peer")
        swarm(self.local, self.peer)
        self.hub = directory(self, Path(tmp.name), "peer")
        env = mock.patch.dict(os.environ, WMMM_TETHER=self.local.url, TETHER_ROOT=tmp.name)
        env.start()
        self.addCleanup(env.stop)

    def test_names_no_probe_and_ready_worker_is_not_a_local_login(self) -> None:
        self.hub.answers["/workers"]["workers"]["peer"] = DEFAULT_MODEL
        self.assertEqual(machines.other_names(), ["peer", "worker"])
        self.assertEqual(self.hub.requests, [("GET", "/workers")])
        records = {m["name"]: m for m in machines.machines()}
        self.assertNotIn("workerVia", records["peer"])
        worker = records["worker"]
        self.assertTrue(worker["canTake"])
        self.assertEqual((worker["signedIn"], worker["remaining"], worker["model"]), (None, {}, DEFAULT_MODEL))
        self.assertEqual([sent for _, sent in self.hub.posted], [{"worker": "worker", "model": DEFAULT_MODEL}])

    def test_no_directory_without_live_peer_or_matching_identity(self) -> None:
        swarm(self.local)
        self.local.answers["/control"] = {"host": "laptop", "sync": [{"peer": "peer"}]}
        self.assertEqual(machines.other_names(), ["peer"])
        self.assertFalse(machines.machine("worker")["canTake"])
        self.assertFalse(self.hub.requests)
        swarm(self.local, self.peer)
        self.hub.answers["/workers"]["peer"] = "other"
        self.assertEqual(machines.other_names(), ["peer"])
        self.assertTrue(machines.machine("peer")["canTake"])

    def test_expiry_counts_the_full_round_trip(self) -> None:
        self.hub.responses["/inspect"] = (200, {"worker": "worker", "model": DEFAULT_MODEL, "ttl": 1})
        clock = mock.Mock()
        clock.monotonic.return_value = 20
        original = machines.TetherClient.worker_request

        def delayed(client, path, data=None):
            answer = original(client, path, data)
            if path == "/inspect":
                clock.monotonic.return_value += 1
            return answer

        with mock.patch.object(machines, "time", clock), mock.patch.object(machines.TetherClient, "worker_request", delayed):
            self.assertFalse(machines.machine("worker")["canTake"])

    def test_no_stale_or_mismatched_proof_and_explicit_model_can_recover(self) -> None:
        _, proof = self.hub.responses["/inspect"]
        for bad in ({"worker": "other"}, {"model": "other/id"}, {"ttl": 0}, {"ttl": True}, {"ttl": 31}):
            self.hub.responses["/inspect"] = (200, {**proof, **bad})
            self.assertFalse(machines.machine("worker")["canTake"], bad)
        self.hub.responses["/inspect"] = (403, {})
        failed = machines.machine("worker")
        self.assertFalse(failed["canTake"])
        self.hub.responses["/inspect"] = (200, {**proof, "model": "other/id"})
        self.assertTrue(machines.for_model(failed, "other/id")["canTake"])
        self.assertFalse(self.local.posted)


class Listing(unittest.TestCase):
    def ask(self, first: Member) -> Dict[str, Dict[str, Any]]:
        with mock.patch.dict(os.environ, {"WMMM_TETHER": first.url}):
            return {m["name"]: m for m in machines.machines()}

    def test_computers_that_never_answer_do_not_hold_up_or_spoil_the_others(self) -> None:
        laptop, server = Member(self, "laptop"), Member(self, "server")
        swarm(laptop, server, Silent(self, "asleep"), Silent(self, "wedged"))
        server.answers["/restart"] = {"pending": False, "chats": 3, "blockers": []}
        started = time.monotonic()
        listed = self.ask(laptop)
        # Asking one computer, or one fact, after another would take many times this.
        self.assertLess(time.monotonic() - started, 3.5)
        for name in ("asleep", "wedged"):
            self.assertEqual((listed[name]["reachable"], listed[name]["canTake"], listed[name]["reason"]),
                             (False, False, "It did not answer."))
            self.assertEqual((listed[name]["signedIn"], listed[name]["working"], listed[name]["restartPending"]),
                             (None, None, None))
        self.assertEqual(listed["server"], {
            "name": "server", "here": False, "address": "127.0.0.1", "port": server.port, "reachable": True,
            "signedIn": ["anthropic", "openai-codex"], "remaining": {"anthropic": 0.6, "openai-codex": 0.8},
            "working": 3, "restartPending": False, "canTake": True, "reason": ""})
        self.assertTrue(listed["laptop"]["here"])
        self.assertEqual(list(listed)[0], "laptop")

    def test_gateway_does_not_borrow_a_local_allowance_or_claim_missing_login(self) -> None:
        laptop = Member(self, "laptop")
        worker = Member(self, "worker", answers={
            "/accounts": {**signed_in(anthropic="missing", openai_codex="local"),
                          "gatewayProviders": ["anthropic", "openai-codex", "stencil"]}})
        swarm(laptop, worker)
        result = self.ask(laptop)["worker"]
        self.assertTrue(result["reachable"])
        self.assertFalse(result["canTake"])
        self.assertEqual(result["remaining"], {})
        self.assertIn("gateway", result["reason"])
        worker.answers["/accounts"]["gatewayProviders"] = ["anthropic", "stencil"]
        self.assertEqual(self.ask(laptop)["worker"]["signedIn"], ["openai-codex"])

    def test_only_what_a_computer_said_counts_against_it(self) -> None:
        nobody = Member(self, "nobody", answers={"/accounts": signed_in(anthropic="missing", openai_codex="missing")})
        # Its allowances were not told: no window, and an error.
        quiet = Member(self, "quiet", answers={"/usage?provider=anthropic": {"accounts": []}})
        del quiet.answers["/usage?provider=openai-codex"]
        # Nor was its sign-in: that is neither "signed in" nor "not signed in".
        mute = Member(self, "mute")
        del mute.answers["/accounts"]
        spent = Member(self, "spent", answers={"/usage?provider=anthropic": allowance(0.9, 0.0),
                                               "/usage?provider=openai-codex": allowance(0.0)})
        # One model's limit, paid credit, or one provider with room: each leaves something to work with.
        model = Member(self, "model", answers={
            "/accounts": signed_in(anthropic="local"),
            "/usage?provider=anthropic": {"accounts": [{"windows": [
                {"label": "Claude 7 Day", "remaining": 0.4}, {"label": "Claude 7 Day (Fable)", "remaining": 0.0}]}]}})
        paid = Member(self, "paid", answers={"/accounts": signed_in(openai_codex="local"),
                                             "/usage?provider=openai-codex": allowance(0.0, credits=50.0)})
        other = Member(self, "other", answers={"/usage?provider=anthropic": allowance(0.0)})
        restarting = Member(self, "restarting", answers={"/restart": {"pending": True, "chats": 1}})
        laptop = Member(self, "laptop")
        swarm(laptop, nobody, quiet, mute, spent, model, paid, other, restarting)
        listed = self.ask(laptop)

        self.assertEqual((listed["nobody"]["signedIn"], listed["nobody"]["canTake"], listed["nobody"]["reason"]),
                         ([], False, "No model provider is signed in there."))
        self.assertEqual((listed["quiet"]["canTake"], listed["quiet"]["remaining"]), (True, {}))
        self.assertEqual((listed["mute"]["canTake"], listed["mute"]["signedIn"]), (True, None))
        self.assertEqual((listed["spent"]["canTake"], listed["spent"]["reason"]),
                         (False, "No quota is left there on anthropic or openai-codex."))
        for name in ("model", "paid", "other"):
            self.assertTrue(listed[name]["canTake"], listed[name])
        self.assertEqual((listed["restarting"]["canTake"], listed["restarting"]["restartPending"]), (False, True))
        self.assertIn("waiting to restart", listed["restarting"]["reason"])

        # What is shown says "not known" rather than leaving it out.
        lines = self.said(laptop)
        self.assertIn("quiet: can take the work. Signed in to anthropic (quota not known), "
                      "openai-codex (quota not known).", lines)
        self.assertIn("mute: can take the work. Which providers are signed in is not known.", lines)

    def said(self, first: Member) -> str:
        done = subprocess.run([sys.executable, str(CLI), "machines"], env={**os.environ, "WMMM_TETHER": first.url},
                              capture_output=True, text=True, check=True)
        return done.stdout

    def test_named_worker_missing_from_swarm_is_not_a_failed_probe(self) -> None:
        laptop = Member(self, "laptop")
        laptop.answers["/chats"] = {"chats": []}
        with mock.patch.dict(os.environ, {"WMMM_TETHER": laptop.url}):
            absent = machines.for_model(machines.machine("standalone"), "openai-codex/gpt-6.3-astra")
            with mock.patch.object(machines.TetherClient, "listing", side_effect=machines.TetherError("timeout")):
                unavailable = machines.machine("standalone")
        self.assertFalse(absent["canTake"])
        self.assertIn("not connected to this tether swarm", absent["reason"].lower())
        self.assertFalse(unavailable["canTake"])
        self.assertIn("on this computer did not answer", unavailable["reason"])
        self.assertFalse(laptop.posted)

    def test_a_computer_that_is_off_is_listed_as_unreachable_rather_than_left_out(self) -> None:
        # `swarm` names only who is connected; who they keep copies with names the rest.
        laptop, server = Member(self, "laptop"), Member(self, "server")
        swarm(laptop, server)
        laptop.answers["/control"] = {"host": "laptop", "sync": [{"peer": "server"}, {"peer": "attic"}]}
        server.answers["/control"] = {"host": "server", "sync": [{"peer": "laptop"}, {"peer": "attic"}]}
        listed = self.ask(laptop)
        self.assertEqual(list(listed), ["laptop", "attic", "server"])
        self.assertEqual((listed["attic"]["reachable"], listed["attic"]["canTake"], listed["attic"]["reason"]),
                         (False, False, "Not connected to this Tether swarm."))
        # All the others off: the swarm has no other member to name, and that is not "no swarm".
        laptop.answers["/chats"] = {"chats": []}
        listed = self.ask(laptop)
        self.assertEqual([(m["name"], m["canTake"]) for m in listed.values()],
                         [("laptop", True), ("attic", False), ("server", False)])
        self.assertEqual(listed["laptop"]["reason"], "")

    def test_an_answer_that_trickles_in_does_not_stretch_the_list(self) -> None:
        listener = socket.create_server(("127.0.0.1", 0), backlog=64)
        stop = threading.Event()

        def trickle(conn: socket.socket) -> None:
            with conn, contextlib.suppress(OSError):
                conn.recv(4096)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 40\r\n\r\n")
                while not stop.wait(0.5):  # each read succeeds well inside a socket timeout
                    conn.sendall(b" ")

        def accept() -> None:
            with contextlib.suppress(OSError):
                while True:
                    threading.Thread(target=trickle, args=(listener.accept()[0],), daemon=True).start()

        threading.Thread(target=accept, daemon=True).start()
        self.addCleanup(listener.close)
        self.addCleanup(stop.set)
        slow = Silent(self, "slow")
        slow.port = listener.getsockname()[1]
        laptop = Member(self, "laptop")
        swarm(laptop, slow)
        started = time.monotonic()
        listed = self.ask(laptop)
        self.assertLess(time.monotonic() - started, 4)
        self.assertEqual((listed["slow"]["reachable"], listed["slow"]["signedIn"]), (False, None))

    def test_without_a_swarm_or_tether_there_is_this_computer_and_why(self) -> None:
        alone = Member(self, "laptop")
        alone.answers["/chats"] = {"chats": []}
        listed = self.ask(alone)
        self.assertEqual(list(listed), ["laptop"])
        self.assertEqual((listed["laptop"]["here"], listed["laptop"]["canTake"]), (True, True))
        self.assertIn("no swarm", listed["laptop"]["reason"])

        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {"HOME": home, "WMMM_TETHER": ""}):
            only = machines.machines()
            other = machines.machine("server")
        self.assertEqual([(m["here"], m["canTake"], m["reason"]) for m in only],
                         [(True, False, "Tether is not set up on this computer.")])
        # Not "Tether cannot reach it": nothing was asked.
        self.assertEqual((other["canTake"], other["reason"]), (False, "Tether is not set up on this computer."))
        for record in (*only, other):
            self.assertIn("DM Muness on LinkedIn", record["help"])

    def test_the_listing_printed_without_tether_says_how_to_get_it_once(self) -> None:
        with tempfile.TemporaryDirectory() as home:
            env = {**os.environ, "HOME": home, "WMMM_TETHER": ""}
            said = subprocess.run([sys.executable, str(CLI), "machines"], env=env, capture_output=True, text=True)
        self.assertEqual(said.returncode, 0, said.stderr)
        self.assertIn("cannot take the work. Tether is not set up on this computer.", said.stdout)
        self.assertEqual(said.stdout.count("DM Muness on LinkedIn"), 1, said.stdout)


class LaunchOn(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.root / "app.git")], check=True)
        self.one = Computer(self.root, "one")
        self.app = self.one.clone(APP, "app")
        self.one.commit(self.app, "first")
        self.one.git(self.app, "push", "-q", "origin", "HEAD:main")
        self.one.ok("project", "init", cwd=self.app)
        self.step = json.loads(self.one.ok("--json", "add", "Filters restore", "--repo", f"app:{APP}",
                                           cwd=self.app))["outcome"]["id"]
        self.branch = f"outcome/{self.step}"
        self.laptop, self.server = Member(self, "laptop"), Member(self, "server")
        swarm(self.laptop, self.server)
        self.server.answers["/chats"] = {"chats": []}

    def leave(self, *, push_branch: bool = True, push_tree: bool = True) -> str:
        code, taken = self.one.take(self.step, cwd=self.app)
        self.assertEqual(code, 0, taken)
        work = Path(taken["folder"])
        commit = self.one.commit(work, "work")
        if push_branch:
            self.one.git(work, "push", "-q", "origin", self.branch)
        self.one.ok("state", self.step, "--stands", "half", "--next", "finish", cwd=self.app)
        if push_tree:
            self.one.ok("project", "push", "--publish", cwd=self.app)
        return commit

    def test_without_tether_that_is_the_reason_given_before_any_other(self) -> None:
        # The tree is not published and the remote is a folder: each would be a reason of its own.
        res = self.one.run("--json", "launch", self.step, "--on", "server", cwd=self.app, WMMM_TETHER="")
        said = json.loads(res.stdout)
        self.assertEqual((res.returncode, said["started"], len(said["problems"])), (3, False, 2), said)
        self.assertEqual(said["problems"][0],
                         "Starting an agent on another computer needs Tether. Tether is not set up on this computer.")
        self.assertIn("DM Muness on LinkedIn", said["problems"][1])
        self.assertEqual(self.laptop.requests + self.server.requests, [])

    def launch(self, on: str = "server", *args: str) -> Tuple[int, Dict[str, Any]]:
        res = self.one.run("--json", "launch", self.step, "--on", on, *args, cwd=self.app, WMMM_TETHER=self.laptop.url)
        try:
            return res.returncode, json.loads(res.stdout)
        except ValueError:
            raise AssertionError(f"launch: {res.stdout}{res.stderr}") from None

    def refs(self) -> Optional[List[str]]:
        store = OutcomeStore(Path(self.one.ok("project", "where", cwd=self.app).strip()))
        return store.get_node(self.step).get("refs")

    def assert_nothing_sent(self) -> None:
        self.assertEqual((self.laptop.requests, self.server.requests), ([], []))

    def test_a_tree_the_other_computer_cannot_get_sends_nothing(self) -> None:
        code, said = self.launch()
        self.assertEqual((code, said["ok"], said["chat"]), (3, False, None), said)
        self.assertIn("only on this computer", said["problems"][0])
        self.assert_nothing_sent()

    def test_a_step_changed_since_the_push_sends_nothing_and_is_not_pushed(self) -> None:
        self.leave()
        self.one.ok("state", self.step, "--stands", "further", "--next", "finish", cwd=self.app)
        published = self.one.git(self.app, "ls-remote", "origin", "refs/outcomes/tree")
        code, said = self.launch()
        self.assertEqual((code, said["ok"]), (3, False), said)
        self.assertIn("`outcomes project push`", said["problems"][0])
        self.assertEqual(self.one.git(self.app, "ls-remote", "origin", "refs/outcomes/tree"), published)
        self.assert_nothing_sent()

    def test_nested_hold_or_reassignment_stops_the_coordinator_but_not_an_unrelated_change(self) -> None:
        def add(title, *args):
            return json.loads(self.one.ok("--json", "add", title, *args, cwd=self.app))["outcome"]["id"]

        build = add("Build", "--parent", self.step)
        verify = add("Device check", "--parent", build)
        other = add("Independent work")
        self.leave()
        self.one.ok("edit", other, "--status", "paused", cwd=self.app)
        self.assertEqual(self.launch()[0], 0)
        self.one.ok("edit", verify, "--status", "paused", cwd=self.app)
        for parent in (build, other):
            if parent == other:
                self.one.ok("edit", verify, "--parent", other, "--status", "active", cwd=self.app)
            code, said = self.launch()
            self.assertEqual((code, said["started"], len(self.server.posted)), (3, False, 1), said)
            self.assertIn(verify, " ".join(said["problems"]))

    def test_published_holds_apply_down_the_branch_not_across_it(self) -> None:
        parent = self.step
        child = json.loads(self.one.ok("--json", "add", "Build", "--parent", parent,
                                       cwd=self.app))["outcome"]["id"]
        self.leave()
        for field, value in (("--status", "paused"), ("--status", "needs_judgment"),
                             ("--disposition", "deferred"), ("--disposition", "candidate"),
                             ("--disposition", "rejected"), ("--status", "done")):
            self.one.ok("edit", parent, "--status", "active", "--disposition", "provisional", cwd=self.app)
            self.one.ok("edit", parent, field, value, cwd=self.app)
            self.one.ok("project", "push", cwd=self.app)
            for self.step in (parent, child):
                code, said = self.launch()
                self.assertEqual((code, said["started"], said["chat"]), (3, False, None), said)
                self.assertIn(parent, " ".join(said["problems"]))
                self.assertIn(value, " ".join(said["problems"]))
        self.assert_nothing_sent()

    def test_pause_while_selecting_the_model_leaves_the_chat_blank(self) -> None:
        self.leave()
        self.offer_model()
        case = self

        class PauseDuringSelection(dict):
            def get(self, path, default=None):
                if path.endswith("/models"):
                    case.one.ok("edit", case.step, "--status", "paused", cwd=case.app)
                return super().get(path, default)

        self.server.answers = PauseDuringSelection(self.server.answers)
        code, said = self.exact()
        self.assertEqual((code, said["started"], said["chat"]), (3, False, "0a1b2c3d4e5f"), said)
        self.assertIn("paused", " ".join(said["problems"]))
        self.assertEqual([path for verb, path in self.server.requests if verb == "POST"],
                         ["/chats", "/chats/0a1b2c3d4e5f/model"])
        self.assertEqual(self.refs(), [])

    def test_a_commit_that_is_not_on_the_remote_sends_nothing_and_names_the_branch(self) -> None:
        commit = self.leave(push_branch=False)
        code, said = self.launch()
        self.assertEqual((code, said["ok"]), (3, False), said)
        self.assertEqual(len(said["problems"]), 1, said)
        self.assertIn(f"commit {commit[:12]} is not on the remote", said["problems"][0])
        self.assertIn(f"push origin {self.branch}", said["problems"][0])
        self.assert_nothing_sent()

    def test_child_question_must_travel_as_a_hold_not_as_a_private_checkpoint(self) -> None:
        child = json.loads(self.one.ok("--json", "add", "Trial", "--parent", self.step,
                                       cwd=self.app))["outcome"]["id"]
        self.leave()
        self.one.ok("checkpoint", child, "--session-id", "trial", "--blocker", "Which private device?",
                    cwd=self.app)
        code, said = self.launch()
        self.assertEqual((code, said["started"]), (3, False), said)
        self.assertIn(child, " ".join(said["problems"]))
        self.assertNotIn("private device", str(said))
        self.assert_nothing_sent()
        self.one.ok("state", child, "--stands", "Offline checks passed", "--next", "Device trial",
                    "--blocker", "Awaiting device access", cwd=self.app)
        self.one.ok("project", "push", cwd=self.app)
        self.assertEqual(self.launch()[0], 0)
        self.assertEqual(len(self.server.posted), 1)

    def test_nested_sources_must_travel_unless_their_branch_is_held(self) -> None:
        def add(title, parent, *args):
            return json.loads(self.one.ok("--json", "add", title, "--parent", parent, *args,
                                          cwd=self.app))["outcome"]["id"]

        branch = add("Call", self.step)
        child = add("Sound", branch, "--repo", f"app:{APP}")
        self.one.ok("state", child, "--stands", "in progress", "--next", "listen", cwd=self.app)
        self.leave()

        def refused(reason):
            code, said = self.launch()
            self.assertEqual((code, said["started"]), (3, False), said)
            self.assertIn(child, " ".join(said["problems"]))
            self.assertIn(reason, " ".join(said["problems"]))
            self.assert_nothing_sent()

        refused("no recorded commit")
        code, taken = self.one.take(child, cwd=self.app)
        self.assertEqual(code, 0, taken)
        work = Path(taken["folder"])
        commit = self.one.commit(work, "new sound")
        self.one.ok("state", child, "--stands", "ready", "--next", "listen", cwd=self.app)
        self.one.ok("project", "push", cwd=self.app)
        refused(f"commit {commit[:12]} is not on the remote")
        self.one.git(work, "push", "-q", "origin", f"outcome/{child}")
        (work / "local-input").write_text("unfinished")
        refused("uncommitted")
        self.one.commit(work, "even newer sound")
        refused("differs from recorded commit")
        self.one.ok("edit", branch, "--status", "paused", cwd=self.app)
        self.one.ok("project", "push", cwd=self.app)
        self.assertEqual(self.launch()[0], 0)
        self.assertEqual(len(self.server.posted), 1)

    def test_a_computer_that_cannot_take_it_is_not_sent_the_step(self) -> None:
        self.leave()
        self.server.answers["/accounts"] = signed_in(anthropic="missing")
        code, said = self.launch()
        self.assertEqual((code, said["problems"]),
                         (3, ["server cannot take the work. No model provider is signed in there."]), said)
        code, said = self.launch("attic")
        self.assertEqual(code, 3)
        self.assertIn("no computer called attic. It lists laptop, server", said["problems"][0])
        self.assertEqual((self.server.posted, self.laptop.posted, self.refs()), ([], [], []))

    def exact(self) -> Tuple[int, Dict[str, Any]]:
        return self.launch("server", "--model", "openai-codex/gpt-6.3-astra")

    def offer_model(self) -> None:
        self.laptop.responses["/fleet/choose"] = (200, {"route": {
            "host": "server", "target": "agent", "provider": "openai-codex", "model": "gpt-6.3-astra"}})
        chat = {"peer": "server", "id": "0a1b2c3d4e5f", "runtime": "omp", "kind": "blank"}
        self.server.responses["/chats"] = (200, chat)
        self.server.responses["/chats/0a1b2c3d4e5f/model"] = (200, {**chat, "model": "GPT-6.3 Astra"})
        self.server.answers["/chats/0a1b2c3d4e5f/models"] = {"rows": [
            {"provider": "openai-codex", "id": "gpt-6.3-astra", "current": True}]}
        self.server.responses["/chats/0a1b2c3d4e5f/say"] = (200, chat)

    def test_preflight_checks_exact_named_machine_without_posting_to_it_or_caching_the_answer(self) -> None:
        self.offer_model()

        def preview(*args: str) -> Dict[str, Any]:
            res = self.one.run("--json", "machines", "server", *args, cwd=self.app, WMMM_TETHER=self.laptop.url)
            self.assertEqual(res.returncode, 0, res.stderr)
            item, = json.loads(res.stdout)
            return item

        choice = ("--model", "openai-codex/gpt-6.3-astra")
        accepted = preview(*choice)
        self.assertEqual((accepted["model"], accepted["canTake"]), (choice[1], True))
        for refusal in ("quota_stale", "quota_unknown"):
            self.laptop.responses["/fleet/choose"] = (200, {"route": None, "refusals": {"server": refusal}})
            declined = preview(*choice)
            self.assertFalse(declined["canTake"])
            self.assertIn(refusal, declined["reason"])
        self.assertTrue(preview()["canTake"])
        self.assertFalse(preview("--model", "default")["canTake"])
        self.assertEqual(len(self.laptop.posted), 3)
        self.assertFalse(self.server.posted)

    def test_explicit_model_sends_one_marked_prompt_only_after_current_model_confirmation(self) -> None:
        self.leave()
        self.offer_model()
        code, said = self.exact()
        self.assertEqual((code, said["started"], self.refs()), (0, True, ["chat:0a1b2c3d4e5f"]), said)
        self.assertEqual([body for _, body in self.laptop.posted], [{
            "target": "agent", "provider": "openai-codex", "model": "gpt-6.3-astra", "constraints": {"hosts": ["server"]}}] * 2)
        self.assertEqual([body for _, body in self.server.posted], [
            {"kind": "blank", "runtime": "omp"}, {"provider": "openai-codex", "id": "gpt-6.3-astra"},
            {"text": f"Filters restore: {machines.TAKE_UP}\n[outcome:{self.step} {APP}]"}])

    def test_expired_route_during_selection_keeps_confirmed_chat_blank(self) -> None:
        self.leave()
        self.offer_model()
        case = self

        class ExpireDuringSelection(dict):
            def get(self, path, default=None):
                if path.endswith("/models"):
                    case.laptop.responses["/fleet/choose"] = (200, {
                        "route": None, "refusals": {"server": "quota_stale"}})
                return super().get(path, default)

        self.server.answers = ExpireDuringSelection(self.server.answers)
        code, said = self.exact()
        self.assertEqual((code, said["started"], said["chat"]), (3, False, "0a1b2c3d4e5f"), said)
        self.assertIn("quota_stale", " ".join(said["problems"]))
        self.assertFalse(any("text" in body for _, body in self.server.posted))
        self.assertFalse(self.refs())

    def test_wrong_or_unavailable_placement_never_creates_a_chat(self) -> None:
        self.leave()
        self.offer_model()
        route = self.laptop.responses["/fleet/choose"][1]["route"]
        for reply in ({"route": None, "refusals": {"server": "quota_stale"}},
                      {"route": {**route, "model": "other"}}, {"route": {**route, "host": "other"}},
                      {"route": {**route, "provider": "other"}}, {}):
            self.laptop.responses["/fleet/choose"] = (200, reply)
            code, said = self.exact()
            self.assertEqual((code, said["started"], self.server.posted), (3, False, []), said)
        self.laptop.responses["/fleet/choose"] = (404, {"error": "not supported"})
        self.assertEqual(self.exact()[0], 3)
        self.assertFalse(self.server.posted)

    def test_local_changes_block_even_the_placement_query(self) -> None:
        self.leave()
        self.offer_model()
        self.one.ok("edit", self.step, "--status", "paused", cwd=self.app)
        self.assertEqual(self.exact()[0], 3)
        self.assert_nothing_sent()

    def test_existing_chat_wrong_peer_or_different_current_model_never_get_the_step(self) -> None:
        self.leave()
        self.offer_model()
        self.server.answers["/chats"] = {"chats": [{"id": "0a1b2c3d4e5f", "peer": "server"}]}
        self.assertEqual(self.exact()[0], 3)
        self.server.answers["/chats"] = {"chats": []}
        self.server.responses["/chats"][1]["peer"] = "different"
        self.assertEqual(self.exact()[0], 3)
        self.assertEqual(len(self.server.posted), 2)
        self.offer_model()
        self.server.answers["/chats/0a1b2c3d4e5f/models"]["rows"][0]["id"] = "different"
        self.assertEqual(self.exact()[0], 3)
        self.assertFalse(any("text" in body for _, body in self.server.posted))
        self.assertFalse(self.refs())

    def test_unknown_exact_send_keeps_chat_id_and_does_not_retry(self) -> None:
        self.leave()
        self.offer_model()
        self.server.responses["/chats/0a1b2c3d4e5f/say"] = (500, {})
        code, said = self.exact()
        self.assertEqual((code, said["started"], said["chat"]), (3, None, "0a1b2c3d4e5f"), said)
        self.assertEqual(sum("text" in body for _, body in self.server.posted), 1)
        self.assertFalse(self.refs())

    def worker_directory(self) -> Member:
        self.leave()
        self.one.env["TETHER_ROOT"] = str(self.root)
        return directory(self, self.root, "server")

    def test_worker_receives_only_step_origin_and_exact_choice(self) -> None:
        hub = self.worker_directory()
        code, said = self.launch("worker")
        self.assertEqual((code, said["started"], said["chat"]), (0, True, "012345abcdef"), said)
        self.assertIn(DEFAULT_MODEL, said["note"])
        self.assertEqual(self.refs(), ["chat:012345abcdef"])
        choice = {"worker": "worker", "model": DEFAULT_MODEL}
        self.assertEqual([sent for _, sent in hub.posted], [choice, {**choice, "step": self.step, "origin": APP}])
        self.assertFalse(self.server.posted or self.laptop.posted)

    def test_worker_explicit_model_and_no_retry_or_ref_on_bad_receipt(self) -> None:
        hub = self.worker_directory()
        choice = {"worker": "worker", "model": "other/id"}
        hub.responses["/inspect"] = (200, {**choice, "ttl": 20})
        for status, reply, started in [(403, {}, False), (502, {}, None), (302, {}, None),
                                       (200, {**choice, "chat": "bad"}, None),
                                       (200, {**choice, "model": DEFAULT_MODEL, "chat": "012345abcdef"}, None)]:
            hub.responses["/take"] = (status, reply)
            hub.requests.clear()
            code, said = self.launch("worker", "--model", "other/id")
            self.assertEqual((code, said["started"]), (3, started), said)
            self.assertEqual(hub.requests, [("GET", "/workers"), ("POST", "/inspect"), ("POST", "/take")])
        self.assertEqual(self.refs(), [])

    def test_worker_pause_during_inspection_stops_handoff(self) -> None:
        hub = self.worker_directory()
        case = self

        class Pause(dict):
            def __getitem__(self, path):
                if path == "/inspect":
                    case.one.ok("edit", case.step, "--status", "paused", cwd=case.app)
                return super().__getitem__(path)

        hub.responses = Pause(hub.responses)
        code, said = self.launch("worker")
        self.assertEqual((code, said["started"]), (3, False), said)
        self.assertIn("paused", " ".join(said["problems"]))
        self.assertNotIn(("POST", "/take"), hub.requests)

    def test_a_good_start_posts_once_to_that_computer_and_points_the_step_at_the_chat(self) -> None:
        self.leave()
        code, said = self.launch()
        self.assertEqual((code, said), (0, {"ok": True, "chat": "0a1b2c3d4e5f", "machine": "server", "problems": [],
                                        "started": True}))
        self.assertEqual(self.laptop.posted, [])
        [(headers, body)] = self.server.posted
        # The title leads, for Tether names the chat by the start of this; the mark is the last line.
        self.assertEqual(body, {"kind": "blank", "runtime": "omp", "text":
                                f"Filters restore: {machines.TAKE_UP}\n[outcome:{self.step} {APP}]"})
        # Tether joins the lines and keeps 60 characters as the chat's title: never the mark.
        self.assertNotIn("[outcome", " ".join(f"x: {machines.TAKE_UP}\n[outcome:s {APP}]".split())[:60])
        # Tether refuses a POST that says it comes from a web page.
        self.assertFalse({h.lower() for h in headers} & {"origin", "sec-fetch-site"})
        self.assertEqual(self.refs(), ["chat:0a1b2c3d4e5f"])

    def test_a_second_start_right_after_the_first_goes_through(self) -> None:
        self.leave()
        self.assertEqual(self.launch()[0], 0)
        # The first start pointed the step at its chat, here only: that is not work to push.
        self.server.starts = (200, {"id": "9f9f9f9f9f9f", "peer": "server"})
        code, said = self.launch()
        self.assertEqual((code, said["problems"]), (0, []), said)
        self.assertEqual(len(self.server.posted), 2)
        self.assertEqual(self.refs(), ["chat:0a1b2c3d4e5f", "chat:9f9f9f9f9f9f"])
        # A reference that is part of the step's content still has to be published first.
        self.one.ok("ref", self.step, "concept:filters", cwd=self.app)
        code, said = self.launch()
        self.assertEqual((code, len(self.server.posted)), (3, 2), said)

    def test_a_chat_started_somewhere_else_is_reported_and_still_recorded(self) -> None:
        self.leave()
        self.server.starts = (200, {"id": "9f9f9f9f9f9f", "peer": "laptop"})
        code, said = self.launch()
        self.assertEqual((code, said["ok"], said["chat"], said["machine"]), (3, False, "9f9f9f9f9f9f", "laptop"), said)
        self.assertEqual(said["problems"], ["The chat was started on laptop, not on server."])
        self.assertEqual(self.refs(), ["chat:9f9f9f9f9f9f"])

    def test_a_chat_id_that_is_not_one_is_reported_and_not_stored(self) -> None:
        self.leave()
        self.server.starts = (200, {"id": "not a chat id", "peer": "server"})
        code, said = self.launch()
        self.assertEqual((code, said["ok"], said["chat"]), (3, False, "not a chat id"), said)
        self.assertIn("could not be pointed at chat", said["problems"][0])
        self.assertFalse(self.refs())

    def test_a_commit_recorded_on_no_branch_is_still_checked_on_the_remote(self) -> None:
        commit = self.leave(push_branch=False)
        # A later release records work on no branch: the entry then has none.
        root = Path(self.one.ok("project", "where", cwd=self.app).strip())
        path = root / "nodes" / f"{self.step}.json"
        node = json.loads(path.read_text(encoding="utf-8"))
        del node["stateOfPlay"]["work"][0]["branch"]
        path.write_text(json.dumps(node, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        self.one.ok("project", "push", cwd=self.app)
        code, said = self.launch()
        self.assertEqual(code, 3, said)
        self.assertIn(f"commit {commit[:12]} is not on the remote", said["problems"][0])
        self.assertIn(f"{commit[:12]}:refs/heads/outcome/{self.step}", said["problems"][0])
        self.assert_nothing_sent()

    def test_a_refusal_to_start_is_no_agent_and_no_reference(self) -> None:
        self.leave()
        self.server.starts = (400, {"error": "no runtime"})
        code, said = self.launch()
        self.assertEqual((code, said["ok"], said["chat"], said["started"]), (3, False, None, False), said)
        self.assertIn("server refused to start a chat (HTTP 400", said["problems"][0])
        self.assertEqual((len(self.server.posted), self.refs()), (1, []))

    def test_a_computer_that_fails_while_starting_is_not_known_to_have_started_nothing(self) -> None:
        self.leave()
        self.server.starts = (500, {"error": "boom"})
        res = self.one.run("launch", self.step, "--on", "server", cwd=self.app, WMMM_TETHER=self.laptop.url)
        self.assertIn("It is not known whether an agent was started on server:", res.stderr)
        self.assertNotIn("No agent was started", res.stderr)
        self.assertIn("Look at the chats on server", res.stderr)
        self.assertEqual((res.returncode, self.refs()), (3, []))

    def test_the_start_is_waited_for_longer_than_tether_takes_to_answer_it(self) -> None:
        # Tether gives omp 60 seconds to become ready before it answers the request that
        # starts a chat (`@launch_timeout` in its runtime). Giving up sooner reports a chat
        # that was started as not started.
        self.assertGreater(machines.START_TIMEOUT, 60 * 1.5)
        self.leave()
        self.server.answers_after = 1.5
        code, said = self.launch()
        self.assertEqual((code, said["started"], said["chat"]), (0, True, "0a1b2c3d4e5f"), said)
        self.assertEqual(self.refs(), ["chat:0a1b2c3d4e5f"])

    def unanswered(self) -> Tuple[int, str]:
        """`outcomes launch --on` in this process, giving up on the start after a second."""
        spec = importlib.util.spec_from_file_location("outcomes_cli_under_test", CLI)
        cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cli)
        said, before = io.StringIO(), os.getcwd()
        os.chdir(self.app)
        try:
            with mock.patch.dict(os.environ, {**self.one.env, "WMMM_TETHER": self.laptop.url}, clear=True), \
                    mock.patch.object(machines, "START_TIMEOUT", 1.0), \
                    contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
                code = cli.main(["launch", self.step, "--on", "server"])
        finally:
            os.chdir(before)
        return code, said.getvalue()

    def test_a_start_that_never_answers_is_found_in_the_list_of_chats(self) -> None:
        self.leave()
        self.server.answers_after, self.server.makes_chat = None, True
        code, said = self.unanswered()
        self.assertEqual(code, 0, said)
        self.assertIn("its list of chats shows that the agent was started", said)
        self.assertEqual(self.refs(), ["chat:0a1b2c3d4e5f"])

    def test_a_start_that_never_answers_and_lists_nothing_is_not_known(self) -> None:
        self.leave()
        self.server.answers_after = None
        code, said = self.unanswered()
        self.assertEqual((code, self.refs()), (3, []), said)
        self.assertIn("It is not known whether an agent was started on server:", said)
        self.assertNotIn("No agent was started", said)

    def test_a_change_above_the_step_that_was_not_pushed_sends_nothing_and_is_named(self) -> None:
        above = json.loads(self.one.ok("--json", "add", "Search works", cwd=self.app))["outcome"]["id"]
        self.one.ok("edit", self.step, "--parent", above, cwd=self.app)
        self.leave()
        self.one.ok("edit", above, "--tactic", "Index on write", cwd=self.app)
        code, said = self.launch()
        self.assertEqual((code, len(said["problems"])), (3, 1), said)
        self.assertIn(f"“Search works” ({above})", said["problems"][0])
        self.assert_nothing_sent()


class Secrets(unittest.TestCase):
    def test_no_address_keeps_a_password_or_a_web_token(self) -> None:
        for written, safe in (
                ("ssh://git:hunter2@host.test/a.git", "ssh://git@host.test/a.git"),
                ("HTTPS://tok@github.com/a/b.git", "HTTPS://github.com/a/b.git"),
                ("Http://me:hunter2@host.test/a.git", "Http://host.test/a.git"),
                ("git+ssh://:hunter2@host.test/a.git", "git+ssh://host.test/a.git"),
                ("ssh://git:p@ss@host.test/a.git", "ssh://git@host.test/a.git"),
                ("ssh://git@host.test/a.git", "ssh://git@host.test/a.git"),
                ("git@host.test:a/b.git", "git@host.test:a/b.git")):
            self.assertEqual(_scrub_secret_url(written), safe)


if __name__ == "__main__":
    unittest.main()
