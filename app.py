from __future__ import annotations

import os
import re
import hmac
import hashlib
import logging
from flask import Flask, request, abort
import requests
from dotenv import load_dotenv

from agent import reply as agent_reply, summarize as agent_summarize
from triggers import matches_keyword
from transcribe import transcribe_url
import notify
from state import (
    get_user,
    record_message,
    is_new_conversation,
    last_message_role,
    human_took_over,
    turn_count,
    recent_assistant_texts,
    bot_was_active,
    owner_messaged,
    set_flag,
    get_flag,
    MAX_TURNS,
)

load_dotenv(override=True)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

VERIFY_TOKEN = os.environ["VERIFY_TOKEN"]
PAGE_ACCESS_TOKEN = os.environ["PAGE_ACCESS_TOKEN"]
IG_BUSINESS_ID = os.environ["IG_BUSINESS_ID"]
APP_SECRET = os.environ["APP_SECRET"]
GRAPH_VERSION = "v21.0"
SKIP_SIG_VERIFY = os.environ.get("SKIP_SIG_VERIFY", "").lower() in ("1", "true", "yes")

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

app = Flask(__name__)


def _verify_signature(payload: bytes, sig_header) -> bool:
    if not sig_header or not sig_header.startswith("sha256="):
        logging.warning("missing/bad signature header: %r", sig_header)
        return SKIP_SIG_VERIFY
    expected = hmac.new(APP_SECRET.encode(), payload, hashlib.sha256).hexdigest()
    received = sig_header.split("=", 1)[1]
    ok = hmac.compare_digest(expected, received)
    if not ok:
        logging.warning("signature mismatch: expected=%s… received=%s…",
                        expected[:12], received[:12])
    return True if SKIP_SIG_VERIFY else ok


def send_dm(recipient_id: str, text: str) -> None:
    url = f"https://graph.instagram.com/{GRAPH_VERSION}/{IG_BUSINESS_ID}/messages"
    body = {"recipient": {"id": recipient_id}, "message": {"text": text}}
    r = requests.post(url, params={"access_token": PAGE_ACCESS_TOKEN}, json=body, timeout=10)
    if r.ok:
        logging.info("sent DM to %s", recipient_id)
    else:
        logging.error("send_dm failed %s: %s", r.status_code, r.text)


def get_username(igsid: str) -> str:
    """Best-effort human-friendly handle for Telegram messages. Cached in state."""
    cached = get_flag(igsid, "username", "")
    if cached:
        return cached
    try:
        url = f"https://graph.instagram.com/{GRAPH_VERSION}/{igsid}"
        r = requests.get(url, params={"fields": "username", "access_token": PAGE_ACCESS_TOKEN}, timeout=8)
        if r.ok:
            name = (r.json() or {}).get("username")
            if name:
                set_flag(igsid, "username", name)
                return name
    except Exception:
        logging.exception("username lookup failed")
    return igsid[-6:]


def extract_inbound(msg: dict) -> tuple[str | None, bool]:
    """Return (text, was_voice). Transcribes audio attachments via ElevenLabs."""
    text = msg.get("text")
    if text:
        return text, False
    for att in msg.get("attachments") or []:
        if att.get("type") in ("audio", "voice"):
            url = (att.get("payload") or {}).get("url")
            if url:
                transcript = transcribe_url(url)
                return transcript, True
    return None, False


def should_engage(sender_id: str, text: str) -> tuple[bool, str]:
    """Decide whether to run the agent on this inbound message.

    Engages when:
      - the bot is already mid-conversation, OR
      - the owner sent something first (a cold offer / outreach) and the client is
        now replying, OR
      - it's a fresh inbound message that hits a trigger keyword.
    Stays silent when the owner has stepped into an active bot chat (human takeover).
    Relevance of an offer-reply is judged by the agent (it can stay quiet and just
    flag the owner for clearly off-topic messages).
    """
    if human_took_over(sender_id):
        return False, "human took over"
    if turn_count(sender_id) >= MAX_TURNS:
        return False, "max turns reached"
    if bot_was_active(sender_id):
        return True, "continuing active bot conversation"
    if owner_messaged(sender_id):
        return True, "client replying to owner's offer"
    if matches_keyword(text):
        return True, "keyword match, starting conversation"
    return False, "no keyword, not yet engaged"


def _is_echo_from_bot(customer_id: str, text: str) -> bool:
    return text in recent_assistant_texts(customer_id, n=3)


@app.get("/webhook")
def verify():
    if (request.args.get("hub.mode") == "subscribe"
            and request.args.get("hub.verify_token") == VERIFY_TOKEN):
        return request.args.get("hub.challenge", ""), 200
    abort(403)


@app.post("/webhook")
def receive():
    if not _verify_signature(request.get_data(), request.headers.get("X-Hub-Signature-256")):
        abort(403)

    data = request.get_json(silent=True) or {}
    for entry in data.get("entry", []):
        for event in entry.get("messaging", []):
            msg = event.get("message") or {}

            # ---- Outbound echo (bot- or human-sent from our IG) ----
            if msg.get("is_echo"):
                text = msg.get("text")
                customer_id = (event.get("recipient") or {}).get("id")
                if not text or not customer_id:
                    continue
                if _is_echo_from_bot(customer_id, text):
                    continue
                # The owner typed this manually in Instagram. Two cases:
                #  - Stepped into a chat the BOT was already handling -> taking over,
                #    so the bot backs off this thread.
                #  - Messaged/offered first with no prior bot activity (cold
                #    outreach) -> keep the bot enabled so it can handle the reply.
                taking_over = bot_was_active(customer_id)
                record_message(customer_id, "assistant", text,
                               from_human_owner=taking_over, manual=True)
                if taking_over:
                    logging.info("owner took over active chat -> backing off %s", customer_id)
                    notify.mirror(get_username(customer_id), "Owner (manual, bot off)", text)
                else:
                    logging.info("owner sent offer/outreach -> bot stays ready %s", customer_id)
                    notify.mirror(get_username(customer_id), "Owner (offer sent)", text)
                continue

            # ---- Inbound from a customer ----
            sender_id = (event.get("sender") or {}).get("id")
            if not sender_id:
                continue

            text, was_voice = extract_inbound(msg)

            if was_voice and not text:
                # Voice note we couldn't transcribe.
                if not human_took_over(sender_id):
                    fallback = ("So sorry, I couldn't quite catch that voice note! "
                                "Could you pop it in a quick message for me? :)")
                    send_dm(sender_id, fallback)
                    record_message(sender_id, "assistant", fallback)
                continue
            if not text:
                continue  # non-text attachment we don't handle (image/story/etc.)

            customer = get_username(sender_id)
            notify.mirror(customer, "Client (voice note)" if was_voice else "Client", text)

            engage, reason = should_engage(sender_id, text)
            record_message(sender_id, "user", text)

            if not engage:
                logging.info("skip %s: %s", sender_id, reason)
                continue

            try:
                user = get_user(sender_id)
                result = agent_reply(user["messages"])

                # Not a relevant enquiry (e.g. spam, "who is this?", personal chat).
                # Stay silent and flag the owner to handle it themselves.
                if result.get("off_topic"):
                    logging.info("off-topic from %s -> flagging owner, not replying", sender_id)
                    notify.alert_owner(
                        customer,
                        result.get("reason") or "not a relevant enquiry, please review",
                        text,
                    )
                    continue

                response = result["reply"]
                if response:
                    send_dm(sender_id, response)
                    record_message(sender_id, "assistant", response)
                    notify.mirror(customer, "Bot", response)

                if result.get("asked_for_email"):
                    set_flag(sender_id, "asked_email", True)

                if result.get("needs_human"):
                    notify.alert_owner(customer, result.get("reason", "unsure"), text)

                # Email captured after a quote -> ping the owner with summary (once).
                if EMAIL_RE.search(text) and not get_flag(sender_id, "lead_notified"):
                    email = EMAIL_RE.search(text).group(0)
                    summary = agent_summarize(get_user(sender_id)["messages"])
                    notify.lead_captured(customer, email, summary)
                    set_flag(sender_id, "lead_notified", True)
            except Exception:
                logging.exception("agent error for sender=%s", sender_id)

    return "ok", 200


@app.get("/")
def health():
    return "ok", 200


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
