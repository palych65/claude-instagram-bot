"""Instagram access token health: check it, warn about it, and keep it alive.

An expired token silently stops every Instagram reply, so this module does three things:

  1. check()   - is the token valid right now?
  2. refresh() - Instagram long-lived tokens last ~60 days but can be extended.
                 Refreshing well before expiry means it should never lapse.
  3. watch()   - a daily background loop that does both and tells you on Telegram
                 if anything needs you (and only then).

Refreshing returns a NEW token string, so .env is rewritten. The previous .env is
backed up first (.env.bak): losing a working token would be worse than a stale one.

  python igtoken.py             # check the token
  python igtoken.py --refresh   # check, then extend it now
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import threading
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

import notify

ENV_PATH = Path(__file__).with_name(".env")
STATE_PATH = Path(__file__).with_name("igtoken_state.json")
GRAPH_VERSION = os.environ.get("GRAPH_VERSION", "v21.0")

load_dotenv(ENV_PATH, override=True)

# Refresh once the token is older than this; Instagram requires the token to be at
# least 24h old and allows refresh any time before it expires.
REFRESH_AFTER_DAYS = 30
WARN_BELOW_DAYS = 10
CHECK_INTERVAL = 24 * 60 * 60


def _token() -> str:
    return os.environ.get("PAGE_ACCESS_TOKEN", "").strip()


def _redact(text: str) -> str:
    tok = _token()
    return text.replace(tok, "***") if tok and len(tok) >= 8 else text


def _load_state() -> dict:
    try:
        return json.loads(STATE_PATH.read_text())
    except Exception:
        return {}


def _save_state(d: dict) -> None:
    try:
        STATE_PATH.write_text(json.dumps(d, indent=2))
    except Exception:
        logging.warning("could not save igtoken state", exc_info=True)


def check() -> tuple:
    """(ok, message). Validates the token against the Instagram API."""
    tok = _token()
    if not tok:
        return False, "PAGE_ACCESS_TOKEN is not set"
    try:
        r = requests.get(f"https://graph.instagram.com/{GRAPH_VERSION}/me",
                         params={"fields": "username", "access_token": tok},
                         timeout=15)
    except Exception as e:
        return False, f"network error: {_redact(str(e))}"
    if r.ok:
        return True, "@" + (r.json() or {}).get("username", "?")
    body = r.text[:300]
    if "Session has expired" in body or "expired" in body.lower():
        return False, "the access token has EXPIRED"
    try:
        detail = ((r.json() or {}).get("error") or {}).get("message") or body
    except Exception:
        detail = body
    return False, f"{detail[:160]} (HTTP {r.status_code})"


def _write_token_to_env(new_token: str) -> bool:
    """Replace PAGE_ACCESS_TOKEN in .env, keeping everything else untouched."""
    try:
        if not new_token or len(new_token) < 50:
            return False
        original = ENV_PATH.read_text()
        # with_name, not with_suffix: Path(".env").with_suffix(...) yields ".env.env.bak"
        # because ".env" has no suffix, only a stem.
        backup = ENV_PATH.with_name(".env.bak")
        shutil.copy2(ENV_PATH, backup)
        out, replaced = [], False
        for line in original.splitlines():
            if line.startswith("PAGE_ACCESS_TOKEN="):
                out.append("PAGE_ACCESS_TOKEN=" + new_token)
                replaced = True
            else:
                out.append(line)
        if not replaced:
            out.append("PAGE_ACCESS_TOKEN=" + new_token)
        tmp = ENV_PATH.with_name(".env.tmp")
        tmp.write_text("\n".join(out) + "\n")
        tmp.replace(ENV_PATH)
        os.environ["PAGE_ACCESS_TOKEN"] = new_token
        logging.info("instagram token refreshed and written to .env (previous saved as %s)", backup.name)
        return True
    except Exception:
        logging.warning("could not write refreshed token to .env", exc_info=True)
        return False


def refresh() -> tuple:
    """Extend the long-lived token. Returns (ok, days_valid, message)."""
    tok = _token()
    if not tok:
        return False, 0, "no token"
    try:
        r = requests.get("https://graph.instagram.com/refresh_access_token",
                         params={"grant_type": "ig_refresh_token", "access_token": tok},
                         timeout=20)
    except Exception as e:
        return False, 0, f"network error: {_redact(str(e))}"
    if not r.ok:
        return False, 0, f"HTTP {r.status_code}: {r.text[:180]}"
    data = r.json() or {}
    new_tok = data.get("access_token", "")
    days = int(data.get("expires_in", 0)) // 86400
    if new_tok and new_tok != tok:
        if not _write_token_to_env(new_tok):
            return False, days, "refreshed but could not save to .env"
    st = _load_state()
    st["last_refresh"] = time.time()
    st["expires_in_days"] = days
    _save_state(st)
    return True, days, "refreshed"


def days_remaining() -> int:
    st = _load_state()
    last = st.get("last_refresh")
    days = st.get("expires_in_days")
    if not last or not days:
        return -1
    elapsed = (time.time() - last) / 86400.0
    return int(days - elapsed)


def _daily_check(alerted: dict) -> None:
    ok, msg = check()
    if not ok:
        if not alerted.get("bad"):
            alerted["bad"] = True
            notify.send_plain(
                "🔴 Instagram token problem: " + msg + "\n\n"
                "I cannot send Instagram DMs until it is fixed. Generate a new token in the "
                "Meta dashboard (Instagram > API setup > Generate access token), put it in "
                ".env as PAGE_ACCESS_TOKEN, then restart me.")
        logging.error("instagram token check failed: %s", msg)
        return
    alerted["bad"] = False

    st = _load_state()
    last = st.get("last_refresh", 0)
    age_days = (time.time() - last) / 86400.0 if last else 999
    left = days_remaining()

    if age_days >= REFRESH_AFTER_DAYS:
        ok_r, days, rmsg = refresh()
        if ok_r:
            logging.info("instagram token refreshed, valid ~%s days", days)
            alerted["warned"] = False
        else:
            logging.warning("instagram token refresh failed: %s", rmsg)
            if not alerted.get("warned"):
                alerted["warned"] = True
                notify.send_plain(
                    f"⚠️ I could not auto-renew the Instagram token ({rmsg}). "
                    f"It still works for now, but please regenerate it soon.")
    elif 0 <= left <= WARN_BELOW_DAYS and not alerted.get("warned"):
        alerted["warned"] = True
        notify.send_plain(
            f"⚠️ The Instagram token expires in about {left} days and I could "
            f"not renew it automatically. Worth regenerating it soon.")


def watch() -> None:
    """Background daily token health check."""
    alerted = {"bad": False, "warned": False}
    time.sleep(60)                       # first check shortly after startup, then daily
    while True:
        try:
            _daily_check(alerted)
        except Exception:
            logging.warning("igtoken watch error", exc_info=True)
        time.sleep(CHECK_INTERVAL)


def start() -> None:
    threading.Thread(target=watch, name="igtoken-watch", daemon=True).start()
    logging.info("instagram token watcher started")


if __name__ == "__main__":
    import sys
    ok, msg = check()
    print(("OK   " if ok else "FAIL ") + msg)
    if ok:
        print("days remaining (tracked):", days_remaining())
    if "--refresh" in sys.argv:
        ok_r, days, m = refresh()
        print(f"refresh: ok={ok_r} days={days} {m}")
