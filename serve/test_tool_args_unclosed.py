"""serve/test_tool_args_unclosed.py - a tool call whose last parameter the model left without `</parameter>`.

Seen 26 Nov - 6 Dec 2026 (Hermes "Unrepairable tool_call arguments", 9 times): the model closed the call with
`</function>` right after the last value, wrote `<parameter=NAME` without its `>`, or a garbled `</</function>`.  The
streaming scan waited for `</parameter>` forever, so the client got `{"command":"ls","timeout":` and the tool was
never run.  Now such a call is mended when the output ends after its `</function>`; one cut by max tokens (no
`</function>`) stays unfinished as before (#211).

Run: python -m unittest serve.test_tool_args_unclosed
"""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from serve.frontend import OutputParser, param_name, parse_tool_call, unclosed_value_end  # noqa: E402

TOOLS = [
    {"name": "terminal", "parameters": {"type": "object", "properties": {
        "command": {"type": "string"}, "timeout": {"type": "integer"}}}},
    {"name": "web_extract", "parameters": {"type": "object", "properties": {
        "urls": {"type": "array"}, "char_limit": {"type": "integer"}}}},
    {"name": "skill_manage", "parameters": {"type": "object", "properties": {"operations": {"type": "array"}}}},
    {"name": "write_file", "parameters": {"type": "object", "properties": {
        "path": {"type": "string"}, "content": {"type": "string"}}}},
    {"name": "skill_view", "parameters": {"type": "object", "properties": {"name": {"type": "string"}}}},
]

# the model's text after <tool_call> -> the arguments the call must have
CASES = {
    "integer last, no </parameter>": (
        "<function=terminal>\n<parameter=command>\nls -la\n</parameter>\n<parameter=timeout>\n30\n</function>\n"
        "</tool_call>", {"command": "ls -la", "timeout": 30}),
    "array last, no </parameter>": (
        '<function=skill_manage>\n<parameter=operations>\n[{"op": "add", "n": 1}]\n</function>\n</tool_call>',
        {"operations": [{"op": "add", "n": 1}]}),
    "string last, no </parameter>": (
        "<function=write_file>\n<parameter=path>\na.txt\n</parameter>\n<parameter=content>\nline 1\nline 2\n"
        "</function>\n</tool_call>", {"path": "a.txt", "content": "line 1\nline 2"}),
    "garbled closer </</function>": (
        "<function=skill_view>\n<parameter=name>\nreddit-reading\n</</function>\n</tool_call>",
        {"name": "reddit-reading"}),
    "half a closer </param before </function>": (
        "<function=skill_view>\n<parameter=name>\nreddit-reading\n</param</function>\n</tool_call>",
        {"name": "reddit-reading"}),
    "no </tool_call> either": (
        "<function=terminal>\n<parameter=command>\necho hi\n</parameter>\n<parameter=timeout>\n5\n</function>",
        {"command": "echo hi", "timeout": 5}),
    "opener without > (name with a line break)": (
        '<function=web_extract>\n<parameter=urls>\n["https://a.example"]\n</parameter>\n<parameter=char_limit\n'
        "</parameter>\n</function>\n</tool_call>", None),   # checked separately: JSON valid, clean keys
}


def run(text: str, stream: bool, step: int = 0):
    """Feed `<tool_call>` + text (whole, or `step` characters at a time) and finish: (streamed args, tool_call events)."""
    p = OutputParser(thinking=False, tools=TOOLS, stream_tools=stream)
    full = "<tool_call>\n" + text
    events = []
    if step:
        for i in range(0, len(full), step):
            events += p.feed(full[i:i + step])
    else:
        events += p.feed(full)
    events += p.finish("stop")
    return "".join(e.text for e in events if e.kind == "tool_args"), [e.call for e in events if e.kind == "tool_call"]


class UnclosedLastParameter(unittest.TestCase):

    def test_streamed_arguments_are_whole_json_and_the_call_comes(self):
        for label, (text, want) in CASES.items():
            for step in (0, 1, 2, 3, 7):
                with self.subTest(label, step=step):
                    streamed, calls = run(text, stream=True, step=step)
                    got = json.loads(streamed)                       # never a cut-off object
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(calls[0].arguments, got)        # the stream and the final call agree
                    if want is not None:
                        self.assertEqual(got, want)
                    self.assertNotIn("</function>", streamed)
                    self.assertNotIn("</tool_call>", streamed)
                    self.assertFalse(any("<" in k or "\n" in k for k in got), got)

    def test_without_streaming_it_is_the_same_call(self):
        for label, (text, want) in CASES.items():
            with self.subTest(label):
                streamed, calls = run(text, stream=False)
                self.assertEqual(streamed, "")
                self.assertEqual(len(calls), 1)
                if want is not None:
                    self.assertEqual(calls[0].arguments, want)
                self.assertFalse(any("<" in k or "\n" in k for k in calls[0].arguments))

    def test_the_garbled_opener_keeps_only_the_name(self):
        streamed, calls = run(CASES["opener without > (name with a line break)"][0], stream=True)
        got = json.loads(streamed)
        self.assertEqual(sorted(got), ["char_limit", "urls"])
        self.assertEqual(got["urls"], ["https://a.example"])

    def test_a_call_cut_by_max_tokens_stays_unfinished(self):
        # no </function>: the output ended inside the value - not a call to run (#211, unchanged)
        for text in ("<function=write_file>\n<parameter=path>\na.txt\n</parameter>\n<parameter=content>\nhalf a fi",
                     "<function=terminal>\n<parameter=command>\nls\n</parameter>\n<parameter=timeout>\n3"):
            with self.subTest(text[-12:]):
                streamed, calls = run(text, stream=True)
                self.assertEqual(calls, [])
                with self.assertRaises(ValueError):
                    json.loads(streamed)

    def test_a_value_that_contains_the_closing_tags_is_kept_whole(self):
        # #210: a file that documents the call format - its </function></tool_call> are text, its </parameter> is real
        doc = "use </function>\n</tool_call>\nto end it"
        text = (f"<function=write_file>\n<parameter=path>\nd.md\n</parameter>\n<parameter=content>\n{doc}\n"
                "</parameter>\n</function>\n</tool_call>")
        for stream in (True, False):
            for step in (0, 1, 5):
                with self.subTest(stream=stream, step=step):
                    streamed, calls = run(text, stream=stream, step=step)
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(calls[0].arguments, {"path": "d.md", "content": doc})
                    if stream:
                        self.assertEqual(json.loads(streamed), {"path": "d.md", "content": doc})

    def test_a_whole_call_is_unchanged(self):
        text = ("<function=terminal>\n<parameter=command>\nls\n</parameter>\n<parameter=timeout>\n30\n</parameter>\n"
                "</function>\n</tool_call>")
        for step in (0, 1, 4):
            streamed, calls = run(text, stream=True, step=step)
            self.assertEqual(streamed, '{"command":"ls","timeout":30}')
            self.assertEqual(calls[0].arguments, {"command": "ls", "timeout": 30})

    def test_helpers(self):
        self.assertEqual(param_name("timeout"), "timeout")
        self.assertEqual(param_name("char_limit\n</parameter"), "char_limit")
        self.assertEqual(param_name("name </x"), "name")
        self.assertEqual(unclosed_value_end("30\n</function>\n</tool_call>", final=True), 3)
        self.assertEqual(unclosed_value_end("x\n</</function>", final=True), 2)
        self.assertEqual(unclosed_value_end("a </function> b", final=True), -1)        # text follows: not the end
        self.assertEqual(unclosed_value_end("a\n</function>\n</tool_call>\nmore", final=True), -1)
        self.assertEqual(unclosed_value_end("a\n</function>\n</tool_c"), 2)           # streaming: still arriving
        self.assertEqual(parse_tool_call("<function=terminal>\n<parameter=timeout>\n9\n</function>",
                                         TOOLS[0]).arguments, {"timeout": 9})


if __name__ == "__main__":
    unittest.main()
