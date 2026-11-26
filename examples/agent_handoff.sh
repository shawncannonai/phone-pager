#!/bin/sh
# What an agent runs at the end of a task that produced a long write-up: queue it ONCE, then exit.
# The bot serves every "next" from the queue with no model call.
#   sh examples/agent_handoff.sh path/to/report.md
set -eu
: "${PAGER_CHAT:?set PAGER_CHAT to your chat id}"
python3 -m phone_pager split "$1" --max 3500 --title "$(basename "$1")"
python3 -m phone_pager status
