import json
import sys
import threading

from backend import core


class Window:
    @staticmethod
    def _valid_window_bounds(value):
        if not isinstance(value, dict):
            return False
        for key in ("x", "y", "width", "height"):
            if type(value.get(key)) is not int:
                return False
        if not (-32768 <= value["x"] <= 32768 and -32768 <= value["y"] <= 32768):
            return False
        if not (200 <= value["width"] <= 16384 and 200 <= value["height"] <= 16384):
            return False
        if "maximized" in value and type(value.get("maximized")) is not bool:
            return False
        return True

    def _get_saved_window_bounds(self):
        value = self.settings.get("window_bounds")
        if self._valid_window_bounds(value):
            return {
                "x": value["x"],
                "y": value["y"],
                "width": value["width"],
                "height": value["height"],
                "maximized": bool(value.get("maximized", False)),
            }
        return None

    def _capture_window_bounds(self, *_args):
        if not self._window:
            return getattr(self, "_window_bounds", None)
        bounds = None
        if sys.platform == "win32":
            from backend.services.windows_frame import get_window_bounds
            bounds = get_window_bounds(self._window)
        else:
            try:
                x = int(self._window.x)
                y = int(self._window.y)
                width = int(self._window.width)
                height = int(self._window.height)
                if width > 0 and height > 0:
                    bounds = {
                        "x": x,
                        "y": y,
                        "width": width,
                        "height": height,
                        "maximized": bool(self._maximized),
                    }
            except Exception:
                bounds = None
        if self._valid_window_bounds(bounds):
            self._window_bounds = bounds
        return getattr(self, "_window_bounds", None)

    def _save_window_bounds(self):
        bounds = self._capture_window_bounds()
        if not self._valid_window_bounds(bounds):
            return False
        with self._lock:
            if self.settings.get("window_bounds") == bounds:
                return True
            previous = self.settings.get("window_bounds")
            existed = "window_bounds" in self.settings
            self.settings["window_bounds"] = dict(bounds)
            if not core.save_settings(self.settings):
                if existed:
                    self.settings["window_bounds"] = previous
                else:
                    self.settings.pop("window_bounds", None)
                return False
        return True

    def minimize_window(self):
        if self._window:
            self._window.minimize()

    def _sync_window_state(self):
        if not self._window or not self._window.events.loaded.is_set():
            return
        from backend.services.windows_frame import is_maximized
        maximized = is_maximized(self._window)
        if maximized != self._maximized:
            self._maximized = maximized
            self._emit("window_maximized", maximized)
        self._capture_window_bounds()

    def toggle_maximize(self):
        if not self._window:
            return
        if sys.platform == "win32":
            from backend.services.windows_frame import is_maximized
            if is_maximized(self._window):
                self._window.restore()
            else:
                self._window.maximize()
            return is_maximized(self._window)
        if self._maximized:
            self._window.restore()
            self._maximized = False
        else:
            self._window.maximize()
            self._maximized = True
        return self._maximized

    def close_window(self):
        if self._window:
            # A stopped answer still sends its last events, so it is saved while the window can take them.
            self._finish_chat(3)
            self._save_window_bounds()
            self._close_approved_once = True
            self._window.destroy()

    def start_resize(self, edge):
        if not self._window or sys.platform != "win32":
            return False
        from backend.services.windows_frame import begin_resize
        return begin_resize(self._window, edge)

    def on_window_closing(self):
        """Ask the frontend before closing from Alt+F4 or the OS window controls."""
        if self._close_approved_once:
            self._save_window_bounds()
            self._close_approved_once = False
            return True
        if not self._window or not self._window.events.loaded.is_set():
            self._save_window_bounds()
            return True
        if self._close_confirmation_pending:
            return False
        self._close_confirmation_pending = True
        # FormClosing runs on the UI thread. Even with a promise callback,
        # evaluate_js waits for WebView2 to run the initial script on that thread.
        threading.Thread(target=self._request_window_close, daemon=True).start()
        return False

    def _request_window_close(self):
        try:
            if sys.platform == "win32":
                from backend.services.windows_frame import restore_if_minimized
                restore_if_minimized(self._window)
            self._window.evaluate_js(
                "Promise.resolve(window.confirmWindowClose?.() ?? true).catch(() => false)",
                callback=self._finish_window_close_confirmation
            )
        except Exception as exc:
            self._close_confirmation_pending = False
            core.log_error("подтверждение закрытия окна", exc)

    def _finish_window_close_confirmation(self, approved):
        def finish():
            try:
                if approved is True:
                    self.close_window()
            finally:
                self._close_confirmation_pending = False
        # WebView2 calls back on the UI thread, which close_window() needs free while an answer is saved.
        threading.Thread(target=finish, daemon=True).start()

    def _emit(self, event, detail=None):
        if not self._window:
            return
        payload = json.dumps(detail, ensure_ascii=False).replace("</", "<\\/")
        script = (
            "window.dispatchEvent(new CustomEvent("
            + json.dumps(event)
            + ", {detail:"
            + payload
            + "}));"
        )
        try:
            self._window.evaluate_js(script)
        except Exception as exc:
            core.log_error("frontend event " + event, exc)
