"""Regression tests for the first live Teams call (greeting routing, null model
content, join ordering, OCR rate limit)."""
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock

ROOT = Path(__file__).resolve().parents[1]
for folder in ('common', 'backend', 'agent'):
    sys.path.insert(0, str(ROOT / folder))

from vw_agent import agent as agent_mod          # noqa: E402
from vw_agent import screen as screen_mod        # noqa: E402
from vw_backend import brain as brain_mod        # noqa: E402


def _hash(n):
    import hashlib
    return int.from_bytes(hashlib.sha512(str(n).encode()).digest() * 72, "big")


def _bare_agent():
    a = agent_mod.Worker.__new__(agent_mod.Worker)
    a._last_spoken = ""
    a._armed_until = 0.0
    a._last_wake_ts = 0.0
    a.meeting_id = None
    a.joined_url = None
    a._dispatch_to_brain = MagicMock()
    a._answer_question = MagicMock()
    return a


class TestRouting(unittest.TestCase):
    def test_greetings_and_questions_use_the_fast_path(self):
        for text in ("Hello Friday.", "Hi, how are you?", "Who is the president of India?",
                     "Please introduce yourself", "Thanks, that was helpful",
                     "What did we decide?"):
            a = _bare_agent()
            a._handle_command(text)
            a._answer_question.assert_called_once()
            a._dispatch_to_brain.assert_not_called()

    def test_real_commands_still_use_the_brain(self):
        for text in ("Open Gmail", "please open the calendar", "Can you search for pricing",
                     "could you take a note of this", "Scroll down", "Turn off the camera",
                     "hey, go to example.com"):
            a = _bare_agent()
            a._handle_command(text)
            a._dispatch_to_brain.assert_called_once()
            a._answer_question.assert_not_called()


class TestJoinOrdering(unittest.TestCase):
    def test_meeting_registered_before_browser_join(self):
        a = _bare_agent()
        order = []
        a.client = MagicMock()
        a.client.request.side_effect = lambda m, **k: (order.append(m["type"]) or {"meeting_id": 7})
        a._vision_join = lambda url: order.append("join") or {}
        a.browser = MagicMock()
        a.join_meeting("https://teams.microsoft.com/meet/1")
        self.assertEqual(order[:2], ["meeting.start", "join"])
        self.assertEqual(a.meeting_id, 7)


class TestGreeting(unittest.TestCase):
    def test_greets_once_after_joining_with_the_wake_name(self):
        import threading
        a = _bare_agent()
        a._GREET_DELAY = 0
        a.client = MagicMock()
        a.client.request.return_value = {"meeting_id": 9}
        a._vision_join = lambda url: {}
        a.browser = MagicMock()
        spoken = []
        done = threading.Event()
        a.say = lambda text, once_key=None: (spoken.append((text, once_key)), done.set())
        a.join_meeting("https://teams.microsoft.com/meet/1")
        self.assertTrue(done.wait(3))
        text, key = spoken[0]
        self.assertIn(agent_mod.CONFIG["wake_name"], text)
        self.assertLess(len(text.split()), 20)          # one short sentence or two
        self.assertEqual(key, "greet:9")

    def test_demo_meetings_and_empty_greeting_stay_silent(self):
        a = _bare_agent()
        a._GREET_DELAY = 0
        a.client = MagicMock()
        a.client.request.return_value = {"meeting_id": 1}
        a.say = MagicMock()
        a.join_meeting("demo://x")
        self.assertFalse(a.say.called)


class TestBrainNullContent(unittest.TestCase):
    def test_msg_text_handles_null_and_parts(self):
        self.assertEqual(brain_mod._msg_text({"choices": [{"message": {"content": None}}]}), "")
        self.assertEqual(brain_mod._msg_text({"choices": [{"message": {}}]}), "")
        self.assertEqual(brain_mod._msg_text({"choices": [{"message": {"content": " hi "}}]}), "hi")
        self.assertEqual(brain_mod._msg_text({"choices": [{"message": {"content": [
            {"type": "text", "text": "a"}, {"type": "text", "text": "b"}]}}]}), "ab")

    def test_act_retries_once_on_empty_reply_then_gives_up_politely(self):
        b = brain_mod.Brain.__new__(brain_mod.Brain)
        import threading
        b._cancel = threading.Event()
        replies = iter(["", '{"op": "done", "say": "ok done"}'])
        b._chat = lambda msgs, **k: next(replies)
        out = b.act("do a thing", agent=None, kb=None)
        self.assertEqual(out["say"], "ok done")
        b._chat = lambda msgs, **k: ""
        out = b.act("do a thing", agent=None, kb=None)
        self.assertIn("did not give me an answer", out["say"])


class TestOcrRateLimit(unittest.TestCase):
    def test_ocr_runs_at_most_once_per_interval_and_keeps_pending_change(self):
        w = screen_mod.ScreenWatcher(on_change=lambda t: None)
        w.ocr_min_interval = 30.0
        calls = []
        frames = iter([1, 2, 3])
        w.screenshot = lambda mss=None: next(frames)
        w.ahash = _hash                          # very different hashes
        w.ocr = lambda img: calls.append(img) or "text %d" % img
        w.tick(); w.tick(); w.tick()
        self.assertEqual(calls, [1])             # 2nd/3rd suppressed
        self.assertEqual(w._last_hash, _hash(1))  # change still pending
        w._last_ocr_at -= 31                     # interval elapsed
        w.screenshot = lambda mss=None: 4
        w.tick()
        self.assertEqual(calls, [1, 4])


if __name__ == "__main__":
    unittest.main()
