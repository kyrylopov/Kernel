"""Lifecycle and recovery contracts for synthetic tasks. Run with --recovery."""
from unittest.mock import patch

from backend.services.code.changes import Changes
from backend.storage.code_store import CodeStore
from checks import AgentFixture
from test_code_agent import frame


class Lifecycle(AgentFixture):
    def pending(self, tid=None, calls=None):
        self.host._code_approvals.timeout = 20
        self.host.pending.clear()
        if calls is None:
            calls = [("write_file", {"path": "proposal.txt", "content": "draft"})]
        self.request.side_effect = [frame(calls=calls), frame("finished")]
        accepted = self.host.code_send(self.pid, tid or self.tid, "review fixture")
        self.assertTrue(accepted["ok"], accepted)
        self.assertTrue(self.host.pending.wait(8))
        rid = accepted["run_id"]
        approval, = [a for a in self.approvals() if a["run_id"] == rid]
        return approval, self.host._code_runs[rid].thread

    def decide(self, ticket, allow=True):
        approval, thread = ticket
        self.assertTrue(self.host.code_approve(approval["request_id"], allow)["ok"])
        thread.join(10)
        self.assertFalse(thread.is_alive())
        done, = [d for name, d in self.host.events if name == "code_agent_done"
                 and d["run_id"] == approval["run_id"]]
        self.assertNotIn(approval["run_id"], self.host._code_runs)
        return done

    def assert_invalidated(self, ticket):
        approval, thread = ticket
        self.assertFalse(thread.is_alive())
        self.assertFalse(self.host.code_approve(approval["request_id"], True)["ok"])
        self.assertFalse((self.root / "proposal.txt").exists())
        self.assertNotIn(approval["run_id"], self.host._code_runs)
        self.assertNotIn(approval["request_id"], self.host._code_approvals.pending)

    def test_change_to_mock_while_waiting_cancels_edit(self):
        ticket = self.pending()
        self.host.developer_settings["mock_mode"] = True
        done = self.decide(ticket)
        self.assertFalse(done["ok"])
        self.assertFalse((self.root / "proposal.txt").exists())
        self.assertFalse(self.store.get_task(self.pid, self.tid)["changes"])
        self.assertEqual(self.request.call_count, 1)

    def test_offline_transition_rechecks_command_permission(self):
        with patch.object(self.host._code_terminal, "wait") as start:
            ticket = self.pending(calls=[("run_command", {"command": "Write-Output sample"})])
            self.host.developer_settings["force_offline"] = True
            done = self.decide(ticket)
            self.assertFalse(done["ok"])
            start.assert_not_called()
        self.assertFalse(self.host._code_terminal.entries)

    def test_close_project_during_consent_preserves_task(self):
        ticket = self.pending()
        self.assertTrue(self.host.code_close_project(self.pid)["ok"])
        self.assert_invalidated(ticket)
        self.assertTrue(self.host._code_open_project(str(self.root))["ok"])
        task = self.host.code_get_task(self.pid, self.tid)["task"]
        self.assertFalse(task["changes"])
        self.assertEqual(task["messages"][0]["text"], "review fixture")

    def test_delete_while_waiting_keeps_other_task_live(self):
        other = self.host.code_create_task(self.pid)["task"]["id"]
        first = self.pending()
        second = self.pending(other)
        self.assertTrue(self.host.code_delete_task(self.pid, self.tid)["ok"])
        self.assert_invalidated(first)
        self.assertIsNone(self.store.get_task(self.pid, self.tid))
        self.assertIn(second[0]["request_id"], self.host._code_approvals.pending)
        self.assertEqual(self.decide(second, False)["reason"], "denied")
        self.assertFalse(self.store.get_task(self.pid, other)["changes"])

    def test_shutdown_invalidates_pending_request(self):
        ticket = self.pending()
        self.host._shutdown_code()
        self.assert_invalidated(ticket)
        self.assertTrue(self.host._code_approvals.closed)
        self.assertFalse(self.host.code_bootstrap()["ok"])
        self.assertFalse(self.store.get_task(self.pid, self.tid)["changes"])

    def test_concurrent_proposals_keep_first_confirmed_version(self):
        other = self.host.code_create_task(self.pid)["task"]["id"]

        def actions(value):
            return [("read_file", {"path": "note.txt"}),
                    ("edit_file", {"path": "note.txt", "old_text": "first", "new_text": value})]

        first = self.pending(self.tid, actions("alpha"))
        second = self.pending(other, actions("beta"))
        self.assertEqual(len(self.host._code_approvals.pending), 2)
        self.request.side_effect = [frame("finished"), frame("finished")]
        self.assertTrue(self.decide(first)["ok"])
        self.assertEqual(self.decide(second)["reason"], "tool_error")
        self.assertEqual((self.root / "note.txt").read_bytes(), b"alpha line\nsecond line\n")
        self.assertEqual(len(self.store.get_task(self.pid, self.tid)["changes"]), 1)
        self.assertFalse(self.store.get_task(self.pid, other)["changes"])

    def test_initial_save_error_releases_task_for_retry(self):
        with patch.object(self.store, "append_message", side_effect=OSError("test storage unavailable")):
            failed = self.host.code_send(self.pid, self.tid, "unsaved draft")
        self.assertFalse(failed["ok"])
        self.assertFalse(self.host._code_runs)
        self.request.assert_not_called()
        self.assertFalse(self.store.get_task(self.pid, self.tid)["messages"])
        self.assertTrue(self.send(frame("ok"), text="retry")["ok"])
        self.assertEqual(self.request.call_count, 1)

    def test_failed_action_history_keeps_committed_file_recoverable(self):
        append = self.store.append_message

        def save(task, role, *args, **kwargs):
            if role == "action":
                raise OSError("test history write failed")
            return append(task, role, *args, **kwargs)

        self.host.answer = True
        with patch.object(self.store, "append_message", side_effect=save):
            done = self.send(frame(calls=[("write_file", {"path": "output.txt", "content": "one"})]))
        self.assertEqual(done["reason"], "save_failed")
        self.assertEqual((self.root / "output.txt").read_bytes(), b"one")
        change, = self.store.get_task(self.pid, self.tid)["changes"]
        self.assertEqual(change["state"], "applied")
        self.assertTrue(self.host.code_revert_change(self.pid, self.tid, change["id"])["ok"])
        self.assertEqual([a["kind"] for a in self.approvals()], ["write_file", "revert"])
        self.assertFalse((self.root / "output.txt").exists())


class Rollback(AgentFixture):
    def setUp(self):
        super().setUp()
        self.path = self.root / "note.txt"
        self.original = self.path.read_bytes()
        self.changes = Changes(self.store, self.pid, self.tid)
        read = self.changes.fs.read_text("note.txt")
        plan = self.changes.preview_mutation("write_file", {"path": "note.txt", "content": "edited"},
                                             {"note.txt": read["sha256"]})
        self.cid = self.changes.apply_mutation(plan)["change"]["id"]
        self.plan = self.changes.preview_revert(self.cid)

    def reopen(self):
        store = CodeStore()
        change, = store.get_task(self.pid, self.tid)["changes"]
        self.assertEqual(change["state"], "reverting")
        self.assertEqual(store.list_tasks(self.pid)[0]["pending_changes"], 1)
        self.assertFalse(self.host.code_delete_task(self.pid, self.tid)["ok"])
        return Changes(store, self.pid, self.tid)

    def interrupt_before_restore(self):
        with patch("backend.services.code.changes._stage_write", side_effect=OSError("test interrupted restore")):
            with self.assertRaises(OSError):
                self.changes.apply_revert(self.plan)

    def test_retry_after_interruption_before_restore(self):
        self.interrupt_before_restore()
        self.assertEqual(self.path.read_bytes(), b"edited")
        fresh = self.reopen()
        plan = fresh.preview_revert(self.cid)
        self.assertFalse(plan["unchanged"])
        self.assertTrue(fresh.apply_revert(plan)["change"]["reverted"])
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_finish_journal_after_interruption_after_restore(self):
        save = self.store.save_task

        def fail_final(task):
            if task["changes"][-1]["state"] == "reverted":
                raise OSError("test journal unavailable")
            save(task)

        with patch.object(self.store, "save_task", side_effect=fail_final), self.assertRaises(OSError):
            self.changes.apply_revert(self.plan)
        self.assertEqual(self.path.read_bytes(), self.original)
        fresh = self.reopen()
        plan = fresh.preview_revert(self.cid)
        self.assertTrue(plan["unchanged"])
        with patch.object(fresh, "_perform") as rewrite:
            self.assertTrue(fresh.apply_revert(plan)["change"]["reverted"])
            rewrite.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_recovery_preserves_subsequent_manual_edit(self):
        self.interrupt_before_restore()
        self.path.write_bytes(b"manual revision")
        fresh = self.reopen()
        with self.assertRaises(RuntimeError):
            fresh.preview_revert(self.cid)
        self.assertEqual(self.path.read_bytes(), b"manual revision")
        self.assertEqual(self.store.list_tasks(self.pid)[0]["pending_changes"], 1)
