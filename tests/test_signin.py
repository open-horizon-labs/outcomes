"""Signing another machine in: its omp runs the login, this computer relays the browser's answer."""

import socket
import sys
import unittest
import urllib.request
from pathlib import Path
from typing import List, Optional
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from outcomes_core.remote import HostContext, RunResult  # noqa: E402
from outcomes_core.signin import answer_matches, login_link, sign_in_host  # noqa: E402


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


class FakeLogin:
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


class FakeHost:
    """A machine that reports which providers its omp is signed in to."""

    def __init__(self, signed_in: str = "") -> None:
        self.signed_in = signed_in

    def run(self, script: str, timeout: float = 60) -> RunResult:
        return RunResult(0, self.signed_in)


class LinkTests(unittest.TestCase):
    PAGE = "https://auth.stencil.so/oauth/authorize"

    def test_only_the_providers_own_page_is_opened(self):
        good = omp_output(self.PAGE, "http://127.0.0.1:54547/callback")
        self.assertTrue(login_link("stencil", good).startswith(self.PAGE + "?"))
        self.assertIsNone(login_link("stencil", omp_output("https://evil.example/authorize", "http://127.0.0.1:54547/callback")))
        self.assertIsNone(login_link("anthropic", good))

    def test_answer_must_be_this_attempts_redirect_with_a_code(self):
        url = login_link("stencil", omp_output(self.PAGE, "http://127.0.0.1:54547/callback"))
        self.assertTrue(answer_matches(url, "http://127.0.0.1:54547/callback?code=c0de&state=st4te"))
        self.assertFalse(answer_matches(url, "http://127.0.0.1:54547/callback?code=c0de&state=other"))
        self.assertFalse(answer_matches(url, "http://127.0.0.1:54547/callback?error=access_denied&state=st4te"))
        self.assertFalse(answer_matches(url, "http://127.0.0.1:9/callback?code=c0de&state=st4te"))


class SignInHostTests(unittest.TestCase):
    def setUp(self):
        self.lines: List[str] = []
        self.logins: List[FakeLogin] = []
        self.port = free_port()
        self.redirect = f"http://127.0.0.1:{self.port}/callback"

    def start(self, output: str):
        def factory(transport, provider):
            self.logins.append(FakeLogin(output))
            return self.logins[-1]
        return factory

    def browser(self, query: str):
        """A browser where the user approves: it lands on the address the provider sends it to."""
        def open_url(url: str) -> bool:
            urllib.request.urlopen(f"{self.redirect}?{query}", timeout=5).read()
            return True
        return open_url

    def sign_in(self, host: FakeHost, *, providers, output: str, open_url, wait: float = 5.0, has_screen: bool = True):
        return sign_in_host(host, HostContext(host="vm"), providers=providers, start=self.start(output),
                            open_url=open_url, emit=self.lines.append, wait=wait, has_screen=has_screen)

    def test_approving_in_the_browser_signs_the_machine_in_with_its_own_login(self):
        output = omp_output("https://auth.stencil.so/oauth/authorize", self.redirect)
        status, detail = self.sign_in(FakeHost(), providers=["stencil"], output=output,
                                      open_url=self.browser("code=c0de&state=st4te"))
        self.assertEqual((status, detail), ("done", "vm signed in to stencil with logins of its own"))
        self.assertEqual(self.logins[0].answers, [f"{self.redirect}?code=c0de&state=st4te"])
        self.assertTrue(self.logins[0].closed)

    def test_machine_already_signed_in_is_left_alone(self):
        status, detail = self.sign_in(FakeHost("stencil\nopenai-codex\n"), providers=["stencil"], output="",
                                      open_url=lambda url: self.fail("opened a browser"))
        self.assertEqual(status, "skipped")
        self.assertIn("already signed in", detail)
        self.assertEqual(self.logins, [])

    def test_refusal_at_the_provider_is_not_handed_to_the_machine(self):
        output = omp_output("https://auth.stencil.so/oauth/authorize", self.redirect)
        status, detail = self.sign_in(FakeHost(), providers=["stencil"], output=output,
                                      open_url=self.browser("error=access_denied&state=st4te"))
        self.assertEqual(status, "skipped")
        self.assertIn("did not approve", detail)
        self.assertEqual(self.logins[0].answers, [])

    def test_nobody_approving_stops_without_trying_the_rest(self):
        output = omp_output("https://auth.openai.com/oauth/authorize", self.redirect)
        status, detail = self.sign_in(FakeHost(), providers=["openai-codex", "stencil"], output=output,
                                      open_url=lambda url: True, wait=0.3)
        self.assertEqual(status, "skipped")
        self.assertIn("nobody approved", detail)
        self.assertIn("not tried: stencil", detail)
        self.assertEqual(len(self.logins), 1)

    def test_provider_that_shows_a_code_is_left_for_the_user(self):
        output = omp_output("https://claude.ai/oauth/authorize", "https://console.anthropic.com/oauth/code/callback")
        status, detail = self.sign_in(FakeHost(), providers=["anthropic"], output=output,
                                      open_url=lambda url: self.fail("opened a browser"))
        self.assertEqual(status, "skipped")
        self.assertIn("outcomes swarm sign-in vm anthropic", detail)

    def test_without_a_screen_nothing_is_started(self):
        status, detail = self.sign_in(FakeHost(), providers=["stencil"], output="", open_url=lambda url: True,
                                      has_screen=False)
        self.assertEqual(status, "skipped")
        self.assertIn("vm still needs stencil", detail)
        self.assertEqual(self.logins, [])


if __name__ == "__main__":
    unittest.main()
