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
from outcomes_core.signin import GITHUB_DEVICE_PAGE, answer_matches, github_sign_in, login_link, sign_in_host  # noqa: E402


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
                            open_url=open_url, tell=lambda title, body: self.lines.append(title),
                            emit=self.lines.append, wait=wait, has_screen=has_screen)

    def test_approving_in_the_browser_signs_the_machine_in_with_its_own_login(self):
        output = omp_output("https://auth.stencil.so/oauth/authorize", self.redirect)
        status, detail = self.sign_in(FakeHost(), providers=["stencil"], output=output,
                                      open_url=self.browser("code=c0de&state=st4te"))
        self.assertEqual((status, detail), ("done", "vm signed in to stencil with logins of its own"))
        self.assertIn("setting up vm: approve Stencil", self.lines[0])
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


class GhHost:
    """A machine whose gh is `missing`, `signed-out` or `signed-in`; keeps the scripts it was sent."""

    def __init__(self, gh: str) -> None:
        self.gh = gh
        self.scripts: List[str] = []

    def run(self, script: str, timeout: float = 60) -> RunResult:
        self.scripts.append(script)
        if "auth status" in script:
            return RunResult(0, f"gh {self.gh}\n")
        return RunResult(0, "ok\n")


class GithubSignInTests(unittest.TestCase):
    def setUp(self):
        self.lines: List[str] = []
        self.opened: List[str] = []
        self.copied: List[str] = []
        self.login = GhLogin(0)

    def here(self, signed_in: bool = True):
        def runner(argv, timeout):
            if list(argv[1:3]) == ["auth", "status"]:
                return RunResult(0 if signed_in else 1, "")
            return RunResult(0, "gh version 2.106.1 (2026-12-03)\n")
        return runner

    def browser(self, url: str) -> bool:
        """Keeps what the opened page says: the page is gone once the step ends."""
        with urllib.request.urlopen(url) as page:
            self.opened.append(page.read().decode())
        return True

    def sign_in(self, host: GhHost, **kwargs):
        return github_sign_in(
            host, HostContext(host="vm"), runner=kwargs.pop("runner", self.here()), start=lambda transport: self.login,
            open_url=self.browser, copy=lambda text: self.copied.append(text) or True,
            tell=lambda title, body: self.lines.append(title), emit=self.lines.append, wait=1.0, has_screen=True, **kwargs,
        )

    def test_the_machine_signs_in_itself_and_the_code_is_typed_here(self):
        host = GhHost("signed-out")
        status, detail = self.sign_in(host)
        self.assertEqual(status, "done", detail)
        self.assertEqual(self.copied, ["AB12-CD34"])
        # The tab that opens says which machine asks, why, the code, and leads on to GitHub.
        page = self.opened[0]
        for said in ("Setting up vm", "push and open pull requests", "AB12-CD34", "already on your clipboard",
                     f'href="{GITHUB_DEVICE_PAGE}"'):
            self.assertIn(said, page)
        self.assertIn("setting up vm: enter the code AB12-CD34", self.lines[0])
        self.assertTrue(any("auth setup-git" in s for s in host.scripts))
        self.assertFalse(any("releases/download" in s for s in host.scripts))
        self.assertTrue(self.login.closed)

    def test_gh_is_installed_first_when_the_machine_has_none(self):
        host = GhHost("missing")
        status, detail = self.sign_in(host)
        self.assertEqual(status, "done", detail)
        install = next(s for s in host.scripts if "releases/download" in s)
        self.assertTrue(install.startswith("V=2.106.1\n"))

    def test_machine_already_signed_in_is_left_alone(self):
        status, detail = self.sign_in(GhHost("signed-in"))
        self.assertEqual((status, self.opened), ("skipped", []))
        self.assertIn("already signed in", detail)

    def test_nothing_happens_when_this_computer_has_no_github_login(self):
        host = GhHost("signed-out")
        status, _ = self.sign_in(host, runner=self.here(signed_in=False))
        self.assertEqual((status, host.scripts), ("skipped", []))

    def test_nobody_typing_the_code_is_a_warning(self):
        self.login = GhLogin(None)
        host = GhHost("signed-out")
        status, detail = self.sign_in(host)
        self.assertEqual(status, "skipped")
        self.assertIn("nobody entered the code", detail)
        self.assertFalse(any("auth setup-git" in s for s in host.scripts))
        self.assertTrue(host.scripts[-1].startswith("pkill "), "the machine's waiting sign-in is stopped")
        self.assertTrue(self.login.closed)


if __name__ == "__main__":
    unittest.main()
