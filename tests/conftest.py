"""Test setup: fake credentials, a throwaway state file, no background threads, no network.

Nothing here talks to Instagram, Claude, ElevenLabs or Telegram: every outside call a test
needs is replaced with monkeypatch.
"""
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

_TMP = tempfile.mkdtemp(prefix="igbot-tests-")
os.environ.update({
    "VERIFY_TOKEN": "test-verify",
    "PAGE_ACCESS_TOKEN": "test-page-token-123456",
    "IG_BUSINESS_ID": "17840000000000000",
    "APP_SECRET": "test-app-secret",
    "ANTHROPIC_API_KEY": "test-anthropic-key",
    "STATE_FILE": os.path.join(_TMP, "state.json"),
    "SITE": "https://www.example.com",
    "TELEGRAM_BOT_TOKEN": "",
    "TELEGRAM_CHAT_ID": "",
    "ELEVENLABS_API_KEY": "",
    "ELEVENLABS_VOICE_ID": "",
    "PUBLIC_BASE_URL": "",
    # app.py starts its sweeper and token watcher unless it thinks it's the reloader's child.
    "WERKZEUG_RUN_MAIN": "true",
})

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_state(tmp_path, monkeypatch):
    """Every test gets an empty state.json of its own."""
    import state
    monkeypatch.setattr(state, "STATE_PATH", tmp_path / "state.json")
    state._EXPECTED.clear()
    yield
    state._EXPECTED.clear()
