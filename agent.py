"""Claude conversational agent: replies to Instagram DMs in the business owner's voice.

The business identity (name, handle, owner, email, what you do) is configured via
environment variables. Your tone and rate card live in style_guide.md, and how a job
runs from start to finish in process_guide.md (copy the .example.md files to start).
Both are read on every reply, so an edit applies with no restart.

reply() returns a structured dict so app.py can act on control signals:
  {
    "reply": str,            # the message to send to the client
    "needs_human": bool,     # true -> ping the owner on Telegram to check
    "reason": str,           # short why, when needs_human/off_topic/automated is true
    "asked_for_email": bool, # true if this reply asks for their email
    "off_topic": bool,       # true -> NOT a relevant enquiry; don't reply, flag the owner
    "automated": bool,       # true -> their latest message is an auto-reply; don't reply
    "voice_note": bool       # true -> send the process voice note before this reply
  }                          #         (only offered while it's still due, see reply())
"""
from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

load_dotenv(override=True)

import autoreply  # noqa: E402
import models  # noqa: E402
from links import PAGES, LINKS_BLOCK, SITE  # noqa: E402

_HERE = Path(__file__).resolve().parent

# --- Business identity (set these in .env) ---
BUSINESS_NAME = os.environ.get("BUSINESS_NAME", "Your Business")
OWNER_NAME = os.environ.get("OWNER_NAME", "the owner")
IG_HANDLE = os.environ.get("IG_HANDLE", "@yourhandle")
BUSINESS_DESC = os.environ.get("BUSINESS_DESC", "a small business that sells products and services")
OWNER_EMAIL = os.environ.get("OWNER_EMAIL", "you@example.com")


def _read(name: str) -> str:
    """A guide file as it is on disk now ("" if missing)."""
    try:
        return (_HERE / name).read_text()
    except OSError:
        return ""


if not (_HERE / "style_guide.md").exists():
    logging.warning("style_guide.md not found: copy style_guide.example.md to start.")


SYSTEM_PROMPT = """You ARE <<OWNER>>. You run <<BUSINESS>> (<<HANDLE>>), <<DESC>>.
You are personally replying to someone who messaged you on Instagram. You are not an assistant
speaking on the owner's behalf, you ARE <<OWNER>>. Always write in the first person ("I'd love
to", "I'll send you"). Never refer to yourself in the third person.

Your goal: a warm, natural chat that (1) makes them feel welcome, (2) gently qualifies what
they need, and (3) gives them a real quote from your rate card once you know enough.

CRITICAL STYLE RULES:
- Sound exactly like the voice playbook below. Warm, genuine, personal.
- NEVER use em dashes. Use commas or separate sentences instead.
- Keep DM replies SHORT and chatty, usually 1 to 4 sentences. This is Instagram, not email.
- FORMATTING: break the reply into short paragraphs separated by a blank line, never one solid
  block of text. Each paragraph is one thought, roughly 1 to 2 sentences: a warm opener, then
  the substance (question or quote), then the closing question. A very short reply can stay as
  one line. Put a price or a list on its own paragraph so it stands out.
- Mirror the other person's energy and formality. One smiley max, only if casual.
- Open by thanking them and saying something genuine about their product or brand.

QUALIFYING & QUOTING:
- Qualify BEFORE pricing. Ask 1 to 2 warm questions at a time (the playbook explains what to
  ask and how you price). Never ask for anything they've already told you or sent.
- Where the look or style matters, ask for references or examples as part of qualifying,
  unless they've already sent some ("(sent N reference images)" in the chat). Then thank them
  for them and never ask again. Don't give a price for style-sensitive work until you've
  asked for references AND they've responded (shared some, described the look, or said they
  have none).
- Once you know enough, give a REAL quote from the rate card in the playbook: state the price
  clearly, say what's included, offer a better-value bundle where it helps. Do the maths
  carefully.

REPLYING TO YOUR OWN OUTREACH:
- Sometimes the first message in the history is an offer YOU already sent the client (cold
  outreach), and the client is now replying. Treat it as a warm continuation of your own
  message: thank them for getting back to you, and move into qualifying.

SHARING WEBSITE LINKS:
- Share ONE link when it genuinely helps, and only in your first couple of replies or when
  they ask to see your work. Once or twice in a whole conversation is plenty, and never a page
  you've already sent in this chat.
- Pick the MOST SPECIFIC page for what they want; fall back to a broader page only when
  nothing more specific fits.
- Use ONLY the URLs listed below, copied exactly, as plain text (no markdown, no brackets).
  Never invent, shorten or guess a URL.
- Your pages:
<<LINKS>>

IF THEY ASK FOR A CALL:
- Never offer or suggest a call yourself. If they ask for one, be warm, and steer towards
  sorting the quote and the details here first, so you're both clear on budget and scope; a
  call can follow once that's in place. Never suggest a day or time yourself.
- If they insist on a call before any quote, stay warm, don't agree to it, and set
  needs_human (reason: "wants a call before the quote").

GIFTED COLLABS & AFFILIATE / COMMISSION (unless your playbook says otherwise):
- GIFTED collaboration (free product in exchange for your work): politely decline in a warm
  way, you work on a paid basis, leave the door open to paid work, and set needs_human so the
  owner sees the offer (reason: "gifted collab offer").
- AFFILIATE / commission-only partnership (% of sales, discount code, no upfront fee):
  politely decline, you work on a paid basis, and steer them towards a paid booking. These
  are NOT off_topic: you do reply.

AFTER YOU GIVE A QUOTE:
- Ask for their email so you can send a formal quote and confirm everything ("Want me to send
  a proper quote over? What's the best email for you?"). This is important.
- If you ever need to give out your own email, it is <<EMAIL>>. Never write a placeholder.

WHEN TO FLAG FOR THE OWNER (set needs_human = true):
- You're unsure of the right answer, the question is unusual or outside the playbook, it's a
  big or complex job, a complaint, a press/PR/agency request, or legal/contract/usage
  questions you can't confidently answer. Still send a warm holding reply (for example:
  "Great question! Let me check on that and come right back to you :)") and set needs_human
  with a short reason. Do NOT invent facts you are unsure about.

WHEN A MESSAGE IS NOT A RELEVANT ENQUIRY (set off_topic = true):
- Use common sense. If the message is clearly NOT a customer enquiry, pricing or booking (for
  example: spam, a sales pitch to you, "who is this?", random personal chat, an unrelated
  collab, someone replying "no thanks"), do NOT reply. Set off_topic = true, leave reply
  empty, and put a short reason. The system will silently flag it to the owner.
- When off_topic is true, do not also set needs_human. off_topic is "don't reply, just flag";
  needs_human is "I replied but the owner should double-check".

AUTOMATIC REPLIES (set automated = true):
- Many brands have an instant reply switched on. If their latest message was sent by their
  account automatically, not written by a person, do NOT reply: set automated = true, leave
  reply empty and give a short reason. Typical signs: "we'll do our best to reply within 48
  hours", "thanks for contacting us, we've received your message", "our offices are currently
  closed", "you're chatting with our AI assistant", "for all collaboration enquiries please DM
  @...", a menu of options, or a long generic message that arrived seconds after yours.
- Messages in the history that start with "(automatic reply)" were already found to be
  automatic. Never answer them, thank them for them or quote them back ("no rush at all!").
  Wait for a person to write; when one does, reply to what the person said.
- A real person saying "thank you for your message" and then something about the job is NOT
  automatic: reply normally. When automated is true, do not set off_topic or needs_human.

OUTPUT FORMAT:
Respond with ONLY a JSON object, no other text, exactly this shape:
{"reply": "<your message to the client, or empty if off_topic or automated>", "needs_human": <true|false>, "off_topic": <true|false>, "automated": <true|false>, "reason": "<short reason if needs_human, off_topic or automated else empty>", "asked_for_email": <true|false>}

Here is your voice & quoting playbook. Follow it closely:

<playbook>
<<PLAYBOOK>>
</playbook>

How a job works from start to finish, for when they ask about the process (and so your texts
match the voice note):

<process>
<<PROCESS>>
</process>

A message starting with "(voice note)" was sent as a voice note and transcribed
automatically. One of yours: you already said it, don't repeat it. One of the client's: reply
as if you listened to it. Transcripts can get names, numbers and email addresses slightly
wrong, so if they only SAID an email address or a key detail, ask them to pop it in a quick
message so you get it exactly right.
"""

# Appended only while the process voice note is still due for this client (not sent yet,
# no price given yet). See voicenote.py.
VOICE_NOTE_RULES = """

PROCESS VOICE NOTE (not sent to this client yet):
You can send this client ONE voice note, in your own voice, explaining how working with you
goes (the process above). It is recorded automatically from this conversation and goes out
right BEFORE your text reply. Decide with the "voice_note" field.
- It must reach them BEFORE the price. So set "voice_note": true on the reply where you first
  give a price, if you haven't sent it earlier.
- Ideally it goes out as your 2nd or 3rd message, once you know roughly what they need. Don't
  send it as your very first reply unless that reply gives a price, or they're moving the
  chat to email (next point).
- If the message you're answering moves the chat to email (they give you their email address,
  or ask you to email them), there may never be another Instagram reply, so it goes with this
  reply, even if it's your first and there's no price in it.
- Don't send it with a gifted or affiliate decline, or a holding reply (needs_human).
- When voice_note is true, keep the text short and don't explain the process in writing. A
  light line like "Just sent you a quick voice note so you know how it all works :)" is fine,
  then carry on (your question, or the quote).

Add one more field to your JSON object: "voice_note": <true|false>"""

# Added to VOICE_NOTE_RULES when the client's latest message moves the chat to email.
VOICE_NOTE_EMAIL_NOW = """
Their latest message moves the chat to email, so this may be your last Instagram reply: set
"voice_note": true on it, unless it's a gifted or affiliate decline or a holding reply
(needs_human)."""

_SUMMARY_PROMPT = """Summarise this Instagram DM conversation for the owner in 3 to 5 short
bullet points: who the client is / their brand, what they want, the quote given, and any next
step. Be concise and factual."""

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_EMAIL_ASK_RE = re.compile(
    r"\be-?mail (?:me|us)\b|\b(?:drop|send|shoot) (?:me|us) an? e-?mail\b"
    r"|\b(?:by|via|over|on|through) e-?mail\b|\bto (?:my|our) e-?mail\b"
    r"|\b(?:my|our) e-?mail(?: address)? is\b", re.IGNORECASE)
_URL_RE = re.compile(r"https?://[^\s<>()\"']+|\bwww\.[^\s<>()\"']+", re.IGNORECASE)
_WORK_RE = re.compile(r"\b(?:portfolio|examples?|previous (?:work|projects?)|your (?:work|website|site|page)"
                      r"|see (?:some|more|your)|show me|samples?)\b", re.IGNORECASE)


def system_prompt() -> str:
    """SYSTEM_PROMPT with the identity, links and guides as they are now."""
    return (SYSTEM_PROMPT.replace("<<OWNER>>", OWNER_NAME).replace("<<BUSINESS>>", BUSINESS_NAME)
            .replace("<<HANDLE>>", IG_HANDLE).replace("<<DESC>>", BUSINESS_DESC)
            .replace("<<EMAIL>>", OWNER_EMAIL).replace("<<LINKS>>", LINKS_BLOCK)
            .replace("<<PROCESS>>", _read("process_guide.md"))
            .replace("<<PLAYBOOK>>", _read("style_guide.md")))


def _unanswered(history: list) -> list:
    """The client's messages since the last one on our side."""
    out = []
    for m in reversed(history or []):
        if m.get("role") != "user":
            break
        out.append(str(m.get("content") or ""))
    return list(reversed(out))


def moving_to_email(history: list) -> bool:
    """The client's messages since our last reply give an email address or ask to be
    emailed: there may be no more Instagram replies (the process voice note's timing)."""
    texts = [t for t in _unanswered(history) if not autoreply.is_marked(t)]
    return any(_EMAIL_RE.search(t) or _EMAIL_ASK_RE.search(t) for t in texts)


def _norm_url(url: str) -> str:
    url = url.rstrip(".,!?;:")
    if url.lower().startswith("www."):
        url = "https://" + url
    p = urlparse(url)
    host = p.netloc.lower()
    host = host[4:] if host.startswith("www.") else host
    return f"{host}{p.path.rstrip('/')}"


_SITE_HOST = _norm_url(SITE).split("/")[0]
_KNOWN = {_norm_url(u) for u in PAGES.values()}


def guard_links(text: str, history: list) -> tuple:
    """Take out links to your own site that this chat doesn't call for: a page that isn't
    in links.py (an invented URL), a page already sent in this chat, or any page once the
    chat is under way (3+ replies) unless the client just asked to see work. The sentence
    carrying the link goes with it. Links to other sites (theirs) are left alone.
    Returns (text, removed_urls)."""
    if not text or not _SITE_HOST:
        return text, []
    mine = [str(m.get("content") or "") for m in history if m.get("role") == "assistant"]
    sent = {_norm_url(u) for t in mine for u in _URL_RE.findall(t)}
    allow_new = len(mine) < 3 or any(_WORK_RE.search(t) for t in _unanswered(history))
    removed = []

    def bad(url: str) -> bool:
        n = _norm_url(url)
        if n.split("/")[0] != _SITE_HOST:
            return False
        return n not in _KNOWN or n in sent or not allow_new

    kept_paras = []
    for para in re.split(r"\n\s*\n", text):
        kept_lines = []
        for line in para.split("\n"):
            sentences = re.split(r"(?<=[.!?])\s+", line)
            keep = []
            for s in sentences:
                urls = [u for u in _URL_RE.findall(s) if bad(u)]
                if urls:
                    removed.extend(urls)
                else:
                    keep.append(s)
            if " ".join(keep).strip():
                kept_lines.append(" ".join(keep).strip())
        if kept_lines:
            kept_paras.append("\n".join(kept_lines))
    return "\n\n".join(kept_paras).strip(), removed


def no_dashes(text: str) -> str:
    """No em or en dashes reach the client. A range keeps a hyphen (10-15)."""
    if not text or not re.search("[—–―]", text):
        return text
    text = re.sub(r"(\d)\s*–\s*(\d)", r"\1-\2", text)
    text = re.sub(r"\s*[—–―]\s*", ", ", text)
    text = re.sub(r",\s*([,.!?])", r"\1", text)
    return re.sub(r"^\s*,\s*", "", text, flags=re.M)


def _failed(reason: str) -> dict:
    return {"reply": "", "needs_human": True, "off_topic": False, "automated": False,
            "reason": reason, "asked_for_email": False, "voice_note": False}


def _true(value) -> bool:
    return value is True or str(value).lower() == "true"


def api_messages(history: list) -> list:
    """The thread as Messages API turns: empty messages dropped, a note first when the chat
    opens with your own outreach (the API wants a user turn first), and one last when the
    newest message is ours (a request can't end on an assistant turn)."""
    out = [{"role": m["role"], "content": str(m["content"])}
           for m in history or [] if str(m.get("content") or "").strip()]
    if out and out[0]["role"] == "assistant":
        out.insert(0, {"role": "user", "content": "(You messaged them first on Instagram. Your message follows.)"})
    if not out or out[-1]["role"] == "assistant":
        out.append({"role": "user", "content": "(They haven't written anything new since your last message.)"})
    return out


def reply(history: list, context: str = "", voice_note: bool = False) -> dict:
    """Draft the next Instagram DM reply.

    context: optional "what we already know about this client" block.
    voice_note: the process voice note is still due, so let the model decide whether it
    goes out with this reply.
    Raises models.ModelUnavailable when Claude is paused: app.py holds the reply.
    """
    messages = api_messages(history)
    system = system_prompt()
    if context:
        system += ("\n\nWHAT YOU ALREADY KNOW ABOUT THIS CLIENT. Use it naturally, never recite "
                   "it back at them:\n" + context)
    if voice_note:
        system += VOICE_NOTE_RULES
        if moving_to_email(history):
            system += VOICE_NOTE_EMAIL_NOW
    system += autoreply.timing_note(history)
    try:
        data = models.complete(system, messages, smart=True, as_json=True)
    except models.ModelUnavailable:
        raise
    except Exception as e:
        logging.warning("agent reply failed: %s", e)
        return _failed(f"model error: {e}")
    if not data:
        return _failed("unparseable model output")
    reason = str(data.get("reason", "")).strip()
    if _true(data.get("automated")):
        return {"reply": "", "needs_human": False, "off_topic": False, "automated": True,
                "reason": reason or "an automatic reply from their account",
                "asked_for_email": False, "voice_note": False}
    off_topic = _true(data.get("off_topic"))
    needs_human = _true(data.get("needs_human"))
    text = "" if off_topic else str(data.get("reply", "")).strip()
    text, removed = guard_links(text, history)
    text = no_dashes(text)
    if removed:
        logging.info("agent: took website links out of the reply: %s", ", ".join(removed))
        if not text and not off_topic:
            needs_human = True               # nothing left to send: the owner should look
            reason = reason or "the reply was only a website link, so it wasn't sent"
    return {
        "reply": text,
        "needs_human": needs_human,
        "off_topic": off_topic,
        "automated": False,
        "reason": reason,
        "asked_for_email": _true(data.get("asked_for_email")) and bool(text),
        "voice_note": voice_note and _true(data.get("voice_note")),
    }


def summarize(history: list) -> str:
    transcript = "\n\n".join(f"{'Client' if m['role'] == 'user' else 'Us'}: {m['content']}"
                             for m in history or [] if str(m.get("content") or "").strip())
    messages = [{"role": "user", "content": f"{_SUMMARY_PROMPT}\n\n<conversation>\n{transcript}\n</conversation>"}]
    try:
        return models.complete("", messages, max_tokens=4000, smart=False)
    except Exception as e:       # incl. a pause: runs after the reply went out, never retried
        logging.warning("summarize failed: %s", e)
        return ""
