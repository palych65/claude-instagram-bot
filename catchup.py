"""Catch up on existing unreplied Instagram DMs.

Fetches recent conversations, finds threads where the CLIENT sent the last message (i.e.
you haven't replied), drafts a reply in your voice for the relevant ones, and prints them
for review. Threads whose last message was an automatic reply from their account are
skipped.

SAFE BY DEFAULT: running it just lists + drafts. It NEVER sends unless you pass --send.
Instagram only lets you reply within 24 hours of their last message, so older threads
will fail to send.

Usage:
  python catchup.py              # list unreplied threads + show drafts (no sending)
  python catchup.py --send       # after reviewing, actually send the drafts
  python catchup.py --limit 30   # how many recent conversations to scan (default 25)
"""
from __future__ import annotations

import logging
import os
import re
import sys
import time

import requests
from dotenv import load_dotenv

load_dotenv(override=True)

import autoreply  # noqa: E402
from agent import reply as agent_reply  # noqa: E402

logging.basicConfig(level=logging.WARNING)

TOKEN = os.environ["PAGE_ACCESS_TOKEN"]
IG_ID = os.environ["IG_BUSINESS_ID"]
GRAPH = f"https://graph.instagram.com/{os.environ.get('GRAPH_VERSION', 'v21.0')}"


def _get(path: str, params: dict) -> dict:
    params = {**params, "access_token": TOKEN}
    r = requests.get(f"{GRAPH}/{path}", params=params, timeout=20)
    if not r.ok:
        print(f"  API error {r.status_code}: {r.text[:200]}")
        return {}
    return r.json()


def list_conversations(limit: int) -> list:
    """Return conversation threads with their recent messages."""
    data = _get("me/conversations", {
        "platform": "instagram",
        "fields": "id,updated_time,messages.limit(15){id,created_time,from,message}",
        "limit": limit,
    })
    return data.get("data", [])


def analyse(conv: dict) -> dict | None:
    """Return info about an unreplied, text-bearing thread, or None to skip."""
    msgs = (conv.get("messages") or {}).get("data") or []
    if not msgs:
        return None
    newest = msgs[0]                      # IG returns newest first
    sender = (newest.get("from") or {}).get("id")
    if not sender or sender == IG_ID:     # we sent the most recent message: already handled
        return None
    history = []
    for m in reversed(msgs):              # chronological (oldest -> newest) for the agent
        body = (m.get("message") or "").strip()
        if not body:
            continue
        role = "assistant" if (m.get("from") or {}).get("id") == IG_ID else "user"
        # IG writes "+0000"; Python 3.9 reads only "+00:00". The times let the reply spot an
        # instant automatic reply.
        ts = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", m.get("created_time") or "")
        history.append({"role": role, "content": body, "ts": ts})
    if not history or history[-1]["role"] != "user":
        return None
    client = (newest.get("from") or {})
    auto, why = autoreply.looks_automated(history[:-1], history[-1]["content"],
                                          now=autoreply._when(history[-1]["ts"]))
    return {
        "sender_id": sender,
        "username": client.get("username") or sender[-6:],
        "history": history,
        "last_msg": history[-1]["content"],
        "automated": why if auto else "",
    }


def main():
    send = "--send" in sys.argv
    limit = 25
    if "--limit" in sys.argv:
        try:
            limit = int(sys.argv[sys.argv.index("--limit") + 1])
        except (ValueError, IndexError):
            pass

    print(f"Scanning up to {limit} recent conversations...\n")
    convs = list_conversations(limit)
    if not convs:
        print("No conversations returned (check token/permissions).")
        return

    drafts, skipped_off_topic, skipped_auto = [], [], []
    for conv in convs:
        info = analyse(conv)
        if not info:
            continue
        if info["automated"]:
            skipped_auto.append((info["username"], info["last_msg"], info["automated"]))
            continue
        result = agent_reply(info["history"])
        if result.get("automated"):
            skipped_auto.append((info["username"], info["last_msg"], result.get("reason")))
            continue
        if result.get("off_topic"):
            skipped_off_topic.append((info["username"], info["last_msg"], result.get("reason")))
            continue
        if not result.get("reply"):
            continue
        drafts.append((info, result))

    print(f"Found {len(drafts)} relevant unreplied thread(s).")
    for i, (info, result) in enumerate(drafts, 1):
        print("=" * 70)
        print(f"[{i}] @{info['username']}")
        print(f"    THEY SAID:  {info['last_msg'][:160]}")
        print(f"    DRAFT REPLY: {result['reply']}")
        if result.get("needs_human"):
            print(f"    ⚠️  flagged: {result.get('reason')}")
    print("=" * 70)

    if skipped_off_topic:
        print("\nSkipped (not a relevant enquiry, would be flagged to you):")
        for name, last, reason in skipped_off_topic:
            print(f"  @{name}: {last[:60]!r}  ({reason})")
    if skipped_auto:
        print("\nSkipped (an automatic reply from their account, waiting for a person):")
        for name, last, why in skipped_auto:
            print(f"  @{name}: {last[:60]!r}  ({why})")

    if not send:
        print("\nDRY RUN. Nothing sent. Re-run with --send to deliver the drafts above.")
        return

    print(f"\n--send given: delivering {len(drafts)} drafts...")
    import igsend
    import notify
    from state import get_user, record_message, set_flag
    for info, result in drafts:
        ok, err, _ = igsend.send_text(info["sender_id"], result["reply"])
        if ok:
            print(f"  sent to @{info['username']}")
            # Seed state so the live bot continues this thread naturally.
            if not get_user(info["sender_id"]):
                for m in info["history"]:
                    record_message(info["sender_id"], m["role"], m["content"])
            record_message(info["sender_id"], "assistant", result["reply"])
            set_flag(info["sender_id"], "username", info["username"])
            notify.mirror(info["username"], "Bot (catch-up)", result["reply"])
        else:
            print(f"  FAILED @{info['username']}: {err[:160]}")
        time.sleep(1)
    print("done.")


if __name__ == "__main__":
    main()
