"""CLI: python3 -m phone_pager load | load-dir | split | status | take | clear | bot"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from .core import DEFAULT_MAX_CHARS, Pager, default_state, file_page, split_text, text_page

LOOKS_LIKE_PATH = re.compile(r"[\\/]|\.(?:txt|md|markdown|rst)$", re.I)


def resolve_chat(a, cfg: dict) -> str | None:
    if a.chat:
        return str(a.chat)
    if os.environ.get("PAGER_CHAT"):
        return os.environ["PAGER_CHAT"]
    if cfg.get("default_chat") is not None:
        return str(cfg["default_chat"])
    allowed = [x.strip() for x in os.environ.get("PAGER_ALLOWED_CHATS", "").split(",") if x.strip()]
    allowed = allowed or [str(x) for x in cfg.get("allowed_chat_ids", [])]
    return allowed[0] if allowed else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="phone-pager", description="Long text paged to a phone, with no model call.")
    ap.add_argument("--config", help='JSON: {"state": "...", "default_chat": "...", "allowed_chat_ids": [...]}')
    ap.add_argument("--state", help="queue file (default: $PAGER_STATE or ./state/pager.json)")
    ap.add_argument("--chat", help="chat id (default: $PAGER_CHAT, config default_chat, first allowed chat)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("load", help="queue pages: file paths (read at send time) or literal text")
    p.add_argument("title")
    p.add_argument("pages", nargs="+")
    p = sub.add_parser("load-dir", help="queue every matching file in a directory, sorted by name")
    p.add_argument("title")
    p.add_argument("dir")
    p.add_argument("--glob", default="*")
    p.add_argument("--from", dest="start", help="first file name to include")
    p = sub.add_parser("split", help="chunk a long file into phone-sized pages at paragraph breaks")
    p.add_argument("file")
    p.add_argument("--max", type=int, default=DEFAULT_MAX_CHARS, help=f"max chars per page (default {DEFAULT_MAX_CHARS})")
    p.add_argument("--title", help="queue title (default: the file name)")
    p.add_argument("--out", help="write page_001.txt ... here and queue those files, instead of queueing text")
    p.add_argument("--dry", action="store_true", help="print page sizes only")
    sub.add_parser("status")
    p = sub.add_parser("take", help="print the next page and advance (what the bot sends)")
    p.add_argument("--json", action="store_true")
    sub.add_parser("clear")
    sub.add_parser("bot", help="run the Telegram adapter (same as pager-bot)")
    a, rest = ap.parse_known_args(argv)
    if a.cmd == "bot":
        from .bot import main as bot_main
        extra = (["--config", a.config] if a.config else []) + (["--state", a.state] if a.state else [])
        return bot_main(extra + rest)
    if rest:
        ap.error(f"unrecognized arguments: {' '.join(rest)}")

    cfg = {}
    if a.config:
        cfg = json.loads(Path(a.config).read_text(encoding="utf-8"))
    pager = Pager(a.state or cfg.get("state") or default_state())
    chat = resolve_chat(a, cfg)
    if chat is None and not (a.cmd == "split" and a.dry):
        print("no chat id: pass --chat, set PAGER_CHAT, or put default_chat in --config", file=sys.stderr)
        return 2

    try:
        if a.cmd == "load":
            missing = [x for x in a.pages if LOOKS_LIKE_PATH.search(x) and not os.path.isfile(x)]
            if missing:
                print("missing files: " + ", ".join(missing))
                return 1
            pages = [file_page(x) if os.path.isfile(x) else text_page(x) for x in a.pages]
            print(f"loaded {pager.load(chat, a.title, pages)} pages of {a.title!r}")
        elif a.cmd == "load-dir":
            names = pager.load_dir(chat, a.title, a.dir, a.glob, a.start)
            print(f"loaded {len(names)} pages of {a.title!r}: {names[0]} .. {names[-1]}")
        elif a.cmd == "split":
            src = Path(a.file)
            pages = split_text(src.read_text(encoding="utf-8", errors="replace"), a.max)
            if not pages:
                print(f"{src} is empty")
                return 1
            sizes = [len(p) for p in pages]
            print(f"{src.name}: {len(pages)} pages, max {max(sizes)} chars (limit {a.max})")
            if a.dry:
                return 0
            title = a.title or src.name
            if a.out:
                out = Path(a.out)
                out.mkdir(parents=True, exist_ok=True)
                files = []
                for i, text in enumerate(pages, 1):
                    f = out / f"page_{i:03d}.txt"
                    f.write_text(text + "\n", encoding="utf-8")
                    files.append(file_page(f))
                pager.load(chat, title, files)
                print(f"wrote {len(files)} files to {out}; queued {title!r}")
            else:
                pager.load(chat, title, [text_page(p) for p in pages])
                print(f"queued {title!r}")
        elif a.cmd == "status":
            print(pager.status(chat))
        elif a.cmd == "take":
            got = pager.take(chat)
            if got is None:
                print("nothing queued")
                return 1
            title, text, n, total = got
            if a.json:
                print(json.dumps({"title": title, "page": n, "total": total, "text": text}, ensure_ascii=False))
            else:
                print(f"{title} ({n}/{total})\n\n{text}")
        elif a.cmd == "clear":
            pager.clear(chat)
            print("cleared")
    except (OSError, ValueError) as e:
        print(e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
