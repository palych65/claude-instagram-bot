"""Per-sender conversation state, persisted to state.json next to app.py."""
from __future__ import annotations
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

STATE_PATH = Path(os.environ.get("STATE_FILE", "state.json"))

# After this many total messages (user + assistant combined) in a conversation,
# the bot stops auto-replying — the lead is assumed qualified or off-topic.
MAX_TURNS = 24


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {"users": {}}
    try:
        return json.loads(STATE_PATH.read_text())
    except json.JSONDecodeError:
        return {"users": {}}


def _save(data: dict[str, Any]) -> None:
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2))
    tmp.replace(STATE_PATH)


def get_user(sender_id: str) -> Optional[dict[str, Any]]:
    return _load()["users"].get(sender_id)


def _ensure_user(data: dict, sender_id: str) -> dict:
    return data["users"].setdefault(
        sender_id,
        {"first_seen": _now(), "messages": [], "human_took_over": False},
    )


def record_message(
    sender_id: str,
    role: str,
    text: str,
    *,
    from_human_owner: bool = False,
    manual: bool = False,
) -> None:
    """Append a message. role is 'user' (the customer) or 'assistant' (us).

    from_human_owner=True marks the conversation as human-handled so the bot
    won't auto-reply on it anymore.
    manual=True marks an assistant message as typed by the owner (not the bot).
    """
    data = _load()
    user = _ensure_user(data, sender_id)
    entry = {"role": role, "content": text, "ts": _now()}
    if manual:
        entry["manual"] = True
    user["messages"].append(entry)
    if from_human_owner:
        user["human_took_over"] = True
    _save(data)


def bot_was_active(sender_id: str) -> bool:
    """True if the BOT (not the owner manually) has replied in this thread."""
    user = get_user(sender_id)
    if not user:
        return False
    return any(m["role"] == "assistant" and not m.get("manual") for m in user["messages"])


def owner_messaged(sender_id: str) -> bool:
    """True if there is any assistant-side message (bot OR the owner's manual offer)."""
    user = get_user(sender_id)
    if not user:
        return False
    return any(m["role"] == "assistant" for m in user["messages"])


def set_flag(sender_id: str, key: str, value) -> None:
    data = _load()
    user = _ensure_user(data, sender_id)
    user.setdefault("flags", {})[key] = value
    _save(data)


def get_flag(sender_id: str, key: str, default=False):
    user = get_user(sender_id)
    if not user:
        return default
    return user.get("flags", {}).get(key, default)


def is_new_conversation(sender_id: str) -> bool:
    """True if we've never seen an inbound message from this sender before."""
    user = get_user(sender_id)
    if not user:
        return True
    return not any(m["role"] == "user" for m in user["messages"])


def last_message_role(sender_id: str) -> Optional[str]:
    user = get_user(sender_id)
    if not user or not user["messages"]:
        return None
    return user["messages"][-1]["role"]


def human_took_over(sender_id: str) -> bool:
    user = get_user(sender_id)
    return bool(user and user["human_took_over"])


def turn_count(sender_id: str) -> int:
    user = get_user(sender_id)
    return len(user["messages"]) if user else 0


def recent_assistant_texts(sender_id: str, n: int = 3) -> list[str]:
    """For echo deduplication — what did we recently say to this user?"""
    user = get_user(sender_id)
    if not user:
        return []
    return [m["content"] for m in user["messages"][-n:] if m["role"] == "assistant"]
