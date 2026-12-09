"""The webhook end to end, with Instagram, Claude and Telegram replaced."""
import hashlib
import hmac
import json
import os

import pytest

import state


@pytest.fixture
def app_mod(monkeypatch):
    import app

    class _R:
        ok = True

        def __init__(self, payload):
            self._p = payload

        def json(self):
            return self._p

    def fake_get(url, params=None, timeout=None):
        if "conversations" in url:
            return _R({"data": []})                     # no earlier Instagram history
        return _R({"username": "brandco"})

    monkeypatch.setattr(app.requests, "get", fake_get)
    monkeypatch.setattr(app, "_triage_later", lambda *a: None)
    return app


def _post(client, payload):
    body = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(os.environ["APP_SECRET"].encode(), body, hashlib.sha256).hexdigest()
    return client.post("/webhook", data=body, headers={"X-Hub-Signature-256": sig,
                                                       "Content-Type": "application/json"})


def _inbound(sender, text, mid="m1"):
    return {"entry": [{"messaging": [{"sender": {"id": sender}, "recipient": {"id": "me"},
                                      "message": {"mid": mid, "text": text}}]}]}


def _echo(recipient, text, mid="e1"):
    return {"entry": [{"messaging": [{"sender": {"id": "me"}, "recipient": {"id": recipient},
                                      "message": {"mid": mid, "text": text, "is_echo": True}}]}]}


def test_bad_signature_is_refused(app_mod):
    r = app_mod.app.test_client().post("/webhook", data=b"{}", headers={"X-Hub-Signature-256": "sha256=00"})
    assert r.status_code == 403


def test_verify_handshake(app_mod):
    c = app_mod.app.test_client()
    r = c.get("/webhook", query_string={"hub.mode": "subscribe", "hub.verify_token": "test-verify",
                                        "hub.challenge": "42"})
    assert r.status_code == 200 and r.data == b"42"


def test_keyword_message_schedules_a_reply(app_mod):
    r = _post(app_mod.app.test_client(), _inbound("c1", "Hi, what are your prices for product photos?"))
    assert r.status_code == 200
    assert state.has_pending("c1")
    assert state.get_user("c1")["messages"][-1]["role"] == "user"


def test_no_keyword_message_is_not_scheduled(app_mod):
    _post(app_mod.app.test_client(), _inbound("c2", "love your feed!"))
    assert not state.has_pending("c2")


def test_owner_typing_in_a_bot_chat_switches_the_bot_off(app_mod):
    state.record_message("c3", "user", "how much?")
    state.record_message("c3", "assistant", "Bot reply here")
    state.schedule_reply("c3", 10 ** 12)
    _post(app_mod.app.test_client(), _echo("c3", "I'll take it from here, thanks!"))
    assert state.human_took_over("c3")
    assert not state.has_pending("c3")


def test_owner_cold_outreach_keeps_the_bot_ready(app_mod):
    c = app_mod.app.test_client()
    _post(c, _echo("c4", "Hi! I'd love to offer you a shoot for your new range"))
    assert not state.human_took_over("c4")
    _post(c, _inbound("c4", "Oh lovely, tell me more"))     # no keyword needed: it's a reply to us
    assert state.has_pending("c4")


def test_bot_echo_is_not_taken_for_the_owner(app_mod):
    state.record_message("c5", "user", "price?")
    entry = state.expect_echo("c5", "It's 50 for one")
    state.echo_sent(entry, True)
    _post(app_mod.app.test_client(), _echo("c5", "It's 50 for one"))
    assert not state.human_took_over("c5")


def test_generate_and_send_records_only_what_went(app_mod, monkeypatch):
    state.record_message("c6", "user", "How much for 10 photos?")
    monkeypatch.setattr(app_mod, "agent_reply", lambda *a, **k: {
        "reply": "Lovely! It's 300 for ten.", "needs_human": False, "off_topic": False,
        "automated": False, "reason": "", "asked_for_email": False, "voice_note": False})
    sent = []
    monkeypatch.setattr(app_mod.igsend, "send_text", lambda rid, text: (sent.append(text) or (True, "", [text])))
    app_mod.generate_and_send("c6")
    assert sent == ["Lovely! It's 300 for ten."]
    assert state.get_user("c6")["messages"][-1]["content"] == "Lovely! It's 300 for ten."

    monkeypatch.setattr(app_mod.igsend, "send_text", lambda rid, text: (False, "Instagram API 500", []))
    state.record_message("c6", "user", "And 20?")
    n = len(state.get_user("c6")["messages"])
    app_mod.generate_and_send("c6")
    assert len(state.get_user("c6")["messages"]) == n       # a failed send is not recorded as said


def test_model_pause_keeps_the_reply_owed(app_mod, monkeypatch):
    import datetime as dt
    import models

    def paused(*a, **k):
        raise models.ModelUnavailable(dt.datetime.now() + dt.timedelta(minutes=5), "rate limited")

    state.record_message("c7", "user", "price?")
    monkeypatch.setattr(app_mod, "agent_reply", paused)
    app_mod.generate_and_send("c7")
    assert state.has_pending("c7")
