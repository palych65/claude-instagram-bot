#!/bin/bash
# Launches the bot's Flask server using the project's virtualenv.
# Used by the launchd/systemd service, or run directly for local dev.
cd "$(dirname "$0")" || exit 1
exec ./.venv/bin/python -u app.py
