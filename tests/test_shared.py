import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from backend import core
from backend.api.bridge import KernelAPI
from backend.services.web_security import is_app_origin_request, navigation_allowed
from backend.storage import appearance_store


class SharedTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(core, "data_dir", return_value=str(self.root)))
        self.api = KernelAPI()
        self.addCleanup(self.api.close)

    def test_only_local_entry(self):
        page = (self.root / "index.html").as_uri()
        self.assertTrue(navigation_allowed(page, self.root))
        self.assertTrue(is_app_origin_request("file:///", page, self.root))
        for url in ["https://example.invalid", "file://other/index.html", "file:////server/index.html",
                    page + "?x", page.replace("index.html", "other.html"), "about:blank"]:
            self.assertFalse(navigation_allowed(url, self.root))
            self.assertFalse(is_app_origin_request("file:///", url, self.root))

    def test_logs_and_settings(self):
        self.assertNotIn("sensitive-value", core.redact_secrets("token=sensitive-value"))
        for key, value in [("thinking_level", "full"), ("num_predict", True), ("show_thinking", 1),
                           ("last_workspace", "typo"), ("mic_consent", "false"), ("creativity", "bad"),
                           ("num_ctx_label", "4 096"), ("context_mode", None)]:
            self.assertFalse(self.api.update_setting(key, value)["ok"])
        self.assertTrue(self.api.update_setting("last_workspace", "kernel_code")["ok"])
        self.assertEqual(core.load_settings()["last_workspace"], "kernel_code")

    def test_reason_of_an_image_error(self):
        for text in ["this model is missing data required for image input", "image input is not supported",
                     "llama3.2:latest does not support vision", "runner doesn't support multimodal input"]:
            self.assertIn("не умеет работать с картинками", core.friendly_error(text))
        for text in ["model 'llama3.2-vision' not found", "llama3.2-vision:11b does not support tools",
                     "failed to decode image", "model requires more system memory"]:
            self.assertEqual(core.friendly_error(text), text)

    def test_appearance_recovery(self):
        original = {"version": 1, "profiles": []}
        appearance_store.save(original)
        incoming = {**original, "backup_original": True}
        appearance_store.save(incoming)
        self.assertTrue(incoming["backup_original"])
        self.assertEqual(appearance_store.load(), original)
        self.assertEqual(len(list(appearance_store.folder().glob("profiles-recovery-*.json"))), 1)

    def test_ollama_boundary(self):
        for url in ["http://host.invalid:11434", "http://127.0.0.1:8080", "http://127.0.0.1:11434/path"]:
            self.assertRaises(RuntimeError, core.validate_ollama_url, url)
        self.assertRaises(RuntimeError, core.ollama_request, "https://example.invalid/")
        with patch("urllib.request.build_opener") as build:
            core.ollama_request("/api/tags")
            args = build.call_args.args
            self.assertEqual(args[0].proxies, {})
            with self.assertRaises(core.urllib.error.HTTPError):
                args[1].redirect_request(build.return_value, None, 302, "", {}, "https://example.invalid")

    def test_catalogue_and_context(self):
        model = self.api.models[-1]["id"]
        items = self.api._all_models([model + ":latest"])
        self.assertEqual(len(items), len(self.api.models))
        self.assertEqual(items[-1]["installed_id"], model + ":latest")
        with patch.object(self.api, "_installed", return_value=None):
            self.assertIsNone(self.api.get_models()[0]["installed"])
        self.assertEqual(core.auto_context_limit(20000, 2048)[0], 32768)
        self.assertEqual(core.normalize_context_mode(None, "8 192"), "manual")
        self.assertEqual(core.think_value("max"), "high")

    def test_model_facts_are_kept_only_when_known(self):
        def facts(limit):
            return {"model_info": {"llama.context_length": limit}, "capabilities": ["tools"],
                    "thinking": {"values": ["low"]}}
        answers = [OSError("offline"), {"model_info": {}}, facts(4096), facts(4096), facts(8192)]

        def show(path, **kwargs):
            self.assertEqual(path, "/api/show")
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return io.BytesIO(json.dumps(answer).encode())

        core.forget_model_info()
        self.addCleanup(core.forget_model_info)
        with patch.object(core, "ollama_request", side_effect=show), \
                patch.object(self.api, "_installed", return_value=[]):
            self.assertEqual([core.model_context_limit("m") for _ in range(4)], [None, None, 4096, 4096])
            self.assertEqual(core.model_thinking_options("m")["values"], ["low"])
            self.assertEqual(core.model_capabilities("m"), {"tools"})
            # The "Обновить" button asks Ollama about every model again.
            self.api.refresh_models()
            self.assertEqual((core._MODEL_CAPABILITIES, core._MODEL_THINKING), ({}, {}))
            self.assertEqual(core.model_context_limit("m"), 8192)
        self.assertEqual(answers, [])

    def test_models_are_unloaded_before_the_program_exits(self):
        asked = []

        def request(path, data=None, timeout=None):
            if path == "/api/ps":
                return io.BytesIO(b'{"models": [{"name": "broken"}, {"name": "good"}]}')
            asked.append(json.loads(data))
            if asked[-1]["model"] == "broken":
                raise OSError("reset")
            time.sleep(0.2)
            asked.append("unloaded")
            return io.BytesIO(b"{}")

        self.api.settings["keep_alive"] = "Пока открыта программа"
        with patch.object(core, "ollama_request", side_effect=request):
            self.api.close()
            self.assertEqual(asked, [{"model": "broken", "keep_alive": 0},
                                     {"model": "good", "keep_alive": 0}, "unloaded"])

    def test_attachment_limits(self):
        import zipfile
        path = self.root / "sample.docx"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("word/document.xml", "<w:p>hello</w:p>")
        with patch.object(core, "DOCX_MAX_DOCUMENT_XML", 3):
            self.assertRaises(RuntimeError, core.read_attachment_text, str(path))
        self.assertIn("hello", core.read_attachment_text(str(path)))
        self.assertEqual(len(self.api._prepare_attachments([{"kind": "file_text", "text": "a"}] * 51)[2]), 51)
        with patch.object(self.api, "MAX_TOTAL_ATTACHMENT_BYTES", 3):
            self.assertRaises(RuntimeError, self.api._prepare_attachments, [{"kind": "file_text", "text": "тест"}])

    def test_branch_cancel_and_failed_save(self):
        import threading
        before = [{"role": "user", "content": "first"}, {"role": "assistant", "content": "answer"}]
        self.api._save_chat("a", "m", before)
        before.append({"role":"user", "content":"later"})
        self.assertEqual(len(self.api.chats[0]["messages"]), 2)
        cancelled = threading.Event()
        cancelled.set()
        self.api._chat_worker("t", cancelled, "m", before, "a", {"mock_mode": True}, replacing=True)
        self.assertEqual(self.api.chats, core.load_chats())
        self.assertEqual(len(self.api.chats[0]["messages"]), 2)
        with patch.object(core, "save_chats", return_value=False):
            self.assertRaises(OSError, self.api._save_chat, "a", "m", before)
        self.assertEqual(self.api.chats, core.load_chats())
