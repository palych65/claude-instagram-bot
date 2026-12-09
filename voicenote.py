"""Process voice note: you explain how working with you goes, in your own (cloned) voice.

Sent once per Instagram conversation, before the client hears the price (usually as the
bot's 2nd or 3rd message). Flow:
  1. write_script() - Claude writes a spoken script tailored to this client, following
                      process_guide.md, in the natural style of voice_note.md (a
                      transcript of a real voice note of yours, ums and all).
  2. synthesize()   - ElevenLabs renders it with your voice clone (ELEVENLABS_VOICE_ID).
  3. deliver()      - app.py serves the WAV at PUBLIC_BASE_URL/voice/<name> and Instagram
                      fetches it from there as an audio attachment; once it's there, it is
                      recorded in the thread like any DM we send.
make() does 1 and 2; deliver() does 3. A script that names a price or a date is written
once more, and if it still does, no voice note goes (the text reply carries those).

Needs in .env: ELEVENLABS_VOICE_API_KEY (falls back to ELEVENLABS_API_KEY),
ELEVENLABS_VOICE_ID and PUBLIC_BASE_URL. If any is missing, enabled() is False and the
bot carries on in text only.

  python voicenote.py                     # preview for a made-up enquiry (nothing sent)
  python voicenote.py <igsid|@username>   # preview for a real thread from state.json
  python voicenote.py <igsid|@user> --send   # make it and send it to that thread
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import Optional

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"), override=True)
import models  # noqa: E402  (after .env is loaded)

_HERE = Path(__file__).resolve().parent

API_KEY = (os.environ.get("ELEVENLABS_VOICE_API_KEY", "").strip()
           or os.environ.get("ELEVENLABS_API_KEY", "").strip())
VOICE_ID = os.environ.get("ELEVENLABS_VOICE_ID", "").strip()
MODEL_ID = os.environ.get("ELEVENLABS_MODEL", "eleven_v4").strip()
PUBLIC_BASE_URL = os.environ.get("PUBLIC_BASE_URL", "").strip().rstrip("/")
VOICE_DIR = Path(os.environ.get("VOICE_NOTES_DIR", "") or _HERE / "voice_notes")

BUSINESS_NAME = os.environ.get("BUSINESS_NAME", "Your Business")
OWNER_NAME = os.environ.get("OWNER_NAME", "the owner")
BUSINESS_DESC = os.environ.get("BUSINESS_DESC", "a small business that sells products and services")

# Low stability sounds livelier and more like a real voice note; tune to your clone.
VOICE_STABILITY = float(os.environ.get("VOICE_STABILITY", "0.22"))
VOICE_SIMILARITY = float(os.environ.get("VOICE_SIMILARITY", "0.23"))
VOICE_LANGUAGE_CODE = os.environ.get("VOICE_LANGUAGE", "en")
# Instagram audio attachments take aac, m4a, wav or mp4 (not mp3), so ask ElevenLabs for
# WAV directly and skip ffmpeg. 24 kHz is plenty for a voice note.
OUTPUT_FORMAT = os.environ.get("ELEVENLABS_OUTPUT_FORMAT", "wav_24000")
MAX_BYTES = 25 * 1024 * 1024      # Instagram's audio attachment limit
KEEP_DAYS = 14                    # Instagram copies the file on send; keep a while

# Every audio tag the script may use; anything else in brackets is stripped. No pace tags:
# [speedy]/[rushed] made whole stretches sound rushed, and [slowly]/[pause] dragged. The
# pace comes from the writing: one flowing ramble, no gaps.
ALLOWED_TAGS = ("[chuckling]", "[laughing]")
MAX_TAGS = 1
_TAG_RE = re.compile(r"\[([^\[\]\n]{1,40})\]")

PRICE_RE = re.compile(r"[£$€]\s?\d|\b\d[\d,.]*\s?(?:gbp|usd|eur|pounds|dollars|euros)\b", re.I)
_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}\.wav$")

# How a sent voice note (ours or a client's) is recorded in the conversation history.
HISTORY_PREFIX = "(voice note) "

# deliver() refusing one because another reached them after it was made.
SENT_SINCE = "They've had a voice note since this one was made"
_SENDING = threading.Lock()     # one voice note goes out at a time: the check and the send can't cross

_PROCESS_PATH = _HERE / "process_guide.md"
_EXAMPLE_PATH = _HERE / "voice_note.md"

_SCRIPT_PROMPT = """You are {owner}, of {business}: {desc}.
You're recording a quick, casual Instagram voice note to a potential client, explaining
how working with you goes, before you tell them your price.

Write exactly what you'll say. It is read out by a text-to-speech clone of your own voice,
so write it as speech, not as a message.

TAILOR IT TO THIS CLIENT, from the conversation you're given: what they've told you they
need, their products or project, whether they've already sent references or a brief.
Mention their actual products or project where it comes naturally. Don't invent anything
about them; where something isn't known, keep that part general.

THE PROCESS. Cover it in this order, and skip anything that doesn't apply:
<process>
{process}
</process>

NEVER mention a price, a date, a turnaround time or your address. Don't say the price is
coming in a text, just talk about the process. Never offer a call or a meeting, and never
mention a discount: the text reply answers those.

HOW IT MUST SOUND, the most important part: you thinking out loud into your phone, warm and
a bit rambling, like the example below if there is one.
- Natural fillers ("um", "uh", "you know", "sort of", "so yeah") and the odd stumble: a
  repeated word ("the, the"), a restart, a slightly clumsy phrase you don't go back and fix.
  This is what makes it sound real, so don't tidy them away.
- Long run-on sentences joined with "and", "so", "then". Mostly commas, few full stops. It
  should not read like a written explanation.
- Write it as ONE paragraph with no line breaks and no "..." (both turn into long gaps in
  the audio).
- Write 2 or 3 words you'd lean on in CAPITALS.
- Audio tags: optional, at most one, and only {tags}. No other bracketed text, no stage
  directions.
- No em dashes, no emoji, no lists, no headings.

LENGTH: about 220 to 320 words counting the fillers, roughly a minute and a half.
Open along the lines of "Hi, I just wanted to send you a quick message explaining how it all
works" (vary it; use their first name once if you know it). Close warmly. No sign-off with
your name.

Reply with ONLY the transcript.{example}
"""


def _read(path: Path) -> str:
    """A guide file as it is on disk now (an edit applies with no restart), "" if missing."""
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def enabled() -> bool:
    return bool(API_KEY and VOICE_ID and PUBLIC_BASE_URL)


def eligible(messages: list, already_sent: bool) -> bool:
    """Can this conversation still get the process voice note? Once per conversation, and
    only BEFORE the price: if one has already gone out (from the bot or the owner by hand),
    the moment has passed."""
    if already_sent or not enabled():
        return False
    return not any(m["role"] == "assistant" and PRICE_RE.search(m.get("content", ""))
                   for m in messages)


def _norm_tag(inner: str) -> str:
    return "[" + " ".join(inner.lower().split()) + "]"


def clean_script(raw: str) -> str:
    """Tidy model output into something safe to synthesise."""
    text = (raw or "").strip().strip("`").strip()
    if len(text) > 1 and text[0] == text[-1] == '"':
        text = text[1:-1].strip()
    for a, b in (("—", ", "), ("–", ", "), ("‘", "'"), ("’", "'"),
                 ("“", '"'), ("”", '"'), ("…", "...")):
        text = text.replace(a, b)

    kept = 0

    def _tag(m):
        nonlocal kept
        tag = _norm_tag(m.group(1))
        if tag in ALLOWED_TAGS and kept < MAX_TAGS:
            kept += 1
            return tag
        return ""

    text = _TAG_RE.sub(_tag, text)
    # Line breaks and "..." become long silences in the audio: keep it flowing.
    text = re.sub(r"\s*\.{3,}\s*", ", ", text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r" ([,.?!])", r"\1", text).replace(",,", ",").strip()
    return re.sub(r",$", ".", text)


def spoken(script: str) -> str:
    """The script without audio tags, for the chat history and the Telegram mirror."""
    text = _TAG_RE.sub("", script)
    return re.sub(r" ([,.?!])", r"\1", re.sub(r"[ \t]+", " ", text)).strip()


def _transcript(messages: list) -> str:
    return "\n\n".join(
        f"{'Client' if m['role'] == 'user' else 'Me'}: {m['content']}"
        for m in messages)


def _system() -> str:
    example = _read(_EXAMPLE_PATH)
    if example:
        example = ("\n\nEXAMPLE, a real voice note of mine (style reference, don't copy it word for "
                   f"word):\n<example>\n{example}\n</example>")
    process = _read(_PROCESS_PATH) or "Explain the steps from first enquiry to delivery, in order."
    return _SCRIPT_PROMPT.format(owner=OWNER_NAME, business=BUSINESS_NAME, desc=BUSINESS_DESC,
                                 process=process, tags=" ".join(ALLOWED_TAGS), example=example)


def write_script(messages: list, context: str = "", text_reply: str = "",
                 instruction: str = "", fix: str = "") -> str:
    """Claude writes the voice note, tailored to this conversation. '' on failure.
    instruction: what you asked this one to say, in your words. fix: what was wrong with
    the last script (script_problems), for the one rewrite."""
    parts = ["THE CONVERSATION SO FAR:\n\n" + _transcript(messages)]
    if context:
        parts.append("WHAT I KNOW ABOUT THIS CLIENT:\n" + context)
    if text_reply:
        parts.append("THE TEXT I'M SENDING RIGHT AFTER THIS VOICE NOTE (don't repeat it, "
                     "don't contradict it):\n" + text_reply)
    if (instruction or "").strip():
        parts.append("WHAT I WANT THIS VOICE NOTE TO SAY:\n" + instruction.strip() + "\n"
                     "Do what it asks, in the same spoken style; where it clashes with the rules "
                     "above, it wins. Only say a price, date or figure that's given here, exactly "
                     "as given.")
    if fix:
        parts.append("YOUR LAST SCRIPT FOR THIS VOICE NOTE COULDN'T BE USED. What was wrong with it:\n- " + fix
                     + "\nWrite it again, the same in every other way, fixing only that.")
    parts.append("Now write the voice note transcript.")
    try:
        raw = models.complete(_system(), [{"role": "user", "content": "\n\n".join(parts)}], smart=True)
    except Exception as e:
        logging.warning("voice note script failed: %s", e)
        return ""
    return clean_script(raw)


def _prune() -> None:
    cutoff = time.time() - KEEP_DAYS * 86400
    for p in VOICE_DIR.glob("*"):
        try:
            if p.stat().st_mtime < cutoff:
                p.unlink()
        except OSError:
            pass


def synthesize(script: str) -> Optional[Path]:
    """Render the script with your cloned voice. Returns the WAV path, or None."""
    if not (API_KEY and VOICE_ID) or not script.strip():
        return None
    VOICE_DIR.mkdir(parents=True, exist_ok=True)
    _prune()
    payload = {
        "text": script,
        "model_id": MODEL_ID,
        "language_code": VOICE_LANGUAGE_CODE,
        "voice_settings": {"stability": VOICE_STABILITY,
                           "similarity_boost": VOICE_SIMILARITY},
    }
    try:
        r = requests.post(
            f"https://api.elevenlabs.io/v1/text-to-speech/{VOICE_ID}",
            params={"output_format": OUTPUT_FORMAT},
            headers={"xi-api-key": API_KEY, "Content-Type": "application/json"},
            json=payload, timeout=180)
    except Exception as e:
        logging.warning("voice note: ElevenLabs call failed: %s", e)
        return None
    if not r.ok:
        logging.warning("voice note: ElevenLabs HTTP %s: %s", r.status_code, r.text[:300])
        return None
    if r.content[:4] != b"RIFF" or len(r.content) > MAX_BYTES:
        logging.warning("voice note: unusable audio (%d bytes)", len(r.content))
        return None
    path = VOICE_DIR / f"{secrets.token_urlsafe(18)}.wav"
    path.write_bytes(r.content)
    logging.info("voice note saved %s (%d KB)", path.name, len(r.content) // 1024)
    return path


def to_m4a(path: Path) -> Optional[Path]:
    """AAC copy for Telegram, which plays M4A as a voice message but WAV only as a file.
    macOS's built-in afconvert, else ffmpeg if installed. None if neither works."""
    out = Path(path).with_suffix(".m4a")
    if Path("/usr/bin/afconvert").exists():
        cmd = ["/usr/bin/afconvert", "-f", "m4af", "-d", "aac", "-b", "64000", str(path), str(out)]
    elif shutil.which("ffmpeg"):
        cmd = [shutil.which("ffmpeg"), "-y", "-loglevel", "error", "-i", str(path),
               "-c:a", "aac", "-b:a", "64k", str(out)]
    else:
        return None
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=60)
        return out
    except Exception as e:
        logging.warning("voice note: m4a conversion failed: %s", e)
        return None


def public_url(path: Path) -> str:
    return f"{PUBLIC_BASE_URL}/voice/{path.name}"


def file_for(name: str) -> Optional[Path]:
    """The stored voice note app.py should serve for /voice/<name>, if any."""
    if not _NAME_RE.match(name or ""):
        return None
    path = VOICE_DIR / name
    return path if path.is_file() else None


def seconds(path: Path) -> float:
    """Roughly how long a WAV plays, from its header. 0.0 if it can't be read."""
    try:
        with wave.open(str(path), "rb") as w:
            return round(w.getnframes() / float(w.getframerate()), 1)
    except Exception:
        try:                                     # 16-bit mono at 24 kHz, as OUTPUT_FORMAT asks
            return round(max(Path(path).stat().st_size - 44, 0) / 48000.0, 1)
        except OSError:
            return 0.0


_A_DATE = re.compile(r"\b(?:(?:mon|tues|wednes|thurs|fri|satur|sun)day|\d{1,2}(?:st|nd|rd|th)?(?: of)? (?:jan|feb|mar|"
                     r"apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*|the \d{1,2}(?:st|nd|rd|th))\b", re.I)


def script_problems(script: str, instruction: str = "") -> list:
    """What's wrong with a voice note script, checked without Claude (the process voice note
    goes out with nobody reviewing it): a price, or a day or date. Your own instruction for
    this one wins (prices and dates are yours to give). Never raises."""
    if (instruction or "").strip() or not script:
        return []
    out = []
    try:
        text = spoken(script)
        if PRICE_RE.search(text):
            out.append("It says a price. A voice note never does: the price is in the text that follows it.")
        dates = [m.group(0) for m in _A_DATE.finditer(text)]
        if dates:
            out.append(f"It names a day or date ({', '.join(dict.fromkeys(dates))}). A voice note never does.")
    except Exception:
        logging.warning("voice note: rule check failed", exc_info=True)
    return out


def make(messages: list, context: str = "", text_reply: str = "",
         instruction: str = "", why: list = None) -> Optional[dict]:
    """Write a voice note for these messages and have ElevenLabs say it, not sent:
    {"script" (with audio tags), "spoken", "wav", "seconds"}, or None (the log says why;
    so does `why`, a list it appends the reason to)."""
    script = write_script(messages, context, text_reply, instruction)
    if not script:
        logging.warning("voice note: no script, so nothing recorded")
        if why is not None:
            why.append("its script couldn't be written")
        return None
    bad = script_problems(script, instruction)
    if bad:
        logging.info("voice note script broke the rules, written again (%s)", " / ".join(b[:120] for b in bad))
        script = write_script(messages, context, text_reply, instruction, fix="\n- ".join(bad))
        bad = script_problems(script, instruction) if script else bad
        if bad or not script:
            logging.warning("voice note script still breaks the rules, so none is sent: %s", (script or "")[:400])
            if why is not None:
                why.append("its script named a price or a date, even after a rewrite")
            return None
    path = synthesize(script)
    if not path:
        if why is not None:
            why.append("ElevenLabs couldn't record it")
        return None
    return {"script": script, "spoken": spoken(script), "wav": path, "seconds": seconds(path)}


def last_sent(ig_id: str) -> str:
    """When this Instagram client last got a voice note from us: the time of its entry in
    state.json (ISO), "before" when only the voice_note_sent flag says so, "" for never.
    Never raises."""
    try:
        import state
        u = state.get_user(str(ig_id or "")) or {}
        ts = [m.get("ts") or "before" for m in u.get("messages") or [] if m.get("role") == "assistant"
              and str(m.get("content") or "").startswith(HISTORY_PREFIX)]
        if ts:
            return ts[-1]
        return "before" if (u.get("flags") or {}).get("voice_note_sent") else ""
    except Exception:
        logging.debug("voice note: earlier ones unknown", exc_info=True)
        return ""


def deliver(ig_id: str, spoken_text: str, wav, seen: Optional[str] = None) -> tuple:
    """Send a voice note from make() on Instagram and, once it's there, record it in
    state.json (as our message, plus the voice_note_sent flag). Returns (ok, error in plain
    words). Never raises. seen: what last_sent() said when this one was made ("" for none
    yet); if another has reached them since, this one isn't sent: (False, SENT_SINCE...).
    None sends it regardless."""
    ig_id, said = str(ig_id or ""), (spoken_text or "").strip()
    try:
        if not ig_id or not said:
            return False, "no Instagram thread or no script for the voice note"
        if not PUBLIC_BASE_URL:
            return False, "PUBLIC_BASE_URL isn't set, so Instagram can't fetch the voice note"
        path = file_for(Path(str(wav or "")).name)
        if not path or path.resolve() != Path(str(wav)).resolve():
            return False, "the voice note's recording isn't in voice_notes/ any more, so make it again"
        import igsend
        import state
    except Exception as e:
        logging.exception("voice note to %s failed", ig_id)
        return False, f"something went wrong sending it ({e})"
    with _SENDING:
        if seen is not None and last_sent(ig_id) != seen:
            logging.info("voice note to %s not sent: they've had one since it was made", ig_id)
            return False, SENT_SINCE + "."
        try:
            ok, err = igsend.send_audio(ig_id, public_url(path))
        except Exception as e:
            logging.exception("voice note to %s failed", ig_id)
            return False, f"something went wrong sending it ({e})"
        if ok:
            try:
                state.record_message(ig_id, "assistant", HISTORY_PREFIX + said)
                state.set_flag(ig_id, "voice_note_sent", True)
            except Exception:
                logging.exception("voice note to %s sent but not saved in state.json", ig_id)
    if not ok:
        logging.warning("voice note to %s not delivered: %s", ig_id, err)
        return False, err or "Instagram didn't take it"
    logging.info("voice note sent to %s (%s)", ig_id, path.name)
    return True, ""


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO)
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    sender = None
    if args:
        import state
        sender = state.find_sender(args[0])
        user = state.get_user(sender) if sender else None
        if not user:
            sys.exit(f"no conversation for {args[0]} in state.json")
        history = [m for m in user["messages"] if m.get("content")]
    else:
        history = [
            {"role": "user", "content": "Hi! We're a small skincare brand launching a new serum "
             "and moisturiser. Could you tell me a bit about how you work and your prices?"},
            {"role": "assistant", "content": "Thank you so much for reaching out, congratulations "
             "on the launch! What do you have in mind, and do you have any references?"},
            {"role": "user", "content": "Not many references yet to be honest, we'd love you to "
             "help with the look."},
        ]
    made = make(history)
    if not made:
        sys.exit("no voice note made (see the log above)")
    print("\n" + made["script"] + "\n")
    print(f"{len(made['spoken'].split())} spoken words, about {made['seconds']}s, saved {made['wav']}")
    if "--send" in sys.argv:
        if not sender:
            sys.exit("--send needs a thread: python voicenote.py <igsid|@username> --send")
        ok, err = deliver(sender, made["spoken"], made["wav"])
        print("sent" if ok else f"not sent: {err}")
