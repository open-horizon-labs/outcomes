"""Your machines: `outcomes swarm machines`, `outcomes swarm add HOST`,
`outcomes swarm continue STEP --on HOST` (short form `outcomes continue`),
`outcomes swarm pair HOST`.

Everything that touches the other machine goes through a `Transport`: run a shell
script there, push or fetch git refs to or from a repository there, copy a file
there, and (for pairing a phone) run one command on a real terminal there. Paths
on the other machine are relative to its home directory.
`SshTransport` uses the user's own `ssh` and `git`; `LocalHomeTransport` treats a
local directory as the other machine's home (tests, and trying the flow out).

`add_host` and `continue_on` run their steps in order. Each one is safe to run again, records
`{step, status, detail}` and prints one plain line as it happens.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

from .hydration import (
    SessionRegistry,
    WorktreeRegistry,
    default_host_id,
    resolve_omp_bin,
    resolve_session_state,
    resolve_tern_bin,
)
from .store import OutcomeError, OutcomeStore

OUTCOMES_REL = ".local/share/outcomes"
STORE_REL = ".outcomes/store"
WORKTREES_REL = ".outcomes/worktrees"
OMP_SESSIONS_REL = ".omp/agent/sessions"
OMP_RELEASES_REPO = "can1357/oh-my-pi"
OMP_ASSETS = ("omp-linux-x64", "omp-linux-arm64", "omp-linux-musl-x64", "omp-linux-musl-arm64", "omp-darwin-arm64")

# Shared prelude of every script run on the other machine. `~/.local/bin` is not
# on PATH there for a non-interactive ssh, so omp and tern are called by absolute
# path: omp found the way `resolve_omp_bin` finds it, tern where Tern installs it.
_PRELUDE = r'''OMP=""
for c in "${OMP_BIN:-}" "$(command -v omp 2>/dev/null)" "$HOME/.local/share/tern/omp/bin/omp" "$HOME/.local/bin/omp" "$HOME/.bun/bin/omp"; do
  if [ -n "$c" ] && [ -f "$c" ] && [ -x "$c" ]; then OMP="$c"; break; fi
done
TERN=""
for c in "${TERN_BIN:-}" "$(command -v tern 2>/dev/null)" "$HOME/.local/bin/tern" /usr/local/bin/tern; do
  if [ -n "$c" ] && [ -f "$c" ] && [ -x "$c" ]; then TERN="$c"; break; fi
done
# Tern's remote service runs in the user's login session and keeps its session daemon
# under XDG_RUNTIME_DIR. A plain ssh command has no such variable and would start a
# second daemon whose sessions no Tern window can see.
if [ -z "${XDG_RUNTIME_DIR:-}" ] && [ -d "/run/user/$(id -u)" ]; then
  XDG_RUNTIME_DIR="/run/user/$(id -u)"; export XDG_RUNTIME_DIR
fi
'''
_GIT_IDENTITY = (
    'GIT_AUTHOR_NAME="${GIT_AUTHOR_NAME:-outcomes}"; GIT_AUTHOR_EMAIL="${GIT_AUTHOR_EMAIL:-outcomes@local}"\n'
    'GIT_COMMITTER_NAME="${GIT_COMMITTER_NAME:-outcomes}"; GIT_COMMITTER_EMAIL="${GIT_COMMITTER_EMAIL:-outcomes@local}"\n'
    "export GIT_AUTHOR_NAME GIT_AUTHOR_EMAIL GIT_COMMITTER_NAME GIT_COMMITTER_EMAIL\n"
)


# -- Transport -------------------------------------------------------------------


@dataclass
class RunResult:
    status: int
    stdout: str = ""
    stderr: str = ""

    @property
    def ok(self) -> bool:
        return self.status == 0

    @property
    def error(self) -> str:
        """The most telling line of what went wrong."""
        text = (self.stderr or "").strip() or (self.stdout or "").strip()
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        return lines[-1] if lines else f"exit status {self.status}"


Runner = Callable[[Sequence[str], float], RunResult]


def _run(argv: Sequence[str], *, timeout: float, input: Optional[str] = None,
         env: Optional[Dict[str, str]] = None, cwd: Optional[str] = None) -> RunResult:
    try:
        res = subprocess.run(
            list(argv),
            input=input,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
            cwd=cwd,
            stdin=None if input is not None else subprocess.DEVNULL,
            check=False,
        )
    except FileNotFoundError as exc:
        return RunResult(127, "", f"{argv[0]}: not found ({exc})")
    except subprocess.TimeoutExpired:
        return RunResult(124, "", f"{argv[0]}: no answer within {int(timeout)}s")
    return RunResult(res.returncode, res.stdout, res.stderr)


def run_local(argv: Sequence[str], timeout: float) -> RunResult:
    """The default runner for local `tern`, `omp` and `gh` calls."""
    return _run(argv, timeout=timeout)


def run_local_on_terminal(argv: Sequence[str], timeout: float) -> int:
    """Run with this process's own terminal: `tern remote attach` does nothing from a pipe."""
    try:
        return subprocess.call(list(argv), timeout=timeout)
    except FileNotFoundError:
        return 127
    except subprocess.TimeoutExpired:
        return 124


def on_terminal() -> bool:
    """Whether this runs in a Tern pane or a real terminal."""
    return bool(os.environ.get("TERN_PANE")) or sys.stdout.isatty()


# A script is read whole before it runs, so a command in it that reads stdin
# cannot swallow the rest of the script.
_EVAL_STDIN = 'eval "$(cat)"'


class Transport:
    """What `continue_on` may do on the other machine. Paths are relative to its home."""

    host: str = ""

    def run(self, script: str, timeout: float = 120) -> RunResult:
        raise NotImplementedError

    def push(self, local_repo: Path, refspecs: Sequence[str], remote_path: str, timeout: float = 900) -> RunResult:
        raise NotImplementedError

    def fetch(self, local_repo: Path, refspecs: Sequence[str], remote_path: str, timeout: float = 900) -> RunResult:
        raise NotImplementedError

    def copy(self, local_file: Path, remote_path: str, timeout: float = 300) -> RunResult:
        raise NotImplementedError

    def run_tty(self, command: str) -> int:
        """Run one shell command there on a real terminal, its output straight to ours."""
        raise NotImplementedError


def _split_host(host: str) -> Tuple[str, Optional[str]]:
    """`[user@]HOST[:PORT]` -> (`[user@]HOST`, PORT)."""
    dest, sep, port = host.rpartition(":")
    if sep and port.isdigit() and dest:
        return dest, port
    return host, None


class SshTransport(Transport):
    """The user's own `ssh` and `git`: batch mode (never prompts), bounded waits,
    their ssh config and keys as they are."""

    def __init__(self, host: str, *, connect_timeout: int = 10) -> None:
        self.host = host
        self.dest, self.port = _split_host(host)
        self.ssh_opts = [
            "-o", "BatchMode=yes",
            "-o", f"ConnectTimeout={connect_timeout}",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=4",
        ]
        if self.port:
            self.ssh_opts += ["-p", self.port]

    def _ssh(self, remote_cmd: str) -> List[str]:
        return ["ssh", "-T", *self.ssh_opts, self.dest, remote_cmd]

    def _git_env(self) -> Dict[str, str]:
        return {**os.environ, "GIT_SSH_COMMAND": " ".join(["ssh", *self.ssh_opts]), "GIT_TERMINAL_PROMPT": "0"}

    def _url(self, remote_path: str) -> str:
        if self.port:
            return f"ssh://{self.dest}:{self.port}/~/{remote_path}"
        return f"{self.dest}:{remote_path}"  # scp form: relative to the home directory there

    def run(self, script: str, timeout: float = 120) -> RunResult:
        return _run(self._ssh(f"sh -c {shlex.quote(_EVAL_STDIN)}"), timeout=timeout, input=script + "\n:\n")

    def push(self, local_repo: Path, refspecs: Sequence[str], remote_path: str, timeout: float = 900) -> RunResult:
        return _run(["git", "-C", str(local_repo), "push", "--quiet", self._url(remote_path), *refspecs],
                    timeout=timeout, env=self._git_env())

    def fetch(self, local_repo: Path, refspecs: Sequence[str], remote_path: str, timeout: float = 900) -> RunResult:
        return _run(["git", "-C", str(local_repo), "fetch", "--quiet", "--no-tags", self._url(remote_path), *refspecs],
                    timeout=timeout, env=self._git_env())

    def copy(self, local_file: Path, remote_path: str, timeout: float = 300) -> RunResult:
        parent = os.path.dirname(remote_path) or "."
        inner = 'mkdir -p "$1" && cat > "$2.part" && mv "$2.part" "$2"'
        cmd = f"sh -c {shlex.quote(inner)} sh {shlex.quote(parent)} {shlex.quote(remote_path)}"
        try:
            with open(local_file, "rb") as fh:
                res = subprocess.run(self._ssh(cmd), stdin=fh, capture_output=True, timeout=timeout, check=False)
        except FileNotFoundError as exc:
            return RunResult(127, "", f"ssh: not found ({exc})")
        except subprocess.TimeoutExpired:
            return RunResult(124, "", f"ssh: no answer within {int(timeout)}s")
        return RunResult(res.returncode, res.stdout.decode(errors="replace"), res.stderr.decode(errors="replace"))

    def run_tty(self, command: str) -> int:
        argv = ["ssh", "-t", *self.ssh_opts, self.dest, f"sh -c {shlex.quote(command)}"]
        try:
            return subprocess.call(argv)
        except FileNotFoundError:
            return 127


class LocalHomeTransport(Transport):
    """A local directory standing in for the other machine's home.

    Scripts run with only HOME and PATH set (`path` defaults to this process's PATH),
    as a fresh SSH login would.
    """

    def __init__(self, home: str | Path, *, path: Optional[str] = None, host: str = "local") -> None:
        self.home = Path(home).expanduser().resolve()
        self.home.mkdir(parents=True, exist_ok=True)
        self.path = path if path is not None else os.environ.get("PATH", "/usr/bin:/bin")
        self.host = host

    def run(self, script: str, timeout: float = 120) -> RunResult:
        env = {"HOME": str(self.home), "PATH": self.path, "LANG": "C.UTF-8"}
        return _run(["/bin/sh", "-c", _EVAL_STDIN], timeout=timeout, input=script + "\n:\n", env=env, cwd=str(self.home))

    def push(self, local_repo: Path, refspecs: Sequence[str], remote_path: str, timeout: float = 900) -> RunResult:
        return _run(["git", "-C", str(local_repo), "push", "--quiet", str(self.home / remote_path), *refspecs],
                    timeout=timeout)

    def fetch(self, local_repo: Path, refspecs: Sequence[str], remote_path: str, timeout: float = 900) -> RunResult:
        return _run(["git", "-C", str(local_repo), "fetch", "--quiet", "--no-tags", str(self.home / remote_path), *refspecs],
                    timeout=timeout)

    def run_tty(self, command: str) -> int:
        env = {"HOME": str(self.home), "PATH": self.path, "LANG": "C.UTF-8", "TERM": os.environ.get("TERM", "dumb")}
        return subprocess.call(["/bin/sh", "-c", command], env=env, cwd=str(self.home))

    def copy(self, local_file: Path, remote_path: str, timeout: float = 300) -> RunResult:
        dest = self.home / remote_path
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(local_file, dest)
        except OSError as exc:
            return RunResult(1, "", str(exc))
        return RunResult(0)


# -- Shared helpers --------------------------------------------------------------


class StepFailed(Exception):
    """A step could not finish; the message says what to do."""


@dataclass
class HostContext:
    """What the steps learn about the other machine as they go."""

    host: str
    home: str = ""
    join_trees: bool = False  # the user said that machine's own tree and this one are the same work
    worktrees: Dict[str, str] = field(default_factory=dict)  # repo name -> path relative to home
    cwd_rel: str = ""  # the agent's working directory, relative to home ("" is home)

    def abs(self, rel: str) -> str:
        return f"{self.home}/{rel}" if rel else self.home


def _git_env() -> Dict[str, str]:
    return {
        **os.environ,
        "GIT_AUTHOR_NAME": os.environ.get("GIT_AUTHOR_NAME", "outcomes"),
        "GIT_AUTHOR_EMAIL": os.environ.get("GIT_AUTHOR_EMAIL", "outcomes@local"),
        "GIT_COMMITTER_NAME": os.environ.get("GIT_COMMITTER_NAME", "outcomes"),
        "GIT_COMMITTER_EMAIL": os.environ.get("GIT_COMMITTER_EMAIL", "outcomes@local"),
    }


def _git(repo: Path, *args: str, env: Optional[Dict[str, str]] = None, check: bool = True) -> str:
    res = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                         env=env or _git_env(), check=False)
    if check and res.returncode != 0:
        raise StepFailed(f"git {' '.join(args[:2])} failed in {repo}: {(res.stderr or res.stdout).strip()}")
    return res.stdout.strip() if res.returncode == 0 else ""


def _git_ok(repo: Path, *args: str) -> bool:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, check=False).returncode == 0


def _blob(repo: Path, rev: Optional[str], path: str) -> Optional[bytes]:
    if not rev:
        return None
    res = subprocess.run(["git", "-C", str(repo), "cat-file", "blob", f"{rev}:{path}"], capture_output=True, check=False)
    return res.stdout if res.returncode == 0 else None


def _fields(stdout: str) -> Dict[str, str]:
    """`key value` lines a host script printed."""
    out: Dict[str, str] = {}
    for line in stdout.splitlines():
        key, _, val = line.strip().partition(" ")
        if key:
            out[key] = val.strip()
    return out


def _host_slug(host: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", host).strip("-") or "host"


def _py_on_host(code: str, *args: str) -> str:
    """A shell fragment running Python on the host with its copy of Outcomes importable."""
    quoted = " ".join(shlex.quote(a) for a in args)
    return (
        f'python3 - {quoted} <<\'OUTCOMES_PY\'\n'
        "import os, sys\n"
        'sys.path.insert(0, os.path.join(os.path.expanduser("~"), ".local/share/outcomes"))\n'
        f"{code.strip()}\n"
        "OUTCOMES_PY\n"
    )


# -- a. Reach the host -------------------------------------------------------------


def reach_host(transport: Transport, ctx: HostContext) -> Tuple[str, str]:
    res = transport.run('echo outcomes-ok\nprintf "home %s\\n" "$HOME"\nprintf "system %s %s\\n" "$(uname -s)" "$(uname -m)"', timeout=30)
    info = _fields(res.stdout)
    if not res.ok or "outcomes-ok" not in info or not info.get("home"):
        raise StepFailed(
            f"The only thing missing is that your SSH gets into {ctx.host}; ssh said: {res.error}"
        )
    ctx.home = info["home"]
    return "done", f"ssh gets into {ctx.host} ({info.get('system', 'unknown system')})"


# -- b. Tern knows the host ------------------------------------------------------


def parse_tern_hosts(listing: str) -> List[Dict[str, str]]:
    """`tern remote hosts` prints one `address<TAB>name` line per saved host."""
    hosts = []
    for line in listing.splitlines():
        address, _, name = line.strip().partition("\t")
        if address:
            hosts.append({"address": address.strip(), "name": name.strip()})
    return hosts


def list_tern_hosts(*, runner: Runner = run_local, tern_bin: Optional[str] = None) -> List[Dict[str, str]]:
    """The machines this machine's Tern knows; [] when Tern is not here or does not answer."""
    tern = tern_bin or resolve_tern_bin()
    if not tern:
        return []
    res = runner([tern, "remote", "hosts"], 20)
    return parse_tern_hosts(res.stdout) if res.ok else []


def _bare_host(token: str) -> str:
    """`[user@]HOST[:PORT]` -> `HOST`."""
    return _split_host(token)[0].rpartition("@")[2]


def _host_listed(hosts: List[Dict[str, str]], host: str) -> bool:
    want = _bare_host(host)
    return any(want in (_bare_host(h["address"]), h["name"]) for h in hosts)


# -- The machines a step can continue on -----------------------------------------

# Tailscale's `OS` of the devices that are on the tailnet but are not computers.
_NOT_COMPUTERS = ("ios", "android", "tvos")
_TAILSCALE_APP = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"


def resolve_tailscale_bin() -> Optional[str]:
    """The `tailscale` command line; on macOS it may only exist inside the app."""
    return shutil.which("tailscale") or (_TAILSCALE_APP if os.access(_TAILSCALE_APP, os.X_OK) else None)


def _tailnet(runner: Runner, tailscale_bin: Optional[str]) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """This machine's entry and every other device's from `tailscale status --json`;
    ({}, []) when Tailscale is not here or does not answer."""
    tailscale = tailscale_bin or resolve_tailscale_bin()
    if not tailscale:
        return {}, []
    res = runner([tailscale, "status", "--json"], 10)
    if not res.ok:
        return {}, []
    try:
        status = json.loads(res.stdout)
        me, peers = status.get("Self"), status.get("Peer")
    except (ValueError, AttributeError):
        return {}, []
    if not isinstance(me, dict) or not isinstance(peers, dict):
        return {}, []
    return me, [p for p in peers.values() if isinstance(p, dict)]


def _tailnet_fqdn(device: Dict[str, Any]) -> str:
    return str(device.get("DNSName") or "").rstrip(".").lower()


def _tailnet_short(device: Dict[str, Any]) -> str:
    """The MagicDNS short name, which is what `ssh` and `tern remote setup` reach it by."""
    return _tailnet_fqdn(device).partition(".")[0] or str(device.get("HostName") or "").strip()


def list_machines(*, runner: Runner = run_local, tern_bin: Optional[str] = None,
                  tailscale_bin: Optional[str] = None) -> List[Dict[str, Any]]:
    """The machines a step can continue on, as `{name, target, state, online, os}`.

    `ready`: Tern knows it (`tern remote hosts`); listed first. `new`: another computer of
    the user's own on the tailnet (not tagged, not a phone or tablet), which `continue`
    sets up on first use. `target` is what `continue --on` takes. `online` and `os` come
    from Tailscale and are None for a machine it does not list. Without Tailscale the
    list is the machines Tern knows.
    """
    me, peers = _tailnet(runner, tailscale_bin)
    here = _tailnet_fqdn(me)
    machines: List[Dict[str, Any]] = []
    known: List[Dict[str, Any]] = []
    for host in list_tern_hosts(runner=runner, tern_bin=tern_bin):
        address = _bare_host(host["address"]).lower()
        name = host["name"] or host["address"]
        peer = next(
            (p for p in peers
             if address in (_tailnet_fqdn(p), _tailnet_short(p), *(p.get("TailscaleIPs") or ()))
             or (host["name"] and host["name"].lower() == _tailnet_short(p))),
            None,
        )
        if peer is not None:
            known.append(peer)
        machines.append({
            "name": name,
            "target": name,
            "state": "ready",
            "online": bool(peer.get("Online")) if peer is not None else None,
            "os": peer.get("OS") if peer is not None else None,
        })
    new: List[Dict[str, Any]] = []
    owner = me.get("UserID")
    for peer in peers:
        short = _tailnet_short(peer)
        if (
            owner is None
            or peer.get("UserID") != owner
            or peer.get("Tags")
            or str(peer.get("OS") or "").lower() in _NOT_COMPUTERS
            or not short
            or (here and _tailnet_fqdn(peer) == here)
            or any(peer is k for k in known)
        ):
            continue
        new.append({"name": short, "target": short, "state": "new",
                    "online": bool(peer.get("Online")), "os": peer.get("OS")})
    new.sort(key=lambda m: m["name"])
    return machines + new


def ensure_tern_host(host: str, *, runner: Runner, tern_bin: str) -> Tuple[str, str]:
    listed = runner([tern_bin, "remote", "hosts"], 20)
    if not listed.ok:
        raise StepFailed(f"Tern on this machine did not answer (`tern remote hosts`: {listed.error}). Open Tern and run this again.")
    if _host_listed(parse_tern_hosts(listed.stdout), host):
        return "skipped", f"Tern already knows {host}"
    setup = runner([tern_bin, "remote", "setup", host], 900)
    if not setup.ok:
        raise StepFailed(
            f"Tern could not set up {host} ({setup.error}). Run `tern remote setup {host}` to see what it needs, then run this again."
        )
    return "done", f"set {host} up for Tern (tern remote setup)"


# -- c. Tools on the host --------------------------------------------------------

TOOLS_SCRIPT = _PRELUDE + r'''
missing=""
command -v git >/dev/null 2>&1 || missing="$missing git"
command -v python3 >/dev/null 2>&1 || missing="$missing python3"
if [ -n "$missing" ]; then echo "missing$missing"; exit 10; fi
if [ -n "$OMP" ]; then
  echo "present $("$OMP" --version 2>/dev/null | head -n 1)"
  exit 0
fi
os=$(uname -s); arch=$(uname -m)
case "$arch" in
  x86_64|amd64) arch=x64 ;;
  aarch64|arm64) arch=arm64 ;;
  *) echo "unsupported $os $arch"; exit 11 ;;
esac
case "$os" in
  Linux)
    libc=""
    if ls /lib/ld-musl-* >/dev/null 2>&1 || { ldd --version 2>&1 | grep -qi musl; }; then libc="musl-"; fi
    asset="omp-linux-$libc$arch" ;;
  Darwin)
    [ "$arch" = arm64 ] || { echo "unsupported $os $arch"; exit 11; }
    asset="omp-darwin-arm64" ;;
  *) echo "unsupported $os $arch"; exit 11 ;;
esac
line=$(printf '%s\n' "${OMP_ASSETS:-}" | grep "^$asset " | head -n 1)
if [ -z "$line" ]; then echo "need $asset"; exit 20; fi
sha=$(printf '%s\n' "$line" | cut -d' ' -f2)
url=$(printf '%s\n' "$line" | cut -d' ' -f3-)
mkdir -p "$HOME/.local/bin" || exit 1
tmp="$HOME/.local/bin/.omp.download.$$"
case "$url" in
  file://*) cp "${url#file://}" "$tmp" ;;
  *)
    if command -v curl >/dev/null 2>&1; then curl -fsSL -o "$tmp" "$url"
    elif command -v wget >/dev/null 2>&1; then wget -q -O "$tmp" "$url"
    else echo "missing curl"; exit 10
    fi ;;
esac
if [ $? -ne 0 ] || [ ! -s "$tmp" ]; then rm -f "$tmp"; echo "download-failed $url"; exit 12; fi
if command -v sha256sum >/dev/null 2>&1; then got=$(sha256sum "$tmp" | cut -d' ' -f1)
elif command -v shasum >/dev/null 2>&1; then got=$(shasum -a 256 "$tmp" | cut -d' ' -f1)
else rm -f "$tmp"; echo "missing sha256sum"; exit 10
fi
if [ "$got" != "$sha" ]; then rm -f "$tmp"; echo "checksum-mismatch $asset"; exit 13; fi
chmod 755 "$tmp" && mv "$tmp" "$HOME/.local/bin/omp" || { rm -f "$tmp"; echo "install-failed"; exit 1; }
echo "installed $asset"
'''

OmpRelease = Callable[[str], Dict[str, Dict[str, str]]]


def _parse_release(data: Dict[str, Any]) -> Dict[str, Dict[str, str]]:
    assets: Dict[str, Dict[str, str]] = {}
    for a in data.get("assets") or []:
        digest = str(a.get("digest") or "")
        if a.get("name") and a.get("browser_download_url") and digest.startswith("sha256:"):
            assets[str(a["name"])] = {"url": str(a["browser_download_url"]), "sha256": digest[len("sha256:"):]}
    return assets


def fetch_omp_release(version: str, *, runner: Runner = run_local) -> Dict[str, Dict[str, str]]:
    """Asset name -> {url, sha256} from the GitHub release of omp `version` ({} when unreadable)."""
    api = f"repos/{OMP_RELEASES_REPO}/releases/tags/v{version}"
    try:
        req = urllib.request.Request(
            f"https://api.github.com/{api}",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "outcomes-continue"},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            return _parse_release(json.loads(resp.read().decode("utf-8")))
    except (OSError, ValueError):
        pass
    res = runner(["gh", "api", api], 30)
    if res.ok:
        try:
            return _parse_release(json.loads(res.stdout))
        except ValueError:
            pass
    return {}


def ensure_tools(transport: Transport, ctx: HostContext, *, runner: Runner, omp_bin: str,
                 omp_release: OmpRelease) -> Tuple[str, str]:
    res = transport.run(TOOLS_SCRIPT, timeout=120)
    out = _fields(res.stdout)
    if res.status == 10:
        what = " and ".join(out.get("missing", "").split()) or res.error
        raise StepFailed(f"{ctx.host} needs {what}: install it there with its package manager, then run this again.")
    if res.status == 11:
        raise StepFailed(f"omp has no release for {ctx.host} ({out.get('unsupported', res.error)}). Install omp there yourself, then run this again.")
    if res.ok:
        return "skipped", f"git, python3 and omp are on {ctx.host} ({out.get('present') or 'omp'})"
    if res.status != 20:
        raise StepFailed(f"Could not check the tools on {ctx.host}: {res.error}")

    asset = out.get("need", "")
    ver = runner([omp_bin, "--version"], 20)
    m = re.search(r"(\d+\.\d+\.\d+\S*)", ver.stdout or "")
    if not ver.ok or not m:
        raise StepFailed(f"Could not read this machine's omp version ({ver.error}), so omp was not installed on {ctx.host}.")
    version = m.group(1)
    release = omp_release(version)
    item = release.get(asset)
    if not item or not re.fullmatch(r"[0-9a-fA-F]{64}", item.get("sha256", "")):
        raise StepFailed(
            f"Could not read the checksum of {asset} for omp {version}, so nothing unverified was installed. "
            f"Check your network or `gh auth status`, then run this again."
        )
    table = f"{asset} {item['sha256'].lower()} {item['url']}"
    res = transport.run(f"OMP_ASSETS={shlex.quote(table)}\n" + TOOLS_SCRIPT, timeout=1800)
    out = _fields(res.stdout)
    if res.status == 13:
        raise StepFailed(f"The omp download for {ctx.host} did not match its published checksum; nothing was installed. Run this again.")
    if res.status == 10:
        raise StepFailed(f"{ctx.host} needs {out.get('missing') or res.error} to install omp: install it there, then run this again.")
    if not res.ok:
        raise StepFailed(f"Could not install omp on {ctx.host}: {res.error}")
    return "done", f"installed omp {version} ({asset}) into ~/.local/bin on {ctx.host}"


# -- d. Outcomes on the host -----------------------------------------------------

_CODE_PREP_SCRIPT = _PRELUDE + r'''
d="$HOME/.local/share/outcomes"
if [ ! -e "$d/.git" ]; then mkdir -p "$d" && git init -q "$d" || exit 1; fi
git -C "$d" config receive.denyCurrentBranch updateInstead || exit 1
printf 'branch %s\n' "$(git -C "$d" symbolic-ref --short -q HEAD || echo main)"
printf 'head %s\n' "$(git -C "$d" rev-parse -q --verify HEAD)"
'''

_OMP_LINKED_PY = "from outcomes_core.hydration import is_omp_plugin_linked\nsys.exit(0 if is_omp_plugin_linked() else 1)"
# The plugin install on the host ends the way `outcomes install` does here: with the
# skill linked where agents other than omp look for it.
_SKILL_LINK_PY = '''
from pathlib import Path
from outcomes_core.install import link_skill
states = {state for _, state in link_skill(Path(os.path.expanduser("~")) / ".local/share/outcomes")}
print("skill " + ("linked" if "linked" in states else "already"))
'''

_PLUGIN_LINK_SCRIPT = _PRELUDE + r'''
if [ "${OUTCOMES_UPDATED:-0}" = 1 ]; then git -C "$HOME/.local/share/outcomes" reset -q --hard || exit 1; fi
[ -n "$OMP" ] || { echo "omp-failed"; exit 5; }
if ''' + _py_on_host(_OMP_LINKED_PY) + r'''then echo "omp already"
else "$OMP" plugin link "$HOME/.local/share/outcomes/omp-extension" >/dev/null 2>&1 || { echo "omp-failed"; exit 5; }; echo "omp linked"
fi
if [ -n "$TERN" ]; then
  want="$HOME/.local/share/outcomes"
  pd=$("$TERN" plugin dir 2>/dev/null)
  if [ -n "$pd" ] && [ "$(cat "$pd/outcomes.path" 2>/dev/null)" = "$want" ]; then
    echo "tern already"
    [ "${OUTCOMES_UPDATED:-0}" = 1 ] && { "$TERN" plugin reload outcomes >/dev/null 2>&1 || true; }
  else
    "$TERN" plugin link "$want" >/dev/null 2>&1 || { echo "tern-failed"; exit 6; }
    echo "tern linked"
  fi
else
  echo "tern absent"
fi
if ''' + _py_on_host(_SKILL_LINK_PY) + r'''then :; else echo "skill failed"; fi
'''


def _is_checkout(source: Path) -> bool:
    """Whether `source` is itself a checkout. A folder merely inside one is not: a copy
    under ~/.config must not stand for the dotfiles repository around it."""
    top = _git(source, "rev-parse", "--show-toplevel", check=False)
    return bool(top) and Path(top).resolve() == source.resolve()


@contextmanager
def _code_to_send(source: Path) -> Iterator[Tuple[Path, str]]:
    """The repository and commit that carry Outcomes to a host. `tern plugin install`
    leaves plain files, so those become a commit in a temporary repository: the same
    files always make the same commit, which is how a rerun sees nothing changed."""
    if _is_checkout(source):
        yield source, _git(source, "rev-parse", "HEAD")
        return
    with tempfile.TemporaryDirectory(prefix="outcomes-send-") as tmp:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
        env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        for who in ("AUTHOR", "COMMITTER"):
            env.update({f"GIT_{who}_NAME": "outcomes", f"GIT_{who}_EMAIL": "outcomes@local",
                        f"GIT_{who}_DATE": "2000-01-01T00:00:00Z"})
        repo = Path(tmp)
        _git(repo, "init", "-q", env=env)
        files = (f"--git-dir={repo / '.git'}", "--work-tree=.")
        _git(source, *files, "add", "-A", "--", ".", ":!.tern-origin.json", env=env)
        tree = _git(source, *files, "write-tree", env=env)
        yield repo, _git(repo, "commit-tree", tree, "-m", "Outcomes as installed through Tern", env=env)


def push_outcomes_code(transport: Transport, ctx: HostContext, *, source_repo: Path) -> Tuple[str, str]:
    with _code_to_send(source_repo) as (repo, head):
        return _push_code(transport, ctx, repo, head)


def _push_code(transport: Transport, ctx: HostContext, repo: Path, head: str) -> Tuple[str, str]:
    prep = transport.run(_CODE_PREP_SCRIPT, timeout=60)
    if not prep.ok:
        raise StepFailed(f"Could not prepare ~/{OUTCOMES_REL} on {ctx.host}: {prep.error}")
    info = _fields(prep.stdout)
    updated = info.get("head") != head
    if updated:
        pushed = transport.push(repo, [f"+{head}:refs/heads/{info.get('branch') or 'main'}"], OUTCOMES_REL)
        if not pushed.ok:
            raise StepFailed(
                f"Could not update Outcomes on {ctx.host} ({pushed.error}). "
                f"If ~/{OUTCOMES_REL} there has local edits, discard them, then run this again."
            )
    linked = transport.run(f"OUTCOMES_UPDATED={1 if updated else 0}\n" + _PLUGIN_LINK_SCRIPT, timeout=120)
    states = _fields(linked.stdout)
    if not linked.ok:
        which = "omp" if "omp-failed" in linked.stdout else "Tern"
        raise StepFailed(f"Could not link the Outcomes {which} plugin on {ctx.host}: {linked.error}")
    did = [f"Outcomes {head[:12]} is on {ctx.host}" + ("" if updated else " already")]
    if states.get("omp") == "linked":
        did.append("linked the omp plugin")
    if states.get("skill") == "linked":
        did.append("linked the skill for other agents")
    if states.get("tern") == "linked":
        did.append("linked the Tern plugin")
    elif states.get("tern") == "absent":
        did.append("Tern is not on its PATH yet, so its pane plugin waits for the next run")
    if states.get("skill") == "failed":
        did.append("warning: could not link the skill for other agents")
    changed = updated or "linked" in (states.get("omp"), states.get("tern"), states.get("skill"))
    return ("done" if changed else "skipped"), "; ".join(did)


# -- e. The tree -----------------------------------------------------------------

_STORE_PREP_SCRIPT = _PRELUDE + _GIT_IDENTITY + r'''
s="$HOME/.outcomes/store"
if [ ! -e "$s/.git" ]; then
  mkdir -p "$s" || exit 1
  git init -q -b main "$s" 2>/dev/null || { git init -q "$s" && git -C "$s" symbolic-ref HEAD refs/heads/main; } || exit 1
fi
git -C "$s" config receive.denyCurrentBranch updateInstead || exit 1
if [ -n "$(git -C "$s" status --porcelain)" ]; then
  git -C "$s" add -A && git -C "$s" commit -q -m "outcomes: save before sync" || exit 1
fi
if ! ref=$(git -C "$s" symbolic-ref -q HEAD); then
  admin=$(git -C "$s" rev-parse --absolute-git-dir) || exit 1
  ref=refs/outcomes/tree
  test "$(git -C "$s" symbolic-ref -q "$ref")" = "worktrees/${admin##*/}/HEAD" || exit 1
fi
printf 'ref %s\n' "$ref"
printf 'head %s\n' "$(git -C "$s" rev-parse -q --verify HEAD)"
'''

_MISSING = object()


def _ordered_key(items: List[Any]) -> Optional[str]:
    if not items or not all(isinstance(i, dict) for i in items):
        return None
    for key in ("id", "name"):
        if all(key in i for i in items):
            return key
    return None


def _merge_json(base: Any, ours: Any, theirs: Any, prefer_theirs: bool = False) -> Any:
    """Three-way merge of store JSON: nothing either side added is lost.

    Lists of objects with an `id` (or `name`) are merged item by item; lists of
    plain values as sets; a value both sides changed differently goes to the side
    whose enclosing object has the newer `updatedAt` (ties: this machine).
    An item one side removed goes only when the other side left it unchanged.
    """
    if ours == theirs:
        return ours
    if base is not _MISSING and base == ours:
        return theirs
    if base is not _MISSING and base == theirs:
        return ours
    if isinstance(ours, dict) and isinstance(theirs, dict):
        b = base if isinstance(base, dict) else {}
        if "updatedAt" in ours and "updatedAt" in theirs:
            prefer_theirs = str(theirs["updatedAt"]) > str(ours["updatedAt"])
        out: Dict[str, Any] = {}
        for k in list(ours) + [k for k in theirs if k not in ours]:
            bv, ov, tv = b.get(k, _MISSING), ours.get(k, _MISSING), theirs.get(k, _MISSING)
            if ov is _MISSING:
                if bv is _MISSING or bv != tv:
                    out[k] = tv
                continue
            if tv is _MISSING:
                if bv is _MISSING or bv != ov:
                    out[k] = ov
                continue
            out[k] = _merge_json(bv, ov, tv, prefer_theirs)
        return out
    if isinstance(ours, list) and isinstance(theirs, list):
        b = base if isinstance(base, list) else []
        key = _ordered_key(ours + theirs + b)
        if key:
            bmap = {i[key]: i for i in b}
            omap = {i[key]: i for i in ours}
            tmap = {i[key]: i for i in theirs}
            out_list: List[Any] = []
            for i in ours:
                k = i[key]
                if k in tmap:
                    out_list.append(_merge_json(bmap.get(k, _MISSING), i, tmap[k], prefer_theirs))
                elif not (k in bmap and bmap[k] == i):
                    out_list.append(i)
            for i in theirs:
                k = i[key]
                if k not in omap and not (k in bmap and bmap[k] == i):
                    out_list.append(i)
            stamps = [i.get("at") or i.get("recordedAt") for i in out_list]
            if all(isinstance(s, str) for s in stamps):
                out_list.sort(key=lambda i: str(i.get("at") or i.get("recordedAt")))
            return out_list
        if all(not isinstance(i, (dict, list)) for i in ours + theirs + b):
            kept = [i for i in ours if not (i in b and i not in theirs)]
            return kept + [i for i in theirs if i not in ours and i not in b]
    return theirs if prefer_theirs else ours


def _merge_file(path: str, base: Optional[bytes], ours: Optional[bytes], theirs: Optional[bytes]) -> Optional[bytes]:
    if ours is None:
        return theirs
    if theirs is None:
        return ours
    if path.endswith(".json"):
        try:
            b = json.loads(base.decode("utf-8")) if base is not None else _MISSING
            merged = _merge_json(b, json.loads(ours.decode("utf-8")), json.loads(theirs.decode("utf-8")))
            return (json.dumps(merged, indent=2, sort_keys=True) + "\n").encode("utf-8")
        except ValueError:
            return ours
    lines = ours.decode("utf-8", "replace").splitlines()
    extra = [ln for ln in theirs.decode("utf-8", "replace").splitlines() if ln not in lines]
    return ("\n".join(lines + extra) + "\n").encode("utf-8")


def _changed(root: Path, base: Optional[str], rev: str) -> List[str]:
    out = (
        _git(root, "diff", "--name-only", "-z", "--no-renames", base, rev)
        if base
        else _git(root, "ls-tree", "-r", "-z", "--name-only", rev)
    )
    return [p for p in out.split("\0") if p]


def _save_uncommitted(root: Path) -> None:
    if _git(root, "status", "--porcelain"):
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "outcomes: save before sync")


def merge_store(store: OutcomeStore, theirs_ref: str, host: str,
                view: Optional[Callable[[str, Optional[bytes]], Optional[bytes]]] = None) -> str:
    """Bring the host's store history (`theirs_ref`) into the local store. Returns what happened.

    `view` gives the part of a file the other side is known to hold, None for nothing. What
    it leaves out is missing there by design, so its absence removes nothing here."""
    root = store.root
    ours = _git(root, "rev-parse", "HEAD")
    theirs = _git(root, "rev-parse", theirs_ref)
    if ours == theirs:
        return "same"
    if _git_ok(root, "merge-base", "--is-ancestor", theirs, ours):
        return "nothing new there"
    if view is None and _git_ok(root, "merge-base", "--is-ancestor", ours, theirs):
        _git(root, "merge", "-q", "--ff-only", theirs)
        store.keep_copy()
        return f"brought in {host}'s changes"
    base = _git(root, "merge-base", ours, theirs, check=False) or None
    changed_ours = set(_changed(root, base, ours))
    changed_theirs = _changed(root, base, theirs)
    with store.exclusive():
        _git(root, "merge", "-q", "-s", "ours", "--no-ff", "--no-commit", "--allow-unrelated-histories", theirs)
        try:
            for path in changed_theirs:
                if path == ".revision" or path.startswith("packs/"):
                    continue
                tv = _blob(root, theirs, path)
                if view is not None:
                    tv = view(path, tv)
                    if tv is None:
                        continue
                    content = _merge_file(path, view(path, _blob(root, base, path)), _blob(root, ours, path), tv)
                else:
                    content = tv if path not in changed_ours else _merge_file(
                        path, _blob(root, base, path), _blob(root, ours, path), tv
                    )
                target = root / path
                if content is None:
                    if target.exists():
                        target.unlink()
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(content)

            def rev_of(rev: str) -> int:
                try:
                    return int((_blob(root, rev, ".revision") or b"0").decode().strip() or 0)
                except ValueError:
                    return 0

            (root / ".revision").write_text(f"{max(rev_of(ours), rev_of(theirs)) + 1}\n", encoding="utf-8")
            for node in store.list_nodes(include_archived=True):
                store._write_pack(node["id"])
            _git(root, "add", "-A")
            _git(root, "commit", "-q", "-m", f"outcomes: merge the tree from {host}")
        except BaseException:
            _git(root, "merge", "--abort", check=False)
            _git(root, "reset", "-q", "--hard", ours, check=False)
            raise
    store.keep_copy()
    return f"merged {host}'s changes with this machine's"


def _different_work(root: Path, theirs: str) -> bool:
    """Two trees that both hold steps and share none belong to different work. Their commits
    do not tell: a tree cloned from what was published has a history of its own."""
    def steps(rev: str) -> set:
        return set(_git(root, "ls-tree", "--name-only", rev, "nodes/", check=False).splitlines())

    mine, other = steps("HEAD"), steps(theirs)
    return bool(mine and other) and not mine & other


def sync_store(store: OutcomeStore, transport: Transport, ctx: HostContext, *, attempts: int = 3) -> Tuple[str, str]:
    root = store.root
    if not (root / ".git").exists():
        raise StepFailed(f"The tree on this machine ({root}) is not kept in git, so it cannot be shared with {ctx.host}.")
    with store.exclusive():
        _save_uncommitted(root)
        store.keep_copy()
    ref = f"refs/outcomes/hosts/{_host_slug(ctx.host)}"
    for attempt in range(attempts):
        prep = transport.run(_STORE_PREP_SCRIPT, timeout=60)
        if not prep.ok:
            raise StepFailed(f"Could not open the tree on {ctx.host} (~/{STORE_REL}): {prep.error}")
        info = _fields(prep.stdout)
        host_head, target = info.get("head", ""), info["ref"]
        what = f"{ctx.host} had no tree yet"
        if host_head:
            got = transport.fetch(root, [f"+{target}:{ref}"], STORE_REL)
            if not got.ok:
                raise StepFailed(f"Could not read the tree on {ctx.host}: {got.error}")
            if not ctx.join_trees and _different_work(root, ref):
                _git(root, "update-ref", "-d", ref)
                raise StepFailed(f"{ctx.host} keeps a different outcomes tree in ~/{STORE_REL}, so nothing was combined. "
                                 "If both are the same work, run `outcomes swarm continue` once with --join.")
            with store.exclusive():  # what is compared must still be true when it is merged
                what = merge_store(store, ref, ctx.host)
        local_head = _git(root, "rev-parse", "HEAD")
        count = len(store.list_nodes(include_archived=True))
        steps = f"{count} step{'' if count == 1 else 's'}"
        if local_head == host_head:
            return "skipped", f"the tree is the same on both machines ({steps})"
        # updateInstead updates a checked-out branch, but pushing straight to a
        # symbolic data ref would move detached HEAD without updating the files.
        incoming = f"refs/outcomes/incoming/{local_head}" if target == "refs/outcomes/tree" else target
        pushed = transport.push(root, [f"{local_head}:{incoming}"], STORE_REL)
        if pushed.ok and incoming != target:
            pushed = transport.run(_PRELUDE + _GIT_IDENTITY + _vars(TIP=local_head, INCOMING=incoming) + r'''
cd "$HOME/.outcomes/store" || exit 1
trap 'git update-ref -d "$INCOMING" "$TIP"' EXIT
test "$(git symbolic-ref -q HEAD)" = "" || exit 1
git merge --ff-only -q "$TIP" || { echo "non-fast-forward" >&2; exit 1; }
''', timeout=60)
        if pushed.ok:
            return "done", f"{what}; both machines now hold the same tree ({steps})"
        if attempt + 1 == attempts or not re.search(r"rejected|fetch first|non-fast-forward|stale", pushed.stderr):
            raise StepFailed(f"Could not send the tree to {ctx.host} ({pushed.error}). Run this again.")
    raise StepFailed(f"The tree on {ctx.host} kept changing while it was being shared. Run this again.")


# -- f. The work in progress -----------------------------------------------------

_WORK_PREP_SCRIPT = _PRELUDE + r'''
cd "$HOME" || exit 1
w="$REL"
if [ -e "$w" ] && [ ! -e "$w/.git" ] && [ -n "$(ls -A "$w" 2>/dev/null)" ]; then
  echo "conflict ~/$w is there but is not a git checkout"; exit 3
fi
if [ ! -e "$w/.git" ]; then mkdir -p "$w" && git init -q "$w" || exit 1; echo "state new"; exit 0; fi
cd "$w" || exit 1
base=$(git rev-parse -q --verify refs/outcomes/base)
if [ -z "$base" ]; then
  if git rev-parse -q --verify HEAD >/dev/null || [ -n "$(git status --porcelain)" ]; then
    echo "conflict ~/$w holds work that did not come from this machine"; exit 3
  fi
  echo "state new"; exit 0
fi
head=$(git rev-parse -q --verify HEAD)
if [ "$head" != "$base" ]; then echo "conflict commits were made in ~/$w since it was last brought over"; exit 3; fi
idx="$(git rev-parse --git-dir)/outcomes-snapshot.idx"
rm -f "$idx"; cp "$(git rev-parse --git-path index)" "$idx" 2>/dev/null || true
now=$(GIT_INDEX_FILE="$idx" git add -A && GIT_INDEX_FILE="$idx" git write-tree); rm -f "$idx"
if [ "$now" != "$(git rev-parse -q --verify 'refs/outcomes/wip^{tree}')" ]; then
  echo "conflict files in ~/$w were changed since they were last brought over"; exit 3
fi
if [ "$head" = "$WANT_HEAD" ] && [ "$now" = "$WANT_TREE" ]; then echo "state same"; else echo "state ours"; fi
'''

_WORK_APPLY_SCRIPT = _PRELUDE + r'''
cd "$HOME/$REL" || exit 1
h=$(git rev-parse -q --verify refs/outcomes/incoming/head) || exit 1
w=$(git rev-parse -q --verify refs/outcomes/incoming/wip) || exit 1
if git rev-parse -q --verify HEAD >/dev/null; then git reset -q --hard && git clean -fdq || exit 1; fi
git checkout -q -f -B "$BRANCH" "$h" || exit 1
git read-tree -m -u HEAD "$w" || exit 1
git reset -q || exit 1
git update-ref refs/outcomes/base "$h" && git update-ref refs/outcomes/wip "$w" || exit 1
if [ -n "$ORIGIN" ] && ! git remote get-url origin >/dev/null 2>&1; then git remote add origin "$ORIGIN"; fi
echo "applied"
'''

_REGISTER_PY = '''
import json
from outcomes_core.hydration import WorktreeRegistry, default_host_id
home = os.path.expanduser("~")
reg = WorktreeRegistry(os.environ.get("OUTCOMES_REGISTRY") or os.path.join(home, ".outcomes/worktrees.json"))
host_id = default_host_id()
for name, rel in json.loads(sys.argv[2]).items():
    reg.bind(sys.argv[1], host_id, name, os.path.join(home, rel))
'''


def _vars(**values: str) -> str:
    return "".join(f"{k}={shlex.quote(v)}\n" for k, v in values.items())


@dataclass
class WorkSnapshot:
    head: str
    branch: str
    wip: str  # commit on `head` whose tree is the working tree as it is (ignored files excluded)
    tree: str


def snapshot_worktree(repo: Path, fallback_branch: str) -> WorkSnapshot:
    """Commit the working tree as it is without touching the worktree, its index or the stash.

    A copy of the index (for its file stat cache) takes `git add -A`; `write-tree`
    and `commit-tree` then make a commit nothing points at. The dates come from
    HEAD, so the same working tree always gives the same commit.
    """
    head = _git(repo, "rev-parse", "HEAD")
    branch = _git(repo, "symbolic-ref", "--short", "-q", "HEAD", check=False) or fallback_branch
    when = _git(repo, "log", "-1", "--format=%ct", head)
    with tempfile.TemporaryDirectory(prefix="outcomes-snapshot-") as td:
        idx = Path(td) / "index"
        real = Path(_git(repo, "rev-parse", "--git-path", "index"))
        real = real if real.is_absolute() else repo / real
        env = {**_git_env(), "GIT_INDEX_FILE": str(idx)}
        if real.is_file():
            shutil.copyfile(real, idx)
        else:
            _git(repo, "read-tree", head, env=env)
        _git(repo, "add", "-A", env=env)
        tree = _git(repo, "write-tree", env=env)
    env = {
        **_git_env(),
        "GIT_AUTHOR_NAME": "outcomes", "GIT_AUTHOR_EMAIL": "outcomes@local",
        "GIT_COMMITTER_NAME": "outcomes", "GIT_COMMITTER_EMAIL": "outcomes@local",
        "GIT_AUTHOR_DATE": f"@{when} +0000", "GIT_COMMITTER_DATE": f"@{when} +0000",
    }
    wip = _git(repo, "commit-tree", tree, "-p", head, "-m", "outcomes: work in progress", env=env)
    return WorkSnapshot(head=head, branch=branch, wip=wip, tree=tree)


class HostHasOwnWork(StepFailed):
    """The folder on the other machine holds work that did not come from here."""


def _carry_repo(transport: Transport, ctx: HostContext, local: Path, rel: str, snap: WorkSnapshot, origin: str) -> str:
    prep = transport.run(_vars(REL=rel, WANT_HEAD=snap.head, WANT_TREE=snap.tree) + _WORK_PREP_SCRIPT, timeout=300)
    info = _fields(prep.stdout)
    if prep.status == 3:
        raise HostHasOwnWork(
            f"On {ctx.host}, {info.get('conflict', 'the copy there has its own changes')}. Nothing was changed there: "
            f"bring that work back here or discard it on {ctx.host}, then run this again."
        )
    if not prep.ok:
        raise StepFailed(f"Could not prepare ~/{rel} on {ctx.host}: {prep.error}")
    if info.get("state") == "same":
        return "same"
    pushed = transport.push(local, [f"+{snap.head}:refs/outcomes/incoming/head", f"+{snap.wip}:refs/outcomes/incoming/wip"], rel)
    if not pushed.ok:
        raise StepFailed(f"Could not send {local.name} to {ctx.host}: {pushed.error}")
    applied = transport.run(_vars(REL=rel, BRANCH=snap.branch, ORIGIN=origin) + _WORK_APPLY_SCRIPT, timeout=300)
    if not applied.ok:
        raise StepFailed(f"Could not check out the work in ~/{rel} on {ctx.host}: {applied.error}")
    return "updated"


def _saved_session(store: OutcomeStore, step_id: str, sessions: SessionRegistry, worktrees: WorktreeRegistry,
                   local_host_id: str) -> Dict[str, Any]:
    """The step's saved conversation on this machine (`savedSessionFile`, `savedSessionId`)."""
    return resolve_session_state(
        step_id,
        session_entries=sessions.for_outcome(step_id),
        checkpoints=store.list_checkpoints(step_id, limit=8),
        live_panes={},
        worktree_paths=worktrees.outcome_paths(step_id, host_id=local_host_id),
        pane_owners=sessions.pane_owners(),
    )


# A checkout beside the conversation's folder comes along when the agent's own tool
# calls name it at least this often: enough to be work, not a passing mention.
_WORKED_IN = 5
_SESSION_HEADER_LINES = 8


def _session_cwd(session_file: Path) -> Optional[Path]:
    """The folder a saved conversation runs in, from its journal's header."""
    with session_file.open("rb") as fh:
        for _ in range(_SESSION_HEADER_LINES):
            line = fh.readline()
            if not line:
                break
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if isinstance(rec, dict) and rec.get("type") == "session" and rec.get("cwd"):
                return Path(str(rec["cwd"]))
    return None


def _checkouts_worked_in(session_file: Path, folder: Path) -> List[Path]:
    """Git checkouts directly inside `folder` that the conversation's agent worked in."""
    names = {d.name for d in folder.iterdir() if (d / ".git").exists()}
    if not names:
        return []
    prefix = str(folder) + "/"
    named = re.compile(re.escape(prefix) + r"([A-Za-z0-9._-]+)")
    needle = prefix.encode("utf-8")
    counts: Dict[str, int] = {}
    with session_file.open("rb") as fh:
        for line in fh:
            if needle not in line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            message = rec.get("message") if isinstance(rec, dict) else None
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, list) or message.get("role") != "assistant":
                continue
            for part in content:
                if isinstance(part, dict) and part.get("type") == "toolCall":
                    for name in set(named.findall(json.dumps(part.get("arguments") or {}))):
                        counts[name] = counts.get(name, 0) + 1
    return sorted(folder / name for name in names if counts.get(name, 0) >= _WORKED_IN)


def conversation_workspace(session_file: Path, home: Path) -> Optional[Tuple[str, List[Tuple[Path, str]]]]:
    """Where a conversation works, for a step that names no repositories: its folder
    relative to the home directory, and the git checkouts to bring with it as (path
    here, path relative to home). That is the checkout the folder is in, or, for a
    folder that holds several checkouts, the ones the conversation worked in. None
    when the conversation runs outside the home directory or in the home directory itself."""
    cwd = _session_cwd(session_file)
    if cwd is None or not cwd.is_dir():
        return None
    home = home.resolve()

    def under_home(path: Path) -> Optional[str]:
        try:
            return path.resolve().relative_to(home).as_posix()
        except ValueError:
            return None

    cwd_rel = under_home(cwd)
    if cwd_rel in (None, "."):
        return None
    top = _git(cwd, "rev-parse", "--show-toplevel", check=False)
    checkouts = [Path(top)] if top else _checkouts_worked_in(session_file, cwd)
    return cwd_rel, [(c, rel) for c in checkouts for rel in [under_home(c)] if rel]


def _carry_workspace(transport: Transport, ctx: HostContext, session_file: Path, home: Path) -> Optional[Tuple[str, str]]:
    """Bring the folder a conversation works in: the same place under the home
    directory on the host, with its checkouts as they are here. A checkout that has
    work of its own on the host is left as it is and said so."""
    found = conversation_workspace(session_file, home)
    if found is None:
        return None
    cwd_rel, checkouts = found
    made = transport.run(_vars(REL=cwd_rel) + 'mkdir -p "$HOME/$REL"\n', timeout=60)
    if not made.ok:
        raise StepFailed(f"Could not make ~/{cwd_rel} on {ctx.host}: {made.error}")
    ctx.cwd_rel = cwd_rel
    did: List[str] = []
    kept: List[str] = []
    changed = False
    for local, rel in checkouts:
        if not _git_ok(local, "rev-parse", "--verify", "-q", "HEAD"):
            continue
        snap = snapshot_worktree(local, "main")
        try:
            state = _carry_repo(transport, ctx, local, rel, snap, _git(local, "remote", "get-url", "origin", check=False))
        except HostHasOwnWork:
            kept.append(local.name)
            continue
        changed = changed or state != "same"
        dirty = " with uncommitted changes" if snap.tree != _git(local, "rev-parse", f"{snap.head}^{{tree}}") else ""
        did.append(f"{local.name} on {snap.branch} at {snap.head[:12]}{dirty}" + (" (already there)" if state == "same" else ""))
    where = f"~/{cwd_rel} on {ctx.host}, the folder this conversation works in"
    if not did and not kept:
        return "skipped", f"nothing to bring; the agent starts in {where}"
    detail = f"{'; '.join(did)} in {where}" if did else f"the agent starts in {where}"
    if kept:
        detail = f"warning: left {', '.join(kept)} on {ctx.host} as it is, it has work of its own there; {detail}"
    return ("done" if changed else "skipped"), detail


def carry_work(store: OutcomeStore, step_id: str, transport: Transport, ctx: HostContext, *,
               worktrees: WorktreeRegistry, local_host_id: str, sessions: Optional[SessionRegistry] = None,
               local_home: Optional[Path] = None) -> Tuple[str, str]:
    """The step's worktrees; for a step with none here, the folder its conversation works in."""
    node = store.get_node(step_id)
    repos = node.get("repos") or []
    plans = []
    for repo in repos:
        local = worktrees.resolve(step_id, local_host_id, repo["name"])
        if local and local.is_dir() and _git_ok(local, "rev-parse", "--verify", "-q", "HEAD"):
            plans.append((repo, local))
    if not plans:
        ctx.cwd_rel = ""
        saved = _saved_session(store, step_id, sessions, worktrees, local_host_id).get("savedSessionFile") if sessions else None
        carried = _carry_workspace(transport, ctx, Path(saved), local_home or Path.home()) if saved else None
        if carried:
            return carried
        if not repos:
            return "skipped", f"the step has no repositories; its agent starts in the home directory on {ctx.host}"
        return "skipped", "no worktree of this step on this machine; the agent on the other machine prepares its own"
    did: List[str] = []
    changed = False
    for repo, local in plans:
        rel = f"{WORKTREES_REL}/{step_id}/{repo['name']}"
        snap = snapshot_worktree(local, repo.get("branch") or f"outcome/{step_id}")
        state = _carry_repo(transport, ctx, local, rel, snap, repo.get("origin") or "")
        changed = changed or state != "same"
        ctx.worktrees[repo["name"]] = rel
        dirty = " with uncommitted changes" if snap.tree != _git(local, "rev-parse", f"{snap.head}^{{tree}}") else ""
        did.append(f"{repo['name']} on {snap.branch} at {snap.head[:12]}{dirty}" + (" (already there)" if state == "same" else ""))
    primary = next((r["name"] for r, _ in plans if r.get("role") == "primary"), plans[0][0]["name"])
    ctx.cwd_rel = ctx.worktrees[primary]
    reg = transport.run(_PRELUDE + _py_on_host(_REGISTER_PY, step_id, json.dumps(ctx.worktrees)), timeout=60)
    if not reg.ok:
        raise StepFailed(f"Could not register the worktrees on {ctx.host}: {reg.error}")
    return ("done" if changed else "skipped"), f"{'; '.join(did)} in ~/{WORKTREES_REL}/{step_id} on {ctx.host}"


# -- g. The conversation ---------------------------------------------------------


def omp_session_dir_name(cwd_rel_to_home: str) -> str:
    """omp's session folder name for a working directory under the home directory."""
    return "-" + re.sub(r"[/\\:]", "-", cwd_rel_to_home) if cwd_rel_to_home else "-"


# Prints the host copy's `sha` and `last`, the id of its last user or assistant
# message that says something: the copy has turns of its own exactly when this
# machine's journal lacks that id. An empty assistant message is what omp writes
# for a turn cut short by a restart, not a turn.
_SESSION_CHECK_PY = '''
import hashlib, json
p = os.path.join(os.path.expanduser("~"), sys.argv[1])
if os.path.isfile(p):
    data = open(p, "rb").read()
    print("sha %s" % hashlib.sha256(data).hexdigest())
    last = ""
    for line in data.splitlines():
        if b'"message"' not in line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        msg = rec.get("message") if isinstance(rec, dict) else None
        if isinstance(msg, dict) and msg.get("role") in ("user", "assistant") and msg.get("content") and rec.get("id"):
            last = str(rec["id"])
    print("last %s" % (last or "-"))
'''

_SESSION_RECORD_PY = '''
from outcomes_core.hydration import SessionRegistry
home = os.path.expanduser("~")
reg = SessionRegistry(os.environ.get("OUTCOMES_SESSIONS") or os.path.join(home, ".outcomes/sessions.json"))
reg.record(sys.argv[1], session_id=sys.argv[2], cwd=sys.argv[3])
'''


def _for_host_cwd(data: bytes, cwd: str) -> bytes:
    """The session journal with its header naming the working directory on the host.
    The header is among the first lines, not always the first."""
    start = 0
    for _ in range(_SESSION_HEADER_LINES):
        end = data.find(b"\n", start)
        line = data[start:] if end == -1 else data[start:end]
        try:
            rec = json.loads(line.decode("utf-8"))
        except ValueError:
            rec = None
        if isinstance(rec, dict) and rec.get("type") == "session":
            rec["cwd"] = cwd
            tail = b"" if end == -1 else data[end:]
            return data[:start] + json.dumps(rec, separators=(",", ":")).encode("utf-8") + tail
        if end == -1:
            break
        start = end + 1
    return data


def carry_conversation(store: OutcomeStore, step_id: str, transport: Transport, ctx: HostContext, *,
                       sessions: SessionRegistry, worktrees: WorktreeRegistry, local_host_id: str) -> Tuple[str, str]:
    state = _saved_session(store, step_id, sessions, worktrees, local_host_id)
    src = state.get("savedSessionFile")
    if not src:
        return "skipped", f"no saved conversation for this step here; the agent on {ctx.host} starts fresh with the step's context pack"
    host_cwd = ctx.abs(ctx.cwd_rel)
    data = _for_host_cwd(Path(src).read_bytes(), host_cwd)
    dest = f"{OMP_SESSIONS_REL}/{omp_session_dir_name(ctx.cwd_rel)}/{Path(src).name}"
    check = transport.run(_PRELUDE + _py_on_host(_SESSION_CHECK_PY, dest), timeout=60)
    if not check.ok:
        raise StepFailed(f"Could not look for the conversation on {ctx.host}: {check.error}")
    there = _fields(check.stdout)
    ours = hashlib.sha256(data).hexdigest()
    if there.get("sha") == ours:
        status, detail = "skipped", f"the conversation is already on {ctx.host}"
    elif there.get("sha") and there.get("last", "-") != "-" and json.dumps(there["last"]).encode("utf-8") not in data:
        status, detail = "skipped", f"the conversation on {ctx.host} has moved on since; kept it as it is there"
    else:
        with tempfile.TemporaryDirectory(prefix="outcomes-session-") as td:
            tmp = Path(td) / Path(src).name
            tmp.write_bytes(data)
            copied = transport.copy(tmp, dest)
        if not copied.ok:
            raise StepFailed(f"Could not copy the conversation to {ctx.host}: {copied.error}")
        status, detail = "done", f"copied the conversation to ~/{dest} on {ctx.host}"
    rec = transport.run(_PRELUDE + _py_on_host(_SESSION_RECORD_PY, step_id, str(state["savedSessionId"]), host_cwd), timeout=60)
    if not rec.ok:
        raise StepFailed(f"Could not record the conversation on {ctx.host}: {rec.error}")
    return status, detail


# -- h. Start the agent on the host and show it ----------------------------------


# Where the step's agent is on the host, and which host window a Tern here has open.
# Prints `window KEY|-`, `attached yes|no`, `state running|absent`, and for a running
# agent `block ID` and `in KEY|-` (`-` is the host's first window).
_PLACE_AGENT_PY = '''
import json, subprocess

def inspect(window):
    try:
        out = subprocess.run([os.environ["TERN"], "inspect", "--json", "--window", window],
                             capture_output=True, text=True, timeout=15).stdout
        data = json.loads(out or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        data = {}
    return data if isinstance(data, dict) else {}

def live_block(window):
    for s in inspect(window).get("sessions") or []:
        if isinstance(s, dict) and str(s.get("name") or "") == sys.argv[1]:
            for tab in s.get("tabs") or []:
                for b in tab.get("blocks") or []:
                    if isinstance(b, dict) and b.get("live", b.get("exited") is None):
                        return str(b.get("id"))
    return None

shown = [str(c.get("window") or "") for c in inspect("").get("clients") or []
         if isinstance(c, dict) and c.get("kind") == "remote"]
target = shown[0] if shown else ""
print("window " + (target or "-"))
print("attached " + ("yes" if shown else "no"))
for window in dict.fromkeys([target, ""] + shown):
    block = live_block(window)
    if block:
        print("state running")
        print("block " + block)
        print("in " + (window or "-"))
        break
else:
    print("state absent")
'''


def start_agent_on_host(transport: Transport, ctx: HostContext, step_id: str, *,
                        attach_runner: Callable[[Sequence[str], float], int], can_attach: bool,
                        tern_bin: str) -> Tuple[str, str]:
    """Start the step's agent in the host's Tern so it outlives the connection, and put it
    where the user looks.

    On the host: `tern daemon --login` (starts the session daemon if none runs). The agent
    belongs in the host window a Tern here has open (a `remote` client of the host's
    daemon), else in the host's first window. A running agent is moved there; otherwise the
    host's own CLI runs `launch STEP --tern --session-name STEP --window KEY`. With a window
    open here the agent simply appears in it. With none, `tern remote attach HOST` opens
    one, which only works from a Tern pane or a real terminal; elsewhere the user gets the
    command to run.
    """
    step = shlex.quote(step_id)
    script = _PRELUDE + r'''
[ -n "$TERN" ] || { echo "no tern"; exit 4; }
"$TERN" daemon --login </dev/null >/dev/null 2>&1
INFO=$(TERN="$TERN" ''' + _py_on_host(_PLACE_AGENT_PY, step_id) + r''')
field() { printf '%s\n' "$INFO" | awk -v k="$1" '$1==k {print $2; exit}'; }
WIN=$(field window); [ "$WIN" = "-" ] && WIN=""
if [ "$(field state)" = "running" ]; then
  IN=$(field in); [ "$IN" = "-" ] && IN=""
  if [ "$IN" != "$WIN" ]; then "$TERN" move --window "$IN" "$(field block)" window "$WIN" --whole-tab </dev/null >/dev/null 2>&1 || true; fi
  echo "state running"
else
''' + (
        # A step without repositories works in the host's home folder, not beside this code.
        f'  TERN_BIN="$TERN" OMP_BIN="$OMP" OUTCOMES_REPOS_ROOT="$HOME" python3 "$HOME/{OUTCOMES_REL}/cli/outcomes.py" '
        f'launch {step} --tern --session-name {step} --window "$WIN" || exit 1\n'
        "  echo 'state started'\nfi\n"
        # The window may be showing another session: put this agent in front.
        f'"$TERN" focus --window "$WIN" {shlex.quote(step_id + "/omp")} </dev/null >/dev/null 2>&1 || true\n'
        'echo "attached $(field attached)"\n'
    )
    started = transport.run(script, timeout=120)
    if started.status == 4:
        raise StepFailed(f"Tern is not installed on {ctx.host}. Run `tern remote setup {ctx.host}`, then run this again.")
    if not started.ok:
        raise StepFailed(f"Could not start the step's agent on {ctx.host}: {started.error}")
    info = _fields(started.stdout)
    running = info.get("state") == "running"
    how = f"its agent already runs in Tern on {ctx.host}" if running else f"started its agent in Tern on {ctx.host}"
    if info.get("attached") == "yes":
        return ("skipped" if running else "done"), f"{how}; it is in the {ctx.host} window you have open"
    command = f"tern remote attach {ctx.host}"
    if not can_attach:
        return ("skipped" if running else "done"), f"{how}; to see it here, run in Tern: {command}"
    if attach_runner([tern_bin, "remote", "attach", ctx.host], 60) != 0:
        raise StepFailed(f"{how[0].upper()}{how[1:]}, but Tern here could not show it. Run `{command}`.")
    return "done", f"{how} and opened it here"


# -- i. Record it ----------------------------------------------------------------


def record_note(store: OutcomeStore, step_id: str, transport: Transport, ctx: HostContext) -> Tuple[str, str]:
    text = f"Continued on {ctx.host}"
    notes = store.get_node(step_id).get("notes") or []
    if notes and notes[-1].get("text") == text:
        return "skipped", f"the step already notes it continued on {ctx.host}"
    store.capture_or_steer(step_id, "note", text, source="outcomes-continue")
    # Starting the agent can commit an assignment on the host. A direct push
    # would race that commit; merge it just as we do on the outbound trip.
    sync_store(store, transport, ctx)
    return "done", f"noted '{text}' on the step on both machines"


# -- Hosts come back after a reboot ----------------------------------------------

# macOS: Tern's own `remote install --user --at-boot` adds an @reboot crontab entry.
# Linux: `tern remote setup` installed a systemd user unit, which outlives a reboot
# only while the user lingers.
_AT_BOOT_SCRIPT = _PRELUDE + r'''
last() { printf '%s\n' "$1" | grep . | tail -n 1; }
case "$(uname -s)" in
  Darwin)
    [ -n "$TERN" ] || { echo "warn Tern is not installed there yet"; exit 0; }
    if [ -f "$HOME/.outcomes/tern-at-boot" ] || crontab -l 2>/dev/null | grep '^@reboot' | grep -q tern; then
      echo "state already"; exit 0
    fi
    if out=$("$TERN" remote install --user --at-boot </dev/null 2>&1); then
      mkdir -p "$HOME/.outcomes" && : > "$HOME/.outcomes/tern-at-boot"
      echo "state done"
    else
      printf 'warn %s\n' "$(last "$out")"
    fi ;;
  Linux)
    command -v loginctl >/dev/null 2>&1 || { echo "warn loginctl is not available there"; exit 0; }
    u=$(id -un)
    if [ "$(loginctl show-user "$u" -p Linger 2>/dev/null)" = "Linger=yes" ]; then echo "state already"; exit 0; fi
    if out=$(loginctl enable-linger "$u" </dev/null 2>&1); then echo "state done"
    else printf 'warn %s\n' "$(last "$out")"
    fi ;;
  *) echo "warn $(uname -s) is not macOS or Linux" ;;
esac
'''


def ensure_at_boot(transport: Transport, ctx: HostContext) -> Tuple[str, str]:
    """Make Tern on the host come back after a reboot. Never fails the move: when it
    cannot be done (no cron, no right to linger) it is a one-line warning."""
    res = transport.run(_AT_BOOT_SCRIPT, timeout=120)
    info = _fields(res.stdout)
    if res.ok and info.get("state") == "already":
        return "skipped", f"Tern on {ctx.host} already comes back after a reboot"
    if res.ok and info.get("state") == "done":
        return "done", f"Tern on {ctx.host} now comes back after a reboot"
    why = info.get("warn") or res.error
    return "skipped", f"warning: Tern on {ctx.host} will not start by itself after a reboot ({why})"


# -- Phones --------------------------------------------------------------------

_PAIRED_MARK = "tern-paired"


def paired_phone_keys(authorized_keys: Optional[Path] = None) -> List[str]:
    """The phones paired with this computer: the lines Tern's pairing added to
    `~/.ssh/authorized_keys` (their comment starts with `tern-paired`)."""
    path = authorized_keys or Path.home() / ".ssh" / "authorized_keys"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    return [ln.strip() for ln in lines if not ln.lstrip().startswith("#") and _PAIRED_MARK in ln.split()]


def share_phones(transport: Transport, ctx: HostContext, keys: Sequence[str]) -> Tuple[str, str]:
    """Let the phones already paired with this computer into the host, so they need no
    pairing code there. Appends missing lines only; nothing in the host's file is changed."""
    if not keys:
        return "skipped", ("no phone is paired with this computer yet "
                           f"(pair one here with Connect from mobile, or with {ctx.host}: outcomes swarm pair {ctx.host})")
    script = (
        'mkdir -p "$HOME/.ssh" && chmod 700 "$HOME/.ssh"; f="$HOME/.ssh/authorized_keys"; touch "$f"; chmod 600 "$f"\n'
        "added=0\n"
        "for line in " + " ".join(shlex.quote(k) for k in keys) + "; do\n"
        '  grep -qxF "$line" "$f" || { printf \'%s\\n\' "$line" >> "$f"; added=$((added+1)); }\n'
        'done\necho "added $added"\n'
    )
    res = transport.run(script, timeout=60)
    if not res.ok:
        return "skipped", f"warning: could not let your phone into {ctx.host} ({res.error})"
    count = len(keys)
    who = "your paired phone" if count == 1 else f"your {count} paired phones"
    if _fields(res.stdout).get("added") in ("0", None):
        return "skipped", f"{who} can already open {ctx.host}"
    return "done", f"{who} can now open {ctx.host} without a code (in Tern on the phone: add a host by address, {ctx.host})"


def pair_phone(transport: Transport) -> int:
    """`tern remote pair` on the host, on a real terminal: its QR code and link reach
    the user unchanged. A code works once, for 10 minutes."""
    return transport.run_tty(
        'T="$HOME/.local/bin/tern"; [ -x "$T" ] || T=$(command -v tern) || '
        '{ echo "Tern is not installed there; run outcomes swarm add first." >&2; exit 4; }; '
        'exec "$T" remote pair'
    )


# -- The whole move --------------------------------------------------------------

ADD_STEPS = ("reach", "tern-host", "at-boot", "phones", "tools", "sign-in", "outcomes")
# Signs the host in to what this computer uses: omp's providers and GitHub (`signin`).
# Its status is `asked` when a person still has to approve.
SignIn = Callable[["Transport", "HostContext"], Tuple[str, str]]
CONTINUE_STEPS = ADD_STEPS + ("tree", "work", "conversation", "agent", "note")
Action = Callable[[], Tuple[str, str]]


def _new_report(host: str, dry_run: bool, **extra: Any) -> Dict[str, Any]:
    return {**extra, "host": host, "dryRun": dry_run, "ok": True, "steps": [], "failedStep": None}


def _run_steps(report: Dict[str, Any], actions: List[Tuple[str, Action]], emit: Callable[[str], None]) -> bool:
    """Run steps in order, one recorded and printed line each; stop at the first failure."""
    for step, action in actions:
        try:
            status, detail = action()
        except (StepFailed, OutcomeError, OSError) as exc:
            status, detail = "failed", str(exc)
        report["steps"].append({"step": step, "status": status, "detail": detail})
        emit(f"{step}: {status} - {detail}")
        if status == "failed":
            report["ok"] = False
            report["failedStep"] = report["steps"][-1]
            return False
    return True


def _dry_add(host: str, source_repo: Path) -> List[Tuple[str, Action]]:
    head = _git(source_repo, "rev-parse", "HEAD")[:12] if _is_checkout(source_repo) else "as installed here"
    plan = [
        ("reach", f"would check that your ssh gets into {host}"),
        ("tern-host", f"would run `tern remote setup {host}` unless `tern remote hosts` lists it"),
        ("at-boot", f"would make Tern on {host} come back after a reboot (macOS: `tern remote install --user --at-boot`; "
                    "Linux: `loginctl enable-linger`)"),
        ("phones", f"would let the phones paired with this computer into {host}"),
        ("tools", f"would check git and python3 on {host} and install this machine's omp version into ~/.local/bin if omp is missing"),
        ("sign-in", f"would have {host} sign in by itself to what this computer uses and it lacks (omp's providers, and "
                    "GitHub with gh, installed without sudo if missing), and say which links you open to approve; "
                    "nothing is copied"),
        ("outcomes", f"would push Outcomes {head} to ~/{OUTCOMES_REL} on {host} and link its omp and Tern plugins"),
    ]
    return [(step, lambda d=detail: ("skipped", f"dry run: {d}")) for step, detail in plan]


def _dry_continue(store: OutcomeStore, step_id: str, host: str, *, worktrees: WorktreeRegistry,
                  sessions: SessionRegistry, local_host_id: str, local_home: Path) -> List[Tuple[str, Action]]:
    node = store.get_node(step_id)
    work: List[str] = []
    for repo in node.get("repos") or []:
        local = worktrees.resolve(step_id, local_host_id, repo["name"])
        if local and local.is_dir():
            work.append(f"{repo['name']} from {local} to ~/{WORKTREES_REL}/{step_id}/{repo['name']}, uncommitted changes included")
    state = _saved_session(store, step_id, sessions, worktrees, local_host_id)
    nothing = f"no worktree to carry; the agent starts in the home directory on {host}"
    if not work and state.get("savedSessionFile"):
        found = conversation_workspace(Path(state["savedSessionFile"]), local_home)
        if found:
            names = ", ".join(local.name for local, _ in found[1]) or "no repository"
            nothing = (f"would bring {names} to ~/{found[0]} on {host}, the folder this conversation works in, "
                       "uncommitted changes included")
    plan = [
        ("tree", f"would merge the tree on {host} into this one and send the result to ~/{STORE_REL} there"),
        ("work", "would carry " + "; ".join(work) if work else nothing),
        ("conversation", f"would copy {state['savedSessionFile']} to {host}" if state.get("savedSessionFile")
         else "no saved conversation; the agent starts fresh with the step's context pack"),
        ("agent", f"would start the step's agent in Tern on {host} and attach it here"),
        ("note", f"would note 'Continued on {host}' on the step"),
    ]
    return [(step, lambda d=detail: ("skipped", f"dry run: {d}")) for step, detail in plan]


def _add_actions(host: str, transport: Transport, ctx: HostContext, *, source_repo: Path, runner: Runner,
                 tern: str, omp: str, release: OmpRelease, phone_keys: Sequence[str] = (),
                 sign_in: Optional[SignIn] = None) -> List[Tuple[str, Action]]:
    return [
        ("reach", lambda: reach_host(transport, ctx)),
        ("tern-host", lambda: ensure_tern_host(host, runner=runner, tern_bin=tern)),
        ("at-boot", lambda: ensure_at_boot(transport, ctx)),
        ("phones", lambda: share_phones(transport, ctx, phone_keys)),
        ("tools", lambda: ensure_tools(transport, ctx, runner=runner, omp_bin=omp, omp_release=release)),
        ("sign-in", lambda: sign_in(transport, ctx) if sign_in else ("skipped", "left as it is")),
        ("outcomes", lambda: push_outcomes_code(transport, ctx, source_repo=source_repo)),
    ]


def add_host(
    host: str,
    transport: Transport,
    *,
    source_repo: Path,
    runner: Runner = run_local,
    tern_bin: Optional[str] = None,
    omp_bin: Optional[str] = None,
    omp_release: Optional[OmpRelease] = None,
    phone_keys: Sequence[str] = (),
    sign_in: Optional[SignIn] = None,
    dry_run: bool = False,
    emit: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """`outcomes swarm add HOST`: make a machine ready for steps to continue on it."""
    report = _new_report(host, dry_run)
    if dry_run:
        actions = _dry_add(host, source_repo)
    else:
        actions = _add_actions(host, transport, HostContext(host=host), source_repo=source_repo, runner=runner,
                               tern=tern_bin or resolve_tern_bin() or "tern", omp=omp_bin or resolve_omp_bin(),
                               release=omp_release or (lambda v: fetch_omp_release(v, runner=runner)),
                               phone_keys=phone_keys, sign_in=sign_in)
    if _run_steps(report, actions, emit):
        emit(f"To pair another phone with {host}: outcomes swarm pair {host}")
    return report


def continue_on(
    store: OutcomeStore,
    step_id: str,
    host: str,
    transport: Transport,
    *,
    source_repo: Path,
    worktrees: WorktreeRegistry,
    sessions: SessionRegistry,
    local_host_id: Optional[str] = None,
    local_home: Optional[Path] = None,
    runner: Runner = run_local,
    attach_runner: Callable[[Sequence[str], float], int] = run_local_on_terminal,
    can_attach: Optional[bool] = None,
    tern_bin: Optional[str] = None,
    omp_bin: Optional[str] = None,
    omp_release: Optional[OmpRelease] = None,
    phone_keys: Sequence[str] = (),
    sign_in: Optional[SignIn] = None,
    join_trees: bool = False,
    dry_run: bool = False,
    emit: Callable[[str], None] = print,
) -> Dict[str, Any]:
    """`outcomes swarm continue STEP --on HOST`: everything `add_host` does, then move
    the step's tree, work, conversation and agent there. Stops at the first failed step."""
    node = store.get_node(step_id)
    here = local_host_id or default_host_id()
    report = _new_report(host, dry_run, step=step_id, title=node.get("title"))
    if dry_run:
        actions = _dry_add(host, source_repo) + _dry_continue(
            store, step_id, host, worktrees=worktrees, sessions=sessions, local_host_id=here,
            local_home=local_home or Path.home(),
        )
        _run_steps(report, actions, emit)
        return report

    tern = tern_bin or resolve_tern_bin() or "tern"
    ctx = HostContext(host=host, join_trees=join_trees)
    actions = _add_actions(
        host, transport, ctx, source_repo=source_repo, runner=runner, tern=tern,
        omp=omp_bin or resolve_omp_bin(), release=omp_release or (lambda v: fetch_omp_release(v, runner=runner)),
        phone_keys=phone_keys, sign_in=sign_in,
    ) + [
        ("tree", lambda: sync_store(store, transport, ctx)),
        ("work", lambda: carry_work(store, step_id, transport, ctx, worktrees=worktrees, local_host_id=here,
                                    sessions=sessions, local_home=local_home)),
        ("conversation", lambda: carry_conversation(store, step_id, transport, ctx, sessions=sessions,
                                                    worktrees=worktrees, local_host_id=here)),
        ("agent", lambda: start_agent_on_host(
            transport, ctx, step_id, attach_runner=attach_runner,
            can_attach=on_terminal() if can_attach is None else can_attach, tern_bin=tern,
        )),
        ("note", lambda: record_note(store, step_id, transport, ctx)),
    ]
    _run_steps(report, actions, emit)
    return report
