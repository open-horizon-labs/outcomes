"""Signing another machine in: it runs its own sign-in, a person approves at a link, nothing is copied."""

import socket
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path
from typing import List, Optional
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from outcomes_core.remote import HostContext, RunResult  # noqa: E402
from outcomes_core.signin import (  # noqa: E402
    GITHUB,
    GITHUB_DEVICE_PAGE,
    Ask,
    SignInState,
    answer_matches,
    github_sign_in,
    login_link,
    needed_sign_ins,
    run_sign_ins,
    sign_in_provider,
    summary,
)

STENCIL = "https://auth.stencil.so/oauth/authorize"


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def omp_output(page: str, redirect: str, state: str = "st4te") -> str:
    return (
        "Open this URL in your browser:\r\n"
        f"{page}?client_id=abc&response_type=code&redirect_uri={quote(redirect, safe='')}&state={state}\r\n"
        "Waiting for you to finish in the browser\r\n"
    )


class OmpLogin:
    """Stands in for `omp login` on the other machine."""

    def __init__(self, output: str) -> None:
        self._output = output
        self.answers: List[str] = []
        self.closed = False

    def output(self) -> str:
        return self._output

    def running(self) -> bool:
        return True

    def answer(self, text: str) -> None:
        self.answers.append(text)

    def wait(self, seconds: float) -> Optional[int]:
        return 0 if self.answers else None

    def close(self) -> None:
        self.closed = True


class GhLogin:
    """Stands in for `gh auth login --web` on the other machine."""

    def __init__(self, result: Optional[int]) -> None:
        self.result = result
        self.closed = False

    def output(self) -> str:
        return "\n! First copy your one-time code: AB12-CD34\nOpen this URL to continue in your web browser: https://github.com/login/device\n"

    def running(self) -> bool:
        return True

    def wait(self, seconds: float) -> Optional[int]:
        return self.result

    def close(self) -> None:
        self.closed = True


class Host:
    """A machine that says which providers its omp has and what state its gh is in
    (`missing`, `signed-out`, `signed-in`); keeps the scripts it was sent."""

    def __init__(self, providers: str = "", gh: str = "signed-out") -> None:
        self.providers = providers
        self.gh = gh
        self.scripts: List[str] = []

    def run(self, script: str, timeout: float = 60) -> RunResult:
        self.scripts.append(script)
        if "auth_credentials" in script:
            return RunResult(0, self.providers)
        if "auth status" in script:
            return RunResult(0, f"gh {self.gh}\n")
        return RunResult(0, "ok\n")


def here(github: bool = True):
    """This computer's `gh`: signed in or not, version 2.106.1."""
    def runner(argv, timeout):
        if list(argv[1:3]) == ["auth", "status"]:
            return RunResult(0 if github else 1, "")
        return RunResult(0, "gh version 2.106.1 (2026-12-03)\n")
    return runner


class LinkTests(unittest.TestCase):
    def test_only_the_providers_own_page_is_passed_on(self):
        good = omp_output(STENCIL, "http://127.0.0.1:54547/callback")
        self.assertTrue(login_link("stencil", good).startswith(STENCIL + "?"))
        self.assertIsNone(login_link("stencil", omp_output("https://evil.example/authorize", "http://127.0.0.1:54547/callback")))
        self.assertIsNone(login_link("anthropic", good))

    def test_answer_must_be_this_attempts_redirect_with_a_code(self):
        url = login_link("stencil", omp_output(STENCIL, "http://127.0.0.1:54547/callback"))
        self.assertTrue(answer_matches(url, "http://127.0.0.1:54547/callback?code=c0de&state=st4te"))
        self.assertFalse(answer_matches(url, "http://127.0.0.1:54547/callback?code=c0de&state=other"))
        self.assertFalse(answer_matches(url, "http://127.0.0.1:54547/callback?error=access_denied&state=st4te"))
        self.assertFalse(answer_matches(url, "http://127.0.0.1:9/callback?code=c0de&state=st4te"))


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.asks: List[Ask] = []
        self.redirect = f"http://127.0.0.1:{free_port()}/callback"
        self.login = OmpLogin(omp_output(STENCIL, self.redirect))

    def sign_in(self, *, announce=None, pasted=lambda: None, wait: float = 5.0, provider: str = "stencil"):
        return sign_in_provider(Host(), "vm", provider, announce=announce or self.asks.append, pasted=pasted,
                                start=lambda transport, provider: self.login, wait=wait)

    def browser_here(self, query: str):
        """The person opens the link in a browser on this computer and it lands on the redirect."""
        def announce(ask: Ask) -> None:
            self.asks.append(ask)
            with urllib.request.urlopen(f"{self.redirect}?{query}", timeout=5) as page:
                page.read()
        return announce

    def test_approving_in_a_browser_on_this_computer_needs_nothing_given_back(self):
        outcome, line = self.sign_in(announce=self.browser_here("code=c0de&state=st4te"))
        self.assertEqual((outcome, line), ("done", "Stencil"))
        self.assertEqual(self.login.answers, [f"{self.redirect}?code=c0de&state=st4te"])
        self.assertTrue(self.login.closed)
        # What the person was asked names the machine, the provider and the link.
        said = self.asks[0].line()
        for part in ("sign vm in to Stencil", STENCIL, "--answer stencil="):
            self.assertIn(part, said)

    def test_a_spare_browser_connection_does_not_hold_the_result_back(self):
        port = int(self.redirect.rsplit(":", 1)[1].split("/")[0])
        spare = socket.socket()
        self.addCleanup(spare.close)

        def announce(ask: Ask) -> None:
            spare.connect(("127.0.0.1", port))  # opened, as browsers do, and never used
            self.browser_here("code=c0de&state=st4te")(ask)

        began = time.monotonic()
        outcome, _ = self.sign_in(announce=announce)
        self.assertEqual(outcome, "done")
        self.assertLess(time.monotonic() - began, 3.0)

    def test_from_another_device_the_address_given_back_signs_the_machine_in(self):
        given = f"{self.redirect}?code=c0de&state=st4te"
        outcome, _ = self.sign_in(pasted=lambda: given if self.asks else None)
        self.assertEqual(outcome, "done")
        self.assertEqual(self.login.answers, [given])

    def test_a_tab_left_from_an_earlier_attempt_does_not_end_this_one(self):
        def announce(ask: Ask) -> None:
            self.asks.append(ask)
            for query in ("code=old&state=earlier", "code=c0de&state=st4te"):
                with urllib.request.urlopen(f"{self.redirect}?{query}", timeout=5) as page:
                    page.read()
                time.sleep(0.5)

        stale = f"{self.redirect}?code=old&state=earlier"
        outcome, _ = self.sign_in(announce=announce, pasted=lambda: stale)
        self.assertEqual(outcome, "done")
        self.assertEqual(self.login.answers, [f"{self.redirect}?code=c0de&state=st4te"])

    def test_refusal_at_the_provider_is_not_handed_to_the_machine(self):
        outcome, line = self.sign_in(announce=self.browser_here("error=access_denied&state=st4te"))
        self.assertEqual(outcome, "failed")
        self.assertIn("did not approve", line)
        self.assertEqual(self.login.answers, [])

    def test_nobody_approving_ends_unanswered(self):
        outcome, line = self.sign_in(wait=0.4)
        self.assertEqual(outcome, "unanswered")
        self.assertIn("nobody approved", line)
        self.assertEqual(len(self.asks), 1)
        self.assertTrue(self.login.closed)

    def test_a_link_to_another_site_is_never_passed_on(self):
        self.login = OmpLogin(omp_output("https://evil.example/authorize", self.redirect))
        self.login.running = lambda: bool(not self.login.closed and self.calls())
        outcome, line = self.sign_in()
        self.assertEqual((outcome, self.asks), ("failed", []))
        self.assertIn("did not offer a sign-in link", line)

    def calls(self) -> bool:
        """Lets a login that will never offer a good link stop after a few looks."""
        self.looks = getattr(self, "looks", 0) + 1
        return self.looks < 3

    def test_provider_that_shows_a_code_takes_the_code_given_back(self):
        self.login = OmpLogin(omp_output("https://claude.ai/oauth/authorize", "https://console.anthropic.com/oauth/code/callback"))
        outcome, _ = self.sign_in(provider="anthropic", pasted=lambda: "c0de#st4te-ish".replace("#", "-") if self.asks else None)
        self.assertEqual(outcome, "done")
        self.assertEqual(self.login.answers, ["c0de-st4te-ish"])
        self.assertIn("a page showing a code", self.asks[0].line())


class GithubTests(unittest.TestCase):
    def setUp(self):
        self.asks: List[Ask] = []
        self.login = GhLogin(0)

    def sign_in(self, host: Host):
        return github_sign_in(host, "vm", announce=self.asks.append, runner=here(), start=lambda transport: self.login, wait=1.0)

    def test_the_machine_signs_in_itself_and_the_person_gets_its_code(self):
        host = Host(gh="signed-out")
        outcome, line = self.sign_in(host)
        self.assertEqual((outcome, line), ("done", "GitHub"))
        self.assertEqual(self.asks, [Ask(GITHUB, "vm", GITHUB_DEVICE_PAGE, code="AB12-CD34")])
        self.assertEqual(self.asks[0].line(), f"let vm use GitHub: open {GITHUB_DEVICE_PAGE} and enter the code AB12-CD34")
        self.assertTrue(any("auth setup-git" in s for s in host.scripts))
        self.assertFalse(any("releases/download" in s for s in host.scripts))
        self.assertTrue(self.login.closed)

    def test_gh_is_installed_first_when_the_machine_has_none(self):
        host = Host(gh="missing")
        outcome, _ = self.sign_in(host)
        self.assertEqual(outcome, "done")
        install = next(s for s in host.scripts if "releases/download" in s)
        self.assertTrue(install.startswith("V=2.106.1\n"))

    def test_nobody_entering_the_code_stops_the_machines_sign_in(self):
        self.login = GhLogin(None)
        host = Host(gh="signed-out")
        outcome, line = self.sign_in(host)
        self.assertEqual(outcome, "unanswered")
        self.assertIn("nobody entered the code", line)
        self.assertTrue(host.scripts[-1].startswith("pkill "))
        self.assertFalse(any("auth setup-git" in s for s in host.scripts))


class NeededTests(unittest.TestCase):
    def needed(self, host: Host, mine: List[str], github: bool = True):
        with tempfile.TemporaryDirectory() as td:
            import sqlite3
            db = Path(td) / "agent.db"
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE auth_credentials (provider TEXT, disabled_cause TEXT)")
            conn.executemany("INSERT INTO auth_credentials VALUES (?, NULL)", [(p,) for p in mine])
            conn.commit()
            conn.close()
            return needed_sign_ins(host, HostContext(host="vm"), runner=here(github), local_db=db)

    def test_what_this_computer_has_and_the_machine_lacks(self):
        needed, line = self.needed(Host(providers="stencil\n", gh="signed-out"), ["openai-codex", "stencil"])
        self.assertEqual(needed, ["openai-codex", GITHUB])
        self.assertEqual(line, "vm is already signed in to Stencil")

    def test_nothing_is_needed_when_the_machine_has_it_all(self):
        needed, line = self.needed(Host(providers="stencil\n", gh="signed-in"), ["stencil"])
        self.assertEqual((needed, line), ([], "vm is already signed in to Stencil, GitHub"))

    def test_github_is_left_out_when_this_computer_has_no_github_login(self):
        host = Host(providers="", gh="signed-out")
        needed, _ = self.needed(host, ["stencil"], github=False)
        self.assertEqual(needed, ["stencil"])
        self.assertFalse(any("auth status" in s for s in host.scripts))


class TogetherTests(unittest.TestCase):
    def test_all_asks_come_at_once_and_the_state_says_how_each_ended(self):
        with tempfile.TemporaryDirectory() as td:
            state = SignInState(Path(td), "admin@vm.example")
            state.begin(["stencil", GITHUB])
            self.assertFalse(state.settled())
            redirect = f"http://127.0.0.1:{free_port()}/callback"
            omp = OmpLogin(omp_output(STENCIL, redirect))

            def pasted(target: str) -> Optional[str]:
                # The person answers only once both asks are in front of them.
                if not state.settled():
                    return None
                asks = {ask.id for ask in state.open_asks()}
                self.assertEqual(asks | set(state.results()), {"stencil", GITHUB})
                return f"{redirect}?code=c0de&state=st4te"

            results = run_sign_ins(
                Host(), HostContext(host="vm"), state.needed(), announce=state.announce, pasted=pasted,
                finished=state.finished, runner=here(), start_omp=lambda transport, provider: omp,
                start_gh=lambda transport: GhLogin(0), wait=5.0, stagger=0.0,
            )
            self.assertEqual(results, {"stencil": ("done", "Stencil"), GITHUB: ("done", "GitHub")})
            self.assertTrue(state.over())
            self.assertEqual(state.open_asks(), [])
            self.assertEqual(summary("vm", state.results()), ("done", "vm signed in to GitHub, Stencil with logins of its own"))
            state.clear()
            self.assertFalse(state.dir.exists())

    def test_what_could_not_be_done_is_a_warning_not_a_failure(self):
        status, detail = summary("vm", {"stencil": ("done", "Stencil"), GITHUB: ("unanswered", "GitHub: nobody entered the code within 840s")})
        self.assertEqual(status, "done")
        self.assertEqual(detail, "warning: vm signed in to Stencil with logins of its own; GitHub: nobody entered the code within 840s")
        self.assertEqual(summary("vm", {GITHUB: ("failed", "GitHub: no")})[0], "skipped")


if __name__ == "__main__":
    unittest.main()
