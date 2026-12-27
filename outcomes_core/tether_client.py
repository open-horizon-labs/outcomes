"""Thin stdlib HTTP client for Tether (`wm3/tether`): whether it is reachable and which chats it holds.

Replaces the removed standalone `outcomes/swarm/` service so Outcomes talks directly
to Tether's real HTTP API (`WMMM_TETHER` or `http://<tailscale-ip>:8733`).
"""
from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Optional

DEFAULT_TETHER_PORT = 8733
# What wm³'s setup writes to keep Tether running: a systemd unit, or a launchd agent on macOS.
_TETHER_SERVICES = (
    ".config/systemd/user/wmmm-tether.service",
    "Library/LaunchAgents/me.wmmm.tether.plist",
)


class TetherError(Exception):
    """Raised when a mutating Tether request fails or Tether is unreachable.

    `started` says what a failed start of a chat left behind: False, none was; None, not known."""

    def __init__(self, message: str, *, started: Optional[bool] = False) -> None:
        super().__init__(message)
        self.started = started


def _tailscale_ipv4(timeout: float = 0.8) -> Optional[str]:
    ts_bin = os.environ.get("WMMM_TAILSCALE", "tailscale")
    try:
        res = subprocess.run(
            [ts_bin, "ip", "-4"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if res.returncode != 0:
        return None
    for line in res.stdout.splitlines():
        ip = line.strip()
        if ip:
            return ip
    return None


def tether_enabled() -> bool:
    """Whether this computer is set up to use Tether: WMMM_TETHER names one, or wm³
    installed its service here. Tether being down for a moment does not change this."""
    if os.environ.get("WMMM_TETHER", "").strip():
        return True
    return any((Path.home() / service).is_file() for service in _TETHER_SERVICES)

NOT_SET_UP = "Tether is not set up on this computer."
# Said once wherever something needs Tether and it is not here: why to want it, and whom to ask.
WHY_TETHER = ("With Tether your computers work as one: see which of them is signed in and free, start an agent "
              "on any of them from a step, and find every chat they hold.")
ASK_FOR_TETHER = ("Tether is closed source. To get it, DM Muness on LinkedIn (linkedin.com/in/muness) "
                  "or X (x.com/muness).")
GET_TETHER = f"{WHY_TETHER} {ASK_FOR_TETHER}"


def resolve_tether_url(env: Optional[Dict[str, str]] = None) -> str:
    """Resolve Tether's base HTTP URL: WMMM_TETHER -> Tailscale IPv4:8733 -> 127.0.0.1:8733."""
    e = env if env is not None else os.environ
    explicit = (e.get("WMMM_TETHER") or "").strip().rstrip("/")
    if explicit:
        if not explicit.startswith(("http://", "https://")):
            explicit = f"http://{explicit}"
        return explicit
    ts_ip = _tailscale_ipv4()
    if ts_ip:
        return f"http://{ts_ip}:{DEFAULT_TETHER_PORT}"
    return f"http://127.0.0.1:{DEFAULT_TETHER_PORT}"


def local_peer_name() -> str:
    return os.environ.get("OUTCOMES_HOST_ID") or socket.gethostname()


class TetherClient:
    """Stdlib-only HTTP client for `wm3/tether`."""

    def __init__(self, base_url: Optional[str] = None, *, timeout: float = 1.5) -> None:
        self.base_url = (base_url or resolve_tether_url()).rstrip("/")
        self.timeout = timeout

    def get_json(self, path: str, *, timeout: Optional[float] = None) -> Any:
        req = urllib.request.Request(f"{self.base_url}{path}", headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace").strip()
            raise TetherError(f"Tether returned HTTP {exc.code} for GET {path}: {raw or exc.reason}") from exc
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise TetherError(
                f"Tether is offline at {self.base_url} ({exc}). Start wm3/tether or set WMMM_TETHER."
            ) from exc

    def listing(self) -> Dict[str, Any]:
        """The chats this Tether lists, and `swarm` when it belongs to one."""
        data = self.get_json("/chats")
        if not isinstance(data, dict) or not isinstance(data.get("chats"), list):
            raise TetherError(f"{self.base_url} did not answer with a list of chats.")
        return data

    def control(self) -> Dict[str, Any]:
        """This Tether's own account of its machine; `sync` names the machines it replicates with."""
        data = self.get_json("/control")
        if not isinstance(data, dict):
            raise TetherError(f"{self.base_url} did not describe itself.")
        return data

    def start_chat(self, text: str) -> Dict[str, Any]:
        """A new blank omp chat on this Tether, sent `text` as its first message; its summary.

        A failure's message finishes a sentence that begins with the computer's name, and
        says whether a chat may have been started."""
        return self.post_json("/chats", {"kind": "blank", "text": text, "runtime": "omp"})

    def post_json(self, path: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """One request only. The caller knows which operation could have sent work."""
        req = urllib.request.Request(f"{self.base_url}{path}", data=json.dumps(data).encode("utf-8"),
                                     headers={"Accept": "application/json", "Content-Type": "application/json"})
        action = "start a chat" if path == "/chats" else f"process POST {path}"
        unknown = ("did not say whether it started a chat" if path == "/chats"
                   else f"did not confirm POST {path}")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                reply = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            said = exc.read().decode("utf-8", errors="replace").strip() or exc.reason
            if 400 <= exc.code < 500:
                raise TetherError(f"refused to {action} (HTTP {exc.code}: {said}).") from exc
            raise TetherError(f"{unknown} (HTTP {exc.code}: {said}).", started=None) from exc
        except urllib.error.URLError as exc:  # raised only when the request did not get there
            raise TetherError(f"could not be reached for POST {path} ({exc.reason}).") from exc
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise TetherError(f"{unknown} ({exc}).", started=None) from exc
        if not isinstance(reply, dict):
            raise TetherError(f"{unknown}.", started=None)
        return reply

    def worker_request(self, path: str, data: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
        """One direct request to the configured directory. No proxies, redirects or retries."""
        conn = http.client.HTTPConnection(self.base_url.removeprefix("http://"), timeout=self.timeout)
        try:
            body = None if data is None else json.dumps(data).encode()
            conn.request("GET" if data is None else "POST", path, body, {"Content-Type": "application/json"})
            with conn.getresponse() as response:
                if 400 <= response.status < 500:
                    raise TetherError(f"refused {path} (HTTP {response.status}).")
                if response.status != 200:
                    raise TetherError(f"did not confirm {path} (HTTP {response.status}).", started=None)
                raw = response.read(65537)
                if len(raw) <= 65536:
                    reply = json.loads(raw)
                    if isinstance(reply, dict):
                        return reply
        except (OSError, ValueError, http.client.HTTPException, RecursionError) as exc:
            raise TetherError(f"did not confirm {path}.", started=None) from exc
        finally:
            conn.close()
        raise TetherError(f"did not confirm {path}.", started=None)

    def status(self, *, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Non-throwing snapshot of Tether reachability and the chats it holds."""
        try:
            data = self.get_json("/chats", timeout=timeout)
        except TetherError as exc:
            return {"online": False, "url": self.base_url, "here": local_peer_name(), "chats": [], "error": str(exc)}
        chats = data.get("chats") if isinstance(data, dict) else []
        return {
            "online": True,
            "url": self.base_url,
            "here": local_peer_name(),
            "chats": chats if isinstance(chats, list) else [],
            "error": None,
        }
