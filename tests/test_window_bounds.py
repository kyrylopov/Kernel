import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from backend import core
from backend.api.bridge import KernelAPI
from backend.services.windows_frame import clamp_window_rect


class WindowBoundsTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, APPDATA=folder))
        self.api = KernelAPI()
        self.addCleanup(self.api.close)

    def test_valid_and_invalid_bounds(self):
        valid = {"x": 120, "y": 80, "width": 1000, "height": 680, "maximized": False}
        self.assertTrue(self.api._valid_window_bounds(valid))
        self.assertFalse(self.api._valid_window_bounds({"x": 10, "y": 10, "width": 50, "height": 50}))
        self.assertFalse(self.api._valid_window_bounds({"x": "10", "y": 10, "width": 1000, "height": 700}))
        self.assertFalse(self.api._valid_window_bounds({"x": 10, "y": 10, "width": 1000, "height": 700, "maximized": "yes"}))
        self.assertFalse(self.api._valid_window_bounds(None))

    def test_clamp_window_rect(self):
        # Normal small window stays in its exact saved spot.
        self.assertEqual(
            clamp_window_rect({"x": 120, "y": 80, "width": 980, "height": 640}, (0, 0, 1920, 1040)),
            (120, 80, 980, 640),
        )
        # Window narrower/shorter than min_size is raised to min_size.
        self.assertEqual(
            clamp_window_rect({"x": 100, "y": 100, "width": 500, "height": 400}, (0, 0, 1920, 1040), min_size=(900, 600)),
            (100, 100, 900, 600),
        )
        # Off-screen window (e.g. unplugged monitor) centers on the available work area.
        self.assertEqual(
            clamp_window_rect({"x": 3000, "y": 200, "width": 1000, "height": 640}, (0, 0, 1920, 1040), intersects=False),
            (460, 200, 1000, 640),
        )
        # Partially overhanging right/bottom edge clamps inside work area.
        self.assertEqual(
            clamp_window_rect({"x": 1500, "y": 700, "width": 1000, "height": 640}, (0, 0, 1920, 1040), intersects=True),
            (920, 400, 1000, 640),
        )

    def test_save_and_reload_window_bounds_on_close(self):
        saved_rect = {"x": 140, "y": 90, "width": 960, "height": 640, "maximized": False}
        fake_window = MagicMock()
        self.api._attach_window(fake_window)
        with patch("backend.services.windows_frame.get_window_bounds", return_value=saved_rect):
            self.api.close_window()
        fake_window.destroy.assert_called_once()
        persisted = core.load_settings()
        self.assertEqual(persisted["window_bounds"], saved_rect)

        restarted = KernelAPI()
        self.addCleanup(restarted.close)
        self.assertEqual(restarted._get_saved_window_bounds(), saved_rect)
