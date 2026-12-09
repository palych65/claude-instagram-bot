# Instagram DM Auto-Reply Bot

An AI assistant that answers Instagram DMs in **your own voice**, qualifies leads, quotes
from your rate card and sends clients a **voice note in your cloned voice** explaining how
you work, so enquiries get a fast, on-brand reply even when you're busy. Built on the
Instagram Messaging API, Claude and (optionally) ElevenLabs.

> Originally built for a product photographer to handle pricing enquiries, but the
> business identity, rate card and process are fully configurable, so it works for any
> service business that fields quote requests over Instagram DMs.

## What it does

- **Replies as you.** Tone and pricing come from a `style_guide.md` you write; how a job
  runs comes from `process_guide.md`. The bot speaks in the first person as the owner,
  in short paragraphs, with no em dashes.
- **Replies like a person, not a bot.** Replies wait 15-30 minutes (1-5 if the client is
  clearly at their phone). If they send more messages meanwhile, the timer is pushed back
  and the bot answers everything once they pause.
- **Process voice note.** Once per client, before the price, the bot records a voice note
  in your ElevenLabs voice clone explaining how working with you goes, tailored to what
  they've said, and sends it right before the text. It never says a price or a date.
- **Understands voice notes.** Voice notes clients send are transcribed (ElevenLabs
  Scribe) and answered like text.
- **Keyword trigger + triage.** A first message with a pricing/booking keyword starts the
  bot at once. One without is read by a fast model once the sender pauses: enquiries are
  answered, anything else is left alone with a line on Telegram saying why.
- **Qualifies before quoting.** Asks what it needs (quantity, references, timeline) then
  gives a real quote from your rate card.
- **Ignores auto-replies.** A brand's instant "we'll reply within 48 hours" message is
  spotted (wording, timing, repeats) and never answered.
- **Handles your outreach too.** If you message a client first and they reply, the bot
  picks the conversation up. If you type in a chat the bot is handling, it backs off.
  Conversations that existed before the bot are left to you.
- **Knows when to stop.** After 15 of its own replies in a chat (configurable) it hands
  the chat to you. Off-topic messages are left for you; tricky ones get a holding reply
  and an alert.
- **Captures leads.** After quoting it asks for an email and pings you a summary.
- **Long replies and links.** Replies over Instagram's 1,000-character limit go as
  several DMs. Links to your own site are checked against `links.py`: invented pages and
  repeats are taken out.
- **Keeps the token alive.** The Instagram access token is checked daily and extended
  before it expires; you're told on Telegram if it needs you.
- **Survives Claude outages.** If Claude is rate limited or overloaded, the reply is
  held and retried, never dropped.
- **Optional Telegram mirror.** Every conversation, voice note and photo a client sends
  mirrors to a Telegram chat (or one topic of it), with alerts when the bot is unsure.
- **Owner tools.** `catchup.py` drafts (and optionally sends) replies to your backlog;
  `protect_existing.py` marks existing chats as yours before you go live; `state.py`
  hands a chat to the bot or takes it back.

## How it works

```
Instagram DM (text, voice note, photo, shared post)
  -> Meta webhook (HTTPS)
    -> Flask app (app.py): verify signature, route, skip echoes and auto-replies
      -> engage? keyword (triggers.py) / fast-model triage / ongoing chat (state.py)
        -> reply scheduled after a human-like delay (debounced)
          -> Claude drafts the reply in your voice (agent.py + style_guide.md + process_guide.md)
            -> [once, before the price] voice note: script (Claude) -> your voice (ElevenLabs)
              -> sent via the Instagram API (igsend.py)
                 (+ optional Telegram mirror and alerts)
```

## Project layout

| File | Purpose |
|---|---|
| `app.py` | Flask webhook server, routing, delayed-reply sweeper |
| `agent.py` | Claude prompt + reply/summarise logic, link and dash guards |
| `models.py` | Every Claude call: model tiers, effort, refusal fallback, outage hold |
| `voicenote.py` | Process voice note: script, ElevenLabs voice clone, delivery |
| `transcribe.py` | ElevenLabs transcription of client voice notes |
| `autoreply.py` | Spots automatic replies from a client's account |
| `igsend.py` | Sends DMs, audio and attachments; long-message splitting; 24h window |
| `igtoken.py` | Instagram token health check + automatic refresh |
| `triggers.py` | Keywords that start the bot at once |
| `state.py` | Per-conversation memory (JSON) + owner command line |
| `links.py` | Your website pages the bot can share |
| `notify.py` | Telegram mirroring + alerts (optional) |
| `catchup.py` | Draft/send replies to existing unreplied DMs |
| `protect_existing.py` | One-time: leave pre-existing conversations to you |
| `style_guide.example.md` | Template for your private voice + rate card |
| `process_guide.example.md` | Template for how you work, step by step |
| `voice_note.example.md` | Template for a transcript of your own voice note (style reference) |
| `deploy/` | launchd service template for 24/7 running |
| `tests/` | Tests (no network: Instagram, Claude and Telegram are faked) |

## Setup

### 1. Prerequisites
- Python 3.9+
- An Instagram **Business or Creator** account
- A [Meta developer app](https://developers.facebook.com/) with the Instagram
  product added and the `messages` webhook subscribed
- An [Anthropic API key](https://console.anthropic.com/)
- A public HTTPS URL to your server (e.g. [ngrok](https://ngrok.com), Cloudflare
  Tunnel, or any host)
- Optional: an [ElevenLabs](https://elevenlabs.io) account (transcription; a voice clone
  for voice notes) and a Telegram bot

### 2. Install
```bash
git clone <your-fork-url> igbot && cd igbot
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

### 3. Configure
```bash
cp .env.example .env                              # keys + business identity
cp style_guide.example.md style_guide.md          # your voice + rate card
cp process_guide.example.md process_guide.md      # how a job works, step by step
cp voice_note.example.md voice_note.md            # optional: a transcript of your own voice note
```
Edit `links.py` to list your real website pages and `triggers.py` for the words your
clients use. `style_guide.md` and `process_guide.md` are read on every reply, so edits
apply without a restart.

### 4. Leave existing chats to you
```bash
python protect_existing.py            # review the list
python protect_existing.py --apply
```

### 5. Run
```bash
python app.py                   # serves on :5000
# expose it, e.g.:  ngrok http 5000
```
Then set your Meta webhook callback URL to `https://YOUR-PUBLIC-URL/webhook` with the
verify token from your `.env`, and subscribe to the `messages` field. Set
`PUBLIC_BASE_URL` in `.env` to the same public address so Instagram can fetch voice notes.

Under gunicorn use **one worker** (`gunicorn -w 1 --threads 4 -b 0.0.0.0:5000 app:app`):
the reply sweeper runs inside the process, so several workers would send duplicates.
For 24/7 running on macOS, see `deploy/com.example.igbot.plist`.

> Note: while your Meta app is in Development mode, only accounts with a role on the
> app can trigger it. Switch the app to Live to handle real customers. If you only
> build for your own account, you may not need full App Review.

## Voice notes

Set `ELEVENLABS_VOICE_ID` (your voice clone), an ElevenLabs key and `PUBLIC_BASE_URL`.
Without them the bot simply replies in text. Preview one without sending anything:
```bash
python voicenote.py                    # a made-up enquiry
python voicenote.py @somebrand         # a real thread from state.json
python voicenote.py @somebrand --send  # make it and send it to that thread
```
Generated audio is kept in `voice_notes/` for 14 days and served only by its
unguessable file name.

## Day to day

```bash
python state.py list                  # who's handling each chat, bot replies so far
python state.py show @somebrand       # one thread
python state.py hand-back @somebrand  # let the bot answer this chat (again)
python state.py take-back @somebrand  # the bot stops answering this chat
python catchup.py                     # drafts for unreplied threads (add --send to send)
python igtoken.py                     # token check (add --refresh to extend it now)
python notify.py --test               # Telegram check
```
Typing in a chat yourself always switches the bot off for that chat. `state.py` writes
the same `state.json` as the running bot, so use it when the chat is quiet.

## Models

Replies and voice note scripts use `claude-opus-5-5` with adaptive thinking at `xhigh`
effort; the triage of first messages uses `claude-haiku-5-5` at `low` effort. Override
with `SMART_MODEL`, `SMART_EFFORT`, `FAST_MODEL` and `FAST_EFFORT` in `.env`. The
server-side refusal fallback is on by default for models that support it (if a model
declines a request, the API retries it on a fallback model in the same call); set
`MODEL_FALLBACKS=` (empty) to turn it off.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

## Security notes

- **Never commit secrets.** `.env`, `style_guide.md`, `process_guide.md`,
  `voice_note.md`, `state.json`, `voice_notes/` and `logs/` are gitignored.
  Double-check before pushing.
- Keep webhook signature verification ON (`SKIP_SIG_VERIFY` empty/0) in production.
- Access tokens and API keys are scrubbed from `logs/app.log`.
- The bot only acts on Instagram DMs and never performs irreversible actions on its own.

## License

MIT (see LICENSE). Provided as-is; you are responsible for complying with Meta's
Platform Terms and Instagram's policies, and with ElevenLabs' terms for voice cloning
(clone only your own voice).
