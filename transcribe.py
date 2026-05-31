"""Transcribe Instagram voice notes to text via ElevenLabs Speech-to-Text (Scribe).

Set ELEVENLABS_API_KEY in .env. If it's missing, transcription is skipped and the
caller gets None.
"""
from __future__ import annotations
import os
import logging
import requests
from dotenv import load_dotenv

load_dotenv(override=True)

_KEY = os.environ.get("ELEVENLABS_API_KEY", "").strip()
_STT_URL = "https://api.elevenlabs.io/v1/speech-to-text"


def transcribe_url(audio_url: str) -> str | None:
    """Download an audio attachment and return its transcript, or None on failure."""
    if not _KEY:
        logging.info("ELEVENLABS_API_KEY not set, skipping transcription")
        return None
    try:
        audio = requests.get(audio_url, timeout=20)
        audio.raise_for_status()
        resp = requests.post(
            _STT_URL,
            headers={"xi-api-key": _KEY},
            data={"model_id": "scribe_v1"},
            files={"file": ("voice.mp4", audio.content, "audio/mp4")},
            timeout=60,
        )
        if not resp.ok:
            logging.error("elevenlabs STT failed %s: %s", resp.status_code, resp.text)
            return None
        text = (resp.json() or {}).get("text", "").strip()
        return text or None
    except Exception:
        logging.exception("transcription error")
        return None
