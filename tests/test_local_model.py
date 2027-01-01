"""Synthetic Ollama metadata and streams only. No local or public server is used."""
import io
import json
import unittest
import urllib.error
from unittest.mock import Mock, patch

from backend import core
from backend.core import start_ollama as start_managed_ollama
from backend.api.code import CodeAPIMixin
from backend.services.code import local_model
from backend.services.code.approvals import Run
from backend.services.code.protocol import InvalidStream, Protocol


class LocalModelTests(unittest.TestCase):
    def setUp(self):
        self.tag = {"name": "Demo:latest", "model": "Demo:latest", "digest": "a" * 64,
                    "size": 1_000_000_000, "details": {"format": "gguf"}}
        self.show = {"details": {"format": "gguf"}, "model_info": {"general.architecture": "example"}}
        self.data = {"/api/status": {"cloud": {"disabled": True}}, "/api/tags": {"models": [self.tag]},
                     "/api/show": self.show}
        self.request = self.enterContext(patch.object(core, "ollama_request", side_effect=self.metadata))
        self.stream = self.enterContext(patch.object(core, "open_ollama_stream"))
        self.task_run = Run("p", "t", "fixture", {"model": "demo"})
        fs = Mock()
        fs.summary.return_value = {"readme": "private fixture"}
        fs.tree.return_value = []
        self.protocol = Protocol(self.task_run, fs, {"messages": []},
                                 {"id": "m", "text": "private question", "role": "user"})

    def metadata(self, path, **kwargs):
        value = self.data[path]
        return io.BytesIO(value if isinstance(value, bytes) else json.dumps(value).encode())

    def test_managed_server_starts_with_cloud_disabled_and_reuses_running_server(self):
        with patch.object(core, "find_ollama", return_value="fixture.exe"), \
                patch.object(core, "_OLLAMA_PROCESS", None), \
                patch.object(core, "is_running", side_effect=[False, True, True]), \
                patch.object(core.subprocess, "Popen") as start:
            self.assertTrue(start_managed_ollama())
            self.assertTrue(start_managed_ollama())
            start.assert_called_once()
            self.assertEqual(start.call_args.args[0], ["fixture.exe", "serve"])
            env = start.call_args.kwargs["env"]
            self.assertEqual(env["OLLAMA_NO_CLOUD"], "1")
            self.assertEqual(env["OLLAMA_HOST"], "127.0.0.1:11434")
        self.request.assert_not_called()
        self.stream.assert_not_called()

    def test_metadata_only_and_exact_installed_name(self):
        self.assertEqual(local_model.require_local_model("demo"), "Demo:latest")
        status, tags, show = self.request.call_args_list
        self.assertEqual([item.args[0] for item in (status, tags, show)], ["/api/status", "/api/tags", "/api/show"])
        self.assertIsNone(status.kwargs["data"])
        self.assertIsNone(tags.kwargs["data"])
        self.assertEqual(json.loads(show.kwargs["data"]), {"model": "Demo:latest"})
        for item in (status, tags, show):
            self.assertLessEqual(item.kwargs["timeout"], 3)

    def test_installed_gguf_and_safetensors(self):
        for name, fmt in (("hf.co/example/Local-GGUF:Q4_K_M", "gguf"), ("lab/small:3b", "safetensors")):
            with self.subTest(name=name):
                self.tag.update(name=name, model=name, details={"format": fmt})
                self.show["details"]["format"] = fmt
                self.assertEqual(local_model.require_local_model(name), name)

    def test_cloud_selection_rejected_before_metadata(self):
        for name in ("demo:cloud", "demo:2b-CLOUD", "demo-cloud:latest", "demo@cloud"):
            with self.subTest(name=name), self.assertRaises(PermissionError):
                local_model.require_local_model(name)
        self.request.assert_not_called()

    def test_cloud_must_be_disabled_and_status_unambiguous(self):
        for value in (False, None, "true", 1, [], {}):
            self.data["/api/status"] = {"cloud": {"disabled": value}}
            with self.subTest(value=value), self.assertRaisesRegex(PermissionError, "OLLAMA_NO_CLOUD"):
                self.protocol.ask()
        for body in (b'{}', b'{"cloud":{"disabled":true,"disabled":false}}', b'broken'):
            self.data["/api/status"] = body
            with self.subTest(body=body), self.assertRaises(PermissionError):
                self.protocol.ask()
        self.stream.assert_not_called()
        self.assertEqual({c.args[0] for c in self.request.call_args_list}, {"/api/status"})

    def test_metadata_failure_and_oversize_do_not_reach_chat(self):
        self.request.side_effect = TimeoutError("untrusted response text")
        with self.assertRaises(PermissionError) as error:
            self.protocol.ask()
        self.assertNotIn("untrusted response text", str(error.exception))
        self.request.side_effect = self.metadata
        for setting in ("_STATUS_LIMIT", "_TAGS_LIMIT", "_SHOW_LIMIT"):
            with self.subTest(setting=setting), patch.object(local_model, setting, 5), self.assertRaises(PermissionError):
                self.protocol.ask()
        self.stream.assert_not_called()

    def test_remote_alias_rejected_in_list_or_model_details(self):
        for endpoint, record in (("tags", self.tag), ("show", self.show)):
            for key in ("remote_model", "remote_host"):
                with self.subTest(endpoint=endpoint, key=key), patch.dict(record, {key: "remote"}), \
                        self.assertRaises(PermissionError):
                    self.protocol.ask()
        self.stream.assert_not_called()

    def test_unknown_ambiguous_or_unconfirmed_model_denied(self):
        for tags in ([], [self.tag, self.tag], [dict(self.tag, size=0)], [dict(self.tag, digest=None)],
                     [dict(self.tag, details={})], [dict(self.tag, model="other")]):
            self.data["/api/tags"] = {"models": tags}
            with self.subTest(tags=tags), self.assertRaises(PermissionError):
                self.protocol.ask()
        self.data["/api/tags"] = {"models": [self.tag]}
        self.show["details"] = {"format": "safetensors"}
        with self.assertRaises(PermissionError):
            self.protocol.ask()
        self.stream.assert_not_called()

    def test_bridge_checks_before_capabilities_or_snapshot(self):
        api = CodeAPIMixin()
        api._code_closed = False
        api._code_origin_trusted = True
        api._code_store = Mock()
        api._code_store.load_settings.return_value = {}
        api.developer_settings = {}
        self.data["/api/status"] = {"cloud": {"disabled": False}}
        with patch.object(core, "is_running", return_value=True), patch.object(core, "model_capabilities") as caps:
            result = api.code_model_capabilities("demo")
            self.assertFalse(result["ok"])
            self.assertIn("OLLAMA_NO_CLOUD", result["error"])
            with self.assertRaises(PermissionError):
                api._code_snapshot(self.task_run, [])
            caps.assert_not_called()
        self.stream.assert_not_called()

    def test_no_reuse_across_steps(self):
        self.stream.return_value = io.BytesIO(b'{"done":true,"message":{"content":"done"}}')
        self.assertEqual(self.protocol.ask()[0], "done")
        self.assertEqual(json.loads(self.stream.call_args.args[1])["model"], "Demo:latest")
        self.data["/api/status"] = {"cloud": {"disabled": False}}
        with self.assertRaises(PermissionError):
            self.protocol.ask()
        self.stream.assert_called_once()

    def test_recheck_before_retry_after_http_400(self):
        def unsupported(*args, **kwargs):
            self.data["/api/status"] = {"cloud": {"disabled": False}}
            raise urllib.error.HTTPError("", 400, "tools", None, io.BytesIO(b"tools unsupported"))

        self.stream.side_effect = unsupported
        with self.assertRaises(PermissionError):
            self.protocol.ask()
        self.stream.assert_called_once()
        self.assertEqual(self.request.call_args.args[0], "/api/status")

    def test_remote_response_discarded(self):
        self.stream.return_value = io.BytesIO(b'{"remote_model":"other","done":true,"message":{"content":"done"}}')
        with self.assertRaises(InvalidStream):
            self.protocol.ask()
