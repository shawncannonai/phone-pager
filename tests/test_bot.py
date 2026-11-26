import tempfile
import unittest
from pathlib import Path

from phone_pager import CALLBACK, Pager
from phone_pager.bot import ApiError, PagerBot, TELEGRAM_MAX, allowed_from_env


class FakeTransport:
    """Records every API call; getUpdates returns queued batches."""

    def __init__(self, batches=None, fail_on=None):
        self.calls = []
        self.batches = list(batches or [])
        self.fail_on = fail_on

    def __call__(self, method, params):
        self.calls.append((method, params))
        if method == self.fail_on:
            raise ApiError(f"{method}: boom")
        if method == "getUpdates":
            return self.batches.pop(0) if self.batches else []
        return {"message_id": len(self.calls)}

    def sent(self):
        return [p for m, p in self.calls if m == "sendMessage"]


def msg(update_id, chat, text):
    return {"update_id": update_id, "message": {"chat": {"id": chat}, "text": text}}


def button(update_id, chat, data=CALLBACK):
    return {"update_id": update_id, "callback_query": {"id": f"cb{update_id}", "data": data,
                                                       "message": {"chat": {"id": chat}}}}


class Bot(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pager = Pager(Path(self.tmp.name) / "pager.json")
        self.t = FakeTransport()
        self.bot = PagerBot(self.t, self.pager, {"100"})

    def tearDown(self):
        self.tmp.cleanup()

    def test_empty_allowlist_refused(self):
        with self.assertRaises(ValueError):
            PagerBot(self.t, self.pager, set())

    def test_next_sends_page_with_button(self):
        self.pager.load(100, "Guide", ["first", "second"])
        self.assertEqual(self.bot.handle(msg(1, 100, "next")), "next")
        (m,) = self.t.sent()
        self.assertEqual(m["chat_id"], "100")
        self.assertEqual(m["text"], "Guide (1/2)\n\nfirst")
        btn = m["reply_markup"]["inline_keyboard"][0][0]
        self.assertEqual(btn["callback_data"], CALLBACK)
        self.assertEqual(btn["text"], "Next (2/2)")

    def test_last_page_has_no_button_and_end_marker(self):
        self.pager.load(100, "Guide", ["only"])
        self.bot.handle(msg(1, 100, "n"))
        (m,) = self.t.sent()
        self.assertNotIn("reply_markup", m)
        self.assertTrue(m["text"].endswith("(end)"))

    def test_nothing_queued(self):
        self.bot.handle(msg(1, 100, "more"))
        self.assertEqual(self.t.sent()[0]["text"], "Nothing queued.")

    def test_button_answers_callback_and_advances(self):
        self.pager.load(100, "Guide", ["a", "b"])
        self.bot.handle(msg(1, 100, "next"))
        self.assertEqual(self.bot.handle(button(2, 100)), "next")
        methods = [m for m, _ in self.t.calls]
        self.assertEqual(methods, ["sendMessage", "answerCallbackQuery", "sendMessage"])
        self.assertEqual(self.t.calls[1][1], {"callback_query_id": "cb2"})
        self.assertTrue(self.t.sent()[1]["text"].startswith("Guide (2/2)"))

    def test_unknown_callback_data_ignored(self):
        self.pager.load(100, "Guide", ["a"])
        self.assertEqual(self.bot.handle(button(1, 100, data="other")), "ignored")
        self.assertEqual(self.pager.remaining(100), 1)

    def test_unallowed_chat_denied_silently(self):
        self.pager.load(999, "Secret", ["x"])
        with self.assertLogs("pager-bot", "WARNING"):
            self.assertEqual(self.bot.handle(msg(1, 999, "next")), "denied")
            self.assertEqual(self.bot.handle(button(2, 999)), "denied")
        self.assertEqual(self.t.calls, [])
        self.assertEqual(self.pager.remaining(999), 1)

    def test_other_text_ignored(self):
        self.assertEqual(self.bot.handle(msg(1, 100, "what is next week?")), "ignored")
        self.assertEqual(self.t.calls, [])

    def test_status_and_help(self):
        self.pager.load(100, "Guide", ["a", "b"])
        self.assertEqual(self.bot.handle(msg(1, 100, "/status")), "status")
        self.assertEqual(self.t.sent()[-1]["text"], "Guide: page 1 of 2 next")
        self.assertEqual(self.bot.handle(msg(2, 100, "/help")), "help")

    def test_long_page_split_under_telegram_limit(self):
        big = "\n\n".join("word " * 200 for _ in range(10))        # ~10k chars
        self.pager.load(100, "Big", [big, "after"])
        self.bot.handle(msg(1, 100, "next"))
        sent = self.t.sent()
        self.assertGreater(len(sent), 1)
        self.assertTrue(all(len(m["text"]) <= TELEGRAM_MAX for m in sent))
        self.assertTrue(sent[0]["text"].startswith("Big (1/2)"))
        self.assertNotIn("reply_markup", sent[0])
        self.assertIn("reply_markup", sent[-1])               # the button rides on the last part only

    def test_poll_once_tracks_offset(self):
        self.pager.load(100, "G", ["a", "b", "c"])
        self.t.batches = [[msg(10, 100, "next"), msg(11, 100, "next")], [msg(12, 100, "n")]]
        self.assertEqual(self.bot.poll_once(), 2)
        self.assertEqual(self.bot.offset, 12)
        self.assertNotIn("offset", self.t.calls[0][1])
        self.bot.poll_once()
        polls = [p for m, p in self.t.calls if m == "getUpdates"]
        self.assertEqual(polls[1]["offset"], 12)
        self.assertEqual(self.bot.offset, 13)
        self.assertEqual(self.pager.remaining(100), 0)

    def test_bad_update_does_not_stop_poll(self):
        t = FakeTransport(batches=[[msg(1, 100, "next"), msg(2, 100, "next")]], fail_on="sendMessage")
        bot = PagerBot(t, self.pager, {"100"})
        self.pager.load(100, "G", ["a", "b"])
        with self.assertLogs("pager-bot", "ERROR"):
            self.assertEqual(bot.poll_once(), 2)
        self.assertEqual(bot.offset, 3)

    def test_run_forever_backs_off_on_errors(self):
        t = FakeTransport(fail_on="getUpdates")
        bot = PagerBot(t, self.pager, {"100"})
        sleeps = []

        def fake_sleep(s):
            sleeps.append(s)
            if len(sleeps) >= 8:
                raise KeyboardInterrupt

        with self.assertLogs("pager-bot", "WARNING"), self.assertRaises(KeyboardInterrupt):
            bot.run_forever(sleep=fake_sleep)
        self.assertEqual(sleeps, [1, 2, 4, 8, 16, 32, 60, 60])

    def test_allowed_from_env(self):
        self.assertEqual(allowed_from_env(" 1, 2,,3 "), {"1", "2", "3"})
        self.assertEqual(allowed_from_env(None), set())


if __name__ == "__main__":
    unittest.main()
