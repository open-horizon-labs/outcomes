"""Local-first capability-tagged Tailnet hardware dispatch (v1: discrete SSH steps + portable fallback)."""
from __future__ import annotations

import json
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


@dataclass
class CapabilityHost:
    name: str
    ssh_target: str
    capabilities: List[str] = field(default_factory=list)
    single_slot_lock: bool = False
    fallback_cmd: Optional[str] = None
    online: bool = True


@dataclass
class DispatchPlan:
    mode: str  # "local" | "remote-ssh" | "local-fallback" | "unmatched"
    required_tags: List[str]
    host: Optional[CapabilityHost]
    command: List[str]
    note: str


def discover_hosts(config_path: str | Path) -> List[CapabilityHost]:
    """Load configured Tailnet capability hosts from JSON (never blocks single-host local flow)."""
    p = Path(config_path).expanduser()
    if not p.is_file():
        return []
    raw = json.loads(p.read_text(encoding="utf-8"))
    hosts: List[CapabilityHost] = []
    for item in raw.get("hosts", []):
        hosts.append(
            CapabilityHost(
                name=str(item["name"]),
                ssh_target=str(item["sshTarget"]),
                capabilities=sorted({str(c).strip() for c in item.get("capabilities", []) if str(c).strip()}),
                single_slot_lock=bool(item.get("singleSlotLock", False)),
                fallback_cmd=item.get("fallbackCmd"),
                online=bool(item.get("online", True)),
            )
        )
    return hosts


def build_dispatch_plan(
    required_tags: List[str],
    remote_cmd: str,
    hosts: List[CapabilityHost],
    *,
    local_capabilities: Optional[List[str]] = None,
    fallback_cmd: Optional[str] = None,
) -> DispatchPlan:
    """Resolve where a step runs: local if satisfied locally, else matching Tailnet host via SSH, else fallback."""
    tags = sorted({t.strip() for t in required_tags if t and t.strip()})
    local_set = {t.strip() for t in (local_capabilities or []) if t and t.strip()}

    if not tags or set(tags).issubset(local_set):
        return DispatchPlan(
            mode="local",
            required_tags=tags,
            host=None,
            command=["/bin/sh", "-c", remote_cmd],
            note="Satisfied locally; zero remote dependency.",
        )

    matches = [h for h in hosts if set(tags).issubset(set(h.capabilities))]
    online = [h for h in matches if h.online]
    if online:
        chosen = online[0]
        note = f"Dispatching discrete step to Tailnet host '{chosen.name}' ({chosen.ssh_target})."
        if chosen.single_slot_lock:
            note += " Single-slot lock required before running."
        return DispatchPlan(
            mode="remote-ssh",
            required_tags=tags,
            host=chosen,
            command=[
                "ssh",
                "-o",
                "BatchMode=yes",
                "-o",
                "ConnectTimeout=10",
                chosen.ssh_target,
                remote_cmd,
            ],
            note=note,
        )

    fb = fallback_cmd or (matches[0].fallback_cmd if matches else None)
    if fb:
        return DispatchPlan(
            mode="local-fallback",
            required_tags=tags,
            host=matches[0] if matches else None,
            command=["/bin/sh", "-c", fb],
            note=(
                f"No online host for tags {tags}; running portable local fallback "
                f"({shlex.quote(fb)}) and marking hardware verification pending."
            ),
        )

    return DispatchPlan(
        mode="unmatched",
        required_tags=tags,
        host=None,
        command=[],
        note=f"No configured or online Tailnet host advertises required capability tags: {', '.join(tags)}.",
    )
