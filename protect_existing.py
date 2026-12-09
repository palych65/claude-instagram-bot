"""One-time scan: mark all pre-existing Instagram conversations as human-handled, so the
bot never auto-replies on an established relationship. Run it once before going live.

A thread counts as "existing" (and is protected) if EITHER:
  - the business account has already replied at least once in it, OR
  - it has more than EXISTING_MSG_THRESHOLD total messages.

(app.py makes the same check the first time it would engage a thread, so this mostly saves
API calls and lets you review the list up front.)

SAFE BY DEFAULT: dry run unless you pass --apply.

Usage:
  python protect_existing.py            # list what WOULD be protected (no writes)
  python protect_existing.py --apply    # actually mark them human-handled
  python protect_existing.py --limit 80 # how many recent conversations to scan
"""
from __future__ import annotations

import logging
import os
import sys

import requests
from dotenv import load_dotenv

load_dotenv(override=True)

import state  # noqa: E402

logging.basicConfig(level=logging.WARNING)

TOKEN = os.environ["PAGE_ACCESS_TOKEN"]
IG_ID = os.environ["IG_BUSINESS_ID"]
GRAPH = f"https://graph.instagram.com/{os.environ.get('GRAPH_VERSION', 'v21.0')}"

EXISTING_MSG_THRESHOLD = 6


def list_conversations(limit: int) -> list:
    """Fetch a lean list of conversation ids + participants (no message bodies)."""
    out, after = [], None
    while len(out) < limit:
        params = {"platform": "instagram", "fields": "id,participants", "limit": 25, "access_token": TOKEN}
        if after:
            params["after"] = after
        r = requests.get(f"{GRAPH}/me/conversations", params=params, timeout=25)
        if not r.ok:
            print(f"  API error {r.status_code}: {r.text[:160]}")
            break
        d = r.json()
        out.extend(d.get("data", []))
        after = (d.get("paging", {}).get("cursors", {}) or {}).get("after")
        if not after:
            break
    return out[:limit]


def thread_stats(conv_id: str) -> tuple:
    """Per-thread message stats, fetched one conversation at a time (avoids 500s)."""
    r = requests.get(f"{GRAPH}/{conv_id}",
                     params={"fields": "messages.limit(50){from}", "access_token": TOKEN}, timeout=20)
    if not r.ok:
        return 0, 0
    msgs = (r.json().get("messages") or {}).get("data") or []
    outbound = sum(1 for m in msgs if (m.get("from") or {}).get("id") == IG_ID)
    return len(msgs), outbound


def analyse(conv: dict):
    """Return (sender_id, username, total, outbound) for the client in this thread."""
    sender_id, username = None, "?"
    for p in (conv.get("participants", {}).get("data") or []):
        if p.get("id") != IG_ID:
            sender_id = p.get("id")
            username = p.get("username") or p.get("id", "?")
            break
    total, outbound = thread_stats(conv.get("id")) if conv.get("id") else (0, 0)
    return sender_id, username, total, outbound


def main():
    apply = "--apply" in sys.argv
    limit = 100
    if "--limit" in sys.argv:
        try:
            limit = int(sys.argv[sys.argv.index("--limit") + 1])
        except (ValueError, IndexError):
            pass

    print(f"Scanning up to {limit} conversations...\n")
    convs = list_conversations(limit)
    print(f"Fetched {len(convs)} conversations.\n")

    to_protect, skipped = [], []
    for conv in convs:
        sender_id, username, total, outbound = analyse(conv)
        if not sender_id:
            continue
        if outbound >= 1 or total >= EXISTING_MSG_THRESHOLD:
            to_protect.append((sender_id, username, total, outbound))
        else:
            skipped.append((sender_id, username, total, outbound))

    print(f"=== WOULD PROTECT {len(to_protect)} existing conversations ===")
    for sid, name, total, out in sorted(to_protect, key=lambda x: -x[2]):
        already = " (already handled)" if state.human_took_over(sid) else ""
        print(f"  @{name:<22} msgs={total:<3} from_us={out}{already}")
    if skipped:
        print(f"\n=== would LEAVE ACTIVE {len(skipped)} (new/short, bot may engage) ===")
        for sid, name, total, out in skipped:
            print(f"  @{name:<22} msgs={total:<3} from_us={out}")

    if not apply:
        print("\nDRY RUN. Nothing changed. Re-run with --apply to protect the above.")
        return

    print(f"\n--apply: marking {len(to_protect)} threads human-handled...")
    for sid, name, total, out in to_protect:
        state.mark_human_handled(sid)
        state.clear_pending(sid)
        state.set_flag(sid, "username", name)
    print(f"done. {len(to_protect)} conversations protected. The bot will not auto-reply on them.")


if __name__ == "__main__":
    main()
