"""Every Claude call goes through here: two model tiers and one safe helper.

  SMART - SMART_MODEL (default claude-opus-5-5) at SMART_EFFORT (default xhigh).
          Anything a client will read: DM replies, voice note scripts.
  FAST  - FAST_MODEL (default claude-haiku-5-5) at FAST_EFFORT (default low).
          High-volume triage: is this first message an enquiry at all?

complete() returns the reply text (or a dict with as_json=True). When Claude can't be
used for a while (rate limited, overloaded, network down), it raises ModelUnavailable
with a time to retry after: app.py keeps the reply owed and tries again then, rather
than dropping it.

With adaptive thinking the response carries thinking blocks before the text, so
resp.content[0].text is unsafe. Always go through complete() / extract_text().
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import os
import threading
import time
from pathlib import Path

import anthropic
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"), override=True)

SMART_MODEL = os.environ.get("SMART_MODEL", "claude-opus-5-5")
FAST_MODEL = os.environ.get("FAST_MODEL", "claude-haiku-5-5")
SMART_EFFORT = os.environ.get("SMART_EFFORT", "xhigh")    # low | medium | high | xhigh | max
FAST_EFFORT = os.environ.get("FAST_EFFORT", "low")

# Server-side refusal fallback: if the model declines a request, the API runs it again on a
# fallback model inside the same call. "default" lets the API pick by refusal category; set
# MODEL_FALLBACKS= (empty) in .env to turn it off. Sent only to models that support it.
FALLBACKS = os.environ.get("MODEL_FALLBACKS", "default").strip()
_FALLBACK_BETA = "server-side-fallback-2026-07-01"
_FALLBACK_MODELS = ("claude-opus-5", "claude-sonnet-5-5", "claude-fable-5", "claude-mythos-5")

# Older models that take neither adaptive thinking nor an effort level.
_NO_EFFORT = ("claude-haiku-4", "claude-sonnet-4-5", "claude-3")

HOLD_SECONDS = 5 * 60          # how long to wait after a failure that gives no retry-after
NOTIFY_EVERY = 60 * 60         # tell Telegram about a pause at most this often

_client = None
_client_lock = threading.Lock()
_last_notice = {"at": 0.0}


class ModelUnavailable(RuntimeError):
    """Claude can't be used until `until`. Callers that would otherwise lose work (an
    unanswered DM) catch this, keep the work and retry after `until`."""

    def __init__(self, until: dt.datetime, why: str):
        super().__init__(f"Claude unavailable until {until:%a %H:%M}: {why}")
        self.until = until
        self.why = why


def _api():
    global _client
    with _client_lock:
        if _client is None:
            _client = anthropic.Anthropic()
        return _client


def extract_text(resp) -> str:
    """The text blocks of a response, joined. Thinking blocks are skipped."""
    parts = []
    for block in getattr(resp, "content", []) or []:
        if getattr(block, "type", None) == "text":
            parts.append(block.text)
    return "".join(parts).strip()


def parse_json_loose(raw: str) -> dict:
    """A JSON object out of model output that may be fenced (```json) or have prose around it."""
    cleaned = (raw or "").strip()
    # Fenced blocks first (longest first), then the whole text: a model that adds an
    # explanation after its ```json block must not lose the JSON to the prose.
    fenced = cleaned.split("```")[1::2] if "```" in cleaned else []
    for chunk in sorted(fenced, key=len, reverse=True) + [cleaned]:
        chunk = chunk.lstrip()
        if chunk.lower().startswith("json"):
            chunk = chunk[4:]
        start, end = chunk.find("{"), chunk.rfind("}")
        if start == -1 or end <= start:
            continue
        try:
            out = json.loads(chunk[start:end + 1])
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(out, dict):
            return out
    logging.warning("could not parse JSON from model output")
    return {}


def complete(system: str, messages: list, *, max_tokens: int = 16000,
             smart: bool = True, as_json: bool = False, model: str = "",
             effort: str = ""):
    """One entry point for every Claude call. Returns str, or a dict if as_json ({} when
    the output isn't JSON).

    Raises ModelUnavailable when Claude is rate limited, overloaded or unreachable (after
    the SDK's own retries), and RuntimeError when the model declined the request. Other
    API errors (a bad model id, a bad key) propagate as the SDK's own exceptions.
    """
    model = model or (SMART_MODEL if smart else FAST_MODEL)
    kwargs = {"model": model, "max_tokens": max_tokens, "messages": messages}
    if system:
        kwargs["system"] = system
    if not model.startswith(_NO_EFFORT):
        kwargs["thinking"] = {"type": "adaptive"}
        kwargs["output_config"] = {"effort": effort or (SMART_EFFORT if smart else FAST_EFFORT)}
    if FALLBACKS and model.startswith(_FALLBACK_MODELS):
        kwargs["extra_headers"] = {"anthropic-beta": _FALLBACK_BETA}
        kwargs["extra_body"] = {"fallbacks": FALLBACKS}
    try:
        resp = _api().messages.create(**kwargs)
    except anthropic.RateLimitError as e:
        raise _hold(e, "rate limited")
    except anthropic.InternalServerError as e:       # 5xx, including 529 overloaded
        raise _hold(e, f"API error {e.status_code}")
    except anthropic.APIConnectionError as e:
        raise _hold(e, "can't reach the API")
    if getattr(resp, "stop_reason", None) == "refusal":
        details = getattr(resp, "stop_details", None)
        why = getattr(details, "category", None) or "no category"
        raise RuntimeError(f"the model declined this request ({why})")
    if getattr(resp, "stop_reason", None) == "max_tokens":
        logging.warning("model output hit max_tokens (%d); it may be cut short", max_tokens)
    text = extract_text(resp)
    return parse_json_loose(text) if as_json else text


def _retry_after(e) -> float:
    try:
        return float(e.response.headers.get("retry-after") or 0)
    except (AttributeError, TypeError, ValueError):
        return 0.0


def _hold(e, why: str) -> ModelUnavailable:
    """The ModelUnavailable to raise, with a time to retry after. Tells Telegram once an hour."""
    wait = max(_retry_after(e), 60.0) if _retry_after(e) else HOLD_SECONDS
    until = dt.datetime.now() + dt.timedelta(seconds=wait)
    logging.warning("Claude %s, holding until %s: %s", why, until, str(e)[:200])
    if time.time() - _last_notice["at"] > NOTIFY_EVERY:
        _last_notice["at"] = time.time()
        try:
            import notify
            notify.send_plain(f"⏸ Claude is {why}, so Instagram replies are on hold until "
                              f"{until:%H:%M}. Nothing is dropped: they go out after that.")
        except Exception:
            logging.debug("pause notice failed", exc_info=True)
    return ModelUnavailable(until, why)
