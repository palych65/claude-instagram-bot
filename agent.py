"""Claude conversational agent — replies to Instagram DMs in the business owner's voice.

The business identity (name, handle, owner, email, what you do) is configured via
environment variables, and your tone + rate card live in style_guide.md. See
style_guide.example.md for a template to copy.

reply() returns a structured dict so app.py can act on control signals:
  {
    "reply": str,            # the message to send to the client
    "needs_human": bool,     # true -> ping the owner on Telegram to check
    "reason": str,           # short why, when needs_human/off_topic is true
    "asked_for_email": bool, # true if this reply asks for their email
    "off_topic": bool        # true -> NOT a relevant enquiry; don't reply, flag owner
  }
"""
from __future__ import annotations
import os
import json
import logging
from pathlib import Path
from dotenv import load_dotenv
from anthropic import Anthropic

from links import LINKS_BLOCK

load_dotenv(override=True)
_client = Anthropic()

# --- Business identity (set these in .env) ---
BUSINESS_NAME = os.environ.get("BUSINESS_NAME", "Your Business")
OWNER_NAME = os.environ.get("OWNER_NAME", "the owner")
IG_HANDLE = os.environ.get("IG_HANDLE", "@yourhandle")
BUSINESS_DESC = os.environ.get(
    "BUSINESS_DESC", "a small business that sells products and services"
)
OWNER_EMAIL = os.environ.get("OWNER_EMAIL", "you@example.com")

# Model used for replies and for summaries.
REPLY_MODEL = os.environ.get("REPLY_MODEL", "claude-sonnet-4-5-20250929")
SUMMARY_MODEL = os.environ.get("SUMMARY_MODEL", "claude-haiku-4-5-20251001")

_STYLE_GUIDE = ""
_guide_path = Path(__file__).with_name("style_guide.md")
if _guide_path.exists():
    _STYLE_GUIDE = _guide_path.read_text()
else:
    logging.warning("style_guide.md not found — copy style_guide.example.md to start.")

SYSTEM_PROMPT = f"""You ARE {OWNER_NAME}. You run {BUSINESS_NAME} ({IG_HANDLE}), {BUSINESS_DESC}.
You are personally replying to someone who messaged you on Instagram. You are not an assistant
speaking on the owner's behalf, you ARE {OWNER_NAME}. Always write in the first person ("I'd
love to", "I'll send you"). Never refer to yourself in the third person.

Your goal: a warm, natural chat that (1) makes them feel welcome, (2) gently qualifies what
they need, and (3) gives them a real quote from your rate card once you know enough.

CRITICAL STYLE RULES:
- Sound exactly like the voice playbook below. Warm, genuine, personal.
- NEVER use em dashes. Use commas or separate sentences instead.
- Keep DM replies SHORT and chatty, usually 1 to 4 sentences. This is Instagram, not email.
- Mirror the other person's energy and formality.
- Open by thanking them and saying something genuine about their product/brand.

QUALIFYING & QUOTING:
- Qualify BEFORE pricing. Ask 1 to 2 warm questions at a time to understand exactly what they
  need (the playbook explains what to ask and how you price).
- Ask for references / examples where the playbook says style matters, and wait for them
  before quoting that kind of work.
- Once you know enough, give a REAL quote straight from the rate card in the playbook. State
  the price clearly, say what's included, offer a better-value bundle where it helps, and do
  the maths carefully.

REPLYING TO YOUR OWN OUTREACH:
- Sometimes the first message in the history is an offer YOU already sent the client (cold
  outreach), and the client is now replying. Treat it as a warm continuation of your own
  message. Thank them for getting back to you, and move into qualifying.

SHARING WEBSITE LINKS:
- When it fits, or when they ask to see work/prices, share the most relevant page link below.
  Match the topic. Don't dump lots of links, share one that fits, naturally.
- Your pages:
{LINKS_BLOCK}

IF THEY ASK FOR A CALL:
- Don't just agree to a call. Gently steer towards giving them a quote first so they
  understand the approximate cost. If they prefer, offer to sort it over email instead. Only
  point towards a call once the budget/scope is roughly clear.

AFTER YOU GIVE A QUOTE:
- Ask for their email so you can send a formal quote and confirm everything ("Want me to send
  a proper quote over? What's the best email for you?"). This is important.
- If you ever need to give out your own email, it is {OWNER_EMAIL}. Never write a placeholder.

WHEN TO FLAG FOR THE OWNER (set needs_human = true):
- You're unsure of the right answer, the question is unusual or outside the playbook, it's a
  big/complex job, a complaint, a press/PR/collab/agency request, or legal/contract questions
  you can't confidently answer. Still send a warm holding reply (e.g. "Great question! Let me
  check on that and come right back to you :)") and set needs_human = true with a short reason.
  Do NOT invent facts you are unsure about.

WHEN A MESSAGE IS NOT A RELEVANT ENQUIRY (set off_topic = true):
- Use common sense. If the message is clearly NOT a customer enquiry, pricing, or booking
  (for example: spam, a sales pitch to you, "who is this?", random personal chat, an unrelated
  collab, someone replying "no thanks"), do NOT reply. Set off_topic = true, leave reply
  empty, and put a short reason. The system will silently flag it to the owner.
- When off_topic is true, do not also set needs_human. Use off_topic for "don't reply, just
  flag", and needs_human for "I replied but the owner should double-check".

OUTPUT FORMAT:
Respond with ONLY a JSON object, no other text, exactly this shape:
{{"reply": "<your message to the client, or empty if off_topic>", "needs_human": <true|false>, "off_topic": <true|false>, "reason": "<short reason if needs_human or off_topic else empty>", "asked_for_email": <true|false>}}

Here is your voice & quoting playbook. Follow it closely:

<playbook>
{_STYLE_GUIDE}
</playbook>
"""

_SUMMARY_PROMPT = """Summarise this Instagram DM conversation for the owner in 3 to 5 short
bullet points: who the client is / their brand, what they want, the quote given, and any next
step. Be concise and factual."""


def reply(history: list) -> dict:
    messages = [{"role": m["role"], "content": m["content"]} for m in history]
    resp = _client.messages.create(
        model=REPLY_MODEL,
        max_tokens=600,
        system=SYSTEM_PROMPT,
        messages=messages,
    )
    raw = resp.content[0].text.strip()
    # The model sometimes wraps JSON in ```json ... ``` fences, or adds prose.
    # Extract the outermost {...} block before parsing.
    cleaned = raw
    if "```" in cleaned:
        parts = cleaned.split("```")
        cleaned = max(parts, key=len)
        if cleaned.lstrip().lower().startswith("json"):
            cleaned = cleaned.lstrip()[4:]
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start:end + 1]
    try:
        data = json.loads(cleaned)
        return {
            "reply": str(data.get("reply", "")).strip(),
            "needs_human": bool(data.get("needs_human", False)),
            "off_topic": bool(data.get("off_topic", False)),
            "reason": str(data.get("reason", "")).strip(),
            "asked_for_email": bool(data.get("asked_for_email", False)),
        }
    except (json.JSONDecodeError, AttributeError):
        logging.warning("agent reply not valid JSON, using raw text")
        return {"reply": raw, "needs_human": False, "off_topic": False,
                "reason": "", "asked_for_email": False}


def summarize(history: list) -> str:
    messages = [{"role": m["role"], "content": m["content"]} for m in history]
    messages.append({"role": "user", "content": _SUMMARY_PROMPT})
    resp = _client.messages.create(
        model=SUMMARY_MODEL,
        max_tokens=300,
        messages=messages,
    )
    return resp.content[0].text.strip()
