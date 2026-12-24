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
    """Raised when a mutating Tether request fails or Tether is unreachable."""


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

    def _get_json(self, path: str, *, timeout: Optional[float] = None) -> Any:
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
        data = self._get_json("/chats")
        if not isinstance(data, dict) or not isinstance(data.get("chats"), list):
            raise TetherError(f"{self.base_url} did not answer with a list of chats.")
        return data

    def control(self) -> Dict[str, Any]:
        """This Tether's own account of its machine; `sync` names the machines it replicates with."""
        data = self._get_json("/control")
        if not isinstance(data, dict):
            raise TetherError(f"{self.base_url} did not describe itself.")
        return data

    def status(self, *, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Non-throwing snapshot of Tether reachability and the chats it holds."""
        try:
            data = self._get_json("/chats", timeout=timeout)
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
