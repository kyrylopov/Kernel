import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest.mock import MagicMock, patch

from backend import core
from backend.api.bridge import KernelAPI
from backend.services.chat_stream import ThinkFilter


def stream(*items):
    return io.BytesIO(b"".join(json.dumps(item).encode() + b"\n" for item in items))


class GenerationTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, APPDATA=folder))
        self.api = KernelAPI()
        self.addCleanup(self.api.close)
        self.api.developer_settings.update(mock_mode=False, force_offline=False)
        self.events = []
        self.end = threading.Event()
        def emit(event, data):
            self.events.append((event, data))
            if event in ("chat_done", "chat_error"):
                self.end.set()
        self.api._emit = emit

    def test_split_tags_and_code(self):
        f = ThinkFilter()
        answer = "".join(f.feed(part) for part in ["A<thi", "nk>hidden</th", "ink>B", chr(96), "<think>", chr(96)])
        self.assertEqual(answer + f.flush(), "AB" + chr(96) + "<think>" + chr(96))

    def test_mentioned_tag_does_not_hide_the_answer(self):
        # frontend/tests/text.test.mjs runs the same cases through thinking.ts. No "answer": the text does not change.
        cases = json.loads(Path(__file__).with_name("think_cases.json").read_text(encoding="utf-8"))
        for case in cases:
            text, thinking = case["text"], case["thinking"]
            for size in (1, 5, len(text)):
                with self.subTest(text, size=size):
                    f = ThinkFilter()
                    parts = [f.feed_split(text[i:i + size]) for i in range(0, len(text), size)] + [f.flush_split()]
                    answer = "".join(visible for visible, _ in parts)
                    self.assertEqual(answer.lstrip() if thinking else answer, case["answer"] or text)
                    self.assertEqual("".join(hidden for _, hidden in parts).removesuffix(f.mistaken_thinking), thinking)

    def test_first_tag_that_is_never_closed(self):
        text = "<think> — это тег, с которого начинаются рассуждения."
        done = {"done": True, "done_reason": "stop"}
        for ending, answer, thinking in (
                (done, text, ""),    # the model finished by itself: this was the answer
                ({**done, "done_reason": "length"}, "", text[7:]),    # cut in the middle of real thinking
                ({"done": True, "eval_count": 64}, "", text[7:])):    # the same from an old Ollama
            with self.subTest(ending):
                self.events.clear()
                frames = [{"message": {"content": text[i:i + 9]}} for i in range(0, len(text), 9)]
                with patch.object(core, "open_ollama_stream", return_value=stream(*frames, ending)):
                    result = self.api._stream_chat_once(
                        {"options": {"num_predict": 64}}, "t", threading.Event(), True)
                self.assertEqual((result["answer"], result["thinking"]), (answer, thinking))
                # what the window has collected from the events
                shown = {"text": "", "thinking": ""}
                for name, data in self.events:
                    if data.get("reset_answer"):
                        shown = dict.fromkeys(shown, "")
                    if name == "chat_chunk":
                        shown = {key: shown[key] + data.get(key, "") for key in shown}
                self.assertEqual(shown, {"text": answer, "thinking": thinking})

    def test_partial_stream_is_not_success(self):
        with patch.object(core, "open_ollama_stream", return_value=stream({"message":{"content":"hi"}})):
            with self.assertRaisesRegex(RuntimeError, "done"):
                self.api._stream_chat_once({}, "t", threading.Event(), False)

    def ask(self, *frames, **payload):
        self.end.clear()
        self.events.clear()
        with patch.object(core, "is_running", return_value=True), patch.object(core, "model_loaded", return_value=True), \
                patch.object(core, "model_capabilities", return_value=set()), \
                patch.object(core, "model_thinking_options", return_value=None), \
                patch.object(core, "open_ollama_stream", return_value=stream(*frames)):
            result = self.api.send_message({"model": "m", "content": "hello", **payload})
            self.assertTrue(result["ok"], result)
            self.assertTrue(self.end.wait(5))
        return result, *self.events[-1]

    def test_broken_answer_is_kept_and_marked(self):
        part = {"message": {"content": "Начало ответа"}}
        for ending in ([], [{"error": "llama runner process has terminated"}]):
            with self.subTest(ending):
                sent, event, data = self.ask(part, *ending)
                self.assertEqual((event, data["answer"]), ("chat_done", "Начало ответа"))
                self.assertEqual((data["truncated"], data["truncation_reason"]), (True, "interrupted"))
                chat = next(c for c in core.load_chats() if c["id"] == sent["chat_id"])
                self.assertEqual([m["content"] for m in chat["messages"]], ["hello", "Начало ответа"])
                self.assertEqual(chat["messages"][1]["truncation_reason"], "interrupted")
        # A broken retry keeps the previous answer, and an answer without any text is still an error.
        sent, event, data = self.ask({"message": {"content": "Другой"}}, chat_id=sent["chat_id"], replace_branch=True)
        self.assertEqual(event, "chat_error")
        chat = next(c for c in core.load_chats() if c["id"] == sent["chat_id"])
        self.assertEqual(chat["messages"][1]["content"], "Начало ответа")
        sent, event, data = self.ask({"error": "model requires more system memory"})
        self.assertEqual((event, data["error"]), ("chat_error", "model requires more system memory"))
        self.assertEqual(len(core.load_chats()[0]["messages"]), 1)

    def test_model_for_a_newer_ollama_offers_the_update(self):
        with patch.object(self.api, "_offer_ollama_update") as offer:
            _, event, data = self.ask({"error": "model requires ollama version v0.40.25 or newer"})
            self.api._chat_thread.join(5)
        self.assertEqual(event, "chat_error")
        self.assertIn("нужна Ollama версии 0.40.25", data["error"])
        offer.assert_called_once_with()

    def test_closing_saves_the_started_answer(self):
        class Running:
            """An answer in progress: one piece has arrived and Ollama goes on until the socket is closed."""
            def __init__(self):
                self.lines = [json.dumps({"message": {"content": "Начало ответа"}}).encode() + b"\n"]
                self.closed = threading.Event()

            def readline(self, limit=-1):
                if self.lines:
                    return self.lines.pop()
                self.closed.wait(10)
                time.sleep(0.2)
                return b""

            def close(self):
                self.closed.set()

            __enter__ = lambda self: self
            __exit__ = lambda self, *exc: self.close()

        def begin():
            running = Running()
            def connect(path, payload, should_stop=None, register=None):
                register(running)
                return running
            for name, value in dict(is_running=True, model_loaded=True, model_capabilities=set(),
                                    model_thinking_options=None).items():
                self.enterContext(patch.object(core, name, return_value=value))
            self.enterContext(patch.object(core, "open_ollama_stream", side_effect=connect))
            self.events.clear()
            self.assertTrue(self.api.send_message({"model": "m", "content": "hello"})["ok"])
            for _ in range(500):
                if any(event == "chat_chunk" for event, _ in self.events):
                    return
                time.sleep(0.01)
            self.fail("the answer has not started")

        def saved():
            return [m["content"] for m in core.load_chats()[0]["messages"]]

        begin()
        at_exit, closed = [], threading.Event()
        window = MagicMock()
        window.destroy.side_effect = lambda: (at_exit.extend(saved()), closed.set())
        self.api._attach_window(window)
        self.api._save_window_bounds = lambda: None
        self.api._finish_window_close_confirmation(True)
        self.assertFalse(closed.is_set(), "the UI thread must stay free while the answer is saved")
        self.assertTrue(closed.wait(5))
        self.assertEqual(at_exit, ["hello", "Начало ответа"])
        begin()
        self.api.close()
        self.assertEqual(saved(), ["hello", "Начало ответа"])

    def test_context_and_prompt(self):
        meta = {}
        messages = [{"role": "user", "content": "a" * 80000}, {"role": "user", "content":"test"}]
        options = dict(system_prompt="custom", num_predict=800, context_mode="max")
        with patch.object(core, "model_context_limit", return_value=8192):
            body = self.api._chat_body("x", messages, meta=meta, generation_options=options)
        self.assertEqual(body["messages"][0]["content"], "custom")
        self.assertEqual(body["messages"][-1], messages[-1])
        self.assertTrue(meta["history_trimmed"])
        self.assertEqual(body["options"]["num_ctx"], 8192)
        self.assertEqual(body["options"]["num_predict"], 800)

    def test_answer_limit_leaves_room_for_the_conversation(self):
        def request(messages, **options):
            meta = {}
            return self.api._chat_body("x", messages, meta=meta, generation_options=options)["options"], meta
        history = [{"role": "user", "content": "a" * 380}] * 25
        small = dict(num_ctx_label="8 192", context_mode="manual", num_predict=8192)
        options, meta = request(history, **small)
        self.assertEqual((options["num_ctx"], options["num_predict"]), (8192, 4096))
        self.assertEqual(meta["history_dropped"], 0)
        # A long instruction makes the answer shorter instead of refusing a short question.
        options, meta = request([{"role": "user", "content": "Привет"}], system_prompt="я" * 16000, **small)
        self.assertGreater(options["num_predict"], 512)
        with self.assertRaisesRegex(RuntimeError, "Последнее сообщение"):
            request([{"role": "user", "content": "я" * 60000}], **small)

    def test_auto_context_grows_for_the_conversation_not_for_the_answer_limit(self):
        def options(messages):
            meta = {}
            body = self.api._chat_body("x", messages, meta=meta, generation_options={"num_predict": 65536})
            self.assertFalse(meta["history_trimmed"])
            return body["options"]["num_ctx"], body["options"]["num_predict"]
        self.assertEqual(options([{"role": "user", "content": "Привет"}]), (32768, 16384))
        limit, answer = options([{"role": "user", "content": "a" * 3800}] * 40)
        self.assertEqual(limit, 65536)
        self.assertGreater(answer, 16384)

    def test_unsupported_think(self):
        def error():
            return urllib.error.HTTPError("http://127.0.0.1:11434", 400, "", {}, io.BytesIO(b"think unsupported"))
        body = {"think":"high"}
        with patch.object(core, "open_ollama_stream", side_effect=[error(),error(),stream({"done":True})]) as request:
            self.api._stream_chat_once(body, "a", threading.Event(), False)
            self.assertEqual(request.call_count, 3)
            # String degrades to True, then to explicit False (accepted even
            # by models without thinking support); the key is not dropped,
            # or templates that reason by default would burn the limit.
            self.assertIs(body["think"], False)

    def test_thinking_only_retry_and_durable_answer(self):
        self.api.settings.update(thinking_level="high", show_thinking=False)
        attempts = [stream({"message":{"thinking":"reason"}, "done":True, "done_reason":"length"}),
                    stream({"message":{"content":"OK"}, "done":True, "eval_count":3, "prompt_eval_count":17})]
        with patch.object(core, "is_running", return_value=True), patch.object(core, "model_loaded", return_value=True), \
                patch.object(core, "model_capabilities", return_value={"thinking"}), \
                patch.object(core, "model_thinking_options", return_value={"values":["low","high"]}), \
                patch.object(core, "open_ollama_stream", side_effect=attempts) as request:
            result = self.api.send_message({"model":"m", "content":"hello", "regenerate_style":"short"})
            self.assertTrue(result["ok"], result)
            self.assertTrue(self.end.wait(5))
            bodies = [json.loads(c.args[1]) for c in request.call_args_list]
        self.assertEqual([x["think"] for x in bodies], ["high", "low"])
        self.assertIn(core.REGEN_TEXT["short"], bodies[0]["messages"][-1]["content"])
        self.assertEqual(self.events[-1][0], "chat_done")
        user, reply = core.load_chats()[0]["messages"]
        self.assertEqual(user["content"], "hello")
        self.assertEqual(reply["content"], "OK")
        self.assertEqual(reply["context_tokens"], 20)
        self.assertIn("elapsed", reply)

    def test_model_thinking_options_and_per_model_resolution(self):
        muse_raw = {"values": ["low", "medium", "high", "xhigh"], "default": "xhigh"}
        info = core.normalize_model_thinking_options(muse_raw, {"completion", "thinking"})
        self.assertEqual(info["mode"], "levels")
        self.assertEqual(info["values"], ["low", "medium", "high", "xhigh"])
        self.assertEqual(info["default"], "xhigh")
        self.assertEqual(info["source"], "declared")
        # "max" must map to the model's highest supported value ("xhigh"), not "max".
        self.assertEqual(core.think_value("max", muse_raw), "xhigh")
        self.assertEqual(core.think_value("xhigh", muse_raw), "xhigh")
        # Without declared options, safe fallback maps "max" -> "high".
        self.assertEqual(core.think_value("max", None), "high")
        # Toggle-only model returns mode="toggle".
        toggle_info = core.normalize_model_thinking_options({"values": [True, False], "default": True})
        self.assertEqual(toggle_info["mode"], "toggle")
        self.assertEqual(toggle_info["values"], [False, True])
        self.assertIs(toggle_info["default"], True)
        # Model without thinking capability hides the selector.
        none_info = core.normalize_model_thinking_options(None, {"completion", "vision"})
        self.assertEqual(none_info["mode"], "none")
        self.assertEqual(none_info["source"], "unsupported")
        # Missing field when thinking capability is present uses safe fallback.
        fallback_info = core.normalize_model_thinking_options(None, {"completion", "thinking"})
        self.assertEqual(fallback_info["mode"], "levels")
        self.assertEqual(fallback_info["values"], ["low", "medium", "high"])
        self.assertEqual(fallback_info["default"], "medium")
        self.assertEqual(fallback_info["source"], "fallback")
        # Per-model setting takes precedence over global thinking_level and model default.
        settings = {"thinking_level": "low", "thinking_by_model": {"muse-glimmer-1.5": "medium", "bool-m": False}}
        self.assertEqual(
            core.resolve_think_value("muse-glimmer-1.5", settings, muse_raw, {"thinking"}),
            "medium",
        )
        self.assertEqual(
            core.resolve_think_value("muse-glimmer-1.5", {"thinking_level": "low"}, muse_raw, {"thinking"}),
            "xhigh",
        )
        self.assertIs(
            core.resolve_think_value("bool-m", settings, {"values": [False, True], "default": True}, {"thinking"}),
            False,
        )

    def test_get_model_thinking_and_update_setting_by_model(self):
        with patch.object(core, "model_thinking_options", return_value={"values": ["low", "medium", "high", "xhigh"], "default": "xhigh"}), \
                patch.object(core, "model_capabilities", return_value={"completion", "thinking"}):
            info = self.api.get_model_thinking("muse-glimmer-1.5")
        self.assertEqual(info["values"], ["low", "medium", "high", "xhigh"])
        self.assertEqual(info["default"], "xhigh")
        self.assertTrue(self.api.update_setting("thinking_by_model", {"muse-glimmer-1.5": "xhigh", "bool-m": True})["ok"])
        self.assertFalse(self.api.update_setting("thinking_by_model", {"m": 123})["ok"])

    def test_show_thinking_separates_field_and_tags_from_answer(self):
        self.api.settings.update(show_thinking=True, thinking_level="xhigh")
        chunks = [
            {"message": {"thinking": "Step 1. "}},
            {"message": {"thinking": "Step 2."}},
            {"message": {"content": "<thi"}},
            {"message": {"content": "nk>Tag reason</think>\n\nFinal answer."}},
            {"done": True, "eval_count": 5, "prompt_eval_count": 10},
        ]
        with patch.object(core, "is_running", return_value=True), \
                patch.object(core, "model_loaded", return_value=True), \
                patch.object(core, "model_capabilities", return_value={"thinking"}), \
                patch.object(core, "model_thinking_options", return_value={"values": ["low", "medium", "high", "xhigh"], "default": "xhigh"}), \
                patch.object(core, "open_ollama_stream", return_value=stream(*chunks)) as request:
            result = self.api.send_message({"model": "muse-glimmer-1.5", "content": "hi"})
            self.assertTrue(result["ok"], result)
            self.assertTrue(self.end.wait(5))
            sent_body = json.loads(request.call_args.args[1])
        self.assertEqual(sent_body["think"], "xhigh")
        done_event = self.events[-1][1]
        self.assertEqual(done_event["answer"], "Final answer.")
        self.assertEqual(done_event["thinking"], "Step 1. Step 2.Tag reason")
        self.assertIn("thinking_elapsed", done_event)
        reply = core.load_chats()[0]["messages"][1]
        self.assertEqual(reply["content"], "Final answer.")
        self.assertEqual(reply["thinking"], "Step 1. Step 2.Tag reason")
        self.assertIsNotNone(reply.get("thinking_elapsed"))
