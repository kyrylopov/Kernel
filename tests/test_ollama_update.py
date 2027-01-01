"""Ollama updates: version comparison, rollback, and nothing is installed without the user's consent."""
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from backend import core
from backend.api.bridge import KernelAPI
from backend.services import system


class VersionTests(unittest.TestCase):
    def test_compare_numeric_components(self):
        cases = [
            ("0.40.25", "0.40.24", 1),
            ("v0.40.25", "0.40.24", 1),
            ("0.40.24", "v0.40.25", -1),
            ("0.40.24", "0.40.24", 0),
            ("v1.2.3", "1.2.3", 0),
            ("0.9.0", "0.40.0", -1),
            ("1.0", "1.0.0", 0),
            ("0.40.0-rc1", "0.40.0", -1),
            ("0.40.0", "0.40.0-rc1", 1),
        ]
        for left, right, expected in cases:
            with self.subTest(left=left, right=right):
                self.assertEqual(core.ollama_version_compare(left, right), expected)

    def test_compare_unparseable(self):
        self.assertIsNone(core.ollama_version_compare("", "0.40.24"))
        self.assertIsNone(core.ollama_version_compare("0.40.24", None))
        self.assertIsNone(core.ollama_version_key("не версия"))

    def test_resolve_setup_asset(self):
        import io
        import json
        digest = "d" * 64
        body = f"{digest}  ./OllamaSetup.exe\n".encode()
        release = {"tag_name": "v0.40.25", "assets": [
            {"name": "OllamaSetup.exe", "browser_download_url": "https://example.test/OllamaSetup.exe",
             "size": 12345},
            {"name": "sha256sum.txt", "browser_download_url": "https://example.test/sha256sum.txt"},
        ]}
        with patch.object(core.urllib.request, "urlopen",
                          side_effect=[io.BytesIO(json.dumps(release).encode()), io.BytesIO(body)]):
            resolved = core.resolve_ollama_setup_full()
        self.assertEqual(resolved["tag"], "v0.40.25")
        self.assertEqual(resolved["sha256"], digest)
        self.assertEqual(resolved["size"], 12345)

    def test_parse_required_version(self):
        message = "model requires ollama version v0.40.25 or newer (current version is v0.40.24)"
        self.assertEqual(core.parse_required_ollama_version(message), "0.40.25")
        self.assertIsNone(core.parse_required_ollama_version("connection refused"))
        self.assertIsNone(core.parse_required_ollama_version(""))


class RollbackTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.target = self.temp / "ollama"
        self.staging = self.temp / "stage"
        self.target.mkdir()
        (self.target / "ollama.exe").write_bytes(b"old")
        self.staging.mkdir()
        (self.staging / "ollama.exe").write_bytes(b"new")

    def test_successful_replace_removes_backup(self):
        self.assertTrue(core.replace_ollama(str(self.staging), str(self.target), lambda: True))
        self.assertEqual((self.target / "ollama.exe").read_bytes(), b"new")
        self.assertFalse(Path(str(self.target) + ".prev").exists())

    def test_failed_verify_rolls_back(self):
        self.assertFalse(core.replace_ollama(str(self.staging), str(self.target), lambda: False))
        self.assertEqual((self.target / "ollama.exe").read_bytes(), b"old")
        self.assertFalse(Path(str(self.target) + ".prev").exists())

    def test_fresh_install_without_previous(self):
        target = self.temp / "missing"
        self.assertTrue(core.replace_ollama(str(self.staging), str(target), lambda: True))
        self.assertEqual((target / "ollama.exe").read_bytes(), b"new")

    def test_stop_only_owned_process(self):
        class FakeProcess:
            def __init__(self):
                self.terminated = False
                self.killed = False

            def poll(self):
                return None if not (self.terminated or self.killed) else 0

            def terminate(self):
                self.terminated = True

            def kill(self):
                self.killed = True

            def wait(self, timeout=None):
                return 0

        fake = FakeProcess()
        previous = core._OLLAMA_PROCESS
        core._OLLAMA_PROCESS = fake
        try:
            core.stop_managed_ollama()
        finally:
            core._OLLAMA_PROCESS = previous
        self.assertTrue(fake.terminated)
        self.assertFalse(fake.killed)


class CloseLaunchedAppTests(unittest.TestCase):
    class FakeProc:
        def __init__(self, exe, create_time):
            self.info = {"exe": exe, "create_time": create_time}
            self.terminated = False
            self.killed = False

        def terminate(self):
            self.terminated = True

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.killed = True

    def test_closes_only_process_started_after_install(self):
        app = str(Path("C:/Ollama") / "ollama app.exe")
        old = self.FakeProc(app, 50)
        new = self.FakeProc(app, 150)
        sequence = iter([[], [old], [old, new], [old], [old]])
        closed = core.wait_and_close_ollama_app(
            app, started_after=100, timeout=5, respawn_watch=0.05, interval=0.01,
            list_processes=lambda: next(sequence, [old]))
        self.assertTrue(closed)
        self.assertTrue(new.terminated)
        self.assertFalse(old.terminated)

    def test_no_app_process_means_nothing_closed(self):
        closed = core.wait_and_close_ollama_app(
            "C:/Ollama/ollama app.exe", started_after=100, timeout=0.05,
            respawn_watch=0.01, interval=0.01, list_processes=lambda: [])
        self.assertFalse(closed)

    def test_other_executable_is_left_alone(self):
        other = self.FakeProc("C:/Ollama/ollama.exe", 150)
        closed = core.wait_and_close_ollama_app(
            "C:/Ollama/ollama app.exe", started_after=100, timeout=0.05,
            respawn_watch=0.01, interval=0.01, list_processes=lambda: [other])
        self.assertFalse(closed)
        self.assertFalse(other.terminated)


RELEASE = {"url": "https://example.test/ollama", "sha256": "a" * 64, "tag": "v0.40.25", "size": 123}
FOUND = {"version": "0.40.24", "latest": "0.40.25", "size": 123, "update_available": True}


class InlineThread:
    def __init__(self, target, args=(), daemon=None):
        self.start = lambda: target(*args)


class UpdateTests(unittest.TestCase):
    """The program may look for a new version by itself; everything else waits for update_ollama()."""

    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, APPDATA=str(self.temp)))
        self.api = KernelAPI()
        self.addCleanup(self.api.close)
        self.events = []
        self.api._emit = lambda event, data: self.events.append((event, data))
        self.enterContext(patch.object(system, "threading", SimpleNamespace(Thread=InlineThread)))
        self.core = {name: self.enterContext(patch.object(core, name, return_value=value)) for name, value in dict(
            find_ollama="C:/Ollama/ollama.exe", is_managed_ollama=False, installed_ollama_version="0.40.24",
            resolve_ollama_setup_full=RELEASE, resolve_ollama_standalone_full=RELEASE, download_to=None,
            verify_sha256=None, verify_ollama_installer=None, stop_managed_ollama=None,
            stop_system_ollama_servers=None, run_ollama_setup=None, wait_and_close_ollama_app=None,
            is_running=False, start_ollama=True, server_ollama_version="0.40.25").items()}

    def assert_nothing_installed(self):
        for name in ("download_to", "stop_managed_ollama", "stop_system_ollama_servers", "run_ollama_setup"):
            self.core[name].assert_not_called()
        self.assertIsNone(self.api._ollama_update_task)

    def asked(self):
        """Releases looked up since the last call."""
        lookups = [self.core["resolve_ollama_setup_full"], self.core["resolve_ollama_standalone_full"]]
        count = sum(mock.call_count for mock in lookups)
        for mock in lookups:
            mock.reset_mock()
        return count

    def test_check_only_reports_what_is_available(self):
        for managed in (True, False):
            for automatic in (True, False):
                with self.subTest(managed=managed, automatic=automatic):
                    self.core["is_managed_ollama"].return_value = managed
                    self.api.settings["ollama_autoupdate"] = automatic
                    self.assertEqual(self.api.check_ollama_update(), {"ok": True, **FOUND, "managed": managed})
        self.core["installed_ollama_version"].return_value = "0.40.25"
        self.assertFalse(self.api.check_ollama_update()["update_available"])
        self.assertEqual(self.events, [])
        self.assert_nothing_installed()
        self.core["resolve_ollama_setup_full"].side_effect = OSError("нет сети")
        self.assertIn("нет сети", self.api.check_ollama_update()["error"])

    def test_only_the_version_shown_to_the_user_is_installed(self):
        self.assertFalse(self.api.update_ollama("0.40.25")["ok"])
        self.api.check_ollama_update()
        self.assertFalse(self.api.update_ollama("0.40.26")["ok"])
        self.assert_nothing_installed()

        def download(url, path, report, max_bytes):
            self.assertEqual(url, RELEASE["url"])
            self.assertEqual(self.api.check_ollama_update(), {"ok": True, "busy": True})
            self.assertIn("уже выполняется", self.api.update_ollama("0.40.25")["error"])

        self.core["download_to"].side_effect = download
        self.assertEqual(self.api.update_ollama("0.40.25"), {"ok": True})
        self.assertEqual(self.events[-1], ("setup_done", {
            "ok": True, "updated": True, "installed": True, "running": True, "version": "0.40.25"}))
        self.core["verify_sha256"].assert_called_once()
        self.core["verify_ollama_installer"].assert_called_once()
        self.core["stop_system_ollama_servers"].assert_called_once_with("C:/Ollama/ollama.exe")
        self.core["run_ollama_setup"].assert_called_once()
        self.assertIsNone(self.api._ollama_update_task)

    def test_portable_version_is_replaced_without_the_installer(self):
        target = Path(core.ollama_standalone_dir())
        target.mkdir()
        (target / "ollama.exe").write_bytes(b"old")

        def extract(path, staging, max_bytes):
            Path(staging).mkdir()
            (Path(staging) / "ollama.exe").write_bytes(b"new")

        self.core["is_managed_ollama"].return_value = True
        self.api.check_ollama_update()
        with patch.object(core, "safe_extract_zip", side_effect=extract):
            self.assertEqual(self.api.update_ollama("0.40.25"), {"ok": True})
        self.assertTrue(self.events[-1][1]["updated"], self.events)
        self.assertEqual((target / "ollama.exe").read_bytes(), b"new")
        self.core["run_ollama_setup"].assert_not_called()
        self.core["stop_system_ollama_servers"].assert_not_called()

    def test_daily_check_leads_to_a_question(self):
        self.api._schedule_ollama_update_check()
        self.assertEqual(self.events, [("ollama_update_available", {**FOUND, "managed": False, "model": None})])
        self.assertEqual(self.asked(), 1)
        self.api._schedule_ollama_update_check()
        self.assertEqual(self.asked(), 0)
        self.assertEqual(len(self.events), 1)
        self.assert_nothing_installed()

    def test_daily_check_stays_silent(self):
        def check():
            self.api.settings["ollama_last_update_check"] = 1
            self.api._schedule_ollama_update_check()
            self.assertEqual(self.events, [])
            return self.asked()

        self.core["installed_ollama_version"].return_value = "0.40.25"
        self.assertEqual(check(), 1)
        self.core["resolve_ollama_setup_full"].side_effect = OSError("нет сети")
        self.assertEqual(check(), 1)
        self.assertEqual(self.api.settings["ollama_last_update_check"], 1, "a failed check is repeated at the next start")
        self.assertTrue(self.api.update_setting("ollama_autoupdate", False)["ok"])
        self.assertEqual(check(), 0)
        self.assertTrue(self.api.update_setting("ollama_autoupdate", True)["ok"])
        self.api.developer_settings["force_offline"] = True
        self.assertEqual(check(), 0)
        self.api.developer_settings["force_offline"] = False
        self.core["find_ollama"].return_value = None
        self.assertEqual(check(), 0)

    def test_model_for_a_newer_ollama_leads_to_a_question(self):
        self.core["is_running"].return_value = True
        refusal = RuntimeError("model requires ollama version v0.40.25 or newer")
        with patch.object(core, "ollama_request", side_effect=refusal), \
                patch.object(self.api, "_all_models", return_value=[]):
            self.api._pull_worker("task", "new-model")
        (_, done), (event, question) = self.events
        self.assertFalse(done["ok"])
        self.assertRegex(done["error"], "нужна Ollama версии 0.40.25 .* «Проверить обновление»")
        self.assertEqual((event, question["model"]), ("ollama_update_available", "new-model"))
        self.assert_nothing_installed()


if __name__ == "__main__":
    unittest.main()
