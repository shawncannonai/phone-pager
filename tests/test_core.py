import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from phone_pager import NEXT_RE, Pager, file_page, is_next, split_text, text_page
from phone_pager.__main__ import main


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.pager = Pager(self.dir / "state" / "pager.json")

    def tearDown(self):
        self.tmp.cleanup()


class Queue(Base):
    def test_take_in_order_then_none(self):
        self.pager.load(1, "Notes", [text_page("one"), text_page("two")])
        self.assertEqual(self.pager.take(1), ("Notes", "one", 1, 2))
        self.assertTrue(self.pager.has_next(1))
        self.assertEqual(self.pager.take(1), ("Notes", "two", 2, 2))
        self.assertFalse(self.pager.has_next(1))
        self.assertIsNone(self.pager.take(1))

    def test_chats_are_independent(self):
        self.pager.load("a", "A", ["a1", "a2"])
        self.pager.load("b", "B", ["b1"])
        self.assertEqual(self.pager.take("a")[1], "a1")
        self.assertEqual(self.pager.take("b")[1], "b1")
        self.assertEqual(self.pager.take("a")[1], "a2")
        self.assertEqual(self.pager.remaining("b"), 0)

    def test_file_read_at_send_time(self):
        f = self.dir / "ch01.txt"
        f.write_text("draft")
        self.pager.load(1, "Book", [file_page(f)])
        f.write_text("edited after loading")
        self.assertEqual(self.pager.take(1)[1], "edited after loading")

    def test_missing_file_at_send_time(self):
        f = self.dir / "gone.txt"
        f.write_text("x")
        self.pager.load(1, "Book", [file_page(f)])
        f.unlink()
        self.assertEqual(self.pager.take(1)[1], "[missing file: gone.txt]")

    def test_plain_strings_classified(self):
        f = self.dir / "p.txt"
        f.write_text("from file")
        self.pager.load(1, "Mix", [str(f), "literal"])
        q = self.pager.queue(1)
        self.assertIn("file", q["pages"][0])
        self.assertEqual(q["pages"][1], {"text": "literal"})

    def test_reload_replaces_and_resets(self):
        self.pager.load(1, "Old", ["x", "y"])
        self.pager.take(1)
        self.pager.load(1, "New", ["z"])
        self.assertEqual(self.pager.status(1), "New: page 1 of 1 next")

    def test_status_and_clear(self):
        self.assertEqual(self.pager.status(1), "empty")
        self.pager.load(1, "T", ["a", "b", "c"])
        self.pager.take(1)
        self.assertEqual(self.pager.status(1), "T: page 2 of 3 next")
        self.pager.take(1)
        self.pager.take(1)
        self.assertEqual(self.pager.status(1), "T: finished (3 pages)")
        self.assertTrue(self.pager.clear(1))
        self.assertFalse(self.pager.clear(1))
        self.assertEqual(self.pager.status(1), "empty")

    def test_load_rejects_empty_and_bad_pages(self):
        with self.assertRaises(ValueError):
            self.pager.load(1, "T", [])
        with self.assertRaises(ValueError):
            self.pager.load(1, "T", [{"file": "a", "text": "b"}])

    def test_load_dir_glob_and_from(self):
        d = self.dir / "chapters"
        d.mkdir()
        for n in ("ch01.txt", "ch02.txt", "ch03.txt", "notes.md"):
            (d / n).write_text(n)
        names = self.pager.load_dir(1, "Book", d, glob="ch??.txt", start="ch02.txt")
        self.assertEqual(names, ["ch02.txt", "ch03.txt"])
        self.assertEqual(self.pager.take(1)[1], "ch02.txt")
        with self.assertRaises(ValueError):
            self.pager.load_dir(1, "Book", d, glob="ch??.txt", start="ch09.txt")
        with self.assertRaises(ValueError):
            self.pager.load_dir(1, "Book", d, glob="*.pdf")

    def test_corrupt_state_is_empty(self):
        self.pager.state.parent.mkdir(parents=True)
        self.pager.state.write_text("{not json")
        self.assertEqual(self.pager.status(1), "empty")
        self.pager.load(1, "T", ["a"])
        self.assertEqual(self.pager.take(1)[1], "a")


class NextRegex(unittest.TestCase):
    YES = ["next", "Next", "NEXT!", " next. ", "n", "N", "more", "next chapter", "Next page", "next one",
           "next item", "continue", "continue reading", "/next"]
    NO = ["", "nope", "next time call me", "what's next?", "no", "more please send two", "next week", "nn",
          "tell me more", "/nextx"]

    def test_matches(self):
        for s in self.YES:
            with self.subTest(s=s):
                self.assertTrue(is_next(s))
                self.assertIsNotNone(NEXT_RE.match(s))

    def test_rejects(self):
        for s in self.NO:
            with self.subTest(s=s):
                self.assertFalse(is_next(s))
        self.assertFalse(is_next(None))


class Split(unittest.TestCase):
    def test_short_text_one_page(self):
        self.assertEqual(split_text("hello\n\nworld", 100), ["hello\n\nworld"])

    def test_breaks_at_paragraphs(self):
        paras = [("p%d " % i) * 20 for i in range(10)]   # ~60-70 chars each
        text = "\n\n".join(p.strip() for p in paras)
        pages = split_text(text, 200)
        self.assertGreater(len(pages), 1)
        for pg in pages:
            self.assertLessEqual(len(pg), 200)
            for chunk in pg.split("\n\n"):              # no paragraph was cut
                self.assertIn(chunk, text.split("\n\n"))
        self.assertEqual("\n\n".join(pages), text)

    def test_long_paragraph_breaks_at_sentence_then_space(self):
        para = " ".join(f"Sentence number {i} is here." for i in range(50))
        pages = split_text(para, 120)
        self.assertTrue(all(len(p) <= 120 for p in pages))
        self.assertTrue(all(p.endswith(".") for p in pages[:-1]))
        self.assertEqual(" ".join(pages), para)

    def test_unbreakable_word_hard_cut(self):
        pages = split_text("x" * 250, 100)
        self.assertEqual([len(p) for p in pages], [100, 100, 50])

    def test_blank_runs_and_crlf(self):
        self.assertEqual(split_text("a\r\n\r\n\r\n\r\nb\n\n   \n\nc", 1000), ["a\n\nb\n\nc"])
        self.assertEqual(split_text("\n\n  \n", 10), [])

    def test_default_is_phone_sized(self):
        text = "\n\n".join("word " * 150 for _ in range(30))
        self.assertTrue(all(len(p) <= 3500 for p in split_text(text)))

    def test_bad_max(self):
        with self.assertRaises(ValueError):
            split_text("a", 0)


class Cli(Base):
    def run_cli(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(["--state", str(self.pager.state), "--chat", "42", *args])
        return code, buf.getvalue()

    def test_load_take_status_clear(self):
        f = self.dir / "a.txt"
        f.write_text("page A")
        code, out = self.run_cli("load", "Mix", str(f), "literal B")
        self.assertEqual((code, out.strip()), (0, "loaded 2 pages of 'Mix'"))
        code, out = self.run_cli("take", "--json")
        self.assertEqual(json.loads(out), {"title": "Mix", "page": 1, "total": 2, "text": "page A"})
        self.assertEqual(self.run_cli("status")[1].strip(), "Mix: page 2 of 2 next")
        self.assertIn("literal B", self.run_cli("take")[1])
        self.assertEqual(self.run_cli("take")[0], 1)
        self.run_cli("clear")
        self.assertEqual(self.run_cli("status")[1].strip(), "empty")

    def test_load_refuses_missing_path(self):
        code, out = self.run_cli("load", "T", str(self.dir / "nope.txt"))
        self.assertEqual(code, 1)
        self.assertIn("missing files", out)
        self.assertEqual(self.pager.status(42), "empty")

    def test_load_dir(self):
        d = self.dir / "d"
        d.mkdir()
        for n in ("01.md", "02.md", "03.md"):
            (d / n).write_text(n)
        code, out = self.run_cli("load-dir", "Doc", str(d), "--glob", "*.md", "--from", "02.md")
        self.assertEqual(out.strip(), "loaded 2 pages of 'Doc': 02.md .. 03.md")

    def test_split_queues_text(self):
        f = self.dir / "long.txt"
        f.write_text("\n\n".join("para %d " % i * 30 for i in range(40)))
        code, out = self.run_cli("split", str(f), "--max", "500")
        self.assertEqual(code, 0)
        n = self.pager.remaining(42)
        self.assertGreater(n, 1)
        self.assertIn(f"{n} pages", out)
        self.assertLessEqual(len(self.pager.take(42)[1]), 500)

    def test_split_out_writes_files(self):
        f = self.dir / "long.txt"
        f.write_text("\n\n".join("para %d " % i * 30 for i in range(10)))
        out_dir = self.dir / "pages"
        code, _ = self.run_cli("split", str(f), "--max", "400", "--out", str(out_dir), "--title", "Long")
        self.assertEqual(code, 0)
        files = sorted(p.name for p in out_dir.iterdir())
        self.assertEqual(files[0], "page_001.txt")
        self.assertEqual(self.pager.remaining(42), len(files))
        self.assertEqual(self.pager.take(42)[0], "Long")

    def test_no_chat_is_an_error(self):
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            code = main(["--state", str(self.pager.state), "status"])
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
