"""Transcribe Instagram voice notes to text via ElevenLabs Speech-to-Text (Scribe).

Set ELEVENLABS_API_KEY in .env. If it's missing, transcription is skipped and the
caller gets None.
"""
from __future__ import annotations

import logging
import os

import requests
from dotenv import load_dotenv

load_dotenv(override=True)

_KEY = os.environ.get("ELEVENLABS_API_KEY", "").strip()
_STT_URL = "https://api.elevenlabs.io/v1/speech-to-text"
_MODEL = os.environ.get("ELEVENLABS_STT_MODEL", "scribe_v1").strip()


def _scribe(data: bytes, filename: str, mime: str) -> tuple:
    """(transcript or None, language code Scribe heard, e.g. "eng").
    Logs and returns (None, "") on a refused call; a network error propagates."""
    resp = requests.post(
        _STT_URL,
        headers={"xi-api-key": _KEY},
        data={"model_id": _MODEL},
        files={"file": (filename, data, mime)},
        timeout=60,
    )
    if not resp.ok:
        logging.error("elevenlabs STT failed %s: %s", resp.status_code, resp.text[:300])
        return None, ""
    body = resp.json() or {}
    text = (body.get("text") or "").strip()
    return (text or None), str(body.get("language_code") or "")


def transcribe_url(audio_url: str) -> str | None:
    """Download an audio attachment and return its transcript, or None on failure."""
    if not _KEY:
        logging.info("ELEVENLABS_API_KEY not set, skipping transcription")
        return None
    try:
        audio = requests.get(audio_url, timeout=20)
        audio.raise_for_status()
        return _scribe(audio.content, "voice.mp4", "audio/mp4")[0]
    except Exception:
        logging.exception("transcription error")
        return None
