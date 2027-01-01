"""Whisper and Piper lie in a folder that any account may write to: only the installed files are started."""
import hashlib
import json
import os
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from backend import core
from backend.api.bridge import KernelAPI

PROGRAMS = {"whisper": "whisper-cli.exe", "piper": "piper.exe"}


class VoiceEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, APPDATA=str(self.temp / "profile"), ProgramData=str(self.temp / "shared")))
        self.run = self.enterContext(patch.object(core.subprocess, "run"))
        self.popen = self.enterContext(patch.object(core.subprocess, "Popen"))

    def archive(self, kind):
        path = self.temp / "archive.zip"
        with zipfile.ZipFile(path, "w") as archive:
            for name in ("main.exe", PROGRAMS[kind], "engine.dll", "data/voice.bin"):
                archive.writestr(zipfile.ZipInfo("Release/" + name), "original " + name)
        return path, hashlib.sha256(path.read_bytes()).hexdigest()

    def install(self, kind):
        """Install the engine and return its folder."""
        archive, digest = self.archive(kind)
        core._install_voice_engine(kind, str(archive), digest)
        self.assertFalse(archive.exists())
        program, trusted = core.voice_engine(kind)
        self.assertEqual((Path(program).name, trusted), (PROGRAMS[kind], True))
        return Path(program).parent

    def assert_not_started(self, kind):
        program, trusted = core.voice_engine(kind)
        self.assertEqual((Path(program).name, trusted), (PROGRAMS[kind], False))
        with self.assertRaises(RuntimeError):
            if kind == "whisper":
                core.transcribe_wav(str(self.temp / "voice.wav"), "small", "ru")
            else:
                core.synth_piper("text", "denis", str(self.temp / "voice.wav"))
        self.run.assert_not_called()
        self.popen.assert_not_called()

    def test_changed_or_added_files_are_not_started(self):
        def replace(name):
            return lambda folder: (folder / name).write_bytes(b"replaced")

        for kind in PROGRAMS:
            for what, change in {
                "program": replace(PROGRAMS[kind]), "library": replace("engine.dll"),
                "new library": replace("version.dll"), "new manifest": replace(PROGRAMS[kind] + ".manifest"),
                "library in a subfolder": replace("data/other.dll"),
            }.items():
                with self.subTest(kind=kind, change=what):
                    folder = self.install(kind)
                    change(folder)
                    self.assert_not_started(kind)
                    self.assertEqual(self.install(kind), folder)
                    self.assertFalse((folder / "version.dll").exists())

    def test_absent_and_data_files_do_not_matter(self):
        # An antivirus may take away a program that is not used here.
        folder = self.install("whisper")
        (folder / "main.exe").unlink()
        (folder / "data/voice.bin").write_bytes(b"data")
        self.assertEqual(core.find_whisper_exe(), str(folder / "whisper-cli.exe"))
        (folder / "whisper-cli.exe").unlink()
        self.assertEqual(core.voice_engine("whisper"), (None, False))

    def test_engine_without_a_record_is_installed_again(self):
        for kind in PROGRAMS:
            folder = self.install(kind)
            record = Path(core._engine_record(kind))
            self.assertEqual(record.parent, Path(core.data_dir()))
            for damage in (record.unlink, lambda: record.write_text("[1]"), lambda: record.write_text("{")):
                damage()
                self.assert_not_started(kind)
                # Another account may own these files, so equal ones are left in place.
                with patch.object(core.os, "replace", wraps=os.replace) as moved:
                    self.install(kind)
                self.assertNotIn(str(folder.parent), [str(call.args[1]) for call in moved.call_args_list])

    def test_a_wrong_archive_changes_nothing(self):
        folder = self.install("whisper")
        archive, _ = self.archive("piper")
        with self.assertRaises(RuntimeError):
            core._install_voice_engine("whisper", str(archive), "0" * 64)
        self.assertEqual(core.find_whisper_exe(), str(folder / "whisper-cli.exe"))
        self.assertEqual([path.name for path in Path(core.whisper_dir()).iterdir()], ["bin"])

    def test_the_interface_is_told_to_offer_an_install(self):
        api = KernelAPI()
        self.addCleanup(api.close)
        events = []
        api._emit = lambda event, data: events.append((event, data))
        downloads = []

        def download(urls, path, progress=None, max_bytes=0):
            downloads.append(os.path.basename(urls[0]))
            if urls[0] == core.TTS_ENGINE_URL or urls[0] == core.WHISPER_FALLBACK_URL:
                shutil.copy(self.archive("piper" if urls[0] == core.TTS_ENGINE_URL else "whisper")[0], path)
            else:
                Path(path).write_text("{}")

        self.enterContext(patch.multiple(
            core, download_first=download, whisper_model_ready=lambda size: Path(core.whisper_model_path(size)).exists(),
            tts_voice_complete=lambda voice: Path(core.tts_voice_path(voice)).exists(), vc_redist_installed_hint=lambda: True,
            WHISPER_ENGINE_SHA256=self.archive("whisper")[1], TTS_ENGINE_SHA256=self.archive("piper")[1]))

        self.assertEqual(api.get_voice_status(), {"ready": False, "model": False, "changed": False})
        api._prepare_voice_worker("task")
        self.assertEqual(events[-1], ("voice_install_done", {"ok": True}))
        self.assertEqual(api.get_voice_status(), {"ready": True, "model": True, "changed": False})
        Path(core.find_whisper_exe()).write_bytes(b"replaced")
        self.assertEqual(api.get_voice_status(), {"ready": False, "model": True, "changed": True})

        question = {"ok": False, "need_install": "tts", "voice": core.TTS_DEFAULT_VOICE, "changed": False}
        self.assertEqual(api.speak("текст"), question)
        api._prepare_tts_worker()
        self.assertEqual(events[-1], ("tts_install_done", {"ok": True}))
        self.assertTrue(core.tts_ready("denis"))
        Path(core.find_piper_exe()).write_bytes(b"replaced")
        self.assertEqual(api.speak("текст"), {**question, "changed": True})

        # Only the engine is downloaded again, not the model and the voice.
        downloads.clear()
        api._prepare_voice_worker("task")
        api._prepare_tts_worker()
        self.assertEqual(downloads, [os.path.basename(core.WHISPER_FALLBACK_URL), os.path.basename(core.TTS_ENGINE_URL)])
        self.assertTrue(api.get_voice_status()["ready"] and core.tts_ready("denis"))


if __name__ == "__main__":
    unittest.main()
