"""pager-bot: a minimal Telegram adapter that serves the queue. Stdlib urllib long-poll, no model, no dependencies.

    PAGER_BOT_TOKEN=...  PAGER_ALLOWED_CHATS=12345,67890  python3 -m phone_pager.bot

Replies to "next" / "n" / "more" (see NEXT_RE) and to the inline Next button. /status reports the position.
Messages from chats not on the allowlist are ignored. The HTTP layer is a single callable, so tests (and other
chat platforms with a Telegram-shaped API) can swap it.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.request
from typing import Callable

from .core import CALLBACK, Pager, default_state, is_next, split_text

log = logging.getLogger("pager-bot")
TELEGRAM_MAX = 4096
API = "https://api.telegram.org"

# transport(method, params) -> the decoded "result" of the API call. Raises on HTTP / API errors.
Transport = Callable[[str, dict], object]


class ApiError(RuntimeError):
    pass


def urllib_transport(token: str, base: str = API, timeout: float = 70) -> Transport:
    def call(method: str, params: dict) -> object:
        body = json.dumps(params).encode()
        req = urllib.request.Request(f"{base}/bot{token}/{method}", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                doc = json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            try:
                doc = json.loads(e.read().decode())
            except ValueError:
                raise ApiError(f"{method}: HTTP {e.code}") from None
        if not doc.get("ok"):
            raise ApiError(f"{method}: {doc.get('description', 'not ok')}")
        return doc.get("result")
    return call


def allowed_from_env(value: str | None) -> set[str]:
    return {x.strip() for x in (value or "").split(",") if x.strip()}


class PagerBot:
    def __init__(self, transport: Transport, pager: Pager, allowed_chats: set[str] | list, poll_timeout: int = 50):
        allowed = {str(c) for c in allowed_chats}
        if not allowed:
            raise ValueError("refusing to start with an empty chat allowlist (set PAGER_ALLOWED_CHATS)")
        self.call = transport
        self.pager = pager
        self.allowed = allowed
        self.poll_timeout = poll_timeout
        self.offset: int | None = None

    # -------------------------------------------------------------- sending
    def send_next(self, chat_id) -> bool:
        """Send the chat's next page (a Next button if more remain). False when nothing is queued."""
        got = self.pager.take(chat_id)
        if got is None:
            self.call("sendMessage", {"chat_id": chat_id, "text": "Nothing queued."})
            return False
        title, text, n, total = got
        header = f"{title} ({n}/{total})"
        parts = split_text(text, TELEGRAM_MAX - len(header) - 20) or [""]
        for i, part in enumerate(parts):
            msg = {"chat_id": chat_id, "text": f"{header}\n\n{part}" if i == 0 else part}
            last = i == len(parts) - 1
            if last and n < total:
                msg["reply_markup"] = {"inline_keyboard": [[{"text": f"Next ({n + 1}/{total})",
                                                             "callback_data": CALLBACK}]]}
            elif last:
                msg["text"] += "\n\n(end)"
            self.call("sendMessage", msg)
        return True

    # -------------------------------------------------------------- updates
    def handle(self, update: dict) -> str:
        """Process one update. Returns what was done: next | status | help | ignored | denied."""
        cb = update.get("callback_query")
        if cb:
            chat = str(((cb.get("message") or {}).get("chat") or {}).get("id", ""))
            if chat not in self.allowed:
                log.warning("denied callback from chat %s", chat)
                return "denied"
            self.call("answerCallbackQuery", {"callback_query_id": cb.get("id")})
            if cb.get("data") != CALLBACK:
                return "ignored"
            self.send_next(chat)
            return "next"
        msg = update.get("message") or update.get("edited_message")
        if not msg:
            return "ignored"
        chat = str((msg.get("chat") or {}).get("id", ""))
        if chat not in self.allowed:
            log.warning("denied message from chat %s", chat)
            return "denied"
        text = (msg.get("text") or "").strip()
        if is_next(text):
            self.send_next(chat)
            return "next"
        if text.split("@")[0] in ("/status", "status"):
            self.call("sendMessage", {"chat_id": chat, "text": self.pager.status(chat)})
            return "status"
        if text.split("@")[0] in ("/start", "/help"):
            self.call("sendMessage", {"chat_id": chat, "text": "Send next (or n / more) for the next page. "
                                                               "/status shows where you are."})
            return "help"
        return "ignored"

    def poll_once(self) -> int:
        """One long-poll round. Returns the number of updates handled."""
        params = {"timeout": self.poll_timeout, "allowed_updates": ["message", "callback_query"]}
        if self.offset is not None:
            params["offset"] = self.offset
        updates = self.call("getUpdates", params) or []
        for u in updates:
            self.offset = int(u["update_id"]) + 1
            try:
                self.handle(u)
            except Exception:  # noqa: BLE001  one bad update never stops the bot
                log.exception("update %s failed", u.get("update_id"))
        return len(updates)

    def run_forever(self, sleep: Callable[[float], None] = time.sleep) -> None:
        backoff = 1.0
        while True:
            try:
                self.poll_once()
                backoff = 1.0
            except Exception as e:  # noqa: BLE001
                log.warning("poll failed: %s (retry in %.0fs)", e, backoff)
                sleep(backoff)
                backoff = min(backoff * 2, 60)


def load_config(path: str | None) -> dict:
    if not path:
        return {}
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pager-bot", description="Serve the page queue over Telegram, no model call.")
    ap.add_argument("--config", help='JSON: {"state": "...", "allowed_chat_ids": [...]}')
    ap.add_argument("--state", help="queue file (default: $PAGER_STATE or ./state/pager.json)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(asctime)s %(message)s")
    cfg = load_config(a.config)
    token = os.environ.get("PAGER_BOT_TOKEN", "").strip()
    if not token:
        print("set PAGER_BOT_TOKEN", file=sys.stderr)
        return 2
    allowed = allowed_from_env(os.environ.get("PAGER_ALLOWED_CHATS")) or {str(c) for c in cfg.get("allowed_chat_ids", [])}
    try:
        bot = PagerBot(urllib_transport(token), Pager(a.state or cfg.get("state") or default_state()), allowed)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 2
    log.info("pager-bot polling for %d allowed chat(s)", len(bot.allowed))
    try:
        bot.run_forever()
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
