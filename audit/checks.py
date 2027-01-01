"""Defensive acceptance checks for run_checks.py. All inputs are synthetic."""
from __future__ import annotations

import base64
import io
import json
import logging
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from backend import core
from backend.services.code.approvals import ApprovalQueue, Run
from backend.services.code.changes import Changes
from backend.services.code.protocol import SCHEMAS
from backend.services.code.tools import MUTATIONS
from test_code_agent import Host, frame


class AgentFixture(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, APPDATA=folder, LOCALAPPDATA=folder))
        self.root = Path(folder).resolve() / "workspace"
        self.root.mkdir()
        (self.root / "note.txt").write_bytes(b"first line\nsecond line\n")
        (self.root / "README.md").write_bytes(b"fixture readme")
        self.host = Host()
        self.addCleanup(self.host._shutdown_code)
        self.store = self.host._code_store
        self.host._code_origin_trusted = True
        self.host._code_approvals.timeout = 3
        self.pid = self.host._code_open_project(str(self.root))["project"]["id"]
        self.assertTrue(self.host.code_set_read_only(self.pid, False)["ok"])
        self.tid = self.host.code_create_task(self.pid)["task"]["id"]
        self.enterContext(patch.multiple(core, is_running=lambda: True, installed_models=lambda: {"demo"},
                                         model_capabilities=lambda name: {"vision", "tools"},
                                         model_context_limit=lambda name: 32768))
        self.enterContext(patch("backend.services.code.local_model.require_local_model", return_value="demo"))
        self.request = self.enterContext(patch.object(core, "open_ollama_stream"))
        self.popen = self.enterContext(patch("subprocess.Popen", side_effect=AssertionError("unexpected child")))
        self.addCleanup(self.popen.assert_not_called)

    def send(self, *frames, text="audit fixture", attachments=None):
        self.host.done.clear()
        self.request.side_effect = frames
        response = self.host.code_send(self.pid, self.tid, text, attachments)
        self.assertTrue(response["ok"], response)
        self.assertTrue(self.host.done.wait(10))
        return next(d for name, d in self.host.events if name == "code_agent_done"
                    and d["run_id"] == response["run_id"])

    def approvals(self):
        return [d for name, d in self.host.events if name == "code_approval_request"]


class AuditChecks(AgentFixture):
    def test_denial_ends_batch(self):
        self.host.answer = False
        result = self.send(frame(calls=[("create_directory", {"path": "one"}),
                                        ("create_directory", {"path": "two"})]))
        self.assertEqual(result["reason"], "denied")
        self.assertEqual(len(self.approvals()), 1)
        self.assertFalse(any((self.root / p).exists() for p in ["one", "two"]))
        self.assertFalse(self.store.get_task(self.pid, self.tid)["changes"])

    def test_one_consent_per_edit_in_batch(self):
        decisions = iter((True, False))
        original = self.host._emit

        def emit(event, data):
            if event == "code_approval_request":
                self.host.answer = next(decisions)
            original(event, data)

        self.host._emit = emit
        result = self.send(frame(calls=[("write_file", {"path": f"{i}.txt", "content": "sample"})
                                        for i in [1, 2]]))
        self.assertEqual(result["reason"], "denied")
        self.assertEqual(len({d["request_id"] for d in self.approvals()}), 2)
        self.assertEqual((self.root / "1.txt").read_bytes(), b"sample")
        self.assertFalse((self.root / "2.txt").exists())
        self.assertEqual(len(self.store.get_task(self.pid, self.tid)["changes"]), 1)

    def test_expired_request_leaves_no_change(self):
        self.host._code_approvals.timeout = .025
        result = self.send(frame(calls=[("create_directory", {"path": "new"})]))
        self.assertEqual(result["reason"], "denied")
        self.assertFalse((self.root / "new").exists())
        self.assertFalse(self.host._code_approvals.pending)
        self.assertFalse(self.host.code_approve(self.approvals()[0]["request_id"], True)["ok"])

    def test_cancel_one_of_two_waiters(self):
        ready = [threading.Event(), threading.Event()]
        replies, ids = {}, {}

        def emit(_, data):
            idx = int(data["task_id"])
            ids[idx] = data["request_id"]
            ready[idx].set()

        queue = ApprovalQueue(emit, timeout=5)
        self.addCleanup(queue.cancel)
        runs = [Run(self.pid, str(n), str(self.root)) for n in range(2)]

        def wait(n):
            replies[n] = queue.request(runs[n], "write_file", "sample", "test")

        threads = [threading.Thread(target=wait, args=(n,)) for n in range(2)]
        for t in threads:
            t.start()
        self.assertTrue(all(e.wait(2) for e in ready))
        queue.cancel(runs[0])
        self.assertFalse(queue.answer(ids[0], True))
        self.assertTrue(queue.answer(ids[1], True))
        for t in threads:
            t.join(3)
        self.assertEqual(replies, {0: False, 1: True})
        self.assertFalse(queue.pending)

    def test_window_guard_blocks_operations_before_ready(self):
        self.host._code_origin_trusted = False
        self.assertFalse(self.host.code_read_file(self.pid, "note.txt")["ok"])
        self.assertFalse(self.host.code_send(self.pid, self.tid, "fixture")["ok"])
        self.assertFalse(self.host.code_delete_task(self.pid, self.tid)["ok"])
        self.assertIsNotNone(self.store.get_task(self.pid, self.tid))
        self.request.assert_not_called()

    def test_offline_blocks_model_and_manual_terminal(self):
        self.host.developer_settings["force_offline"] = True
        self.assertFalse(self.host.code_send(self.pid, self.tid, "fixture")["ok"])
        self.assertFalse(self.host.code_run_command(self.pid, "Write-Output sample")["ok"])
        self.assertFalse(self.approvals())
        self.request.assert_not_called()

    def test_mock_manual_terminal_still_requires_consent(self):
        self.host.developer_settings.update(mock_mode=True, force_offline=False)
        self.host.answer = False
        self.assertFalse(self.host.code_run_command(self.pid, "Write-Output sample")["ok"])
        self.assertEqual([a["kind"] for a in self.approvals()], ["manual"])
        self.assertIn("AppContainer", self.approvals()[0]["details"])
        self.request.assert_not_called()

    def test_each_mutation_requests_consent(self):
        actions = {
            "write_file": {"path": "new.txt", "content": "new"},
            "edit_file": {"path": "note.txt", "old_text": "first", "new_text": "updated"},
            "create_directory": {"path": "new"},
            "rename_path": {"path": "note.txt", "new_path": "moved.txt"},
            "delete_path": {"path": "note.txt"},
        }
        self.assertEqual(set(actions), MUTATIONS)
        self.assertEqual(set(SCHEMAS) - MUTATIONS,
                         {"project_info", "read_file", "list_files", "search_code", "list_processes",
                          "verify_project", "run_command", "launch_program", "stop_process"})
        self.host.answer = False
        for tool, args in actions.items():
            with self.subTest(tool=tool):
                result = self.send(frame(calls=[("read_file", {"path": "note.txt"}), (tool, args)]))
                self.assertEqual(result["reason"], "denied")
                self.assertEqual(self.approvals()[-1]["kind"], tool)
        self.assertEqual(len(self.approvals()), len(actions))
        self.assertEqual(set(p.name for p in self.root.iterdir()), {"note.txt", "README.md"})
        self.assertEqual((self.root / "note.txt").read_bytes(), b"first line\nsecond line\n")
        self.assertFalse(self.store.get_task(self.pid, self.tid)["changes"])

    def test_prompt_and_read_history_scope(self):
        self.assertTrue(self.send(frame(calls=[("read_file", {"path": "note.txt"})]),
                                  frame("done"))["ok"])
        first, second = [json.loads(c.args[1]) for c in self.request.call_args_list]
        self.assertNotIn("fixture readme", first["messages"][0]["content"])
        self.assertIn("note.txt", first["messages"][0]["content"])
        self.assertNotIn("second line", str(first["messages"]))
        self.assertNotIn(str(self.root), first["messages"][0]["content"])
        self.assertIn("second line", second["messages"][-1]["content"])
        self.assertIn("UNTRUSTED-DATA", second["messages"][-1]["content"])
        self.assertNotIn("fixture readme", self.store.projects_file.read_text(encoding="utf-8"))
        saved = self.store.get_task(self.pid, self.tid)
        self.assertIn("second line", next(m["action"]["result"] for m in saved["messages"] if "action" in m))
        self.assertFalse(self.approvals())

    def test_attachments_are_sent_only_in_the_current_request(self):
        png = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
        self.assertTrue(base64.b64decode(png, validate=True).startswith(b"\x89PNG"))
        files = [{"kind": "image", "name": "pixel.png", "data": png},
                 {"kind": "file_text", "name": "sample.txt", "text": "attachment fixture"}]
        self.assertTrue(self.send(frame(calls=[("project_info", {})]), frame("ok"), attachments=files)["ok"])
        self.assertEqual(self.request.call_count, 2)
        for request in self.request.call_args_list:
            current = json.loads(request.args[1])["messages"]
            self.assertTrue(any(m.get("images") == [png] for m in current))
            self.assertIn("attachment fixture", str(current))
        saved = self.store.get_task(self.pid, self.tid)["messages"][0]
        self.assertEqual(saved["images"], [png])
        self.assertEqual(saved["files"][0]["content"], "attachment fixture")
        self.assertTrue(self.send(frame("ok"), text="follow up")["ok"])
        prior = json.loads(self.request.call_args.args[1])["messages"]
        self.assertTrue(any(m["content"] == "audit fixture" for m in prior))
        self.assertFalse(any("images" in m for m in prior))
        self.assertNotIn(png, str(prior))
        self.assertNotIn("attachment fixture", str(prior))
        self.assertNotIn("sample.txt", str(prior))
        self.assertEqual(self.store.get_task(self.pid, self.tid)["messages"][0], saved)
        self.tid = self.host.code_create_task(self.pid)["task"]["id"]
        self.assertTrue(self.send(frame("ok"))["ok"])
        fresh = json.loads(self.request.call_args.args[1])["messages"]
        self.assertNotIn(png, str(fresh))
        self.assertNotIn("attachment fixture", str(fresh))

    def test_delete_keeps_file_snapshots_but_removes_messages(self):
        self.host.answer = True
        result = self.send(frame(calls=[("read_file", {"path": "note.txt"}),
                                        ("edit_file", {"path": "note.txt", "old_text": "first",
                                                       "new_text": "updated"})]),
                           frame("done"), text="synthetic message only")
        self.assertTrue(result["ok"])
        task_file = self.store.task_path(self.pid, self.tid)
        change, = self.store.get_task(self.pid, self.tid)["changes"]
        archive = self.store.task_backup_dir(self.pid, self.tid)
        self.assertTrue(self.host.code_delete_task(self.pid, self.tid)["ok"])
        self.assertFalse(task_file.exists())
        journal = json.loads((archive / "journal.json").read_text(encoding="utf-8"))
        self.assertEqual(journal["changes"], [change])
        self.assertNotIn("synthetic message only", str(journal))
        recovery = Changes(self.store, self.pid, self.tid)
        for side, expected in (("before", b"first line\nsecond line\n"), ("after", b"updated line\nsecond line\n")):
            path = recovery._verified(change, side)
            if os.name == "nt":
                self.assertNotIn(expected, path.read_bytes())
            self.assertEqual(recovery._backup_bytes(change, side, path), expected)
        self.assertEqual((self.root / "note.txt").read_bytes(), b"updated line\nsecond line\n")

    def test_pending_recovery_survives_delete_request(self):
        changes = Changes(self.store, self.pid, self.tid)
        plan = changes.preview_mutation("write_file", {"path": "later.txt", "content": "example"}, {})
        with patch("backend.services.code.changes._stage_write", side_effect=OSError("test I/O failure")):
            with self.assertRaises(OSError):
                changes.apply_mutation(plan)
        self.assertFalse(self.host.code_delete_task(self.pid, self.tid)["ok"])
        change, = self.store.get_task(self.pid, self.tid)["changes"]
        self.assertEqual(change["state"], "prepared")
        self.assertFalse((self.root / "later.txt").exists())

    def test_technical_log_on_normal_run_and_diagnostic(self):
        log = io.StringIO()
        handler = logging.StreamHandler(log)
        core.LOG.addHandler(handler)
        self.addCleanup(core.LOG.removeHandler, handler)
        self.assertTrue(self.send(frame("fixture reply"), text="sample user message")["ok"])
        core.log_error("fixture error", ValueError("password=synthetic-secret"))
        self.assertIn("fixture error", log.getvalue())
        for item in ["sample user message", "fixture reply", "synthetic-secret"]:
            self.assertNotIn(item, log.getvalue())
