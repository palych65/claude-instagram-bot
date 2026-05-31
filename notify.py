"""Telegram mirroring + alerts so you (and your team) can watch what the bot is doing.

Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env. If they're missing, every
function here becomes a no-op so the bot keeps working without Telegram.

How to get the values:
  1. In Telegram, message @BotFather -> /newbot -> copy the token.
  2. Add the new bot to your group (or chat).
  3. Send any message in the group, then run:  python notify.py --chat-id
     It will print the chat id. Put it in .env as TELEGRAM_CHAT_ID.
     (Group ids are negative numbers, e.g. -1001234567890.)
"""
from __future__ import annotations
import os
import logging
import requests
from dotenv import load_dotenv

load_dotenv(override=True)

_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
_OWNER = os.environ.get("OWNER_NAME", "the owner")
_API = f"https://api.telegram.org/bot{_TOKEN}"


def _enabled() -> bool:
    return bool(_TOKEN and _CHAT_ID)


def _send(text: str) -> None:
    if not _enabled():
        logging.info("telegram not configured, skipping: %s", text[:60])
        return
    try:
        r = requests.post(
            f"{_API}/sendMessage",
            json={"chat_id": _CHAT_ID, "text": text, "disable_web_page_preview": True},
            timeout=10,
        )
        if not r.ok:
            logging.error("telegram send failed %s: %s", r.status_code, r.text)
    except Exception:
        logging.exception("telegram send error")


def mirror(customer: str, who: str, text: str) -> None:
    """Mirror a single DM line to the group. who is e.g. 'Client' or 'Bot'."""
    _send(f"💬 [{customer}]\n{who}: {text}")


def alert_owner(customer: str, reason: str, last_msg: str) -> None:
    """Ping the group when the bot is unsure or the question is unusual."""
    _send(
        f"⚠️ {_OWNER}, can you check this one?\n"
        f"Client: {customer}\n"
        f"Why: {reason}\n"
        f"Their message: {last_msg}"
    )


def lead_captured(customer: str, email: str, summary: str) -> None:
    """Ping the group when a client shares their email after a quote."""
    _send(
        f"✅ New lead ready for a formal quote!\n"
        f"Client: {customer}\n"
        f"Email: {email}\n\n"
        f"Summary of the chat:\n{summary}"
    )


if __name__ == "__main__":
    import sys

    if "--chat-id" in sys.argv:
        # Helper to discover the chat id after adding the bot + sending a msg.
        if not _TOKEN:
            print("Set TELEGRAM_BOT_TOKEN in .env first.")
            sys.exit(1)
        resp = requests.get(f"{_API}/getUpdates", timeout=10).json()
        seen = {}
        for upd in resp.get("result", []):
            chat = (upd.get("message") or upd.get("channel_post") or {}).get("chat", {})
            if chat:
                seen[chat.get("id")] = chat.get("title") or chat.get("username") or chat.get("type")
        if not seen:
            print("No updates yet. Send a message in the group, then re-run.")
        for cid, title in seen.items():
            print(f"chat_id={cid}  ({title})")
    elif "--test" in sys.argv:
        _send("✅ Test message from the IG DM bot. Telegram is wired up!")
        print("sent (if configured)")
