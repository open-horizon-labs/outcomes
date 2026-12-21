"""Sign another machine in to what this computer uses: the providers omp talks to, and GitHub.

Done the way wm3's Tether does it (`Tether.AgentLogin`): the other machine runs
its own sign-in (`omp login`, `gh auth login`) and a person approves it at a
link. Nothing is copied, so every machine has a login and a refresh token of its
own and no two machines fight over one refresh.

Nothing here opens a browser, shows a notification or touches a clipboard: that
would assume a desktop this may not be running on. A sign-in that needs a person
is an `Ask` (what for, the link, sometimes a code). Whoever runs this passes it
on: an agent in its reply, a terminal as a line. The link works in any browser
on any device.
"""

from __future__ import annotations

import base64
import http.server
import json
import os
import re
import shlex
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qs, urlsplit

from .remote import _PRELUDE, HostContext, Runner, Transport, _fields, _vars, run_local

OMP_AGENT_DB = Path.home() / ".omp" / "agent" / "agent.db"
GITHUB = "github"
GITHUB_DEVICE_PAGE = "https://github.com/login/device"

# Where each provider's sign-in page lives. A link from the other machine is only
# passed on when it is exactly one of these; anything else is refused.
AUTH_PAGES = {
    "anthropic": "https://claude.ai/oauth/authorize",
    "openai-codex": "https://auth.openai.com/oauth/authorize",
    "stencil": "https://auth.stencil.so/oauth/authorize",
}
# `omp login` gives up on its own 300 seconds after it made its link (measured), and
# an approval is only good for the attempt that made the link. So a provider ask is
# worth exactly this long; GitHub's code lasts 15 minutes.
PROVIDER_WAIT = 290.0
GITHUB_WAIT = 840.0
# What each sign-in is called in the lines a person reads.
NAMES = {"anthropic": "Claude", "openai-codex": "ChatGPT", "stencil": "Stencil", GITHUB: "GitHub"}
_LINK_MARKER = "Open this URL in your browser:"
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_PRINTABLE = re.compile(r"\A[!-~]+\Z")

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


@dataclass
class Ask:
    """One thing a person has to do for a machine to be signed in."""

    id: str  # a provider id, or "github"
    host: str
    open: str  # the link to open, in any browser
    code: str = ""  # typed at the link (GitHub)
    paste: str = ""  # what to give back when the link's last page cannot reach this computer

    def line(self) -> str:
        name = NAMES.get(self.id, self.id)
        if self.code:
            return f"let {self.host} use {name}: open {self.open} and enter the code {self.code}"
        text = f"sign {self.host} in to {name}: open {self.open} and approve within 5 minutes"
        if self.paste:
            text += (f". If you end on {self.paste}, give it back with: "
                     f"outcomes swarm sign-in {self.host} --answer {self.id}=WHAT_YOU_GOT")
        return text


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
    """Where the provider sends the browser back to when that is a loopback address
    (host, port, path); None when the provider shows a code instead."""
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


def same_attempt(url: str, answer: str) -> bool:
    """True when `answer` carries this sign-in's own `state`. A browser tab left over
    from an earlier attempt reloads its old address as soon as something listens
    there again; that is not an answer to this one."""
    asked = parse_qs(urlsplit(url).query).get("state")
    return bool(asked) and parse_qs(answer.partition("?")[2]).get("state") == asked


class _Catcher:
    """Listens where the provider sends the browser back and keeps the address it
    asked for. It catches the answer when the person's browser is on this computer;
    from any other device the browser cannot reach it and they give the address back."""

    def __init__(self, host: str, port: int, path: str) -> None:
        self.address: Optional[str] = None
        base = f"http://{host}:{port}{path}"
        catcher = self

        class Handler(http.server.BaseHTTPRequestHandler):
            # A browser opens spare connections and sends nothing on them. Each gets
            # its own thread and is dropped after a few idle seconds, so it can
            # neither delay the real request nor keep `close` from returning.
            timeout = 5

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

            def log_message(self, *args: object) -> None:
                pass

        server = type("Server", (http.server.ThreadingHTTPServer,), {"daemon_threads": True})
        self._servers = [server(("127.0.0.1", port), Handler)]
        if host == "localhost":
            try:
                v6 = type("V6", (server,), {"address_family": socket.AF_INET6})
                self._servers.append(v6(("::1", port), Handler))
            except OSError:
                pass
        for server in self._servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()

    def close(self) -> None:
        for server in self._servers:
            server.shutdown()
            server.server_close()


def _omp_login_script(provider: str) -> str:
    return _PRELUDE + f'[ -n "$OMP" ] || exit 4\nexec "$OMP" login {shlex.quote(provider)}\n'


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


def _last_line(output: str) -> str:
    said = _ANSI.sub("", output).strip().splitlines()
    return said[-1].strip() if said else "it said nothing"


def sign_in_provider(
    transport: Transport,
    host: str,
    provider: str,
    *,
    announce: Callable[[Ask], None],
    pasted: Callable[[], Optional[str]] = lambda: None,
    start: Callable[[Transport, str], SshLogin] = SshLogin,
    wait: float = PROVIDER_WAIT,
) -> Tuple[str, str]:
    """Sign `host` in to one provider with `omp login` there. `announce` gets the ask
    once there is a link; `pasted` returns what the person gave back, if anything.
    Returns what happened and a line about it: `done`, `unanswered` or `failed`."""
    name = NAMES.get(provider, provider)
    if provider not in AUTH_PAGES:
        return "failed", f"{name}: sign in on {host} yourself (omp login {provider})"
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
            return "failed", f"{name}: {host} did not offer a sign-in link ({_last_line(login.output())})"
        target = callback_address(url)
        if target is None:
            ask = Ask(provider, host, url, paste="a page showing a code")
        else:
            try:
                catcher = _Catcher(*target)
            except OSError:
                return "failed", f"{name}: another sign-in is using port {target[1]} on this computer; try again when it is done"
            ask = Ask(provider, host, url, paste="a page that does not load")
        announce(ask)
        deadline = time.monotonic() + wait
        answer = None
        while answer is None and time.monotonic() < deadline and login.running():
            answer = (catcher.address if catcher else None) or pasted()
            if answer is not None and target is not None and not same_attempt(url, answer.strip()):
                if catcher is not None:
                    catcher.address = None
                answer = None
            if answer is None:
                time.sleep(0.3)
        if answer is None and not login.running():
            return "failed", f"{name}: the sign-in on {host} stopped before anyone approved ({_last_line(login.output())})"
        if answer is None:
            return "unanswered", f"{name}: nobody approved within {int(wait)}s"
        answer = answer.strip()
        if target is not None and not answer_matches(url, answer):
            return "failed", f"{name}: the provider did not approve the sign-in"
        if target is None and not (0 < len(answer) <= 4095 and _PRINTABLE.match(answer)):
            return "failed", f"{name}: that is not a code the provider shows"
        login.answer(answer)
        if login.wait(60) != 0:
            return "failed", f"{name}: {host} did not accept the sign-in"
        return "done", name
    finally:
        if catcher is not None:
            catcher.close()
        login.close()


# -- GitHub ----------------------------------------------------------------------
#
# Work arrives on the other machine without GitHub, but its agent needs GitHub to
# push and open pull requests. Same rule: the machine signs in itself with `gh`, a
# person enters its one-time code on GitHub's page, and no token is copied.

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


def github_sign_in(
    transport: Transport,
    host: str,
    *,
    announce: Callable[[Ask], None],
    runner: Runner = run_local,
    start: Callable[[Transport], SshLogin] = gh_login,
    wait: float = GITHUB_WAIT,
) -> Tuple[str, str]:
    """Sign `host` in to GitHub with `gh` there (installed first if missing), then
    point git there at it. Returns `done`, `unanswered` or `failed` and a line."""
    state = transport.run(_GH_STATE, timeout=30)
    if not state.ok:
        return "failed", f"GitHub: could not look for gh on {host} ({state.error})"
    if _fields(state.stdout).get("gh") == "missing":
        version = _GH_VERSION.search(runner(["gh", "--version"], 20).stdout)
        if not version:
            return "failed", f"GitHub: {host} has no gh and this computer's gh version could not be read"
        installed = transport.run(_vars(V=version.group(1)) + _GH_INSTALL, timeout=300)
        if not installed.ok:
            return "failed", f"GitHub: could not install gh on {host} ({installed.error})"
    login = start(transport)
    try:
        deadline = time.monotonic() + 30
        code = None
        while code is None and time.monotonic() < deadline and login.running():
            code = _GH_CODE.search(_ANSI.sub("", login.output()))
            if code is None:
                time.sleep(0.2)
        if code is None:
            return "failed", f"GitHub: gh on {host} did not offer a code ({_last_line(login.output())})"
        announce(Ask(GITHUB, host, GITHUB_DEVICE_PAGE, code=code.group(1)))
        result = login.wait(wait)
        if result is None:
            transport.run(_GH_STOP, timeout=30)
            return "unanswered", f"GitHub: nobody entered the code within {int(wait)}s"
        if result != 0:
            return "failed", f"GitHub: it did not sign {host} in ({_last_line(login.output())})"
    finally:
        login.close()
    git = transport.run(_GH_SETUP_GIT, timeout=30)
    if not git.ok:
        return "done", f"GitHub (git there was not set up to use it: {git.error})"
    return "done", "GitHub"


# -- What a machine lacks, and signing it in to all of it -------------------------


def needed_sign_ins(
    transport: Transport,
    ctx: HostContext,
    *,
    runner: Runner = run_local,
    providers: Sequence[str] = (),
    local_db: Optional[Path] = None,
) -> Tuple[List[str], str]:
    """What this computer is signed in to and the host is not: provider ids, then
    `github`. With it, a line saying what the host already has or why nothing can be
    done. Starts nothing."""
    host = ctx.host
    wanted = list(providers) or providers_in(local_db or OMP_AGENT_DB)
    if not providers and runner(["gh", "auth", "status", "--hostname", "github.com"], 20).ok:
        wanted.append(GITHUB)
    if not wanted:
        return [], "this computer has no sign-ins to repeat there"
    needed: List[str] = []
    mine = [p for p in wanted if p != GITHUB]
    if mine:
        listed = transport.run(_HOST_PROVIDERS, timeout=30)
        if not listed.ok:
            return [], f"warning: could not read {host}'s sign-ins ({listed.error})"
        theirs = set(listed.stdout.split())
        needed += [p for p in mine if p not in theirs]
    if GITHUB in wanted:
        state = transport.run(_GH_STATE, timeout=30)
        if not state.ok:
            return [], f"warning: could not look for GitHub on {host} ({state.error})"
        if _fields(state.stdout).get("gh") != "signed-in":
            needed.append(GITHUB)
    have = ", ".join(NAMES.get(p, p) for p in wanted if p not in needed)
    return needed, f"{host} is already signed in to {have}" if have else f"{host} is signed in to none of them yet"


def run_sign_ins(
    transport: Transport,
    ctx: HostContext,
    targets: Sequence[str],
    *,
    announce: Callable[[Ask], None],
    pasted: Callable[[str], Optional[str]] = lambda target: None,
    finished: Callable[[str, str, str], None] = lambda target, outcome, line: None,
    runner: Runner = run_local,
    start_omp: Callable[[Transport, str], SshLogin] = SshLogin,
    start_gh: Callable[[Transport], SshLogin] = gh_login,
    wait: Optional[float] = None,
    stagger: float = 1.0,
) -> Dict[str, Tuple[str, str]]:
    """Sign the host in to every target at once, so a person gets all the asks
    together. `finished` hears each one as it ends. Returns target -> (outcome, line)."""
    results: Dict[str, Tuple[str, str]] = {}

    def one(target: str) -> None:
        try:
            if target == GITHUB:
                result = github_sign_in(transport, ctx.host, announce=announce, runner=runner, start=start_gh,
                                        wait=wait or GITHUB_WAIT)
            else:
                result = sign_in_provider(transport, ctx.host, target, announce=announce,
                                          pasted=lambda: pasted(target), start=start_omp, wait=wait or PROVIDER_WAIT)
        except Exception as exc:  # one sign-in must not take the others down
            result = ("failed", f"{NAMES.get(target, target)}: {exc}")
        results[target] = result
        finished(target, *result)

    threads = []
    for target in targets:
        thread = threading.Thread(target=one, args=(target,), daemon=True)
        thread.start()
        threads.append(thread)
        time.sleep(stagger)  # ssh agents refuse a burst of connections
    for thread in threads:
        thread.join()
    return results


def summary(host: str, results: Dict[str, Tuple[str, str]]) -> Tuple[str, str]:
    """One step line for a set of finished sign-ins. Never `failed`: a machine that
    could not be signed in still works, its agent asks there instead."""
    done = sorted(line for outcome, line in results.values() if outcome == "done")
    rest = sorted(line for outcome, line in results.values() if outcome != "done")
    signed = f"{host} signed in to {', '.join(done)} with logins of its own" if done else ""
    if not rest:
        return "done", signed
    return ("done" if done else "skipped"), "warning: " + "; ".join(([signed] if signed else []) + rest)


# -- Sign-ins that outlive the command that began them -----------------------------


class SignInState:
    """The sign-ins under way for one host, kept in a folder so the command that
    begins them can return at once and a later one can pass on answers and read how
    they ended: `needed.json`, `events.jsonl` (an ask or a result per line),
    `answers/ID`, `pid`."""

    def __init__(self, root: Path, host: str) -> None:
        self.host = host
        self.dir = root / re.sub(r"[^A-Za-z0-9._-]", "_", host)
        self._lock = threading.Lock()

    # written by the one that begins
    def begin(self, needed: Sequence[str]) -> None:
        self.clear()
        (self.dir / "answers").mkdir(parents=True)
        (self.dir / "needed.json").write_text(json.dumps(list(needed)), encoding="utf-8")

    def set_pid(self, pid: int) -> None:
        (self.dir / "pid").write_text(str(pid), encoding="utf-8")

    def answer(self, target: str, text: str) -> None:
        path = self.dir / "answers" / target
        path.write_text(text.strip(), encoding="utf-8")
        path.chmod(0o600)

    def clear(self) -> None:
        if self.dir.exists():
            for path in sorted(self.dir.rglob("*"), reverse=True):
                path.rmdir() if path.is_dir() else path.unlink()
            self.dir.rmdir()

    # written by the one that runs them
    def _event(self, record: Dict[str, object]) -> None:
        with self._lock, (self.dir / "events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")

    def announce(self, ask: Ask) -> None:
        self._event({"ask": asdict(ask)})

    def finished(self, target: str, outcome: str, line: str) -> None:
        self._event({"result": [target, outcome, line]})

    def pasted(self, target: str) -> Optional[str]:
        path = self.dir / "answers" / target
        return path.read_text(encoding="utf-8") if path.is_file() else None

    # read by anyone
    def needed(self) -> List[str]:
        try:
            return list(json.loads((self.dir / "needed.json").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return []

    def _events(self) -> List[Dict[str, object]]:
        try:
            lines = (self.dir / "events.jsonl").read_text(encoding="utf-8").splitlines()
        except OSError:
            return []
        return [json.loads(line) for line in lines if line.strip()]

    def results(self) -> Dict[str, Tuple[str, str]]:
        return {r[0]: (r[1], r[2]) for e in self._events() for r in [e.get("result")] if r}

    def open_asks(self) -> List[Ask]:
        """Asks nobody has answered yet."""
        over = self.results()
        return [Ask(**a) for e in self._events() for a in [e.get("ask")] if a and a["id"] not in over]

    def settled(self) -> bool:
        """Every sign-in has either asked or ended."""
        seen = set(self.results()) | {a.id for a in self.open_asks()}
        return bool(self.needed()) and all(target in seen for target in self.needed())

    def over(self) -> bool:
        return bool(self.needed()) and all(target in self.results() for target in self.needed())

    def running(self) -> bool:
        try:
            os.kill(int((self.dir / "pid").read_text(encoding="utf-8")), 0)
        except (OSError, ValueError):
            return False
        return not self.over()

    def wait(self, until: Callable[[], bool], seconds: float) -> bool:
        deadline = time.monotonic() + seconds
        while not until():
            if time.monotonic() >= deadline or not self.running():
                return until()
            time.sleep(0.3)
        return True


def waiting_on_user(message: str) -> Callable[[], None]:
    """In a Tern terminal, mark this program as waiting on the user (Program Status,
    OSC 7501): Tern shows a card in the window wherever they are in it, and notifies
    the desktop and paired phones when it is out of sight. Returns what to call once
    it no longer waits. Does nothing anywhere else. Tern's card shows about 35
    characters of the message, so it leads with what to do."""
    out = sys.stdout
    if not (out.isatty() and os.environ.get("TERN_PANE")):
        return lambda: None

    def report(fields: str) -> None:
        out.write(f"\x1b]7501;{fields}\x07")
        out.flush()

    report("state=blocked:id=outcomes-sign-in:kind=auth:msg=" + base64.b64encode(message.encode("utf-8")).decode("ascii"))
    return lambda: report("state=working:id=outcomes-sign-in")
