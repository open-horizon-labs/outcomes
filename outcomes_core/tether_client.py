"""Thin stdlib HTTP client for Tether (`wm3/tether`) Swarm peers, chats, and session moves.

Replaces the removed standalone `outcomes/swarm/` service so Outcomes talks directly
to Tether's real HTTP API (`WMMM_TETHER` or `http://<tailscale-ip>:8733`).
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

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

    def _request_json(
        self,
        method: str,
        path: str,
        payload: Optional[Dict[str, Any]] = None,
        *,
        timeout: Optional[float] = None,
    ) -> Tuple[int, Any]:
        url = f"{self.base_url}{path}"
        headers: Dict[str, str] = {"Accept": "application/json"}
        data: Optional[bytes] = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                parsed = json.loads(raw) if raw else {}
                return int(getattr(resp, "status", 200)), parsed
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace").strip()
            raise TetherError(f"Tether returned HTTP {exc.code} for {method} {path}: {raw or exc.reason}") from exc
        except (OSError, ValueError) as exc:
            raise TetherError(
                f"Tether is offline at {self.base_url} ({exc}). "
                "Start wm3/tether or set WMMM_TETHER to use `outcomes tether-swarm`."
            ) from exc

    def status(self, *, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Non-throwing snapshot of Tether reachability, swarm peers, and live chats."""
        try:
            _, data = self._request_json("GET", "/chats", timeout=timeout or self.timeout)
        except TetherError as exc:
            return {
                "online": False,
                "url": self.base_url,
                "here": local_peer_name(),
                "swarm": [],
                "chats": [],
                "error": str(exc),
            }
        swarm = data.get("swarm") if isinstance(data, dict) else []
        chats = data.get("chats") if isinstance(data, dict) else []
        return {
            "online": True,
            "url": self.base_url,
            "here": local_peer_name(),
            "swarm": swarm if isinstance(swarm, list) else [],
            "chats": chats if isinstance(chats, list) else [],
            "error": None,
        }

    def list_peers(self, *, timeout: Optional[float] = None) -> Dict[str, Any]:
        """Return Tether Swarm peers (`[{name, address, port}]`) and online status."""
        st = self.status(timeout=timeout)
        return {
            "online": st["online"],
            "url": st["url"],
            "here": st["here"],
            "peers": st["swarm"],
            "error": st["error"],
        }

    def start_chat(
        self,
        title: str,
        *,
        folder: Optional[str] = None,
        seed_text: Optional[str] = None,
        timeout: float = 8.0,
    ) -> Dict[str, Any]:
        """Create a Tether chat (optionally folder-scoped) and title it for an outcome step."""
        body: Dict[str, Any] = {"kind": "folder", "folder": folder} if folder and os.path.isdir(folder) else {"kind": "blank"}
        _, chat = self._request_json("POST", "/chats", body, timeout=timeout)
        chat_id = str(chat.get("id") or "")
        if not chat_id:
            raise TetherError("Tether did not return a chat id from POST /chats.")
        if title:
            try:
                self._request_json("POST", f"/chats/{chat_id}/rename", {"title": title}, timeout=timeout)
            except TetherError:
                pass
        if seed_text:
            self._request_json("POST", f"/chats/{chat_id}/say", {"text": seed_text}, timeout=timeout)
        return chat

    def move_chat(self, chat_id: str, to_peer: str, *, timeout: float = 12.0) -> Dict[str, Any]:
        """Queue a real Tether Swarm move via `POST /chats/<chat_id>/chats`."""
        target = (to_peer or "").strip()
        if not target:
            raise TetherError("Target peer name is required.")
        _, result = self._request_json(
            "POST",
            f"/chats/{chat_id}/chats",
            {"tool": "move", "args": {"to": target}},
            timeout=timeout,
        )
        return {
            "chatId": chat_id,
            "to": target,
            "url": self.base_url,
            "result": result,
        }
