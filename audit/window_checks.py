"""Exercise the desktop window guard using in-memory events and synthetic URIs."""
from pathlib import PurePosixPath, PureWindowsPath
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from backend import core
from backend.services import web_security


class FixturePath(PureWindowsPath if sys.platform == "win32" else PurePosixPath):
    """The simulated web root has no filesystem links and never touches disk."""

    def resolve(self):
        return self


class Event:
    def __init__(self):
        self.handlers = []
        self.fail_registration = False

    def __iadd__(self, handler):
        if self.fail_registration:
            raise RuntimeError("Simulated registration failure")
        self.handlers.append(handler)
        return self

    def fire(self, *args):
        for handler in tuple(self.handlers):
            handler(*args)


class WindowGuardChecks(unittest.TestCase):
    def setUp(self):
        root = FixturePath("C:/fixture/web" if sys.platform == "win32" else "/fixture/web")
        self.page = (root / "index.html").as_uri()
        self.enterContext(patch.object(web_security, "Path", FixturePath))
        self.log = self.enterContext(patch.object(core, "log_error"))
        self.enterContext(patch.dict(sys.modules, {
            "System": SimpleNamespace(Action=lambda callback: callback),
            "Microsoft.Web.WebView2.Core": SimpleNamespace(
                CoreWebView2PermissionKind=SimpleNamespace(Microphone="Microphone"),
                CoreWebView2PermissionState=SimpleNamespace(Allow="Allow", Deny="Deny"),
            ),
        }))
        self.browser = SimpleNamespace(Source=self.page, NavigationStarting=Event(),
                                       PermissionRequested=Event(), NewWindowRequested=Event())
        self.loaded = Event()
        self.window = SimpleNamespace(
            events=SimpleNamespace(loaded=self.loaded),
            native=SimpleNamespace(webview=SimpleNamespace(CoreWebView2=self.browser),
                                   Invoke=lambda callback: callback()),
            evaluate_js=Mock(), destroy=Mock(),
        )
        self.api = SimpleNamespace(settings={})
        web_security.protect_window(self.window, self.api, root)

    def test_trust_starts_after_registration_and_reload_keeps_single_handlers(self):
        self.assertIs(self.api._code_origin_trusted, False)
        self.window.evaluate_js.assert_not_called()
        self.loaded.fire()
        self.loaded.fire()
        self.assertIs(self.api._code_origin_trusted, True)
        for event in (self.browser.NavigationStarting, self.browser.PermissionRequested,
                      self.browser.NewWindowRequested):
            self.assertEqual(len(event.handlers), 1)
        self.window.evaluate_js.assert_called_once()
        self.assertIn("code-window-ready", self.window.evaluate_js.call_args.args[0])
        self.window.destroy.assert_not_called()
        self.log.assert_not_called()

    def test_navigation_registration_failure_closes_window(self):
        self.browser.NavigationStarting.fail_registration = True
        self.loaded.fire()
        self.assertIs(self.api._code_origin_trusted, False)
        self.window.evaluate_js.assert_not_called()
        self.window.destroy.assert_called_once_with()
        self.log.assert_called_once()

    def test_unexpected_initial_document_keeps_bridge_disabled(self):
        self.browser.Source = "about:blank"
        self.loaded.fire()
        self.assertIs(self.api._code_origin_trusted, False)
        self.window.evaluate_js.assert_not_called()
        self.window.destroy.assert_called_once_with()

    def test_navigation_stays_on_entry_document(self):
        self.loaded.fire()
        for uri, cancelled in ((self.page, False), ("https://example.invalid/", True),
                               (self.page.replace("index.html", "other.html"), True)):
            with self.subTest(uri=uri):
                args = SimpleNamespace(Uri=uri, Cancel=False)
                self.browser.NavigationStarting.fire(self.browser, args)
                self.assertIs(args.Cancel, cancelled)

    def test_new_window_request_is_consumed(self):
        self.loaded.fire()
        args = SimpleNamespace(Handled=False)
        self.browser.NewWindowRequested.fire(self.browser, args)
        self.assertIs(args.Handled, True)

    def test_microphone_requires_current_consent_and_app_origin(self):
        self.loaded.fire()

        def request(kind="Microphone", origin="file:///"):
            args = SimpleNamespace(PermissionKind=kind, Uri=origin, State=None)
            self.browser.PermissionRequested.fire(self.browser, args)
            return args.State

        self.assertEqual(request(), "Deny")
        self.api.settings["mic_consent"] = True
        self.assertEqual(request(), "Allow")
        self.assertEqual(request(origin="https://example.invalid/"), "Deny")
        self.assertEqual(request(kind="Camera"), "Deny")
        self.api.settings["mic_consent"] = False
        self.assertEqual(request(), "Deny")
