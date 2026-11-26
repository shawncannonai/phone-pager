"""A per-chat queue of pages, advanced by "next". No model call anywhere.

A page is either a file (read at SEND time, so edits made after loading still land) or literal text. State is one
small JSON file: {chat_id: {"title", "pages": [{"file": path} | {"text": str}], "pos", "loaded"}}.
"""
from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover  (Windows: thread lock only)
    fcntl = None

NEXT_RE = re.compile(r"^\s*/?(?:next(?:\s+(?:chapter|page|one|item|part))?|more|n|continue(?:\s+reading)?)\s*[.!]*\s*$",
                     re.I)
CALLBACK = "pg:next"
DEFAULT_MAX_CHARS = 3500
_lock = threading.Lock()


def default_state() -> Path:
    if os.environ.get("PAGER_STATE"):
        return Path(os.environ["PAGER_STATE"])
    return Path("state") / "pager.json"


def is_next(text: str | None) -> bool:
    return bool(text) and bool(NEXT_RE.match(text))


@contextlib.contextmanager
def _locked(path: Path):
    """Thread lock plus an advisory file lock, so a CLI `load` and a running bot never interleave writes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock:
        if fcntl is None:
            yield
            return
        with open(path.with_name(path.name + ".lock"), "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)


def _read(path: Path) -> dict:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write(path: Path, data: dict) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def file_page(path: str | os.PathLike) -> dict:
    return {"file": str(Path(path).resolve())}


def text_page(text: str) -> dict:
    return {"text": text}


class Pager:
    def __init__(self, state: str | os.PathLike | None = None):
        self.state = Path(state) if state else default_state()

    # -------------------------------------------------------------- write
    def load(self, chat_id, title: str, pages: list) -> int:
        """Replace the chat's queue. pages: dicts from file_page/text_page, or plain strings (an existing file path
        becomes a file page, anything else literal text)."""
        norm = []
        for p in pages:
            if isinstance(p, dict):
                if not ("file" in p) ^ ("text" in p):
                    raise ValueError(f"a page is {{'file': path}} or {{'text': str}}, got {p!r}")
                norm.append(p)
            elif os.path.isfile(str(p)):
                norm.append(file_page(p))
            else:
                norm.append(text_page(str(p)))
        if not norm:
            raise ValueError("no pages to load")
        with _locked(self.state):
            data = _read(self.state)
            data[str(chat_id)] = {"title": title, "pages": norm, "pos": 0,
                                  "loaded": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            _write(self.state, data)
        return len(norm)

    def load_dir(self, chat_id, title: str, directory: str | os.PathLike, glob: str = "*",
                 start: str | None = None) -> list[str]:
        """Every file in `directory` matching `glob`, sorted by name, from `start` (a file name) on."""
        d = Path(directory)
        names = sorted(n.name for n in d.iterdir() if n.is_file() and fnmatch.fnmatch(n.name, glob))
        if start:
            if start not in names:
                raise ValueError(f"{start} not in {d} matching {glob}")
            names = names[names.index(start):]
        if not names:
            raise ValueError(f"no files in {d} match {glob}")
        self.load(chat_id, title, [file_page(d / n) for n in names])
        return names

    def clear(self, chat_id) -> bool:
        with _locked(self.state):
            data = _read(self.state)
            had = data.pop(str(chat_id), None) is not None
            _write(self.state, data)
        return had

    def take(self, chat_id) -> tuple[str, str, int, int] | None:
        """(title, page text, page number, total) and advance; None when nothing is queued."""
        with _locked(self.state):
            data = _read(self.state)
            q = data.get(str(chat_id))
            if not q or q["pos"] >= len(q["pages"]):
                return None
            page = q["pages"][q["pos"]]
            q["pos"] += 1
            _write(self.state, data)
        return q["title"], page_text(page), q["pos"], len(q["pages"])

    # -------------------------------------------------------------- read
    def queue(self, chat_id) -> dict | None:
        return _read(self.state).get(str(chat_id))

    def has_next(self, chat_id) -> bool:
        q = self.queue(chat_id)
        return bool(q) and q["pos"] < len(q["pages"])

    def remaining(self, chat_id) -> int:
        q = self.queue(chat_id)
        return max(0, len(q["pages"]) - q["pos"]) if q else 0

    def status(self, chat_id) -> str:
        q = self.queue(chat_id)
        if not q:
            return "empty"
        if q["pos"] >= len(q["pages"]):
            return f"{q['title']}: finished ({len(q['pages'])} pages)"
        return f"{q['title']}: page {q['pos'] + 1} of {len(q['pages'])} next"


def page_text(page) -> str:
    """A page's text at send time. Legacy string pages: an existing file is read, else the string itself."""
    if isinstance(page, str):
        page = file_page(page) if os.path.isfile(page) else text_page(page)
    if "text" in page:
        return page["text"]
    try:
        return Path(page["file"]).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return f"[missing file: {Path(page['file']).name}]"


# ------------------------------------------------------------------ split
def split_text(text: str, max_chars: int = DEFAULT_MAX_CHARS) -> list[str]:
    """Chunk text into pages of at most `max_chars`, breaking at paragraph boundaries (blank lines).

    A paragraph longer than a page is broken at line ends, then sentence ends, then spaces, then hard. Paragraph
    breaks inside a page are kept as one blank line."""
    if max_chars < 1:
        raise ValueError("max_chars must be positive")
    paras = [p.strip("\n") for p in re.split(r"\n\s*\n", text.replace("\r\n", "\n"))]
    paras = [p for p in paras if p.strip()]
    pieces: list[str] = []
    for p in paras:
        pieces.extend(_break(p, max_chars) if len(p) > max_chars else [p])
    pages: list[str] = []
    cur = ""
    for piece in pieces:
        cand = f"{cur}\n\n{piece}" if cur else piece
        if len(cand) <= max_chars:
            cur = cand
        else:
            pages.append(cur)
            cur = piece
    if cur:
        pages.append(cur)
    return pages


def _break(p: str, n: int) -> list[str]:
    out = []
    while len(p) > n:
        window = p[:n + 1]
        cut = -1
        for pat in (r"\n", r"(?<=[.!?])\s", r"\s"):
            ms = [m.start() for m in re.finditer(pat, window) if 0 < m.start() <= n]
            if ms:
                cut = ms[-1]
                break
        if cut <= 0:
            cut = n
        out.append(p[:cut].rstrip())
        p = p[cut:].lstrip()
    if p:
        out.append(p)
    return out
