"""Sign another machine in to the providers this computer uses.

Done the way wm3's Tether does it (`Tether.AgentLogin`): the other machine runs
omp's own `omp login`, this computer opens the provider's page, catches the
address the browser lands on and types it into that machine's prompt. Every
machine ends up with its own login and its own refresh token. Nothing is copied,
so two machines never fight over one refresh.
"""

from __future__ import annotations

import html
import http.server
import json
import os
import re
import shlex
import socket
import sqlite3
import subprocess
import tempfile
import threading
import time
import webbrowser
from pathlib import Path
from typing import Callable, List, Optional, Sequence, Tuple
from urllib.parse import parse_qs, urlsplit

from .remote import _PRELUDE, HostContext, Runner, Transport, _fields, _vars, run_local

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


def _omp_login_script(provider: str) -> str:
    return _PRELUDE + f'[ -n "$OMP" ] || exit 4\nexec "$OMP" login {provider}\n'


class SshLogin:
    """A sign-in command running on the other machine, over the user's ssh: by
    default `omp login PROVIDER` on a terminal of its own."""

    def __init__(self, transport: Transport, provider: str, *, script: Optional[str] = None, tty: bool = True) -> None:
        argv = ["ssh", "-tt" if tty else "-T", *transport.ssh_opts, transport.dest,  # type: ignore[attr-defined]
                "sh -c " + shlex.quote(script or _omp_login_script(provider))]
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


def open_in_browser(url: str) -> bool:
    """Open `url` in the user's browser, keeping the browser's own chatter out of the step's lines."""
    for argv in (["xdg-open", url], ["open", url]):
        try:
            subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            return True
        except OSError:
            continue
    return bool(webbrowser.open(url))


def notify(title: str, body: str) -> None:
    """A desktop notification, where there is a way to show one: the step's line is
    not on screen when an agent or the Outcomes pane runs this."""
    script = f"display notification {json.dumps(body)} with title {json.dumps(title)}"
    for argv in (["notify-send", "-t", "60000", title, body], ["osascript", "-e", script]):
        try:
            if subprocess.run(argv, timeout=5, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
                return
        except (OSError, subprocess.TimeoutExpired):
            continue


# What each provider's page is called, for the lines the user reads.
PROVIDER_NAMES = {"anthropic": "Claude", "openai-codex": "ChatGPT", "stencil": "Stencil"}


def sign_in_provider(
    transport: Transport,
    host: str,
    provider: str,
    *,
    start: Callable[[Transport, str], SshLogin] = SshLogin,
    open_url: Callable[[str], object] = open_in_browser,
    tell: Callable[[str, str], None] = notify,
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
        name = PROVIDER_NAMES.get(provider, provider)
        emit(f"sign-in: setting up {host}: approve {name} in the browser tab that just opened, so the agent there can use it")
        tell(f"Setting up {host}: approve {name}", f"A browser tab just opened. Approving signs {host} in to {name} with a login of its own.")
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
    open_url: Callable[[str], object] = open_in_browser,
    by_hand: Optional[Callable[[str], bool]] = None,
    tell: Callable[[str, str], None] = notify,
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
        outcome, note = sign_in_provider(transport, host, provider, start=start, open_url=open_url, tell=tell,
                                         emit=emit, wait=wait)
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
    return subprocess.call(["ssh", "-tt", *transport.ssh_opts, transport.dest,  # type: ignore[attr-defined]
                            "sh -c " + shlex.quote(_omp_login_script(provider))])


# -- GitHub ----------------------------------------------------------------------
#
# Work arrives on the other machine without GitHub, but its agent needs GitHub to
# push and open pull requests. Same rule as above: the machine signs in itself with
# `gh`, here only the approval happens, and no token is copied.

GITHUB_DEVICE_PAGE = "https://github.com/login/device"
_GH_CODE = re.compile(r"one-time code: ([A-Z0-9]{4}-[A-Z0-9]{4})")
_GH_VERSION = re.compile(r"gh version (\d+\.\d+\.\d+)")

_GH = r'''GH=""
for c in "$(command -v gh 2>/dev/null)" /opt/homebrew/bin/gh /usr/local/bin/gh "$HOME/.local/bin/gh"; do
  if [ -n "$c" ] && [ -f "$c" ] && [ -x "$c" ]; then GH="$c"; break; fi
done
'''
_GH_STATE = _GH + r'''if [ -z "$GH" ]; then echo "gh missing"
elif "$GH" auth status --hostname github.com >/dev/null 2>&1; then echo "gh signed-in"
else echo "gh signed-out"; fi
'''
# Installs the release this computer runs into ~/.local/bin, checked against the
# release's own checksum list. No sudo.
_GH_INSTALL = r'''case "$(uname -s)" in Linux) o=linux; ext=tar.gz ;; Darwin) o=macOS; ext=zip ;; *) echo "no gh build for $(uname -s)" >&2; exit 5 ;; esac
case "$(uname -m)" in x86_64|amd64) a=amd64 ;; arm64|aarch64) a=arm64 ;; *) echo "no gh build for $(uname -m)" >&2; exit 5 ;; esac
name="gh_${V}_${o}_${a}"; base="https://github.com/cli/cli/releases/download/v${V}"
tmp=$(mktemp -d) && cd "$tmp" || exit 1
trap 'rm -rf "$tmp"' EXIT
curl -fsSL -o "$name.$ext" "$base/$name.$ext" && curl -fsSL -o sums "$base/gh_${V}_checksums.txt" || { echo "could not download gh $V" >&2; exit 6; }
want=$(grep " $name.$ext\$" sums | cut -d" " -f1)
got=$( (sha256sum "$name.$ext" 2>/dev/null || shasum -a 256 "$name.$ext") | cut -d" " -f1)
[ -n "$want" ] && [ "$want" = "$got" ] || { echo "gh $V did not match its checksum" >&2; exit 7; }
if [ "$ext" = zip ]; then unzip -q "$name.$ext"; else tar -xzf "$name.$ext"; fi || exit 1
mkdir -p "$HOME/.local/bin" && install -m 755 "$name/bin/gh" "$HOME/.local/bin/gh" || exit 1
echo "installed"
'''
_GH_LOGIN = _GH + 'exec "$GH" auth login --hostname github.com --git-protocol https --web\n'
# Without a terminal the sign-in outlives the connection that started it, waiting for
# a code nobody will type.
_GH_STOP = 'pkill -f "auth login --hostname github.com --git-protocol https --web" 2>/dev/null; true\n'
_GH_SETUP_GIT = _GH + '"$GH" auth setup-git --hostname github.com\n'


def gh_login(transport: Transport) -> SshLogin:
    """`gh auth login --web` on the other machine. Without a terminal it prints its
    one-time code and waits for the approval; it asks nothing."""
    return SshLogin(transport, "", script=_GH_LOGIN, tty=False)


def copy_to_clipboard(text: str) -> bool:
    for argv in (["wl-copy"], ["pbcopy"], ["xclip", "-selection", "clipboard"]):
        try:
            if subprocess.run(argv, input=text.encode(), timeout=5).returncode == 0:
                return True
        except (OSError, subprocess.TimeoutExpired):
            continue
    return False


# GitHub's own page only asks for a code. This page comes first and says which
# machine is asking, why, and what the code is.
_CODE_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Setting up {host}: GitHub</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ margin: 0; font: 17px/1.5 system-ui, sans-serif; background: Canvas; color: CanvasText; }}
  main {{ max-width: 34rem; margin: 12vh auto; padding: 0 1.5rem; }}
  .step {{ margin: 0; opacity: .65; }}
  h1 {{ margin: .2rem 0 1rem; font-size: 1.7rem; line-height: 1.2; }}
  .code {{ margin: .4rem 0 1.4rem; font: 600 2.6rem/1.2 ui-monospace, monospace; letter-spacing: .08em; user-select: all; }}
  a.go {{ display: inline-block; padding: .7rem 1.2rem; border-radius: .5rem; background: #1f6feb; color: #fff;
          text-decoration: none; font-weight: 600; }}
  .small {{ margin-top: 2rem; font-size: .9rem; opacity: .65; }}
</style></head><body><main>
<p class="step">Setting up {host}</p>
<h1>Let {host} use GitHub</h1>
<p>{host} is signing in to GitHub by itself, so the agent there can push and open pull requests.
Nothing is copied from this computer.</p>
<p>GitHub will ask for this code{copied}:</p>
<p class="code">{code}</p>
<p><a class="go" href="{url}">Open GitHub and enter the code</a></p>
<p class="small">The code works for 15 minutes. You can remove this sign-in at any time on GitHub,
under Settings, Applications, Authorized OAuth Apps.</p>
</main></body></html>
"""


def code_page(host: str, code: str, copied: bool) -> str:
    return _CODE_PAGE.format(host=html.escape(host), code=html.escape(code), url=GITHUB_DEVICE_PAGE,
                             copied=" (it is already on your clipboard)" if copied else "")


def github_sign_in(
    transport: Transport,
    ctx: HostContext,
    *,
    runner: Runner = run_local,
    start: Callable[[Transport], SshLogin] = gh_login,
    open_url: Callable[[str], object] = open_in_browser,
    copy: Callable[[str], bool] = copy_to_clipboard,
    tell: Callable[[str, str], None] = notify,
    emit: Callable[[str], None] = print,
    wait: float = 300.0,
    has_screen: Optional[bool] = None,
) -> Tuple[str, str]:
    """The `github` step: when this computer is signed in to GitHub and the host is
    not, the host signs in itself with `gh` (installed first if missing) and you type
    its one-time code on GitHub's page here. Never fails the run."""
    host = ctx.host
    if not runner(["gh", "auth", "status", "--hostname", "github.com"], 20).ok:
        return "skipped", "this computer is not signed in to GitHub with gh, so there is nothing to repeat there"
    state = transport.run(_GH_STATE, timeout=30)
    if not state.ok:
        return "skipped", f"warning: could not look for GitHub on {host} ({state.error})"
    gh = _fields(state.stdout).get("gh", "")
    if gh == "signed-in":
        return "skipped", f"{host} is already signed in to GitHub"
    if has_screen is None:
        has_screen = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")) or os.uname().sysname == "Darwin"
    if not has_screen:
        return "skipped", f"warning: {host} is not signed in to GitHub; run `outcomes swarm sign-in {host}` where you have a browser"
    if gh == "missing":
        version = _GH_VERSION.search(runner(["gh", "--version"], 20).stdout)
        if not version:
            return "skipped", f"warning: {host} has no gh and this computer's gh version could not be read"
        installed = transport.run(_vars(V=version.group(1)) + _GH_INSTALL, timeout=300)
        if not installed.ok:
            return "skipped", f"warning: could not install gh on {host} ({installed.error})"
    login = start(transport)
    try:
        deadline = time.monotonic() + 30
        code = None
        while code is None and time.monotonic() < deadline and login.running():
            code = _GH_CODE.search(_ANSI.sub("", login.output()))
            if code is None:
                time.sleep(0.2)
        if code is None:
            said = _ANSI.sub("", login.output()).strip().splitlines()
            return "skipped", f"warning: gh on {host} did not offer a sign-in code ({said[-1] if said else 'it said nothing'})"
        on_clipboard = copy(code.group(1))
        copied = " (it is on your clipboard)" if on_clipboard else ""
        emit(f"github: setting up {host}: enter the code {code.group(1)}{copied} on GitHub, from the browser tab that "
             f"just opened, so the agent there can push")
        tell(f"Setting up {host}: GitHub code {code.group(1)}", f"A browser tab just opened. Enter the code{copied} on GitHub to let {host} push.")
        with tempfile.TemporaryDirectory(prefix="outcomes-github-") as folder:
            page = Path(folder) / "github-code.html"
            page.write_text(code_page(host, code.group(1), on_clipboard), encoding="utf-8")
            if not open_url(page.as_uri()):
                emit(f"github: no browser opened; open {GITHUB_DEVICE_PAGE} yourself")
            result = login.wait(wait)
        if result is None:
            transport.run(_GH_STOP, timeout=30)
            return "skipped", f"warning: nobody entered the code within {int(wait)}s; {host} is not signed in to GitHub"
        if result != 0:
            return "skipped", f"warning: GitHub did not sign {host} in"
    finally:
        login.close()
    git = transport.run(_GH_SETUP_GIT, timeout=30)
    if not git.ok:
        return "done", f"warning: {host} signed in to GitHub, but git there was not set up to use it ({git.error})"
    return "done", f"{host} signed in to GitHub with a login of its own; git there uses it"
