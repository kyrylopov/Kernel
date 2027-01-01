"""Consent and scope of archive cleanup using a private synthetic profile."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from backend.api.code import CodeAPIMixin
from backend.services.code.changes import Changes
from backend.storage import code_store
from backend.storage.code_store import CodeStore


class CodeArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, APPDATA=str(temp), LOCALAPPDATA=str(temp)))
        self.root = temp / "project"
        self.root.mkdir()
        self.store = CodeStore()
        self.pid = self.store.add_project(self.root)["id"]

    def fixture(self, name="sample.txt", *, delete=True, pid=None):
        pid = pid or self.pid
        tid = self.store.create_task(pid)["id"]
        changes = Changes(self.store, pid, tid)
        plan = changes.preview_mutation("write_file", {"path": name, "content": "fixture"}, {})
        changes.apply_mutation(plan)
        if delete:
            self.assertTrue(self.store.delete_task(pid, tid))
        return tid, self.store.task_backup_dir(pid, tid)

    def test_api_delete_preserves_archive_and_requires_separate_consent(self):
        api = CodeAPIMixin()
        api._emit = Mock()
        api.settings = {}
        api.developer_settings = {}
        api._init_code()
        self.addCleanup(api._shutdown_code)
        tid, archive = self.fixture(delete=False)
        self.assertEqual(api.code_delete_task(self.pid, tid), {"ok": True, "archived": True})
        journal = archive / "journal.json"
        self.assertTrue(journal.is_file())
        self.assertIsNone(self.store.get_task(self.pid, tid))
        first = api.code_preview_archives(self.pid, tid)
        self.assertEqual(first["count"], 1)
        self.assertEqual(first["bytes"], sum(f.stat().st_size for f in archive.rglob("*") if f.is_file()))
        token = first["request_id"]
        self.assertEqual(api.code_purge_archives(self.pid, token, False), {"ok": True, "removed": 0})
        self.assertFalse(api.code_purge_archives(self.pid, token, True)["ok"])
        self.assertTrue(journal.is_file())
        token = api.code_preview_archives(self.pid, tid)["request_id"]
        self.assertEqual(api.code_purge_archives(self.pid, token, True), {"ok": True, "removed": 1})
        self.assertFalse(archive.exists())
        self.assertEqual((self.root / "sample.txt").read_bytes(), b"fixture")
        empty = self.store.create_task(self.pid)
        self.assertEqual(api.code_delete_task(self.pid, empty["id"]), {"ok": True, "archived": False})

    def test_project_cleanup_keeps_active_and_later_tasks_and_other_projects(self):
        _, first = self.fixture()
        _, second = self.fixture("second.txt")
        active_id, active = self.fixture("active.txt", delete=False)
        other = self.root.with_name("another")
        other.mkdir()
        other_pid = self.store.add_project(other)["id"]
        _, foreign = self.fixture(pid=other_pid)
        self.store.set_active_project(self.pid)
        plan = self.store.preview_archives(self.pid)
        self.assertEqual(plan["count"], 2)
        _, later = self.fixture("later.txt")
        self.assertEqual(self.store.purge_archives(self.pid, plan["request_id"], True), 2)
        self.assertFalse(first.exists() or second.exists())
        for folder in (active, foreign, later):
            self.assertTrue(folder.is_dir())
        self.assertIsNotNone(self.store.get_task(self.pid, active_id))
        self.assertEqual(self.store.preview_archives(self.pid)["count"], 1)

    def test_preview_expiry_replay_scope_and_strict_boolean(self):
        tid, folder = self.fixture()
        for answer in (1, "true", None):
            token = self.store.preview_archives(self.pid, tid)["request_id"]
            with self.assertRaises(PermissionError):
                self.store.purge_archives(self.pid, token, answer)
            with self.assertRaises(PermissionError):
                self.store.purge_archives(self.pid, token, True)
        token = self.store.preview_archives(self.pid, tid)["request_id"]
        with self.assertRaises(PermissionError):
            self.store.purge_archives("other", token, True)
        token = self.store.preview_archives(self.pid, tid)["request_id"]
        with self.assertRaises(PermissionError):
            CodeStore().purge_archives(self.pid, token, True)
        with patch.object(code_store.time, "monotonic", return_value=float("inf")), self.assertRaises(PermissionError):
            self.store.purge_archives(self.pid, token, True)
        token = self.store.preview_archives(self.pid, tid)["request_id"]
        self.store.close_project(self.pid)
        self.store.add_project(self.root)
        with self.assertRaises(PermissionError):
            self.store.purge_archives(self.pid, token, True)
        self.assertTrue(folder.is_dir())

    def test_modified_archives_abort_before_deleting_anything(self):
        _, first = self.fixture()
        _, second = self.fixture("second.txt")
        token = self.store.preview_archives(self.pid)["request_id"]
        (second / "journal.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            self.store.purge_archives(self.pid, token, True)
        self.assertTrue((first / "journal.json").is_file())
        self.assertTrue((second / "journal.json").is_file())
        next(first.glob("*/after")).write_bytes(b"corrupt")
        token = self.store.preview_archives(self.pid)["request_id"]
        with self.assertRaises(RuntimeError):
            self.store.purge_archives(self.pid, token, True)
        self.assertTrue((first / "journal.json").is_file())

    def test_unrecognized_entries_unfinished_journal_and_restored_task_are_kept(self):
        tid, folder = self.fixture()
        journal = folder / "journal.json"
        original = json.loads(journal.read_text(encoding="utf-8"))
        for invalid in (
            dict(original, id="different"),
            dict(original, changes=[dict(original["changes"][0], state="prepared")]),
            dict(original, changes=[dict(original["changes"][0], id="../bad")]),
        ):
            journal.write_text(json.dumps(invalid), encoding="utf-8")
            self.assertIsNone(self.store.preview_archives(self.pid, tid)["request_id"])
        journal.write_text(json.dumps(original), encoding="utf-8")
        extra = folder / "unmanaged.txt"
        extra.write_text("unmanaged", encoding="utf-8")
        self.assertEqual(self.store.preview_archives(self.pid)["skipped"], 1)
        self.assertEqual(extra.read_text(), "unmanaged")
        extra.unlink()
        plan = self.store.preview_archives(self.pid)
        self.store.task_path(self.pid, tid).write_bytes(b"damaged")
        with self.assertRaises(RuntimeError):
            self.store.purge_archives(self.pid, plan["request_id"], True)
        self.assertIsNone(self.store.preview_archives(self.pid)["request_id"])
        self.assertTrue(journal.is_file())

    def test_directory_snapshots_and_reverted_changes(self):
        folder = self.root / "original"
        folder.mkdir()
        (folder / "test.txt").write_bytes(b"original")
        tid = self.store.create_task(self.pid)["id"]
        changes = Changes(self.store, self.pid, tid)
        move = changes.preview_mutation("rename_path", {"path": "original", "new_path": "moved"}, {})
        recorded = changes.apply_mutation(move)["change"]
        changes.apply_revert(changes.preview_revert(recorded["id"]))
        self.store.delete_task(self.pid, tid)
        archive = self.store.task_backup_dir(self.pid, tid)
        plan = self.store.preview_archives(self.pid, tid)
        self.assertEqual(self.store.purge_archives(self.pid, plan["request_id"], True), 1)
        self.assertFalse(archive.exists())
        self.assertEqual((folder / "test.txt").read_bytes(), b"original")

    def test_hardlinked_backup_is_rejected(self):
        tid, folder = self.fixture()
        source = self.root / "sample.txt"
        target = next(folder.glob("*/after"))
        target.unlink()
        try:
            os.link(source, target)
        except OSError as exc:
            self.skipTest(f"hard links unavailable in test directory: {exc}")
        self.assertIsNone(self.store.preview_archives(self.pid, tid)["request_id"])
        self.assertTrue(target.is_file())
        self.assertEqual(source.read_bytes(), b"fixture")
