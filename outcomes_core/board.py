"""Board messages never enter the outcomes tree or request work on a step."""
from __future__ import annotations

import json
import re
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .store import OutcomeError, OutcomeStore, ValidationError, _ID_RE

# Allow line breaks and tabs in the body, but no terminal escapes or bidi overrides.
_UNSAFE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069\ud800-\udfff]")
_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(when: datetime) -> str:
    # Fixed precision UTC so the stored deadlines compare in chronological order.
    return when.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _expiry(now: datetime, ttl: str | None) -> str | None:
    if ttl is None:
        return None
    if not re.fullmatch(r"[1-9][0-9]*[smhd]", ttl):
        raise ValidationError("--ttl needs a positive duration such as 30s, 10m, 2h or 1d.")
    try:
        return _stamp(now + timedelta(seconds=int(ttl[:-1]) * _SECONDS[ttl[-1]]))
    except (ValueError, OverflowError) as exc:
        raise ValidationError("--ttl is too long.") from exc


def _step(store: OutcomeStore, step: str) -> None:
    if not _ID_RE.fullmatch(step):
        raise ValidationError("Invalid board step ID.")
    store.get_node(step)


def _content(text: str, sender: str | None) -> None:
    if not text.strip() or len(text) > 4096 or _UNSAFE.search(text):
        raise ValidationError("--post needs nonblank text up to 4096 characters without terminal controls.")
    if sender is not None and (not sender.strip() or len(sender) > 128 or not sender.isprintable()):
        raise ValidationError("--sender needs a printable, single-line label up to 128 characters.")


def _path(store: OutcomeStore) -> Path:
    path = store._lock_path().with_name("outcomes-board.json")
    if store.git_commit and (path.parent == store.root or not path.parent.is_dir()):
        raise OutcomeError("This tree has no Git directory for a private board.")
    return path


def _worker(value: str) -> None:
    if not re.fullmatch(r"(session|run):[a-zA-Z0-9_-]{1,128}", value):
        raise ValidationError("Use session:SESSION_ID or run:RUN_ID from outcomes --json workers.")


def recipient(report: dict, step: str, requested: str) -> str:
    """Resolve once on this machine. A replacement worker must not inherit the post."""
    if report["coverage"] != "complete":
        raise ValidationError("Local worker inspection is incomplete. No message was sent.")
    live = [
        f"{kind}:{row[key]}"
        for group, kind, key in (("workers", "session", "sessionId"), ("helpers", "run", "run"))
        for row in report[group].get(step, [])
        if row["working"] is True and row.get(key)
    ]
    if requested != "current":
        _worker(requested)
        live = [identity for identity in live if identity == requested]
    if not live:
        raise ValidationError("No matching worker is confirmed working on this step here. Check the coordinator.")
    if len(live) != 1:
        raise ValidationError("Multiple workers match. Check outcomes --json workers and specify the exact session or run.")
    _worker(live[0])
    return live[0]


def _visible(message: dict, step: str | None, worker: str | None) -> bool:
    if step is None or message["toStep"] is None:
        return True
    if step == message["toStep"]:
        return "toWorker" not in message or message["toWorker"] == worker
    return step == message["fromStep"]


def _validate_record(message: dict) -> None:
    # Never display a corrupt record or silently overwrite it on the next post.
    for key in ("fromStep", "toStep", "id", "replyTo"):
        if key in ("toStep", "replyTo") and message[key] is None:
            continue
        if not _ID_RE.fullmatch(message[key]):
            raise ValueError
    if "toWorker" in message:
        if message["toStep"] is None:
            raise ValueError
        _worker(message["toWorker"])
    if not isinstance(message["text"], str) or not isinstance(message["sender"], str):
        raise ValueError
    _content(message["text"], message["sender"] or None)
    for key in ("createdAt", "expiresAt"):
        stamp = message[key]
        if key == "expiresAt" and stamp is None:
            continue
        if not isinstance(stamp, str) or not stamp.endswith("Z"):
            raise ValueError
        if _stamp(datetime.fromisoformat(stamp[:-1] + "+00:00")) != stamp:
            raise ValueError


def _load(path: Path, now: datetime, step: str | None = None, worker: str | None = None) -> tuple[list[dict], dict | None]:
    try:
        with path.open(encoding="utf-8") as stream:
            data = json.load(stream)
        messages = data["messages"]
        sync = data.get("sync")
        if sync is not None and (not isinstance(sync["remote"], str) or not isinstance(sync["ids"], list)
                                 or not all(isinstance(key, str) for key in sync["ids"])):
            raise ValueError
        if not isinstance(messages, list):
            raise ValueError
        current = _stamp(now)
        result = []
        for message in messages:
            _validate_record(message)
            if (message["expiresAt"] is None or message["expiresAt"] > current) and _visible(message, step, worker):
                result.append(message)
        if sync is not None:
            live = {m["id"] for m in result}
            sync["ids"] = [key for key in sync["ids"] if key in live]
        return result, sync
    except FileNotFoundError:
        return [], None
    except (KeyError, TypeError, ValueError, ValidationError) as exc:
        raise OutcomeError("Invalid local message board; no messages were changed.") from exc


def _save(path: Path, messages: list[dict], sync: dict | None = None) -> None:
    # Owner-only permissions from creation, including while a replacement is in flight.
    tmp = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False)
    try:
        with tmp:
            data = {"messages": messages}
            if sync is not None:
                data["sync"] = sync
            json.dump(data, tmp)
        Path(tmp.name).replace(path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def read(store: OutcomeStore, step: str | None = None, *, worker: str | None = None,
         cached: bool = False) -> list[dict]:
    if worker is not None:
        _worker(worker)
        if step is None:
            raise ValidationError("Give the reading step ID with --worker.")
    if step is not None:
        _step(store, step)
    path = _path(store)
    if not cached and path.exists():
        from .board_sync import exchange
        exchange(store)
    return _load(path, _now(), step, worker)[0]


def post(store: OutcomeStore, step: str, text: str, *, to: str | None = None,
         reply_to: str | None = None, ttl: str | None = None, sender: str | None = None,
         worker: str | None = None, to_worker: str | None = None) -> dict:
    if worker is not None:
        _worker(worker)
    if to_worker is not None:
        _worker(to_worker)
        if not to:
            raise ValidationError("--to-worker needs --to STEP.")
    if to is not None and reply_to is not None:
        raise ValidationError("Choose either --to or --reply-to.")
    _content(text, sender)
    path = _path(store)
    with store.exclusive():
        _step(store, step)
        now = _now()
        expires = _expiry(now, ttl)
        messages, sync = _load(path, now)
        if reply_to is not None:
            parent = next((m for m in messages if m["id"] == reply_to and _visible(m, step, worker)), None)
            if parent is None:
                raise ValidationError("The message is unknown, expired or not visible to this step.")
            to = parent["fromStep"]
            deadline = parent["expiresAt"]
            if deadline and (expires is None or deadline < expires):
                expires = deadline
        if to is not None:
            _step(store, to)
        message = {
            "id": uuid.uuid4().hex, "fromStep": step, "toStep": to, "replyTo": reply_to,
            "text": text, "sender": sender or "", "createdAt": _stamp(now), "expiresAt": expires,
        }
        if to_worker is not None:
            message["toWorker"] = to_worker
        # An explicit allowlist keeps pre-sync posts and their entire threads local.
        publish = sync is not None and not to_worker and (reply_to is None or reply_to in sync["ids"])
        if publish:
            sync["ids"].append(message["id"])
        messages.append(message)
        _save(path, messages, sync)
    if publish:
        from .board_sync import exchange
        try:
            exchange(store)
        except (OutcomeError, OSError) as exc:
            raise OutcomeError(f"Post {message['id']} saved locally; publication not confirmed. "
                               f"Read the board to retry without reposting. {exc}") from exc
    return message
