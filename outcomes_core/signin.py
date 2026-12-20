"""Sign another machine in to the providers this computer uses.

Done the way wm3's Tether does it (`Tether.AgentLogin`): the other machine runs
omp's own `omp login`, this computer opens the provider's page, catches the
address the browser lands on and types it into that machine's prompt. Every
machine ends up with its own login and its own refresh token. Nothing is copied,
so two machines never fight over one refresh.
"""

from __future__ import annotations

import http.server
import os
import re
import shlex
import socket
import sqlite3
import subprocess
import threading
import time
import webbrowser
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple
from urllib.parse import parse_qs, urlsplit

from .remote import _PRELUDE, HostContext, Transport

OMP_AGENT_DB = Path.home() / ".omp" / "agent" / "agent.db"

# Where each provider's sign-in page lives. A link from the other machine is only
# opened when it is exactly one of these; anything else is refused.
AUTH_PAGES = {
    "anthropic": "https://claude.ai/oauth/authorize",
    "openai-codex": "https://auth.openai.com/oauth/authorize",
    "stencil": "https://auth.stencil.so/oauth/authorize",
}
_LINK_MARKER = "Open this URL in your browser:"
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_PRINTABLE = re.compile(r"\A[!-~]+\Z")
_PROVIDER = re.compile(r"\A[a-z0-9][a-z0-9-]*\Z")

_HOST_PROVIDERS = _PRELUDE + r'''[ -n "$OMP" ] || { echo "omp is not installed" >&2; exit 4; }
python3 - <<'PY'
import os, sqlite3
db = os.path.expanduser("~/.omp/agent/agent.db")
if os.path.exists(db):
    try:
        conn = sqlite3.connect("file:" + db + "?mode=ro", uri=True)
        for (name,) in conn.execute("SELECT DISTINCT provider FROM auth_credentials WHERE disabled_cause IS NULL"):
            print(name)
    except sqlite3.Error:
        pass
PY
'''


def providers_in(db: Path) -> List[str]:
    """Names of the providers omp is signed in to, read from its store. Names only."""
    if not db.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            rows = conn.execute("SELECT DISTINCT provider FROM auth_credentials WHERE disabled_cause IS NULL").fetchall()
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return sorted(str(r[0]) for r in rows)


def login_link(provider: str, output: str) -> Optional[str]:
    """The provider link `omp login` printed, or None when it is not one we trust."""
    text = _ANSI.sub("", output).replace("\r", "")
    _, found, tail = text.partition(_LINK_MARKER)
    if not found or "\n" not in tail.lstrip("\n"):
        return None
    url = tail.lstrip("\n").split("\n", 1)[0].strip()
    if not _PRINTABLE.match(url) or "#" in url:
        return None
    page, _, query = url.partition("?")
    args = parse_qs(query)
    if page != AUTH_PAGES.get(provider) or len(args.get("redirect_uri", [])) != 1 or len(args.get("state", [])) != 1:
        return None
    return url


def callback_address(url: str) -> Optional[Tuple[str, int, str]]:
    """Where the provider sends the browser back to when that is this computer's own
    loopback address (host, port, path); None when the provider shows a code instead."""
    redirect = urlsplit(parse_qs(urlsplit(url).query)["redirect_uri"][0])
    if redirect.scheme != "http" or redirect.hostname not in ("127.0.0.1", "localhost") or not redirect.port:
        return None
    return redirect.hostname, redirect.port, redirect.path or "/"


def answer_matches(url: str, answer: str) -> bool:
    """True when `answer` is the address this sign-in's provider page redirects to,
    carrying a code for the same attempt and no error."""
    if not (0 < len(answer) <= 4095) or not _PRINTABLE.match(answer) or "#" in answer:
        return False
    asked = parse_qs(urlsplit(url).query)
    base, _, query = answer.partition("?")
    got = parse_qs(query)
    code = got.get("code", [])
    return (
        base == asked["redirect_uri"][0]
        and len(code) == 1 and code[0] != ""
        and got.get("state") == asked["state"]
        and "error" not in got
    )


class _Catcher:
    """Listens where the provider sends the browser back and keeps the address it asked for."""

    def __init__(self, host: str, port: int, path: str) -> None:
        self.address: Optional[str] = None
        self._landed = threading.Event()
        base = f"http://{host}:{port}{path}"
        catcher = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 (http.server's name)
                got_path, _, query = self.path.partition("?")
                if got_path != path or not query:
                    self.send_error(404)
                    return
                catcher.address = f"{base}?{query}"
                body = b"<!doctype html><title>Signing in</title><p>Done here. You can close this tab.</p>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                catcher._landed.set()

            def log_message(self, *args: object) -> None:
                pass

        self._servers = [http.server.HTTPServer(("127.0.0.1", port), Handler)]
        if host == "localhost":
            try:
                v6 = type("V6", (http.server.HTTPServer,), {"address_family": socket.AF_INET6})
                self._servers.append(v6(("::1", port), Handler))
            except OSError:
                pass
        for server in self._servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()

    def wait(self, seconds: float) -> Optional[str]:
        self._landed.wait(seconds)
        return self.address

    def close(self) -> None:
        for server in self._servers:
            server.shutdown()
            server.server_close()


class SshLogin:
    """`omp login PROVIDER` running on the other machine, over the user's ssh."""

    def __init__(self, transport: Transport, provider: str) -> None:
        script = _PRELUDE + f'[ -n "$OMP" ] || exit 4\nexec "$OMP" login {provider}\n'
        argv = ["ssh", "-tt", *transport.ssh_opts, transport.dest, "sh -c " + shlex.quote(script)]  # type: ignore[attr-defined]
        self._proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self._output = bytearray()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self._proc.stdout is not None
        while True:
            chunk = os.read(self._proc.stdout.fileno(), 4096)
            if not chunk:
                return
            self._output += chunk

    def output(self) -> str:
        return bytes(self._output).decode(errors="replace")

    def running(self) -> bool:
        return self._proc.poll() is None

    def answer(self, text: str) -> None:
        assert self._proc.stdin is not None
        self._proc.stdin.write(text.encode() + b"\r")
        self._proc.stdin.flush()

    def wait(self, seconds: float) -> Optional[int]:
        try:
            return self._proc.wait(seconds)
        except subprocess.TimeoutExpired:
            return None

    def close(self) -> None:
        if self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(5)
            except subprocess.TimeoutExpired:
                self._proc.kill()


def sign_in_provider(
    transport: Transport,
    host: str,
    provider: str,
    *,
    start: Callable[[Transport, str], SshLogin] = SshLogin,
    open_url: Callable[[str], object] = webbrowser.open,
    emit: Callable[[str], None] = print,
    wait: float = 120.0,
) -> Tuple[str, str]:
    """Sign `host` in to one provider. Returns what happened and a line about it:
    `done`, `code` (its page shows a code to type in), `unapproved` (nobody approved
    in time) or `failed`."""
    if not _PROVIDER.match(provider) or provider not in AUTH_PAGES:
        return "failed", f"{provider}: sign in on {host} yourself (omp login {provider})"
    login = start(transport, provider)
    catcher: Optional[_Catcher] = None
    try:
        deadline = time.monotonic() + 30
        url = None
        while url is None and time.monotonic() < deadline and login.running():
            url = login_link(provider, login.output())
            if url is None:
                time.sleep(0.2)
        if url is None:
            return "failed", f"{provider}: {host} did not offer a sign-in link"
        target = callback_address(url)
        if target is None:
            return "code", (f"{provider}: its page shows a code to type in, so finish it yourself with "
                            f"`outcomes swarm sign-in {host} {provider}`")
        try:
            catcher = _Catcher(*target)
        except OSError:
            return "failed", f"{provider}: another sign-in is using port {target[1]} on this computer; try again when it is done"
        emit(f"sign-in: approve {provider} for {host} in the browser tab that just opened")
        if not open_url(url):
            emit(f"sign-in: no browser opened; open this link yourself: {url}")
        address = catcher.wait(wait)
        if address is None:
            return "unapproved", f"{provider}: nobody approved within {int(wait)}s"
        if not answer_matches(url, address):
            return "failed", f"{provider}: the provider did not approve the sign-in"
        login.answer(address)
        if login.wait(60) != 0:
            return "failed", f"{provider}: {host} did not accept the sign-in"
        return "done", provider
    finally:
        if catcher is not None:
            catcher.close()
        login.close()


def sign_in_host(
    transport: Transport,
    ctx: HostContext,
    *,
    providers: Sequence[str] = (),
    local_db: Optional[Path] = None,
    start: Callable[[Transport, str], SshLogin] = SshLogin,
    open_url: Callable[[str], object] = webbrowser.open,
    by_hand: Optional[Callable[[str], bool]] = None,
    emit: Callable[[str], None] = print,
    wait: float = 120.0,
    has_screen: Optional[bool] = None,
) -> Tuple[str, str]:
    """The `sign-in` step: sign the host in to every provider this computer uses and
    the host does not, each with a login of its own. `by_hand(provider)` finishes a
    provider whose page shows a code, when someone is at the terminal. Never fails the
    run: what could not be done comes back as a warning."""
    host = ctx.host
    mine = list(providers) or providers_in(local_db or OMP_AGENT_DB)
    if not mine:
        return "skipped", "this computer has no omp sign-ins to repeat there"
    listed = transport.run(_HOST_PROVIDERS, timeout=30)
    if not listed.ok:
        return "skipped", f"warning: could not read {host}'s sign-ins ({listed.error})"
    theirs = set(listed.stdout.split())
    missing = [p for p in mine if p not in theirs]
    if not missing:
        return "skipped", f"{host} is already signed in ({', '.join(mine)})"
    if has_screen is None:
        has_screen = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) or os.uname().sysname == "Darwin"
    if not has_screen:
        return "skipped", (f"warning: {host} still needs {', '.join(missing)}; run `outcomes swarm sign-in {host}` "
                           "where you have a browser")
    done: List[str] = []
    notes: List[str] = []
    for index, provider in enumerate(missing):
        outcome, note = sign_in_provider(transport, host, provider, start=start, open_url=open_url, emit=emit, wait=wait)
        if outcome == "code" and by_hand is not None and by_hand(provider):
            outcome = "done"
        if outcome == "done":
            done.append(provider)
            continue
        notes.append(note)
        if outcome == "unapproved":
            if missing[index + 1:]:
                notes.append(f"not tried: {', '.join(missing[index + 1:])}")
            break
    if done and not notes:
        return "done", f"{host} signed in to {', '.join(done)} with logins of its own"
    signed = f"{host} signed in to {', '.join(done)}; " if done else ""
    return ("done" if done else "skipped"), f"warning: {signed}{'; '.join(notes)}"


def sign_in_by_hand(transport: Transport, provider: str) -> int:
    """Run `omp login PROVIDER` on the host in this terminal, for providers whose page
    shows a code to type in. Returns omp's exit code."""
    script = _PRELUDE + f'[ -n "$OMP" ] || exit 4\nexec "$OMP" login {provider}\n'
    return subprocess.call(["ssh", "-tt", *transport.ssh_opts, transport.dest, "sh -c " + shlex.quote(script)])  # type: ignore[attr-defined]
