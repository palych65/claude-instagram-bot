"""Sending Instagram DMs (text, voice notes, photos, videos and PDFs), in one place.

Every DM the bot sends goes through here, so the 1,000-character limit, the 24-hour
messaging window, an expired token and the bot's own echoes are handled the same way
for all of them.

  python igsend.py      # check the access token
"""
from __future__ import annotations

import logging
import os
import random
import re
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"), override=True)

GRAPH_VERSION = os.environ.get("GRAPH_VERSION", "v21.0")

# Instagram lets a business message someone only within 24 hours of their last message
# to it. Outside that, the Graph API answers error code 10 with subcode 2534022
# (Instagram; 2018278 is Messenger's), "This message is sent outside of allowed window".
WINDOW_CLOSED = ("Outside Instagram's 24-hour window: their last message was over 24 hours "
                 "ago, so it can't go until they write again.")
_WINDOW_SUBCODES = (2534022, 2018278)

_EXPIRED = ("Instagram access token has expired. Generate a new one in "
            "the Meta dashboard and update PAGE_ACCESS_TOKEN in .env.")

# Instagram refuses a text DM over 1,000 characters (error 2534038). A longer reply goes
# as several DMs (split_dm), each under PART_MAX, split where a person would split it:
# between paragraphs, else between sentences.
DM_LIMIT = 1000
PART_MAX = 950


def _cfg() -> tuple:
    """Read credentials at call time so a refreshed token (igtoken.py) is picked up."""
    return (os.environ.get("PAGE_ACCESS_TOKEN", ""),
            os.environ.get("IG_BUSINESS_ID", ""))


def dm_length(text: str) -> int:
    """Its length as Instagram counts it, to be safe: an emoji is 2 (UTF-16 code units)."""
    return len((text or "").encode("utf-16-le")) // 2


def _words(text: str, limit: int) -> list:
    out, cur = [], ""
    for w in text.split(" "):
        cand = f"{cur} {w}" if cur else w
        if cur and dm_length(cand) > limit:
            out.append(cur)
            cur = w
        else:
            cur = cand
        while dm_length(cur) > limit:                    # one "word" longer than a DM (a long link)
            cut = limit
            while dm_length(cur[:cut]) > limit:
                cut -= 1
            out.append(cur[:cut])
            cur = cur[cut:]
    return out + ([cur] if cur else [])


def split_dm(text: str, limit: int = PART_MAX) -> list:
    """The DMs a text goes as: itself when Instagram takes it (up to DM_LIMIT), else parts of at most
    `limit`, split between paragraphs, else between sentences, else between words. In order."""
    text = (text or "").strip()
    if dm_length(text) <= DM_LIMIT:
        return [text]
    units = []                                           # (piece, what joins it to the one before)
    for para in [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]:
        sep = "\n\n"
        if dm_length(para) <= limit:
            units.append((para, sep))
            continue
        for line in [x for x in para.split("\n") if x.strip()]:          # a list: its lines
            pieces = [line] if dm_length(line) <= limit else \
                [x for x in re.split(r"(?<=[.!?…])\s+", line) if x.strip()]
            for piece in pieces:
                for chunk in ([piece] if dm_length(piece) <= limit else _words(piece, limit)):
                    units.append((chunk, sep))
                    sep = " "
            sep = "\n"
    parts, cur = [], ""
    for piece, sep in units:
        cand = f"{cur}{sep}{piece}" if cur else piece
        if cur and dm_length(cand) > limit:
            parts.append(cur)
            cur = piece
        else:
            cur = cand
    if cur:
        parts.append(cur)
    return [x.strip() for x in parts if x.strip()]


def send_dm(recipient_id: str, text: str) -> tuple:
    """Send an Instagram DM. Returns (ok, error_message). A text over Instagram's 1,000
    characters goes as several DMs (send_text, which also notes each one's echo)."""
    if dm_length(text) > DM_LIMIT:
        went, err, _ = send_text(recipient_id, text)
        return went, err
    return _send_message(recipient_id, {"text": text}, "dm")


def send_text(recipient_id: str, text: str) -> tuple:
    """Send a text DM the way every caller should: each DM it goes as (split_dm) is noted
    before it's sent (state.expect_echo), so its echo is known for the bot's and never taken
    for the owner typing, then sent in order, a few seconds apart. A part after the first
    that fails is tried once more (not when the token or the 24-hour window is the reason).
    Returns (went, error, the parts that reached them): went is True when every part did,
    which an echo can say even if the send itself reported an error."""
    import state
    parts = split_dm(text)
    entries = [state.expect_echo(recipient_id, p) for p in parts]
    sent, err = [], ""
    for i, (part, entry) in enumerate(zip(parts, entries)):
        if i:
            time.sleep(random.uniform(1.5, 3.0))
        tries = 1 if i == 0 else 2
        for t in range(tries):
            try:
                ok, err = _send_message(recipient_id, {"text": part}, "dm")
            except Exception as e:
                ok, err = False, f"network error: {e}"
            if ok or err in (_EXPIRED, WINDOW_CLOSED) or t == tries - 1:
                break
            time.sleep(3)
        if state.echo_sent(entry, ok, err):
            sent.append(part)
            continue
        for rest in entries[i + 1:]:
            state.echo_sent(rest, False, "not sent")
        break
    if len(parts) > 1:
        if len(sent) == len(parts):
            logging.info("DM to %s was %d characters: it went as %d messages", recipient_id, dm_length(text), len(parts))
        else:
            logging.error("DM to %s: only %d of its %d parts went (%s)", recipient_id, len(sent), len(parts), err[:160])
    return len(sent) == len(parts), err, sent


def send_audio(recipient_id: str, url: str) -> tuple:
    """Send an audio attachment (a voice note) that Instagram fetches from a public URL.
    Instagram takes aac, m4a, wav or mp4, up to 25 MB. Returns (ok, error_message)."""
    message = {"attachment": {"type": "audio", "payload": {"url": url}}}
    return _send_message(recipient_id, message, "audio", timeout=60)


# Our kinds -> Instagram's attachment types (a PDF goes as a "file").
_ATTACHMENT_TYPES = {"image": "image", "video": "video", "pdf": "file"}


def send_attachment(recipient_id: str, kind: str, url: str) -> tuple:
    """Send a photo, video or PDF that Instagram fetches from a public URL. kind: "image",
    "video" or "pdf". Instagram takes JPEG/PNG photos up to 8 MB, videos and PDFs up to
    25 MB, one per message. A photo goes in the plural "attachments" form, and in the
    singular once more only if Instagram calls the plural a parameter error.
    Returns (ok, error_message)."""
    ig_type = _ATTACHMENT_TYPES.get(kind)
    if not ig_type:
        return False, f"Instagram can't take a {kind or 'file'} attachment"
    if not url:
        return False, "no public link for the file (PUBLIC_BASE_URL isn't set)"
    timeout = 90 if kind == "video" else 60
    single = {"attachment": {"type": ig_type, "payload": {"url": url}}}
    if ig_type != "image":                           # audio, video and file: the singular "attachment"
        return _send_message(recipient_id, single, kind, timeout=timeout)
    plural = {"attachments": [{"type": "image", "payload": {"url": url}}]}
    ok, err, r = _post(recipient_id, plural, kind, timeout)
    if ok:
        return True, ""
    if not _form_refused(r):
        return False, err
    logging.warning("Instagram refused the plural \"attachments\" form for an image to %s: trying the "
                    "singular \"attachment\" once", recipient_id)
    ok, err, _ = _post(recipient_id, single, kind, timeout)
    return ok, err


def _send_message(recipient_id: str, message: dict, kind: str, timeout: int = 15) -> tuple:
    ok, err, _ = _post(recipient_id, message, kind, timeout)
    return ok, err


def _post(recipient_id: str, message: dict, kind: str, timeout: int = 15) -> tuple:
    """One request to Instagram's messages endpoint: (ok, error_message, the response,
    None when there was none)."""
    token, ig_id = _cfg()
    if not token or not ig_id:
        return False, "Instagram credentials missing", None
    url = f"https://graph.instagram.com/{GRAPH_VERSION}/{ig_id}/messages"
    body = {"recipient": {"id": recipient_id}, "message": message}
    try:
        r = requests.post(url, params={"access_token": token}, json=body, timeout=timeout)
    except Exception as e:
        why = redact(str(e), token)                  # (the error text carries the URL, token and all)
        logging.warning("send_%s network error: %s", kind, why)
        return False, f"network error: {why}", None
    if r.ok:
        logging.info("sent %s to %s", kind, recipient_id)
        return True, "", r
    detail = r.text[:300]
    logging.error("send_%s failed %s: %s", kind, r.status_code, detail)
    if _expired(r):
        return False, _EXPIRED, r
    if _outside_window(r):
        return False, WINDOW_CLOSED, r
    return False, f"Instagram API {r.status_code}: {detail[:160]}", r


def redact(text: str, token: str = "") -> str:
    """The access token out of an error text (a failed request's URL carries it)."""
    text = re.sub(r"access_token=[^&\s)'\"]+", "access_token=***", str(text or ""))
    return text.replace(token, "***") if token and len(token) >= 8 else text


def _error(r) -> dict:
    """The "error" object of a Graph API answer, {} if it has none."""
    try:
        err = (r.json() or {}).get("error") or {}
    except (ValueError, AttributeError):
        err = {}
    return err if isinstance(err, dict) else {}


def _expired(r) -> bool:
    detail = (getattr(r, "text", "") or "")[:300]
    return "Session has expired" in detail or "access token" in detail.lower()


def _form_refused(r) -> bool:
    """Did Instagram refuse the request's shape (a parameter error: HTTP 400 with
    OAuthException code 100, or a 400 naming "attachments"), not the token or the 24-hour
    window? False with no response (a network error: it may have gone) and for any other
    status (a 5xx may have gone through too)."""
    if r is None or getattr(r, "ok", False) or _expired(r) or _outside_window(r):
        return False
    err = _error(r)
    if err.get("code") == 190:                       # (the token, however it's worded)
        return False
    if r.status_code != 400 or err.get("is_transient"):
        return False
    if err.get("code") == 100:
        return True
    return "attachments" in str(err.get("message", "")).lower() or "attachments" in (r.text or "")[:600].lower()


def _outside_window(r) -> bool:
    """True if Instagram refused the message for the 24-hour messaging window."""
    err = _error(r)
    return (err.get("error_subcode") in _WINDOW_SUBCODES
            or "allowed window" in str(err.get("message", "")).lower()
            or "allowed window" in (r.text or "").lower())


def token_status() -> tuple:
    """(ok, message): quick health check of the Instagram access token."""
    token, _ = _cfg()
    if not token:
        return False, "PAGE_ACCESS_TOKEN not set"
    try:
        r = requests.get(f"https://graph.instagram.com/{GRAPH_VERSION}/me",
                         params={"fields": "username", "access_token": token},
                         timeout=15)
    except Exception as e:
        return False, f"network error: {redact(str(e), token)}"
    if r.ok:
        return True, "@" + (r.json() or {}).get("username", "?")
    if "Session has expired" in r.text:
        return False, "token EXPIRED, regenerate in Meta dashboard"
    return False, f"HTTP {r.status_code}: {r.text[:140]}"


if __name__ == "__main__":
    ok, msg = token_status()
    print(("OK   " if ok else "FAIL ") + msg)
