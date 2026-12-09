"""Per-sender conversation state, persisted to state.json next to app.py.

Also a small command line for the owner, so a chat can be handed to the bot or taken
off it without touching the JSON:

  python state.py list                      # every thread: who's handling it, replies so far
  python state.py show <igsid|@username>    # one thread's messages
  python state.py hand-back <igsid|@user>   # let the bot answer this chat (again)
  python state.py take-back <igsid|@user>   # the bot stops answering this chat
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

STATE_PATH = Path(os.environ.get("STATE_FILE", "state.json"))

# The bot stops after this many of ITS OWN replies in a thread (not the owner's hand-typed
# ones, not the client's), counted from when the chat was last handed to it. Then the chat
# is the owner's. Counting every message instead made the bot go quiet mid-booking when a
# client wrote in long bursts.
MAX_BOT_REPLIES = int(os.environ.get("MAX_BOT_REPLIES", "15"))
# Kept for older callers: the old limit counted all messages in the thread.
MAX_TURNS = 24

# Serialises read-modify-write across the Flask request thread and the delayed
# delivery sweeper thread (same process), so they don't clobber state.json.
_LOCK = threading.RLock()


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
    with _LOCK:
        data = _load()
        user = _ensure_user(data, sender_id)
        entry = {"role": role, "content": text, "ts": _now()}
        if manual:
            entry["manual"] = True
        user["messages"].append(entry)
        if from_human_owner:
            user["human_took_over"] = True
        _save(data)


def mark_automated(sender_id: str, prefix: str) -> int:
    """Put `prefix` ("(automatic reply) ") in front of the client's messages since our last
    one, when the reply model found them to be an auto-reply. Returns how many it marked."""
    with _LOCK:
        data = _load()
        user = data["users"].get(sender_id)
        if not user:
            return 0
        marked = 0
        for m in reversed(user["messages"]):
            if m["role"] == "assistant":
                break
            if not m["content"].startswith(prefix):
                m["content"] = prefix + m["content"]
                marked += 1
        if marked:
            _save(data)
        return marked


def last_user_ts(sender_id: str) -> Optional[str]:
    """ISO timestamp of the most recent inbound (user) message, or None."""
    user = get_user(sender_id)
    if not user:
        return None
    for m in reversed(user["messages"]):
        if m["role"] == "user":
            return m.get("ts")
    return None


def last_assistant_ts(sender_id: str) -> Optional[str]:
    """ISO timestamp of the most recent assistant message (bot or manual)."""
    user = get_user(sender_id)
    if not user:
        return None
    for m in reversed(user["messages"]):
        if m["role"] == "assistant":
            return m.get("ts")
    return None


def mark_human_handled(sender_id: str) -> None:
    """Flag a thread as human-handled so the bot never auto-replies on it.
    Used when we detect a pre-existing Instagram conversation."""
    with _LOCK:
        data = _load()
        user = _ensure_user(data, sender_id)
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
    with _LOCK:
        data = _load()
        user = _ensure_user(data, sender_id)
        user.setdefault("flags", {})[key] = value
        _save(data)


def get_flag(sender_id: str, key: str, default=False):
    user = get_user(sender_id)
    if not user:
        return default
    return user.get("flags", {}).get(key, default)


# ---- Delayed-reply scheduling (human-like response times) ----

def schedule_reply(sender_id: str, due_epoch: float) -> None:
    """Mark that this sender is owed a reply at due_epoch (unix seconds).

    Overwrites any existing pending time, so a new inbound message while one is
    pending pushes the timer back (debounce -> reply once after they pause).
    """
    with _LOCK:
        data = _load()
        user = _ensure_user(data, sender_id)
        user["pending_due"] = due_epoch
        _save(data)


def clear_pending(sender_id: str) -> None:
    with _LOCK:
        data = _load()
        user = data["users"].get(sender_id)
        if user and "pending_due" in user:
            user.pop("pending_due", None)
            _save(data)


def has_pending(sender_id: str) -> bool:
    user = get_user(sender_id)
    return bool(user and "pending_due" in user)


def due_senders(now_epoch: float) -> list:
    """Sender ids whose pending reply time has arrived (due <= now)."""
    data = _load()
    out = []
    for sid, user in data.get("users", {}).items():
        due = user.get("pending_due")
        if due is not None and due <= now_epoch:
            out.append(sid)
    return out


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
    """Messages in the thread since the owner last handed it to the bot (hand_back)."""
    user = get_user(sender_id)
    if not user:
        return 0
    base = int((user.get("flags") or {}).get("turns_base") or 0)
    return max(0, len(user["messages"]) - base)


def bot_reply_count(sender_id: str) -> int:
    """The bot's own replies in the thread since the owner last handed it to the bot."""
    user = get_user(sender_id)
    if not user:
        return 0
    base = int((user.get("flags") or {}).get("turns_base") or 0)
    return sum(1 for m in user["messages"][base:] if m.get("role") == "assistant" and not m.get("manual"))


def at_limit(sender_id: str) -> bool:
    """The bot has replied MAX_BOT_REPLIES times here: it stops, and the chat is the owner's."""
    return bot_reply_count(sender_id) >= MAX_BOT_REPLIES


def hand_back(sender_id: str) -> dict:
    """The owner hands an Instagram chat (back) to the bot: it answers there again, its reply
    limit counted from now, until the owner types in the chat by hand again. Returns
    {"was_on": the bot was answering it already, "last": the newest message or None}."""
    with _LOCK:
        data = _load()
        user = _ensure_user(data, sender_id)
        flags = user.setdefault("flags", {})
        n = len(user["messages"])
        base = int(flags.get("turns_base") or 0)
        replies = sum(1 for m in user["messages"][base:] if m.get("role") == "assistant" and not m.get("manual"))
        was_on = (not user.get("human_took_over") and replies < MAX_BOT_REPLIES
                  and (bool(flags.get("handed_back"))
                       or any(m["role"] == "assistant" and not m.get("manual") for m in user["messages"])))
        user["human_took_over"] = False
        flags["turns_base"] = n
        flags["handed_back"] = _now()
        last = dict(user["messages"][-1]) if user["messages"] else None
        _save(data)
    return {"was_on": was_on, "last": last}


def take_back(sender_id: str) -> bool:
    """The owner takes an Instagram chat off the bot: it stops answering there and any
    reply it had scheduled is dropped. True if it was on."""
    with _LOCK:
        data = _load()
        user = _ensure_user(data, sender_id)
        was_on = not user.get("human_took_over")
        user["human_took_over"] = True
        user.pop("pending_due", None)
        user.setdefault("flags", {}).pop("handed_back", None)
        _save(data)
    return was_on


def recent_assistant_texts(sender_id: str, n: int = 3) -> list:
    """For echo deduplication: what did we recently say to this user? Read under the lock,
    so an echo landing while record_message() is still writing waits for it."""
    with _LOCK:
        user = get_user(sender_id)
    if not user:
        return []
    return [m["content"] for m in user["messages"][-n:] if m["role"] == "assistant"]


# ---- The bot's own DMs, for their echoes ----
# Instagram sends every DM from our account back as an "echo" webhook, the bot's own as
# well as the ones the owner types. A bot DM's echo can arrive before send_dm() has
# returned, or while state.json is still being written, and was then taken for the owner
# typing by hand (so the bot switched itself off). So a DM is noted here BEFORE it is sent
# (expect_echo), and app.receive asks claim_echo() first. In memory only: an echo is
# seconds behind its DM.
ECHO_TTL = 10 * 60
ECHO_GRACE = 60                  # a send that timed out: its echo, if it went, comes within this
_ECHO_LOCK = threading.Lock()
_EXPECTED: dict = {}             # recipient -> [{text, until, sent, echoed, mid, done}]


def _same_text(a: str, b: str) -> bool:
    return " ".join((a or "").split()) == " ".join((b or "").split())


def _prune_expected(now: float) -> None:
    for rid in list(_EXPECTED):
        _EXPECTED[rid] = [e for e in _EXPECTED[rid] if e["until"] > now]
        if not _EXPECTED[rid]:
            del _EXPECTED[rid]


def expect_echo(recipient_id: str, text: str) -> dict:
    """Note a DM the bot is about to send, before sending it. Pass what comes back to
    echo_sent() once the send has returned. An earlier failed send of the same words
    to them is dropped: this one is the retry."""
    now = time.time()
    entry = {"text": text, "until": now + ECHO_TTL, "sent": None, "echoed": False, "mid": None, "done": None}
    with _ECHO_LOCK:
        _prune_expected(now)
        rid = str(recipient_id)
        kept = [e for e in _EXPECTED.get(rid, []) if not (e["sent"] is False and _same_text(e["text"], text))]
        _EXPECTED[rid] = kept + [entry]
    return entry


def echo_sent(entry: dict, ok: bool, err: str = "") -> bool:
    """How the send of an expect_echo() DM went. True if it reached Instagram: the send
    said so, or its echo has already come back (a send that timed out but went). Only a
    network error (a timeout) can still have gone, and its echo is waited for ECHO_GRACE
    seconds; Instagram refusing it means it didn't."""
    with _ECHO_LOCK:
        entry["sent"], entry["done"] = bool(ok), time.time()
        if not ok and not entry["echoed"]:
            if str(err or "").startswith("network error"):
                entry["until"] = min(entry["until"], entry["done"] + ECHO_GRACE)
            else:
                entry["until"] = 0                    # never went: no echo will come
        return bool(ok) or entry["echoed"]


def claim_echo(recipient_id: str, text: str, mid: str = "") -> Optional[str]:
    """Is this echo of a DM the bot sent? None: no (the owner's own). "bot": yes, and its
    sender records it. "record": yes, but its send reported an error, so nobody has
    recorded it: the caller does. Each DM matches one echo (and Meta sending that same
    echo again). DMs in flight or sent are matched before one whose send failed."""
    now = time.time()
    with _ECHO_LOCK:
        _prune_expected(now)
        for e in sorted(_EXPECTED.get(str(recipient_id), []), key=lambda e: e["sent"] is False):
            if not _same_text(e["text"], text):
                continue
            if e["echoed"] and not (mid and e["mid"] == mid):
                continue                     # that DM's echo came already: a second one with this text
            first = not e["echoed"]
            e["echoed"], e["mid"] = True, e["mid"] or mid or None
            return "record" if first and e["sent"] is False else "bot"
    return None


# ---- Command line for the owner ----

def find_sender(who: str) -> Optional[str]:
    """A sender id from an id or an @username (as cached in the thread's flags)."""
    who = (who or "").strip()
    users = _load().get("users", {})
    if who in users:
        return who
    handle = who.lstrip("@").lower()
    for sid, user in users.items():
        if str((user.get("flags") or {}).get("username") or "").lower() == handle:
            return sid
    return None


def _main(argv: list) -> int:
    if not argv or argv[0] not in ("list", "show", "hand-back", "take-back"):
        print(__doc__)
        return 1
    cmd = argv[0]
    if cmd == "list":
        for sid, user in _load().get("users", {}).items():
            name = (user.get("flags") or {}).get("username") or sid
            who = "owner" if user.get("human_took_over") else "bot"
            print(f"@{name:<24} {who:<6} bot replies={bot_reply_count(sid):<3} messages={len(user['messages'])}")
        return 0
    if len(argv) < 2:
        print(f"usage: python state.py {cmd} <igsid|@username>")
        return 1
    sid = find_sender(argv[1])
    if not sid:
        print(f"no thread for {argv[1]} in {STATE_PATH}")
        return 1
    if cmd == "show":
        for m in (get_user(sid) or {}).get("messages", []):
            who = "client" if m["role"] == "user" else ("owner" if m.get("manual") else "bot")
            print(f"[{m.get('ts', '')[:16]}] {who}: {m['content']}")
        return 0
    if cmd == "hand-back":
        out = hand_back(sid)
        print("the bot was already answering this chat" if out["was_on"]
              else "the bot will answer this chat from their next message")
        return 0
    print("the bot has stopped answering this chat" if take_back(sid)
          else "the bot wasn't answering this chat")
    return 0


if __name__ == "__main__":
    import sys
    sys.exit(_main(sys.argv[1:]))
