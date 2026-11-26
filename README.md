# phone-pager

**Long text paged to your phone, one "next" at a time, with no model call.**

A per-chat queue of pages plus a tiny optional Telegram bot. An agent loads a long report, a set of chapter files or a
directory of drafts once; after that every "next" (or tap of the Next button) is served straight from a JSON file.

## Why

If you drive agents from a phone, you read their long output in a chat window. The tempting setup routes every message
through the agent, including "next". Measured on a real setup, a large share of all phone touches in a month were just
"next" / "next chapter", and each one started a full model session (a minute or more, and real tokens) only to send
the following file.

Paging is the reader's pace, not a reasoning problem. Load the sequence once; serve the pages with a script. Instant,
free, and the agent is out of the loop.

## Install

Python 3.10+, stdlib only.

```
pip install .            # gives `phone-pager` and `pager-bot`; or run python3 -m phone_pager
```

## Quick example

```
$ export PAGER_CHAT=12345
$ python3 -m phone_pager split report.txt --max 3500
report.txt: 3 pages, max 3382 chars (limit 3500)
queued 'report.txt'

$ python3 -m phone_pager status
report.txt: page 1 of 3 next

$ python3 -m phone_pager take
report.txt (1/3)

Paragraph 1. The quick brown fox jumps over the lazy dog, ...

$ python3 -m phone_pager load-dir "Handbook" chapters --glob "ch??.txt" --from ch02.txt
loaded 3 pages of 'Handbook': ch02.txt .. ch04.txt

$ python3 -m phone_pager load "Today" "Deploy finished." chapters/ch01.txt
loaded 2 pages of 'Today'
```

Then on the phone: send `next` (or `n`, `more`, `next chapter`, `continue`), or tap **Next (2/3)** under the last
page. `/status` shows where you are.

## Commands

| command | does |
|---|---|
| `load TITLE PAGE...` | replace the chat's queue. An existing file is a **file page** (read at send time, so edits after loading land); anything else is literal text. An argument that looks like a path but does not exist is refused. |
| `load-dir TITLE DIR [--glob G] [--from NAME]` | every matching file, sorted by name, starting at `NAME` |
| `split FILE [--max 3500] [--title T] [--out DIR] [--dry]` | chunk a long file at paragraph breaks into pages of at most `--max` chars and queue them; `--out` writes `page_001.txt...` and queues those files instead |
| `status` | `TITLE: page N of M next`, `finished`, or `empty` |
| `take [--json]` | print the next page and advance (exactly what the bot sends) |
| `clear` | drop the chat's queue |
| `bot` | run the Telegram adapter (same as `pager-bot`) |

Splitting breaks at blank lines; a single paragraph longer than a page breaks at a line end, then a sentence end,
then a space, then hard. 3500 leaves room for the `Title (n/m)` header under the 4096-character message limit.

## The bot (optional)

```
export PAGER_BOT_TOKEN=...            # from the platform's bot setup
export PAGER_ALLOWED_CHATS=12345      # comma-separated; the bot refuses to start with none
pager-bot                             # or: python3 -m phone_pager bot
```

- Long-polls `getUpdates` with stdlib `urllib`; nothing listens inbound.
- Replies only to allowlisted chats; everything else is logged and ignored. The bot token can read your queue, so
  keep it in the environment, never in the repo.
- Answers next-words, the inline Next button (`callback_data: "pg:next"`), `/status`, `/help`. Other text is ignored.
- A file page longer than one message is sent as several messages; the Next button rides on the last.
- Exponential backoff (1 s to 60 s) on network errors; one bad update never stops the loop.

The HTTP layer is one callable, `transport(method, params) -> result`. Swap it to test without network (see
`tests/test_bot.py`) or to point at any Telegram-compatible API:

```python
from phone_pager import Pager
from phone_pager.bot import PagerBot

bot = PagerBot(transport=my_call, pager=Pager("state/pager.json"), allowed_chats={"12345"})
bot.handle({"update_id": 1, "message": {"chat": {"id": 12345}, "text": "next"}})
```

Already running your own bot? Skip `pager-bot` and call the queue from your handler:

```python
from phone_pager import Pager, is_next
if is_next(text):
    page = Pager().take(chat_id)          # (title, text, n, total) or None
```

## Config

| setting | flag | env | config key | default |
|---|---|---|---|---|
| queue file | `--state` | `PAGER_STATE` | `state` | `./state/pager.json` |
| chat id (CLI) | `--chat` | `PAGER_CHAT` | `default_chat` | first allowed chat |
| allowed chats (bot) | | `PAGER_ALLOWED_CHATS` | `allowed_chat_ids` | none: refuses to start |
| bot token | | `PAGER_BOT_TOKEN` | | required for the bot |

`--config path.json` loads the config keys (`examples/config.example.json`).

## How it works

One JSON file: `{chat_id: {title, pages: [{"file": path} | {"text": str}], pos, loaded}}`. `take` reads, advances
`pos` and writes atomically (temp file + rename) under a thread lock and an advisory file lock, so a CLI `load` and a
running bot do not trample each other. File pages are read when sent.

## Limits

- One queue per chat; loading replaces it. No "previous" (re-load to go back).
- Plain text only: no Markdown/HTML parse mode, so nothing is mangled and nothing needs escaping.
- The file lock is POSIX (`fcntl`); on Windows only the in-process lock applies.

## Licence

MIT
