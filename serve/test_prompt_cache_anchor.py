"""serve/test_prompt_cache_anchor.py - "prompt_cache_anchor" (opt-in): the server finds where the unchanging part of the
system prompt ends (before a configured marker text) and sends the engine anchor=N, one more checkpoint there.

Run: python -m unittest serve.test_prompt_cache_anchor
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from serve.frontend import ChatTemplate  # noqa: E402
from serve.server import ByteTokenizer, MockEngine, Service, StrataEngine, anchor_markers  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
CTX = 16384
TOOLS = [{"type": "function", "function": {"name": "terminal", "description": "Run a shell command.",
                                           "parameters": {"type": "object", "properties": {"command": {"type": "string"}}}}}]


def system(skills: str, memory: str) -> dict:
    return {"role": "system", "content": "You are an agent. Rules that never change.\n\n# Parallel tool calls\nCall "
                                         "independent tools together.\n\n## Skills\n" + skills + "\n\n## Memory\n" + memory}


def msgs(skills="skill list v1", memory="facts v1", user="What now?") -> list:
    return [system(skills, memory), {"role": "user", "content": user}]


class Anchor(unittest.TestCase):

    def service(self, markers=()):
        tok = ByteTokenizer()
        svc = Service(MockEngine(tok, "ok", max_context=CTX), tok, ChatTemplate(ROOT / "serve/chat_template.jinja"))
        svc.anchor_markers = anchor_markers(list(markers))
        return svc, tok

    def test_off_by_default(self):
        svc, _ = self.service()
        self.assertEqual(svc.anchor_markers, ())
        req = {"temperature": 0}
        ids, _, _ = svc.prepare(msgs(), TOOLS, {}, 16, req=req)
        self.assertEqual(req, {"temperature": 0})                      # nothing added: the engine line is as before
        self.assertEqual(ids, svc.prepare(msgs(), TOOLS, {}, 16)[0])

    def test_a_client_cannot_send_the_servers_key(self):
        svc, _ = self.service()
        req = {"_strata_anchor": 99}
        svc.prepare(msgs(), TOOLS, {}, 16, req=req)
        self.assertNotIn("_strata_anchor", req)

    def test_the_anchor_ends_right_before_the_marker(self):
        svc, tok = self.service(["## Skills"])
        req = {}
        ids, _, _ = svc.prepare(msgs(), TOOLS, {}, 16, req=req)
        n = req["_strata_anchor"]
        head = tok.decode(ids[:n])
        self.assertTrue(head.endswith("independent tools together.\n\n"), head[-40:])
        self.assertTrue(tok.decode(ids[n:]).startswith("## Skills\n"))
        # another session: other skills, other memory - the same anchor, and the same tokens up to it
        req2 = {}
        ids2, _, _ = svc.prepare(msgs("skill list v2", "facts v2"), TOOLS, {}, 16, req=req2)
        self.assertEqual(req2["_strata_anchor"], n)
        self.assertEqual(ids2[:n], ids[:n])
        self.assertNotEqual(ids2, ids)

    def test_the_first_marker_found_wins(self):
        svc, tok = self.service(["## Not there", "# Parallel tool calls", "## Skills"])
        req = {}
        ids, _, _ = svc.prepare(msgs(), TOOLS, {}, 16, req=req)
        self.assertTrue(tok.decode(ids[req["_strata_anchor"]:]).startswith("# Parallel tool calls\n"))

    def test_no_anchor_without_a_system_message_or_the_marker(self):
        svc, _ = self.service(["## Skills"])
        for m in ([{"role": "user", "content": "## Skills in a user message"}],
                  [{"role": "system", "content": "no marker here"}, {"role": "user", "content": "hi"}],
                  [{"role": "system", "content": [{"type": "text", "text": "## Skills"}]}, {"role": "user", "content": "hi"}],
                  [{"role": "system", "content": "## Skills at the very start"}, {"role": "user", "content": "hi"}]):
            req = {}
            svc.prepare(m, TOOLS, {}, 16, req=req)
            self.assertNotIn("_strata_anchor", req, m)

    def test_not_beside_a_pin(self):
        svc, _ = self.service(["## Skills"])
        req = {"strata_prefix": {"tokens": 50}}
        svc.prepare(msgs(), TOOLS, {}, 16, req=req)
        self.assertEqual(req["strata_prefix"], {"tokens": 50})
        self.assertNotIn("_strata_anchor", req)

    def test_a_cached_count_is_checked_against_the_prompt(self):
        svc, _ = self.service(["## Skills"])
        req = {}
        svc.prepare(msgs(), TOOLS, {}, 16, req=req)
        first = req["_strata_anchor"]
        self.assertEqual(len(svc.anchor_cache), 1)
        # other tools: the text before the marker is the same, the tokens before it are not - found again, not reused
        tools2 = TOOLS + [{"type": "function", "function": {"name": "read_file", "description": "Read a file.",
                                                            "parameters": {"type": "object", "properties": {}}}}]
        req2 = {}
        ids2, _, _ = svc.prepare(msgs(), tools2, {}, 16, req=req2)
        want = svc.resolve_prefix({"message": 0, "chars": msgs()[0]["content"].find("## Skills")}, msgs(), tools2, {}, ids2)
        self.assertEqual(req2["_strata_anchor"], want["tokens"])
        self.assertNotEqual(req2["_strata_anchor"], first)

    def test_engine_key(self):
        def keys(**s):
            return StrataEngine.sampling_keys(s).split()
        self.assertIn("anchor=1234", keys(_strata_anchor=1234))
        for absent in ({}, {"_strata_anchor": 0}, {"_strata_anchor": -3}, {"_strata_anchor": True},
                       {"_strata_anchor": "5"}, {"_strata_anchor": 1.5}):
            self.assertFalse([k for k in keys(**absent) if k.startswith("anchor=")], absent)
        both = keys(_strata_anchor=1234, strata_prefix={"tokens": 99})
        self.assertIn("pin=99", both)
        self.assertFalse([k for k in both if k.startswith("anchor=")])

    def test_config_values(self):
        self.assertEqual(anchor_markers("## Skills"), ("## Skills",))
        self.assertEqual(anchor_markers(["a", "", "  ", 3, None, "b"]), ("a", "b"))
        for off in (None, False, 0, {}, [], ""):
            self.assertEqual(anchor_markers(off), (), off)


if __name__ == "__main__":
    unittest.main()
