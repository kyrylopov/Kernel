"""Task history protection and explicit erasure, using only temporary profiles."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from backend.api.code import CodeAPIMixin
from backend.services.code.changes import Changes
from backend.services.code.terminal import Entry
from backend.storage import code_privacy, code_store
from backend.storage.code_store import CodeStore


class CodePrivacyTests(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, APPDATA=str(temp), LOCALAPPDATA=str(temp)))
        self.root = temp / "workspace"
        self.root.mkdir()
        self.store = CodeStore()
        self.pid = self.store.add_project(self.root)["id"]
        self.task = self.store.create_task(self.pid, "sample title", "sample model")
        self.tid = self.task["id"]
        self.path = self.store.task_path(self.pid, self.tid)

    def populate(self):
        self.store.append_message(self.task, "user", "sample question", images=["cGl4ZWxkYXRh"],
                                  image_names=["sample.png"],
                                  files=[{"name": "sample.txt", "content": "sample contents"}])
        self.store.append_message(self.task, "action", action={"result": "sample excerpt", "diff": "sample diff"})
        self.store.append_message(self.task, "assistant", "sample answer")

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_only_protected_history_reaches_atomic_writer(self):
        with patch.object(code_store, "_atomic_write", wraps=code_store._atomic_write) as writer:
            self.populate()
        self.assertEqual(writer.call_count, 3)
        for call in writer.call_args_list:
            path, raw = call.args
            self.assertEqual(path, self.path)
            stored = json.loads(raw)
            self.assertNotIn("title", stored)
            self.assertNotIn("messages", stored)
            self.assertEqual(stored["protected_history"]["format"], "dpapi-user-v1")
            for value in ("sample title", "sample question", "sample.png", "sample.txt", "sample contents",
                          "sample excerpt", "sample diff", "sample answer", "cGl4ZWxkYXRh"):
                self.assertNotIn(value.encode(), raw)
        self.assertEqual(CodeStore().get_task(self.pid, self.tid), self.task)
        self.assertEqual(self.store.list_tasks(self.pid)[0]["title"], "sample title")

    def test_old_task_remains_untouched_until_successful_save(self):
        legacy = dict(self.task, messages=[{"role": "user", "text": "old conversation"}])
        legacy.pop("revision")
        old = json.dumps(legacy).encode()
        self.path.write_bytes(old)
        task = self.store.get_task(self.pid, self.tid)
        self.assertEqual(task, legacy)
        self.assertEqual(self.path.read_bytes(), old)
        with patch.object(code_store.os, "replace", side_effect=OSError("test I/O failure")):
            with self.assertRaises(OSError):
                self.store.save_task(task)
        self.assertEqual(self.path.read_bytes(), old)
        self.store.append_message(task, "assistant", "new reply")
        self.assertEqual(CodeStore().get_task(self.pid, self.tid), task)
        self.assertEqual(task["messages"][0]["text"], "old conversation")
        self.assertEqual(task["revision"], 1)
        if os.name == "nt":
            self.assertNotIn(b"old conversation", self.path.read_bytes())
            self.assertIn("protected_history", json.loads(self.path.read_bytes()))

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_encryption_failure_keeps_previous_task(self):
        self.populate()
        old = self.path.read_bytes()
        with patch.object(code_privacy, "_dpapi", side_effect=OSError("test user profile unavailable")):
            with self.assertRaises(RuntimeError):
                self.store.create_task(self.pid, "new private title")
            with self.assertRaises(ValueError):
                self.store.clear_history(self.pid, self.tid)
        self.assertEqual(self.path.read_bytes(), old)
        self.assertEqual(self.store.count_tasks(self.pid), 1)
        self.assertEqual(self.store.get_task(self.pid, self.tid), self.task)

    @unittest.skipUnless(os.name == "nt", "Windows DPAPI")
    def test_mismatched_history_is_reported_without_rewriting(self):
        second = self.store.create_task(self.pid, "second task")
        original = json.loads(self.path.read_bytes())
        other = json.loads(self.store.task_path(self.pid, second["id"]).read_bytes())
        original["protected_history"] = other["protected_history"]
        raw = json.dumps(original).encode()
        self.path.write_bytes(raw)
        with self.assertRaises(ValueError):
            self.store.get_task(self.pid, self.tid)
        with patch.object(code_store.core, "log_error"):
            damaged = []
            self.assertEqual([t["id"] for t in self.store.list_tasks(self.pid, damaged)], [second["id"]])
        self.assertEqual(damaged, [str(self.path)])
        self.assertEqual(self.path.read_bytes(), raw)

    def test_malformed_envelope_cannot_be_treated_as_legacy(self):
        for value in (None, {}, {"format": "unknown", "data": "sample"}):
            with self.subTest(value=value):
                self.path.write_text(json.dumps({**self.task, "protected_history": value}), encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.store.get_task(self.pid, self.tid)

    def test_clear_history_keeps_journal_and_blocks_stale_writes(self):
        self.populate()
        changes = Changes(self.store, self.pid, self.tid)
        plan = changes.preview_mutation("write_file", {"path": "file.txt", "content": "sample file"}, {})
        change = changes.apply_mutation(plan)["change"]
        old = self.store.get_task(self.pid, self.tid)
        other = self.store.create_task(self.pid, "other")
        cleared = self.store.clear_history(self.pid, self.tid)
        self.assertEqual(cleared["messages"], [])
        self.assertEqual(cleared["title"], "Новая задача")
        self.assertEqual(cleared["model"], "sample model")
        self.assertEqual(cleared["revision"], old["revision"] + 1)
        self.assertEqual(cleared["changes"], [change])
        self.assertEqual((self.root / "file.txt").read_bytes(), b"sample file")
        self.assertEqual(CodeStore().get_task(self.pid, self.tid), cleared)
        self.assertEqual(self.store.get_task(self.pid, other["id"]), other)
        with self.assertRaises(RuntimeError):
            self.store.save_task(old)
        self.assertTrue(changes.apply_revert(changes.preview_revert(change["id"]))["ok"])
        self.assertFalse((self.root / "file.txt").exists())

    def test_clear_history_rejects_missing_or_closed(self):
        self.populate()
        with self.assertRaises(ValueError):
            self.store.clear_history(self.pid, "unknown")
        self.store.close_project(self.pid)
        with self.assertRaises(ValueError):
            self.store.clear_history(self.pid, self.tid)
        self.assertEqual(self.store.get_task(self.pid, self.tid), self.task)

    def test_api_clear_rejects_active_task_and_retains_manual_output(self):
        self.populate()
        api = CodeAPIMixin()
        api._emit = Mock()
        api._code_origin_trusted = True
        api.settings = {}
        api.developer_settings = {}
        api._init_code()
        self.addCleanup(api._shutdown_code)
        run = api._code_reserve(self.pid, self.tid)
        self.assertFalse(api.code_clear_history(self.pid, self.tid)["ok"])
        api._code_release(run)
        entry = Entry(run.owner(), None, None, "task")
        self.addCleanup(entry.ready.set)
        manual = Entry(dict(run.owner(), task_id=None), None, None, "manual")
        manual.ready.set()
        api._code_terminal.entries.update({e.command_id: e for e in (entry, manual)})
        self.assertFalse(api.code_clear_history(self.pid, self.tid)["ok"])
        self.assertEqual(self.store.get_task(self.pid, self.tid), self.task)
        api._emit.assert_not_called()
        entry.ready.set()
        response = api.code_clear_history(self.pid, self.tid)
        self.assertTrue(response["ok"], response)
        self.assertEqual(response["task"]["messages"], [])
        self.assertEqual(self.store.get_task(self.pid, self.tid), response["task"])
        self.assertEqual(set(api._code_terminal.entries), {manual.command_id})
        api._emit.assert_called_once()
        event, detail = api._emit.call_args.args
        self.assertEqual(event, "code_task_changed")
        self.assertEqual(detail["task"]["message_count"], 0)

    def test_limit_applies_before_encryption(self):
        task = dict(self.task, messages=[{"role": "user", "text": "тест" * 100}])
        size = len(json.dumps(task, ensure_ascii=False).encode())
        stored = code_privacy.protect_history(task, size)
        self.assertEqual(code_privacy.restore_history(stored, size), task)
        with self.assertRaises(RuntimeError):
            code_privacy.protect_history(task, size - 1)
        if os.name == "nt":
            with self.assertRaises(ValueError):
                code_privacy.restore_history(stored, size - 1)
