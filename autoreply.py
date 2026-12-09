"""Spot automatic replies from a client's Instagram account, so the bot doesn't answer them.

Brands often have an instant reply switched on: "Thank you so much for your message, we'll do
our best to reply within 48 hours!" arrives seconds after your outreach, and answering it
("Thanks so much, no rush at all!") reads as a bot talking to a bot. The bot stays quiet and
waits for a person to write.

looks_automated() is the cheap, certain part, run in app.py before a reply is scheduled:
  - the same longish message from them again (an auto-reply fires on every message we send), or
  - auto-reply wording ("we've received your message", "within 48 hours", "our offices are
    closed", "you're chatting with our AI assistant", ...) arriving within two minutes of our
    message, or
  - a long message arriving within ten seconds of ours, outside a live chat: nobody reads and
    types that fast.
Plain "thanks for your message" alone is NOT enough: real people write it too, hours later.
For anything subtler, agent.reply() sets "automated" and app.py stays quiet.

A message found to be automatic is kept in the thread with PREFIX in front, so the model sees it
for what it is and never thanks them for it later.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

PREFIX = "(automatic reply) "

QUICK_S = 120          # wording that sounds automatic only counts this soon after our message
INSTANT_S = 10         # ...and a long message this soon is automatic whatever it says
INSTANT_LEN = 120
LIVE_CHAT_S = 600      # they wrote to us this recently: a live chat, people type fast there
REPEAT_LEN = 40

_WORDING = re.compile("|".join([
    r"\bwithin \d+\s*(?:-\s*\d+\s*)?(?:hours?|hrs?|h|business days?|working days?|days?)\b",
    r"\b(?:get|be) back (?:in touch )?(?:to|with) you (?:as soon as (?:possible|we can)|shortly|soon|asap)\b",
    r"\bwe(?:'|’)?ve received your (?:message|enquiry|inquiry|dm)\b",
    r"\bwe have received your (?:message|enquiry|inquiry|dm)\b",
    r"\byour (?:message|enquiry|inquiry) has been received\b",
    r"\b(?:offices?|we|our team) (?:are|is|'re|’re) (?:currently )?(?:closed|away|out of (?:the )?office|offline)\b",
    r"\b(?:during|outside(?: of)?) (?:our )?(?:business|office|opening|working) hours\b",
    r"\bmonitor (?:this|our) inbox\b",
    r"\b(?:ai|virtual) assistant\b",
    r"\bautomated (?:message|reply|response)\b",
    r"\bauto-?(?:reply|response|responder)\b",
    r"\bthis is an automatic\b",
    r"\b(?:one of (?:the|our) team|a member of (?:the|our) team|our team) will (?:get back|be in touch|respond|reply)\b",
    r"\bfor all (?:collaboration|collab|partnership|press|business|pr)\b[^.!?\n]{0,40}\b(?:inquiries|enquiries)\b",
]), re.I)


def _when(ts):
    try:
        t = datetime.fromisoformat(str(ts))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("’", "'")).strip().casefold()


def is_marked(text: str) -> bool:
    return (text or "").startswith(PREFIX)


def seconds_since_us(messages: list, now=None):
    """Seconds since our last message (the owner's or the bot's) in this thread, or None."""
    now = now or datetime.now(timezone.utc)
    for m in reversed(messages or []):
        if m.get("role") == "assistant":
            t = _when(m.get("ts"))
            return (now - t).total_seconds() if t else None
    return None


def looks_automated(messages: list, text: str, now=None) -> tuple:
    """(True, why) if `text`, just received from the client, is an automatic reply.

    messages: the thread so far (state.get_user(...)["messages"]), WITHOUT `text` in it yet."""
    if not text or not text.strip():
        return False, ""
    now = now or datetime.now(timezone.utc)
    messages = messages or []
    gap = seconds_since_us(messages, now)
    if gap is None or gap <= 0.5 or gap > QUICK_S:
        return False, ""                 # only straight after our message (0 s = imported history)
    people = [m for m in messages if m.get("role") == "user" and not is_marked(m.get("content"))]
    last = _when(people[-1].get("ts")) if people else None
    if last and (now - last).total_seconds() < LIVE_CHAT_S:
        return False, ""                 # mid-conversation: people do reply in seconds
    said = _norm(text)
    if len(said) >= REPEAT_LEN and any(_norm(m.get("content", "").replace(PREFIX, "", 1)) == said
                                       for m in messages if m.get("role") == "user"):
        return True, f"the same message again, word for word, {gap:.0f}s after our message"
    hit = _WORDING.search(text.replace("’", "'"))
    if hit:
        return True, f"auto-reply wording ({hit.group(0)!r}) {gap:.0f}s after our message"
    if gap <= INSTANT_S and len(text.strip()) >= INSTANT_LEN:
        return True, f"{len(text.strip())} characters {gap:.0f}s after our message"
    return False, ""


def timing_note(messages: list) -> str:
    """A line for the reply model when their first message after ours came straight after it."""
    messages = messages or []
    last_us = max((i for i, m in enumerate(messages) if m.get("role") == "assistant"), default=None)
    if last_us is None or last_us == len(messages) - 1:
        return ""
    a, b = _when(messages[last_us].get("ts")), _when(messages[last_us + 1].get("ts"))
    if not a or not b:
        return ""
    s = (b - a).total_seconds()
    if 0 <= s <= QUICK_S:
        return (f"\n\nTIMING: their latest message arrived {s:.0f} seconds after your last message. "
                "That fast, a long or generic message is usually an automatic reply from their "
                "account, not a person.")
    return ""
