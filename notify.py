"""Telegram mirroring + alerts so you (and your team) can watch what the bot is doing.

Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env. If they're missing, every
function here becomes a no-op so the bot keeps working without Telegram.
TELEGRAM_TOPIC_ID (optional) posts into one topic of a forum-style group.

How to get the values:
  1. In Telegram, message @BotFather -> /newbot -> copy the token.
  2. Add the new bot to your group (or chat).
  3. Send any message in the group (in the topic you want, if it has topics), then run:
       python notify.py --chat-id
     It prints the chat id (and topic id). Put them in .env.
     (Group ids are negative numbers, e.g. -1001234567890.)
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(override=True)

_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
_TOPIC_ID = os.environ.get("TELEGRAM_TOPIC_ID", "").strip()
_OWNER = os.environ.get("OWNER_NAME", "the owner")
_API = f"https://api.telegram.org/bot{_TOKEN}"
_TEXT_MAX = 4000                     # Telegram's limit is 4096 characters
_CAPTION_MAX = 1000                  # ...and 1024 for a caption

_IMAGE_EXT = (".jpg", ".jpeg", ".png", ".webp")


def _enabled() -> bool:
    return bool(_TOKEN and _CHAT_ID)


def enabled() -> bool:
    """Telegram is set up (TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)."""
    return _enabled()


def _base() -> dict:
    out = {"chat_id": _CHAT_ID}
    if _TOPIC_ID:
        out["message_thread_id"] = _TOPIC_ID
    return out


def _post(method: str, data: dict, files=None, timeout: int = 15) -> bool:
    if not _enabled():
        return False
    try:
        if files:
            r = requests.post(f"{_API}/{method}", data=data, files=files, timeout=timeout)
        else:
            r = requests.post(f"{_API}/{method}", json=data, timeout=timeout)
        if not r.ok:
            logging.error("telegram %s failed %s: %s", method, r.status_code, r.text[:300])
        return r.ok
    except Exception as e:
        # The error text carries the URL, and the URL carries the bot token.
        logging.error("telegram %s error: %s", method, str(e).replace(_TOKEN, "***") if _TOKEN else e)
        return False


def send_plain(text: str) -> None:
    """One plain message to the group (long ones are cut, not split)."""
    if not _enabled():
        logging.info("telegram not configured, skipping: %s", (text or "")[:60])
        return
    if len(text) > _TEXT_MAX:
        text = text[:_TEXT_MAX - 20] + "\n\n... (cut short)"
    _post("sendMessage", {**_base(), "text": text, "disable_web_page_preview": True})


def mirror(customer: str, who: str, text: str) -> None:
    """Mirror a single DM line to the group. who is e.g. 'Client' or 'Bot'."""
    send_plain(f"💬 [{customer}]\n{who}: {text}")


def alert_owner(customer: str, reason: str, last_msg: str) -> None:
    """Ping the group when the bot is unsure or the question is unusual."""
    send_plain(
        f"⚠️ {_OWNER}, can you check this one?\n"
        f"Client: {customer}\n"
        f"Why: {reason}\n"
        f"Their message: {last_msg}"
    )


def lead_captured(customer: str, email: str, summary: str) -> None:
    """Ping the group when a client shares their email after a quote."""
    send_plain(
        f"✅ New lead ready for a formal quote!\n"
        f"Client: {customer}\n"
        f"Email: {email}\n\n"
        f"Summary of the chat:\n{summary}"
    )


def send_voice(path, caption: str = "") -> None:
    """An audio file to the group: as a voice message when it's M4A/OGG/MP3 (Telegram plays
    those inline), else as a document."""
    if not _enabled() or not path:
        return
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError:
        logging.warning("telegram: can't read %s", path)
        return
    method, field = (("sendVoice", "voice") if path.suffix.lower() in (".m4a", ".ogg", ".oga", ".mp3")
                     else ("sendDocument", "document"))
    _post(method, {**_base(), "caption": caption[:_CAPTION_MAX]},
          files={field: (path.name, data)}, timeout=60)


def send_files(items: list, caption: str = "") -> None:
    """Files to the group, one message each, the caption on the first: items are
    (bytes, filename). Pictures go as photos, anything else as a document."""
    if not _enabled():
        return
    for i, (data, name) in enumerate(items):
        photo = str(name).lower().endswith(_IMAGE_EXT) and len(data) <= 10 * 1024 * 1024
        method, field = ("sendPhoto", "photo") if photo else ("sendDocument", "document")
        data_fields = {**_base()}
        if i == 0 and caption:
            data_fields["caption"] = caption[:_CAPTION_MAX]
        if not _post(method, data_fields, files={field: (str(name), data)}, timeout=60) and photo:
            _post("sendDocument", data_fields, files={"document": (str(name), data)}, timeout=60)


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
            msg = upd.get("message") or upd.get("channel_post") or {}
            chat = msg.get("chat", {})
            if chat:
                key = (chat.get("id"), msg.get("message_thread_id"))
                seen[key] = chat.get("title") or chat.get("username") or chat.get("type")
        if not seen:
            print("No updates yet. Send a message in the group, then re-run.")
        for (cid, topic), title in seen.items():
            print(f"chat_id={cid}" + (f"  topic_id={topic}" if topic else "") + f"  ({title})")
    elif "--test" in sys.argv:
        send_plain("✅ Test message from the IG DM bot. Telegram is wired up!")
        print("sent (if configured)")
