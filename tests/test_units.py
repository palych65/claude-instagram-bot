"""Unit tests for the pieces that decide what reaches a client."""
from datetime import datetime, timedelta, timezone

import pytest

import agent
import autoreply
import igsend
import models
import state
import voicenote


def _ts(seconds_ago: float, now: datetime) -> str:
    return (now - timedelta(seconds=seconds_ago)).isoformat()


# ---- autoreply ----

def test_autoreply_wording_right_after_our_message():
    now = datetime.now(timezone.utc)
    msgs = [{"role": "assistant", "content": "Hi! I'd love to help with your launch.", "ts": _ts(30, now)}]
    auto, why = autoreply.looks_automated(msgs, "Thanks for your message! We'll get back to you within 48 hours.", now=now)
    assert auto and "48 hours" in why


def test_autoreply_same_words_hours_later_is_a_person():
    now = datetime.now(timezone.utc)
    msgs = [{"role": "assistant", "content": "Hi!", "ts": _ts(6 * 3600, now)}]
    assert autoreply.looks_automated(msgs, "We'll get back to you within 48 hours", now=now) == (False, "")


def test_autoreply_live_chat_is_never_automatic():
    now = datetime.now(timezone.utc)
    msgs = [{"role": "user", "content": "hello", "ts": _ts(60, now)},
            {"role": "assistant", "content": "Hi!", "ts": _ts(5, now)}]
    assert not autoreply.looks_automated(msgs, "x" * 200, now=now)[0]


def test_autoreply_timing_note():
    now = datetime.now(timezone.utc)
    msgs = [{"role": "assistant", "content": "Hi", "ts": _ts(40, now)},
            {"role": "user", "content": "Auto text", "ts": _ts(35, now)}]
    assert "TIMING" in autoreply.timing_note(msgs)


# ---- igsend.split_dm ----

def test_split_dm_short_text_is_one_message():
    assert igsend.split_dm("Hello there") == ["Hello there"]


def test_split_dm_long_text_splits_between_paragraphs_under_the_limit():
    paras = [("Sentence number %d is here. " % i) * 12 for i in range(6)]
    text = "\n\n".join(p.strip() for p in paras)
    parts = igsend.split_dm(text)
    assert len(parts) > 1
    assert all(igsend.dm_length(p) <= igsend.PART_MAX for p in parts)
    assert " ".join(" ".join(parts).split()) == " ".join(text.split())


def test_dm_length_counts_emoji_as_two():
    assert igsend.dm_length("a😀") == 3


# ---- state ----

def test_echo_of_a_bot_dm_is_claimed_once():
    entry = state.expect_echo("u1", "Hello!")
    assert state.echo_sent(entry, True)
    assert state.claim_echo("u1", "Hello!", "mid-1") == "bot"
    assert state.claim_echo("u1", "Hello!", "mid-1") == "bot"       # Meta re-sending the same echo
    assert state.claim_echo("u1", "Hello!", "mid-2") is None        # the owner typing the same words


def test_echo_of_a_failed_send_that_went_is_recorded_by_the_caller():
    entry = state.expect_echo("u1", "Hi")
    state.echo_sent(entry, False, "network error: timeout")
    assert state.claim_echo("u1", "Hi") == "record"


def test_debounced_schedule():
    state.schedule_reply("u1", 100.0)
    state.schedule_reply("u1", 200.0)
    assert state.due_senders(150.0) == []
    assert state.due_senders(250.0) == ["u1"]


def test_reply_limit_and_hand_back():
    for _ in range(state.MAX_BOT_REPLIES):
        state.record_message("u1", "user", "q")
        state.record_message("u1", "assistant", "a")
    assert state.at_limit("u1")
    state.hand_back("u1")
    assert not state.at_limit("u1")
    assert state.take_back("u1") is True
    assert state.human_took_over("u1")


def test_find_sender_by_username():
    state.set_flag("u42", "username", "somebrand")
    assert state.find_sender("@SomeBrand") == "u42"
    assert state.find_sender("u42") == "u42"
    assert state.find_sender("@nobody") is None


# ---- agent guards ----

def test_guard_links_drops_invented_own_site_links_only():
    text = "Love it! You can see my work here: https://www.example.com/made-up-page\n\nAlso loved https://theirbrand.com"
    out, removed = agent.guard_links(text, [{"role": "user", "content": "hi"}])
    assert removed == ["https://www.example.com/made-up-page"]
    assert "theirbrand.com" in out and "made-up-page" not in out


def test_guard_links_keeps_a_listed_page_once():
    page = agent.PAGES["portfolio"]
    history = [{"role": "user", "content": "hi"}]
    out, removed = agent.guard_links(f"Have a look: {page}", history)
    assert not removed and page in out
    history += [{"role": "assistant", "content": f"Have a look: {page}"}, {"role": "user", "content": "cool"}]
    out, removed = agent.guard_links(f"Here it is again: {page}", history)
    assert removed and not out


def test_no_dashes():
    assert agent.no_dashes("Lovely — thank you") == "Lovely, thank you"
    assert agent.no_dashes("10–15 photos") == "10-15 photos"


def test_api_messages_starts_with_user_and_ends_with_user():
    msgs = agent.api_messages([{"role": "assistant", "content": "Hi, I'd love to offer..."},
                               {"role": "user", "content": "Yes please!"}])
    assert msgs[0]["role"] == "user" and msgs[-1]["role"] == "user"
    msgs = agent.api_messages([{"role": "user", "content": "q"}, {"role": "assistant", "content": "a"}])
    assert msgs[-1]["role"] == "user"


def test_reply_structure(monkeypatch):
    seen = {}

    def fake_complete(system, messages, **kw):
        seen["system"] = system
        return {"reply": "Thank you so much — how many products?", "needs_human": False,
                "off_topic": False, "automated": False, "reason": "", "asked_for_email": False,
                "voice_note": True}

    monkeypatch.setattr(models, "complete", fake_complete)
    out = agent.reply([{"role": "user", "content": "How much for product photos?"}], voice_note=True)
    assert out["reply"] == "Thank you so much, how many products?"
    assert out["voice_note"] is True
    assert "PROCESS VOICE NOTE" in seen["system"]


def test_reply_automated_and_off_topic(monkeypatch):
    monkeypatch.setattr(models, "complete", lambda *a, **k: {"automated": "true", "reason": "auto"})
    assert agent.reply([{"role": "user", "content": "x"}])["automated"] is True
    monkeypatch.setattr(models, "complete", lambda *a, **k: {"reply": "should not go", "off_topic": True})
    out = agent.reply([{"role": "user", "content": "x"}])
    assert out["off_topic"] and out["reply"] == ""


def test_reply_model_error_flags_the_owner(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("the model declined this request (cyber)")
    monkeypatch.setattr(models, "complete", boom)
    out = agent.reply([{"role": "user", "content": "x"}])
    assert out["needs_human"] and out["reply"] == ""


# ---- voicenote ----

def test_clean_script_keeps_one_allowed_tag_and_no_gaps():
    out = voicenote.clean_script('"Hi [laughing] so um\n\nthe, the process... [whispers] yeah [chuckling]"')
    assert out.count("[") == 1 and "[laughing]" in out
    assert "\n" not in out and "..." not in out


def test_script_problems_catch_price_and_date():
    assert voicenote.script_problems("so it's about £300 for that")
    assert voicenote.script_problems("we could shoot on Tuesday")
    assert voicenote.script_problems("so um, once we agree I'll send the brief") == []
    assert voicenote.script_problems("£300", instruction="say the price is £300") == []


def test_voice_note_not_due_after_a_price(monkeypatch):
    monkeypatch.setattr(voicenote, "enabled", lambda: True)
    assert voicenote.eligible([{"role": "user", "content": "hi"}], False)
    assert not voicenote.eligible([{"role": "assistant", "content": "It's $250 for ten"}], False)
    assert not voicenote.eligible([{"role": "user", "content": "hi"}], True)


# ---- models ----

def test_parse_json_loose():
    assert models.parse_json_loose('Sure!\n```json\n{"a": 1}\n```\nHope that helps') == {"a": 1}
    assert models.parse_json_loose('{"a": 2} trailing') == {"a": 2}
    assert models.parse_json_loose("no json") == {}


class _Block:
    def __init__(self, type_, text=""):
        self.type, self.text = type_, text


class _Resp:
    def __init__(self, blocks, stop="end_turn"):
        self.content, self.stop_reason, self.stop_details = blocks, stop, None


class _FakeClient:
    def __init__(self, resp=None, exc=None):
        self.calls, self._resp, self._exc = [], resp, exc
        self.messages = self

    def create(self, **kw):
        self.calls.append(kw)
        if self._exc:
            raise self._exc
        return self._resp


def test_complete_request_shape(monkeypatch):
    fake = _FakeClient(_Resp([_Block("thinking"), _Block("text", '{"ok": true}')]))
    monkeypatch.setattr(models, "_api", lambda: fake)
    assert models.complete("sys", [{"role": "user", "content": "hi"}], as_json=True) == {"ok": True}
    smart = fake.calls[-1]
    assert smart["model"] == models.SMART_MODEL
    assert smart["thinking"] == {"type": "adaptive"}
    assert smart["output_config"] == {"effort": models.SMART_EFFORT}
    assert smart["extra_body"] == {"fallbacks": "default"}
    models.complete("", [{"role": "user", "content": "hi"}], smart=False)
    fast = fake.calls[-1]
    assert fast["model"] == models.FAST_MODEL and "extra_body" not in fast and "system" not in fast


def test_complete_rate_limit_holds(monkeypatch):
    import anthropic
    err = anthropic.RateLimitError.__new__(anthropic.RateLimitError)
    monkeypatch.setattr(models, "_api", lambda: _FakeClient(exc=err))
    with pytest.raises(models.ModelUnavailable):
        models.complete("s", [{"role": "user", "content": "hi"}])


def test_complete_refusal_raises(monkeypatch):
    monkeypatch.setattr(models, "_api", lambda: _FakeClient(_Resp([], stop="refusal")))
    with pytest.raises(RuntimeError):
        models.complete("s", [{"role": "user", "content": "hi"}])
