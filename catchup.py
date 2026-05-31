"""Catch up on existing unreplied Instagram DMs.

Fetches recent conversations, finds threads where the CLIENT sent the last
message (i.e. you haven't replied), drafts a reply in your configured voice for
the relevant ones, and prints them for review.

SAFE BY DEFAULT: running it just lists + drafts. It NEVER sends unless you pass
--send.

Usage:
  python catchup.py              # list unreplied threads + show drafts (no sending)
  python catchup.py --send       # after reviewing, actually send the drafts
  python catchup.py --limit 30   # how many recent conversations to scan (default 25)
"""
from __future__ import annotations
import os
import sys
import time
import logging
import requests
from dotenv import load_dotenv

from agent import reply as agent_reply

load_dotenv(override=True)
logging.basicConfig(level=logging.WARNING)

TOKEN = os.environ["PAGE_ACCESS_TOKEN"]
IG_ID = os.environ["IG_BUSINESS_ID"]
GRAPH = "https://graph.instagram.com/v21.0"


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


def analyse(conv: dict):
    """Return info about an unreplied, text-bearing thread, or None to skip."""
    msgs = (conv.get("messages") or {}).get("data") or []
    if not msgs:
        return None
    # IG returns newest first.
    newest = msgs[0]
    sender = (newest.get("from") or {}).get("id")
    if not sender:
        return None
    # If WE sent the most recent message, it's already handled.
    if sender == IG_ID:
        return None
    # Build chronological history (oldest -> newest) for the agent.
    history = []
    for m in reversed(msgs):
        body = (m.get("message") or "").strip()
        if not body:
            continue
        role = "assistant" if (m.get("from") or {}).get("id") == IG_ID else "user"
        history.append({"role": role, "content": body})
    if not history or history[-1]["role"] != "user":
        return None
    client = (newest.get("from") or {})
    return {
        "sender_id": sender,
        "username": client.get("username") or sender[-6:],
        "history": history,
        "last_msg": history[-1]["content"],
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

    drafts = []
    skipped_off_topic = []
    for conv in convs:
        info = analyse(conv)
        if not info:
            continue
        result = agent_reply(info["history"])
        if result.get("off_topic"):
            skipped_off_topic.append((info["username"], info["last_msg"], result.get("reason")))
            continue
        if not result.get("reply"):
            continue
        drafts.append((info, result))

    print(f"Found {len(drafts)} relevant unreplied thread(s).")
    if skipped_off_topic:
        print(f"Skipped {len(skipped_off_topic)} as not relevant enquiries.\n")

    for i, (info, result) in enumerate(drafts, 1):
        print("=" * 70)
        print(f"[{i}] @{info['username']}")
        print(f"    THEY SAID:  {info['last_msg'][:160]}")
        print(f"    DRAFT REPLY: {result['reply']}")
        if result.get("needs_human"):
            print(f"    flagged: {result.get('reason')}")
    print("=" * 70)

    if skipped_off_topic:
        print("\nSkipped (not relevant, would be flagged):")
        for name, last, reason in skipped_off_topic:
            print(f"  @{name}: {last[:60]!r}  ({reason})")

    if not send:
        print("\nDRY RUN. Nothing sent. Re-run with --send to deliver the drafts above.")
        return

    print(f"\n--send given: delivering {len(drafts)} drafts...")
    from state import record_message, set_flag
    import notify
    for info, result in drafts:
        url = f"{GRAPH}/{IG_ID}/messages"
        body = {"recipient": {"id": info["sender_id"]}, "message": {"text": result["reply"]}}
        r = requests.post(url, params={"access_token": TOKEN}, json=body, timeout=10)
        if r.ok:
            print(f"  sent to @{info['username']}")
            # seed state so the live bot continues this thread naturally
            for m in info["history"]:
                record_message(info["sender_id"], m["role"], m["content"])
            record_message(info["sender_id"], "assistant", result["reply"])
            set_flag(info["sender_id"], "username", info["username"])
            notify.mirror(info["username"], "Bot (catch-up)", result["reply"])
        else:
            print(f"  FAILED @{info['username']}: {r.status_code} {r.text[:120]}")
        time.sleep(1)
    print("done.")


if __name__ == "__main__":
    main()
