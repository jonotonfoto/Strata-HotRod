"""serve/test_reread_trace.py - "reread_trace" (opt-in diagnostic): a line whenever a prompt leaves an earlier answer
partway, so the engine reads that answer again; it says at which token of the answer and how the two sides differ.

Run: python -m unittest serve.test_reread_trace
"""
from __future__ import annotations

import contextlib
import io
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from serve.frontend import ChatTemplate  # noqa: E402
from serve.server import REREAD_KEEP, ByteTokenizer, MockEngine, Service  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def service(script="the answer text", on=True):
    tok = ByteTokenizer()
    svc = Service(MockEngine(tok, script, max_context=8192), tok, ChatTemplate(ROOT / "serve/chat_template.jinja"))
    svc.reread_trace = on
    return svc, tok


def note(svc, ids, gen, plain=True) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        svc.reread_note(ids, gen, plain)
    return out.getvalue()


class RereadTrace(unittest.TestCase):

    def test_off_by_default_nothing_is_kept(self):
        svc, tok = service(on=False)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            list(svc.run(tok.encode("prompt one"), False, None, 50, {}, threading.Event()))
        self.assertEqual(len(svc.reread_seqs), 0)
        self.assertNotIn("reread trace", out.getvalue())

    def test_a_prompt_that_leaves_the_answer_partway_is_named(self):
        svc, tok = service()
        prompt, gen = tok.encode("SYSTEM and history. "), tok.encode("I will write the file now.")
        self.assertEqual(note(svc, prompt, gen), "")                  # the first request: nothing to compare
        nxt = prompt + tok.encode("I will write the FILE now. Then a tool result.")
        line = note(svc, nxt, tok.encode("next answer"))
        self.assertIn("reread trace: the prompt leaves an answer of 26 tokens at its token 17 (other text)", line)
        self.assertIn("'file now.'", line)                             # what was written
        self.assertIn("'FILE now.", line)                              # what the prompt has instead

    def test_a_prompt_that_continues_the_whole_answer_says_nothing(self):
        svc, tok = service()
        prompt, gen = tok.encode("history. "), tok.encode("answer.")
        note(svc, prompt, gen)
        self.assertEqual(note(svc, prompt + gen + tok.encode(" tool result"), tok.encode("x")), "")

    def test_another_conversation_says_nothing(self):
        svc, tok = service()
        note(svc, tok.encode("conversation A history. "), tok.encode("answer A"))
        self.assertEqual(note(svc, tok.encode("conversation B, other history."), tok.encode("b")), "")

    def test_only_plain_passes_are_kept_and_at_most_REREAD_KEEP(self):
        svc, tok = service()
        note(svc, tok.encode("a"), tok.encode("b"), plain=False)
        self.assertEqual(len(svc.reread_seqs), 0)
        for i in range(REREAD_KEEP + 3):
            note(svc, tok.encode(f"p{i}"), tok.encode("g"))
        self.assertEqual(len(svc.reread_seqs), REREAD_KEEP)

    def test_it_runs_after_a_real_reply(self):
        svc, tok = service(script="written answer")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            first = tok.encode("history one. ")
            list(svc.run(first, False, None, 50, {}, threading.Event()))
            gen = svc.reread_seqs[-1][1]
            self.assertTrue(gen)                                       # the generated ids were kept
            list(svc.run(first + gen[:3] + tok.encode("DIFFERENT"), False, None, 50, {}, threading.Event()))
        self.assertIn("reread trace: the prompt leaves an answer of", out.getvalue())
        self.assertIn("at its token 3 (other text)", out.getvalue())


if __name__ == "__main__":
    unittest.main()
