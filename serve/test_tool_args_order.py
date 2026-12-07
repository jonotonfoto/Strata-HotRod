"""A18 (measured 30 Nov): the order of a tool call's argument keys.

Hermes writes a call's arguments with the keys sorted (json.dumps sort_keys=True, its canonical wire form); the
model wrote them in its schema's order and the template prints them in the order it receives them, so a call sent
back sorted makes the prompt diverge from the text the engine holds at the first reordered key and the whole answer
(reasoning and call) is read again: 4 of 4 in the measurement, 105 of 726 live turns.  With the config's
"tool_args_key_order" on, the server remembers the calls it generated and puts a call that comes back in the order
the model wrote them; off (the default), nothing is remembered and the arguments are used exactly as sent.

    python -m unittest serve.test_tool_args_order -v
"""
import json
import sys
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import serve.frontend as fe  # noqa: E402
from serve.frontend import ChatTemplate, anthropic_to_messages, openai_to_messages, tool_arguments  # noqa: E402
from serve.server import ByteTokenizer, MockEngine, Service, serve  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
WRITE = {"name": "write_file",
         "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}}}
GENERATED = {"path": "notes/a.txt", "content": "привет, world"}        # the model's order: path, content
SORTED = json.dumps(GENERATED, sort_keys=True, separators=(",", ":"))  # what Hermes sends back: content, path


def openai_call(name, args, tool=None):
    """An assistant tool_calls message as a client sends it (the OpenAI shape), with the tools of the request."""
    return {"messages": [{"role": "assistant", "content": "",
                          "tool_calls": [{"id": "c1", "type": "function",
                                          "function": {"name": name, "arguments": args}}]}],
            **({"tools": [tool]} if tool else {})}


class FlagCase(unittest.TestCase):
    """The switch is a module flag and the memory a module dict: both restored after every test."""

    def setUp(self):
        self.flag = fe.TOOL_ARGS_KEY_ORDER
        self.memory = dict(fe._TOOL_CALL_ARGS)
        fe._TOOL_CALL_ARGS.clear()

    def tearDown(self):
        fe.TOOL_ARGS_KEY_ORDER = self.flag
        fe._TOOL_CALL_ARGS.clear()
        fe._TOOL_CALL_ARGS.update(self.memory)


class SwitchOff(FlagCase):
    def setUp(self):
        super().setUp()
        fe.TOOL_ARGS_KEY_ORDER = False

    def test_nothing_is_remembered(self):
        fe.remember_tool_call("write_file", GENERATED)
        self.assertEqual(dict(fe._TOOL_CALL_ARGS), {})

    def test_sorted_arguments_pass_through(self):
        msgs = openai_to_messages(openai_call("write_file", SORTED, WRITE))[0]
        args = msgs[0]["tool_calls"][0]["function"]["arguments"]
        self.assertEqual(list(args), ["content", "path"])       # as sent: the sorted order

    def test_the_object_the_client_sent_is_the_one_rendered(self):
        raw = {"content": "x", "path": "y"}
        self.assertIs(tool_arguments(raw, "write_file", None), raw)


class SwitchOn(FlagCase):
    def setUp(self):
        super().setUp()
        fe.TOOL_ARGS_KEY_ORDER = True

    def test_remembered_order_is_restored_openai(self):
        fe.remember_tool_call("write_file", GENERATED)
        msgs = openai_to_messages(openai_call("write_file", SORTED, WRITE))[0]
        args = msgs[0]["tool_calls"][0]["function"]["arguments"]
        self.assertEqual(list(args), ["path", "content"])       # the model's order, not the sorted one
        self.assertEqual(args, GENERATED)

    def test_remembered_order_is_restored_anthropic(self):
        fe.remember_tool_call("write_file", GENERATED)
        req = {"messages": [{"role": "assistant", "content": [{"type": "tool_use", "id": "t1",
                                                               "name": "write_file", "input": json.loads(SORTED)}]}]}
        args = anthropic_to_messages(req)[0][0]["tool_calls"][0]["function"]["arguments"]
        self.assertEqual(list(args), ["path", "content"])
        self.assertEqual(args, GENERATED)

    def test_the_schema_order_is_the_fallback(self):
        # no call remembered (a client that restarted, another server): the request's tools order the keys
        msgs = openai_to_messages(openai_call("write_file", SORTED, WRITE))[0]
        args = msgs[0]["tool_calls"][0]["function"]["arguments"]
        self.assertEqual(list(args), ["path", "content"])

    def test_keys_outside_the_schema_come_last_in_their_order(self):
        gen = {"content": "c", "zzz": 1, "path": "p", "aaa": 2}
        req = openai_call("write_file", json.dumps(gen), WRITE)
        args = openai_to_messages(req)[0][0]["tool_calls"][0]["function"]["arguments"]
        self.assertEqual(list(args), ["path", "content", "zzz", "aaa"])   # the schema's keys first, then as sent

    def test_nested_objects_keep_the_generated_order(self):
        gen = {"title": "t", "steps": [{"name": "one", "args": {"zebra": 1, "apple": 2}}], "count": 3}
        fe.remember_tool_call("run_task", gen)
        msgs = openai_to_messages(openai_call("run_task", json.dumps(gen, sort_keys=True)))[0]
        args = msgs[0]["tool_calls"][0]["function"]["arguments"]
        self.assertEqual(list(args), ["title", "steps", "count"])
        self.assertEqual(list(args["steps"][0]), ["name", "args"])
        self.assertEqual(list(args["steps"][0]["args"]), ["zebra", "apple"])

    def test_values_are_never_changed(self):
        gen = {"path": "файл.txt", "content": ["a", {"b": None}], "n": 1.5, "ok": True}
        fe.remember_tool_call("write_file", gen)
        sent = json.dumps(gen, sort_keys=True)                   # escaped non-ASCII, ", " and ": "
        msgs = openai_to_messages(openai_call("write_file", sent, WRITE))[0]
        args = msgs[0]["tool_calls"][0]["function"]["arguments"]
        self.assertEqual(list(args), ["path", "content", "n", "ok"])
        self.assertEqual(args, gen)
        self.assertEqual(args["content"], ["a", {"b": None}])
        self.assertIs(type(args["n"]), float)

    def test_a_changed_call_does_not_match_the_memory(self):
        fe.remember_tool_call("write_file", GENERATED)
        changed = json.dumps({"path": "other.txt", "content": "привет, world"}, sort_keys=True)
        msgs = openai_to_messages(openai_call("write_file", changed))[0]   # no tools: no fallback either
        args = msgs[0]["tool_calls"][0]["function"]["arguments"]
        self.assertEqual(list(args), ["content", "path"])        # as sent

    def test_unparsable_arguments_pass_through(self):
        cut = '{"path": '                                        # a call the output ended inside (#510)
        self.assertEqual(tool_arguments(cut, "write_file", None), {"arguments": cut})
        self.assertEqual(tool_arguments([1, 2], "write_file", None), {"arguments": "[1, 2]"})
        self.assertEqual(tool_arguments(None, "write_file", None), {})
        msgs = openai_to_messages(openai_call("write_file", cut, WRITE))[0]
        self.assertEqual(msgs[0]["tool_calls"][0]["function"]["arguments"], {"arguments": cut})

    def test_the_memory_is_bounded(self):
        for i in range(fe._TOOL_CALLS_MAX + 11):
            fe.remember_tool_call("t", {"i": i})
        self.assertEqual(len(fe._TOOL_CALL_ARGS), fe._TOOL_CALLS_MAX)
        first = ("t", json.dumps({"i": 0}, sort_keys=True, separators=(",", ":")))
        last = ("t", json.dumps({"i": fe._TOOL_CALLS_MAX + 10}, sort_keys=True, separators=(",", ":")))
        self.assertNotIn(first, fe._TOOL_CALL_ARGS)              # the oldest is dropped
        self.assertIn(last, fe._TOOL_CALL_ARGS)

    def test_a_changed_result_does_not_change_the_memory(self):
        gen = {"path": "a.txt", "meta": {"n": 2, "keys": ["z", "a"]}, "content": "text"}
        fe.remember_tool_call("write_file", gen)
        sent = json.dumps(gen, sort_keys=True, separators=(",", ":"))
        args = tool_arguments(sent, "write_file")
        self.assertEqual(list(args), ["path", "meta", "content"])   # the model's order, not the sorted one
        args["meta"]["keys"].append("m")                            # change what came back ...
        args["new"] = 1
        again = tool_arguments(sent, "write_file")
        self.assertEqual(again, gen)                                # ... the memory still holds the call as generated
        self.assertEqual(list(again), ["path", "meta", "content"])
        self.assertEqual(list(again["meta"]), ["n", "keys"])        # the nested order too
        self.assertEqual(again["meta"]["keys"], ["z", "a"])

    def test_a_call_still_asked_for_is_kept(self):
        x_gen = {"content": "x", "path": "x.txt"}                   # the model's order: content, path
        y_gen = {"content": "y", "path": "y.txt"}
        fe.remember_tool_call("write_file", x_gen)
        fe.remember_tool_call("write_file", y_gen)
        orders = {"write_file": ["path", "content"]}                # the schema gives the other order
        x_sent = json.dumps(x_gen, sort_keys=True, separators=(",", ":"))
        for i in range(fe._TOOL_CALLS_MAX + 100):
            fe.remember_tool_call("f", {"i": i})
            if i % 50 == 49:                                        # every 50 fillers X is asked for
                args = tool_arguments(x_sent, "write_file", orders)
                self.assertEqual(list(args), ["content", "path"])   # still the model's order
        args = tool_arguments(x_sent, "write_file", orders)
        self.assertEqual(list(args), ["content", "path"])           # X kept: a client kept asking for it
        y_sent = json.dumps(y_gen, sort_keys=True, separators=(",", ":"))
        args = tool_arguments(y_sent, "write_file", orders)
        self.assertEqual(list(args), ["path", "content"])           # Y never asked for: dropped, the schema's order


class Route(FlagCase):
    """The real path over HTTP: the call the server generates is remembered (the cut() hook in Service._run), and the
    history that comes back sorted is rendered in the model's order in the prompt the engine reads."""

    CALL = ('</think>\n\n<tool_call>\n<function=write_file>\n<parameter=path>\nnotes/a.txt\n</parameter>'
            '\n<parameter=content>\nпривет, world\n</parameter>\n</function>\n</tool_call>')

    @classmethod
    def setUpClass(cls):
        tok = ByteTokenizer()
        cls.tok = tok
        cls.engine = MockEngine(tok, cls.CALL, max_context=16384)
        cls.svc = Service(cls.engine, tok, ChatTemplate(ROOT / "serve/chat_template.jinja"))
        cls.httpd = serve(cls.svc, port=0)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def post(self, body):
        req = urllib.request.Request(self.base + "/v1/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())

    def history_back(self, first, sorted_keys):
        """The second request: the same conversation with the first answer sent back - its tool call's arguments
        re-serialised with the keys sorted (what Hermes does), or exactly as they came."""
        call = first["choices"][0]["message"]["tool_calls"][0]["function"]
        args = json.dumps(json.loads(call["arguments"]), sort_keys=True, separators=(",", ":")) if sorted_keys \
            else call["arguments"]
        return {"model": "m", "max_tokens": 512, "tools": [WRITE],
                "messages": [{"role": "user", "content": "write it"},
                             {"role": "assistant", "content": "",
                              "tool_calls": [{"id": "c1", "type": "function",
                                              "function": {"name": call["name"], "arguments": args}}]},
                             {"role": "tool", "tool_call_id": "c1", "content": "ok"},
                             {"role": "user", "content": "thanks"}]}

    def test_the_generated_call_is_remembered_and_restored(self):
        fe.TOOL_ARGS_KEY_ORDER = True
        first = self.post({"model": "m", "max_tokens": 512, "tools": [WRITE],
                           "messages": [{"role": "user", "content": "write it"}]})
        call = first["choices"][0]["message"]["tool_calls"][0]["function"]
        self.assertEqual(json.loads(call["arguments"]), GENERATED)
        self.assertEqual(list(json.loads(call["arguments"])), ["path", "content"])   # answered in the model's order
        self.assertEqual(len(fe._TOOL_CALL_ARGS), 1)                       # the cut() hook remembered it
        self.post(self.history_back(first, sorted_keys=True))
        prompt = self.tok.decode(self.engine.last_prompt)
        self.assertLess(prompt.index("<parameter=path>"), prompt.index("<parameter=content>"))

    def test_off_the_prompt_is_as_the_client_sent_it(self):
        fe.TOOL_ARGS_KEY_ORDER = False
        first = self.post({"model": "m", "max_tokens": 512, "tools": [WRITE],
                           "messages": [{"role": "user", "content": "write it"}]})
        self.assertEqual(len(fe._TOOL_CALL_ARGS), 0)                       # off: nothing is remembered
        self.post(self.history_back(first, sorted_keys=True))
        prompt = self.tok.decode(self.engine.last_prompt)
        self.assertLess(prompt.index("<parameter=content>"), prompt.index("<parameter=path>"))


if __name__ == "__main__":
    unittest.main()
