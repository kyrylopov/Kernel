"""Files from the Downloads folder replace the sources only after an explicit yes."""
from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import update_ui


class UpdateSourcesTests(unittest.TestCase):
    def test_only_yes_replaces_the_sources(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source, download = folder / "main.py", folder / "Downloads/main.py"
        download.parent.mkdir()
        source.write_text("original")
        download.write_text("new")
        changed = time.time() - 3600
        os.utime(download, (changed, changed))
        build = self.enterContext(patch.object(update_ui, "build"))
        self.enterContext(patch.multiple(update_ui, DOWNLOADS=download.parent, TARGETS={"main.py": source}))

        def answer(text):
            with patch("builtins.input", return_value=text), redirect_stdout(io.StringIO()) as shown:
                update_ui.main()
            return shown.getvalue()

        for text in ("", " ", "n", "нет", "непонятно"):
            shown = answer(text)
            for detail in (str(download), time.strftime("%d.%m.%Y %H:%M", time.localtime(changed)), str(source)):
                self.assertIn(detail, shown)
            self.assertEqual(source.read_text(), "original", text)
        build.assert_not_called()
        answer(" Да ")
        self.assertEqual(source.read_text(), "new")
        self.assertEqual((folder / "main.py.bak").read_text(), "original")
        build.assert_called_once_with(check=True)


if __name__ == "__main__":
    unittest.main()
